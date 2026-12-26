"""
Main CLI Entry for Shenzhen University Changke Fetcher (深圳大学荔园畅课资料拉取软件)
"""
import argparse
from contextlib import nullcontext, redirect_stderr, redirect_stdout
import json
import os
import re
import stat
import sys
from pathlib import Path


_ACCOUNT = r"[1-9][0-9]{0,18}"
_TASK = re.compile(f"{_ACCOUNT}-{_ACCOUNT}")
_TASK_STATUSES = {"pending", "ready", "error", "blocked", "generated", "inactive", "uncertain",
                  "submitting", "submitted"}
_JOB_STATUSES = {"queued", "running", "paused", "failed", "done", "stale"}
_STAGES = {"等待开始", "核对资料", "准备输入", "生成方案", "执行实验", "修复实验", "生成交付", "独立验证", "核对报告", "修正报告", "排版检查", "已完成"}


class _StatusError(ValueError):
    def __init__(self, code, text):
        super().__init__(text)
        self.code = code


def get_authenticated_session(**kwargs):
    # --status must be usable without starting browser or credential handling.
    from auth import get_authenticated_session as authenticate
    return authenticate(**kwargs)


def _directory(value, *, offline=False):
    if value or os.getenv("CHANGKE_DOWNLOAD_DIR"):
        return Path(value or os.environ["CHANGKE_DOWNLOAD_DIR"]).expanduser()
    if offline:
        # Importing config initializes writable paths and probes the credential
        # directory. Only search existing download roots in a status process.
        project = Path(__file__).resolve().parent
        candidates = [project / "downloads"]
        if getattr(sys, "frozen", False) and os.name == "nt":
            candidates.append(Path(sys.executable).resolve().parent / "app" / "downloads")
        candidates.extend((Path.home() / "Downloads" / "荔园畅课下载", Path.home() / "Changke_Downloads"))
        existing = list(dict.fromkeys(p for p in candidates if (p / "待办作业").is_dir()))
        if not existing:
            raise FileNotFoundError()
        if len(existing) > 1:
            raise _StatusError("directory_required", "检测到多个待办目录，请通过 --dir 指定下载目录。")
        return existing[0]
    from config import DEFAULT_DOWNLOAD_DIR
    return DEFAULT_DOWNLOAD_DIR


def _summary(key, task, job):
    # The queue also has private inputs, filenames, model labels and experiment logs.
    # Only enumerate known values; a corrupted local index must not print arbitrary text.
    if not _TASK.fullmatch(key) or not isinstance(task, dict) or task.get("id", key) != key:
        raise ValueError("本地任务编号无效。")
    kind = task.get("kind")
    status = task.get("status")
    if status in ("review", "simulated"):
        status = "generated"
    attempt = job.get("attempt", 0)
    summary = {
        "id": key,
        "type": kind if kind in ("homework", "exam", "quiz", "test", "discussion", "survey") else "other",
        "status": status if status in _TASK_STATUSES else "unknown",
        "job_status": job["status"] if job.get("status") in _JOB_STATUSES else None,
        "stage": job["stage"] if job.get("stage") in _STAGES else None,
        "attempt": attempt if type(attempt) is int and attempt >= 0 else 0,
        "resumable": job.get("resumable") is True,
        "can_reuse": job.get("can_reuse") is True,
    }
    runs = job.get("runs", task.get("runs"))
    if isinstance(runs, list):
        last = next((r for r in reversed(runs) if isinstance(r, dict)
                     and r.get("kind") in ("check", "experiment", "unavailable")), {})
        trials, report = last.get("trials"), last.get("report_check")
        if (isinstance(trials, list) and trials) or report in ("passed", "failed", "unmatched"):
            trials = trials if isinstance(trials, list) else []
            summary["verification"] = dict(
                passed=sum(isinstance(t, dict) and t.get("passed") is True for t in trials),
                total=len(trials), report=report if report in ("passed", "failed", "unmatched") else None)
    return summary


def _summaries(root, tasks, selected):
    from homework_jobs import Store
    if not isinstance(tasks, dict):
        raise ValueError("本地待办记录损坏。")
    if selected and selected not in tasks:
        raise _StatusError("task_not_found", "本地未找到该任务。")
    jobs = {row["id"]: row for row in Store(root).public(tasks)}
    return [_summary(key, task, jobs.get(key, {})) for key, task in tasks.items()
            if not selected or key == selected]


