"""Read untrusted course files as text only. Never run their macros, links or code."""
from __future__ import annotations

import io
import multiprocessing
import os
import re
import shutil
import stat
import struct
import subprocess
import sys
import tempfile
import threading
import zipfile
from collections import Counter
from contextlib import nullcontext
from pathlib import Path

from lxml import etree


_MIB = 1024 * 1024
_TEXT = set((".txt .md .rst .tex .csv .tsv .py .c .cpp .h .hpp .java .js .ts .css "
             ".html .json .xml .yaml .yml .sql .go .rs .m .r .v .sv .scala .asm .s "
             ".glsl .vert .frag .sh").split())
_DOCS = {".docx", ".pptx", ".doc", ".pdf"}
_ARCHIVES = {".zip", ".rar"}


def readable_courseware(name: str, size: int) -> bool:
    """Apply extraction limits before fetching slides. Assignment files are separate."""
    suffix = Path(name).suffix.lower()
    if suffix not in _TEXT | _DOCS:
        return False
    return size <= (4 if suffix in _TEXT else 16 if suffix == ".doc" else 256) * _MIB


class _Unavailable(Exception):
    """Diagnostic safe to display alongside the assignment."""


def _pdf_worker(path: str, sender):
    """Windows fallback. Bound extracted text and return bytes, never pickled document data."""
    try:
        from pypdf import PdfReader
        with open(path, "rb") as source:
            pdf = PdfReader(source)
            if pdf.is_encrypted or len(pdf.pages) > 1000:
                return
            output = bytearray()
            for page in pdf.pages:
                output.extend((page.extract_text() + "\n").encode("utf-8"))
                if len(output) > 4 * _MIB:
                    return
            sender.send_bytes(output)
    except Exception:
        # Do not include logs or document contents in the GUI error.
        pass
    finally:
        sender.close()


def _pdf_fallback(path: str) -> bytes:
    context = multiprocessing.get_context("spawn")
    reader, writer = context.Pipe(duplex=False)
    with reader, writer:
        worker = context.Process(target=_pdf_worker, args=(path, writer))
        worker.start()
        writer.close()
        try:
            if reader.poll(15):
                return reader.recv_bytes(4 * _MIB)
        except (EOFError, OSError):
            pass
        finally:
            if worker.is_alive():
                worker.kill()
            worker.join()
            worker.close()
    raise _Unavailable("缺少 pdftotext，内置 PDF 阅读器读取失败、加密或超限")


