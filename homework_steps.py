"""Bounded model turns for APIs, Gemini and Antigravity. Model output is data, never a shell command."""
import base64
from hashlib import sha256
import os
from pathlib import Path

from homework_evidence import clean, run_record
from homework_lab import prepare_inputs, validate_project
from homework_skill import writing_stage
import homework_verify as verify


def check(cancel):
    if cancel and cancel.is_set():
        from homework_codex import Cancelled
        raise Cancelled()


def _project(request):
    if "python" in request:
        return {"command": "python", "entry": "main.py", "files": {"main.py": request["python"]}}
    return request["project"]


def _execute(request, inputs, image, run_lab, run_project, *, rule=None, cancel=None, stage=None):
    project = _project(request)
    validate_project(project, inputs)
    opts = {} if image is None else {"image": image}
    if cancel is not None:
        opts["cancel"] = cancel

    def execute(files):
        check(cancel)
        if "python" in request:
            return run_lab(request["python"], files, **opts)
        return run_project(project, files, **opts)

    raw = execute(inputs)
    if rule and raw["ok"] and stage:
        stage("独立验证")
    trials = verify.assess(rule, inputs, raw, execute, lambda: check(cancel))
    mismatch = verify.outcome(trials)
    cmd = project["command"]
    attempted = raw.get("attempted", True)
    output = verify.excerpt(raw["stdout"])
    error = clean(mismatch or raw["error"], 16384)
    if any(not t["attempted"] for t in trials):
        attempted = False
    code = raw.get("exit_code")
    record = run_record(cmd, "experiment" if attempted else "unavailable", cmd + " " + project["entry"],
                        "\n".join(filter(None, [error, output])), code, ok=raw["ok"] and not mismatch)
    record["trials"] = trials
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
    rule = verify.infer(task, inputs)
    task.pop("requirements_text", None)  # The same guide is already included in context.
    if enabled:
        task["environment"] = image if image == "local-python" else "container"
    if rule:
        task["verification"] = verify.instruction(rule)
    runs = list(job.row["runs"]) if job else []
    snapshot = job.read("experiment") if job else None
    request = job.read("request") if job else None
    data = job.read("draft") if job else None
    if job and job.row.get("reuse") and job.row.get("retained"):
        task["retained"] = job.read("retained")
    record, artifacts = "", {}
    report_repairs = job.row.get("report_repairs", 0) if job else 0
    spent = max(0, sum(r["kind"] == "experiment" for r in runs) - 1) + report_repairs
    if job:
        spent = job.row.get("repair_attempts", spent)

    def reserve(name):
        # Persist an attempt before dispatch. Interrupted answers may already be billed.
        nonlocal spent
        spent += 1
        stage(name, repair_attempts=spent)

    if snapshot and not snapshot["experiment"]["attempted"] and not request:
        # The container never started. An explicit resume retries the same code locally.
        request = snapshot.get("request")
        if request:
            snapshot = data = None
    while not data:
        if request:
            if not enabled or sum(r["kind"] == "experiment" for r in runs) > repairs:
                raise ValueError("原有实验请求已超出可运行范围。")
            stage("执行实验")
            snapshot, run = _execute(request, inputs, image, run_lab, run_project,
                                     rule=rule, cancel=cancel, stage=stage)
            if not snapshot["experiment"]["attempted"]:
                snapshot["request"] = request
            runs = (runs + [run])[-12:]
            if job:
                job.checkpoint("experiment", snapshot, runs=runs, request="", draft="", verified=run["verified"])
            request = None
        if snapshot:
            evidence = task["experiment"] = snapshot["experiment"]
            if not evidence["attempted"]:
                # No evidence for the author yet. Resume starts with this exact project.
                data = dict(complete=False, files=[], checks=["请先处理环境提示，再从断点继续。"])
                break
            repair = not evidence["ok"] and type(evidence["exit_code"]) is int and spent < repairs
            step = "repair" if repair else writing_stage(task)
        else:
            step = "probe" if probe else "plan" if enabled else writing_stage(task)
        if step == "repair" or task.get("project_needed"):
            reserve("修复实验")
        else:
            stage("生成方案" if step == "plan" else "生成交付")
        reply = ask(task, stage=step)
        task.pop("project_needed", None)
        if "project" in reply or "python" in reply:
            if not enabled or step not in ("plan", "repair") or set(reply) not in ({"project"}, {"python"}):
                raise ValueError("此阶段不接受实验请求。")
            validate_project(_project(reply), inputs)
            request = reply
            if job:
                job.checkpoint("request", reply)
        elif rule and not snapshot and spent < repairs:
            task["project_needed"] = "未收到可执行项目。先返回完整 project，独立验证完成后再写报告。"
        else:
            data = reply
            if rule and not snapshot:
                data["complete"] = False
                data["checks"].append("没有收到可运行工程，无法独立验证这份实验。")
            if job:
                job.checkpoint("draft", data, stage="排版检查")
    if snapshot:
        evidence = task["experiment"] = snapshot["experiment"]
        artifacts = {k: base64.b64decode(v, validate=True) for k, v in snapshot["artifacts"].items()}
        if not evidence["ok"]:
            data["complete"] = False
        else:
            stage("核对报告")
            # Revisions only rewrite the delivery. Never replay the successful program.
            while True:
                project = evidence["project"]["files"]
                checked = (merge_delivery(data, task["retained"], project, artifacts)
                           if "retained" in task else data)
                problems = verify.review(checked["files"], evidence["stdout"], artifacts,
                                         required=rule["metrics"] if rule else ())
                problems.extend(_delivery_issues(checked, project, artifacts, evidence))
                if not verify.report_text(data["files"]) and (
                        task.get("retained", {}).get("has_report")
                        or rule and rule.get("report")):
                    problems.append("交付中缺少报告，请附上基于原始输入实测值的报告。")
                runs[-1]["report_check"] = verify.report_check(data["files"], evidence["stdout"], problems)
                if job:
                    job.update(runs=runs)
                if not problems:
                    break
                if spent >= repairs:
                    data["complete"] = False
                    checks.extend(problems)
                    break
                reserve("修正报告")
                pinned = retain_delivery(data, project, artifacts)
                task.update(report_issues=problems, previous_delivery=data)
                revised = ask(task, stage=writing_stage(task))
                if "python" in revised or "project" in revised:
                    raise ValueError("核对报告时不能重新申请运行。")
                report_repairs += 1
                # Keep tested files even if the author returns only corrected prose.
                present = {i.get("name") for i in revised["files"] if isinstance(i.get("name"), str)}
                missing = [f for f in pinned["files"] if f["name"] not in present]
                if len(missing) + len(revised["files"]) > 32:
                    raise ValueError("修正报告后文件超过 32 项，请精简交付内容。")
                revised["files"].extend(missing)
                if pinned["zip"]:
                    revised["zip"] = pinned["zip"]
                data = revised
                if job:
                    job.checkpoint("draft", data, report_repairs=report_repairs)
            if report_repairs:
                checks.append(f"按实测结果尝试修正报告 {report_repairs} 次，未重新执行实验。")
            if runs[-1].get("trials"):
                labels = "、".join(t["label"] for t in runs[-1]["trials"])
                checks.append(f"程序通过三组独立验证（{labels}）。")
            else:
                checks.append("已检查运行结果。未匹配独立数值验证规则，请核对结论。")
        status = "运行成功" if evidence["ok"] else "运行未通过"
        checks.insert(0, f"{evidence['project']['command']} 实验{status} · 共 {len(runs)} 次\n{runs[-1]['output'][:600]}")
        record = f"【隔离实验记录】\n{clean(evidence['source'], 65536)}\n【运行输出】\n{runs[-1]['output']}"
    stage("排版检查")
    checks.extend(c.strip() for c in data["checks"] if c.strip())
    return data, record, runs, artifacts


