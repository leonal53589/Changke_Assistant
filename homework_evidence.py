"""Local requirement hints and bounded execution evidence, independent of model prose."""
from __future__ import annotations

from datetime import datetime
from pathlib import Path
import re

from homework_materials import _read


# Keep only concise, displayable excerpts in the task index. Never show raw CLI
# events (which may include the prompt, environment, commands or entire files).
_UNSAFE = re.compile(
    r"(?i)-----BEGIN .*PRIVATE KEY|\b(?:authorization|bearer|cookie|set-cookie|x-session-id|"
    r"\w*(?:api[_-]?key|password|passwd|token|secret|access[_-]?key))\b"
    r"|(?:sk-|gh[pousr]_|github_pat_|AIza)[\w-]{8,}|[\w.%-]{1,64}@[\w.-]+\.[a-z]{2,}"
    r"|\beyJ[\w-]{8,}\.[\w-]{6,}\.[\w-]+|\b(?:signature|session[_-]?id)\s*[:=]"
    r"|(?:密码|密钥|口令|学号|身份证|手机号码?)\s*[：:=]"
)
_PATH = re.compile(
    r"(?i)https?://\S+|(?:[a-z]:[\\/]|\\\\|(?<![\w.])/(?!/))[^\s'\"<>]*"
)
_CONTROL = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|[\x00-\x08\x0b-\x1f\x7f\u202a-\u202e\u2066-\u2069]")


def clean(text: str, limit: int) -> str:
    """Redact whole credential-bearing lines, including quoted assignments."""
    excerpt = str(text)[:limit]
    if re.search(r"-----BEGIN [^\n-]*PRIVATE KEY", excerpt, re.I):
        return "（含敏感信息，已隐藏）"
    lines = []
    for line in excerpt.splitlines():
        line = _CONTROL.sub("", line)
        lines.append("（含敏感信息，已隐藏）" if _UNSAFE.search(line) else _PATH.sub("（路径已隐藏）", line))
    return "\n".join(lines)[:limit].strip()


def run_record(source, kind, command, output, exit_code, *, ok=True):
    """Call only with process metadata, never with model-generated JSON."""
    code = exit_code if type(exit_code) is int else None
    # Heredocs and incidental shell output can contain a full copy of a file.
    first_line = command[:384].partition("\n")[0]
    if kind == "command":
        # Keep a short activity label and process status for non-check commands.
        tool = re.search(r"\b(?:python[3]?|pytest|node|javac?|gcc|g\+\+|make|cmake|cargo|go|ls|cat|rg|pwd)\b",
                         first_line, re.I)
        first_line = tool[0] if tool else "工作区命令"
        output = ""
    return {
        "source": source, "kind": kind, "command": clean(first_line, 240),
        "output": clean(output, 3200), "exit_code": code,
        "verified": kind in ("check", "experiment") and code == 0 and ok is True,
        "at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "truncated": len(command) > 240 or "\n" in command or len(output) > 3200,
    }


_GUIDE = re.compile(r"指导|题目|任务|要求|说明|实验书|作业|题单|readme|instructions?|assignment", re.I)
_ACTION = re.compile(
    r"提交|上交|上传|命名|打包|压缩|附上|请|要求|需|完成|提供|包含|附带|填写|编写|撰写|设计|实现|"
    r"使用|采用|根据|导入|读取|处理|清洗|构建|搭建|训练|分析|计算|绘制|输出|运行|测试|编译|调试|"
    r"截图|拍照|测量|记录|对比|比较|解释|回答|讨论|验证|总结|证明|求解|推导|画出|作图|"
    r"实验结果|心得体会|结果图|文件名|格式|源码|源代码|\b(?:submit|implement|write|plot|run)\b",
    re.I,
)
_FORMAT = re.compile(r"(?i)(?<![a-z0-9])(?:docx?|pdf|zip|rar|7z|pptx?|xlsx?|ipynb|csv|txt|py|cpp|java|md|word)(?![a-z0-9])")
_DELIVER = re.compile(r"提交|上交|上传|命名|文件名|保存为|导出|打包|仅收|只收|格式|输出|生成|压缩|交付|附上|\bsubmit\b", re.I)
_NEGATIVE = re.compile(r"(?:无须|无需|不必|不用|不需要|不要求|可选|禁止|不得|请勿|不允许|不需|不要|免交)")
_DATA = {".csv", ".tsv", ".json", ".xlsx", ".xls", ".npy", ".npz", ".dat"}
_PICTURES = {".png", ".jpg", ".jpeg", ".webp", ".bmp"}
_ARTIFACTS = _DATA | _PICTURES | {".log", ".ipynb"}
_STEP_PREFIX = re.compile(r"^\s*(?:[-*•·]+|[（(]?[一二三四五六七八九十\d]{1,3}[)）、.．])\s*")
_NEEDS_DATA = re.compile(r"(?:使用|根据|依据|需要|提供|导入|读取|给定|原始|采集|加载|分析|处理|实验用).{0,24}"
                         r"(?:数据集|原始数据|实验数据|测量数据|实测数据|csv|xlsx?)", re.I)


