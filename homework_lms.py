"""Read the student's TronClass dashboard. Writes are isolated in LiveSubmission."""
from __future__ import annotations

import hashlib
import io
import json
import mimetypes
import re
import tempfile
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urljoin, urlsplit

import requests
from lxml import html
from PIL import Image

from config import BASE_URL, DOWNLOAD_CHUNK_SIZE, DOWNLOAD_TIMEOUT, REQUEST_TIMEOUT, canonical_directory
from downloader import check_download_content, sanitize_name
from tronclass_client import (TronClassClient, course_uploads, download_allowed, explicitly_downloadable,
                              homework_uploads, school_download_url, student_view)

CST = timezone(timedelta(hours=8))
MEDIA = re.compile(r"(?:lms|media\d*)\.szu\.edu\.cn")
_RICH_TIME = r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z"
_RICH_SOURCE = re.compile(r"(?:https://lms\.szu\.edu\.cn(?::443)?)?/api/uploads/([1-9][0-9]{0,18})/in-rich-content"
                          + rf"(?:\?created_at=({_RICH_TIME}))?")
_MAX_IMAGE = 8 * 1024 * 1024


def number(value) -> int:
    if not str(value).isascii() or not str(value).isdigit() or int(value) <= 0:
        raise ValueError("畅课返回的编号无效，请重新同步。")
    return int(value)


def fingerprint(value) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def plain_text(raw: str, files: list[Attachment] | None = None, modified: str = "",
               *, allow_images: bool = True) -> str:
    if not raw.strip():
        return ""
    doc = html.fragment_fromstring(raw, create_parent="div")
    for node in doc.xpath(".//script|.//style|.//noscript"):
        node.drop_tree()
    for node in doc.xpath(".//p|.//div|.//li|.//br|.//tr|.//h1|.//h2|.//h3"):
        node.tail = "\n" + (node.tail or "")
    # Never request arbitrary URLs or take file IDs from HTML data-* attributes.
    known = {f.id: f for f in files or []}
    count = 0
    for node in doc.xpath(".//img") if files is not None else ():
        marker = "[图片，请对照畅课原文]"
        match = _RICH_SOURCE.fullmatch(node.get("src", ""))
        if match:
            uid = int(match[1])
            if uid not in known and count < 8:
                image = RichImage(uid, f"正文图片_{uid}.png", 0, modified, allow_images, created_at=match[2] or "")
                files.append(image)
                known[uid] = image
                count += 1
            if uid not in known:
                marker = "[正文图片超过 8 张，请对照畅课原文]"
            elif not known[uid].allowed:
                marker = "[图片未开放下载，请对照畅课原文]"
            else:
                marker = f"[正文图片：{known[uid].name}]"
        node.tail = marker + (node.tail or "")
    return "\n".join(s.strip() for s in doc.text_content().splitlines() if s.strip())


def delivery_limit(instructions: str) -> str:
    """Some dashboard entries are collection notices for physical hand-in."""
    if re.search(r"纸质(?:方式|版|材料)?(?:提交|交付|上交)|线下(?:提交|上交)|打印.{0,15}提交至"
                 r"|(?:只收|仅收|仅接受|只接受|提交|上交)纸质|(?:无需|禁止|不用|请勿|不要|不必|不需要)"
                 r"(?:在)?(?:荔园畅课|畅课|平台|线上|网上|在线)(?:提交|上传|上交)", re.sub(r"\s+", "", instructions)):
        return "要求中含纸质或线下交付，已禁用网上提交。请查阅原文。"
    return ""


def school_url(url: str) -> str:
    url = urljoin(BASE_URL, url)
    u = urlsplit(url)
    if (u.scheme != "https" or u.username is not None or u.port not in (None, 443)
            or not MEDIA.fullmatch(u.hostname or "")):
        raise ValueError("平台返回的附件地址不属于已支持的学校媒体站点。")
    return url