def _run(args: list[str], limit: int) -> bytes:
    """Drain at most limit+1 bytes, including for malformed PDFs and solid RARs."""
    windows = sys.platform == "win32"
    if windows:
        # Skip current-directory lookup and PATHEXT batch launchers on Windows.
        folders = (Path(p.strip('"')) for p in os.getenv("PATH", "").split(";") if p)
        names = (folder / (args[0] + ".exe") for folder in folders if folder.is_absolute())
        executable = next((str(p) for p in names if p.is_file()), None)
    else:
        executable = shutil.which(args[0])
    if not executable:
        if windows and args[0] == "pdftotext":
            return _pdf_fallback(args[-2])
        raise _Unavailable(f"缺少 {args[0]}，未提取文字")
    with subprocess.Popen([executable, *args[1:]], stdin=subprocess.DEVNULL,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as process:
        timer = threading.Timer(15, process.kill)
        timer.start()
        try:
            data = process.stdout.read(limit + 1)
            if len(data) > limit:
                process.kill()
                raise _Unavailable("解压或文本输出超过限制")
            if process.wait():
                raise _Unavailable(f"{args[0]} 读取失败或超时")
            return data
        finally:
            timer.cancel()


def _word97(source: Path | io.BytesIO) -> str:
    """Decode only the main story from the Word 97–2003 FIB and CLX piece table."""
    try:
        import olefile
    except ImportError:
        raise _Unavailable("缺少 olefile，无法读取 DOC") from None
    with olefile.OleFileIO(source) as ole:
        doc = ole.openstream("WordDocument").read()
        flags = struct.unpack_from("<H", doc, 10)[0]
        if doc[:2] != b"\xec\xa5" or flags & 0x8100:
            raise _Unavailable("不支持该版本或加密的 DOC")
        table = ole.openstream("1Table" if flags & 0x200 else "0Table").read()
    length = struct.unpack_from("<I", doc, 76)[0]  # ccpText
    start, size = struct.unpack_from("<II", doc, 0x1A2)  # fcClx, lcbClx
    pieces = memoryview(table)[start:start + size]
    while pieces[0] == 1:  # Skip formatting records (Prc).
        pieces = pieces[3 + struct.unpack_from("<H", pieces, 1)[0]:]
    size = struct.unpack_from("<I", pieces, 1)[0]
    count, remainder = divmod(size - 4, 12)
    if (pieces[0] != 2 or length > 2 * _MIB or remainder or
            not 0 < count <= 65536 or size + 5 > len(pieces)):
        raise _Unavailable("DOC 正文索引异常或过大")
    offsets = struct.unpack_from(f"<{count + 1}I", pieces, 5)
    if offsets[0] or offsets[-1] < length:
        raise _Unavailable("DOC 正文不完整")
    result = []
    for index, (left, right) in enumerate(zip(offsets, offsets[1:])):
        if left >= length:
            break
        pos = struct.unpack_from("<I", pieces, 5 + 4 * (count + 1) + index * 8 + 2)[0]
        width, encoding = (1, "cp1252") if pos & 0x40000000 else (2, "utf-16le")
        pos = (pos & 0x3FFFFFFF) * width // 2
        end = pos + (min(right, length) - left) * width
        if not pos <= end <= len(doc):
            raise _Unavailable("DOC 正文不完整")
        result.append(doc[pos:end].decode(encoding, errors="replace"))
    return "".join(result).replace("\x07", "\t").replace("\r", "\n")


def _zip_read(z: zipfile.ZipFile, item: zipfile.ZipInfo) -> bytes:
    # A false uncompressed size in the directory should not trigger read(-1).
    with z.open(item) as stream:
        data = stream.read(item.file_size + 1)
    if len(data) != item.file_size:
        raise _Unavailable("压缩包内容不完整")
    return data


def _office_xml(source: Path | io.BytesIO, suffix: str) -> str:
    """Read only paragraphs, including runs inside cells, in document/slide order."""
    with zipfile.ZipFile(source) as z:
        names = ["word/document.xml"]
        if suffix == ".pptx":
            slides = [name for name in z.namelist() if re.fullmatch(r"ppt/slides/slide\d+\.xml", name)]
            names = sorted(slides, key=lambda name: int(name[16:-4]))
        if len(names) > 1000 or sum(z.getinfo(n).file_size for n in names) > 24 * _MIB:
            raise _Unavailable("Office 正文过大")
        parser = etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False)
        lines = []
        for name in names:
            item = z.getinfo(name)
            if not _safe_member(name, item, 24 * _MIB):
                raise _Unavailable("Office 正文压缩方式异常或超限")
            root = etree.fromstring(_zip_read(z, item), parser)
            if root.getroottree().docinfo.doctype:
                raise _Unavailable("Office XML 含不支持的 DTD")
            runs = []
            for node in root.iter("{*}p", "{*}t", "{*}tab", "{*}br"):
                tag = etree.QName(node).localname
                if tag == "p":
                    if runs:
                        lines.append("".join(runs))
                    runs = []
                elif tag == "t":
                    runs.append(node.text or "")
                else:
                    runs.append("\t" if tag == "tab" else "\n")
            if runs:
                lines.append("".join(runs))
        return "\n".join(lines)


def _read(source: Path | io.BytesIO, suffix: str) -> str:
    if suffix in {".docx", ".pptx"}:
        return _office_xml(source, suffix)
    if suffix == ".doc":
        return _word97(source)
    if suffix == ".pdf":
        with tempfile.TemporaryDirectory() as tmp:
            if isinstance(source, io.BytesIO):
                path = Path(tmp) / "input.pdf"
                path.write_bytes(source.getvalue())
            else:
                path = source.absolute()
            return _run(["pdftotext", "-enc", "UTF-8", str(path), "-"], 4 * _MIB).decode("utf-8")
    raw = source.read_bytes() if isinstance(source, Path) else source.getvalue()
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        return raw.decode("utf-16")
    if b"\x00" in raw:
        raise _Unavailable("疑似二进制内容，未当作文字读取")
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return raw.decode("gb18030")


def _priority(name: str) -> int:
    if re.search(r"说明|指导|要求|手册|题目|任务书|模板|报告|readme", Path(name).stem, re.I):
        return 0
    suffix = Path(name).suffix.lower()
    if suffix in {".docx", ".doc", ".md", ".txt", ".tex", ".pdf"} or Path(name).stem == "main":
        return 1
    return 3 if suffix in {".csv", ".tsv", ".json"} else 2


