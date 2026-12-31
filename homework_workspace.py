"""Student-owned copies, versioned hand-in sets and non-executable previews."""
from __future__ import annotations

import base64
from dataclasses import dataclass
from hashlib import sha256
import io
import json
from pathlib import Path, PureWindowsPath
import re
import shutil
import stat
import tempfile
import uuid
from zipfile import BadZipFile, ZipFile

from lxml import etree

from config import canonical_directory
import homework_materials as materials
from homework_ai import _checked_name, _TEXT
from homework_codex_files import _read as read_regular
from homework_engines import has_images

_MIB = 1024 ** 2
_PERSONAL = "个人材料"
_GROUPS = {"personal": _PERSONAL, "files": "交付", "materials": "资料"}
_TEXT_TYPES = materials._TEXT | materials._EXTRA_TEXT | {"." + ext for ext in _TEXT}
_IMAGES = {".png", ".jpg", ".jpeg"}
_PERSONAL_TYPES = _TEXT_TYPES | _IMAGES | materials._DOCS | {".xlsx"}
_FINAL_TYPES = _PERSONAL_TYPES | {".zip"}
_SKIP = {"__pycache__", "node_modules", "site-packages", "venv", "env", "build", "dist",
         "target", "out", "coverage", "vendor", "credentials", "__macosx"}
_SECRET_NAME = re.compile(
    r"(^|[._ -])(?:cookies?|credentials?|secrets?|passwords?|tokens?|auth[_-]?state|"
    r"api[_-]?keys?|id_rsa|id_ed25519|private[_-]?key|service[_-]?account)([._ -]|$)", re.I)
_SECRET = re.compile(
    r"-----BEGIN (?:[A-Z0-9 ]+ )?PRIVATE KEY-----|\b(?:sk-[\w-]{20,}|AIza[\w-]{30,}|"
    r"gh[oprsu]_[\w-]{20,}|github_pat_[\w-]{20,})|"
    r"""(?:cookie|authorization|x-session-id|api[_-]?key|password|access[_-]?token|client[_-]?secret|"""
    r"""secret[_-]?access[_-]?key|\btoken)"""
    r"""['"]?\s*[:=]\s*['"]?[^\s'",;]{5,}""", re.I)
ACTIONS = {"import_files", "select_final", "remove_personal"}


@dataclass(frozen=True)
class WorkspaceImport:
    """Native file dialog result. Deliberately not constructible by the web RPC."""
    kind: str
    paths: tuple[Path, ...]


def current_task(workflow, task_id, version) -> dict:
    if not isinstance(task_id, str) or not isinstance(version, str) or not version:
        raise ValueError("请选择有效的作业。")
    task = workflow.read()["tasks"].get(task_id)
    if not task or task.get("id") != task_id or task.get("version") != version:
        raise ValueError("作业版本已变化，请刷新后再试。")
    return task


def _folder(root, task):
    if not re.fullmatch(r"[1-9][0-9]{0,18}-[1-9][0-9]{0,18}", task["id"]):
        raise ValueError("无效的作业编号。")
    folder = root / task["id"]
    if folder.resolve() != folder or not folder.is_dir():
        raise ValueError("作业目录缺失或存在链接，请重新同步。")
    return folder


def _member(root, task, group, index):
    if (not isinstance(group, str) or group not in _GROUPS or type(index) is not int
            or not 0 <= index < len(task.get(group, []))):
        raise ValueError("请选择本作业的文件。")
    folder = _folder(root, task)
    name = task[group][index]
    path = Path(name)
    if (len(path.parts) < 2 or path.parts[0] != _GROUPS[group] or ".." in path.parts
            or path.is_absolute() or PureWindowsPath(name).drive or ":" in name):
        raise ValueError("文件不在本作业范围内。")
    path = folder / path
    if path.resolve() != path or not path.is_file() or path.lstat().st_nlink != 1:
        raise ValueError("文件不存在或含链接，请重新选择。")
    return path


def _safe_name(name):
    if (name.startswith(("~", ".")) or name.casefold() in _SKIP or _SECRET_NAME.search(name)
            or _SECRET.search(name)):
        return False
    try:
        _checked_name(name)
    except ValueError:
        return False
    return True


def _source(path: Path) -> Path:
    if not isinstance(path, Path) or not path.is_absolute() or not _safe_name(path.name):
        raise ValueError("文件名或目录不符合要求，请勿选择隐藏文件、配置目录或凭据。")
    return canonical_directory(path.parent) / path.name