@dataclass(frozen=True)
class Attachment:
    id: int
    name: str
    size: int
    modified: str
    allowed: bool
    signed_lookup: bool = field(default=False, kw_only=True, compare=False)
    download_url: str = field(default="", kw_only=True, compare=False, repr=False)
    reason: str = field(default="", kw_only=True, compare=False)

    @classmethod
    def parse(cls, item: dict, activity: dict | None = None) -> Attachment:
        uid = number(item.get("id") or item.get("upload_id"))
        name = sanitize_name(item.get("name") or item.get("file_name") or f"资料_{uid}")
        direct = TronClassClient.extract_download_url(item) if download_allowed(item, activity) else None
        signed = not direct and explicitly_downloadable(item, activity)
        reason = "" if direct or signed else ("未能确认下载权限，请到畅课核对" if download_allowed(item, activity)
                                            else "教师未开放下载")
        return cls(uid, name, int(item.get("size") or item.get("file_size") or 0),
                   item.get("updated_at") or item.get("modified_at") or "", bool(direct or signed),
                   signed_lookup=signed, download_url=direct or "", reason=reason)

    @property
    def identity(self):
        # Delivery URLs change on every refresh. Never store or hash them as file identity.
        return {k: v for k, v in asdict(self).items() if k not in ("signed_lookup", "download_url", "reason")}

    @property
    def key(self):
        return f"{self.id}-{fingerprint(self.identity)[:12]}"


@dataclass(frozen=True)
class RichImage(Attachment):
    inline: bool = True
    created_at: str = ""


def _clean_image(body: io.BytesIO) -> bytes:
    try:
        with Image.open(body, formats=["PNG", "JPEG"]) as src:
            if src.width * src.height > 12_000_000 or getattr(src, "n_frames", 1) != 1:
                raise ValueError
            pixels = src.convert("RGBA" if src.format == "PNG" else "RGB")
            pixels.info.clear()
            out = io.BytesIO()
            pixels.save(out, format="PNG")
            if out.tell() > _MAX_IMAGE:
                raise ValueError
            return out.getvalue()
    except (ValueError, OSError, SyntaxError, Image.DecompressionBombError):
        raise ValueError("正文图片损坏、格式不支持或超限，请核对畅课原文。") from None


@dataclass(frozen=True)
class Assignment:
    course_id: int
    activity_id: int
    course: str
    title: str
    kind: str
    due_at: str
    description: str = ""
    attachments: tuple[Attachment, ...] = ()
    restricted: str = ""
    modified: str = ""

    @property
    def id(self) -> str:
        return f"{self.course_id}-{self.activity_id}"

    @property
    def revision(self) -> str:
        return fingerprint(dict(asdict(self), attachments=[f.identity for f in self.attachments]))

    @property
    def attachment_revision(self) -> str:
        # Rich images inherit the activity edit timestamp, including deadline-only edits.
        files = [dict(f.identity, modified="") if isinstance(f, RichImage) else f.identity
                 for f in sorted(self.attachments, key=lambda item: item.id)]
        return fingerprint(files)

    @property
    def content_revision(self) -> str:
        return fingerprint((self.title, self.kind, self.description, self.attachment_revision))

    @property
    def instructions(self) -> str:
        return self.title + "\n" + self.description

    def restriction(self) -> str:
        if self.restricted:
            return self.restricted
        if self.kind != "homework":
            return "仅展示该类待办，不自动作答或提交。"
        if re.search(r"(?:无需|不需要|不用|禁止|请勿|不必|不要)(?:在网上|在线|网上)?(?:提交|上交|上传)", self.title):
            return "老师标明无需提交，已关闭自动处理。"
        if self.due_at:
            try:
                due = datetime.fromisoformat(self.due_at.replace("Z", "+00:00"))
            except ValueError:
                return "无法识别截止时间，已暂停处理。"
            if due.tzinfo is None:
                due = due.replace(tzinfo=CST)
            if due <= datetime.now(CST):
                return "已超过截止时间，已停止自动处理。"
        return ""