def _zip_name(item: zipfile.ZipInfo) -> str:
    if not item.flag_bits & 0x800:  # Older Windows archives frequently use GBK.
        try:
            return item.filename.encode("cp437").decode("gb18030")
        except UnicodeError:
            pass
    return item.filename


def _zip_entries(z: zipfile.ZipFile) -> list[tuple[str, zipfile.ZipInfo]]:
    if len(z.infolist()) > 4096:
        raise _Unavailable("压缩包条目超过 4096 个")
    return [(_zip_name(i), i) for i in z.infolist() if not i.is_dir()]


def _safe_member(name: str, item: zipfile.ZipInfo | None, limit: int) -> bool:
    parts = name.replace("\\", "/").split("/")
    if (not name or len(name) > 512 or limit <= 0 or "__MACOSX" in parts
            or re.search(r"[\x00-\x1f:*?]", name)
            or any(not p or p.startswith((".", "-", "@", "~$")) for p in parts)):
        return False
    if item is None:  # RAR output is bounded separately by _run.
        return True
    return (not stat.S_ISLNK(item.external_attr >> 16) and not item.flag_bits & 1
            and "\x00" not in item.orig_filename
            and item.compress_type in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)
            and item.file_size <= min(limit, 250 * item.compress_size))


def archive_data(path: Path, suffixes: set[str], max_bytes: int) -> dict[str, bytes]:
    """Only uniquely named, bounded, regular ZIP inputs for the isolated lab."""
    try:
        if (path.suffix.lower() != ".zip" or path.is_symlink() or not path.is_file()
                or path.stat().st_size > 256 * _MIB):
            return {}
        remaining = min(8 * _MIB, max_bytes)
        files = {}
        with zipfile.ZipFile(path) as z:
            entries = [(name.replace("\\", "/").split("/")[-1], name, item)
                       for name, item in _zip_entries(z)
                       if Path(name).suffix.lower() in suffixes]
            counts = Counter(name for name, _, _ in entries)
            for name, member, item in entries:
                if (counts[name] > 1 or not name.isprintable() or len(name.encode()) > 255
                        or not _safe_member(member, item, remaining)):
                    continue
                files[name] = _zip_read(z, item)
                remaining -= len(files[name])
                if len(files) >= 16 or remaining <= 0:
                    break
        return files
    except Exception:
        # This optional path must never provide a partial dataset from a corrupt ZIP.
        return {}


def _archive(path: Path, warnings: list[str]):
    """Read selected entries into bounded buffers. Never extract paths or recurse."""
    zipped = path.suffix.lower() == ".zip"
    options = ["-cfg-", "-p-", "-@-", "-c-", str(path.absolute())]
    with zipfile.ZipFile(path) if zipped else nullcontext() as z:
        if zipped:
            entries = _zip_entries(z)
        else:
            listing = _run(["unrar", "lb", *options], _MIB).decode("utf-8")
            entries = [(name, None) for name in listing.splitlines()]
        if len(entries) > 4096:
            raise _Unavailable("压缩包条目超过 4096 个")
        if not entries:
            raise _Unavailable("压缩包内没有可读取的文件")
        remaining, count, skipped = 32 * _MIB, 0, 0
        for name, item in sorted(entries, key=lambda pair: _priority(pair[0])):
            parts = name.replace("\\", "/").split("/")
            suffix = Path(name).suffix.lower()
            if "__MACOSX" in parts or parts[-1].startswith(("._", "~$")):
                continue
            limit = min(remaining, 12 * _MIB)
            if suffix not in _TEXT | _DOCS or count >= 12 or not _safe_member(name, item, limit):
                skipped += 1
                continue
            count += 1
            try:
                data = (_zip_read(z, item) if item
                        else _run(["unrar", "p", "-inul", *options, name], limit))
                remaining -= len(data)
                yield f"{path.name}/{name}", _read(io.BytesIO(data), suffix)
            except Exception as exc:
                warnings.append(f"{path.name}/{name}：{_reason(exc)}")
        if skipped:
            warnings.append(f"{path.name}：有 {skipped} 个非正文、不安全或超限条目未读取")


def _reason(exc: Exception) -> str:
    return str(exc) if isinstance(exc, _Unavailable) else "无法提取正文，请核对文件格式或加密状态"


def _terms(text: str) -> set[str]:
    text = re.sub(r"(?:实验|作业)[一二三四五六七八九十\d]*", " ", text)
    words = set(re.findall(r"[a-z][a-z0-9]+", text.casefold()))
    words.update(re.findall(r"(?=([\u3400-\u9fff]{2}))", text))
    return words - {"报告", "课程", "提交", "要求", "课件", "资料", "设计", "完成", "学号", "姓名"}


