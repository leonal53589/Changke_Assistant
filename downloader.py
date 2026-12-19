"""Incremental file transfers, scoped checksums and resumable downloads."""
import hashlib
import json
import os
import re
import shutil
import tempfile
import time
from collections.abc import Callable
from pathlib import Path, PureWindowsPath
from threading import Event
from urllib.parse import urlsplit

import requests
from filelock import FileLock, Timeout
from tqdm import tqdm

from config import (
    DOWNLOAD_CHUNK_SIZE, DOWNLOAD_TIMEOUT, MANIFEST_FILENAME, MAX_RETRIES, RETRY_BACKOFF,
    canonical_directory,
)
from tronclass_client import DownloadableFile, TronClassClient, school_download_url

def sanitize_name(name: str, fallback: str = "unnamed") -> str:
    """Leave room for a revision suffix and the partial-file metadata on either OS."""
    clean = re.sub(r'[\\/:*?"<>|\x00-\x1f\x7f]+', "_", name or "").strip(" .") or fallback
    if PureWindowsPath(clean).is_reserved():
        clean = "_" + clean
    if len(clean.encode()) > 180:
        suffix = Path(clean).suffix
        if len(suffix.encode()) > 32:
            suffix = ""
        tail = "-" + hashlib.sha256(clean.encode()).hexdigest()[:10] + suffix
        clean = clean.encode()[:180 - len(tail.encode())].decode(errors="ignore").rstrip(" .") + tail
    return clean


def _atomic_json(path: Path, data):
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, delete=False) as f:
        temp = Path(f.name)
        try:
            json.dump(data, f, ensure_ascii=False, indent=2)
            f.flush()
            os.fsync(f.fileno())
            f.close()
            temp.replace(path)
        finally:
            f.close()
            temp.unlink(missing_ok=True)


def _digest(path):
    sha = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            sha.update(block)
    return sha.hexdigest()


def _key(account, course_id, file_id):
    # Delimit components unambiguously even when older callers pass a non-numeric ID.
    return json.dumps([str(account or ""), str(course_id or ""), str(file_id)], separators=(",", ":"))


def _same_version(entry, name, size, modified):
    return (entry.get("name") == sanitize_name(name) and (not size or entry.get("size") == size)
            and entry.get("modified", "") == (modified or ""))


