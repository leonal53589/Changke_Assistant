"""Read enrolments and file metadata. Resolve signed URLs only at transfer time."""
import hashlib
import re
from dataclasses import dataclass, field
from urllib.parse import urljoin, urlsplit

import requests

from config import BASE_URL, REQUEST_TIMEOUT

_PERMISSIONS = ("allow_download", "can_download", "downloadable", "is_downloadable")
_MEDIA = re.compile(r"(?:lms|media[0-9]*)\.szu\.edu\.cn")
_PAGE_SIZE = 50


def _flag(value) -> bool | None:
    if isinstance(value, (bool, int, str)):
        text = str(value).strip().lower()
        if text in ("false", "0", "no"):
            return False
        if text in ("true", "1", "yes"):
            return True
    return None


def _sources(*rows):
    for row in rows:
        if isinstance(row, dict):
            yield row
            if isinstance(row.get("data"), dict):
                yield row["data"]


def student_view(row: dict) -> bool:
    """Course and resource lists may omit roles. Exclude explicit staff-only rows."""
    if "is_student" in row:
        return _flag(row["is_student"]) is True
    if any(_flag(row.get(k)) is True for k in ("is_teacher", "is_instructor", "is_assistant", "is_ta")):
        return False
    role = row.get("my_role") or row.get("user_role") or row.get("role")
    if isinstance(role, dict):
        role = role.get("type") or role.get("name")
    return str(role).strip().lower() not in {
        "teacher", "instructor", "ta", "teaching_assistant", "assistant", "admin", "教师", "助教", "管理员"
    }


def download_allowed(item: dict, activity: dict | None = None) -> bool:
    """Older LMS records may omit flags. A denial anywhere always wins."""
    if not isinstance(item, dict):
        return False
    for source in _sources(item, activity):
        if any(key in source and _flag(source[key]) is not True for key in _PERMISSIONS):
            return False
        if any(_flag(source.get(k)) for k in ("is_locked", "disable_download", "is_deleted")):
            return False
    return True


def explicitly_downloadable(item: dict, activity: dict | None = None) -> bool:
    """A signed download requires a positive grant, not just the absence of a denial."""
    return download_allowed(item, activity) and any(
        _flag(source.get(key)) for source in _sources(item, activity) for key in _PERMISSIONS)


def _uploads(*groups) -> list[dict]:
    files, seen = [], {}
    for items in groups:
        if not isinstance(items, list):
            continue
        for item in items:
            if not isinstance(item, dict):
                continue
            uid = str(item.get("id") or item.get("upload_id") or "")
            if uid and uid in seen:
                if not download_allowed(item):
                    seen[uid]["allow_download"] = False
                continue
            entry = item.copy()
            if uid:
                seen[uid] = entry
            files.append(entry)
    return files


def homework_uploads(activity: dict) -> list[dict]:
    """Imported homework may put all of its files in data.other_resources."""
    data = activity.get("data")
    extra = data.get("other_resources") if isinstance(data, dict) else []
    return _uploads(activity.get("uploads"), activity.get("attachments"),
                    activity.get("reference_materials"), activity.get("upload_references"), extra)


def course_uploads(activity: dict) -> list[dict]:
    return _uploads(activity.get("uploads"), activity.get("resources"), activity.get("attachments"))


def _text(value) -> str:
    if isinstance(value, dict):
        value = value.get("name") or value.get("title") or value.get("label")
    return str(value).strip() if isinstance(value, (str, int)) else ""


def _semester(item: dict) -> str:
    term = next((_text(item.get(k)) for k in ("term_name", "semester", "semester_name", "term")
                 if _text(item.get(k))), "")
    year = next((_text(item.get(k)) for k in ("school_year", "academic_year", "school_year_name")
                 if _text(item.get(k))), "")
    semester = item.get("semester")
    if not term and isinstance(semester, dict):
        code = _text(semester.get("code"))
        match = re.fullmatch(r"(\d{4})[-_/](0?[1-4])", code)
        if match:
            n = int(match[2])
            year = year or f"{match[1]}-{int(match[1]) + 1}"
            term = "第" + "一二三四"[n - 1] + "学期"
        else:
            term = _text(semester.get("real_name")) or code
    if year and term and not re.search(r"[12]\d{3}", term):
        return f"{year} {term}"
    return term or year


