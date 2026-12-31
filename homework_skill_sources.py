"""Preview one text-only report skill. No extraction, execution or installation."""
from __future__ import annotations

import io
from pathlib import Path, PurePosixPath
import re
import stat
import time
import unicodedata
from urllib.parse import quote, unquote, urlsplit
from zipfile import BadZipFile, ZIP_DEFLATED, ZIP_STORED, ZipFile
import zlib

import requests

from config import canonical_directory

_MAX_CHARS = 40_000
_MAX_FILE = 4 * _MAX_CHARS
_MAX_ARCHIVE = 8 * 1024 * 1024
_MAX_EXPANDED = 32 * 1024 * 1024
_MAX_ENTRIES = 2048
_MAX_REFERENCES = 32
_TEXT = {".md", ".txt"}
_INVALID_URL = "请粘贴公开 GitHub 仓库、Skill 目录或 Markdown、TXT 文件的 HTTPS 链接，不带查询参数。"


def _decode(raw: bytes) -> str:
    from homework_workspace import _SECRET

    try:
        text = raw.decode("utf-8-sig").replace("\r\n", "\n").replace("\r", "\n")
    except UnicodeError:
        raise ValueError("Skill 和参考资料必须是 UTF-8 编码的文本。") from None
    if not text.strip() or re.search(r"[\x00-\x08\x0b-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]", text):
        raise ValueError("Skill 或参考资料为空或含非文本内容。")
    if _SECRET.search(text):
        raise ValueError("Skill 或参考资料可能含有密钥或登录凭据，请移除后重试。")
    return text.strip()


def _preview(source, filename, main, references, read):
    from homework_workspace import _safe_name

    if len(references) > _MAX_REFERENCES:
        raise ValueError("每个 Skill 最多附带 32 份参考资料。")
    if not all(_safe_name(name) for name in [filename, *references]):
        raise ValueError("Skill 文件名不安全，不能包含隐藏文件或凭据。")
    text = _decode(read(main))
    # The name is just a preview label. Never evaluate YAML tags or follow links.
    header = re.match(r"---\n(.*?)\n---(?:\n|$)", text[:4096], re.S)
    label = re.search(r"^name:[ \t]*(.+)$", header[1], re.M) if header else None
    if not label:
        label = re.search(r"^#[ \t]+(.+)$", text, re.M)
    name = (label[1].strip(" \t'\"") if label else "") or PurePosixPath(filename).stem
    for ref in sorted(references, key=str.casefold):
        text += f"\n\n## references/{ref}\n\n" + _decode(read(references[ref]))
        if len(text) > _MAX_CHARS:
            break
    if len(text) > _MAX_CHARS:
        raise ValueError("Skill 与参考资料合计不能超过 40000 字，请精简后再导入。")
    return {"name": name.replace("\t", " ")[:80], "text": text, "source": source}


def local(path: Path, *, folder: bool | None = None) -> dict:
    """A single selected text file does not authorize reading its neighbours."""
    from homework_workspace import _source, read_regular

    def read(file, limit=_MAX_FILE):
        try:
            return read_regular(file, limit)
        except ValueError:
            raise ValueError("Skill 文件缺失、为空、包含链接或过大，请检查文件和目录结构。") from None

    try:
        # Avoid Windows device paths, network shares and alternate data streams.
        if (not isinstance(path, Path) or not path.is_absolute() or path.drive.startswith("\\\\")
                or any(":" in part for part in path.parts[1:])):
            raise ValueError("请选择本机上的 Skill 文件或目录。")
        path = _source(path)
        directory = path.is_dir()
        if folder is not None and folder != directory:
            raise ValueError("所选类型不匹配，请重新选择文件或文件夹。")
        if directory:
            path = canonical_directory(path)
            if not (path / "SKILL.md").is_file():
                raise ValueError("所选目录中没有 SKILL.md，请直接选择包含该文件的目录。")
            refs = path / "references"
            references = {}
            if refs.exists() or refs.is_symlink():
                for index, file in enumerate(canonical_directory(refs).iterdir()):
                    if index >= _MAX_ENTRIES:
                        raise ValueError("参考资料目录条目过多。")
                    if file.suffix.lower() in _TEXT:
                        references[file.name] = file
            return _preview(path.name, "SKILL.md", path / "SKILL.md", references, read)
        if path.suffix.lower() == ".zip":
            return _archive(read(path, _MAX_ARCHIVE), path.name)
        if path.suffix.lower() in _TEXT:
            return _preview(path.name, path.name, path, {}, read)
    except (OSError, RuntimeError, UnicodeError):
        raise ValueError("无法读取所选 Skill，请检查文件和访问权限。") from None
    raise ValueError("请选择 Markdown、TXT、ZIP 文件或含 SKILL.md 的目录。")


