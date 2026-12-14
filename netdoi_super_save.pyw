"""Netdoi super Save: exchange files between this PC and a phone browser on the same LAN.

The phone browses the shared folder and its subfolders, previews files (images,
video, audio, PDF pages, text), downloads one file or a zip of a selection or a
folder, uploads any file, and captures this PC's screen.

The web UI is in the web/ folder next to this script. Runs without a window; a
tray icon shows that it is running. Settings (PIN, port, share_dir) are in
config.json next to this script and are reloaded when the file changes.
"""

import contextlib
import ctypes
import hashlib
import hmac
import io
import json
import logging
import math
import os
import re
import secrets
import shutil
import socket
import stat
import struct
import subprocess
import sys
import threading
import time
import zipfile
from collections import OrderedDict
from ctypes import wintypes
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from logging.handlers import RotatingFileHandler
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlsplit

import pystray
from PIL import Image, ImageDraw, ImageFont, ImageGrab, ImageOps

APP_DIR = Path(__file__).resolve().parent
WEB_DIR = APP_DIR / "web"
CONFIG_PATH = APP_DIR / "config.json"
LOG_PATH = APP_DIR / "netdoi_super_save.log"
LOGO_PATH = APP_DIR / "logo.jpg"
DEFAULT_PORT = 8765
DEFAULT_SHARE_DIR = Path.home() / "Desktop" / "Netdoi Share"
CHUNK_SIZE = 1024 * 1024
SOCKET_TIMEOUT = 120
MAX_NAME_LENGTH = 180
PART_PREFIX = ".upload-"
PART_SUFFIX = ".part"
RESERVED_NAMES = {"CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$"} | {
    f"{device}{n}" for device in ("COM", "LPT") for n in "0123456789\u00b9\u00b2\u00b3"
}
HIDDEN_NAMES = {"desktop.ini", "thumbs.db", ".ds_store"}
HIDDEN_ATTRS = stat.FILE_ATTRIBUTE_HIDDEN | stat.FILE_ATTRIBUTE_SYSTEM
MAX_FAILS = 5
LOCK_SECONDS = 300
COOKIE_NAME = "ps_session"
THUMB_SIZE = 256
THUMB_CACHE_ITEMS = 600
PDF_MAX_PIXELS = 12_000_000
TEXT_LIMIT = 512 * 1024
SEARCH_LIMIT = 300
SEARCH_SECONDS = 4
ZIP_TOKEN_SECONDS = 900
MAX_JSON_BODY = 1024 * 1024
CLIPS_PATH = APP_DIR / "clips.json"
MAX_CLIPS = 50
MAX_CLIP_CHARS = 100_000
# Cloudflare quick tunnel: guests reach a second listener on loopback only, so being a guest
# depends on which socket the request came in on, never on a header.
DEFAULT_GUEST_PORT = 8766
GUEST_PIN_DIGITS = 8
GUEST_MAX_FAILS = 10  # wrong guest PINs (from anyone) before guest login is locked
GUEST_LOCK_SECONDS = 600
CLOUDFLARED_PATHS = [
    Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "cloudflared" / "cloudflared.exe",
    Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "cloudflared" / "cloudflared.exe",
    Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft" / "WinGet" / "Links" / "cloudflared.exe",
]
DEFAULT_TUNNEL_IDLE_MINUTES = 30  # tunnel closes itself after this long without a guest request
PIN_DIGITS = 8
# Resumable upload for big files: the page sends pieces, each well under Cloudflare's 100 MB.
UPLOAD_PIECE_MAX = 16 * CHUNK_SIZE
UPLOAD_SESSION_SECONDS = 24 * 3600
# Self-update from GitHub: every machine is a git clone of the public repo.
UPDATE_REMOTE = "origin"
UPDATE_BRANCH = "main"
UPDATE_CHECK_SECONDS = 6 * 3600
GIT_PATHS = [
    Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Git" / "cmd" / "git.exe",
    Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "Git" / "cmd" / "git.exe",
    Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Git" / "cmd" / "git.exe",
]
TUNNEL_ATTEMPTS = 3  # Cloudflare sometimes refuses a new quick tunnel for a moment; try again
TUNNEL_START_SECONDS = 45  # no URL by then: give up and say why
TUNNEL_DNS_SECONDS = 30  # wait at most this long for the new URL's DNS before showing the link
TUNNEL_DNS_BLIND_SECONDS = 5  # fixed wait when Cloudflare's nameservers cannot be asked
TUNNEL_DNS_SERVERS = ("kevin.ns.cloudflare.com", "marjory.ns.cloudflare.com")  # trycloudflare.com NS
TUNNEL_URL_RE = re.compile(r"https://[a-z0-9-]+\.trycloudflare\.com")

KIND_EXTENSIONS = {
    "image": "jpg jpeg png gif webp bmp avif heic heif tif tiff svg ico",
    "video": "mp4 m4v mov webm mkv avi 3gp wmv flv mpg mpeg ts",
    "audio": "mp3 m4a aac wav ogg oga opus flac wma amr",
    "pdf": "pdf",
    "doc": "doc docx odt rtf pages",
    "sheet": "xls xlsx xlsm ods numbers",
    "slide": "ppt pptx odp key",
    "archive": "zip rar 7z tar gz tgz bz2 xz iso",
    "text": "txt md log csv tsv json xml yaml yml ini cfg conf rsc py js ts css html htm sql bat cmd ps1 sh",
    "apk": "apk xapk",
}
KIND_OF_EXT = {ext: kind for kind, exts in KIND_EXTENSIONS.items() for ext in exts.split()}
# Only these are ever served inline; everything else (html, svg, xml...) is forced to download.
INLINE_TYPES = {
    "jpg": "image/jpeg", "jpeg": "image/jpeg", "png": "image/png", "gif": "image/gif",
    "webp": "image/webp", "bmp": "image/bmp", "avif": "image/avif",
    "mp4": "video/mp4", "m4v": "video/mp4", "mov": "video/mp4", "webm": "video/webm",
    "mkv": "video/x-matroska", "3gp": "video/3gpp",
    "mp3": "audio/mpeg", "m4a": "audio/mp4", "aac": "audio/aac", "wav": "audio/wav",
    "ogg": "audio/ogg", "oga": "audio/ogg", "opus": "audio/ogg", "flac": "audio/flac",
}
THUMB_EXT = {"jpg", "jpeg", "png", "gif", "webp", "bmp", "tif", "tiff", "pdf"}
STATIC_FILES = {
    "/app.js": (WEB_DIR / "app.js", "text/javascript; charset=utf-8"),
    "/app.css": (WEB_DIR / "app.css", "text/css; charset=utf-8"),
    "/manifest.webmanifest": (WEB_DIR / "manifest.webmanifest", "application/manifest+json"),
    "/logo.jpg": (LOGO_PATH, "image/jpeg"),
}
PAGE_CSP = ("default-src 'self'; img-src 'self' blob: data:; media-src 'self' blob:; "
            "style-src 'self' 'unsafe-inline'; script-src 'self'; connect-src 'self'; "
            "frame-ancestors 'none'; base-uri 'none'; form-action 'self'")

log = logging.getLogger("netdoi_super_save")
capture_lock = threading.Lock()
fail_lock = threading.Lock()
failures = {}  # client ip -> (count, locked_until)
pdf_lock = threading.Lock()  # PyMuPDF is not thread safe
thumb_slots = threading.BoundedSemaphore(2)
thumb_lock = threading.Lock()
thumb_cache = OrderedDict()  # (path, mtime_ns, size) -> jpeg bytes, b"" when it failed
zip_lock = threading.Lock()
zip_jobs = {}  # token -> (expires, [(arcname, path)], filename)
clipboard_lock = threading.Lock()
clips_lock = threading.Lock()
tray = None  # pystray.Icon once the tray is running
guest_fails = [0, 0.0]  # wrong guest PINs, guest login locked until (monotonic)
uploads_lock = threading.Lock()
uploads = {}  # upload id -> session dict (resumable upload)


def setup_logging():
    handler = RotatingFileHandler(LOG_PATH, maxBytes=200_000, backupCount=1, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    log.addHandler(handler)
    log.setLevel(logging.INFO)


def write_text_atomic(path, text):
    """Write a whole file so a power cut leaves either the old or the new content."""
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def new_pin():
    return "".join(secrets.choice("0123456789") for _ in range(PIN_DIGITS))


def load_config():
    config = {}
    if CONFIG_PATH.exists():
        config = json.loads(CONFIG_PATH.read_text(encoding="utf-8-sig"))
    changed = False
    defaults = {
        "pin": new_pin,
        "port": lambda: DEFAULT_PORT,
        "secret": lambda: secrets.token_hex(32),
        "share_dir": lambda: str(DEFAULT_SHARE_DIR),
    }
    for key, make in defaults.items():
        if not config.get(key):
            config[key] = make()
            changed = True
    if changed:
        write_text_atomic(CONFIG_PATH, json.dumps(config, indent=2, ensure_ascii=False))
    return config


config_lock = threading.Lock()
config_mtime = None


def refresh_config():
    """Reload config.json after it is edited, so a new PIN works without a restart."""
    global config_mtime
    try:
        mtime = CONFIG_PATH.stat().st_mtime_ns
    except OSError:
        return
    with config_lock:
        if mtime == config_mtime:
            return
        try:
            config = load_config()
            share_dir = Path(config["share_dir"])
            share_dir.mkdir(parents=True, exist_ok=True)
            config_mtime = CONFIG_PATH.stat().st_mtime_ns
        except (OSError, ValueError, KeyError):
            log.exception("config.json is invalid, keeping previous settings")
            config_mtime = mtime
            return
        old = Handler.config
        if old and str(old.get("port")) != str(config["port"]):
            log.warning("port change needs a restart")
        if old and str(old.get("pin")) != str(config["pin"]):
            log.info("PIN changed")
        Handler.config = config
        Handler.share_dir = share_dir.resolve()
    update_tray()


def is_paused():
    return bool(Handler.config and Handler.config.get("paused"))


def update_config(**changes):
    with config_lock:
        config = json.loads(CONFIG_PATH.read_text(encoding="utf-8-sig"))
        config.update(changes)
        write_text_atomic(CONFIG_PATH, json.dumps(config, indent=2, ensure_ascii=False))
    refresh_config()


def set_paused(paused):
    """Turn sharing off/on. Stored in config.json so it survives a restart."""
    update_config(paused=bool(paused))
    log.info("sharing %s", "paused" if paused else "resumed")


def lan_ip():
    # Connecting a UDP socket sends no packet; it only selects the outgoing interface.
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("192.0.2.1", 9))
            return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"


