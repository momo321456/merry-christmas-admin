#!/usr/bin/env python3
"""Small, dependency-free Christmas site admin server.

Run:
    ADMIN_PASSWORD='change-me' python3 server.py

The server serves the public Christmas page, the admin console, and a JSON API.
Photos are stored under data/uploads; content is stored in data/state.json.
"""

import base64
import binascii
import json
import mimetypes
import os
import re
import secrets
import threading
import time
import traceback
from datetime import datetime, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, HTTPServer
from socketserver import ThreadingMixIn
from pathlib import Path
from urllib.parse import urlsplit

BASE_DIR = Path(__file__).resolve().parent
PUBLIC_DIR = BASE_DIR / "public"
ADMIN_DIR = BASE_DIR / "admin"
DATA_DIR = BASE_DIR / "data"
UPLOAD_DIR = DATA_DIR / "uploads"
STATE_FILE = DATA_DIR / "state.json"
PUBLIC_INDEX = PUBLIC_DIR / "index.html"

HOST = os.environ.get("HOST", "0.0.0.0")
PORT = int(os.environ.get("PORT", "3000"))
PUBLIC_BASE_URL = os.environ.get("PUBLIC_BASE_URL", "/") or "/"
if not PUBLIC_BASE_URL.endswith("/"):
    PUBLIC_BASE_URL += "/"
MAX_BODY = 8 * 1024 * 1024
MAX_IMAGE_BYTES = 4 * 1024 * 1024
SESSION_SECONDS = 12 * 60 * 60

LOCK = threading.RLock()
SESSIONS = {}
LOGIN_ATTEMPTS = {}
WISH_POSTS = {}

# Python 3.6 compatibility: ThreadingHTTPServer was added in Python 3.7.
class ThreadingHTTPServer(ThreadingMixIn, HTTPServer):
    daemon_threads = True
    allow_reuse_address = True

DEFAULT_ADVENT = [
    "初雪落下的时候，我就开始期待圣诞了。",
    "把第一颗星星挂上树梢，愿你今晚好梦。",
    "冬天很冷，但想见你的心是热的。",
    "今天也要记得喝一杯热可可。",
    "所有没说完的话，都藏进这棵树的光里。",
    "愿你喜欢的人，也正好在向你走来。",
    "如果下雪了，就把烦恼留在雪地里。",
    "愿你今年的遗憾，都是明年惊喜的铺垫。",
    "把今天过成一颗糖，甜一点也没关系。",
    "世界很大，但有人惦记你，就是归处。",
    "许一个愿望吧，树梢会替你保密。",
    "愿你的十二月，有灯火，也有归途。",
    "冬天适合靠近温暖的人。",
    "今天的一小步，是奔向圣诞的一大步。",
    "星星不会说话，但它一直在看着你。",
    "愿你有软软的被窝和甜甜的梦。",
    "把喜欢的事，慢慢做成喜欢的生活。",
    "雪落无声，思念有声。",
    "感谢今年所有不期而遇的温柔。",
    "愿你被爱，也拥有爱人的勇气。",
    "平安夜的前奏，是心里轻轻响起的铃铛。",
    "把最好的祝福，留给最值得的你。",
    "明天就是平安夜，记得把快乐装满口袋。",
    "圣诞快乐。愿所有美好，都如约而至。",
]

DEFAULT_SETTINGS = {
    "siteTitle": "Merry Christmas",
    "eyebrow": "A little wish for you",
    "subtitle": "愿所有美好，都如约而至",
    "to": "",
    "from": "",
    "message": "",
    "introLine": "有一棵圣诞树，藏着想对你说的话",
    "wishNote": "",
    "introEnabled": True,
    "photosLocked": True,
    "photoLockText": "待我们相见后解锁记忆",
}


def default_state():
    return {
        "settings": dict(DEFAULT_SETTINGS),
        "photos": [],
        "advent": [
            {"day": day, "message": message, "photoId": ""}
            for day, message in enumerate(DEFAULT_ADVENT, start=1)
        ],
        "wishes": [],
    }