class ManifestManager:
    """Keep only durable metadata. Persist each update against the latest locked snapshot."""

    def __init__(self, root_dir: Path):
        self.root_dir = Path(root_dir).resolve()
        self.root_dir.mkdir(parents=True, exist_ok=True)
        self.manifest_file = self.root_dir / MANIFEST_FILENAME
        self._lock = FileLock(str(self.manifest_file) + ".lock", timeout=10)
        self.records = {}
        self._seen = None
        self.refresh()

    def _stamp(self):
        if self.manifest_file.is_symlink():
            raise ValueError("下载清单不能是符号链接。")
        try:
            st = self.manifest_file.stat()
            return (st.st_ino, st.st_mtime_ns, st.st_size)
        except FileNotFoundError:
            return ()

    def _read(self):
        if not self._stamp():
            return {}, False
        try:
            data = json.loads(self.manifest_file.read_text("utf-8"))
            if not isinstance(data, dict) or not all(isinstance(v, dict) for v in data.values()):
                raise ValueError
        except (ValueError, RecursionError):
            raise RuntimeError("下载清单损坏，请先备份并检查清单。") from None
        changed = False
        for entry in data.values():
            for key in ("url", "download_url", "source_url"):
                if key in entry:
                    changed = True
                    del entry[key]
        return data, changed

    def refresh(self):
        if self._stamp() == self._seen:
            return
        with self._lock:
            self.records, migrated = self._read()
            if migrated:
                _atomic_json(self.manifest_file, self.records)
            self._seen = self._stamp()

    def _update(self, changes, removed=()):
        with self._lock:
            latest, _ = self._read()
            for key in removed:
                if latest.get(key) == self.records.get(key):
                    latest.pop(key, None)
            latest.update(changes)
            _atomic_json(self.manifest_file, latest)
            self.records = latest
            self._seen = self._stamp()

    def _valid_path(self, entry) -> Path | None:
        try:
            path = self.root_dir / entry["path"]
            if (not path.is_relative_to(self.root_dir) or path.resolve() != path or not path.is_file()
                    or path.stat().st_size != entry["size"] or not entry["size"] or not entry.get("sha256")):
                return None
            return path if _digest(path) == entry["sha256"] else None
        except (KeyError, TypeError, ValueError, RuntimeError, OSError):
            return None

    def find(self, account, course_id, file_id, name, size, modified="") -> Path | None:
        self.refresh()
        entry = self.records.get(_key(account, course_id, file_id))
        if entry and _same_version(entry, name, size, modified):
            return self._valid_path(entry)
        return None

    def _local_file(self, path: Path) -> Path:
        # A Windows temp path may use a short directory name, unlike the resolved manifest root.
        path = Path(path).absolute()
        path = canonical_directory(path.parent) / path.name
        if (not path.is_relative_to(self.root_dir) or path.is_symlink() or path.resolve() != path
                or not path.is_file()):
            raise ValueError("文件必须位于下载目录内，不能是符号链接。")
        return path

    def register(self, account, course_id, file_id, name, size, modified, path):
        path = self._local_file(path)
        actual = path.stat().st_size
        if not actual or (size and size != actual):
            raise ValueError("下载文件大小不完整。")
        record = {
            "path": path.relative_to(self.root_dir).as_posix(), "size": actual, "name": sanitize_name(name),
            "modified": modified or "", "sha256": _digest(path),
            "time": time.strftime("%Y-%m-%d %H:%M:%S"),
        }
        self._update({_key(account, course_id, file_id): record})

    # Compatibility helpers for old callers. A pre-upgrade entry with only a size
    # is insufficient to prove identity or authorize reuse across accounts.
    def is_downloaded(self, file_id: str, local_path: Path, expected_size: int = 0) -> bool:
        self.refresh()
        entry = self.records.get(str(file_id))
        if not entry or (expected_size and expected_size != entry.get("size")):
            return False
        try:
            return self._valid_path(entry) == self._local_file(local_path)
        except (OSError, ValueError, RuntimeError):
            return False

    def record_download(self, file_id: str, local_path: Path, size: int, url: str = ""):
        path = self._local_file(local_path)
        if path.stat().st_size != size:
            raise ValueError("下载文件校验失败。")
        self._update({str(file_id): {"path": path.relative_to(self.root_dir).as_posix(),
                                     "size": size, "sha256": _digest(path)}})


def _reason(exc):
    """Never pass raw transport errors with signed URLs or system paths to logs."""
    if isinstance(exc, requests.Timeout):
        return "网络请求超时。"
    if isinstance(exc, requests.RequestException):
        return "无法连接文件服务器，请检查网络。"
    if isinstance(exc, _TransferError):
        return str(exc)
    if isinstance(exc, PermissionError):
        return "登录失效、无下载权限或目录不可写。"
    if isinstance(exc, Timeout):
        return "下载目录忙，请等待其他下载完成。"
    if isinstance(exc, OSError):
        return "写入或传输未完成，请检查磁盘空间、目录权限和网络。"
    return "无法完成下载，请检查登录状态、下载地址及下载清单。"


class _TransferError(RuntimeError):
    pass


def _partial(target, identity):
    """Only reuse a partial whose recorded owner and bytes match. Protect unrelated .tmp files."""
    for n in range(100):
        part = target.with_name(target.name + (f".{n}" if n else "") + ".tmp")
        sidecar = part.with_name(part.name + ".json")
        if part.is_symlink() or sidecar.is_symlink():
            continue
        if not part.exists() and not sidecar.exists():
            return part, sidecar, 0, ""
        if not all(p.is_file() and p.stat().st_nlink == 1 for p in (part, sidecar)):
            continue
        try:
            if sidecar.stat().st_size > 8192:
                continue
            meta = json.loads(sidecar.read_text("utf-8"))
            size = part.stat().st_size
            etag = meta["etag"]
            if meta["identity"] == identity and meta["size"] == size and meta["sha256"] == _digest(part):
                if size and re.fullmatch(r'"[^"\r\n]+"', etag):
                    return part, sidecar, size, etag
                return part, sidecar, 0, ""
        except (OSError, ValueError, TypeError, KeyError, RecursionError):
            continue
    raise _TransferError("同名临时文件过多，请检查下载目录。")