def show_qr(url, caption=None):
    """Save a QR code of the phone URL next to the script and open it in the image viewer."""
    import segno  # imported here so the server still runs if segno is missing

    buffer = io.BytesIO()
    segno.make(url, error="m").save(buffer, kind="png", scale=12, border=4)
    code = Image.open(io.BytesIO(buffer.getvalue())).convert("RGB")
    font = ImageFont.load_default(size=34)
    lines = [url] + ([caption] if caption else [])
    width = max(code.width, max(int(font.getlength(line)) for line in lines) + 60)
    image = Image.new("RGB", (width, code.height + 20 + 50 * len(lines)), "white")
    image.paste(code, ((width - code.width) // 2, 0))
    draw = ImageDraw.Draw(image)
    for n, line in enumerate(lines):
        draw.text((image.width // 2, code.height + 20 + 50 * n), line, fill="black", font=font, anchor="mt")
    path = APP_DIR / "qr.png"
    image.save(path)
    os.startfile(path)


def capture_png():
    with capture_lock:
        image = ImageGrab.grab(all_screens=True)
        buffer = io.BytesIO()
        image.save(buffer, "PNG", compress_level=3)
    return buffer.getvalue()


# ------------------------------------------------------------------ clipboard

CF_UNICODETEXT = 13
GMEM_MOVEABLE = 0x0002
_user32 = ctypes.WinDLL("user32", use_last_error=True)
_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
_user32.OpenClipboard.argtypes = [wintypes.HWND]
_user32.OpenClipboard.restype = wintypes.BOOL
_user32.CloseClipboard.restype = wintypes.BOOL
_user32.EmptyClipboard.restype = wintypes.BOOL
_user32.IsClipboardFormatAvailable.argtypes = [wintypes.UINT]
_user32.IsClipboardFormatAvailable.restype = wintypes.BOOL
_user32.GetClipboardData.argtypes = [wintypes.UINT]
_user32.GetClipboardData.restype = wintypes.HANDLE
_user32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
_user32.SetClipboardData.restype = wintypes.HANDLE
_kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
_kernel32.GlobalAlloc.restype = wintypes.HGLOBAL
_kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
_kernel32.GlobalLock.restype = ctypes.c_void_p
_kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
_kernel32.GlobalUnlock.restype = wintypes.BOOL
_kernel32.GlobalFree.argtypes = [wintypes.HGLOBAL]
_kernel32.GlobalFree.restype = wintypes.HGLOBAL


class _Clipboard:
    """Open the Windows clipboard, retrying while another program holds it."""

    def __enter__(self):
        clipboard_lock.acquire()
        for _ in range(40):
            if _user32.OpenClipboard(None):
                return self
            time.sleep(0.05)
        clipboard_lock.release()
        raise OSError("clipboard is busy")

    def __exit__(self, *exc):
        _user32.CloseClipboard()
        clipboard_lock.release()


def get_clipboard_text():
    with _Clipboard():
        if not _user32.IsClipboardFormatAvailable(CF_UNICODETEXT):
            return None
        handle = _user32.GetClipboardData(CF_UNICODETEXT)
        if not handle:
            return None
        pointer = _kernel32.GlobalLock(handle)
        if not pointer:
            return None
        try:
            return ctypes.wstring_at(pointer)
        finally:
            _kernel32.GlobalUnlock(handle)


def set_clipboard_text(text):
    data = text.replace("\r\n", "\n").replace("\n", "\r\n").encode("utf-16-le") + b"\0\0"
    with _Clipboard():
        _user32.EmptyClipboard()
        handle = _kernel32.GlobalAlloc(GMEM_MOVEABLE, len(data))
        if not handle:
            raise OSError("GlobalAlloc failed")
        pointer = _kernel32.GlobalLock(handle)
        ctypes.memmove(pointer, data, len(data))
        _kernel32.GlobalUnlock(handle)
        if not _user32.SetClipboardData(CF_UNICODETEXT, handle):
            _kernel32.GlobalFree(handle)  # still ours only when SetClipboardData failed
            raise OSError("SetClipboardData failed")


def load_clips():
    try:
        clips = json.loads(CLIPS_PATH.read_text(encoding="utf-8"))
        return clips if isinstance(clips, list) else []
    except (OSError, ValueError):
        return []


def add_clip(text, source):
    """Store a text message (newest first). source is 'phone' or 'pc'."""
    text = text.replace("\r\n", "\n")[:MAX_CLIP_CHARS]
    with clips_lock:
        clips = load_clips()
        if clips and clips[0]["text"] == text and clips[0]["from"] == source:
            return clips[0]  # pressing the button twice adds nothing
        clip = {"id": secrets.token_hex(6), "text": text, "from": source, "time": time.time()}
        clips = [clip] + clips[: MAX_CLIPS - 1]
        write_text_atomic(CLIPS_PATH, json.dumps(clips, ensure_ascii=False))
    return clip


def clear_clips():
    with clips_lock:
        write_text_atomic(CLIPS_PATH, "[]")


def delete_clip(clip_id):
    """Remove one message; returns the remaining list."""
    with clips_lock:
        clips = [c for c in load_clips() if c.get("id") != clip_id]
        write_text_atomic(CLIPS_PATH, json.dumps(clips, ensure_ascii=False))
    return clips


def notify(message, title="Netdoi super Save"):
    """Windows toast from the tray. Off unless config.json has "notify": true (user found them noisy)."""
    if not (Handler.config and Handler.config.get("notify") is True):
        return
    try:
        if tray is not None:
            tray.notify(message[:200], title)
    except Exception:
        log.info("tray notification failed", exc_info=True)


# ---------------------------------------------------------------- file system


def safe_name(raw):
    """Turn a client supplied file name into a plain Windows file name, or None."""
    name = raw.replace("\\", "/").rsplit("/", 1)[-1]
    name = "".join("_" if c in '<>:"|?*' else c for c in name if c.isprintable() or c == "\u200d")
    name = name.strip().rstrip(". ")
    if not name:
        return None
    if name.split(".", 1)[0].rstrip().upper() in RESERVED_NAMES:
        name = "_" + name
    if len(name) > MAX_NAME_LENGTH:
        suffix = Path(name).suffix[:20]
        name = name[: MAX_NAME_LENGTH - len(suffix)] + suffix
    return name


def extension(name):
    return Path(name).suffix.lower().lstrip(".")


def kind_of(name):
    return KIND_OF_EXT.get(extension(name), "other")


def preview_of(name):
    """How the web page can show this file: image, video, audio, pdf, text or None."""
    ext = extension(name)
    kind = kind_of(name)
    if ext in INLINE_TYPES:
        return kind
    if kind in ("pdf", "text"):
        return kind
    return None


def is_hidden_name(name):
    lower = name.lower()
    partial = lower.startswith(PART_PREFIX) and lower.endswith(PART_SUFFIX)
    return partial or lower in HIDDEN_NAMES or name.startswith("~$")


def is_link(entry):
    try:
        return entry.is_symlink() or entry.is_junction()
    except OSError:
        return True


def is_visible(entry):
    """Plain, non-hidden files and folders. Links and junctions are never shown or followed."""
    if is_hidden_name(entry.name) or is_link(entry):
        return False
    try:
        return not entry.stat(follow_symlinks=False).st_file_attributes & HIDDEN_ATTRS
    except OSError:
        return False


def split_rel(rel):
    """Split a '/'-separated relative path into checked parts, or None if not allowed."""
    rel = rel.strip("/")
    parts = rel.split("/") if rel else []
    for part in parts:
        if part in ("", ".", "..") or any(c in part for c in "\\:\0") or is_hidden_name(part):
            return None
    return parts


def resolve_rel(share_dir, rel, want=None):
    """Map a path relative to the shared folder onto disk; None if missing or outside it."""
    parts = split_rel(rel)
    if parts is None:
        return None
    try:
        real = share_dir.joinpath(*parts).resolve(strict=True)
        if real != share_dir:
            if not real.is_relative_to(share_dir):
                return None  # escaped through a link or a device name
            if os.stat(real).st_file_attributes & HIDDEN_ATTRS:
                return None
        if want == "dir" and not real.is_dir():
            return None
        if want == "file" and not real.is_file():
            return None
    except (OSError, ValueError):
        return None
    return real


def join_rel(*parts):
    return "/".join(p.strip("/") for p in parts if p and p.strip("/"))


def count_children(path, cap=9999):
    count = 0
    try:
        with os.scandir(path) as entries:
            for entry in entries:
                if is_visible(entry):
                    count += 1
                    if count >= cap:
                        break
    except OSError:
        return None
    return count


def describe(entry):
    info = entry.stat(follow_symlinks=False)
    if entry.is_dir(follow_symlinks=False):
        return {"name": entry.name, "kind": "folder", "mtime": info.st_mtime,
                "count": count_children(entry.path)}
    return {"name": entry.name, "kind": kind_of(entry.name), "preview": preview_of(entry.name),
            "thumb": extension(entry.name) in THUMB_EXT, "size": info.st_size, "mtime": info.st_mtime}


def list_dir(path):
    items = []
    with os.scandir(path) as entries:
        for entry in entries:
            try:
                if is_visible(entry):
                    items.append(describe(entry))
            except OSError:
                continue  # removed or unreadable while listing
    return items


def walk(root):
    """Yield (entry, relative parent parts) for every visible entry below root."""
    stack = [(root, ())]
    while stack:
        folder, rel = stack.pop()
        try:
            with os.scandir(folder) as it:
                entries = [e for e in it if is_visible(e)]
        except OSError:
            continue
        for entry in entries:
            yield entry, rel
            try:
                if entry.is_dir(follow_symlinks=False):
                    stack.append((entry.path, rel + (entry.name,)))
            except OSError:
                pass


class SHFILEOPSTRUCTW(ctypes.Structure):
    _fields_ = [
        ("hwnd", wintypes.HWND),
        ("wFunc", wintypes.UINT),
        ("pFrom", ctypes.c_void_p),
        ("pTo", ctypes.c_void_p),
        ("fFlags", ctypes.c_ushort),
        ("fAnyOperationsAborted", wintypes.BOOL),
        ("hNameMappings", ctypes.c_void_p),
        ("lpszProgressTitle", wintypes.LPCWSTR),
    ]


FO_DELETE = 3
FOF_SILENT = 0x0004
FOF_NOCONFIRMATION = 0x0010
FOF_ALLOWUNDO = 0x0040
FOF_NOERRORUI = 0x0400
FOF_WANTNUKEWARNING = 0x4000  # ask on the PC instead of silently destroying a file too big for the bin


def send_to_recycle_bin(path):
    """Move one file or folder to the Windows Recycle Bin. Raises OSError on failure."""
    buffer = ctypes.create_unicode_buffer(str(path) + "\0")  # list must end with two NULs
    op = SHFILEOPSTRUCTW()
    op.wFunc = FO_DELETE
    op.pFrom = ctypes.cast(buffer, ctypes.c_void_p)
    op.fFlags = FOF_ALLOWUNDO | FOF_NOCONFIRMATION | FOF_SILENT | FOF_NOERRORUI | FOF_WANTNUKEWARNING
    result = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op))
    if result or op.fAnyOperationsAborted or os.path.lexists(path):
        raise OSError(f"SHFileOperation failed ({result:#x})")


def new_name_or_none(raw):
    """A name typed on the phone for rename / new folder, or None when not usable."""
    if not isinstance(raw, str) or any(c in raw for c in "/\\"):
        return None
    name = safe_name(raw)
    if name is None or name in (".", "..") or is_hidden_name(name):
        return None
    return name


def move_without_overwrite(source, folder, name):
    stem, suffix = Path(name).stem, Path(name).suffix
    target = folder / name
    number = 0
    while True:
        try:
            os.rename(source, target)  # on Windows this fails if the target exists
            return target
        except FileExistsError:
            number += 1
            target = folder / f"{stem} ({number}){suffix}"


def expire_uploads():
    """Forget resumable uploads untouched for a day (call with uploads_lock held)."""
    now = time.monotonic()
    for upload_id in [i for i, s in uploads.items() if now - s["touched"] > UPLOAD_SESSION_SECONDS]:
        session = uploads.pop(upload_id)
        try:
            session["part"].unlink(missing_ok=True)
        except OSError:
            log.warning("cannot remove %s", session["part"])


def remove_stale_parts(root):
    stack = [root]
    while stack:
        folder = stack.pop()
        try:
            with os.scandir(folder) as it:
                entries = list(it)
        except OSError:
            continue
        for entry in entries:
            if is_link(entry):
                continue
            name = entry.name.lower()
            try:
                if entry.is_dir(follow_symlinks=False):
                    stack.append(entry.path)
                elif name.startswith(PART_PREFIX) and name.endswith(PART_SUFFIX):
                    os.unlink(entry.path)
            except OSError:
                log.warning("cannot clean %s", entry.path)


def disposition(name, kind="attachment"):
    fallback = "".join(c if " " <= c <= "~" and c not in '"\\' else "_" for c in name)
    return f"{kind}; filename=\"{fallback}\"; filename*=UTF-8''{quote(name, safe='')}"


def parse_range(header, size):
    """Return (start, end) for a single byte range, None to send everything, False if unsatisfiable."""
    match = re.fullmatch(r"\s*bytes=(\d*)-(\d*)\s*", header or "")
    if not match or not (match[1] or match[2]):
        return None
    if match[1]:
        start = int(match[1])
        end = min(int(match[2]), size - 1) if match[2] else size - 1
    else:
        start, end = max(0, size - int(match[2])), size - 1
    if start >= size or start > end:
        return False
    return start, end


# ----------------------------------------------------------- previews / thumbs


def flatten(image):
    if image.mode in ("RGBA", "LA", "P", "PA"):
        image = image.convert("RGBA")
        background = Image.new("RGB", image.size, "white")
        background.paste(image, mask=image.getchannel("A"))
        return background
    return image.convert("RGB")


def jpeg_bytes(image, quality=82):
    buffer = io.BytesIO()
    flatten(image).save(buffer, "JPEG", quality=quality, optimize=True)
    return buffer.getvalue()


def render_pdf_page(path, page_no, width):
    """Return (page_count, PIL image) for one PDF page rendered about `width` pixels wide."""
    import pymupdf  # imported lazily so the server starts even without it

    with pdf_lock, pymupdf.open(path) as doc:
        count = doc.page_count
        if not 0 <= page_no < count:
            raise IndexError(page_no)
        page = doc[page_no]
        rect = page.rect
        zoom = min(width / rect.width, math.sqrt(PDF_MAX_PIXELS / (rect.width * rect.height)), 6)
        pix = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), alpha=False)
        image = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
    return count, image