def retain_delivery(data, project, artifacts):
    """Remember verified references only. The experiment already holds the original bytes."""
    refs = []
    for item in data["files"]:
        name, ref = item.get("name"), item.get("source")
        if not isinstance(name, str):
            continue
        if not ref and isinstance(item.get("content"), str):
            # Some providers repeat the tested source inline, including single-file renames.
            candidates = [name] if name in project else list(project) if len(project) == 1 else []
            for path in candidates:
                if (Path(path).suffix.lower() == Path(name).suffix.lower()
                        and project[path].rstrip("\r\n") == item["content"].rstrip("\r\n")):
                    ref = path
                    break
            if name in artifacts and artifacts[name] == item["content"].encode("utf-8"):
                ref = name
        if isinstance(ref, str) and (ref in project or ref in artifacts):
            refs.append({"name": name, "source": ref})
    return dict(files=refs, zip=data.get("zip") or "", has_report=any(
        "source" not in f and isinstance(f.get("name"), str) and Path(f["name"]).suffix.lower() in {".md", ".txt", ".docx", ".pdf"}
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


def _delivery_issues(data, project, artifacts, evidence):
    files = {}
    for item in data["files"]:
        name, ref = item.get("name"), item.get("source")
        if not isinstance(name, str):
            continue  # Rendering validates malformed names and paths before writing.
        if "source" in item:
            if (not isinstance(ref, str) or Path(name).suffix.lower() != Path(ref).suffix.lower()
                    or ref not in project and ref not in artifacts):
                raise ValueError("请按原扩展名引用本次运行的源文件和产物。")
            if ref in project:
                files[name] = project[ref].encode()
        elif isinstance(item.get("content"), str):
            files[name] = item["content"].encode()
    if not check_sources(files, evidence):
        return ["交付源码与实际运行版本不一致，请按原名引用 source。"]
    return []


def check_sources(files, experiment):
    code = {".py", ".c", ".cpp", ".cc", ".cxx", ".h", ".hpp", ".hh", ".js", ".mjs", ".cjs"}
    scripts = {name: body.rstrip(b"\r\n") for name, body in files.items() if Path(name).suffix.lower() in code}
    if not scripts:
        return True
    if not experiment:
        return False
    actual = {name: text.encode().rstrip(b"\r\n") for name, text in experiment["project"]["files"].items()
              if Path(name).suffix.lower() in code}
    if len(scripts) == len(actual) == 1:
        return (Path(next(iter(scripts))).suffix.lower() == Path(next(iter(actual))).suffix.lower()
                and next(iter(scripts.values())) == next(iter(actual.values())))
    return scripts == actual