def _valid_part(part: str) -> bool:
    return (bool(part) and part not in {".", ".."} and part == part.strip()
            and not re.search(r"[/\\:\x00-\x1f\x7f-\x9f\ud800-\udfff\u202a-\u202e\u2066-\u2069]", part))


def _index(archive, remote):
    if len(archive.infolist()) > _MAX_ENTRIES:
        raise ValueError("Skill 压缩包最多包含 2048 个条目。")
    expanded, root = 0, None
    files, seen = {}, set()
    for info in archive.infolist():
        raw = info.orig_filename.removesuffix("/")
        parts = raw.split("/")
        unique = unicodedata.normalize("NFC", raw).casefold()
        expanded += info.file_size
        if expanded > _MAX_EXPANDED:
            raise ValueError("Skill 压缩包解压总大小超过 32 MiB。")
        if (not raw or len(raw) > 512 or not all(map(_valid_part, parts))
                or unique in seen or info.flag_bits & 1
                or info.compress_type not in (ZIP_STORED, ZIP_DEFLATED)
                or stat.S_IFMT(info.external_attr >> 16) not in
                (0, stat.S_IFDIR if info.is_dir() else stat.S_IFREG)):
            raise ValueError("压缩包内有不安全或重复的路径、链接、加密文件或不支持的格式。")
        seen.add(unique)
        if remote:  # codeload adds a single repository-and-ref directory.
            root = root or parts[0]
            if root != parts[0] or (len(parts) == 1 and not info.is_dir()):
                raise ValueError("GitHub 仓库压缩包结构异常。")
            parts = parts[1:]
        if not info.is_dir() and "__MACOSX" not in parts:
            files[PurePosixPath(*parts)] = info
    return files


def _archive(raw, source, mode="", target=PurePosixPath()):
    try:
        with ZipFile(io.BytesIO(raw)) as archive:
            files = _index(archive, remote=bool(mode))
            if mode == "blob":
                candidates = [target] if target in files else []
            else:
                candidates = [file for file in files if file.name.lower() == "skill.md"
                              and file.is_relative_to(target)]
                if mode == "tree" and target / "SKILL.md" in candidates:
                    candidates = [target / "SKILL.md"]
            if not candidates:
                raise ValueError("找不到指定的 Skill，请检查文件路径或选择含 SKILL.md 的目录。")
            if len(candidates) > 1:
                raise ValueError("找到多个 Skill，请粘贴其中一个的 GitHub 目录链接或在本机选择单个目录。")
            main = candidates[0]
            references = {}
            if main.name.lower() == "skill.md":
                references = {file.name: entry for file, entry in files.items()
                              if file.parent == main.parent / "references" and file.suffix.lower() in _TEXT}

            def read(entry):
                if entry.file_size > _MAX_FILE:
                    raise ValueError("Skill 或参考资料文件过大。")
                with archive.open(entry) as stream:
                    data = stream.read(_MAX_FILE + 1)
                if len(data) != entry.file_size:
                    raise ValueError("Skill 文件长度与清单不一致。")
                return data

            return _preview(source, main.name, files[main], references, read)
    except (BadZipFile, RuntimeError, OSError, EOFError, UnicodeError, zlib.error):
        raise ValueError("无法读取 Skill 压缩包，请检查格式和完整性。") from None