def _related(courseware: Path | list[Path], query: str) -> list[tuple[Path, str]]:
    words = _terms(query)
    candidates = []
    if isinstance(courseware, Path):
        if not courseware.is_dir() or courseware.is_symlink():
            return []
        paths = courseware.rglob("*")
    else:
        # Explicit sync snapshot: do not rediscover historical/deleted courseware.
        paths = courseware
    for path in paths:
        if isinstance(courseware, Path):
            relative = path.relative_to(courseware)
        elif re.fullmatch(r"\d+-[0-9a-f]{12}", path.parent.name):
            # The sync cache's per-version directory is not a chapter name.
            relative = Path(path.name)
        else:
            relative = Path(path.parent.name, path.name)
        if (path.suffix.lower() not in _DOCS | _TEXT or not path.is_file() or path.is_symlink()
                or path.parent.is_symlink() or any(p.startswith((".", "~$")) for p in relative.parts)):
            continue
        score = len(words & _terms(str(relative.with_suffix(""))))
        if score:
            prefix = "" if relative.parent == Path(".") else relative.parent.as_posix() + "/"
            candidates.append((-score, path.suffix.lower() == ".pdf", path, prefix))
    # The same set of slides is often provided in both PPTX and PDF.
    distinct = {}
    for _, _, path, prefix in sorted(candidates):
        distinct.setdefault((prefix, path.stem), (path, prefix))
    return list(distinct.values())[:3]


def build_context(materials: list[Path], courseware: Path | list[Path] | None, query: str,
                  max_chars: int = 50000) -> tuple[str, list[str]]:
    """Place assignment documents first, followed by matching courseware excerpts."""
    warnings, parts = [], []
    if max_chars <= 0:
        return "", ["上下文长度为零，未读取材料"]

    def collect(path: Path, label: str, prefix: str = ""):
        try:
            suffix = path.suffix.lower()
            if path.is_symlink() or not path.is_file():
                raise _Unavailable("文件不存在或为链接")
            if re.fullmatch(r"正文图片_[1-9][0-9]{0,18}\.png", path.name):
                warnings.append(f"{path.name}：图片未转成文字，请核对图片中的作业要求。")
                return
            if suffix not in _TEXT | _DOCS | _ARCHIVES:
                raise _Unavailable("暂不支持此格式")
            limit = 4 if suffix in _TEXT else 16 if suffix == ".doc" else 256
            if path.stat().st_size > limit * _MIB:
                raise _Unavailable(f"文件超过 {limit} MiB")
            sources = (_archive(path, warnings) if suffix in _ARCHIVES
                       else [(path.name, _read(path, suffix))])
            for name, text in sources:
                text = re.sub(r"[\x00-\x08\x0b-\x1f]", "", text.replace("\r", "\n")).strip()
                if not text:
                    warnings.append(f"{name}：无可读取文字，可能需要 OCR")
                    continue
                if len(text) > 2 * max_chars:
                    text = text[:max_chars] + text[-max_chars:]
                parts.append((f"【{label} · {prefix}{name}】", text))
        except Exception as exc:
            warnings.append(f"{path.name}：{_reason(exc)}")

    for path in sorted(materials, key=lambda p: _priority(p.name)):
        collect(path, "作业附件")
    assignments = len(parts)
    if courseware:
        for path, prefix in _related(courseware, query + " " + " ".join(p.stem for p in materials)):
            collect(path, "课程资料", prefix)

    # Reserve space for shorter files as well as the submission rules at the end.
    remaining = max_chars
    result = []
    for i, (header, text) in enumerate(parts):
        group_end = assignments if i < assignments else len(parts)
        others = parts[i + 1:group_end]
        reserve = min(remaining // 2, sum(min(1500, len(h) + len(t) + 3) for h, t in others))
        available = remaining - reserve - len(header) - 1 - (2 if result else 0)
        if len(text) > available:
            warnings.append(f"{header} 超出上下文长度，仅提供节选或已略过")
            marker = "\n…（节选）…\n"
            if available <= len(marker) + 1:
                continue
            head = (available - len(marker)) * 3 // 4
            text = text[:head] + marker + text[-(available - len(marker) - head):]
        part = f"{header}\n{text}"
        remaining -= len(part) + (2 if result else 0)
        result.append(part)
    return "\n\n".join(result), warnings
