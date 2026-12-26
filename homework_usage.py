"""Per-account usage counters. Never persist a prompt, answer, credential or provider diagnostic."""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from decimal import Decimal, InvalidOperation
import json
from pathlib import Path
import re
import threading

from filelock import FileLock, Timeout

from homework_jobs import regular


_scope = ContextVar("usage_scope", default=None)
_engines = {"api", "codex", "gemini", "deepseek", "antigravity"}
_counts = ("calls", "unknown_calls", "input_tokens", "output_tokens")
_warning = "用量记录不完整，请检查账号目录权限、剩余空间及用量文件。"
_missed = set()
_mutex = threading.Lock()
_million = 1_000_000
_max_rows = 10_000


def _check(ok):
    if not ok:
        raise ValueError("用量记录或参数无效。")


def _task(value):
    return isinstance(value, str) and re.fullmatch(r"(?:[0-9]{1,20}-[0-9]{1,20}|probe)", value)


def _model(engine, model):
    _check(isinstance(engine, str) and engine in _engines and isinstance(model, str))
    _check((not model and engine == "codex") or (
        re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_./:-]{0,127}", model)
        and ".." not in model and "//" not in model
        and not re.search(r"(?:^|[/:])(?:sk-|gh[pousr]_|github_pat_|AIza)", model, re.I)))
    return engine, model


def _price(value):
    # Integer millionths of a yuan, so re-pricing never rounds each invocation separately.
    try:
        if type(value) in (str, int, float) and len(str(value)) <= 24:
            amount = Decimal(str(value))
            if (amount.is_finite() and 0 <= amount <= _million and amount.as_tuple().exponent >= -6
                    and (not isinstance(value, str) or re.fullmatch(r"\d+(?:\.\d{1,6})?", value.strip()))):
                return int(amount * _million)
    except (InvalidOperation, ValueError):
        pass
    raise ValueError("请输入每百万 Token 的输入和输出单价，范围为 0 至 1000000 元，最多 6 位小数。")


def _load(root):
    _check(root.resolve() == root.absolute() and root.is_dir())
    path = root / ".usage.json"
    if not regular(path):
        return {}, {}
    _check(path.stat().st_size <= 8 * 1024 * 1024)
    data = json.loads(path.read_bytes())
    _check(isinstance(data, dict) and data.keys() == {"rows", "prices"})
    rows, prices = {}, {}
    for name in ("rows", "prices"):
        _check(isinstance(data[name], list) and len(data[name]) <= _max_rows)
    for row in data["rows"]:
        _check(isinstance(row, dict) and row.keys() == {"task_id", "engine", "model", *_counts})
        key = row["task_id"], *_model(row["engine"], row["model"])
        _check(_task(row["task_id"]) and key not in rows)
        _check(all(type(row[k]) is int and 0 <= row[k] < 2**53 for k in _counts))
        _check(row["unknown_calls"] <= row["calls"])
        rows[key] = row
    for price in data["prices"]:
        _check(isinstance(price, list) and len(price) == 4)
        key = _model(*price[:2])
        _check(key not in prices and all(type(v) is int and 0 <= v <= _million**2 for v in price[2:]))
        prices[key] = price[2:]
    return rows, prices


def _update(root, change):
    # Never hold either the workflow lock or this short-lived lock across a provider call.
    from homework_workflow import _save
    _check(root.resolve() == root.absolute() and root.is_dir())
    lock = root / ".usage.lock"
    regular(lock)
    with FileLock(str(lock), timeout=2):
        rows, prices = _load(root)
        change(rows, prices)
        _check(len(rows) <= _max_rows and len(prices) <= _max_rows)
        _save(root / ".usage.json", dict(rows=list(rows.values()), prices=[
            [engine, model, *rates] for (engine, model), rates in prices.items()]))


def set_price(root, engine, model, input_price, output_price):
    """Set both CNY rates per million tokens. Two blank fields remove this pair."""
    key = _model(engine, model)
    clear = input_price in (None, "") and output_price in (None, "")
    rates = None if clear else [_price(input_price), _price(output_price)]

    def change(rows, prices):
        if rates is None:
            prices.pop(key, None)
        else:
            prices[key] = rates

    try:
        _update(Path(root), change)
    except (OSError, Timeout, ValueError, RuntimeError):
        raise ValueError("无法保存单价，请检查账号目录及用量文件。") from None
    return summary(root)


