"""
gallery-dl orqali Instagram postlari, rasmli albomlar (carousel), Stories va Highlights.

Ishlash tartibi:
1. `gallery-dl -j` (faqat metama'lumot, hech narsa yuklamaydi) — postdagi barcha rasm/video
   havolalari, tartibi, turi va o'lchamlari olinadi. Cookie fayli bo'lsa u bilan (stories uchun shart).
2. Har bir fayl mavjud SSRF-himoyali `download_http_file` orqali yuklanadi (hajm nazorati bilan).

gallery-dl cookie faylini qayta yozmasligi uchun `cookies-update=false` beriladi.
"""
import asyncio
import json
import logging
import os
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse

from core.config import COOKIES_FILE, INSTAGRAM_MAX_ITEMS, YTDLP_PROXY
from services.downloader.adapters.base import download_http_file
from services.downloader.media_probe import probe_video_dimensions
from services.downloader.models import MediaItem, MediaKind

log = logging.getLogger("adapters.instagram_gdl")

_VIDEO_EXTS = {"mp4", "mov", "webm", "m4v"}
_PHOTO_EXTS = {"jpg", "jpeg", "png", "webp"}
_STORY_ID_RE = re.compile(r"/stories/(?!highlights/)[^/]+/(\d+)")

# gallery-dl chiqish kodlari (bit-maska): 4 — autentifikatsiya, 16 — topilmadi/ruxsat yo'q
_AUTH_ERROR_MARKERS = ("login", "auth", "cookies", "private", "redirect to login", "401", "403")


class GalleryDLError(RuntimeError):
    def __init__(self, message: str, auth_required: bool = False):
        super().__init__(message)
        self.auth_required = auth_required


def has_instagram_cookies() -> bool:
    return bool(COOKIES_FILE and os.path.isfile(COOKIES_FILE))


def build_gdl_command(url: str, max_items: int) -> List[str]:
    cmd = [
        sys.executable, "-m", "gallery_dl",
        "-j",
        "--range", f"1-{max(1, max_items)}",
        "-o", "cookies-update=false",
        # "merged" — videoning to'g'ridan-to'g'ri (progressive) https havolasi beriladi,
        # DASH bo'lsa gallery-dl "ytdl:" ichki manzilini qaytaradi, biz uni ishlata olmaymiz
        "-o", "extractor.instagram.videos=merged",
    ]
    if has_instagram_cookies():
        cmd += ["--cookies", str(COOKIES_FILE)]
    if YTDLP_PROXY:
        cmd += ["--proxy", YTDLP_PROXY]
    cmd.append(url)
    return cmd


def parse_gdl_output(raw: str) -> Tuple[List[Dict[str, Any]], List[str]]:
    """
    `gallery-dl -j` natijasini tahlil qiladi.
    Qaytaradi: (fayllar ro'yxati [{url, ext, kind, width, height, media_id, num}], xatolar).
    """
    try:
        data = json.loads(raw) if raw.strip() else []
    except json.JSONDecodeError:
        return [], ["gallery-dl JSON natijasini o'qib bo'lmadi"]

    files: List[Dict[str, Any]] = []
    errors: List[str] = []
    for entry in data if isinstance(data, list) else []:
        if not isinstance(entry, list) or not entry:
            continue
        head = entry[0]
        # Xato yozuvi: [-1, {"error": "AuthorizationError", "message": "..."}]
        if head == -1:
            info = entry[1] if len(entry) > 1 and isinstance(entry[1], dict) else {}
            errors.append(f"{info.get('error', 'Error')}: {info.get('message', '')}")
            continue
        # Message.Url = 3 → [3, url, kwdict]
        if head == 3 and len(entry) >= 3 and isinstance(entry[1], str):
            url = entry[1]
            kw = entry[2] if isinstance(entry[2], dict) else {}
            # DASH videolar uchun gallery-dl "ytdl:..." ichki manzil beradi — to'g'ridan-to'g'ri havolani olamiz
            if url.startswith("ytdl:"):
                url = str(kw.get("video_url") or "")
            ext = str(kw.get("extension") or Path(urlparse(url).path).suffix.lstrip(".")).lower()
            if ext in _VIDEO_EXTS:
                kind = MediaKind.VIDEO
            elif ext in _PHOTO_EXTS:
                kind = MediaKind.PHOTO
            else:
                log.debug("Qo'llab-quvvatlanmaydigan kengaytma o'tkazib yuborildi: %s", ext)
                continue
            if not url.startswith("https://"):
                continue
            files.append({
                "url": url,
                "ext": "jpg" if ext == "jpeg" else ext,
                "kind": kind,
                "width": kw.get("width"),
                "height": kw.get("height"),
                "media_id": str(kw.get("media_id") or kw.get("id") or ""),
                "num": int(kw.get("num") or len(files) + 1),
            })
    files.sort(key=lambda f: f["num"])
    return files, errors