def pdf_page_count(path):
    import pymupdf

    with pdf_lock, pymupdf.open(path) as doc:
        if doc.needs_pass:
            raise ValueError("encrypted")
        return doc.page_count


def make_thumb(path):
    if extension(path.name) == "pdf":
        _, image = render_pdf_page(path, 0, THUMB_SIZE * 1.5)
    else:
        with Image.open(path) as source:
            source.draft("RGB", (THUMB_SIZE * 2, THUMB_SIZE * 2))
            image = ImageOps.exif_transpose(source)
            image.thumbnail((THUMB_SIZE * 1.5, THUMB_SIZE * 1.5))
    image.thumbnail((THUMB_SIZE * 1.5, THUMB_SIZE * 1.5))
    return jpeg_bytes(image, 78)


def cached_thumb(path):
    info = path.stat()
    key = (str(path), info.st_mtime_ns, info.st_size)
    with thumb_lock:
        if key in thumb_cache:
            thumb_cache.move_to_end(key)
            return thumb_cache[key]
    with thumb_slots:
        try:
            data = make_thumb(path)
        except Exception:
            log.info("no thumbnail for %s", path, exc_info=True)
            data = b""
    with thumb_lock:
        thumb_cache[key] = data
        while len(thumb_cache) > THUMB_CACHE_ITEMS:
            thumb_cache.popitem(last=False)
    return data


def read_text(path):
    with path.open("rb") as source:
        data = source.read(TEXT_LIMIT + 1)
    truncated = len(data) > TEXT_LIMIT
    data = data[:TEXT_LIMIT]
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16", "replace"), "utf-16", truncated
    try:
        return data.decode("utf-8-sig"), "utf-8", truncated
    except UnicodeDecodeError as error:
        if truncated and error.start >= len(data) - 3:
            return data[: error.start].decode("utf-8-sig", "replace"), "utf-8", truncated
    try:
        return data.decode("cp874"), "cp874", truncated
    except UnicodeDecodeError:
        return data.decode("utf-8", "replace"), "utf-8", truncated


# ------------------------------------------------------------------- web pages


def web_file(name):
    return (WEB_DIR / name).read_text(encoding="utf-8")


