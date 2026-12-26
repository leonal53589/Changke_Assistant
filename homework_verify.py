"""Independent numeric checks. Neither expected results nor test programs come from a model."""
from __future__ import annotations

import csv
from datetime import date
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from hashlib import sha256
import io
import json
from pathlib import Path
import re
import secrets

import homework_classification as classification
from homework_evidence import clean


def _json_column(raw):
    values = json.loads(raw.decode("utf-8-sig"), parse_float=Decimal)
    if not isinstance(values, list) or len(values) > 10000 or not values or any(
            type(n) not in (Decimal, int) for n in values):
        raise ValueError("需要一维数值数组")
    return [["value"], *([str(v)] for v in values)]

_LABELS = {
    **classification.LABELS,
    "mean": r"平均值|算术平均|均值|average|mean",
    "median": r"中位数|中位值|median",
    "sum": r"总用电量|用电总量|总量|总和|求和|合计|sum|total",
    "min": r"最小值|minimum|min",
    "max": r"最大值|maximum|max",
    "range": r"极差|range",
    "count": r"样本数|有效行数|count",
    "fee": r"电费|总费用|fee",
    "peak_date": r"峰值日期|峰值日|最高用电日期|peak_date",
}
_NUM = r"[-+]?(?:\d{1,18}(?:\.\d{1,48})?|\.\d{1,48})(?:[Ee][+-]?\d{1,2})?"
_MARK = "CHANGKE_METRICS "
_REPORT = {".docx", ".md", ".pdf", ".txt"}


def _number(x):
    val = str(x).strip()
    if not re.fullmatch(_NUM, val):
        raise ValueError("数值格式有误")
    n = Decimal(val)
    if not n.is_finite() or abs(n) > Decimal("1e18"):
        raise ValueError("数值超出范围")
    return n


def _rows(name, raw):
    if not raw or len(raw) > 1024 * 1024:
        raise ValueError("表格过大或为空")
    if name.lower().endswith(".json"):
        return _json_column(raw)
    reader = csv.reader(io.StringIO(raw.decode("utf-8-sig")), strict=True,
                        delimiter="\t" if name.lower().endswith(".tsv") else ",")
    rows = []
    for row in reader:
        if not row:
            continue
        if len(rows) > 10000 or len(row) > 64 or (rows and len(rows[0]) != len(row)):
            raise ValueError("表格大小或列数有误")
        rows.append(row)
    if not rows or len(rows) < 2:
        raise ValueError("缺少表头或数据")
    return rows


def _evaluate(rule, raw):
    header, *rows = _rows(rule["input"], raw)
    if header != rule["header"]:
        raise ValueError("输入表头变化")
    i = header.index(rule["column"])
    if rule.get("classification"):
        stats, grouped = classification.evaluate(rule, rows), {}
    elif rule.get("daily"):
        d, s = header.index(rule["date"]), header.index(rule["station"])
        valid = {}
        for row in rows:
            if not _valid("peak_date", row[d]) or not row[s].strip():
                raise ValueError("日期或站点格式有误")
            if row[i].strip() and (value := _number(row[i])) >= 0:
                valid[row[d], row[s]] = value
        grouped = {}
        for (day, _), value in valid.items():
            grouped[day] = grouped.get(day, Decimal(0)) + value
        grouped = dict(sorted(grouped.items()))
        if not grouped:
            raise ValueError("没有可用读数")
        total = sum(grouped.values())
        stats = dict(sum=total, peak_date=max(grouped, key=grouped.get), count=len(valid))
        if "rate" in rule:
            stats["fee"] = (total * _number(rule["rate"])).quantize(Decimal(".01"), rounding=ROUND_HALF_UP)
    else:
        values = sorted(_number(row[i]) for row in rows)
        mid = len(values) // 2
        median = values[mid] if len(values) % 2 else (values[mid - 1] + values[mid]) / 2
        grouped = {}
        stats = dict(median=median, sum=sum(values), mean=sum(values)/len(values), min=min(values),
                     max=max(values), range=max(values)-min(values), count=len(values))
    results = {k: str(stats[k]) for k in rule["metrics"]}
    if not all(_valid(k, v) for k, v in results.items()):
        raise ValueError("统计值超出验证范围")
    return results, grouped