def clean_text(value, limit, allow_newlines=False):
    text = str(value or "")
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    if not allow_newlines:
        text = text.replace("\n", " ")
    text = "".join(
        ch for ch in text
        if ch == "\n" or ch == "\t" or ord(ch) >= 32
    )
    return text.strip()[:limit]


def now_iso():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def public_photo(photo):
    return {
        "id": photo["id"],
        "src": "uploads/" + photo["file"],
        "title": photo.get("title", ""),
        "meta": photo.get("meta", "OUR MEMORY"),
    }


def merge_state(raw):
    state = default_state()
    if not isinstance(raw, dict):
        return state
    settings = raw.get("settings")
    if isinstance(settings, dict):
        for key in DEFAULT_SETTINGS:
            if key in settings:
                if key in ("introEnabled", "photosLocked"):
                    state["settings"][key] = bool(settings[key])
                else:
                    state["settings"][key] = clean_text(
                        settings[key], 500, allow_newlines=key in ("message", "wishNote")
                    )
    photos = raw.get("photos")
    if isinstance(photos, list):
        seen = set()
        cleaned = []
        for photo in photos:
            if not isinstance(photo, dict):
                continue
            file_name = clean_text(photo.get("file"), 120)
            if not re.match(r"^[A-Za-z0-9._-]+$", file_name or ""):
                continue
            if not (UPLOAD_DIR / file_name).is_file():
                continue
            photo_id = clean_text(photo.get("id"), 40) or secrets.token_hex(8)
            if photo_id in seen:
                continue
            seen.add(photo_id)
            cleaned.append({
                "id": photo_id,
                "file": file_name,
                "title": clean_text(photo.get("title"), 60) or "新的回忆",
                "meta": clean_text(photo.get("meta"), 24) or "OUR MEMORY",
                "sort": int(photo.get("sort", len(cleaned)) or 0),
                "visible": bool(photo.get("visible", True)),
            })
        cleaned.sort(key=lambda item: item.get("sort", 0))
        state["photos"] = cleaned
    advent = raw.get("advent")
    if isinstance(advent, list):
        by_day = {}
        photo_ids = {photo["id"] for photo in state["photos"]}
        for entry in advent:
            if not isinstance(entry, dict):
                continue
            try:
                day = int(entry.get("day"))
            except (TypeError, ValueError):
                continue
            if not 1 <= day <= 24:
                continue
            photo_id = clean_text(entry.get("photoId"), 40)
            by_day[day] = {
                "day": day,
                "message": clean_text(entry.get("message"), 240) or DEFAULT_ADVENT[day - 1],
                "photoId": photo_id if photo_id in photo_ids else "",
            }
        for day in range(1, 25):
            if day in by_day:
                state["advent"][day - 1] = by_day[day]
    wishes = raw.get("wishes")
    if isinstance(wishes, list):
        cleaned_wishes = []
        for wish in wishes[-1000:]:
            if not isinstance(wish, dict):
                continue
            text = clean_text(wish.get("text"), 120)
            if not text:
                continue
            cleaned_wishes.append({
                "id": clean_text(wish.get("id"), 40) or secrets.token_hex(8),
                "text": text,
                "status": "read" if wish.get("status") == "read" else "new",
                "createdAt": clean_text(wish.get("createdAt"), 40) or now_iso(),
            })
        state["wishes"] = cleaned_wishes
    return state


def load_state():
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    if not STATE_FILE.exists():
        state = default_state()
        save_state(state)
        return state
    try:
        raw = json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise SystemExit("data/state.json is not valid JSON; fix or restore it before starting.")
    state = merge_state(raw)
    save_state(state)
    return state


def save_state(state):
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    temp = STATE_FILE.with_suffix(".json.tmp")
    temp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(temp, STATE_FILE)


STATE = load_state()