class Handler(BaseHTTPRequestHandler):
    timeout = SOCKET_TIMEOUT
    config = None
    share_dir = None

    # ---- helpers

    @property
    def guest(self):
        """True when the request came in through the Cloudflare tunnel listener."""
        return getattr(self.server, "guest", False)

    def client_ip(self):
        # Only the tunnel listener can trust Cf-Connecting-IP: it is bound to loopback.
        if self.guest:
            return (self.headers.get("Cf-Connecting-IP", "") or "?") + " (tunnel)"
        return self.client_address[0]

    def expected_pin(self):
        return tunnel.pin if self.guest else str(self.config["pin"])

    def session_token(self):
        key = bytes.fromhex(self.config["secret"])
        if self.guest:
            # A new guest PIN per tunnel start: stopping the tunnel ends every guest session,
            # and a LAN cookie never works here (nor a guest cookie on the LAN).
            if not tunnel.pin:
                return None
            return hmac.new(key, ("guest:" + tunnel.pin).encode(), hashlib.sha256).hexdigest()
        return hmac.new(key, str(self.config["pin"]).encode(), hashlib.sha256).hexdigest()

    def is_authorized(self):
        refresh_config()
        try:
            cookie = SimpleCookie(self.headers.get("Cookie", ""))
        except CookieError:
            return False
        item = cookie.get(COOKIE_NAME)
        token = self.session_token()
        return bool(item and token) and hmac.compare_digest(item.value.encode(), token.encode())

    def start(self, status, content_type, length=None, headers=None, cache="no-store"):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        if length is not None:
            self.send_header("Content-Length", str(length))
        self.send_header("Cache-Control", cache)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        self.end_headers()

    def reply(self, status, body=b"", content_type="text/plain; charset=utf-8", headers=None, cache="no-store"):
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.start(status, content_type, len(body), headers, cache)
        self.wfile.write(body)

    def reply_json(self, data, status=200):
        self.reply(status, json.dumps(data, ensure_ascii=False), "application/json; charset=utf-8")

    def query(self):
        pairs = parse_qs(urlsplit(self.path).query, keep_blank_values=True)
        return {key: values[0] for key, values in pairs.items()}

    def read_body(self, limit):
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            return None
        if not 0 <= length <= limit:
            return None
        return self.rfile.read(length)

    def login_page(self, status=200, message=""):
        page = web_file("login.html").replace("__MESSAGE__", message)
        self.reply(status, page, "text/html; charset=utf-8", {"Content-Security-Policy": PAGE_CSP})

    def log_message(self, fmt, *args):
        pass  # no console under pythonw

    # ---- routing

    @staticmethod
    def sharing_paused():
        refresh_config()  # pick up a pause set from the tray or by editing config.json
        return is_paused()

    def guest_forbidden(self, path):
        # Tunnel visitors get files only: no screen capture, no text/clipboard.
        return self.guest and (path == "/capture" or path == "/api/clips" or path.startswith("/api/clips/"))

    def paused_reply(self, path):
        if path == "/":
            self.reply(503, web_file("paused.html"), "text/html; charset=utf-8",
                       {"Content-Security-Policy": PAGE_CSP})
        else:
            self.reply(503, "ปิดการแชร์อยู่ เปิดได้จากไอคอนที่คอม")

    def do_GET(self):
        if not self.guest:
            self.serve_get()
            return
        with tunnel.busy():  # a long download must not be cut by the idle auto-off
            self.serve_get()

    def serve_get(self):
        path = urlsplit(self.path).path
        try:
            if path in STATIC_FILES:
                file, content_type = STATIC_FILES[path]
                self.reply(200, file.read_bytes(), content_type, cache="no-cache")
            elif self.sharing_paused():
                self.paused_reply(path)
            elif self.guest and path.startswith("/k/"):
                # One-tap link sent by chat: the guest PIN is in the path, then a clean redirect to /.
                self.handle_guest_login(unquote(path[len("/k/"):]).strip())
            elif path == "/":
                if self.is_authorized():
                    page = web_file("index.html")
                    if self.guest:
                        page = page.replace("<body>", '<body class="guest">', 1)
                    self.reply(200, page, "text/html; charset=utf-8", {"Content-Security-Policy": PAGE_CSP})
                else:
                    self.login_page()
            elif not self.is_authorized():
                self.reply(401, "unauthorized")
            elif self.guest_forbidden(path):
                self.reply(403, "ใช้ได้เฉพาะในวง Wi-Fi เดียวกัน")
            elif path == "/api/list":
                self.handle_list()
            elif path == "/api/search":
                self.handle_search()
            elif path == "/api/thumb":
                self.handle_thumb()
            elif path == "/api/pdfinfo":
                self.handle_pdf_info()
            elif path == "/api/pdfpage":
                self.handle_pdf_page()
            elif path == "/api/text":
                self.handle_text()
            elif path.startswith("/files/"):
                self.handle_download(unquote(path[len("/files/"):]))
            elif path.startswith("/zip/"):
                self.handle_zip_download(path[len("/zip/"):])
            elif path == "/api/clips":
                self.reply_json({"items": load_clips()})
            else:
                self.reply(404, "not found")
        except ConnectionError:
            pass  # the phone went away

    def do_POST(self):
        if not self.guest:
            self.serve_post()
            return
        with tunnel.busy():
            self.serve_post()

    def serve_post(self):
        path = urlsplit(self.path).path
        try:
            if self.sharing_paused():
                if path in ("/upload", "/api/upload/piece"):
                    self.refuse_upload(503, "ปิดการแชร์อยู่ เปิดได้จากไอคอนที่คอม")
                else:
                    self.paused_reply(path)
            elif path == "/login":
                self.handle_login()
            elif path == "/upload":
                self.handle_upload()
            elif path == "/api/upload/piece":
                self.handle_upload_piece()
            elif not self.is_authorized():
                self.reply(401, "unauthorized")
            elif self.guest_forbidden(path):
                self.reply(403, "ใช้ได้เฉพาะในวง Wi-Fi เดียวกัน")
            elif path == "/capture":
                self.handle_capture()
            elif path == "/api/zip":
                self.handle_zip_request()
            elif path == "/api/delete":
                self.handle_delete()
            elif path == "/api/rename":
                self.handle_rename()
            elif path == "/api/mkdir":
                self.handle_mkdir()
            elif path == "/api/upload/start":
                self.handle_upload_start()
            elif path == "/api/upload/finish":
                self.handle_upload_finish()
            elif path == "/api/upload/cancel":
                self.handle_upload_cancel()
            elif path == "/api/clips":
                self.handle_clip_send()
            elif path == "/api/clips/pull":
                self.handle_clip_pull()
            elif path == "/api/clips/clear":
                clear_clips()
                self.reply_json({"items": []})
            elif path == "/api/clips/delete":
                request = self.read_json()
                if request is not None:
                    self.reply_json({"items": delete_clip(str(request.get("id", "")))})
            else:
                self.reply(404, "not found")
        except ConnectionError:
            pass

    # ---- login and screen

    def handle_login(self):
        ip = self.client_address[0]
        body = self.read_body(1024)
        if body is None:
            self.reply(400, "bad request")
            return
        form = parse_qs(body.decode("utf-8", "replace"))
        pin = form.get("pin", [""])[0].strip()
        refresh_config()
        if self.guest:
            self.handle_guest_login(pin)
            return
        with fail_lock:
            count, locked_until = failures.get(ip, (0, 0))
            locked = time.monotonic() < locked_until
            correct = not locked and hmac.compare_digest(pin.encode(), str(self.config["pin"]).encode())
            if correct:
                failures.pop(ip, None)
            elif not locked:
                count += 1
                if count >= MAX_FAILS:
                    failures[ip] = (0, time.monotonic() + LOCK_SECONDS)
                    log.warning("login locked for %s", ip)
                else:
                    failures[ip] = (count, 0)
        if locked:
            self.login_page(429, "ใส่ผิดหลายครั้ง รอ 5 นาที")
        elif correct:
            cookie = f"{COOKIE_NAME}={self.session_token()}; Max-Age=2592000; Path=/; HttpOnly; SameSite=Strict"
            self.reply(303, headers={"Location": "/", "Set-Cookie": cookie})
        else:
            self.login_page(401, "PIN ไม่ถูกต้อง")

    def handle_guest_login(self, pin):
        # Every guest shares one counter: through the tunnel all of them come from loopback,
        # and a per-address limit is useless against many addresses anyway.
        expected = tunnel.pin
        with fail_lock:
            locked = time.monotonic() < guest_fails[1]
            correct = bool(expected) and not locked and hmac.compare_digest(pin.encode(), expected.encode())
            if not correct and not locked:
                guest_fails[0] += 1
                if guest_fails[0] >= GUEST_MAX_FAILS:
                    guest_fails[:] = [0, time.monotonic() + GUEST_LOCK_SECONDS]
                    log.warning("guest login locked (too many wrong PINs)")
        if locked:
            self.login_page(429, "ใส่ผิดหลายครั้ง รอ 10 นาที")
        elif correct:
            log.info("guest login from %s", self.client_ip())
            cookie = (f"{COOKIE_NAME}={self.session_token()}; Max-Age=86400; Path=/; "
                      "HttpOnly; Secure; SameSite=Lax")
            self.reply(303, headers={"Location": "/", "Set-Cookie": cookie})
        else:
            log.info("wrong guest PIN from %s", self.client_ip())
            self.login_page(401, "PIN ไม่ถูกต้อง")

    def handle_capture(self):
        try:
            data = capture_png()
        except Exception:
            log.exception("capture failed")
            self.reply(503, "บันทึกจอไม่ได้ (จอคอมอาจ lock หรือมีหน้าต่าง UAC เปิดอยู่)")
            return
        self.reply(200, data, "image/png")

    # ---- text / clipboard

    def handle_clip_send(self):
        body = self.read_body(MAX_JSON_BODY)
        try:
            text = json.loads(body or b"")["text"]
            if not isinstance(text, str) or not text.strip():
                raise ValueError
        except (ValueError, KeyError, TypeError):
            self.reply_json({"error": "ไม่มีข้อความ"}, 400)
            return
        clip = add_clip(text, "phone")
        try:
            set_clipboard_text(clip["text"])
            copied = True
        except OSError:
            log.warning("cannot set clipboard", exc_info=True)
            copied = False
        notify(("Copy แล้ว กด Ctrl+V วางได้เลย\n" if copied else "") + clip["text"], "ข้อความจากโทรศัพท์")
        log.info("text from %s (%d chars)", self.client_ip(), len(clip["text"]))
        self.reply_json({"item": clip, "copied": copied})

    def handle_clip_pull(self):
        try:
            text = get_clipboard_text()
        except OSError:
            self.reply_json({"error": "คลิปบอร์ดคอมไม่ว่าง ลองใหม่อีกครั้ง"}, 503)
            return
        if not text or not text.strip():
            self.reply_json({"error": "คอมยังไม่ได้ copy ข้อความไว้ (copy ที่คอมก่อน แล้วกดใหม่)"}, 404)
            return
        self.reply_json({"item": add_clip(text, "pc")})

    # ---- browsing

    def handle_list(self):
        rel = self.query().get("path", "")
        folder = resolve_rel(self.share_dir, rel, "dir")
        if folder is None:
            self.reply_json({"error": "ไม่พบโฟลเดอร์นี้"}, 404)
            return
        try:
            items = list_dir(folder)
        except OSError:
            log.exception("cannot list %s", folder)
            self.reply_json({"error": "เปิดโฟลเดอร์ไม่ได้"}, 503)
            return
        self.reply_json({"path": join_rel(*split_rel(rel)), "items": items})

    def handle_search(self):
        needle = self.query().get("q", "").strip().casefold()
        results, truncated = [], False
        if needle:
            deadline = time.monotonic() + SEARCH_SECONDS
            for entry, rel in walk(self.share_dir):
                if time.monotonic() > deadline:
                    truncated = True
                    break
                if needle not in entry.name.casefold():
                    continue
                try:
                    item = describe(entry)
                except OSError:
                    continue
                item["dir"] = "/".join(rel)
                results.append(item)
                if len(results) >= SEARCH_LIMIT:
                    truncated = True
                    break
        self.reply_json({"items": results, "truncated": truncated})

    def handle_thumb(self):
        path = resolve_rel(self.share_dir, self.query().get("path", ""), "file")
        if path is None or extension(path.name) not in THUMB_EXT:
            self.reply(404, "not found")
            return
        data = cached_thumb(path)
        if not data:
            self.reply(415, "no thumbnail")
            return
        self.reply(200, data, "image/jpeg", cache="private, max-age=604800")

    def handle_pdf_info(self):
        path = resolve_rel(self.share_dir, self.query().get("path", ""), "file")
        if path is None or extension(path.name) != "pdf":
            self.reply_json({"error": "ไม่พบไฟล์"}, 404)
            return
        try:
            pages = pdf_page_count(path)
        except Exception:
            log.info("cannot open pdf %s", path, exc_info=True)
            self.reply_json({"error": "เปิด PDF นี้ไม่ได้ (อาจมีรหัสผ่านหรือไฟล์เสีย)"}, 415)
            return
        self.reply_json({"pages": pages})

    def handle_pdf_page(self):
        query = self.query()
        path = resolve_rel(self.share_dir, query.get("path", ""), "file")
        try:
            page_no = int(query.get("page", "0"))
            width = max(200, min(2400, int(query.get("w", "1200"))))
        except ValueError:
            path = None
        if path is None or extension(path.name) != "pdf":
            self.reply(404, "not found")
            return
        try:
            _, image = render_pdf_page(path, page_no, width)
            data = jpeg_bytes(image, 85)
        except Exception:
            log.info("cannot render pdf %s page %s", path, page_no, exc_info=True)
            self.reply(415, "cannot render")
            return
        self.reply(200, data, "image/jpeg", cache="private, max-age=604800")

    def handle_text(self):
        path = resolve_rel(self.share_dir, self.query().get("path", ""), "file")
        if path is None or preview_of(path.name) != "text":
            self.reply_json({"error": "ไม่พบไฟล์"}, 404)
            return
        try:
            text, encoding, truncated = read_text(path)
        except OSError:
            self.reply_json({"error": "อ่านไฟล์ไม่ได้ (อาจถูกเปิดค้างในโปรแกรมอื่น)"}, 503)
            return
        self.reply_json({"text": text, "encoding": encoding, "truncated": truncated})

    # ---- downloads

    def handle_download(self, rel):
        path = resolve_rel(self.share_dir, rel, "file")
        if path is None:
            self.reply(404, "not found")
            return
        try:
            source = path.open("rb")
        except OSError:
            self.reply(409, "เปิดไฟล์ไม่ได้ (อาจถูกเปิดค้างในโปรแกรมอื่น)")
            return
        query = self.query()
        with source:
            size = os.fstat(source.fileno()).st_size
            ext = extension(path.name)
            headers = {"Accept-Ranges": "bytes"}
            if query.get("inline") == "1" and ext in INLINE_TYPES:
                content_type = INLINE_TYPES[ext]
                headers["Content-Disposition"] = disposition(path.name, "inline")
                headers["Content-Security-Policy"] = "sandbox"
                cache = "private, max-age=3600" if "v" in query else "no-store"
            else:
                content_type = "application/octet-stream"
                headers["Content-Disposition"] = disposition(path.name)
                cache = "no-store"
            status, start, end = 200, 0, size - 1
            wanted = parse_range(self.headers.get("Range"), size)
            if wanted is False:
                self.reply(416, "", headers={"Content-Range": f"bytes */{size}"})
                return
            if wanted:
                status, (start, end) = 206, wanted
                headers["Content-Range"] = f"bytes {start}-{end}/{size}"
            left = end - start + 1
            self.start(status, content_type, left, headers, cache)
            source.seek(start)
            try:
                while left > 0:
                    chunk = source.read(min(left, CHUNK_SIZE))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    left -= len(chunk)
            except OSError:
                pass  # phone stopped reading, normal for video seeking

    def handle_zip_request(self):
        body = self.read_body(MAX_JSON_BODY)
        try:
            request = json.loads(body or b"")
            base_rel = str(request.get("dir", ""))
            names = request["names"]
            if not isinstance(names, list) or not 1 <= len(names) <= 10000:
                raise ValueError
        except (ValueError, KeyError, TypeError, AttributeError):
            self.reply_json({"error": "คำขอไม่ถูกต้อง"}, 400)
            return
        base = resolve_rel(self.share_dir, base_rel, "dir")
        items = []
        for name in names:
            path = None
            # A name may be a path below base (search results come from many folders).
            if base is not None and isinstance(name, str) and split_rel(name):
                path = resolve_rel(self.share_dir, join_rel(base_rel, name))
            if path is None:
                self.reply_json({"error": f"ไม่พบ {name}"}, 404)
                return
            items.append((join_rel(*split_rel(name)), path))
        stamp = time.strftime("%Y%m%d_%H%M%S")
        if len(items) == 1:
            single = Path(items[0][0])
            filename = f"{single.stem if items[0][1].is_file() else single.name}.zip"
        else:
            folder_name = base.name if base != self.share_dir else "Netdoi Share"
            filename = f"{folder_name}_{len(items)}files_{stamp}.zip"
        token = secrets.token_urlsafe(18)
        now = time.monotonic()
        with zip_lock:
            for old in [t for t, job in zip_jobs.items() if job[0] < now]:
                del zip_jobs[old]
            zip_jobs[token] = (now + ZIP_TOKEN_SECONDS, items, filename)
        self.reply_json({"url": f"/zip/{token}", "filename": filename})

    # ---- delete / rename / new folder

    def read_json(self):
        """Parsed JSON object from the request body, or None after replying 400."""
        try:
            data = json.loads(self.read_body(MAX_JSON_BODY) or b"")
            if isinstance(data, dict):
                return data
        except ValueError:
            pass
        self.reply_json({"error": "คำขอไม่ถูกต้อง"}, 400)
        return None

    def resolve_item(self, base_rel, name):
        """An existing file/folder below share_dir (never share_dir itself), or None."""
        if not isinstance(base_rel, str) or not isinstance(name, str) or not split_rel(name):
            return None
        path = resolve_rel(self.share_dir, join_rel(base_rel, name))
        if path is None or path == self.share_dir:
            return None
        return path

    def handle_delete(self):
        request = self.read_json()
        if request is None:
            return
        base_rel = request.get("dir", "")
        names = request.get("names")
        if not isinstance(names, list) or not 1 <= len(names) <= 10000:
            self.reply_json({"error": "คำขอไม่ถูกต้อง"}, 400)
            return
        deleted, failed = [], []
        for name in names:
            path = self.resolve_item(base_rel, name)
            if path is None:
                failed.append(str(name))
                continue
            try:
                send_to_recycle_bin(path)
                deleted.append(name)
            except OSError:
                log.warning("cannot recycle %s", path, exc_info=True)
                failed.append(name)
        log.info("recycled %d item(s) from %r by %s%s", len(deleted), base_rel, self.client_ip(),
                 f", failed {failed!r}" if failed else "")
        self.reply_json({"deleted": deleted, "failed": failed}, 200 if deleted or not failed else 409)

    def handle_rename(self):
        request = self.read_json()
        if request is None:
            return
        base_rel = request.get("dir", "")
        source = self.resolve_item(base_rel, request.get("name"))
        new = new_name_or_none(request.get("new"))
        if source is None:
            self.reply_json({"error": "ไม่พบไฟล์นี้แล้ว"}, 404)
            return
        if new is None:
            self.reply_json({"error": "ชื่อนี้ใช้ไม่ได้"}, 400)
            return
        target = source.parent / new
        same_file = new.lower() == source.name.lower()  # case-only rename on Windows
        if new == source.name:
            self.reply_json({"name": new})
            return
        if not same_file and os.path.lexists(target):
            self.reply_json({"error": f"มี \"{new}\" อยู่แล้ว"}, 409)
            return
        try:
            os.rename(source, target)
        except FileExistsError:
            self.reply_json({"error": f"มี \"{new}\" อยู่แล้ว"}, 409)
            return
        except OSError:
            log.warning("cannot rename %s", source, exc_info=True)
            self.reply_json({"error": "เปลี่ยนชื่อไม่ได้ (ไฟล์อาจเปิดค้างอยู่ในคอม)"}, 409)
            return
        log.info("renamed %r -> %r by %s", str(source.relative_to(self.share_dir)), new, self.client_ip())
        self.reply_json({"name": new})

    def handle_mkdir(self):
        request = self.read_json()
        if request is None:
            return
        base_rel = request.get("dir", "")
        folder = resolve_rel(self.share_dir, base_rel if isinstance(base_rel, str) else "\0", "dir")
        name = new_name_or_none(request.get("name"))
        if folder is None:
            self.reply_json({"error": "ไม่พบโฟลเดอร์ปลายทาง"}, 404)
            return
        if name is None:
            self.reply_json({"error": "ชื่อนี้ใช้ไม่ได้"}, 400)
            return
        try:
            (folder / name).mkdir()
        except FileExistsError:
            self.reply_json({"error": f"มี \"{name}\" อยู่แล้ว"}, 409)
            return
        except OSError:
            log.warning("cannot create folder %r in %s", name, folder, exc_info=True)
            self.reply_json({"error": "สร้างโฟลเดอร์ไม่ได้"}, 500)
            return
        log.info("created folder %r by %s", join_rel(base_rel, name), self.client_ip())
        self.reply_json({"name": name})

    def handle_zip_download(self, token):
        with zip_lock:
            job = zip_jobs.get(token)
        if job is None or job[0] < time.monotonic():
            self.reply(410, "ลิงก์หมดอายุ กดโหลดใหม่อีกครั้ง")
            return
        _, items, filename = job
        self.start(200, "application/zip", None, {"Content-Disposition": disposition(filename)})
        added = skipped = 0
        try:
            with zipfile.ZipFile(self.wfile, "w", zipfile.ZIP_STORED, allowZip64=True) as archive:
                for arcname, path in items:
                    if path.is_dir():
                        archive.mkdir(arcname)
                        for entry, rel in walk(path):
                            name = "/".join((arcname, *rel, entry.name))
                            if entry.is_dir(follow_symlinks=False):
                                archive.mkdir(name)
                            elif self.add_to_zip(archive, entry.path, name):
                                added += 1
                            else:
                                skipped += 1
                    elif self.add_to_zip(archive, path, arcname):
                        added += 1
                    else:
                        skipped += 1
        except OSError:
            log.info("zip download interrupted: %s", filename)
            return
        log.info("zip %s sent to %s (%d files, %d skipped)", filename, self.client_ip(), added, skipped)

    @staticmethod
    def add_to_zip(archive, path, arcname):
        try:
            archive.write(path, arcname)
            return True
        except PermissionError:
            log.warning("skipped locked file %s", path)
            return False

    # ---- upload

    def refuse_upload(self, status, message):
        self.reply(status, message)
        self.drain_body()

    def drain_body(self):
        # Drain a limited part of the body so the browser can read the reply.
        try:
            left = min(int(self.headers.get("Content-Length", "0")), 32 * CHUNK_SIZE)
            self.connection.settimeout(5)
            while left > 0:
                chunk = self.rfile.read1(min(left, CHUNK_SIZE))
                if not chunk:
                    break
                left -= len(chunk)
        except (OSError, ValueError):
            pass

    def handle_upload(self):
        if not self.is_authorized():
            self.refuse_upload(401, "unauthorized")
            return
        try:
            length = int(self.headers.get("Content-Length", ""))
        except ValueError:
            length = -1
        query = self.query()
        name = safe_name(query.get("name", ""))
        folder = resolve_rel(self.share_dir, query.get("dir", ""), "dir")
        if length < 0 or name is None:
            self.refuse_upload(400, "ชื่อไฟล์หรือข้อมูลไม่ถูกต้อง")
            return
        if folder is None:
            self.refuse_upload(404, "ไม่พบโฟลเดอร์ปลายทาง")
            return
        part = folder / f"{PART_PREFIX}{secrets.token_hex(8)}{PART_SUFFIX}"
        try:
            if length > shutil.disk_usage(folder).free:
                self.refuse_upload(507, "พื้นที่ในคอมไม่พอ")
                return
            with part.open("xb") as out:
                left = length
                while left > 0:
                    chunk = self.rfile.read(min(left, CHUNK_SIZE))
                    if not chunk:
                        raise ConnectionError("client disconnected")
                    out.write(chunk)
                    left -= len(chunk)
            saved = move_without_overwrite(part, folder, name)
        except ConnectionError:
            log.info("upload cancelled: %r", name)
            return
        except OSError:
            log.exception("upload failed: %r", name)
            try:
                self.reply(500, "บันทึกไฟล์ในคอมไม่สำเร็จ")
            except OSError:
                pass  # the client is gone
            return
        finally:
            try:
                part.unlink(missing_ok=True)
            except OSError:
                log.warning("cannot remove %s", part)
        self.received(saved, length)
        self.reply(200, saved.name)

    def received(self, saved, length):
        log.info("received %r (%d bytes) from %s", str(saved.relative_to(self.share_dir)), length,
                 self.client_ip())
        if self.guest:
            tunnel.count_received()

    # ---- resumable upload (big files): start -> piece... -> finish

    def upload_session(self, upload_id):
        with uploads_lock:
            expire_uploads()
            return uploads.get(upload_id)

    def handle_upload_start(self):
        request = self.read_json()
        if request is None:
            return
        name = safe_name(str(request.get("name", "")))
        folder = resolve_rel(self.share_dir, str(request.get("dir", "")), "dir")
        size = request.get("size")
        key = str(request.get("key", ""))[:600]
        if name is None or not isinstance(size, int) or isinstance(size, bool) or size < 0:
            self.reply_json({"error": "ชื่อไฟล์หรือข้อมูลไม่ถูกต้อง"}, 400)
            return
        if folder is None:
            self.reply_json({"error": "ไม่พบโฟลเดอร์ปลายทาง"}, 404)
            return
        with uploads_lock:
            expire_uploads()
            # Same file again (page reloaded, connection dropped): carry on where it stopped.
            for upload_id, session in uploads.items():
                if key and (session["key"], session["folder"], session["name"], session["size"]) == (key, folder, name, size):
                    try:
                        received = session["part"].stat().st_size
                    except OSError:
                        break
                    session["touched"] = time.monotonic()
                    self.reply_json({"id": upload_id, "received": received})
                    return
            try:
                if size > shutil.disk_usage(folder).free:
                    self.reply_json({"error": "พื้นที่ในคอมไม่พอ"}, 507)
                    return
                upload_id = secrets.token_hex(16)
                part = folder / f"{PART_PREFIX}{upload_id}{PART_SUFFIX}"
                part.open("xb").close()
            except OSError:
                log.exception("cannot start upload %r", name)
                self.reply_json({"error": "บันทึกไฟล์ในคอมไม่สำเร็จ"}, 500)
                return
            uploads[upload_id] = {"key": key, "folder": folder, "name": name, "size": size, "part": part,
                                  "touched": time.monotonic(), "lock": threading.Lock()}
        self.reply_json({"id": upload_id, "received": 0})

    def refuse_piece(self, status, data):
        self.reply_json(data, status)
        self.drain_body()

    def handle_upload_piece(self):
        if not self.is_authorized():
            self.refuse_upload(401, "unauthorized")
            return
        query = self.query()
        session = self.upload_session(query.get("id", ""))
        try:
            offset = int(query.get("offset", ""))
            length = int(self.headers.get("Content-Length", ""))
        except ValueError:
            offset = length = -1
        if session is None:
            self.refuse_piece(404, {"error": "การส่งนี้หมดอายุแล้ว"})
            return
        if offset < 0 or not 0 < length <= UPLOAD_PIECE_MAX or offset + length > session["size"]:
            self.refuse_piece(400, {"error": "ข้อมูลไม่ถูกต้อง"})
            return
        if not session["lock"].acquire(timeout=30):
            self.refuse_piece(409, {"error": "กำลังส่งท่อนอื่นอยู่", "received": offset})
            return
        try:
            part = session["part"]
            received = part.stat().st_size
            if offset != received:
                self.refuse_piece(409, {"error": "ตำแหน่งไม่ตรง", "received": received})
                return
            with part.open("r+b") as out:
                out.seek(offset)
                left = length
                while left > 0:
                    chunk = self.rfile.read(min(left, CHUNK_SIZE))
                    if not chunk:
                        raise ConnectionError("client disconnected")
                    out.write(chunk)  # a cut-off piece keeps what arrived; the page resumes from there
                    left -= len(chunk)
            session["touched"] = time.monotonic()
        except ConnectionError:
            return
        except OSError:
            log.exception("upload piece failed: %r", session["name"])
            self.reply_json({"error": "บันทึกไฟล์ในคอมไม่สำเร็จ"}, 500)
            return
        finally:
            session["lock"].release()
        self.reply_json({"received": offset + length})

    def handle_upload_finish(self):
        request = self.read_json()
        if request is None:
            return
        upload_id = str(request.get("id", ""))
        session = self.upload_session(upload_id)
        if session is None:
            self.reply_json({"error": "การส่งนี้หมดอายุแล้ว"}, 404)
            return
        with session["lock"]:
            try:
                received = session["part"].stat().st_size
                if received != session["size"]:
                    self.reply_json({"error": "ไฟล์ยังมาไม่ครบ", "received": received}, 409)
                    return
                saved = move_without_overwrite(session["part"], session["folder"], session["name"])
            except OSError:
                log.exception("cannot finish upload %r", session["name"])
                self.reply_json({"error": "บันทึกไฟล์ในคอมไม่สำเร็จ"}, 500)
                return
            with uploads_lock:
                uploads.pop(upload_id, None)
        self.received(saved, session["size"])
        self.reply_json({"name": saved.name})

    def handle_upload_cancel(self):
        request = self.read_json()
        if request is None:
            return
        with uploads_lock:
            session = uploads.pop(str(request.get("id", "")), None)
        if session:
            with session["lock"]:
                session["part"].unlink(missing_ok=True)
            log.info("upload cancelled: %r", session["name"])
        self.reply_json({"ok": True})


