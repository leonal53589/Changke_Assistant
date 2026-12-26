"""Bounded model turns for APIs and Gemini. Model output is data, never a shell command."""
import base64
from hashlib import sha256
import os
from pathlib import Path

from homework_evidence import clean, run_record
from homework_lab import prepare_inputs, validate_project
from homework_skill import writing_stage


def check(cancel):
    if cancel and cancel.is_set():
        from homework_codex import Cancelled
        raise Cancelled()


def _project(request):
    if "python" in request:
        return {"command": "python", "entry": "main.py", "files": {"main.py": request["python"]}}
    return request["project"]


def _execute(request, inputs, image, run_lab, run_project):
    project = _project(request)
    validate_project(project, inputs)
    opts = {} if image is None else {"image": image}
    if "python" in request:
        raw = run_lab(request["python"], inputs, **opts)
    else:
        raw = run_project(project, inputs, **opts)
    cmd = project["command"]
    attempted = raw.get("attempted", True)
    output = clean(raw["stdout"], 16384)
    error = clean(raw["error"], 16384)
    code = raw.get("exit_code")
    record = run_record(cmd, "experiment" if attempted else "unavailable", cmd + " " + project["entry"],
                        "\n".join(filter(None, [output, error])), code, ok=raw["ok"])
    artifacts = {name: base64.b64encode(data).decode("ascii") for name, data in raw.get("artifacts", {}).items()}
    evidence = dict(project=project, source=project["files"][project["entry"]], stdout=output, error=error,
                    attempted=attempted, exit_code=code, ok=record["verified"], artifacts=list(artifacts))
    return dict(experiment=evidence, artifacts=artifacts), record


def draft(task, materials, checks, ask, *, probe, job, image, repairs, cancel, run_lab, run_project):
    def stage(name, **changes):
        check(cancel)
        if job:
            job.stage(name, **changes)

    stage("准备输入")
    enabled = not probe and bool(os.getenv("CHANGKE_LAB_IMAGE", "").strip() if image is None else image)
    inputs = {}
    if enabled:
        inputs, sources, issues = prepare_inputs(materials)
        if issues:
            raise ValueError("实验数据未能完整装入，已暂停。" + " ".join(issues)[:300])
        task.update(lab_inputs=list(inputs), lab_sources=sources)
        # Show the actual runtime names and first few rows after workbook conversion.
        samples = {k: v[:768].decode("utf-8-sig", errors="replace") for k, v in inputs.items()
                   if Path(k).suffix.lower() in {".csv", ".tsv"} and "-sheet-" in k}
        if samples:
            task["lab_samples"] = {k: clean(v, 768) for k, v in samples.items()}
        if job:
            manifest = [dict(name=k, size=len(v), source=sources[k], sha256=sha256(v).hexdigest())
                        for k, v in inputs.items()]
            if job.row.get("experiment") and job.row["inputs"] != manifest:
                raise ValueError("实际装入的数据已变化，不能继续原实验。")
            job.update(inputs=manifest)
    runs = list(job.row["runs"]) if job else []
    snapshot = job.read("experiment") if job else None
    request = job.read("request") if job else None
    data = job.read("draft") if job else None
    if job and job.row.get("reuse") and job.row.get("retained"):
        task["retained"] = job.read("retained")
    record, artifacts = "", {}
    if snapshot and not snapshot["experiment"]["attempted"] and not request and not data:
        # The container never started. An explicit resume retries the same code locally.
        request = snapshot.get("request")
        if request:
            snapshot = None
    while not data:
        if request:
            if not enabled or sum(r["kind"] == "experiment" for r in runs) > repairs:
                raise ValueError("原有实验请求已超出可运行范围。")
            stage("执行实验")
            snapshot, run = _execute(request, inputs, image, run_lab, run_project)
            if not snapshot["experiment"]["attempted"]:
                snapshot["request"] = request
            runs = (runs + [run])[-12:]
            if job:
                job.checkpoint("experiment", snapshot, runs=runs, request="", verified=run["verified"])
            request = None
        if snapshot:
            evidence = task["experiment"] = snapshot["experiment"]
            repair = (not evidence["ok"] and evidence["attempted"] and type(evidence["exit_code"]) is int
                      and sum(r["kind"] == "experiment" for r in runs) <= repairs)
            step = "repair" if repair else writing_stage(task)
        else:
            step = "probe" if probe else "plan" if enabled else writing_stage(task)
        stage({"repair": "修复实验", "plan": "生成方案"}.get(step, "生成交付"))
        reply = ask(task, stage=step)
        if "project" in reply or "python" in reply:
            if not enabled or step not in ("plan", "repair") or set(reply) not in ({"project"}, {"python"}):
                raise ValueError("此阶段不接受实验请求。")
            validate_project(_project(reply), inputs)
            request = reply
            if job:
                job.checkpoint("request", reply)
        else:
            data = reply
            if job:
                job.checkpoint("draft", data, stage="排版检查")
    if snapshot:
        evidence = task["experiment"] = snapshot["experiment"]
        artifacts = {k: base64.b64decode(v, validate=True) for k, v in snapshot["artifacts"].items()}
        if not evidence["ok"]:
            data["complete"] = False
        status = "运行成功" if evidence["ok"] else "运行未通过"
        checks.append(f"{evidence['project']['command']} 实验{status} · 共 {len(runs)} 次\n{runs[-1]['output'][:600]}")
        record = f"【隔离实验记录】\n{clean(evidence['source'], 65536)}\n【运行输出】\n{runs[-1]['output']}"
    stage("排版检查")
    checks.extend(c.strip() for c in data["checks"] if c.strip())
    return data, record, runs, artifacts


