"""Select complete, bounded experiment data without extracting archive paths."""
from __future__ import annotations

from collections import Counter
from contextlib import contextmanager
import csv
import io
import os
from pathlib import Path
import re
import stat
from zipfile import ZipFile

from homework_materials import _safe_member, _workbook, _zip_entries, _zip_read


MAX_DATA = 8 * 1024 * 1024
MAX_FILES = 16
DATA = {".csv", ".tsv", ".json", ".jsonl", ".txt", ".log", ".dat", ".npy", ".npz",
        ".xlsx", ".png", ".jpg", ".jpeg"}
_IMAGES = {".png": "PNG", ".jpg": "JPEG", ".jpeg": "JPEG"}
_UNSUPPORTED = {".xls", ".xlsm", ".parquet", ".h5", ".hdf5", ".mat", ".rar", ".7z", ".gz", ".tar"}
_DESCRIPTION = re.compile(r"readme|license|说明|要求|指导|题目|模板|报告|实验步骤|作业内容", re.I)
_PRIVATE = re.compile(r"(^|[._ -])(cookies?|credentials?|secrets?|passwords?|tokens?|"
                      r"auth[_-]?state|api[_-]?keys?|private[_-]?key|service[_-]?account)([._ -]|$)", re.I)


def input_origin(path: Path) -> tuple[str, str]:
    """Describe the source without exposing absolute paths or account IDs."""
    for folder in path.parents:
        if folder.name == "个人材料":
            parts = path.relative_to(folder).parts
            if len(parts) >= 2 and re.fullmatch(r"[0-9a-f]{32}", parts[0]):
                return "个人材料", "/".join(parts[1:])
    if path.parent.parent.name == "交付":
        return "当前版本", path.name
    return "作业附件", path.name


def safe_part(name):
    return (isinstance(name, str) and bool(name) and name.isprintable()
            and not name.startswith((".", "-", "@", "~$")) and name == name.strip()
            and not name.endswith(".") and not re.search(r'[<>:"/\\|?*]', name)
            and not re.fullmatch(r"con|prn|aux|nul|com[1-9]|lpt[1-9]", name.partition(".")[0], re.I)
            and len(name.encode("utf-8")) <= 240)


def _spreadsheets(body):
    """Use the same filtered cells as the preview. Preserve tabs and line breaks via CSV."""
    sheets = []
    _workbook(io.BytesIO(body), sheets=sheets)
    if not sheets:
        raise ValueError("无可见数值")
    for i, (sheet, rows) in enumerate(sheets, 1):
        columns = sorted({col for row in rows for col in row})
        # A sparse worksheet must not amplify to an unbounded dense CSV.
        if len(columns) * len(rows) > 1_000_000:
            raise ValueError("可见表格过大")
        out = io.StringIO(newline="")
        writer = csv.writer(out)
        for row in rows:
            writer.writerow(row.get(col, "") for col in columns)
        yield i, sheet, out.getvalue().encode("utf-8")


def clean_image(data, fmt):
    from PIL import Image
    with Image.open(io.BytesIO(data), formats=[fmt]) as image:
        if image.width * image.height > 12_000_000 or getattr(image, "n_frames", 1) != 1:
            raise ValueError
        pixels = image.convert("RGBA" if fmt == "PNG" else "RGB")
        pixels.info.clear()
        stream = io.BytesIO()
        pixels.save(stream, fmt, quality=95)
    return stream.getvalue()


def is_data_input(name):
    suffix = Path(name).suffix.lower()
    if suffix == ".txt" and _DESCRIPTION.search(Path(name).stem):
        return False
    return suffix in DATA or suffix in _UNSUPPORTED or suffix == ".zip"


def safe_input_name(name):
    return all(safe_part(p) and not _PRIVATE.search(p) for p in name.replace("\\", "/").split("/"))