def attachments(raw: dict) -> tuple[Attachment, ...]:
    return tuple(Attachment.parse(item, raw) for item in homework_uploads(raw))


class HomeworkLMS:
    """Strict GET responses: a login page or malformed list is never an empty dashboard."""

    def __init__(self, session: requests.Session):
        self.session = session
        self._account = None

    def get(self, path, **params):
        r = self.session.get(BASE_URL + path, params=params, allow_redirects=False, timeout=REQUEST_TIMEOUT)
        if r.status_code in (401, 403) or 300 <= r.status_code < 400:
            raise PermissionError("畅课会话已失效或无权限，请重新登录。")
        if r.status_code != 200 or "json" not in r.headers.get("Content-Type", ""):
            raise RuntimeError(f"读取畅课数据失败（HTTP {r.status_code}），请检查登录状态。")
        return r.json()

    def account(self) -> int:
        self._account = number(self.get("/api/profile").get("id"))
        return self._account

    def todos(self) -> list[Assignment]:
        result = {}
        # Pagination describes the entire feed, including any staff-only rows.
        seen = set()
        for page in range(1, 101):
            body = self.get("/api/todos", **({"page": page} if page > 1 else {}))
            if not isinstance(body, dict) or not isinstance(body.get("todo_list"), list):
                raise ValueError("畅课待办结构异常，已保留上次同步记录。")
            previous = len(seen)
            for t in body["todo_list"]:
                cid, aid = number(t["course_id"]), number(t["id"])
                seen.add((cid, aid))
                if t.get("is_student") is not True:
                    continue
                restricted = "" if t.get("is_locked") is False else "活动未解锁，请到畅课查看。"
                item = Assignment(cid, aid, t["course_name"],
                                  t["title"], t["type"], t.get("end_time") or "", restricted=restricted)
                result[item.id] = item
            if page >= int(body.get("pages", 1)):
                if int(body.get("total", len(seen))) > len(seen):
                    raise RuntimeError("待办未完整返回，已保留上次记录。")
                return list(result.values())
            if previous == len(seen):
                break
        raise RuntimeError("畅课待办分页异常，已保留上次记录。")

    def detail(self, todo: Assignment) -> Assignment:
        if todo.kind != "homework" or todo.restricted:
            return todo
        a = self.get(f"/api/activities/{todo.activity_id}")
        if (a.get("type") != todo.kind or number(a.get("id")) != todo.activity_id
                or number(a.get("course_id")) != todo.course_id):
            raise ValueError("作业编号或课程不匹配，已停止处理。")
        if not student_view(a):
            raise PermissionError("该作业未以学生身份开放，请刷新待办。")
        data = a.get("data") or {}
        reason = ""
        if a.get("user_submit_count") != 0:
            reason = "已交过作业或无法确认提交次数，不自动覆盖。"
        elif (a.get("is_closed") is not False or a.get("is_in_progress") is not True
              or a.get("published") is not True or a.get("is_started") is not True):
            reason = "作业未开放或已关闭。"
        elif a.get("submit_by_group") is not False:
            reason = "不自动代小组提交，请与组员确认。"
        elif data.get("homework_type") != "file_upload" or data.get("mode") != "normal":
            reason = "目前仅支持普通附件型作业。"
        files = list(attachments(a))
        raw = data.get("description") or a.get("description") or ""
        description = plain_text(raw, files, a.get("updated_at") or "", allow_images=download_allowed(a))
        # Preserve the original no-submission check if image markers interrupt the text.
        original = plain_text(raw) if "<img" in raw.lower() else description
        if re.search(r"(?:本次作业|本实验|本作业)?(?:无需|不用|不需要|请勿)(?:在畅课|网上|在线)?提交(?:作业)?[。！!，,\s]*$", original):
            reason = "作业说明标明无需提交，已关闭自动处理。"
        return Assignment(todo.course_id, todo.activity_id, todo.course, a["title"], todo.kind,
                          a.get("end_time") or todo.due_at, description, tuple(files), reason,
                          a.get("updated_at") or "")

    def courseware(self, course_id: int) -> list[Attachment]:
        result = {}
        for page in range(1, 101):
            body = self.get(f"/api/course/{number(course_id)}/coursewares", page=page, page_size=50)
            for activity in body["activities"]:
                if activity.get("type") in ("homework", "exam", "quiz", "test") or not student_view(activity):
                    continue
                for item in course_uploads(activity):
                    file = Attachment.parse(item, activity)
                    if file.allowed:
                        result[file.id] = file
            if page >= int(body.get("pages", 1)):
                return list(result.values())
        raise RuntimeError("课件分页异常。")

    def _rich_image(self, uid: int, created_at: str) -> bytes:
        endpoint = f"/api/uploads/{number(uid)}/in-rich-content"
        if created_at and not re.fullmatch(_RICH_TIME, created_at):
            raise ValueError("正文图片时间格式无效。")
        query = f"created_at={created_at}" if created_at else ""
        url = BASE_URL + endpoint + (f"?{query}" if query else "")
        for _ in range(4):  # At most three redirects, checked before each GET.
            with self.session.get(url, stream=True, timeout=DOWNLOAD_TIMEOUT, allow_redirects=False) as r:
                if r.status_code in (301, 302, 303, 307, 308) and r.headers.get("Location"):
                    url = school_url(urljoin(url, r.headers["Location"]))
                    target = urlsplit(url)
                    if target.hostname == "lms.szu.edu.cn" and (
                            target.path != endpoint or target.query != query or target.fragment):
                        raise ValueError("正文图片跳转至无关的畅课路径。")
                    continue
                if r.status_code != 200:
                    raise RuntimeError(f"正文图片读取失败（HTTP {r.status_code}）。")
                body = io.BytesIO()
                for chunk in r.iter_content(DOWNLOAD_CHUNK_SIZE):
                    if body.tell() + len(chunk) > _MAX_IMAGE:
                        raise ValueError("正文图片超过 8 MiB，请核对畅课原文。")
                    body.write(chunk)
                return _clean_image(body)
        raise ValueError("正文图片跳转次数超限。")

    def download(self, file: Attachment, directory: Path) -> Path:
        if not file.allowed:
            raise PermissionError(f"{file.reason or '教师未开放下载'}：{file.name}")
        folder = canonical_directory(directory / file.key)
        path = folder / file.name
        if path.parent != folder or path.is_symlink() or path.resolve() != path:
            raise ValueError("资料目录存在符号链接。")
        if path.is_file() and path.stat().st_size and (not file.size or path.stat().st_size == file.size):
            return path
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if isinstance(file, RichImage):
            content = self._rich_image(file.id, file.created_at)
            with tempfile.NamedTemporaryFile(dir=path.parent, delete=False, suffix=".tmp") as tmp:
                temp = Path(tmp.name)
                try:
                    tmp.write(content)
                    tmp.close()
                    temp.replace(path)
                finally:
                    tmp.close()
                    temp.unlink(missing_ok=True)
            return path
        if file.signed_lookup:
            info = self.get(f"/api/uploads/{number(file.id)}/download-url-for-ai")
            if not download_allowed(info):
                raise PermissionError(f"{file.reason or '教师未开放下载'}：{file.name}")
            url = school_download_url(info.get("url"))
        else:
            url = school_download_url(file.download_url)
        with self._open_attachment(url) as r:
            if r.status_code != 200:
                raise RuntimeError(f"下载失败（HTTP {r.status_code}）：{file.name}")
            with tempfile.NamedTemporaryFile(dir=path.parent, delete=False, suffix=".tmp") as tmp:
                temp = Path(tmp.name)
                try:
                    for data in r.iter_content(DOWNLOAD_CHUNK_SIZE):
                        tmp.write(data)
                    expected = file.size or int(r.headers.get("Content-Length") or 0)
                    length = tmp.tell()
                    tmp.seek(0)
                    check_download_content(r.headers, tmp.read(1024), file.name)
                    if not length or (expected and length != expected):
                        raise ValueError(f"下载不完整：{file.name}")
                    tmp.close()
                    temp.replace(path)
                finally:
                    tmp.close()
                    temp.unlink(missing_ok=True)
        return path

    def _open_attachment(self, url):
        for _ in range(4):
            if re.search(r"/(?:login|authserver)(?:/|$)", urlsplit(url).path, re.I):
                raise PermissionError("畅课会话已失效，请重新登录。")
            response = self.session.get(url, stream=True, timeout=DOWNLOAD_TIMEOUT, allow_redirects=False)
            if response.status_code not in (301, 302, 303, 307, 308):
                return response
            response.close()
            url = school_download_url(response.headers.get("Location"), url)
        raise RuntimeError("附件跳转次数超限。")

    def submissions(self, assignment: Assignment, account: int) -> list[dict]:
        owner = self._account or self.account()
        if number(account) != owner:
            raise PermissionError("只能查询当前登录账号的提交记录。")
        body = self.get(f"/api/activities/{number(assignment.activity_id)}/students/{owner}/submission_list")
        items = body.get("list") if isinstance(body, dict) else body
        if not isinstance(items, list):
            raise ValueError("无法确认个人提交记录。")
        return items