def _term_sort(course):
    numbers = course.semester.translate(str.maketrans("一二三四", "1234"))
    return tuple(map(int, re.findall(r"\d+", numbers)))


def school_download_url(raw: str, base: str = BASE_URL) -> str:
    """Validate every target including redirects. Never follow an embedded preview."""
    try:
        if not isinstance(raw, str) or not raw.strip() or "\\" in raw:
            raise ValueError
        url = urljoin(base, raw.strip())
        parsed = urlsplit(url)
        if (parsed.scheme == "https" and parsed.username is None and parsed.port in (None, 443)
                and _MEDIA.fullmatch(parsed.hostname or "") and "/preview" not in parsed.path.lower()
                and "/download-url-for-ai" not in parsed.path.lower()):
            return url
    except (TypeError, ValueError):
        pass
    raise ValueError("未提供可用的学校下载地址，请在畅课查看原文件。")


@dataclass
class DownloadableFile:
    file_id: str | int
    file_name: str
    download_url: str = field(repr=False)
    file_size: int = 0
    relative_dir: str = ""
    category: str = "other"
    extra_meta: dict = field(default_factory=dict, repr=False)
    allowed: bool = True
    course_id: int = 0
    modified: str = ""
    reason: str = ""
    signed_lookup: bool = False

    def public(self) -> dict:
        """Only metadata suitable for the webview. Signed links remain in Python."""
        return {key: getattr(self, key) for key in (
            "file_id", "file_name", "file_size", "relative_dir", "category",
            "course_id", "modified", "allowed", "reason")}


@dataclass
class Course:
    course_id: int
    name: str
    course_code: str = ""
    semester: str = ""
    department: str = ""


def _list(body, keys):
    if isinstance(body, list):
        return body
    if isinstance(body, dict):
        lists = [body[k] for k in keys if isinstance(body.get(k), list)]
        if lists:
            return next((v for v in lists if v), [])
    return None


def _more(body, page, count, rows):
    if not isinstance(body, dict):
        return False
    for key in ("pages", "total_pages", "page_count"):
        if str(body.get(key)).isdigit():
            return page < int(body[key])
    if str(body.get("total")).isdigit():
        return count < int(body["total"])
    if "has_more" in body:
        return _flag(body["has_more"]) is True
    return len(rows) >= _PAGE_SIZE