def _clauses(text):
    for part in re.split(r"[\r\n。！？；;]+|[\s：:]+(?=\d{1,2}[、.．]\s*[^\d])", text[:32000]):
        numbered = _STEP_PREFIX.match(part)
        part = _STEP_PREFIX.sub("", part[:600]).strip(" \t#：:")
        if (len(part) >= 3 and not _UNSAFE.search(part) and (_ACTION.search(part) or
                (numbered and re.search(r"[\u3400-\u9fff]", part)))
                and part not in ("实验要求", "作业要求", "提交要求", "实验任务", "具体要求")):
            yield clean(part, 180)


def extract_requirements(materials: list[Path]) -> str:
    """Read at most two small guide documents and cache only actionable lines."""
    allowed = {".docx", ".doc", ".pdf", ".txt", ".md", ".pptx"}
    candidates = [p for p in materials if p.suffix.lower() in allowed and not p.name.startswith(".")]
    candidates.sort(key=lambda p: (not _GUIDE.search(p.stem), p.suffix.lower() == ".pdf"))
    lines = []
    pdf_read = False
    for path in candidates[:2]:
        suffix = path.suffix.lower()
        if suffix == ".pdf" and pdf_read:
            continue
        try:
            if (path.is_symlink() or not path.is_file() or path.stat().st_nlink != 1
                    or path.stat().st_size > 8 * 1024 * 1024):
                continue
            pdf_read |= suffix == ".pdf"
            text = _read(path, suffix)
            # Submission and packaging instructions often appear on the last page.
            if len(text) > 32000:
                text = text[:20000] + "\n" + text[-11999:]
            clauses = list(_clauses(text))
            lines.extend(clauses[:8] + [s for s in clauses[8:] if _DELIVER.search(s)][:4])
        except Exception:
            # A damaged guide must not stop other downloads or imply it was read.
            continue
    return "\n".join(dict.fromkeys(lines))[:3200]


def analyze(task: dict) -> dict:
    """Summarize what the assignment explicitly asks for, without I/O or scoring."""
    body = str(task.get("description", ""))[:12000]
    guide = str(task.get("requirements_text", ""))[:3200]
    title = str(task.get("title", ""))[:240]
    steps = list(dict.fromkeys(_clauses(body + "\n" + guide)))
    if not steps:
        steps = list(_clauses(title))
    files = [Path(p) for p in task.get("files", [])]
    materials = [Path(p) for p in task.get("materials", [])]
    personal = [Path(p) for p in task.get("personal", [])]
    runs = task.get("runs", [])
    artifacts = [p.name for p in files if p.suffix.lower() in _ARTIFACTS]
    if files and runs:
        artifacts.extend(runs[-1].get("artifacts", []))
    missing, formats = [], []
    if not body.strip() and not guide.strip():
        missing.append("未提取到题目正文，请查看附件或在「补充说明」中填写要求。")
    if task.get("sync_error") or task.get("status") == "error":
        missing.append("上次同步未成功，请重新同步并核对附件。")
    # Separate negative instructions from positive ones to avoid turning
    # “无需截图，提交 PDF” into a request for a screenshot.
    clauses = [s.strip() for s in re.split(r"[\n。；;，,]+", title + "\n" + body + "\n" + guide)
               if s.strip() and not _NEGATIVE.search(s)]
    required = "\n".join(clauses)
    for clause in clauses:
        if _DELIVER.search(clause):
            formats.extend(s.upper() for s in _FORMAT.findall(clause))
    if re.search(r"压缩包|打包(?:为|成)一?个?压缩", required) and not ({"RAR", "ZIP"} & set(formats)):
        formats.append("压缩包")
    suffixes = {p.suffix.lower() for p in personal + materials}
    if _NEEDS_DATA.search(required):
        if not suffixes.intersection(_DATA):
            missing.append("未识别到数据文件，请核对数据是否已在正文或压缩包内，或添加自己的数据。")
    if re.search(r"截图|实物图|拍照|实验照片|运行界面图", required) and not any(p.suffix.lower() in _PICTURES for p in personal):
        missing.append("需核对截图或实物照片，可添加本人实验图片，已插入报告的请查看原件。")
    observations = _DATA | _PICTURES | {".txt", ".log", ".md", ".docx", ".pdf", ".ipynb"}
    if re.search(r"实测|现场观测|串口记录|示波器|硬件测量", required) and not any(
            p.suffix.lower() in observations for p in personal):
        missing.append("涉及现场实测，请添加本人记录或在补充说明中提供实际观测值。")
    if re.search(r"(?:按|使用|参考|提供|套用|填写).{0,10}(?:模板|答题纸)", required) and not suffixes.intersection({".docx", ".doc"}):
        missing.append("未发现独立 Word 模板，请核对附件中的模板和填写要求。")
    tests = [r for r in runs if r.get("kind") in ("check", "experiment", "unavailable")]
    if tests and not tests[-1].get("verified"):
        missing.append("最近一次验证未通过或未能执行，请查看运行记录并核对原因。")
    elif not tests and files and re.search(r"运行|测试程序|编译|执行代码|实测结果", required):
        missing.append("本版没有自动验证记录，请核对实际运行结果。")
    if task.get("status") == "blocked":
        for note in task.get("checks", [])[:20]:
            if re.search(r"缺少|尚缺|待补充|未提供|请补充|无法提取|未读取|无法读取|未能提取|OCR", note):
                missing.append(clean(note, 150))
    return {"steps": steps[:10], "missing": list(dict.fromkeys(missing))[:8],
            "formats": list(dict.fromkeys(formats))[:10],
            "artifacts": list(dict.fromkeys(artifacts))[:32]}