def _inspect_document(body, ext, *, required=True):
    """Check the decoded document and the text as normalized for model context."""
    if ext == ".pdf" and b"%PDF-" not in body[:1024]:
        raise ValueError("PDF 文件格式无效。")
    try:
        text = materials._read(io.BytesIO(body), ext)
    except Exception as exc:
        if not required:
            return  # A hand-in-only spreadsheet may exceed the smaller model input budget.
        if isinstance(exc, materials._Unavailable) and ext == ".xlsx":
            raise ValueError(str(exc)) from None
        raise ValueError("无法读取文档或源文件，请检查编码、格式和大小。") from None
    if ext == ".xlsx":
        if required and not text.strip():
            raise ValueError("未找到可见的表格数据，请将公式结果粘贴为数值后再导入。")
        # Credentials may be split across a header and a different cell.
        if re.search(r"(?im)(?:^|\t)(?:[A-Z]+\d+|R\d+C\d+)=(?:密码|密钥|cookie|authorization|"
                     r"api[_ -]?key|password|access[_ -]?token|client[_ -]?secret|token)(?:\t|$)", text):
            raise ValueError("表格可能含有密钥或登录凭据，请移除敏感列后重试。")
    normalized = re.sub(r"[\x00-\x08\x0b-\x1f]", "", text.replace("\r", "\n"))
    if (_SECRET.search(text) or (normalized != text and _SECRET.search(normalized))
            or (ext == ".ipynb" and _SECRET.search(body.decode("utf-8", "ignore")))):
        raise ValueError("材料可能含有密钥或登录凭据，请移除敏感内容后重试。")


def _inspect(path, body, *, to_model=False):
    ext = path.suffix.lower()
    if ext not in _FINAL_TYPES or not _safe_name(path.name):
        raise ValueError("文件名或类型不受支持，请选择文档、代码、数据或图片。")
    if ext == ".xlsx":
        _inspect_document(body, ext, required=to_model)
        if to_model:
            return
    if ext in _TEXT_TYPES | materials._DOCS:
        _inspect_document(body, ext)
    elif ext in _IMAGES:
        _pixels(body, 128)
    elif ext in (".zip", ".xlsx"):
        try:
            with ZipFile(io.BytesIO(body)) as z:
                if len(z.infolist()) > 2048 or sum(x.file_size for x in z.infolist()) > 128 * _MIB:
                    raise ValueError("压缩文件过大或条目过多。")
                documents, remaining = 0, 32 * _MIB
                for item in z.infolist():
                    parts = materials._zip_name(item).replace("\\", "/").rstrip("/").split("/")
                    suffix = Path(parts[-1]).suffix.lower()
                    if ((parts != ["_rels", ".rels"] and not all(_safe_name(n) for n in parts))
                            or stat.S_ISLNK(item.external_attr >> 16)
                            or item.flag_bits & 1 or suffix in {".pem", ".key", ".pfx"}):
                        raise ValueError("压缩文件中含隐藏文件、链接或敏感配置，请整理后重试。")
                    if item.is_dir() or suffix not in _TEXT_TYPES | materials._DOCS:
                        continue
                    # _archive decodes Office/PDF as well as text. Check the same
                    # bytes, without unpacking files or recursing into nested archives.
                    if suffix in materials._DOCS:
                        documents += 1
                        remaining -= item.file_size
                        if documents > 12 or item.file_size > 12 * _MIB or remaining < 0:
                            raise ValueError("压缩包内文档最多 12 份，单份 12 MiB，合计 32 MiB。")
                    elif item.file_size > 8 * _MIB:
                        raise ValueError("压缩包内单份文本不能超过 8 MiB。")
                    _inspect_document(materials._zip_read(z, item), suffix)
        except (BadZipFile, RuntimeError, OSError, NotImplementedError, materials._Unavailable):
            raise ValueError("无法读取压缩文件，请检查文件格式。") from None


def personal_paths(root, task):
    """Recheck mutable local copies before passing any to an engine."""
    if len(task.get("personal", [])) > 32:
        raise ValueError("个人材料超过 32 个文件。")
    result = []
    remaining = 16 * _MIB
    for i in range(len(task.get("personal", []))):
        path = _member(root, task, "personal", i)
        if path.suffix.lower() not in _PERSONAL_TYPES:
            raise ValueError("个人材料包含不支持的文件。")
        body = read_regular(path, min(8 * _MIB, remaining))
        _inspect(path, body, to_model=True)
        remaining -= len(body)
        result.append(path)
    return result


