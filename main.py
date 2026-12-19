"""
Main CLI Entry for Shenzhen University Changke Fetcher (深圳大学荔园畅课资料拉取软件)
"""
import argparse
import sys
from pathlib import Path

from auth import get_authenticated_session
from config import DEFAULT_DOWNLOAD_DIR
from runner import run_pipeline
from tronclass_client import Course, TronClassClient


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
    parser = argparse.ArgumentParser(
        description="荔园畅课助手 · 作业工作台与资料下载",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
示例:
  python3 main.py                         # 交互式引导模式
  python3 main.py --all                   # 自动全选并拉取全部课程课件与作业
  python3 main.py -d /path/to/my_courses  # 指定存储目录
  python3 main.py --course-ids 31761      # 仅下载指定课程 ID
  python3 main.py --relogin               # 强制重新唤起登录
        """,
    )
    parser.add_argument("-d", "--dir", type=str, default=None, help=f"下载保存目录（默认: {DEFAULT_DOWNLOAD_DIR}）")
    parser.add_argument("--relogin", action="store_true", help="强制重新弹出登录界面")
    parser.add_argument("--all", action="store_true", help="自动全选所有课程执行下载")
    parser.add_argument("--course-ids", type=str, default=None, help="指定下载的课程ID列表，逗号分隔，例如: 31761,31762")
    parser.add_argument("--no-courseware", action="store_true", help="不下载课件")
    parser.add_argument("--no-homework", action="store_true", help="不下载作业")
    todos = parser.add_mutually_exclusive_group()
    todos.add_argument("--todos", action="store_true", help="只读同步待办、附件及相关课程资料，不调用 AI")
    todos.add_argument("--prepare", action="store_true", help="同步并生成所有待生成作业，不提交")
    todos.add_argument("--generate", metavar="课程ID-活动ID", help="只生成指定的已同步作业，不提交")
    todos.add_argument("--test-engine", action="store_true", help="用合成数据实际生成并核对报告，不连接畅课")
    parser.add_argument("--engine", choices=("codex", "api", "deepseek", "gemini"), help="仅为本次生成指定引擎")
    parser.add_argument("--model", help="本次使用的模型名称")
    parser.add_argument("--effort", help="推理强度，如 medium、high，以所选模型支持为准")
    parser.add_argument("--feedback", help="单次 --generate 的补充要求")

    parser.add_argument("--confirm-transcription", action="store_true", help="已核对全部图片或扫描件，并在 --feedback 中补足要求")
    args = parser.parse_args()
    if args.confirm_transcription and not (args.generate and (args.feedback or "").strip()):
        parser.error("--confirm-transcription 需要与 --generate 及非空 --feedback 一起使用")
    if args.no_courseware and args.no_homework:
        parser.error("请至少保留一种下载内容")
    if args.course_ids is not None:
        ids = [s.strip() for s in args.course_ids.split(",")]
        if args.all or any(not (v.isascii() and v.isdecimal() and len(v) <= 19 and int(v) > 0) for v in ids):
            parser.error("请仅用逗号分隔有效课程编号，且不要同时指定 --all")
        specified_ids = {int(v) for v in ids}
    if (args.all or args.course_ids or args.no_courseware or args.no_homework) and (
            args.todos or args.prepare or args.generate or args.test_engine):
        parser.error("资料下载参数无法限定作业生成范围，请分开执行")
    options = args.model is not None or args.effort is not None
    if args.generate is not None and not args.generate.strip():
        parser.error("请填写完整的课程ID-活动ID")
    if (args.engine or options) and not (args.prepare or args.generate or args.test_engine):
        parser.error("--engine、--model、--effort 请配合 --prepare、--generate 或 --test-engine 使用")
    if args.feedback is not None and not args.generate:
        parser.error("--feedback 仅与 --generate 一起使用")
    if options and args.engine == "api":
        parser.error("兼容 API 的模型由 CHANGKE_AI_MODEL 指定")
    if args.todos or args.prepare or args.generate or args.test_engine:
        from homework_lms import HomeworkLMS
        from homework_workflow import HomeworkWorkflow, message
        try:
            state = {}
            if not args.test_engine:
                api = HomeworkLMS(get_authenticated_session(force_relogin=args.relogin))
                directory = Path(args.dir).expanduser() if args.dir else DEFAULT_DOWNLOAD_DIR
                flow = HomeworkWorkflow(api, api.account(), directory, progress=print)
                state = flow.state
                # A command-line choice applies only to this invocation.
                flow.use_task_ai = not (args.engine or options)
            engine = "off"
            if args.generate:
                task = flow.state["tasks"].get(args.generate)
                if not task:
                    sys.exit("未找到该作业，请先用 --todos 同步并核对编号。")
            if args.prepare or args.generate or args.test_engine:
                import homework_ai
                import homework_codex
                import homework_deepseek
                import homework_engines
                import homework_gemini
                import homework_models
                engine = args.engine or ("codex" if options or args.test_engine else state.get("engine"))
                if args.generate and flow.use_task_ai and task.get("ai_override"):
                    override = task["ai_override"]
                    engine = override["engine"]
                    state = {**state, engine + "_model": override["model"], engine + "_effort": override["effort"]}
                if engine is None:
                    engine = "api" if homework_ai.ai_model() else "codex"
                model = effort = ""
                key = None
                if engine == "codex":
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
                        if not key and sys.stdin.isatty():
                            from getpass import getpass
                            key = homework_deepseek.key(getpass("DeepSeek API Key（仅本次使用）: "))
                        if not key:
                            sys.exit("请设置 DEEPSEEK_API_KEY 或使用工作台填写。")
                    else:
                        ready, status = homework_gemini.detect()
                        if not ready:
                            sys.exit(status)
                    if not args.test_engine:
                        flow.engine_override = model, effort
                        flow.deepseek_key = key
                    print("本次生成引擎", homework_engines.label(engine, model, effort))
                elif engine != "api" or not homework_ai.ai_model():
                    sys.exit("当前生成引擎未启用或配置不完整，可指定 --engine codex。")
                else:
                    print("本次生成引擎", homework_ai.ai_model())
            if args.test_engine:
                print(homework_engines.test_engine(engine, model, effort, api_key=key, progress=print))
                return
            if args.generate:
                flow.run("generate_text" if args.confirm_transcription else "generate", args.generate, task["version"], args.feedback or "", engine=engine)
                tasks = [flow.state["tasks"][args.generate]]
            else:
                flow.run("sync", prepare=args.prepare, engine=engine)
                tasks = flow.state["tasks"].values()
            for task in tasks:
                print(f"[{task['status']}] {task['id']}  {task['course']} · {task['title']}  {task['message']}")
            print(f"本地目录 {flow.root}")
        except Exception as exc:
            sys.exit(message(exc))
        return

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