@contextmanager
def _source(path, limit):
    # Environment diagnostics don't need a campus session or a download directory.
    from config import canonical_directory
    canonical_directory(path.parent)
    before = path.lstat()
    if (not stat.S_ISREG(before.st_mode) or before.st_nlink != 1 or not 0 < before.st_size <= limit
            or getattr(before, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
        raise ValueError
    flags = (os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
             | getattr(os, "O_BINARY", 0))
    with os.fdopen(os.open(path, flags), "rb") as file:
        if not os.path.samestat(before, os.fstat(file.fileno())):
            raise ValueError
        yield file
        after = path.lstat()
        if (not os.path.samestat(before, after) or before.st_size != after.st_size
                or before.st_mtime_ns != after.st_mtime_ns):
            raise ValueError


def prepare_inputs(materials: list[Path], *, limit=MAX_DATA, max_files=MAX_FILES, loaded=None):
    """Return actual bytes, aliases to original sources, and blocking data coverage issues.

    An incomplete batch must not be used for computation. Descriptions, templates,
    code and reference documents are supplied separately in the model context.
    """
    entries, issues, included = [], [], set()
    remaining = limit
    limits = f"最多 {max_files} 份、合计 {limit / 1024**2:g} MiB"
    # Bound repeated workbook expansion independently of its final CSV size.
    reading = 4 * MAX_DATA

    def add(name, data, label):
        nonlocal remaining
        if (len(entries) >= max_files or not 0 < len(data) <= remaining
                or not safe_part(name)):
            raise ValueError
        entries.append((name, data, label))
        remaining -= len(data)

    def budget(ext):
        return min(reading, MAX_DATA) if ext == ".xlsx" else min(reading, MAX_DATA, remaining)

    def collect(name, body, label):
        nonlocal reading
        reading -= len(body)
        path = Path(name)
        if path.suffix.lower() == ".xlsx":
            for i, sheet, data in _spreadsheets(body):
                add(f"{path.stem}-sheet-{i}.csv", data,
                    f"{label} · 工作表 {sheet}（仅可见值，跳过隐藏行列、空行、公式及缓存）")
        elif path.suffix.lower() in _IMAGES:
            add(path.name, clean_image(body, _IMAGES[path.suffix.lower()]), label)
        else:
            add(path.name, body, label)

    for path in materials:
        if not is_data_input(path.name):
            continue
        origin, rel = input_origin(path)
        if not safe_input_name(rel):
            issues.append("实验数据包含隐藏文件、敏感文件名或异常路径，请先检查。")
            continue
        label = f"{origin} · {rel}"
        ext = path.suffix.lower()
        if ext in _UNSUPPORTED:
            issues.append(f"{path.name} 不支持直接运行，请转换为 CSV 或解压后导入。")
            continue
        try:
            if ext != ".zip":
                bound = budget(ext)
                with _source(path, bound) as file:
                    data = file.read(bound + 1)
                    if len(data) != os.fstat(file.fileno()).st_size or len(data) > bound:
                        raise ValueError
                collect(path.name, data, label)
                included.add(path)
                continue
            with _source(path, 256 * 1024**2) as file, ZipFile(file) as z:
                for member, item in _zip_entries(z):
                    name = member.replace("\\", "/")
                    if name.startswith("__MACOSX/") or Path(name).name.startswith("._") or not is_data_input(name):
                        continue
                    kind = Path(name).suffix.lower()
                    bound = budget(kind)
                    if (len(entries) >= max_files or not safe_input_name(name) or kind not in DATA
                            or stat.S_IFMT(item.external_attr >> 16) not in {0, stat.S_IFREG}
                            or not _safe_member(member, item, bound)):
                        raise ValueError
                    collect(name, _zip_read(z, item), f"{label}/{name}")
                    included.add(path)
        except Exception:
            # Do not publish archive member names or parser details on a failure.
            issues.append(f"{path.name} 无法完整加入实验。请检查格式、空文件、隐藏项目及大小（{limits}，单份 8 MiB）。")
    if issues:
        return {}, {}, list(dict.fromkeys(issues))[:8]
    if loaded is not None:
        loaded.update(included)

    counts = Counter(name.casefold() for name, _, _ in entries)
    reserved = set(counts)
    files, sources = {}, {}
    serial = 0
    for name, data, label in entries:
        alias = name
        if counts[name.casefold()] > 1:
            while alias.casefold() in reserved:
                serial += 1
                alias = f"input-{serial:02}{Path(name).suffix}"
            reserved.add(alias.casefold())
        files[alias] = data
        sources[alias] = label
    return files, sources, []