class LiveSubmission:
    """Only constructed for an explicitly enabled launch. Never retry a write."""

    def __init__(self, lms: HomeworkLMS):
        self.lms = lms
        self.before_submit = None

    def _post(self, path: str, payload: dict):
        r = self.lms.session.post(BASE_URL + path, json=payload, timeout=REQUEST_TIMEOUT,
                                  allow_redirects=False)
        if r.status_code not in (200, 201):
            raise RuntimeError(f"平台未确认写入（HTTP {r.status_code}）。")
        return r

    def submit(self, assignment: Assignment, files: dict[str, bytes], account: int):
        if assignment.restriction() or delivery_limit(assignment.instructions) or not files or not all(files.values()):
            raise ValueError("无法提交受限作业或空文件。")
        uploads = []
        for name, content in files.items():
            meta = self._post("/api/uploads", {
                "name": name, "size": len(content), "parent_type": None, "parent_id": 0,
                "is_scorm": False, "is_wmpkg": False, "is_marked_attachment": False,
                "source": "", "embed_material_type": "",
            }).json()
            uid = number(meta["id"])
            mime = mimetypes.guess_type(name)[0] or "application/octet-stream"
            response = self.lms.session.put(school_url(meta["upload_url"]),
                                            files={"file": (name, content, mime)},
                                            timeout=DOWNLOAD_TIMEOUT, allow_redirects=False)
            if response.status_code not in (200, 201, 204) or "text/html" in response.headers.get("Content-Type", ""):
                raise RuntimeError("媒体站点未确认上传。")
            uploads.append(uid)
        # Ensure no simultaneous user action, account change or deadline during upload.
        if self.lms.account() != account:
            raise RuntimeError("上传期间账号发生变化，已停止提交。")
        current = next((t for t in self.lms.todos() if t.id == assignment.id), None)
        if (not current or current.restriction() or self.lms.detail(current).revision != assignment.revision
                or self.lms.submissions(assignment, account) or assignment.restriction()):
            raise RuntimeError("上传期间作业状态发生变化，已停止提交。")
        if self.before_submit:
            # Persist only the expected attachment IDs before the irreversible request.
            self.before_submit(list(uploads))
        self._post(f"/api/course/activities/{assignment.activity_id}/submissions", {
            "uploads": uploads, "comment": "", "slides": [], "is_draft": False,
        })
        for row in self.lms.submissions(assignment, account):
            if (row.get("is_draft") is False and row.get("submitted_at")
                    and sorted(number(u["id"]) for u in row.get("uploads", [])) == sorted(uploads)):
                return str(number(row["id"]))
        raise RuntimeError("未找到与本次附件一致的正式回执。")