def get_public_data():
    with LOCK:
        locked = bool(STATE["settings"].get("photosLocked", True))
        photos = sorted(
            [photo for photo in STATE["photos"] if photo.get("visible", True)],
            key=lambda item: item.get("sort", 0),
        )
        if locked:
            photos = []
        photo_by_id = {photo["id"]: photo for photo in STATE["photos"]}
        advent = []
        for item in STATE["advent"]:
            photo = photo_by_id.get(item.get("photoId"))
            if photo and not photo.get("visible", True):
                photo = None
            advent.append({
                "message": item.get("message", ""),
                "src": "uploads/" + photo["file"] if (photo and not locked) else "",
                "title": photo.get("title", "") if photo else "",
            })
        return {
            "settings": dict(STATE["settings"]),
            "photos": [public_photo(photo) for photo in photos],
            "advent": advent,
            "api": True,
            "photoLock": {
                "locked": locked,
                "text": STATE["settings"].get("photoLockText") or "待我们相见后解锁记忆",
            },
        }


def get_admin_data():
    with LOCK:
        photos = [
            dict(photo, src="/uploads/" + photo["file"])
            for photo in sorted(STATE["photos"], key=lambda item: item.get("sort", 0))
        ]
        wishes = sorted(STATE["wishes"], key=lambda item: item.get("createdAt", ""), reverse=True)
        new_wishes = sum(1 for wish in wishes if wish.get("status") == "new")
        default_messages = set(DEFAULT_ADVENT)
        custom_days = sum(1 for item in STATE["advent"] if item.get("message") not in default_messages)
        return {
            "settings": dict(STATE["settings"]),
            "photos": photos,
            "advent": [dict(item) for item in STATE["advent"]],
            "wishes": wishes,
            "publicBase": PUBLIC_BASE_URL,
            "stats": {
                "photos": len(photos),
                "wishes": len(wishes),
                "newWishes": new_wishes,
                "customDays": custom_days,
            },
        }