def revision_paths(root, task, indices):
    """Use current disk bytes, including a student's explicitly selected local edits."""
    if not isinstance(indices, list) or len(indices) > 32 or any(type(i) is not int for i in indices):
        raise ValueError("请选择至多 32 份已有文件。")
    if len(set(indices)) != len(indices):
        raise ValueError("请勿重复选择同一文件。")
    remaining = 32 * _MIB
    paths = []
    for i in indices:
        path = _member(root, task, "files", i)
        body = read_regular(path, remaining)
        _inspect(path, body, to_model=True)
        paths.append(path)
        remaining -= len(body)
    return paths


def files_changed(root, task, cache=None):
    """A display hint only. Submission always re-reads and verifies the exact file bytes."""
    if not task.get("files"):
        return False
    try:
        for index in range(len(task["files"])):
            path = _member(root, task, "files", index)
            info = path.stat()
            if not 0 < info.st_size <= 32 * _MIB:
                return True
            stamp = info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns
            saved = cache.get(path) if cache is not None else None
            if saved and saved[0] == stamp:
                digest = saved[1]
            else:
                with path.open("rb") as stream:
                    checksum = sha256()
                    for block in iter(lambda: stream.read(1024 * 1024), b""):
                        checksum.update(block)
                digest = checksum.hexdigest()
                if cache is not None:
                    if len(cache) >= 1024:
                        cache.clear()
                    cache[path] = stamp, digest
            if digest != task.get("hashes", {}).get(path.name):
                return True
    except (OSError, ValueError, RuntimeError):
        return True
    return False


def snapshot_edits(root, task):
    """Save edited files as a separate, unverified local revision for version history."""
    remaining = 32 * _MIB
    items, hashes = [], {}
    if len(task["files"]) > 32:
        raise ValueError("修改后的版本文件过多。")
    for index in range(len(task["files"])):
        path = _member(root, task, "files", index)
        data = read_regular(path, remaining)
        _inspect(path, data)
        remaining -= len(data)
        items.append((Path(path.name), data))
        hashes[path.name] = sha256(data).hexdigest()
    _, names = _snapshot(_folder(root, task), "files", items)
    return dict(files=names, hashes=hashes, engine="manual", model="本人修改", skill="",
                runs=[], finalized=False, checks=["本人编辑的文件，未重新运行实验。"],
                preview="本机修改\n" + "\n".join(hashes))