def retain_delivery(data, project, artifacts):
    """Remember verified references only. The experiment already holds the original bytes."""
    refs = []
    for item in data["files"]:
        name, ref = item["name"], item.get("source")
        if not ref and "content" in item:
            # Some providers repeat the tested source inline, including single-file renames.
            candidates = [name] if name in project else list(project) if len(project) == 1 else []
            for path in candidates:
                if (Path(path).suffix.lower() == Path(name).suffix.lower()
                        and project[path].strip() == item["content"].strip()):
                    ref = path
                    break
            if name in artifacts and artifacts[name] == item["content"].encode("utf-8"):
                ref = name
        if ref:
            refs.append({"name": name, "source": ref})
    return dict(files=refs, zip=data.get("zip") or "", has_report=any(
        "source" not in f and Path(f["name"]).suffix.lower() in {".md", ".txt", ".docx", ".pdf"}
        for f in data["files"]))


def merge_delivery(data, retained, project, artifacts):
    """A report rewrite may omit the earlier sources but cannot replace them."""
    pinned = {f["name"]: f for f in retained["files"]}
    additions = []
    for item in data["files"]:
        name = item.get("name")
        if not isinstance(name, str) or name not in pinned:
            additions.append(item)
            continue
        old = pinned[name]
        ref = old["source"]
        original = artifacts[ref] if ref in artifacts else project[ref].encode("utf-8")
        if item != old and not (set(item) == {"name", "content"} and isinstance(item["content"], str)
                                and item["content"].encode("utf-8") == original):
            raise ValueError("复用实验时不能替换已验证的源码或产物，请重新生成。")
    if retained["has_report"] and not any(
            "source" not in f and isinstance(f.get("name"), str)
            and Path(f["name"]).suffix.lower() in {".md", ".txt", ".docx", ".pdf"} for f in additions):
        raise ValueError("复用实验时未收到新的报告，请重试。")
    files = [*pinned.values(), *additions]
    if len(files) > 32:
        raise ValueError("保留原实验文件后超过 32 项，请精简交付内容。")
    return dict(data, files=files, zip=retained["zip"])


def check_sources(files, experiment):
    code = {".py", ".c", ".cpp", ".cc", ".cxx", ".h", ".hpp", ".hh", ".js", ".mjs", ".cjs"}
    scripts = {name: body.strip() for name, body in files.items() if Path(name).suffix.lower() in code}
    if not scripts:
        return True
    if not experiment:
        return False
    actual = {name: text.encode().strip() for name, text in experiment["project"]["files"].items()
              if Path(name).suffix.lower() in code}
    if len(scripts) == len(actual) == 1:
        return list(scripts.values()) == list(actual.values())
    return scripts == actual