def _github_url(url):
    from homework_workspace import _SECRET, _safe_name

    if (not isinstance(url, str) or len(url) > 1024 or _SECRET.search(url)
            or re.search(r"[\x00-\x20\x7f?#\\]", url)):
        raise ValueError(_INVALID_URL)
    try:
        parsed = urlsplit(url)
        parts = [unquote(part, errors="strict") for part in parsed.path.removesuffix("/").split("/")[1:]]
    except (UnicodeError, ValueError):
        raise ValueError(_INVALID_URL) from None
    host = parsed.netloc.lower()
    if (parsed.scheme != "https" or host not in {"github.com", "raw.githubusercontent.com"} or len(parts) < 2
            or not all(_valid_part(p) and not re.search(r"[%?#]", p) and not _SECRET.search(p)
                       for p in parts)):
        raise ValueError(_INVALID_URL)
    owner, repo, *tail = parts
    repo = repo.removesuffix(".git")
    if (not re.fullmatch("[A-Za-z0-9-]{1,39}", owner)
            or not re.fullmatch("[A-Za-z0-9_][A-Za-z0-9_.-]{0,99}", repo)):
        raise ValueError(_INVALID_URL)
    source = f"https://github.com/{owner}/{repo}"
    mode, ref, path = "repo", "HEAD", []
    # Translate raw file links to the same canonical blob link. Only codeload is contacted.
    if host == "raw.githubusercontent.com":
        if tail[:2] in (["refs", "heads"], ["refs", "tags"]):
            tail = tail[2:]
        tail.insert(0, "blob")
    if tail:
        if len(tail) < 2 or tail[0] not in {"tree", "blob"}:
            raise ValueError(_INVALID_URL)
        mode, ref, *path = tail
        if (not re.fullmatch(r"[\w-][\w.-]{0,199}", ref, re.ASCII) or ".." in ref
                or (mode == "blob" and (not path or PurePosixPath(*path).suffix.lower() not in _TEXT
                                        or not _safe_name(path[-1])))):
            raise ValueError(_INVALID_URL)
        source += "/" + "/".join(quote(part, safe="") for part in tail)
        if len(source) > 4096:
            raise ValueError(_INVALID_URL)
    return f"https://codeload.github.com/{owner}/{repo}/zip/{ref}", source, mode, PurePosixPath(*path)


def github(url: str) -> dict:
    """Fetch a public repository snapshot without inheriting cookies, netrc or proxy credentials."""
    endpoint, source, mode, target = _github_url(url)
    start = time.monotonic()
    data = bytearray()
    try:
        with requests.Session() as session:
            session.trust_env = False
            with session.get(endpoint, stream=True, timeout=(5, 15), allow_redirects=False,
                             headers={"Accept-Encoding": "identity"}) as response:
                if response.status_code != 200 or response.headers.get("Content-Encoding", "identity") != "identity":
                    raise ValueError("无法下载 GitHub Skill，请检查仓库是否公开、分支是否存在。")
                size = response.headers.get("Content-Length")
                if size is not None and (not re.fullmatch(r"[0-9]{1,10}", size) or int(size) > _MAX_ARCHIVE):
                    raise ValueError("仓库压缩包大小无效或超过 8 MiB，请改用本地文件。")
                for chunk in response.iter_content(64 * 1024):
                    if len(data) + len(chunk) > _MAX_ARCHIVE:
                        raise ValueError("仓库压缩包超过 8 MiB，请改用本地文件。")
                    if time.monotonic() - start > 35:
                        raise ValueError("下载 GitHub Skill 超时，请稍后重试。")
                    data.extend(chunk)
                if size is not None and len(data) != int(size):
                    raise ValueError("下载 GitHub Skill 不完整，请重试。")
    except (requests.RequestException, OSError):
        raise ValueError("无法连接 GitHub，请检查网络或选择已下载的本地文件。") from None
    return _archive(data, source, mode, target)
