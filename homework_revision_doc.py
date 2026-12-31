"""Apply reviewed, position-bound text changes to a report without regenerating it."""
from __future__ import annotations

import codecs
from contextlib import contextmanager
from copy import copy
import io
from pathlib import PurePosixPath
import re
import stat
import unicodedata
from zipfile import BadZipFile, ZipFile
import zlib

from lxml import etree

import homework_materials as materials
from homework_ai import _BLANK_FIELD, _RESERVED, _check_report_fields, _checked_name, _field_text


_MIB = 1024 * 1024
_REPORTS = {".docx", ".md", ".txt", ".pdf"}
_DOCUMENT = "word/document.xml"
_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_SPACE = "{http://www.w3.org/XML/1998/namespace}space"
_BREAKS = {_W + "tab": "\t", _W + "br": "\n", _W + "cr": "\n"}
_INVALID = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")


@contextmanager
def _archive(data: bytes, *, word=False):
    """Never extract to disk. Validate all names, including unedited siblings."""
    if not isinstance(data, bytes) or len(data) > 32 * _MIB:
        raise ValueError("批注文件或压缩包超过 32 MiB。")
    try:
        with ZipFile(io.BytesIO(data)) as z:
            if len(z.infolist()) > 1024 or sum(i.file_size for i in z.infolist()) > 48 * _MIB:
                raise ValueError("压缩包条目过多或解压后过大。")
            names, files = set(), set()
            for item in z.infolist():
                name = item.filename.removesuffix("/")
                # The OPC package's root relationship part is always called .rels.
                safe = "_rels/root.rels" if word and name == "_rels/.rels" else name
                mode = stat.S_IFMT(item.external_attr >> 16)
                if ("\\" in name or not materials._safe_member(safe, item, 32 * _MIB)
                        or mode not in (0, stat.S_IFDIR if item.is_dir() else stat.S_IFREG)
                        or item.is_dir() and item.file_size):
                    raise ValueError("压缩包包含链接、异常路径或不受支持的条目。")
                for part in safe.split("/"):
                    _checked_name(part)
                key = unicodedata.normalize("NFC", name).casefold()
                if key in names:
                    raise ValueError("压缩包内有重名条目，请先整理文件。")
                names.add(key)
                if not item.is_dir():
                    files.add(key)
            if any(str(parent) in files for name in names for parent in PurePosixPath(name).parents):
                raise ValueError("压缩包内文件名与目录名冲突。")
            yield z
    except (BadZipFile, KeyError, OSError, EOFError, zlib.error, UnicodeError,
            RuntimeError, materials._Unavailable, etree.XMLSyntaxError):
        raise ValueError("无法安全读取报告或压缩包，请确认文件完整且没有加密。") from None


def reports(data: bytes) -> dict[str, bytes]:
    """Offer only report members of this ZIP, never recurse into other archives."""
    with _archive(data) as z:
        return {i.filename: materials._zip_read(z, i) for i in z.infolist()
                if not i.is_dir() and PurePosixPath(i.filename).suffix.lower() in _REPORTS}


def _repack(z, updates):
    output = io.BytesIO()
    with ZipFile(output, "w") as dest:
        dest.comment = z.comment
        for item in z.infolist():
            raw = updates[item.filename] if item.filename in updates else materials._zip_read(z, item)
            dest.writestr(copy(item), raw)
    if output.tell() > 32 * _MIB:
        raise ValueError("修订后的文件超过 32 MiB。")
    return output.getvalue()


def patch_zip(data: bytes, updates: dict[str, bytes]) -> bytes:
    """Keep the original order and contents of all unrelated deliverables."""
    with _archive(data) as z:
        if not isinstance(updates, dict) or not updates or not updates.keys() <= set(z.namelist()):
            raise ValueError("所选报告已不在压缩包中。")
        for name, body in updates.items():
            if name.lower().endswith(".pdf"):
                # PDF rendering and text verification belong to the caller.
                if not isinstance(body, bytes) or len(body) > 32 * _MIB or not body.startswith(b"%PDF-"):
                    raise ValueError("PDF 文件无效或过大。")
            else:
                read(name, body)
        result = _repack(z, updates)
    with _archive(result):
        return result