class Server(ThreadingHTTPServer):
    daemon_threads = True
    guest = False  # True for the listener that cloudflared forwards to
    # On Windows address reuse would let a second instance bind the same port.
    allow_reuse_address = False

    def handle_error(self, request, client_address):
        # pythonw has no stderr, so unexpected handler errors go to the log file.
        log.exception("error while handling a request from %s", client_address[0])


def find_cloudflared():
    found = shutil.which("cloudflared")
    if found:
        return found
    for path in CLOUDFLARED_PATHS:
        if path.is_file():
            return str(path)
    # winget may install it under its own package folder, and pythonw started before the
    # install still has the old PATH.
    packages = Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft" / "WinGet" / "Packages"
    for path in sorted(packages.glob("Cloudflare.cloudflared*/**/cloudflared*.exe")):
        return str(path)
    return None


def dns_answers(server_ip, host):
    """One raw DNS A query over UDP. True = has an address, False = not (yet), None = no reply.

    Asking Cloudflare's own nameservers directly leaves no "not found" answer in any cache
    (Windows, router, ISP), which a lookup through the normal resolver would.
    """
    tid = secrets.randbits(16)
    packet = struct.pack(">HHHHHH", tid, 0x0000, 1, 0, 0, 0)  # no recursion wanted
    packet += b"".join(bytes([len(p)]) + p.encode("ascii") for p in host.split(".")) + b"\0"
    packet += struct.pack(">HH", 1, 1)
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.settimeout(2)
        try:
            sock.sendto(packet, (server_ip, 53))
            data = sock.recv(1500)
        except OSError:
            return None
    if len(data) < 12 or struct.unpack(">H", data[:2])[0] != tid:
        return None
    rcode = data[3] & 15
    if rcode not in (0, 3):  # refused / server failure: this server will not tell us
        return None
    return rcode == 0 and struct.unpack(">H", data[6:8])[0] > 0