def _project(path):
    if (canonical_directory(path) != path or not path.is_dir() or path.parent == path
            or path == Path.home().resolve()):
        raise ValueError("请选择具体的实验工程目录，不能选择链接、主目录或磁盘根目录。")
    pending, visited = [path], 0
    while pending:
        folder = pending.pop()
        if folder.resolve() != folder:
            raise ValueError("工程目录发生变化，请重试。")
        for item in folder.iterdir():
            visited += 1
            if visited > 4096:
                raise ValueError("工程目录过大，请选择更具体的源码或数据目录。")
            rel = item.relative_to(path.parent)
            info = item.lstat()
            if (len(rel.parts) > 12 or not _safe_name(item.name)
                    or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
                continue
            if stat.S_ISDIR(info.st_mode):
                pending.append(item)
            elif (stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_size
                  and item.suffix.lower() in _PERSONAL_TYPES):
                yield rel, item


def _snapshot(folder, group, items):
    """Write only to a new directory. An interrupted import never replaces old bytes."""
    parent = folder / _GROUPS[group]
    if parent.resolve() != parent:
        raise ValueError("工作目录存在链接。")
    parent.mkdir(mode=0o700, exist_ok=True)
    version = uuid.uuid4().hex
    target = parent / version
    target.mkdir(mode=0o700)
    names = []
    try:
        for rel, data in items:
            path = target / rel
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            if path.resolve() != path or path.is_symlink():
                raise ValueError("目标文件含链接。")
            with path.open("xb") as out:
                out.write(data)
            names.append(str(path.relative_to(folder)))
    except Exception:
        shutil.rmtree(target, ignore_errors=True)
        raise
    return version, names


def _import_materials(root, task, selection):
    folder = _folder(root, task)
    existing = personal_paths(root, task)
    remaining = 16 * _MIB - sum(p.stat().st_size for p in existing)
    project = selection.kind == "project"
    if project and len(selection.paths) != 1:
        raise ValueError("请一次选择一个工程目录。")
    choices = (_project(_source(selection.paths[0])) if project else
               ((Path(p.name), _source(p)) for p in selection.paths))
    imported, skipped, seen = [], 0, set()
    for rel, path in choices:
        if path.suffix.lower() not in _PERSONAL_TYPES:
            raise ValueError("请选择文档、代码、图片或数据。压缩包请先解压再导入工程目录。")
        if rel.as_posix().casefold() in seen:
            raise ValueError("同批文件存在重名，请分批选择或导入工程目录。")
        seen.add(rel.as_posix().casefold())
        if len(existing) + len(imported) >= 32 or path.lstat().st_size > min(8 * _MIB, remaining):
            raise ValueError("个人材料最多 32 个文件，单个 8 MiB、合计 16 MiB。请缩小选择范围。")
        body = read_regular(path, min(8 * _MIB, remaining))
        try:
            _inspect(path, body, to_model=True)
        except ValueError:
            if not project:
                raise
            skipped += 1
            continue
        remaining -= len(body)
        imported.append((rel, body))
    if not imported:
        raise ValueError("未找到可读取的实验材料，已跳过隐藏文件、链接、敏感内容和不支持的格式。")
    version, names = _snapshot(folder, "personal", imported)
    task.update(personal=[*task.get("personal", []), *names], version=version)
    note = f"已复制 {len(names)} 份个人材料，下次生成时使用。"
    if project:
        note += "已过滤隐藏文件、链接和非材料目录。"
    if skipped:
        note += f"另已跳过 {skipped} 个无法读取或疑似含凭据的文件。"
    return note


def _final(root, task, paths):
    from homework_workflow import _hash, _history, delivery_issues

    if task.get("sync_error") or task["status"] not in {"ready", "blocked", "generated"}:
        raise ValueError("请先成功同步当前作业，再选择最终文件。")
    if not paths or len(paths) > 32:
        raise ValueError("最终清单需要 1 至 32 个文件。")
    folder = _folder(root, task)
    originals = [_member(root, task, "materials", i) for i in range(len(task["materials"]))]
    if any(_hash(p) != task["inputs"].get(n) for p, n in zip(originals, task["materials"])):
        raise ValueError("作业资料已更改，请先重新同步。")
    context, _ = materials.build_context(originals, None, "")
    issues = delivery_issues("\n".join((task["title"], task["description"],
                                       task.get("requirements_text", ""), context)), paths)
    if issues:
        raise ValueError(issues[0])
    output = []
    seen = set()
    remaining = 32 * _MIB
    for path in paths:
        if path.name.casefold() in seen:
            raise ValueError("最终文件不能重名，请先调整文件名。")
        seen.add(path.name.casefold())
        data = read_regular(path, remaining)
        _inspect(path, data)
        remaining -= len(data)
        output.append((Path(path.name), data))
    version, names = _snapshot(folder, "files", output)
    note = f"已保存 {len(names)} 份最终文件，仅在本机保存，尚未提交。"
    task.pop("before_conflict", None)
    task.pop("edited_report", None)
    task.update(history=_history(task, root), files=names, version=version, finalized=True,
                hashes={p.name: sha256(data).hexdigest() for p, data in output}, runs=[],
                preview="最终清单\n" + "\n".join(p.name for p, _ in output),
                checks=["本人选择的文件，未对本次版本重新运行实验。"], model="本人定稿",
                engine="manual", skill="", status="generated", last_error="")
    return note


def apply(root, task, action, feedback):
    """Called under the workflow lock after the active account and version check."""
    from homework_workflow import now

    if (task.get("kind") != "homework" or not task.get("can_generate")
            or task["status"] not in {"ready", "blocked", "error", "generated"}):
        raise ValueError("当前任务不能修改本机材料或交付文件。")
    changed = dict(task)
    if action == "import_files" and isinstance(feedback, WorkspaceImport) and feedback.paths:
        if feedback.kind in ("personal", "project"):
            note = _import_materials(root, changed, feedback)
        elif feedback.kind == "final":
            note = _final(root, changed, [_source(p) for p in feedback.paths])
        else:
            raise ValueError("未知导入类型。")
    elif action == "remove_personal":
        names = list(task.get("personal", []))
        if not isinstance(feedback, str) or not re.fullmatch(r"[0-9]{1,2}", feedback) or int(feedback) >= len(names):
            raise ValueError("个人材料列表已变化，请刷新。")
        names.pop(int(feedback))
        changed.update(personal=names, version=uuid.uuid4().hex)
        note = "已移出本次作业，原文件和本机副本均保留。"
    elif action == "select_final":
        try:
            indices = json.loads(feedback)
        except (ValueError, TypeError):
            raise ValueError("请选择需要保留的最终文件。") from None
        if not isinstance(indices, list) or not 1 <= len(indices) <= 32:
            raise ValueError("请选择 1 至 32 个最终文件。")
        note = _final(root, changed, [_member(root, task, "files", i) for i in indices])
    else:
        raise ValueError("请选择有效的文件操作。")
    changed.update(message=note, updated_at=now(),
                   has_images=bool(task.get("platform_has_images")) or has_images(
                       [*task["materials"], *changed.get("personal", [])], task["description"]))
    return changed


def _pixels(data, side=1440):
    from PIL import Image, ImageOps

    with Image.open(io.BytesIO(data), formats=("PNG", "JPEG", "GIF", "BMP", "WEBP", "TIFF")) as source:
        if source.width * source.height > 16_000_000:
            raise ValueError("图片分辨率过大，请先缩小图片。")
        source.thumbnail((side, side))
        image = ImageOps.exif_transpose(source).convert("RGBA")
        image.info.clear()
        output = io.BytesIO()
        image.save(output, "PNG")
    return "data:image/png;base64," + base64.b64encode(output.getvalue()).decode("ascii")


def _pdfium_worker(path, page, sender):
    """Render one page in a disposable worker. Send only a bounded PNG and count."""
    try:
        import pypdfium2 as pdfium
        with pdfium.PdfDocument(path) as pdf:
            count = len(pdf)
            if not 1 <= page <= count <= 1000:
                return
            item = pdf[page - 1]
            width, height = item.get_size()
            if not (0 < width <= 100000 and 0 < height <= 100000):
                return
            bitmap = item.render(scale=min(2.0, 1440 / max(width, height)))
            out = io.BytesIO()
            bitmap.to_pil().save(out, "PNG")
            if out.tell() <= 8 * _MIB:
                sender.send_bytes(count.to_bytes(2, "big") + out.getvalue())
    except Exception:
        pass
    finally:
        sender.close()


def _pdfium(path, page):
    import multiprocessing

    ctx = multiprocessing.get_context("spawn")
    reader, writer = ctx.Pipe(duplex=False)
    with reader, writer:
        worker = ctx.Process(target=_pdfium_worker, args=(str(path), page, writer))
        worker.start()
        writer.close()
        try:
            if reader.poll(15):
                payload = reader.recv_bytes(8 * _MIB + 2)
                return int.from_bytes(payload[:2], "big"), payload[2:]
        finally:
            if worker.is_alive():
                worker.kill()
            worker.join(timeout=2)
            worker.close()
    raise ValueError("预览 PDF 超时。")


def _pdf(data, page):
    import sys

    with tempfile.TemporaryDirectory() as temp:
        path = Path(temp) / "preview.pdf"
        path.write_bytes(data)
        try:
            if sys.platform == "win32":
                count, image = _pdfium(path, page)
            else:
                # Prefer the system-wide binaries installed by poppler-utils.
                def tool(name):
                    binary = Path("/usr/bin") / name
                    return str(binary) if binary.is_file() else name
                info = materials._run([tool("pdfinfo"), str(path)], 128 * 1024)
                count = int(re.findall(rb"(?m)^Pages:\s+([0-9]+)\s*$", info)[-1])
                if not page <= count <= 1000:
                    raise ValueError("页码超出范围。")
                image = materials._run([tool("pdftoppm"), "-singlefile", "-png", "-scale-to", "1440",
                                        "-f", str(page), "-l", str(page), str(path)], 8 * _MIB)
            if not 1 <= page <= count <= 1000:
                raise ValueError("页码超出范围。")
            return dict(kind="pdf", image=_pixels(image), page=page, pages=count)
        except (OSError, EOFError, ValueError, IndexError, RuntimeError, materials._Unavailable):
            raw = materials._read(path, ".pdf")
            pages = raw.strip("\f").split("\f")
            if not raw.strip() or page > len(pages):
                raise ValueError("无法显示该页，请核对页码或用本机阅读器打开。")
            return dict(kind="pdf", text=pages[page-1][:120000], page=page, pages=len(pages),
                        truncated=len(pages[page-1]) > 120000, warning="页面渲染不可用，仅显示提取的文字。")


def _word(data):
    """Read a limited document body and local embedded pictures, never external URLs."""
    blocks, remaining, budget = [], 120000, 5 * _MIB
    truncated = False
    with ZipFile(io.BytesIO(data)) as z:
        if len(z.infolist()) > 4096:
            raise ValueError("Word 条目过多，无法预览。")

        def entry(name, limit):
            item = z.getinfo(name)
            if not materials._safe_member(name, item, limit):
                raise ValueError("Word 内容超过预览限制。")
            return materials._zip_read(z, item)

        def xml(name):
            parser = etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False)
            root = etree.fromstring(entry(name, 6 * _MIB), parser)
            if root.getroottree().docinfo.doctype:
                raise ValueError("无法预览含 DTD 的文档。")
            return root

        def prose(node):
            nonlocal remaining, truncated
            text = "".join(x.text or "" for x in node.iter("{*}t"))
            truncated |= len(text) > remaining
            part = text[:remaining]
            remaining -= len(part)
            return part

        images = {}
        rels = "word/_rels/document.xml.rels"
        if rels in z.namelist():
            for rel in xml(rels):
                target = rel.get("Target", "")
                if (rel.get("TargetMode", "Internal") == "Internal"
                        and re.fullmatch(r"media/[^/\\:]+\.(?:png|jpe?g)", target, re.I)):
                    images[rel.get("Id")] = "word/" + target
        body = xml("word/document.xml").find("{*}body")
        if body is None:
            raise ValueError("未找到 Word 正文。")
        n_images = 0
        for item in body:
            if not remaining or len(blocks) >= 1000:
                truncated = True
                break
            if item.tag.endswith("}p"):
                text = prose(item)
                if text:
                    blocks.append(dict(kind="text", text=text))
            elif item.tag.endswith("}tbl"):
                table = []
                rows = item.findall("{*}tr")
                truncated |= len(rows) > 100
                for row in rows[:100]:
                    cells = row.findall("{*}tc")
                    truncated |= len(cells) > 30
                    table.append([prose(cell) for cell in cells[:30]])
                blocks.append(dict(kind="table", rows=table))
            for blip in item.iter("{*}blip"):
                key = next((v for k, v in blip.attrib.items() if k.endswith("}embed")), None)
                if not key or key not in images or n_images >= 10 or budget <= 0:
                    truncated = True
                    continue
                n_images += 1
                try:
                    image = _pixels(entry(images[key], 8 * _MIB), 900)
                    budget -= len(image)
                    if budget >= 0:
                        blocks.append(dict(kind="image", image=image))
                    else:
                        truncated = True
                except Exception:
                    truncated = True
    return dict(kind="docx", blocks=blocks, truncated=truncated,
                warning="预览显示正文、表格与内嵌图片，分页和样式请以 Word 原件为准。")