def _check_path(path, *, file=False):
    info = path.lstat()
    valid = (stat.S_ISREG(info.st_mode) and info.st_nlink == 1) if file else stat.S_ISDIR(info.st_mode)
    if not valid or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise ValueError("本地待办目录或索引无效，请检查是否含有链接。")


def _offline_root(directory, account):
    # Do not construct HomeworkWorkflow: its constructor creates directories
    # and may recover interrupted jobs. Check for junctions as well as symlinks.
    base = directory.absolute() / "待办作业"
    if ".." in base.parts:
        raise ValueError("资料目录不允许包含上级路径。")

    for part in (*reversed(base.parents), base):
        _check_path(part)
    if account is None:
        accounts = [p.name for p in base.iterdir() if re.fullmatch(_ACCOUNT, p.name)]
        if not accounts:
            raise FileNotFoundError()
        if len(accounts) != 1:
            raise _StatusError("account_required", "检测到多个账号，请通过 --account 指定账号编号。")
        account = accounts[0]
    root = base / account
    _check_path(root)
    return root.resolve()


def _offline_status(directory, account, selected):
    root = _offline_root(directory, account)
    index = root / ".tasks.json"
    _check_path(index, file=True)
    try:
        _check_path(root / ".jobs.json", file=True)
    except FileNotFoundError:
        pass
    state = json.loads(index.read_text(encoding="utf-8"))
    if not isinstance(state, dict):
        raise ValueError("本地待办记录损坏。")
    return _summaries(root, state.get("tasks"), selected)


def _usage_command(args, pricing):
    import homework_usage
    root = _offline_root(_directory(args.dir, offline=True), args.account)
    if pricing:
        try:
            totals = homework_usage.set_price(root, args.engine, args.model or "", args.input_price, args.output_price)
        except ValueError as exc:
            raise _StatusError("invalid_price", str(exc)) from None
    else:
        totals = homework_usage.summary(root, args.usage)
    if totals["warning"]:
        raise _StatusError("usage_incomplete", totals["warning"])
    if args.usage and not totals["tasks"]:
        raise _StatusError("usage_not_found", "本地没有此任务的用量记录。")
    if args.json:
        return dict(ok=True, action="usage", usage=totals)

    def line(name, row):
        if not row["calls"]:
            print(name, "· 暂无调用")
            return
        known = row["calls"] - row["unknown_calls"]
        fields = [name, f'{row["calls"]} 次']
        if known:
            fields.append(f'输入 {row["input_tokens"]:,} / 输出 {row["output_tokens"]:,} Token')
        if known > row["unpriced_calls"]:
            fields.append(f'估算小计 {row["cost"]:.12f}'.rstrip("0").rstrip(".") + " 元")
        if row["unknown_calls"]:
            fields.append(f'用量未知 {row["unknown_calls"]} 次')
        if row["unpriced_calls"]:
            fields.append(f'无单价 {row["unpriced_calls"]} 次')
        print(" · ".join(fields))

    if pricing:
        print("已清除单价。" if args.clear_price else "已保存单价，历史估算已更新。")
    line(args.usage or "账号累计", totals)
    for row in totals["models"]:
        label = row["engine"] + " / " + (row["model"] or "CLI 默认模型")
        if row["input_price"] is not None:
            label += f'（每百万 Token 输入 {row["input_price"]} 元，输出 {row["output_price"]} 元）'
        line(label, row)
    if not args.usage:
        for row in totals["tasks"]:
            line("连接测试" if row["task_id"] == "probe" else row["task_id"], row)


def _lab_command(args):
    import homework_environment
    action = "prepare-lab" if args.prepare_lab else "check-lab"
    inspect = homework_environment.prepare if args.prepare_lab else homework_environment.diagnose
    info = inspect(image=args.lab_image)
    if args.json:
        return dict(ok=info["ready"], action=action, lab=info,
                    **({} if info["ready"] else {"error": "lab_unavailable"}))
    print(info["message"])
    if info["runtime"]:
        print("实验环境", info["runtime"], info["image"])
    if info["commands"]:
        print("已验证命令", "、".join(f'{cmd} {info["versions"][cmd]}' for cmd in info["commands"]))
    if info["packages"]:
        print("可用模块", "、".join(info["packages"]))
    if not info["ready"]:
        raise SystemExit(1)
    print("工作台可在「AI 设置」中启用。命令行仅检查或准备环境，不修改账号配置。")