def wait_for_dns(host, seconds):
    """Wait until a new trycloudflare.com host resolves at Cloudflare's nameservers.

    A phone that looks the name up a moment too early gets "not found" and keeps that
    answer for 60 s (the zone's negative TTL), so the link is shown only once it works.
    Returns True when ready, False when it gave up (the link is shown anyway).
    """
    deadline = time.monotonic() + seconds
    servers = []
    for name in TUNNEL_DNS_SERVERS:
        try:
            servers.append(socket.gethostbyname(name))
        except OSError:
            pass
    replies = 0
    while time.monotonic() < deadline:
        for ip in servers:
            answer = dns_answers(ip, host)
            if answer:
                return True
            replies += answer is not None
        if not replies and time.monotonic() > deadline - seconds + TUNNEL_DNS_BLIND_SECONDS:
            # Port 53 blocked or nobody answers: a short fixed wait is all we can do.
            log.info("cannot ask Cloudflare DNS directly, waited %s s", TUNNEL_DNS_BLIND_SECONDS)
            return False
        time.sleep(1)
    return False


class KillOnCloseJob:
    """Windows job object: processes put in it die when this app's process ends, even
    when pythonw is killed or crashes, so cloudflared never outlives the app."""

    def __init__(self):
        self.handle = None
        try:
            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            k32.CreateJobObjectW.restype = wintypes.HANDLE
            k32.CreateJobObjectW.argtypes = (ctypes.c_void_p, wintypes.LPCWSTR)
            k32.SetInformationJobObject.argtypes = (wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p,
                                                    wintypes.DWORD)
            k32.AssignProcessToJobObject.argtypes = (wintypes.HANDLE, wintypes.HANDLE)
            self.k32 = k32

            class Basic(ctypes.Structure):
                _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
                            ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                            ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                            ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD),
                            ("SchedulingClass", wintypes.DWORD)]

            class Extended(ctypes.Structure):
                _fields_ = [("BasicLimitInformation", Basic), ("IoInfo", ctypes.c_uint64 * 6),
                            ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t),
                            ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t)]

            handle = k32.CreateJobObjectW(None, None)
            if not handle:
                raise ctypes.WinError(ctypes.get_last_error())
            info = Extended()
            info.BasicLimitInformation.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            if not k32.SetInformationJobObject(handle, 9, ctypes.byref(info), ctypes.sizeof(info)):
                raise ctypes.WinError(ctypes.get_last_error())
            self.handle = handle  # kept open for the whole life of the app, never closed
        except Exception:
            log.warning("no job object: cloudflared may outlive a crash", exc_info=True)

    def add(self, proc):
        if not self.handle:
            return False
        if not self.k32.AssignProcessToJobObject(self.handle, int(proc._handle)):
            log.warning("cannot put pid %s in the job: %s", proc.pid, ctypes.WinError(ctypes.get_last_error()))
            return False
        return True


def show_error(text, title="Netdoi super Save", icon=0x30):
    """Message box on the PC, in its own thread so the caller never waits for the click."""
    MB_TOPMOST, MB_SETFOREGROUND = 0x40000, 0x10000
    threading.Thread(target=ctypes.windll.user32.MessageBoxW,
                     args=(None, text, title, icon | MB_TOPMOST | MB_SETFOREGROUND),
                     daemon=True).start()


def show_info(text, title="Netdoi super Save"):
    show_error(text, title, icon=0x40)


TUNNEL_HELP = {
    "missing": "ยังไม่ได้ติดตั้ง cloudflared ในเครื่องนี้\n\nแก้: ดับเบิลคลิก setup.bat ในโฟลเดอร์โปรแกรม\n"
               "(หรือเปิด cmd พิมพ์: winget install Cloudflare.cloudflared)\nแล้วกดเปิดใหม่",
    "port": "พอร์ตสำหรับคนนอกถูกโปรแกรมอื่นใช้อยู่\n\nแก้: ปิดโปรแกรมนี้แล้วเปิดใหม่ "
            "หรือใส่ \"tunnel_port\": 8767 ใน config.json",
    "timeout": "ต่อ Cloudflare ไม่ได้ภายใน 45 วินาที\n\nสาเหตุที่เจอบ่อย:\n"
               "- เน็ตของคอมนี้ออกเน็ตไม่ได้ / ช้า\n- เน็ตองค์กรหรือ firewall บล็อก Cloudflare\n"
               "- โปรแกรม antivirus บล็อก cloudflared.exe\n\nลองกดเปิดใหม่อีกครั้ง",
    "exit": "cloudflared หยุดทำงาน\n\nสาเหตุที่เจอบ่อย:\n- เน็ตหลุด หรือ Cloudflare มีปัญหาชั่วคราว\n"
            "- เน็ตองค์กรหรือ firewall บล็อก Cloudflare\n\nลองกดเปิดใหม่อีกครั้ง",
}


class Tunnel:
    """Temporary Cloudflare quick tunnel (random trycloudflare.com URL) to a guest listener.

    Never saved in config.json: it is off after every restart.
    """

    def __init__(self):
        self.lock = threading.Lock()
        self.proc = None
        self.server = None
        self.pin = None
        self.url = None
        self.status = "off"  # off / starting / on / error
        self.error = ""
        self.note = ""
        self.last_seen = 0.0
        self.received = 0
        self.active = 0  # guest requests in progress
        self.exe, self.port, self.attempt = None, None, 0
        self.active_lock = threading.Lock()

    def touch(self):
        self.last_seen = time.monotonic()

    @contextlib.contextmanager
    def busy(self):
        """Marks a guest request in progress; the idle timer counts from when it ends."""
        with self.active_lock:
            self.active += 1
        self.touch()
        try:
            yield
        finally:
            with self.active_lock:
                self.active -= 1
            self.touch()

    def count_received(self):
        self.received += 1
        update_tray()

    @staticmethod
    def idle_minutes():
        try:
            return max(1, int(Handler.config.get("tunnel_idle_minutes") or DEFAULT_TUNNEL_IDLE_MINUTES))
        except (TypeError, ValueError):
            return DEFAULT_TUNNEL_IDLE_MINUTES

    def _idle_watch(self, proc):
        while self.proc is proc:
            time.sleep(20)
            if self.proc is proc and not self.active and time.monotonic() - self.last_seen > self.idle_minutes() * 60:
                minutes = self.idle_minutes()
                log.info("tunnel idle for %s min, closing", minutes)
                self.stop(f"ปิดเองแล้ว (ไม่มีคนใช้ {minutes} นาที)")
                return

    @property
    def link(self):
        """One-tap link for chat apps: logs the guest in without typing the PIN."""
        return f"{self.url}/k/{self.pin}" if self.status == "on" and self.url and self.pin else None

    @property
    def running(self):
        return self.status in ("starting", "on")

    def start(self, on_url=None):
        try:
            self._start(on_url)
        finally:
            update_tray()

    def _start(self, on_url):
        with self.lock:
            if self.running:
                return
            exe = find_cloudflared()
            if not exe:
                self._fail("ไม่พบ cloudflared (ดับเบิลคลิก setup.bat)", "missing")
                return
            port = int(Handler.config.get("tunnel_port") or DEFAULT_GUEST_PORT)
            try:
                server = Server(("127.0.0.1", port), Handler)
            except OSError:
                log.exception("cannot open guest port %s", port)
                self._fail(f"เปิดพอร์ต {port} ไม่ได้", "port")
                return
            server.guest = True
            threading.Thread(target=server.serve_forever, daemon=True).start()
            self.server = server
            self.pin = "".join(secrets.choice("0123456789") for _ in range(GUEST_PIN_DIGITS))
            self.url = None
            self.error = ""
            self.note = ""
            self.received = 0
            self.touch()
            with fail_lock:
                guest_fails[:] = [0, 0.0]
            self.exe, self.port, self.attempt = exe, port, 1
            self.status = "starting"
            log.info("tunnel starting (guest port %s)", port)
            self._launch(on_url)

    def _launch(self, on_url):
        """Run cloudflared (call with self.lock held)."""
        try:
            self.proc = subprocess.Popen(
                [self.exe, "tunnel", "--url", f"http://127.0.0.1:{self.port}", "--no-autoupdate"],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                creationflags=subprocess.CREATE_NO_WINDOW)
            cloudflared_job.add(self.proc)
        except OSError as e:
            log.exception("cannot run cloudflared")
            self.proc = None
            self._close_server()
            self._fail("เปิด cloudflared ไม่ได้", "exit", f"{self.exe}: {e}")
            return
        threading.Thread(target=self._watch, args=(self.proc, on_url), daemon=True).start()
        threading.Thread(target=self._idle_watch, args=(self.proc,), daemon=True).start()

    def _watch(self, proc, on_url):
        # cloudflared prints the URL (and every error) on stderr; read it until it exits.
        threading.Thread(target=self._start_timeout, args=(proc,), daemon=True).start()
        last_error = ""
        for raw in proc.stderr:
            line = raw.decode("utf-8", "replace").rstrip()
            if line:
                log.info("cloudflared: %s", line)
            if " ERR " in line or "failed" in line.lower():
                last_error = re.sub(r"^\S+Z\s+ERR\s+", "", line)[:300]
            match = TUNNEL_URL_RE.search(line)
            if match and self.proc is proc and not self.url:
                self.url = match.group(0)  # status stays "starting" until its DNS answers
                log.info("tunnel URL: %s (waiting for DNS)", self.url)
                update_tray()
                threading.Thread(target=self._wait_ready, args=(proc, self.url, on_url), daemon=True).start()
        code = proc.wait()
        retry = False
        with self.lock:
            if self.proc is proc:  # died by itself, not stopped from the tray
                log.warning("cloudflared exited (code %s)", code)
                if self.status != "on" and self.attempt < TUNNEL_ATTEMPTS:
                    retry = True
                    self.url = None
                else:
                    self.proc = None
                    self._close_server()
                    if self.status == "on":  # dropped later: menu line only, nobody just clicked
                        self._fail("tunnel หลุด กดเปิดใหม่", detail=last_error or f"exit code {code}")
                    else:
                        self._fail("เปิด tunnel ไม่ได้", "exit", last_error or f"exit code {code}")
        if retry:
            update_tray()
            time.sleep(3)
            with self.lock:
                if self.proc is proc:  # not stopped from the tray meanwhile
                    self.attempt += 1
                    log.info("retrying cloudflared (attempt %s)", self.attempt)
                    self._launch(on_url)
        update_tray()

    def _wait_ready(self, proc, url, on_url):
        started = time.monotonic()
        ready = wait_for_dns(urlsplit(url).hostname, TUNNEL_DNS_SECONDS)
        with self.lock:
            if self.proc is not proc or self.url != url:
                return  # stopped or dropped meanwhile
            self.status = "on"
            self.touch()
        log.info("tunnel up: %s (DNS %s after %.1f s)", url, "ready" if ready else "not confirmed",
                 time.monotonic() - started)
        update_tray()
        if on_url:
            try:
                on_url()
            except Exception:
                log.exception("tunnel callback failed")

    def _start_timeout(self, proc):
        time.sleep(TUNNEL_START_SECONDS)
        with self.lock:
            if self.proc is not proc or self.url:
                return
            self.proc = None
        log.warning("no tunnel URL after %s s", TUNNEL_START_SECONDS)
        proc.kill()
        with self.lock:
            self._close_server()
            self._fail("ต่อ Cloudflare ไม่ได้", "timeout")
        update_tray()

    def stop(self, note=""):
        with self.lock:
            proc, self.proc = self.proc, None
            if proc:
                proc.terminate()
                try:
                    proc.wait(5)
                except subprocess.TimeoutExpired:
                    proc.kill()
            self._close_server()
            if self.status != "off":
                log.info("tunnel stopped")
            self.status = "off"
            self.url = None
            self.error = ""
            self.note = note
        update_tray()

    def _close_server(self):
        server, self.server = self.server, None
        self.pin = None  # ends every guest session
        if server:
            server.shutdown()
            server.server_close()

    def _fail(self, message, help_key=None, detail=""):
        self.status = "error"
        self.error = message
        self.url = None
        log.warning("tunnel: %s %s", message, detail)
        if help_key:
            text = "เปิดให้คนนอกเข้าไม่ได้\n\n" + TUNNEL_HELP[help_key]
            if detail:
                text += f"\n\nรายละเอียด: {detail}"
            show_error(text + "\n\n(ดูทั้งหมดได้ใน tray > ดู log)", "เปิดให้คนนอกเข้าไม่ได้")

    def menu_text(self):
        if self.status == "starting" and self.url:
            return "คนนอก: ได้ลิงก์แล้ว รอให้ใช้ได้จริง (ไม่กี่วินาที)..."
        if self.status == "starting":
            return "คนนอก: กำลังเปิด tunnel..." +(f" (ลองครั้งที่ {self.attempt})" if self.attempt > 1 else "")
        if self.status == "on":
            parts = ["คนนอก: เปิดอยู่"]
            if self.received:
                parts.append(f"ได้รับ {self.received} ไฟล์")
            parts.append(self.note or f"ปิดเองถ้าไม่มีคนใช้ {self.idle_minutes()} นาที")
            return " · ".join(parts)
        if self.status == "error":
            return f"คนนอก: {self.error}"
        return f"คนนอก: {self.note}" if self.note else "คนนอก: ปิดอยู่"