def preview(root, task, group, index, page=1):
    if type(page) is not int or not 1 <= page <= 1000:
        raise ValueError("无效的页码。")
    path = _member(root, task, group, index)
    ext = path.suffix.lower()
    if ext not in _FINAL_TYPES | {".bmp", ".gif", ".webp", ".tif", ".tiff"}:
        raise ValueError("此格式暂不支持预览，请定位原文件。")
    if ext != ".pdf" and page != 1:
        raise ValueError("无效的页码。")
    data = read_regular(path, (4 if ext in _TEXT_TYPES else 8 if ext == ".xlsx" else 32) * _MIB)
    result = dict(success=True, name=path.name, text="", image="", blocks=[], page=1, pages=1,
                  warning="", truncated=False)
    if ext == ".pdf":
        result.update(_pdf(data, page))
    elif ext == ".docx":
        result.update(_word(data))
    elif ext in _IMAGES | {".bmp", ".gif", ".webp", ".tif", ".tiff"}:
        result.update(kind="image", image=_pixels(data))
    elif ext == ".zip":
        with ZipFile(io.BytesIO(data)) as z:
            names = z.namelist()
            result.update(kind="text", text="\n".join(s[:255] for s in names[:300]),
                          truncated=len(names) > 300, warning="仅显示压缩包内的文件清单。")
    else:
        text = materials._read(io.BytesIO(data), ext)
        result.update(kind="text", text=text[:120000], truncated=len(text) > 120000)
        if ext in {".doc", ".pptx"}:
            result.update(warning="本格式仅预览正文。")
        elif ext == ".xlsx":
            result.update(warning="仅显示可见单元格的原始值，不显示公式和公式缓存、隐藏内容或版式。")
    return result