def infer(task, inputs):
    """Use a rule only for a recognizable problem. Unknown semantics stay unverified."""
    statement = "\n".join(str(task.get(k, "")) for k in ("title", "description", "requirements_text", "feedback"))[:16000]
    tables = [n for n in inputs if Path(n).suffix.lower() in (".csv", ".tsv", ".json")]
    if re.search(r"无需(?:运行|代码|编程|程序)|只(?:需|写|交)(?:提交)?(?:实验)?报告|禁止(?:编程|运行)", statement):
        return None
    if len(tables) != 1 or not re.search(r"程序|代码|实验|源码|python|node|c\+\+|编程|运行", statement, re.I):
        return None
    name, = tables
    try:
        header, *rows = _rows(name, inputs[name])
        if len(set(header)) != len(header) or not all(re.fullmatch(r"[\w .%-]{1,48}", k) for k in header):
            return None
        cols = {k.lower(): k for k in header}
        if len(cols) != len(header):
            return None
        report = bool(re.search("报告|report", statement, re.I) and not re.search(
            r"(?:无需|不用|不必|免交|不要求)(?:提交|写|交|提供)?(?:实验)?报告", statement))
        rule = dict(input=name, header=header, report=report)
        binary = classification.infer(statement, header, rows)
        if binary:
            rule.update(binary)
        elif ({"date", "station", "kwh"} <= cols.keys() and "负" in statement and
                re.search("最后|末条", statement) and re.search("每日|每天|按日", statement)
                and re.search("空|缺失", statement) and re.search("电量|kwh", statement, re.I)):
            metrics = ["sum"]
            if re.search("峰值|最高", statement):
                metrics.append("peak_date")
            if re.search("有效行数|有效条数", statement):
                metrics.append("count")
            rates = set(re.findall(r"(?<![\d.])(\d{1,4}(?:\.\d{1,6})?)\s*元", statement))
            if len(rates) == 1 and "电费" in statement:
                metrics.append("fee")
                rule["rate"] = rates.pop()
            daily = re.search(r"(?<![\w.-])daily\.csv(?![a-z0-9_.])", statement, re.I | re.ASCII)
            if not daily:
                return None
            rule.update(daily=daily[0], column=cols["kwh"], station=cols["station"], date=cols["date"], metrics=metrics)
        else:
            # A plain numeric series only. Do not invent semantics for filtered or grouped tasks.
            if re.search(r"分组|去重|剔除|筛选|加权|分站|过滤|分别计算|归一化|预测|滚动|按日|负值|缺失|每组|截尾|移动平均|标准化|group by|rolling|weighted|filter", statement, re.I):
                return None
            metrics = [k for k in ("mean", "median", "min", "max", "sum", "count", "range")
                       if re.search(r"(?<![A-Za-z_])(?:%s)(?![A-Za-z_])" % _LABELS[k], statement, re.I)
                       and (k != "sum" or re.search(r"总和|求和|合计|(?<![A-Za-z_])sum(?![A-Za-z_])", statement, re.I))]
            if not metrics:
                return None
            numeric = []
            for i, field in enumerate(header):
                if not re.search(r"[A-Za-z\u3400-\u9fff]", field):
                    continue
                try:
                    for row in rows:
                        _number(row[i])
                    numeric.append(field)
                except ValueError:
                    continue
            if len(numeric) > 1:
                numeric = [k for k in numeric if re.search(r"(?<![a-z0-9_])" + re.escape(k) + r"(?![a-z0-9_])", statement, re.I)]
            if len(numeric) != 1:
                return None
            rule.update(column=numeric[0], metrics=metrics)
        _evaluate(rule, inputs[name])
        return rule
    except (ValueError, InvalidOperation, csv.Error, UnicodeError, RecursionError):
        return None