def filter_story_item(files: List[Dict[str, Any]], url: str) -> List[Dict[str, Any]]:
    """Havola aniq bitta story'ga ishora qilsa (/stories/<user>/<id>/) — faqat o'shani qoldirish."""
    match = _STORY_ID_RE.search(urlparse(url).path)
    if not match:
        return files
    story_id = match.group(1)
    picked = [f for f in files if f.get("media_id") and f["media_id"].split("_")[0] == story_id]
    return picked or files


async def _run_gdl(url: str, max_items: int, timeout: float) -> str:
    proc = await asyncio.create_subprocess_exec(
        *build_gdl_command(url, max_items),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        raise GalleryDLError("gallery-dl vaqti tugadi")

    err_text = stderr.decode("utf-8", errors="ignore").strip()
    if err_text:
        log.info("gallery-dl stderr (%s): %s", url[:80], err_text[-400:])
    if proc.returncode and not stdout.strip():
        low = err_text.lower()
        raise GalleryDLError(
            f"gallery-dl xato (kod {proc.returncode}): {err_text[-200:]}",
            auth_required=any(m in low for m in _AUTH_ERROR_MARKERS),
        )
    return stdout.decode("utf-8", errors="ignore")


async def fetch_instagram_media(
    url: str,
    workdir: Path,
    max_items: Optional[int] = None,
    timeout: float = 60.0,
) -> List[MediaItem]:
    """Instagram post/carousel/story/highlight ichidagi barcha rasm va videolarni yuklab beradi."""
    limit = max_items or INSTAGRAM_MAX_ITEMS
    raw = await _run_gdl(url, limit, timeout)
    files, errors = parse_gdl_output(raw)
    if errors:
        log.info("gallery-dl ogohlantirishlari: %s", "; ".join(errors)[:300])
    files = filter_story_item(files, url)[:limit]
    if not files:
        low = " ".join(errors).lower()
        raise GalleryDLError(
            "Instagram postidan media topilmadi",
            auth_required=any(m in low for m in _AUTH_ERROR_MARKERS) or not has_instagram_cookies(),
        )

    gdl_dir = workdir / "ig_gdl"
    gdl_dir.mkdir(exist_ok=True)
    sem = asyncio.Semaphore(4)

    async def _one(idx: int, f: Dict[str, Any]) -> Optional[MediaItem]:
        dest = gdl_dir / f"{idx:03d}.{f['ext']}"
        prefix = "video" if f["kind"] == MediaKind.VIDEO else "image"
        async with sem:
            try:
                await download_http_file(f["url"], dest, expected_prefix=prefix)
            except Exception as e:
                log.warning("Instagram fayli yuklanmadi (%d): %s", idx, e)
                return None
        width, height, duration = f.get("width"), f.get("height"), None
        if f["kind"] == MediaKind.VIDEO:
            w, h, d = await asyncio.to_thread(probe_video_dimensions, dest)
            width, height, duration = w or width, h or height, d
        return MediaItem(kind=f["kind"], path=dest, width=width, height=height, duration=duration)

    results = await asyncio.gather(*(_one(i, f) for i, f in enumerate(files, 1)))
    items = [r for r in results if r is not None]
    if not items:
        raise GalleryDLError("Instagram fayllarini yuklab bo'lmadi")
    return items