class Handler(BaseHTTPRequestHandler):
    server_version = "ChristmasAdmin/1.0"
    sys_version = ""

    def log_message(self, fmt, *args):
        print("[%s] %s" % (self.log_date_time_string(), fmt % args))

    def _security_headers(self):
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "same-origin")
        self.send_header("X-Frame-Options", "SAMEORIGIN")
        self.send_header("Permissions-Policy", "geolocation=(), microphone=(), camera=()")

    def send_bytes(self, status, data, content_type="application/octet-stream", cache="no-store", extra_headers=None):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", cache)
        self._security_headers()
        if extra_headers:
            for key, value in extra_headers:
                self.send_header(key, value)
        self.end_headers()
        try:
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def send_json(self, status, payload, extra_headers=None):
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_bytes(
            status,
            data,
            "application/json; charset=utf-8",
            "no-store",
            extra_headers,
        )

    def send_error_json(self, status, message):
        self.send_json(status, {"ok": False, "error": message})

    def read_json(self, max_bytes=MAX_BODY):
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            raise ValueError("Invalid content length")
        if length <= 0 or length > max_bytes:
            raise ValueError("Request body is empty or too large")
        raw = self.rfile.read(length)
        try:
            return json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            raise ValueError("Invalid JSON body")

    def get_ip(self):
        forwarded = self.headers.get("X-Forwarded-For", "")
        if forwarded:
            return forwarded.split(",")[0].strip()
        return self.client_address[0]

    def same_origin(self):
        origin = self.headers.get("Origin")
        if not origin:
            return True
        host = self.headers.get("Host", "")
        try:
            return urlsplit(origin).netloc == host
        except ValueError:
            return False

    def get_cookie(self, name):
        cookie = self.headers.get("Cookie", "")
        for part in cookie.split(";"):
            key, _, value = part.strip().partition("=")
            if key == name:
                return value
        return ""

    def is_authenticated(self):
        token = self.get_cookie("xmas_admin")
        if not token:
            return False
        with LOCK:
            expires = SESSIONS.get(token, 0)
            if expires <= time.time():
                SESSIONS.pop(token, None)
                return False
        return True

    def require_admin(self):
        if not self.is_authenticated():
            self.send_error_json(HTTPStatus.UNAUTHORIZED, "请先登录")
            return False
        return True

    def require_same_origin(self):
        if not self.same_origin():
            self.send_error_json(HTTPStatus.FORBIDDEN, "非法来源")
            return False
        return True

    def serve_file(self, path, content_type=None, cache="no-store"):
        try:
            data = path.read_bytes()
        except OSError:
            self.send_error_json(HTTPStatus.NOT_FOUND, "文件不存在")
            return
        if content_type is None:
            content_type = mimetypes.guess_type(str(path))[0] or "application/octet-stream"
        self.send_bytes(HTTPStatus.OK, data, content_type, cache)

    def serve_public(self):
        try:
            template = PUBLIC_INDEX.read_text(encoding="utf-8")
        except OSError:
            self.send_error_json(HTTPStatus.INTERNAL_SERVER_ERROR, "缺少 public/index.html")
            return
        payload = json.dumps(get_public_data(), ensure_ascii=False, separators=(",", ":"))
        payload = payload.replace("</", "<\\/")
        marker = "window.XMAS_SITE_DATA = null;"
        if marker not in template:
            self.send_error_json(HTTPStatus.INTERNAL_SERVER_ERROR, "public/index.html 缺少数据挂载点")
            return
        template = template.replace(marker, "window.XMAS_SITE_DATA = " + payload + ";", 1)
        self.send_bytes(
            HTTPStatus.OK,
            template.encode("utf-8"),
            "text/html; charset=utf-8",
            "no-store",
        )

    def serve_admin(self):
        path = ADMIN_DIR / "index.html"
        if not path.is_file():
            self.send_error_json(HTTPStatus.NOT_FOUND, "后台页面不存在")
            return
        self.serve_file(path, "text/html; charset=utf-8", "no-store")

    def do_GET(self):
        path = urlsplit(self.path).path
        try:
            if path in ("/", "/index.html"):
                self.serve_public()
                return
            if path in ("/admin", "/admin/"):
                self.serve_admin()
                return
            if path == "/robots.txt":
                self.send_bytes(
                    HTTPStatus.OK,
                    b"User-agent: *\nDisallow: /admin\n",
                    "text/plain; charset=utf-8",
                    "no-store",
                )
                return
            if path == "/api/health":
                self.send_json(HTTPStatus.OK, {"ok": True})
                return
            if path == "/api/admin/session":
                self.send_json(HTTPStatus.OK, {"authenticated": self.is_authenticated()})
                return
            if path == "/api/admin/state":
                if not self.require_admin():
                    return
                self.send_json(HTTPStatus.OK, get_admin_data())
                return
            if path.startswith("/uploads/"):
                filename = path[len("/uploads/"):]
                if not re.match(r"^[A-Za-z0-9._-]+$", filename):
                    self.send_error_json(HTTPStatus.NOT_FOUND, "文件不存在")
                    return
                target = UPLOAD_DIR / filename
                if not target.is_file():
                    self.send_error_json(HTTPStatus.NOT_FOUND, "文件不存在")
                    return
                self.serve_file(target, None, "public, max-age=3600")
                return
            self.send_error_json(HTTPStatus.NOT_FOUND, "页面不存在")
        except Exception:
            traceback.print_exc()
            self.send_error_json(HTTPStatus.INTERNAL_SERVER_ERROR, "服务器错误")

    def do_POST(self):
        path = urlsplit(self.path).path
        try:
            if path == "/api/admin/login":
                self.handle_login()
                return
            if path == "/api/admin/logout":
                self.handle_logout()
                return
            if path == "/api/wishes":
                self.handle_public_wish()
                return
            if path == "/api/admin/photos":
                if not self.require_admin() or not self.require_same_origin():
                    return
                self.handle_photo_upload()
                return
            self.send_error_json(HTTPStatus.NOT_FOUND, "接口不存在")
        except ValueError as error:
            self.send_error_json(HTTPStatus.BAD_REQUEST, str(error))
        except Exception:
            traceback.print_exc()
            self.send_error_json(HTTPStatus.INTERNAL_SERVER_ERROR, "服务器错误")

    def do_PUT(self):
        path = urlsplit(self.path).path
        try:
            if not self.require_admin() or not self.require_same_origin():
                return
            if path == "/api/admin/settings":
                self.handle_settings()
                return
            if path == "/api/admin/photos":
                self.handle_photo_update()
                return
            if path == "/api/admin/advent":
                self.handle_advent()
                return
            self.send_error_json(HTTPStatus.NOT_FOUND, "接口不存在")
        except ValueError as error:
            self.send_error_json(HTTPStatus.BAD_REQUEST, str(error))
        except Exception:
            traceback.print_exc()
            self.send_error_json(HTTPStatus.INTERNAL_SERVER_ERROR, "服务器错误")

    def do_PATCH(self):
        path = urlsplit(self.path).path
        try:
            if not self.require_admin() or not self.require_same_origin():
                return
            match = re.match(r"^/api/admin/wishes/([A-Za-z0-9_-]+)$", path)
            if match:
                self.handle_wish_update(match.group(1))
                return
            self.send_error_json(HTTPStatus.NOT_FOUND, "接口不存在")
        except ValueError as error:
            self.send_error_json(HTTPStatus.BAD_REQUEST, str(error))
        except Exception:
            traceback.print_exc()
            self.send_error_json(HTTPStatus.INTERNAL_SERVER_ERROR, "服务器错误")

    def do_DELETE(self):
        path = urlsplit(self.path).path
        try:
            if not self.require_admin() or not self.require_same_origin():
                return
            match = re.match(r"^/api/admin/photos/([A-Za-z0-9_-]+)$", path)
            if match:
                self.handle_photo_delete(match.group(1))
                return
            match = re.match(r"^/api/admin/wishes/([A-Za-z0-9_-]+)$", path)
            if match:
                self.handle_wish_delete(match.group(1))
                return
            self.send_error_json(HTTPStatus.NOT_FOUND, "接口不存在")
        except Exception:
            traceback.print_exc()
            self.send_error_json(HTTPStatus.INTERNAL_SERVER_ERROR, "服务器错误")

    def handle_login(self):
        ip = self.get_ip()
        now = time.time()
        attempts = [stamp for stamp in LOGIN_ATTEMPTS.get(ip, []) if now - stamp < 600]
        if len(attempts) >= 6:
            self.send_error_json(HTTPStatus.TOO_MANY_REQUESTS, "尝试次数过多，请稍后再试")
            return
        data = self.read_json(64 * 1024)
        supplied = str(data.get("password", "")).encode("utf-8")
        if not hmac_compare(supplied, ADMIN_PASSWORD.encode("utf-8")):
            attempts.append(now)
            LOGIN_ATTEMPTS[ip] = attempts
            self.send_error_json(HTTPStatus.UNAUTHORIZED, "密码不正确")
            return
        LOGIN_ATTEMPTS.pop(ip, None)
        token = secrets.token_urlsafe(32)
        with LOCK:
            SESSIONS[token] = time.time() + SESSION_SECONDS
        secure = self.headers.get("X-Forwarded-Proto", "") == "https"
        cookie = (
            "xmas_admin=%s; Path=/; HttpOnly; SameSite=Strict; Max-Age=%d%s"
            % (token, SESSION_SECONDS, "; Secure" if secure else "")
        )
        self.send_json(HTTPStatus.OK, {"ok": True, "expiresIn": SESSION_SECONDS}, [("Set-Cookie", cookie)])

    def handle_logout(self):
        token = self.get_cookie("xmas_admin")
        if token:
            with LOCK:
                SESSIONS.pop(token, None)
        cookie = "xmas_admin=; Path=/; HttpOnly; SameSite=Strict; Max-Age=0"
        self.send_json(HTTPStatus.OK, {"ok": True}, [("Set-Cookie", cookie)])

    def handle_settings(self):
        data = self.read_json(128 * 1024)
        settings = data.get("settings", data)
        if not isinstance(settings, dict):
            raise ValueError("设置格式错误")
        with LOCK:
            for key in DEFAULT_SETTINGS:
                if key not in settings:
                    continue
                if key == "introEnabled":
                    STATE["settings"][key] = bool(settings[key])
                elif key == "photosLocked":
                    STATE["settings"][key] = bool(settings[key])
                else:
                    allow_newlines = key in ("message", "wishNote")
                    STATE["settings"][key] = clean_text(settings[key], 500, allow_newlines)
            save_state(STATE)
        self.send_json(HTTPStatus.OK, {"ok": True, "settings": STATE["settings"]})

    def handle_photo_upload(self):
        data = self.read_json()
        data_url = data.get("dataUrl", "")
        match = re.match(r"^data:image/(png|jpeg|jpg|webp);base64,([A-Za-z0-9+/=\s]+)$", data_url, re.S)
        if not match:
            raise ValueError("请上传 PNG、JPEG 或 WebP 图片")
        kind = "jpg" if match.group(1) in ("jpeg", "jpg") else match.group(1)
        try:
            raw = base64.b64decode(match.group(2), validate=False)
        except (ValueError, binascii.Error):
            raise ValueError("图片编码无效")
        if len(raw) > MAX_IMAGE_BYTES:
            raise ValueError("图片不能超过 4MB")
        if kind == "png" and not raw.startswith(b"\x89PNG\r\n\x1a\n"):
            raise ValueError("PNG 图片格式无效")
        if kind == "jpg" and not raw.startswith(b"\xff\xd8\xff"):
            raise ValueError("JPEG 图片格式无效")
        if kind == "webp" and not (raw.startswith(b"RIFF") and raw[8:12] == b"WEBP"):
            raise ValueError("WebP 图片格式无效")
        file_name = "photo-%d-%s.%s" % (int(time.time()), secrets.token_hex(5), kind)
        target = UPLOAD_DIR / file_name
        target.write_bytes(raw)
        photo = {
            "id": secrets.token_hex(8),
            "file": file_name,
            "title": clean_text(data.get("title"), 60) or "新的回忆",
            "meta": clean_text(data.get("meta"), 24) or "OUR MEMORY",
            "sort": len(STATE["photos"]),
            "visible": True,
        }
        with LOCK:
            STATE["photos"].append(photo)
            save_state(STATE)
        self.send_json(HTTPStatus.CREATED, {"ok": True, "photo": dict(photo, src="/uploads/" + file_name)})

    def handle_photo_update(self):
        data = self.read_json(256 * 1024)
        items = data.get("photos")
        if not isinstance(items, list):
            raise ValueError("照片列表格式错误")
        with LOCK:
            by_id = {photo["id"]: photo for photo in STATE["photos"]}
            ordered = []
            seen = set()
            for item in items:
                if not isinstance(item, dict):
                    continue
                photo = by_id.get(clean_text(item.get("id"), 40))
                if not photo or photo["id"] in seen:
                    continue
                seen.add(photo["id"])
                photo["title"] = clean_text(item.get("title"), 60) or "新的回忆"
                photo["meta"] = clean_text(item.get("meta"), 24) or "OUR MEMORY"
                photo["visible"] = bool(item.get("visible", True))
                photo["sort"] = len(ordered)
                ordered.append(photo)
            for photo in STATE["photos"]:
                if photo["id"] not in seen:
                    photo["sort"] = len(ordered)
                    ordered.append(photo)
            STATE["photos"] = ordered
            save_state(STATE)
        self.send_json(HTTPStatus.OK, {"ok": True, "photos": get_admin_data()["photos"]})

    def handle_photo_delete(self, photo_id):
        with LOCK:
            photo = next((item for item in STATE["photos"] if item["id"] == photo_id), None)
            if not photo:
                self.send_error_json(HTTPStatus.NOT_FOUND, "照片不存在")
                return
            STATE["photos"] = [item for item in STATE["photos"] if item["id"] != photo_id]
            for item in STATE["advent"]:
                if item.get("photoId") == photo_id:
                    item["photoId"] = ""
            save_state(STATE)
        try:
            (UPLOAD_DIR / photo["file"]).unlink()
        except OSError:
            pass
        self.send_json(HTTPStatus.OK, {"ok": True})

    def handle_advent(self):
        data = self.read_json(128 * 1024)
        items = data.get("items")
        if not isinstance(items, list):
            raise ValueError("日历数据格式错误")
        by_day = {item.get("day"): item for item in items if isinstance(item, dict)}
        photo_ids = {photo["id"] for photo in STATE["photos"]}
        with LOCK:
            for day in range(1, 25):
                incoming = by_day.get(day, {})
                message = clean_text(incoming.get("message", ""), 240)
                if not message:
                    message = DEFAULT_ADVENT[day - 1]
                photo_id = clean_text(incoming.get("photoId", ""), 40)
                STATE["advent"][day - 1] = {
                    "day": day,
                    "message": message,
                    "photoId": photo_id if photo_id in photo_ids else "",
                }
            save_state(STATE)
        self.send_json(HTTPStatus.OK, {"ok": True})

    def handle_public_wish(self):
        ip = self.get_ip()
        now = time.time()
        posts = [stamp for stamp in WISH_POSTS.get(ip, []) if now - stamp < 3600]
        if len(posts) >= 8:
            self.send_error_json(HTTPStatus.TOO_MANY_REQUESTS, "愿望太多了，请稍后再试")
            return
        data = self.read_json(32 * 1024)
        text = clean_text(data.get("text"), 120)
        if not text:
            raise ValueError("愿望不能为空")
        wish = {
            "id": secrets.token_hex(8),
            "text": text,
            "status": "new",
            "createdAt": now_iso(),
        }
        with LOCK:
            STATE["wishes"].append(wish)
            if len(STATE["wishes"]) > 1000:
                STATE["wishes"] = STATE["wishes"][-1000:]
            save_state(STATE)
        posts.append(now)
        WISH_POSTS[ip] = posts
        self.send_json(HTTPStatus.CREATED, {"ok": True})

    def handle_wish_update(self, wish_id):
        data = self.read_json(32 * 1024)
        status = data.get("status")
        if status not in ("new", "read"):
            raise ValueError("状态无效")
        with LOCK:
            wish = next((item for item in STATE["wishes"] if item["id"] == wish_id), None)
            if not wish:
                self.send_error_json(HTTPStatus.NOT_FOUND, "愿望不存在")
                return
            wish["status"] = status
            save_state(STATE)
        self.send_json(HTTPStatus.OK, {"ok": True})

    def handle_wish_delete(self, wish_id):
        with LOCK:
            before = len(STATE["wishes"])
            STATE["wishes"] = [item for item in STATE["wishes"] if item["id"] != wish_id]
            if len(STATE["wishes"]) == before:
                self.send_error_json(HTTPStatus.NOT_FOUND, "愿望不存在")
                return
            save_state(STATE)
        self.send_json(HTTPStatus.OK, {"ok": True})


def hmac_compare(left, right):
    import hmac
    return hmac.compare_digest(left, right)


ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD", "").strip()
GENERATED_PASSWORD = False
if not ADMIN_PASSWORD:
    ADMIN_PASSWORD = secrets.token_urlsafe(9)
    GENERATED_PASSWORD = True


def main():
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    print("Christmas site running at http://%s:%d/" % (HOST, PORT))
    print("Admin console: http://%s:%d/admin" % (HOST, PORT))
    print("Data: %s" % DATA_DIR)
    if GENERATED_PASSWORD:
        print("!" * 64)
        print("WARNING: ADMIN_PASSWORD was not set.")
        print("Temporary admin password: %s" % ADMIN_PASSWORD)
        print("Set ADMIN_PASSWORD and restart before exposing this server.")
        print("!" * 64)
    else:
        print("Admin password loaded from ADMIN_PASSWORD.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