def _increment(root, task_id, engine, model, *, reserved=False, counts=None):
    def change(rows, prices):
        key = task_id, *_model(engine, model)
        _check(_task(task_id))
        row = rows.setdefault(key, dict(task_id=task_id, engine=engine, model=model,
                                        calls=0, unknown_calls=0, input_tokens=0, output_tokens=0))
        if not reserved or not row["unknown_calls"]:
            row["calls"] += 1
            row["unknown_calls"] += 1
        if counts is not None:
            row["unknown_calls"] -= 1
            row["input_tokens"] += counts[0]
            row["output_tokens"] += counts[1]
        _check(all(row[k] < 2**53 for k in _counts))

    try:
        _update(root, change)
        return True
    except (OSError, Timeout, ValueError, RuntimeError):
        # Losing accounting information must never cause a second paid call.
        with _mutex:
            _missed.add(root)
        return False


@contextmanager
def track(root, task_id):
    """Bind this execution context only. A different account can run on another thread."""
    token = _scope.set((Path(root), task_id))
    try:
        yield
    finally:
        _scope.reset(token)


def _valid(n):
    return type(n) is int and 0 <= n <= 10**12


class Meter:
    counts = None

    def report(self, input_tokens, output_tokens):
        if _valid(input_tokens) and _valid(output_tokens):
            self.counts = input_tokens, output_tokens

    def openai(self, usage):
        if isinstance(usage, dict):
            self.report(usage.get("prompt_tokens", usage.get("input_tokens")),
                        usage.get("completion_tokens", usage.get("output_tokens")))

    def response(self, response):
        """Decode once, including usage returned with a truncated response or HTTP error."""
        try:
            packet = response.json()
        except (AttributeError, TypeError, ValueError, RecursionError):
            return {}
        if isinstance(packet, dict):
            self.openai(packet.get("usage"))
        return packet

    def gemini(self, result, model):
        try:
            models = result["stats"]["models"]
            if not isinstance(models, dict) or set(models) != {model}:
                return
            tokens = models[model]["tokens"]
            prompt = tokens.get("prompt")
            if prompt is None and _valid(tokens.get("input")) and _valid(tokens.get("cached", 0)):
                prompt = tokens["input"] + tokens.get("cached", 0)
            generated, thoughts = tokens.get("candidates"), tokens.get("thoughts", 0)
            if _valid(generated) and _valid(thoughts):
                self.report(prompt, generated + thoughts)
        except (AttributeError, KeyError, TypeError):
            pass


@contextmanager
def request(engine, model):
    """Count one inference invocation. A crash leaves an unknown count, never a guessed bill."""
    context, meter = _scope.get(), Meter()
    if not context:
        yield meter
        return
    root, task_id = context
    reserved = _increment(root, task_id, engine, model)
    try:
        yield meter
    finally:
        if meter.counts is not None or not reserved:
            _increment(root, task_id, engine, model, reserved=reserved, counts=meter.counts)


def _empty(**fields):
    return dict(**fields, calls=0, unknown_calls=0, unpriced_calls=0,
                input_tokens=0, output_tokens=0, cost=0)


def summary(root, task_id=""):
    """Return only public counters. Cost is the known, priced subtotal at current rates."""
    root = Path(root)
    with _mutex:
        note = _warning if root in _missed else ""
    total = _empty(warning=note, models=[], tasks=[])
    try:
        rows, prices = _load(root)
    except (OSError, ValueError, RuntimeError):
        total["warning"] = _warning
        return total
    tasks, models = {}, {}
    for (key, engine, model), row in rows.items():
        if task_id and task_id != key:
            continue
        pair = engine, model
        model_total = models.setdefault(pair, _empty(engine=engine, model=model))
        task_total = tasks.setdefault(key, _empty(task_id=key))
        for subtotal in (total, model_total, task_total):
            for field in _counts:
                subtotal[field] += row[field]
            if pair in prices:
                p_in, p_out = prices[pair]
                subtotal["cost"] += row["input_tokens"] * p_in + row["output_tokens"] * p_out
            else:
                subtotal["unpriced_calls"] += row["calls"] - row["unknown_calls"]
    if not task_id:
        for pair in prices:
            models.setdefault(pair, _empty(engine=pair[0], model=pair[1]))
    for pair, item in models.items():
        price = prices.get(pair)
        item.update(input_price=price[0] / _million if price else None,
                    output_price=price[1] / _million if price else None)
    for item in (total, *models.values(), *tasks.values()):
        item["cost"] /= _million**2
    total.update(models=list(models.values()), tasks=list(tasks.values()))
    return total