def _document(z):
    """Parse plain Word packages only, without resolving fields or relationships."""
    document = None
    parser = etree.XMLParser(resolve_entities=False, load_dtd=False, no_network=True)
    for part in z.infolist():
        name = part.filename.lower()
        if part.is_dir():
            continue
        if ("/embeddings/" in name or "/activex/" in name or "_xmlsignatures/" in name
                or not name.endswith((".xml", ".rels", ".png", ".jpg", ".jpeg", ".gif", ".emf", ".wmf"))):
            raise ValueError("Word 含嵌入对象或不受支持的文件，无法安全批注。")
        if not name.endswith((".xml", ".rels")):
            continue
        if part.file_size > 6 * _MIB:
            raise ValueError("Word 内部文档过大，无法安全批注。")
        root = etree.fromstring(materials._zip_read(z, part), parser)
        if root.getroottree().docinfo.doctype or root.xpath(
            '//*[@TargetMode="External" or local-name()="altChunk" or local-name()="object"'
            ' or local-name()="fldSimple" or local-name()="instrText"'
            ' or contains(@Type, "vbaProject") or contains(@ContentType, "macroEnabled")]'
        ):
            raise ValueError("Word 含外部链接、域或特殊对象，请先另存为普通文档。")
        if part.filename == _DOCUMENT:
            document = root
    if (document is None or document.tag != _W + "document"
            or document.find(_W + "body") is None or "[Content_Types].xml" not in z.namelist()):
        raise ValueError("未找到有效的 Word 正文。")
    return document


def _protected(body):
    """Protect staff-only labels, blank fields and marked columns in student forms."""
    def reserved(node, previous):
        label = _field_text("".join(t.text or "" for t in node.iter(_W + "t")))
        return previous if _BLANK_FIELD.fullmatch(label) else bool(_RESERVED.match(label))

    blocked = set()
    previous = False
    for p in body.findall(_W + "p"):
        previous = reserved(p, previous)
        if previous:
            blocked.add(p)
    for table in body.iter(_W + "tbl"):
        columns = set()
        for i, row in enumerate(table.findall(_W + "tr")):
            previous = False
            for j, cell in enumerate(row.findall(_W + "tc")):
                previous = reserved(cell, previous)
                if not i and previous:
                    columns.add(j)
                if previous or j in columns:
                    blocked.update(cell.iter(_W + "p"))
    return blocked


def _word(document):
    body = document.find(_W + "body")
    blocked = _protected(body)
    parts, spans = [], []
    pos = 0
    for p in body.iter(_W + "p"):
        if p.getparent().tag not in (_W + "body", _W + "tc"):
            continue
        # Never join across drawings, tracked changes, fields or links.
        editable = p not in blocked and all(
            item.tag in (_W + "pPr", _W + "r", _W + "proofErr", _W + "bookmarkStart", _W + "bookmarkEnd")
            for item in p)
        if parts:
            parts.append("\n")
            pos += 1
        start = len(spans)
        for run in p.findall(_W + "r"):
            for node in run:
                if node.tag == _W + "t":
                    value = node.text or ""
                    if value:
                        spans.append((pos, pos + len(value), node))
                elif node.tag in _BREAKS:
                    value = _BREAKS[node.tag]
                else:
                    if node.tag not in (_W + "rPr", _W + "lastRenderedPageBreak"):
                        editable = False
                    continue
                parts.append(value)
                pos += len(value)
        if not editable:
            del spans[start:]
    return "".join(parts), spans


def _plain(data):
    if not isinstance(data, bytes) or len(data) > 4 * _MIB:
        raise ValueError("批注文本过大。")
    for bom, encoding in ((codecs.BOM_UTF8, "utf-8"), (codecs.BOM_UTF16_LE, "utf-16-le"),
                          (codecs.BOM_UTF16_BE, "utf-16-be"), (b"", "utf-8"), (b"", "gb18030")):
        if data.startswith(bom):
            try:
                return data[len(bom):].decode(encoding), bom, encoding
            except UnicodeError:
                if bom:
                    break
    raise ValueError("文本编码无法识别，请先另存为 UTF-8。")