def instruction(rule):
    if not rule:
        return ""
    if rule.get("classification"):
        return classification.instruction(rule)
    field = "一维 JSON 数组" if rule["input"].lower().endswith(".json") else rule["column"] + " 列"
    return ("助手将独立运行交付源码。程序从项目根目录读取 " + rule["input"] + "，按题意处理 "
            + field + "。请在 stdout 单独一行打印 CHANGKE_METRICS 后接一个 JSON 对象，"
            "键必须包含 " + ", ".join(rule["metrics"]) + "。sum 是总和，count 是有效行数，"
            "peak_date 使用 YYYY-MM-DD，fee 是总费用。保留计算精度，按题意对费用四舍五入。"
            "报告逐项用中文标明指标和具体数值，例如 平均值=数值、总量=数值、峰值日期=日期、电费=数值。"
            + ("用 project.outputs 声明并写出 " + rule["daily"] + "（date,kwh，升序）。" if rule.get("daily") else "")
            + "禁止硬编码结果或仅打印输入示例。")


def cases(rule, original):
    """Generate fresh, unannounced inputs after the source has been submitted."""
    yield "原始输入", original
    header, *rows = _rows(rule["input"], original)
    labels = ("类别分布变化", "误报与漏报") if rule.get("classification") else ("乱序与边界", "小数精度")
    for ix, label in enumerate(labels):
        out = io.StringIO()
        writer = csv.writer(out, delimiter="\t" if rule["input"].lower().endswith(".tsv") else ",")
        writer.writerow(header)
        n = 5 + secrets.randbelow(16)
        if rule.get("classification"):
            writer.writerows(classification.variants(rule, rows, ix, n))
        elif rule.get("daily"):
            readings = ([(2, "B", n), (1, "A", "4"), (2, "B", "-5"), (1, "A", "3.5"),
                         (2, "C", "0.5"), (2, "C", ""), (1, "B", 0)] if not ix else
                        [(1, "A", "0.07"), (2, "B", "3.24"), (1, "B", f"{n}.20")])
            for d, station, value in readings:
                row = list(rows[0])
                for k, v in ((rule["column"], value), (rule["date"], f"2026-0{ix+4}-0{d}"),
                             (rule["station"], station)):
                    row[header.index(k)] = v
                writer.writerow(row)
        else:
            series = [n, 0, -3, n, 3] if not ix else [f"{n}.27", "3.24", "0.06", "2.01"]
            if rule["input"].lower().endswith(".json"):
                yield label, ("[" + ",".join(map(str, series)) + "]").encode()
                continue
            for i, v in enumerate(series):
                row = list(rows[i % len(rows)])
                row[header.index(rule["column"])] = v
                writer.writerow(row)
        yield label, out.getvalue().encode()


def _parsed(output):
    lines = [s[len(_MARK):] for s in output.splitlines() if s.startswith(_MARK)]
    if len(lines) != 1 or len(lines[0]) > 2048:
        return {}
    try:
        data = json.loads(lines[0], parse_float=Decimal)
        if isinstance(data, dict):
            return {k: str(v) for k, v in data.items() if k in _LABELS and _valid(k, v)}
    except (ValueError, RecursionError):
        pass
    return {}


def _valid(key, value):
    if key == "peak_date":
        try:
            return date.fromisoformat(str(value)).isoformat() == str(value)
        except ValueError:
            return False
    try:
        _number(value)
        return True
    except ValueError:
        return False


def _same(key, expected, actual, *, report=False):
    if not _valid(key, actual):
        return False
    if key == "peak_date":
        return str(actual) == expected
    # Printed reports may round means to two decimal places.
    delta = abs(_number(actual) - _number(expected))
    if report and key in classification.LABELS:
        return delta <= Decimal("0.00005")
    return delta <= (Decimal("0.005") if report and key == "mean" else Decimal("0.000001"))


def compare(rule, raw, answer):
    expected, daily = _evaluate(rule, raw)
    given = _parsed(answer.get("stdout", ""))
    problems = []
    for k, v in expected.items():
        if not _same(k, v, given.get(k)):
            problems.append(f"{k} 期望 {v}，实际 {given.get(k, '缺少指标')}")
    if daily:
        try:
            name = rule["daily"]
            header, *rows = _rows(name, answer["artifacts"][name])
            if (header != ["date", "kwh"] or [r[0] for r in rows] != list(daily) or
                    any(not _same("sum", daily[r[0]], r[1]) for r in rows)):
                problems.append("每日结果与独立计算不一致，请检查去重、顺序及小数精度")
        except (ValueError, KeyError, csv.Error, UnicodeError):
            problems.append("缺少可核对的 daily.csv")
    return "，".join(problems)[:400]