class TronClassClient:
    def __init__(self, session: requests.Session):
        self.session = session
        self.account = None

    def _get(self, endpoint: str, params: dict | None = None):
        if not endpoint.startswith("/api/"):
            raise ValueError("无效的请求地址。")
        try:
            resp = self.session.get(BASE_URL + endpoint, params=params, timeout=REQUEST_TIMEOUT, allow_redirects=False)
            if resp.status_code in (401, 403) or 300 <= resp.status_code < 400:
                raise PermissionError("登录失效或无访问权限，请在畅课核对。")
            if resp.status_code == 404:
                return None
            if resp.status_code != 200:
                raise RuntimeError(f"畅课请求失败（HTTP {resp.status_code}）。")
            if "text/html" in resp.headers.get("Content-Type", "").lower():
                raise PermissionError("会话已失效，请重新登录。")
            return resp.json()
        except (requests.RequestException, ValueError):
            raise RuntimeError("未取得有效的畅课数据，请检查登录状态和网络。") from None

    def get_current_user(self) -> dict | None:
        for ep in ("/api/profile", "/api/users/current"):
            data = self._get(ep)
            if isinstance(data, dict) and data.get("id"):
                self.account = int(data["id"])
                return data
        return None

    def _pages(self, endpoint, keys, *, optional=False):
        """Stop on malformed/repeated pages rather than reporting a partial list as complete."""
        seen, collected = set(), []
        for page in range(1, 101):
            body = self._get(endpoint, params={"page": page, "page_size": _PAGE_SIZE})
            rows = _list(body, keys)
            if rows is None:
                if page == 1 and optional and body is None:
                    return None
                raise RuntimeError("未收到有效的畅课列表，请检查登录状态和网络。")
            ids = tuple(str(row.get("id")) for row in rows if isinstance(row, dict))
            if len(ids) != len(rows) or (ids and ids in seen):
                raise RuntimeError("畅课分页数据异常，请稍后刷新。")
            seen.add(ids)
            collected.extend(rows)
            if not _more(body, page, len(collected), rows):
                if isinstance(body, dict) and str(body.get("total")).isdigit() and len(collected) < int(body["total"]):
                    raise RuntimeError("畅课列表未完整返回，请稍后刷新。")
                return collected
            if not rows:
                break
        raise RuntimeError("畅课列表未完整返回，请稍后刷新。")

    def get_enrolled_courses(self) -> list[Course]:
        user = self.get_current_user()
        if not user:
            raise PermissionError("无法确认当前账号，请重新登录。")
        # Ask for all terms first, including archived courses.
        seen, courses = set(), []
        for ep in (f"/api/users/{self.account}/courses", "/api/courses"):
            rows = self._pages(ep, ("courses", "data"), optional=True)
            if rows is None:
                continue
            for item in rows:
                if not student_view(item):
                    continue
                cid = int(item.get("id") or 0)
                if cid <= 0:
                    raise RuntimeError("课程编号无效，请重新获取课程。")
                if cid in seen:
                    continue
                seen.add(cid)
                name = _text(item.get("name") or item.get("course_name")) or f"课程_{cid}"
                courses.append(Course(cid, name, _text(item.get("course_code") or item.get("code")),
                                      _semester(item), _text(item.get("department_name") or item.get("department"))))
            return sorted(courses, key=_term_sort, reverse=True)
        raise RuntimeError("课程列表暂不可用，请重新登录或稍后刷新。")

    @staticmethod
    def extract_download_url(upload_obj: dict) -> str | None:
        """Only links provided by the LMS. Never infer a link from an upload ID or preview."""
        if not download_allowed(upload_obj):
            return None
        for key in ("download_url", "url", "file_url", "source_url"):
            raw = upload_obj.get(key)
            if raw:
                try:
                    return school_download_url(raw)
                except ValueError:
                    return None
        return None

    def resolve_download_url(self, file: DownloadableFile) -> str:
        """Resolve a short-lived URL only when the selected file is downloaded."""
        if not file.allowed:
            raise PermissionError("教师未开放此项下载。")
        if not file.signed_lookup:
            return school_download_url(file.download_url)
        if not re.fullmatch(r"[1-9][0-9]{0,18}", str(file.file_id)):
            raise ValueError("文件编号无效。")
        info = self._get(f"/api/uploads/{file.file_id}/download-url-for-ai")
        if not isinstance(info, dict) or not download_allowed(info):
            raise PermissionError("未获文件下载权限。")
        return school_download_url(info.get("url"))

    def _item(self, cid, act, upload, category, folder):
        allowed = download_allowed(upload, act)
        url = self.extract_download_url(upload) if allowed else None
        uid = str(upload.get("id") or upload.get("upload_id") or "")
        signed = (not url and explicitly_downloadable(upload, act)
                  and re.fullmatch(r"[1-9][0-9]{0,18}", uid) is not None)
        if not re.fullmatch(r"[1-9][0-9]{0,18}", uid):
            # Standalone resources do not necessarily have an upload ID.
            # Avoid collisions and never use a signed query as a durable identifier.
            source = str(act.get("id")) + ":" + (url or "").partition("?")[0]
            uid = "activity-" + hashlib.sha256(source.encode()).hexdigest()[:20]
        name = _text(upload.get("name") or upload.get("file_name") or upload.get("title")) or f"附件_{uid}"
        size = str(upload.get("size") or upload.get("file_size") or 0)
        modified = _text(upload.get("updated_at") or upload.get("modified_at"))
        reason = ""
        if not allowed:
            reason = "教师未开放下载"
        elif not url and not signed:
            reason = "未能确认下载权限或获取学校下载地址"
        return DownloadableFile(uid, name, url or "", int(size) if size.isdigit() else 0,
                                f"{'作业' if category == 'homework' else '课件'}/{folder}",
                                category, {"activity_id": act.get("id")}, not reason, int(cid), modified,
                                reason, signed)

    def get_homework_files(self, course_id: int) -> list[DownloadableFile]:
        files = []
        for activity in self._pages(f"/api/courses/{int(course_id)}/homework-activities",
                                    ("activities", "homework_activities", "data")):
            if not student_view(activity):
                continue
            aid = activity.get("id")
            uploads = homework_uploads(activity)
            if not uploads and aid and download_allowed(activity):
                detail = self._get(f"/api/courses/{int(course_id)}/homework-activities/{int(aid)}")
                if detail is None:
                    detail = self._get(f"/api/activities/{int(aid)}")
                if not isinstance(detail, dict):
                    raise RuntimeError("无法读取作业附件详情。")
                if not student_view(detail):
                    continue
                activity = {**activity, **detail}
                uploads = homework_uploads(activity)
            folder = _text(activity.get("title")) or f"作业_{aid}"
            files.extend(self._item(course_id, activity, up, "homework", folder) for up in uploads)
        return files

    def get_courseware_files(self, course_id: int) -> list[DownloadableFile]:
        files = []
        ignored = ("homework", "quiz", "exam", "test")
        rows = self._pages(f"/api/course/{int(course_id)}/coursewares", ("activities",), optional=True)
        for act in rows or []:
            if act.get("type") in ignored or not student_view(act):
                continue
            aid = act.get("id")
            title = _text(act.get("title")) or f"课件_{aid}"
            uploads = course_uploads(act)
            if not uploads and aid and download_allowed(act):
                detail = self._get(f"/api/activities/{int(aid)}")
                if isinstance(detail, dict):
                    if not student_view(detail):
                        continue
                    act = {**act, **detail}
                    uploads = course_uploads(act)
                elif not act.get("download_url"):
                    raise RuntimeError("无法读取课件附件详情。")
            if not uploads and (act.get("download_url") or act.get("upload_id") or not download_allowed(act)):
                # An activity ID is not an upload ID.
                uploads = [dict(act, id=act.get("upload_id"), name=title)]
            files.extend(self._item(course_id, act, up, "courseware", title) for up in uploads)

        if rows is None:
            tree = self._get(f"/api/courses/{int(course_id)}/activities")
            keys = ("children", "activities", "sub_units", "items")
            if _list(tree, keys) is None:
                raise RuntimeError("未收到有效的课程活动列表，请检查登录状态和网络。")

            def walk(nodes, folder="", allowed=True):
                for node in nodes:
                    if not isinstance(node, dict) or node.get("type") in ignored or not student_view(node):
                        continue
                    kind = node.get("type")
                    label = _text(node.get("title") or node.get("name"))
                    if not allowed:
                        node = dict(node, allow_download=False)
                    group = folder
                    if kind in ("chapter", "unit", "section", "module", "folder"):
                        group = label or group
                    if kind in ("material", "document", "slides", "pdf", "file", "video", "courseware"):
                        files.extend(self._item(course_id, node, up, "courseware", group or label or "其他课件")
                                     for up in course_uploads(node))
                    for key in keys:
                        if isinstance(node.get(key), list):
                            walk(node[key], group, download_allowed(node))

            walk(tree if isinstance(tree, list) else [tree])
        return files