tunnel = Tunnel()
cloudflared_job = KillOnCloseJob()


class UpdateError(Exception):
    pass


class Updater:
    """Release-channel updates for a git clone of the GitHub repo.

    Releases are annotated tags v<major>.<minor>.<patch> whose message is the release note.
    Pushing main alone reaches no machine. A machine moves to the newest tag (detached
    checkout); edits to tracked files are stashed, never lost. The dev machine
    (config.json "dev_machine": true) is never updated. A new version that does not
    compile or whose packages do not install is rolled back.
    """

    def __init__(self, app_dir, dev=None):
        self.app_dir = Path(app_dir)
        self.dev = dev  # None: read "dev_machine" from config.json
        self.lock = threading.Lock()
        self.version = ""
        self.latest = None  # newest release tag when it is newer than this machine
        self.notes = []  # (tag, release note) for every release newer than this machine
        self.edited = []  # tracked files changed on this machine
        self.unpushed = 0  # commits on this machine that are on no remote (someone's work)
        self.status = ""  # menu text after the version

    def is_dev(self):
        if self.dev is not None:
            return self.dev
        return bool(Handler.config and Handler.config.get("dev_machine"))

    def run_git(self, *args, timeout=120):
        exe = shutil.which("git") or next((str(p) for p in GIT_PATHS if p.is_file()), None)
        if not exe:
            raise UpdateError("ไม่พบ git ในเครื่องนี้")
        if not (self.app_dir / ".git").exists():
            raise UpdateError("โฟลเดอร์โปรแกรมไม่ใช่ git clone")
        try:
            return subprocess.run([exe, *args], cwd=self.app_dir, capture_output=True, timeout=timeout,
                                  creationflags=subprocess.CREATE_NO_WINDOW)
        except (OSError, subprocess.TimeoutExpired) as e:
            raise UpdateError(f"git {args[0]}: {e}") from e

    def git(self, *args, timeout=120):
        done = self.run_git(*args, timeout=timeout)
        out = done.stdout.decode("utf-8", "replace").strip()
        if done.returncode:
            err = done.stderr.decode("utf-8", "replace").strip()
            log.warning("git %s failed: %s", " ".join(args), err)
            raise UpdateError(f"git {args[0]}: {err.splitlines()[-1] if err else done.returncode}")
        return out

    def describe(self):
        return self.git("describe", "--tags", "--always", timeout=15)

    def check(self):
        """Fetch releases and work out what is new. Returns True when an update can be applied."""
        with self.lock:
            self.latest, self.notes = None, []
            self.status = "กำลังเช็คเวอร์ชันใหม่..."
            update_tray()
            try:
                if self.is_dev():
                    self.version = self.describe()
                    self.status = "เครื่องพัฒนา (ไม่ใช้ปุ่มอัปเดต)"
                    return False
                self.git("fetch", "--quiet", "--tags", "--force", UPDATE_REMOTE)
                self.version = self.describe()  # after the fetch, so a new tag on HEAD shows
                self.unpushed = int(self.git("rev-list", "--count", "HEAD", "--not", "--remotes"))
                if self.unpushed:
                    # Work done on this machine (another dev PC): never move it away from that work.
                    self.status = f"เครื่องนี้มีงาน {self.unpushed} commit ที่ยังไม่ push (ไม่อัปเดตให้)"
                    return False
                tags = self.git("tag", "-l", "v*", "--sort=-v:refname").split()
                if not tags:
                    self.status = "ยังไม่มีเวอร์ชันที่ปล่อย"
                    return False
                newest = tags[0]
                # Never move a machine that already has this release (or something newer).
                if self.run_git("merge-base", "--is-ancestor", newest, "HEAD").returncode == 0:
                    self.status = "ล่าสุดแล้ว"
                    return False
                newer = set(self.git("tag", "-l", "v*", "--no-merged", "HEAD").split())
                self.notes = [(tag, self.git("tag", "-l", tag, "--format=%(contents)").strip())
                              for tag in tags if tag in newer]
                dirty = self.git("status", "--porcelain", "--untracked-files=no")
                # "XY path" lines; the output is stripped, so the first line may have lost a space.
                self.edited = [line.strip().split(" ", 1)[-1].strip() for line in dirty.splitlines() if line.strip()]
                self.latest = newest
                self.status = f"มีเวอร์ชันใหม่ {newest}"
                return True
            except UpdateError as e:
                self.status = f"เช็คเวอร์ชันไม่ได้: {e}"
                return False
            finally:
                update_tray()

    def apply(self, python_exe=None):
        """Move to the newest release; undo it if the result would not start."""
        with self.lock:
            target = self.latest
            self.status = f"กำลังอัปเดตเป็น {target}..."
            update_tray()
            requirements = self.app_dir / "requirements.txt"
            try:
                if not target:
                    raise UpdateError("ไม่มีเวอร์ชันใหม่")
                old = self.git("rev-parse", "HEAD")
                old_requirements = requirements.read_bytes() if requirements.exists() else b""
                if self.edited:
                    # The program owns its tracked files; keep this machine's edits aside, recoverable.
                    self.git("-c", "user.name=Netdoi super Save", "-c", "user.email=netdoi@localhost",
                             "stash", "push", "-m", "netdoi auto-stash before " + target)
                    log.info("stashed local edits before update: %s", ", ".join(self.edited))
                    self.edited = []
                self.git("checkout", "--quiet", "--force", "--detach", target)
            except (UpdateError, OSError) as e:
                self.status = f"อัปเดตไม่สำเร็จ: {e}"
                update_tray()
                raise UpdateError(self.status) from e
            try:
                script = self.app_dir / "netdoi_super_save.pyw"
                compile(script.read_text(encoding="utf-8"), str(script), "exec")
                if requirements.exists() and requirements.read_bytes() != old_requirements:
                    self.install_requirements(python_exe)
            except Exception as e:
                log.exception("update to %s failed, rolling back to %s", target, old[:7])
                self.git("checkout", "--quiet", "--force", "--detach", old)
                self.status = f"อัปเดตไม่สำเร็จ ใช้ตัวเดิมต่อ ({type(e).__name__})"
                update_tray()
                raise UpdateError(self.status) from e
            self.version = self.describe()
            self.latest, self.notes = None, []
            self.status = "อัปเดตแล้ว กำลังเริ่มใหม่..."
            log.info("updated %s -> %s", old[:7], self.version)
            update_tray()

    def install_requirements(self, python_exe=None):
        python = python_exe or str(Path(sys.executable).with_name("python.exe"))
        done = subprocess.run([python, "-m", "pip", "install", "--disable-pip-version-check", "-r",
                               str(self.app_dir / "requirements.txt")],
                              capture_output=True, timeout=900, creationflags=subprocess.CREATE_NO_WINDOW)
        if done.returncode:
            log.warning("pip failed: %s", done.stderr.decode("utf-8", "replace")[-2000:])
            raise UpdateError("pip install failed")

    def menu_text(self):
        return f"เวอร์ชัน {self.version or '?'}" + (f" · {self.status}" if self.status else "")

    def button_text(self):
        return f"อัปเดตเป็น {self.latest}" if self.latest else "อัปเดตโปรแกรม (เช็คจาก GitHub)"


updater = Updater(APP_DIR)
main_server = None  # the LAN listener, so a restart can close it first


def restart_app(updated=False):
    """Start a fresh copy of this script and quit this one (after an update)."""
    tunnel.stop()
    if main_server:
        # Free the port before the new copy binds it (address reuse is off on purpose).
        main_server.shutdown()
        main_server.server_close()
    exe = Path(sys.executable)
    if exe.with_name("pythonw.exe").exists():
        exe = exe.with_name("pythonw.exe")
    args = [str(exe), str(Path(__file__).resolve())] + (["--updated"] if updated else [])
    subprocess.Popen(args, cwd=APP_DIR, close_fds=True,
                     creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP)
    log.info("restarting after update")
    if tray:
        tray.stop()


