"""Course scans, file transfers and safe diagnostics for the command line."""
from pathlib import Path

import requests

from downloader import Downloader
from tronclass_client import Course, DownloadableFile, TronClassClient


def analyze_failure_reason(error_msg: str, url: str) -> str:
    """Do not quote raw exceptions or signed download addresses in CLI output."""
    err = str(error_msg).lower()
    if "timed out" in err or "timeout" in err or "超时" in err:
        if "media" in url:
            return "学校媒体服务器响应超时，请检查网络后重试。"
        return "网络连接或数据流读取超时。"
    if "403" in err or "permission" in err or "401" in err or "权限" in err or "登录" in err:
        return "请在畅课确认登录状态和该资源的下载权限。"
    if "404" in err:
        return "文件资源不存在，请刷新列表。"
    if "大小不完整" in err or "不匹配" in err:
        return "文件大小或版本不匹配，请刷新列表后重试。"
    if "connection" in err:
        return "无法建立网络连接，请检查网络状态。"
    return "请检查网络、剩余空间和保存目录权限，然后重新运行。"


def run_pipeline(
    session: requests.Session,
    download_dir: Path,
    target_courses: list[Course],
    include_courseware: bool = True,
    include_homework: bool = True,
    *,
    account=None,
) -> bool:
    """False denotes a partial scan or failed transfer. Explicit restrictions are skipped."""
    client = TronClassClient(session)
    downloader = Downloader(download_dir, session, account=account)
    downloaded = skipped = restricted = scan_errors = 0
    failed: list[tuple[str, DownloadableFile]] = []

    def transfer(name: str, item: DownloadableFile):
        nonlocal downloaded, skipped
        ok, message, error = downloader.download_file(name, item)
        if ok:
            downloaded += 1
        elif "[增量跳过]" in message:
            skipped += 1
        else:
            print(f"    {item.file_name} · {analyze_failure_reason(error or message, item.download_url)}")
            return False
        print("    " + message)
        return True

    print(f"开始下载 {len(target_courses)} 门课程，保存至 {download_dir.resolve()}")
    for idx, course in enumerate(target_courses, 1):
        print(f"\n[{idx}/{len(target_courses)}] {course.name}（ID {course.course_id}）")
        for enabled, label, fetch in (
            (include_courseware, "课件", client.get_courseware_files),
            (include_homework, "作业附件", client.get_homework_files),
        ):
            if not enabled:
                continue
            try:
                items = fetch(course.course_id)
            except Exception:
                scan_errors += 1
                print(f"    扫描{label}失败，请检查登录状态和网络。")
                continue
            print(f"    找到 {len(items)} 个{label}")
            for item in items:
                if not item.allowed:
                    restricted += 1
                    print(f"    跳过 {item.file_name} · {item.reason or '未开放下载'}")
                elif not transfer(course.name, item):
                    failed.append((course.name, item))

    if failed:
        print(f"正在重试 {len(failed)} 个未完成的文件")
        failed = [(name, item) for name, item in failed if not transfer(name, item)]

    print("【部分资料未能处理】" if scan_errors or failed else "【全部任务执行完毕】")
    print(f"成功下载 {downloaded} 个，已校验 {skipped} 个，受限 {restricted} 个")
    print(f"课程扫描失败 {scan_errors} 项，文件下载失败 {len(failed)} 个")
    return not (scan_errors or failed)