def parse_selection(input_str: str, max_count: int) -> list[int]:
    """解析用户输入的数字选择，支持 '1,3,5-7'，回车或 'a' 代表全部"""
    input_str = input_str.strip().lower()
    if not input_str or input_str in ["a", "all"]:
        return list(range(1, max_count + 1))

    selected = set()
    for part in input_str.split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            try:
                s, e = part.split("-", 1)
                selected.update(range(max(1, int(s)), min(max_count, int(e)) + 1))
            except ValueError:
                pass
        elif part.isdigit():
            val = int(part)
            if 1 <= val <= max_count:
                selected.add(val)

    return sorted(list(selected))


def main():
    if "--json" not in sys.argv[1:]:
        return _main()
    # Suppress all nested progress, including argparse's verbatim argument
    # echo and library diagnostics. Only write our own one-line result.
    code = 0
    with open(os.devnull, "w", encoding="utf-8") as sink, redirect_stdout(sink), redirect_stderr(sink):
        try:
            result = _main()
            code = 0 if result["ok"] else 1
        except SystemExit as exc:
            code = 2 if exc.code in (0, 2) else 1
            result = {"ok": False, "error": "invalid_arguments" if code == 2 else "operation_failed"}
        except Exception:
            code = 1
            result = {"ok": False, "error": "operation_failed"}
    print(json.dumps(result, ensure_ascii=True, separators=(",", ":")))
    if code:
        raise SystemExit(code)