def _line(text, position):
    return text[text.rfind("\n", 0, position) + 1:].split("\n", 1)[0]


def _load(name, data):
    suffix = PurePosixPath(name).suffix.lower()
    if suffix == ".docx":
        with _archive(data, word=True) as z:
            document = _document(z)
        text, spans = _word(document)
    elif suffix in {".txt", ".md"}:
        document, spans = None, []
        text = _plain(data)[0].replace("\r\n", "\n").replace("\r", "\n")
    else:
        raise ValueError("批注支持 DOCX、Markdown 和 TXT 报告。")
    if _INVALID.search(text) or len(text) > 120000:
        raise ValueError("报告包含无效字符或超过 12 万字，请先整理文档。")
    return text, document, spans


def read(name: str, data: bytes) -> str:
    return _load(name, data)[0]


def _selections(text, edits, spans, word):
    if not isinstance(edits, list) or not 1 <= len(edits) <= 32:
        raise ValueError("请一次选择 1 至 32 条批注。")
    for edit in edits:
        if (not isinstance(edit, dict) or type(edit.get("start")) is not int or type(edit.get("end")) is not int
                or not 0 <= edit["start"] < edit["end"] <= len(text)
                or text[edit["start"]:edit["end"]] != edit.get("quote")):
            raise ValueError("批注与原文不一致，请重新选择。")
        if not edit["quote"].strip() or re.search(r"[\n\t]", edit["quote"]):
            raise ValueError("请在同一段落或单元格内选择词句，跨段内容请分开批注。")
    end = 0
    for edit in sorted(edits, key=lambda item: item["start"]):
        start = edit["start"]
        if start < end:
            raise ValueError("批注选区不能重叠。")
        end = edit["end"]
        if word:
            if not any(a <= start < b for a, b, _ in spans):
                raise ValueError("所选段落包含特殊对象或保留栏，请另选正文。")
        else:
            _check_report_fields(_line(text, start))


def validate_selection(name: str, data: bytes, edits: list[dict]) -> None:
    text, document, spans = _load(name, data)
    _selections(text, edits, spans, document is not None)


def patch(name: str, data: bytes, edits: list[dict]) -> bytes:
    text, document, spans = _load(name, data)
    _selections(text, edits, spans, document is not None)
    # Original indices remain valid even for adjacent edits in the same run.
    for edit in sorted(edits, key=lambda item: item["start"], reverse=True):
        start, end, replacement = edit["start"], edit["end"], edit.get("replacement")
        if (not isinstance(replacement, str) or len(replacement) > 120000 or _INVALID.search(replacement)
                or re.search(r"[\r\n\t]", replacement)):
            raise ValueError("替换文本无效，请仅替换选中的单行词句。")
        if replacement == edit["quote"]:
            continue
        text = text[:start] + replacement + text[end:]
        if len(text) > 120000:
            raise ValueError("修订后报告超过 12 万字。")
        _check_report_fields(_line(text, start))
        for a, b, node in spans:
            if start < b and a < end:
                old = node.text or ""
                node.text = old[:max(0, start - a)] + (replacement if a <= start else "") + old[end - a:]
                if node.text and node.text != node.text.strip():
                    node.set(_SPACE, "preserve")
    if not text.strip():
        raise ValueError("修改后报告为空，已保留原文件。")
    if document is not None:
        xml = etree.tostring(document, encoding="UTF-8", xml_declaration=True, standalone=True)
        with _archive(data, word=True) as z:
            result = _repack(z, {_DOCUMENT: xml})
    else:
        original, bom, encoding = _plain(data)
        breaks = iter(re.findall(r"\r\n|\r|\n", original))
        result = bom + re.sub(r"\n", lambda _: next(breaks), text).encode(encoding)
    if read(name, result) != text:
        raise ValueError("修订后的报告与批注不一致，已保留原文件。")
    return result