def assess(rule, inputs, original, rerun, check_cancel):
    """Only aggregate evidence goes back to the provider, never hidden input files."""
    if not original.get("ok") or original.get("exit_code") != 0:
        return []
    if not rule:
        return []
    rows = []
    for label, data in cases(rule, inputs[rule["input"]]):
        check_cancel()
        result = original if not rows else rerun({**inputs, rule["input"]: data})
        check_cancel()
        ok = result.get("ok") and result.get("exit_code") == 0
        detail = clean(compare(rule, data, result), 400) if ok else (
            "复验环境不可用" if not result.get("attempted", True) else "复验运行失败，请检查边界输入和异常处理")
        rows.append(dict(label=label, passed=not detail, detail=detail, sha256=sha256(data).hexdigest(),
                         attempted=result.get("attempted", True), exit_code=result.get("exit_code")))
        if not ok and not rows[-1]["attempted"]:
            break
    return rows


def outcome(rows):
    return "，".join(f"{r['label']}：{r['detail']}" for r in rows if not r["passed"])[:650]


def _labelled(text, key):
    value = r"\d{4}-\d\d-\d\d" if key == "peak_date" else _NUM
    pattern = (r"(?<![A-Za-z_])(?:" + _LABELS[key] + r")(?![A-Za-z_])"
               r"(?:\s{0,6}[（(][^()（）\n]{1,12}[）)])?(?:\s{0,6}(?:=|:|：|为|是|约为|\|)|\s)\s{0,12}[¥￥]?(" + value + r")(?!\d|\.\d)")
    matches = []
    for match in re.finditer(pattern, text, re.I):
        val = match[1]
        if key in classification.LABELS and re.match(r"\s{0,4}[%％]", text[match.end():match.end()+5]):
            try:
                val = str(_number(val) / 100)
            except ValueError:
                pass
        matches.append(val)
        if len(matches) >= 64:
            break
    return matches


def excerpt(stdout):
    # Preserve validated measurements even when normal output is long or redacted.
    metrics = _parsed(stdout)
    if not metrics:
        return clean(stdout, 16384)
    rest = "\n".join(line for line in stdout.splitlines() if not line.startswith(_MARK))
    return (_MARK + json.dumps(metrics, ensure_ascii=False) + "\n" + clean(rest, 16384))[:16384].rstrip()


def report_text(files):
    reports = []
    for item in files:
        name = item.get("name")
        if not isinstance(name, str) or "source" in item:
            continue
        value = item.get("content")
        if isinstance(item.get("fill"), dict):
            value = "\n".join(s for s in item["fill"].values() if isinstance(s, str))
        if not isinstance(value, str):
            continue
        if Path(name).suffix.lower() in _REPORT:
            reports.append(value)
    return "\n".join(reports)


def _observed(stdout):
    metrics = _parsed(stdout)
    for key in _LABELS:
        values = _labelled(stdout, key)
        if key not in metrics and len(set(values)) == 1 and _valid(key, values[0]):
            metrics[key] = values[0]
    return metrics


def report_check(files, stdout, problems):
    if problems:
        return "failed"
    text = report_text(files)
    return "passed" if any(_labelled(text, key) for key in _observed(stdout)) else "unmatched"


def review(files, stdout, artifacts, *, required=()):
    """Compare report statements and delivered data to the captured run only."""
    problems = []
    for item in files:
        name, value = item.get("name"), item.get("content")
        if isinstance(name, str) and "source" not in item and isinstance(value, str):
            basename = Path(name).name
            if basename in artifacts and value.encode() != artifacts[basename]:
                problems.append(f"{basename} 与实际产物不一致，请直接引用 source")
    text = report_text(files)
    if not text:
        return problems
    metrics = _observed(stdout)
    for key in required:
        if key not in metrics:
            problems.append(f"实验记录缺少可核对的 {key}，请重新运行实验")
    for key, value in metrics.items():
        stated = _labelled(text, key)
        if any(not _same(key, value, x, report=True) for x in stated):
            problems.append(f"报告 {key} 与实测值 {value} 不符")
        elif not stated and key in required:
            problems.append(f"报告缺少可核对的 {key}，请用指标名称=实测值标注")
    return problems