def _main():
    parser = argparse.ArgumentParser(
        allow_abbrev=False,
        description="荔园畅课助手 · 作业工作台与资料下载",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
示例:
  python3 main.py                         # 交互式引导模式
  python3 main.py --all                   # 自动全选并拉取全部课程课件与作业
  python3 main.py -d /path/to/my_courses  # 指定存储目录
  python3 main.py --course-ids 31761      # 仅下载指定课程 ID
  python3 main.py --relogin               # 强制重新唤起登录
  python3 main.py --status --json         # 只读查询本地任务和队列
  python3 main.py --usage --json          # 只读查询本地用量与费用估算
  python3 main.py --check-lab --json      # 离线检查实验环境
  python3 main.py --prepare-lab           # 准备容器，缺少标准镜像时联网构建
  python3 main.py --resume 123-456        # 使用原模型继续任务
        """,
    )
    parser.add_argument("-d", "--dir", type=str, default=None, help="下载保存目录，默认使用工作台下载目录")
    parser.add_argument("--relogin", action="store_true", help="强制重新弹出登录界面")
    parser.add_argument("--all", action="store_true", help="自动全选所有课程执行下载")
    parser.add_argument("--course-ids", type=str, default=None, help="指定下载的课程ID列表，逗号分隔，例如: 31761,31762")
    parser.add_argument("--no-courseware", action="store_true", help="不下载课件")
    parser.add_argument("--no-homework", action="store_true", help="不下载作业")
    todos = parser.add_mutually_exclusive_group()
    todos.add_argument("--todos", action="store_true", help="只读同步待办、附件及相关课程资料，不调用 AI")
    todos.add_argument("--prepare", action="store_true", help="同步并生成所有待生成作业，不提交")
    todos.add_argument("--generate", metavar="课程ID-活动ID", help="只生成指定的已同步作业，不提交")
    todos.add_argument("--status", nargs="?", const="", metavar="课程ID-活动ID", help="离线查看本地作业和队列状态")
    todos.add_argument("--usage", nargs="?", const="", metavar="课程ID-活动ID", help="查看账号或单题用量与估算费用")
    parser.add_argument("--input-price", help="配合 --usage 设置每百万输入 Token 单价（元）")
    parser.add_argument("--output-price", help="配合 --usage 设置每百万输出 Token 单价（元）")
    parser.add_argument("--clear-price", action="store_true", help="配合 --usage 清除该模型的单价")
    todos.add_argument("--resume", metavar="课程ID-活动ID", help="使用原模型从已保存的阶段继续生成")
    todos.add_argument("--reuse", metavar="课程ID-活动ID", help="复用已核对的实验结果重新撰写报告")
    todos.add_argument("--test-engine", action="store_true", help="用合成数据实际生成并核对报告，不连接畅课")
    todos.add_argument("--check-lab", action="store_true", help="离线检测实验环境，不执行用户工程")
    todos.add_argument("--prepare-lab", action="store_true", help="准备实验环境，缺少标准镜像时联网构建")
    parser.add_argument("--lab-image", help="检测或准备指定本地镜像，也可选 Linux 的 local-python")
    parser.add_argument("--account", help="离线查询或记录连接测试用量时的本地账号编号")
    parser.add_argument("--json", action="store_true", help="输出单个 JSON 对象，隐藏进度和私人内容")
    parser.add_argument("--engine", choices=("codex", "api", "deepseek", "gemini", "antigravity"),
                        help="仅为本次生成指定引擎")
    parser.add_argument("--model", help="本次使用的模型名称")
    parser.add_argument("--effort", help="推理强度，如 medium、high，以所选模型支持为准")
    parser.add_argument("--feedback", help="单次 --generate 或 --reuse 的补充要求")

    parser.add_argument("--confirm-transcription", action="store_true", help="已核对全部图片或扫描件，并在 --feedback 中补足要求")
    args = parser.parse_args()
    if args.check_lab or args.prepare_lab:
        allowed = {"check_lab", "prepare_lab", "lab_image", "json"}
        if any(key not in allowed and value != parser.get_default(key) for key, value in vars(args).items()):
            parser.error("实验环境命令只能配合 --lab-image 和 --json 使用")
        if args.lab_image is not None:
            from homework_lab import validate_image
            try:
                validate_image(args.lab_image)
            except ValueError as exc:
                parser.error(str(exc))
        return _lab_command(args)
    if args.lab_image is not None:
        parser.error("--lab-image 仅用于 --check-lab 或 --prepare-lab")
    offline = args.status is not None or args.usage is not None
    if args.account is not None and (not (offline or args.test_engine) or not re.fullmatch(_ACCOUNT, args.account)):
        parser.error("--account 仅用于 --status、--usage 或 --test-engine，请填写有效账号编号")
    if offline and args.relogin:
        parser.error("离线命令不可与 --relogin 一起使用")
    if args.usage and args.usage != "probe" and not _TASK.fullmatch(args.usage):
        parser.error("请填写完整的课程ID-活动ID，或用 probe 查询连接测试")
    prices = args.input_price is not None or args.output_price is not None
    pricing = prices or args.clear_price
    if pricing:
        if (args.usage != "" or not args.engine or (not args.model and args.engine != "codex")
                or args.effort is not None):
            parser.error("设置单价请使用 --usage --engine 引擎 --model 型号，不可限定单题或强度")
        if prices and (args.clear_price or not args.input_price or not args.output_price):
            parser.error("请同时提供两项单价，或单独使用 --clear-price 清除单价")
    for value in (args.generate, args.resume, args.reuse, args.status or None):
        if value is not None and not _TASK.fullmatch(value):
            parser.error("请填写完整的课程ID-活动ID")
    single = args.generate or args.resume or args.reuse
    action = ("usage" if args.usage is not None else "status" if offline else
              "generate" if args.generate else "resume" if args.resume else
              "reuse" if args.reuse else "todos" if args.todos else "prepare" if args.prepare else
              "test-engine" if args.test_engine else "")
    if args.json and not action:
        parser.error("--json 请配合作业、状态查询或引擎测试命令使用")
    if args.confirm_transcription and not (args.generate and (args.feedback or "").strip()):
        parser.error("--confirm-transcription 需要与 --generate 及非空 --feedback 一起使用")
    if args.no_courseware and args.no_homework:
        parser.error("请至少保留一种下载内容")
    if args.course_ids is not None:
        ids = [s.strip() for s in args.course_ids.split(",")]
        if args.all or any(not (v.isascii() and v.isdecimal() and len(v) <= 19 and int(v) > 0) for v in ids):
            parser.error("请仅用逗号分隔有效课程编号，且不要同时指定 --all")
        specified_ids = {int(v) for v in ids}
    if (args.all or args.course_ids or args.no_courseware or args.no_homework) and action:
        parser.error("资料下载参数无法限定作业生成范围，请分开执行")
    options = args.model is not None or args.effort is not None
    if (args.engine or options) and not (args.prepare or args.generate or args.test_engine or pricing):
        parser.error("--engine、--model、--effort 请配合 --prepare、--generate 或 --test-engine 使用")
    if args.feedback is not None and not (args.generate or args.reuse):
        parser.error("--feedback 仅与 --generate 或 --reuse 一起使用")
    if offline:
        try:
            if args.usage is not None:
                return _usage_command(args, pricing)
            rows = _offline_status(_directory(args.dir, offline=True), args.account, args.status)
        except _StatusError as exc:
            if args.json:
                return dict(ok=False, action=action, error=exc.code)
            sys.exit(str(exc))
        except FileNotFoundError:
            if args.json:
                return dict(ok=False, action=action, error="index_not_found")
            sys.exit("没有找到本地任务，请检查下载目录、账号或先同步待办。")
        except (OSError, LookupError, TypeError, ValueError, RuntimeError, AttributeError):
            if args.json:
                return dict(ok=False, action=action, error="invalid_index")
            sys.exit("无法读取本地任务或队列，请检查目录与索引。")
        if args.json:
            return dict(ok=True, action=action, tasks=rows)
        for row in rows:
            summary = row.get("verification")
            details = ""
            if summary:
                report = {"passed":"一致", "failed":"不符", "unmatched":"无可核对指标"}.get(summary["report"], "未核对")
                count = f'{summary["passed"]}/{summary["total"]}' if summary["total"] else "未匹配"
                details = f"独立验证 {count} · 报告{report}"
            print(row["id"], row["status"], row["job_status"] or "未入队", row["stage"] or "",
                  "可继续" if row["resumable"] else "", "可复用" if row["can_reuse"] else "", details)
        if not rows:
            print("当前没有本地任务。")
        return
    if action:
        from homework_lms import HomeworkLMS
        from homework_workflow import HomeworkWorkflow, message
        try:
            state = {}
            if not args.test_engine:
                api = HomeworkLMS(get_authenticated_session(force_relogin=args.relogin))
                directory = _directory(args.dir)
                flow = HomeworkWorkflow(api, api.account(), directory, progress=print)
                state = flow.state
                # A command-line choice applies only to this invocation.
                flow.use_task_ai = not (args.engine or options)
            engine = "off"
            if single:
                task = flow.state["tasks"].get(single)
                if not task:
                    sys.exit("未找到该作业，请先用 --todos 同步并核对编号。")
            if args.prepare or args.generate or args.test_engine:
                import homework_ai
                import homework_codex
                import homework_deepseek
                import homework_engines
                import homework_gemini
                import homework_models
                import homework_preferences
                engine = args.engine or ("codex" if args.test_engine else state.get("engine"))
                # Model IDs and reasoning levels are provider-specific. A level alone
                # must never redirect assignment data to a different service.
                if args.generate and not args.engine and task.get("ai_override"):
                    override = homework_preferences.choice(task["ai_override"])
                    engine = override["engine"]
                    # An empty task-level API model inherits the account model
                    # before consulting the environment. Effort remains task-specific.
                    selected = override["model"] or (state.get("api_model", "") if engine == "api" else "")
                    state = {**state, engine + "_model": selected, engine + "_effort": override["effort"]}
                elif options and not args.engine and not args.test_engine:
                    if args.prepare and any(t.get("ai_override") and t.get("can_generate")
                                            for t in state["tasks"].values()):
                        parser.error("存在任务专属模型，批量覆盖模型或强度时请用 --engine 指定本次引擎")
                    if state.get("smart_routing") is True:
                        allowed = state.get("route_engines", [])
                        if engine == "off" or len(allowed) != 1 or allowed[0] not in homework_engines.ENGINES:
                            parser.error("智能路由未确定唯一引擎，指定模型或强度时请同时指定 --engine")
                        engine = allowed[0]
                    elif engine == "off" and args.model:
                        # Preserve the original single-provider --model shorthand.
                        engine = "codex"
                if engine is None:
                    engine = "api" if state.get("api_model") or homework_ai.ai_model() else "codex"
                model = effort = ""
                key = None
                if (not args.test_engine and flow.use_task_ai and state.get("smart_routing") is True
                        and engine != "off" and not (args.generate and task.get("ai_override"))):
                    from homework_service import cli_routing
                    flow.desktop_settings = cli_routing(state)
                    if not flow.desktop_settings(state)["route_ready"]:
                        sys.exit("允许使用的引擎均未就绪，请检查智能路由设置。")
                    print("已按本机路由设置为每个任务单独选用引擎。")
                elif engine == "codex":
                    ready, status = homework_codex.detect()
                    if not ready:
                        sys.exit(status)
                    if args.model is not None:
                        model, effort = args.model, args.effort or ""
                    else:
                        model, effort = homework_models.settings(state)
                        if args.effort is not None:
                            effort = args.effort
                    models, note = homework_models.catalog() if model else ([], "")
                    if note:
                        print(note)
                    model, effort = homework_models.validate(model, effort, models)
                    if not args.test_engine:
                        flow.codex_override = model, effort
                    print("本次生成引擎", homework_codex.label(model, effort))
                elif engine in homework_engines.NAMES:
                    if args.model is not None:
                        model, effort = args.model, args.effort or ""
                    else:
                        model, effort = homework_engines.settings(engine, state)
                        if args.effort is not None:
                            effort = args.effort
                    model, effort = homework_engines.validate(engine, model, effort)
                    if engine == "deepseek":
                        key = homework_deepseek.key()
                        if not key and not args.json and sys.stdin.isatty():
                            from getpass import getpass
                            key = homework_deepseek.key(getpass("DeepSeek API Key（仅本次使用）: "))
                        if not key:
                            sys.exit("请设置 DEEPSEEK_API_KEY 或使用工作台填写。")
                    else:
                        if engine == "antigravity":
                            import homework_antigravity
                            ready, status = homework_antigravity.detect()
                        else:
                            ready, status = homework_gemini.detect()
                        if not ready:
                            sys.exit(status)
                    if not args.test_engine:
                        flow.engine_override = model, effort
                        flow.deepseek_key = key
                    print("本次生成引擎", homework_engines.label(engine, model, effort))
                elif engine == "api":
                    model = args.model if args.model is not None else state.get("api_model")
                    effort = args.effort if args.effort is not None else (
                        "" if args.model is not None else state.get("api_effort", ""))
                    model, effort = homework_preferences.api_choice(model or homework_ai.ai_model(), effort)
                    if not model or not homework_ai._endpoint():
                        sys.exit("请指定兼容 API 地址和模型。")
                    if not args.test_engine:
                        flow.api_override = model, effort
                    print("本次生成引擎", model, effort)
                else:
                    sys.exit("当前生成引擎未启用或配置不完整，可指定 --engine codex。")
            if args.test_engine:
                import homework_usage
                scope = nullcontext()
                if args.account:
                    scope = homework_usage.track(_offline_root(_directory(args.dir, offline=True), args.account), "probe")
                with scope:
                    print(homework_engines.test_engine(engine, model, effort, api_key=key, progress=print))
                if args.json:
                    return dict(ok=True, action=action, engine=engine)
                return
            if single:
                flow.run("generate_text" if args.confirm_transcription else action, single,
                         task["version"], args.feedback or "", engine=engine)
                tasks = [flow.state["tasks"][single]]
            else:
                flow.run("sync", prepare=args.prepare, engine=engine)
                tasks = flow.state["tasks"].values()
            failed = any(task.get("status") == "error" or task.get("sync_error") or
                         (single and (task.get("status") == "blocked" or task.get("last_error")))
                         for task in tasks)
            if args.prepare:
                # An unrelated paused job is useful to report, but only the
                # current batch should affect this command's exit code.
                failed = failed or any(row.get("group") == flow.group and row.get("status") != "done"
                                       for row in flow.jobs.read().values())
            if args.json:
                rows = _summaries(flow.root, flow.state["tasks"], single)
                if single:
                    failed = failed or any(row["job_status"] in ("paused", "failed") for row in rows)
                return dict(ok=not failed, action=action, tasks=rows, **({"error": "incomplete"} if failed else {}))
            for task in tasks:
                print(f"[{task['status']}] {task['id']}  {task['course']} · {task['title']}  {task['message']}")
            print(f"本地目录 {flow.root}")
            if failed:
                sys.exit(1)
        except Exception as exc:
            sys.exit(message(exc))
        return

    from config import DEFAULT_DOWNLOAD_DIR
    from runner import run_pipeline
    from tronclass_client import Course, TronClassClient
    print("\n" + "#" * 68)
    print("    荔园畅课助手 · 资料下载")
    print("#" * 68)

    # 1. 确定下载目录
    if args.dir:
        download_dir = Path(args.dir).expanduser().resolve()
    elif args.all or args.course_ids:
        download_dir = DEFAULT_DOWNLOAD_DIR.resolve()
    else:
        user_input_dir = input(f"\n[1] 请输入资料下载保存目录（直接回车使用默认: {DEFAULT_DOWNLOAD_DIR}）: ").strip()
        if user_input_dir:
            download_dir = Path(user_input_dir).expanduser().resolve()
        else:
            download_dir = DEFAULT_DOWNLOAD_DIR.resolve()

    print(f"-> 下载目标根目录设定为: {download_dir}")

    # 2. 身份验证
    print("\n[2] 检查登录状态...")
    try:
        session = get_authenticated_session(force_relogin=args.relogin)
    except Exception:
        sys.exit("登录未完成，请检查认证浏览器与网络。")

    # 3. 获取所有课程列表
    print("\n[3] 正在拉取已选课程列表...")
    client = TronClassClient(session)
    try:
        courses = client.get_enrolled_courses()
    except Exception:
        sys.exit("课程列表读取失败，请检查登录状态和网络。")

    if not courses:
        print("未获取到已选课程，请检查账号与课程列表。")
        sys.exit(1)

    # 4. 筛选目标课程
    target_courses: list[Course] = []
    if args.course_ids:
        target_courses = [c for c in courses if c.course_id in specified_ids]
        if len(target_courses) != len(specified_ids):
            sys.exit("部分课程编号未在当前账号的课程列表中找到，已停止下载。")
    elif args.all:
        target_courses = courses
    else:
        print(f"\n成功获取到 {len(courses)} 门课程:")
        for idx, c in enumerate(courses, 1):
            info = f"ID: {c.course_id}"
            if c.course_code:
                info += f", 编号: {c.course_code}"
            if c.semester:
                info += f", {c.semester}"
            print(f"  [{idx:2d}] {c.name} ({info})")

        sel_prompt = f"\n请输入要抓取的课程序号（支持多选如 1,3-5，直接回车全选 1-{len(courses)}）: "
        sel_str = input(sel_prompt).strip()
        indices = parse_selection(sel_str, len(courses))
        target_courses = [courses[i - 1] for i in indices]

    if not target_courses:
        print("未选择任何课程，程序退出。")
        sys.exit(0)

    # 5. 确定下载范围（课件/作业）
    include_cw = not args.no_courseware
    include_hw = not args.no_homework

    if not args.all and not args.course_ids and not args.no_courseware and not args.no_homework:
        if sys.stdin.isatty():
            print("\n[4] 选择抓取内容范围:")
            print("  [1] 课件 + 作业 (推荐默认)")
            print("  [2] 仅课件 PPT/文档")
            print("  [3] 仅作业附件")
            scope_choice = input("请选择 (直接回车默认 1): ").strip()
            if scope_choice == "2":
                include_cw = True
                include_hw = False
            elif scope_choice == "3":
                include_cw = False
                include_hw = True

    # 6. 运行抓取流水线
    try:
        profile = client.get_current_user() or {}
    except Exception:
        sys.exit("未能确认当前账号，已暂停下载。")
    if not profile.get("id"):
        sys.exit("未能确认当前账号，已暂停下载。")
    if not run_pipeline(
        session=session,
        account=profile["id"],
        download_dir=download_dir,
        target_courses=target_courses,
        include_courseware=include_cw,
        include_homework=include_hw,
    ):
        sys.exit(1)


if __name__ == "__main__":
    main()