def ask_yes_no(text, title="Netdoi super Save"):
    MB_YESNO, MB_ICONQUESTION, MB_TOPMOST, MB_SETFOREGROUND, IDYES = 0x4, 0x20, 0x40000, 0x10000, 6
    flags = MB_YESNO | MB_ICONQUESTION | MB_TOPMOST | MB_SETFOREGROUND
    return ctypes.windll.user32.MessageBoxW(None, text, title, flags) == IDYES


def tray_image():
    try:
        # Upper part of the logo is the mountain mark; the text is unreadable at tray size.
        logo = Image.open(LOGO_PATH).convert("L")
        top = logo.crop((0, 0, logo.width, int(logo.height * 0.52)))
        mark = top.crop(top.point(lambda v: 255 if v < 128 else 0).getbbox())
        side = int(max(mark.size) * 1.08)
        square = Image.new("L", (side, side), 255)
        square.paste(mark, ((side - mark.width) // 2, (side - mark.height) // 2))
        return square.resize((64, 64), Image.LANCZOS).convert("RGBA")
    except Exception:
        log.exception("cannot load logo, using default icon")
    image = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle((4, 8, 60, 46), radius=6, fill=(37, 99, 235), outline=(255, 255, 255), width=3)
    draw.rectangle((26, 46, 38, 54), fill=(255, 255, 255))
    draw.rectangle((16, 54, 48, 58), fill=(255, 255, 255))
    return image


tray_images = {}


def paused_image(image):
    """Grey version of the tray icon with a red pause badge."""
    grey = ImageOps.grayscale(image.convert("RGB")).convert("RGBA")
    grey = Image.blend(Image.new("RGBA", grey.size, (255, 255, 255, 255)), grey, 0.45)
    draw = ImageDraw.Draw(grey)
    draw.ellipse((30, 30, 63, 63), fill=(220, 38, 38, 255), outline=(255, 255, 255, 255), width=2)
    draw.rectangle((40, 39, 44, 54), fill=(255, 255, 255, 255))
    draw.rectangle((49, 39, 53, 54), fill=(255, 255, 255, 255))
    return grey


def tray_title():
    return "Netdoi super Save (หยุดแชร์อยู่)" if is_paused() else "Netdoi super Save (กำลังแชร์)"


def update_tray():
    if tray is None or not tray_images:
        return
    try:
        image = tray_images["paused" if is_paused() else "on"]
        if tray.icon is not image:  # re-setting the same icon can fail on Windows (WinError 1402)
            tray.icon = image
        tray.title = tray_title()
        tray.update_menu()
    except Exception:
        log.info("cannot update tray", exc_info=True)


def main():
    global tray
    setup_logging()
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)  # capture at physical resolution
        if not CONFIG_PATH.exists():
            load_config()  # first run: create config.json with a new PIN and secret
        refresh_config()
        config = Handler.config
        if config is None:
            raise RuntimeError("cannot load config.json")
        server = Server(("0.0.0.0", int(config["port"])), Handler)
    except Exception:
        log.exception("startup failed (already running?)")
        return 1
    # Clean up only after the port is bound and before serving, so no live upload is touched.
    remove_stale_parts(Handler.share_dir)
    global main_server
    main_server = server
    threading.Thread(target=server.serve_forever, daemon=True).start()
    log.info("listening on port %s", config["port"])

    def stop(icon, _item):
        log.info("exit from tray")
        tunnel.stop()
        icon.stop()

    def update_now():
        # Every click ends in a box: the menu line alone looked like nothing happened.
        title = "อัปเดต Netdoi super Save"
        if updater.lock.locked():
            show_info("กำลังเช็คหรืออัปเดตอยู่ รอสักครู่", title)
            return
        if not updater.check():
            if updater.is_dev():
                show_info(f"เครื่องนี้เป็นเครื่องพัฒนา ({updater.version}) ไม่ใช้ปุ่มอัปเดต\n\n"
                          "เวอร์ชันใหม่ปล่อยจากเครื่องนี้ (git tag) แล้วเครื่องอื่นกดอัปเดต", title)
            elif updater.unpushed:
                show_info(f"เครื่องนี้มีงาน {updater.unpushed} commit ที่ยังไม่ push ขึ้น GitHub ({updater.version})\n"
                          "ไม่อัปเดตให้ กันงานในเครื่องนี้หาย\n\npush งานขึ้น GitHub ก่อน แล้วกดใหม่", title)
            elif updater.status == "ล่าสุดแล้ว":
                show_info(f"เป็นเวอร์ชันล่าสุดแล้ว ({updater.version})\nไม่ต้องอัปเดต", title)
            elif updater.status == "ยังไม่มีเวอร์ชันที่ปล่อย":
                show_info("ยังไม่มีเวอร์ชันที่ปล่อยบน GitHub\nไม่ต้องอัปเดต", title)
            else:
                show_error(f"{updater.status}\n\nเช็คว่าคอมต่อเน็ตอยู่ แล้วกดใหม่\n"
                           "(ดูรายละเอียดได้ใน tray > ดู log)", title)
            return
        notes = []
        for tag, note in updater.notes[:5]:
            notes.append(f"{tag}\n" + "\n".join("   " + line for line in note.splitlines()[:8]))
        text = (f"มีเวอร์ชันใหม่ {updater.latest} (ตอนนี้ {updater.version})\n\n" + "\n\n".join(notes) +
                "\n\nอัปเดตแล้วโปรแกรมจะเริ่มใหม่เอง\n"
                "- ลิงก์คนนอก (ถ้าเปิดอยู่) จะปิด ต้องเปิดใหม่\n"
                "- ไฟล์ที่กำลังส่งอยู่ต้องส่งใหม่\n\nอัปเดตเลยไหม?")
        if not ask_yes_no(text, title):
            return
        try:
            updater.apply()
        except UpdateError:
            show_error(f"{updater.status}\n\nโปรแกรมยังใช้ตัวเดิมได้ตามปกติ\n(ดูรายละเอียดได้ใน tray > ดู log)", title)
            return
        restart_app(updated=True)

    def check_updates_forever():
        time.sleep(30)
        while True:
            updater.check()
            time.sleep(UPDATE_CHECK_SECONDS)

    def change_pin():
        try:
            update_config(pin=new_pin())
        except (OSError, ValueError):
            log.exception("cannot change PIN")
            return
        log.info("new phone PIN from tray")  # shown in the tray menu

    def open_tunnel_qr():
        if tunnel.link:
            try:
                show_qr(tunnel.link, f"PIN {tunnel.pin}")
            except Exception:
                log.exception("cannot show tunnel QR code")

    def tunnel_qr():
        # One button for the user: starts the tunnel if needed; the QR opens once the URL is known.
        if tunnel.link:
            open_tunnel_qr()
        elif not tunnel.running:
            threading.Thread(target=tunnel.start, args=(open_tunnel_qr,), daemon=True).start()

    def toggle_tunnel():
        if tunnel.running:
            tunnel.stop()
        else:
            # Runs on the tray thread; cloudflared's URL arrives a few seconds later.
            threading.Thread(target=tunnel.start, args=(open_tunnel_qr,), daemon=True).start()

    def copy_link():
        if not tunnel.link:
            return
        try:
            set_clipboard_text(f"กดลิงก์นี้เพื่อส่ง/รับไฟล์ (ใช้ได้ชั่วคราว):\n{tunnel.link}")
            tunnel.note = "copy ลิงก์แล้ว วางใน LINE ได้เลย"
        except OSError:
            log.warning("cannot copy tunnel link", exc_info=True)
            tunnel.note = "copy ไม่ได้ ลองกดใหม่"
        update_tray()

    def copy_tunnel():
        # Starts the tunnel if needed; the link is copied once the URL is known.
        if tunnel.link:
            copy_link()
        elif not tunnel.running:
            threading.Thread(target=tunnel.start, args=(copy_link,), daemon=True).start()

    def open_qr():
        try:
            show_qr(f"http://{lan_ip()}:{config['port']}")
        except Exception:
            log.exception("cannot show QR code")

    def open_config():
        subprocess.Popen(["notepad.exe", str(CONFIG_PATH)])

    def toggle_pause():
        try:
            set_paused(not is_paused())
        except (OSError, ValueError):
            log.exception("cannot change sharing state")
            return
        notify("หยุดแชร์แล้ว โทรศัพท์เข้าไม่ได้จนกว่าจะเปิดอีกครั้ง" if is_paused() else "เปิดแชร์แล้ว")

    def push_clipboard():
        try:
            text = get_clipboard_text()
        except OSError:
            notify("คลิปบอร์ดไม่ว่าง ลองใหม่อีกครั้ง")
            return
        if not text or not text.strip():
            notify("ยังไม่ได้ copy ข้อความไว้")
            return
        add_clip(text, "pc")
        notify("ส่งแล้ว เปิดหน้า \"ข้อความ\" ในโทรศัพท์\n" + text)

    menu = pystray.Menu(
        pystray.MenuItem("แสดง QR code ให้โทรศัพท์สแกน", lambda: open_qr()),
        pystray.MenuItem("ส่งข้อความที่ copy ไว้ไปโทรศัพท์", lambda: push_clipboard()),
        pystray.MenuItem("เปิด folder แชร์", lambda: os.startfile(Handler.share_dir), default=True),
        pystray.MenuItem("หยุดแชร์ชั่วคราว", lambda: toggle_pause(), checked=lambda _: is_paused()),
        pystray.MenuItem(lambda _: f"http://{lan_ip()}:{config['port']}   PIN {Handler.config['pin']}", None,
                         enabled=False),
        pystray.MenuItem("สุ่ม PIN มือถือใหม่ (8 หลัก, ต้อง login ใหม่)", lambda: change_pin()),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem("เปิดให้คนนอกเข้า (Cloudflare ชั่วคราว)", lambda: toggle_tunnel(),
                         checked=lambda _: tunnel.running),
        pystray.MenuItem(lambda _: tunnel.menu_text(), None, enabled=False),
        pystray.MenuItem("แสดง QR ให้คนข้างนอกเข้า (+ PIN)", lambda: tunnel_qr()),
        pystray.MenuItem("copy ลิงก์ส่งให้คนข้างนอก (วางใน LINE ได้)", lambda: copy_tunnel()),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem("ดู/แก้ตั้งค่า (config.json)", lambda: open_config()),
        pystray.MenuItem("ดู log (หาสาเหตุ error)", lambda: subprocess.Popen(["notepad.exe", str(LOG_PATH)])),
        pystray.MenuItem(lambda _: updater.menu_text(), None, enabled=False),
        pystray.MenuItem(lambda _: updater.button_text(),
                         lambda: threading.Thread(target=update_now, daemon=True).start()),
        pystray.MenuItem("ปิดโปรแกรม", stop),
    )
    tray_images["on"] = tray_image()
    tray_images["paused"] = paused_image(tray_images["on"])
    try:
        updater.version = updater.describe()
    except UpdateError:
        pass
    threading.Thread(target=check_updates_forever, daemon=True).start()
    if "--updated" in sys.argv:
        show_info(f"อัปเดตเสร็จแล้ว ตอนนี้เป็นเวอร์ชัน {updater.version}\nโปรแกรมเริ่มใหม่เรียบร้อย",
                  "อัปเดต Netdoi super Save")
    tray = pystray.Icon("netdoi_super_save", tray_images["paused" if is_paused() else "on"], tray_title(), menu)
    tray.run()
    tunnel.stop()
    server.shutdown()
    server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