def check_download_content(headers, data, filename):
    content_type = headers.get("Content-Type", "").split(";")[0].strip().lower()
    suffix = Path(filename).suffix.lower()
    lead = data[:1024].lstrip(b"\xef\xbb\xbf \r\n\t").lower()
    html = content_type in ("text/html", "application/xhtml+xml") or lead.startswith((b"<!doctype html", b"<html"))
    if (html and (suffix not in (".html", ".htm") or b"login" in lead or b"<form" in lead)
            or content_type in ("application/json", "application/problem+json") and suffix != ".json"):
        raise _TransferError("返回的是登录页面或接口信息，请重新登录并核对文件。")


class Downloader:
    def __init__(self, download_root: Path, session: requests.Session, *, account=None):
        self.download_root = Path(download_root).resolve()
        self.session = session
        self.account = account
        self.manifest = ManifestManager(self.download_root)

    def _location(self, course, item):
        folder = sanitize_name(course, "未命名课程")
        parts = [sanitize_name(p) for p in item.relative_dir.split("/") if p.strip()]
        filename = sanitize_name(item.file_name, "附件")
        target = self.download_root.joinpath(folder, *parts, filename)
        if target.resolve() != target:
            raise ValueError("下载目录不能包含符号链接。")
        return target

    def _entry(self, item):
        return (self.account, item.course_id, item.file_id, item.file_name, item.file_size, item.modified)

    def status(self, course_name, item):
        if not item.allowed:
            return "restricted"
        if self.manifest.find(*self._entry(item)):
            return "downloaded"
        entry = self.manifest.records.get(_key(*self._entry(item)[:3]))
        if entry and not _same_version(entry, item.file_name, item.file_size, item.modified):
            return "updated"
        return "conflict" if self._location(course_name, item).exists() else "new"

    def _request(self, item, headers):
        url = TronClassClient(self.session).resolve_download_url(item)
        for _ in range(5):
            if re.search(r"/(?:login|authserver)(?:/|$)", urlsplit(url).path, re.I):
                raise PermissionError
            response = self.session.get(url, headers=headers, stream=True, timeout=DOWNLOAD_TIMEOUT,
                                        allow_redirects=False)
            if response.status_code not in (301, 302, 303, 307, 308):
                return response
            response.close()
            url = school_download_url(response.headers.get("Location"), url)
        raise _TransferError("下载重定向次数过多。")

    def _stream(self, item, target, progress, cancel):
        identity = list(self._entry(item))
        part, sidecar, offset, etag = _partial(target, identity)
        headers = {"Accept-Encoding": "identity"}
        if offset:
            headers.update({"Range": f"bytes={offset}-", "If-Range": etag})
        resp = self._request(item, headers)
        try:
            if resp.status_code == 416 and offset:
                resp.close()
                resp = self._request(item, {"Accept-Encoding": "identity"})
                offset, etag = 0, ""
            if cancel is not None and cancel.is_set():
                return False
            actual_etag = resp.headers.get("ETag", "")
            if resp.status_code == 206:
                match = re.fullmatch(r"bytes (\d+)-(\d+)/(\d+)", resp.headers.get("Content-Range", "").strip())
                if (not offset or not match or int(match[1]) != offset or int(match[2]) < offset
                        or int(match[2]) + 1 != int(match[3]) or (actual_etag and actual_etag != etag)):
                    raise _TransferError("续传版本或起始位置不匹配，已保留原断点。")
                total = int(match[3])
            elif resp.status_code == 200:
                offset, etag = 0, actual_etag
                total = int(resp.headers.get("Content-Length", item.file_size or 0))
            else:
                raise _TransferError(f"下载失败（HTTP {resp.status_code}）。")
            if item.file_size and total and int(item.file_size) != total:
                raise _TransferError("服务器文件大小与课程记录不匹配，请刷新列表。")
            check_download_content(resp.headers, b"", target.name)
            written = offset
            if progress:
                progress(written, total)
            if cancel is not None and cancel.is_set():
                return False
            complete = False
            with part.open("ab" if offset else "wb" if sidecar.exists() else "xb") as stream:
                try:
                    with tqdm(total=total or None, initial=offset, unit="B", unit_scale=True,
                              unit_divisor=1024, desc=f"下载中 {target.name[:20]}", leave=False,
                              disable=progress is not None) as bar:
                        for chunk in resp.iter_content(chunk_size=DOWNLOAD_CHUNK_SIZE):
                            if cancel is not None and cancel.is_set():
                                return False
                            if not chunk:
                                continue
                            if not written:
                                check_download_content(resp.headers, chunk, target.name)
                            written += stream.write(chunk)
                            bar.update(len(chunk))
                            if progress:
                                progress(written, total)
                            if cancel is not None and cancel.is_set():
                                return False
                    if not written or (total and written != total):
                        raise _TransferError(f"文件大小不完整，收到 {written} 字节，预期 {total} 字节。")
                    stream.flush()
                    os.fsync(stream.fileno())
                    complete = True
                finally:
                    stream.flush()
                    if complete:
                        sidecar.unlink(missing_ok=True)
                    else:
                        validator = etag if written < total and re.fullmatch(r'"[^"\r\n]+"', etag) else ""
                        _atomic_json(sidecar, dict(identity=identity, etag=validator, size=written, sha256=_digest(part)))
            with part.open("rb") as f:
                check_download_content(resp.headers, f.read(1024), target.name)
            return part
        finally:
            resp.close()

    def download_file(self, course_name: str, item: DownloadableFile, max_retries: int = MAX_RETRIES,
                      silent_skip: bool = False, *, progress: Callable[[int, int], None] | None = None,
                      cancel: Event | None = None) -> tuple[bool, str, str | None]:
        stopped = (False, "[已停止] 保留已下载的部分", None)
        if not item.allowed:
            return False, "[受限] 教师未开放下载。", "无下载权限。"
        if cancel is not None and cancel.is_set():
            return stopped
        try:
            original = self._location(course_name, item)
            # A duplicate suffix may itself be the requested name of another download.
            token = hashlib.sha256(str(original.parent).casefold().encode()).hexdigest()[:24]
            lock = self.download_root / ".download-locks"
            if lock.is_symlink():
                raise ValueError
            lock.mkdir(exist_ok=True)
            with FileLock(str(lock / token), timeout=5):
                if self.manifest.find(*self._entry(item)):
                    return False, f"[增量跳过] 已校验 {original.name}", None
                target = original
                index = 0
                while target.exists() or target.is_symlink():
                    index += 1
                    name = f"{original.stem} ({index}){original.suffix}"
                    target = original.with_name(name)
                target.parent.mkdir(parents=True, exist_ok=True)
                if target.parent.resolve() != target.parent:
                    raise ValueError
                for attempt in range(max(1, max_retries)):
                    if cancel is not None and cancel.is_set():
                        return stopped
                    try:
                        part = self._stream(item, target, progress, cancel)
                        if not part:
                            return stopped
                    except Exception as exc:
                        err = _reason(exc)
                        if attempt + 1 >= max_retries or isinstance(exc, (PermissionError, ValueError)):
                            return False, f"[下载失败] {target.name} · {err}", err
                        delay = RETRY_BACKOFF * (attempt + 1)
                        if cancel is not None:
                            if cancel.wait(delay):
                                return stopped
                        else:
                            time.sleep(delay)
                        continue
                    if cancel is not None and cancel.is_set():
                        return stopped
                    if target.exists() or target.is_symlink():
                        raise _TransferError("同名文件已出现，保留本地文件。")
                    part.replace(target)
                    self.manifest.register(*self._entry(item), target)
                    note = "已另存" if index else "下载完成"
                    return True, f"[{note}] {target.relative_to(self.download_root)}", None
        except Exception as exc:
            err = _reason(exc)
            return False, f"[下载失败] {err}", err

    def clean_duplicate_homework_in_courseware(self) -> list[str]:
        """Legacy explicit cleanup. Compare every file, never infer equality from a directory name."""
        removed, forgotten = [], []
        for course in self.download_root.iterdir():
            source, dest = course / "课件", course / "作业"
            if not source.is_dir() or not dest.is_dir() or any(p.is_symlink() for p in (course, source, dest)):
                continue
            for old in source.iterdir():
                copy = dest / old.name
                if not old.is_dir() or not copy.is_dir() or old.is_symlink() or copy.is_symlink():
                    continue
                files = list(old.rglob("*"))
                if not files or any(p.is_symlink() or (copy / p.relative_to(old)).is_symlink() for p in files):
                    continue
                if any(not other.is_file() or _digest(p) != _digest(other)
                       for p in files if not p.is_dir() for other in (copy / p.relative_to(old),)):
                    continue
                prefix = old.relative_to(self.download_root).as_posix()
                shutil.rmtree(old)
                removed.append(prefix)
                forgotten.extend(k for k, v in self.manifest.records.items() if v.get("path", "").startswith(prefix + "/"))
        if forgotten:
            self.manifest._update({k: v for k, v in self.manifest.records.items() if k not in forgotten}, forgotten)
        return removed
