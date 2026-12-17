"""
Tezkor va yuqori sifatli media yuklash dvigateli (yt-dlp).
Instagram, TikTok, YouTube, Facebook, X, Reddit va boshqa platformalardan
1080p Full HD sifatda video va 192kbps MP3 audio yuklaydi.
"""
import logging
import os
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import yt_dlp
from core.config import MAX_BYTES, YTDLP_PROXY, active_cookies_file
from services.downloader.media_probe import (
    compress_video_to_size,
    probe_video_dimensions,
)

log = logging.getLogger("downloader")


class _YtdlpLogger:
    """yt-dlp ogohlantirish va xatolarini Python logging'ga (va /logs buferiga) yo'naltirish."""

    def __init__(self) -> None:
        self._log = logging.getLogger("yt_dlp")

    def debug(self, msg: str) -> None:
        pass

    def info(self, msg: str) -> None:
        pass

    def warning(self, msg: str) -> None:
        self._log.warning(msg)

    def error(self, msg: str) -> None:
        self._log.error(msg)


YTDLP_LOGGER = _YtdlpLogger()

# Bu xatolarda boshqa YouTube klientlarini qayta urinish foydasiz — darhol failover'ga o'tiladi
_FATAL_YT_MARKERS = (
    "video unavailable",
    "this video is unavailable",
    "private video",
    "video has been removed",
    "sign in to confirm",
    "members-only",
    "join this channel",
    "copyright claim",
    "account associated with this video has been terminated",
    "premieres in",
)


def _is_fatal_yt_error(err: Exception) -> bool:
    msg = str(err).lower()
    return any(marker in msg for marker in _FATAL_YT_MARKERS)


def get_base_ydl_opts(
    outtmpl: str,
    youtube_clients: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """
    Umumiy barqarorlik va yuqori tezlik parametrlari.
    YouTube uchun standart klientlar + Node/Deno JS runtime ishlatiladi.
    """
    opts: Dict[str, Any] = {
        "outtmpl": outtmpl,
        "noplaylist": True,
        "quiet": True,
        # Ogohlantirishlar logga chiqsin (JS runtime, cookie, SABR kabi muammolarni ko'rish uchun)
        "no_warnings": False,
        "logger": YTDLP_LOGGER,
        "concurrent_fragment_downloads": 8,
        "socket_timeout": 15,
        "retries": 2,
        "no_check_certificates": True,
        "js_runtimes": {"deno": {}, "node": {}},
        "http_headers": {
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
            ),
            "Accept-Language": "en-US,en;q=0.9,uz;q=0.8,ru;q=0.7",
        },
    }
    if youtube_clients:
        opts["extractor_args"] = {"youtube": {"player_client": youtube_clients}}
    if YTDLP_PROXY:
        opts["proxy"] = YTDLP_PROXY
    cookies = active_cookies_file()
    if cookies:
        opts["cookiefile"] = cookies
    return opts


def is_youtube_url(url: str) -> bool:
    low = url.lower()
    return "youtube.com" in low or "youtu.be" in low


def is_soundcloud_url(url: str) -> bool:
    return "soundcloud.com" in url.lower()


# SoundCloud'dagi 30 soniyalik "preview" (Go+) formatlarini hech qachon olmaslik — faqat to'liq trek
SOUNDCLOUD_AUDIO_FORMAT = "bestaudio[format_id!*=preview]/best[format_id!*=preview]"


def download_video_file(
    url: str, outdir: Path
) -> Tuple[Dict[str, Any], Path, Optional[int], Optional[int], Optional[int]]:
    """
    Videoni eng yuqori sifatda (1080p gacha Full HD, 60fps) yuklab oladi.
    Agar fayl 50 MB dan oshsa, avtomatik ravishda eng maqbul sifatda siqiladi.
    """
    outtmpl = str(outdir / "%(id)s.%(ext)s")

    # YouTube bo'lsa avval standart klient, faqat texnik xatoda 1 marta web/mweb bilan urinish
    client_attempts: List[Optional[List[str]]] = [None]
    if is_youtube_url(url):
        client_attempts = [None, ["web", "mweb"]]

    last_err: Optional[Exception] = None
    info: Optional[Dict[str, Any]] = None

    for clients in client_attempts:
        opts = get_base_ydl_opts(outtmpl, youtube_clients=clients)
        opts["format"] = (
            "bv*[height<=1080][ext=mp4]+ba[ext=m4a]/"
            "bv*[height<=1080]+ba/"
            "b[height<=1080][ext=mp4]/"
            "b[height<=1080]/"
            "bv*+ba/"
            "best"
        )
        opts["format_sort"] = [
            "res:1080",
            "fps",
            "codec:h264:m4a",
            "size",
            "br",
        ]
        opts["merge_output_format"] = "mp4"
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(url, download=True)
            break
        except Exception as e:
            last_err = e
            log.warning("Video yuklash urinishi (clients=%s) xato: %s", clients, e)
            if _is_fatal_yt_error(e):
                break

    if info is None:
        if last_err:
            raise last_err
        raise RuntimeError("Video yuklab olinmadi.")

    files = [p for p in outdir.iterdir() if p.suffix.lower() in {".mp4", ".mkv", ".webm", ".mov"}]
    if not files:
        raise RuntimeError("Video fayl topilmadi yoki yuklash bekor qilindi.")

    final_path = max(files, key=lambda p: p.stat().st_size)

    # ffprobe orqali haqiqiy o'lchamlarni aniqlash
    w, h, duration = probe_video_dimensions(final_path)
    if not duration:
        duration = int(info.get("duration") or 0) or None

    # Agar hajm 50 MB (Telegram bot limiti) dan oshib ketgan bo'lsa, siqish
    if final_path.stat().st_size > MAX_BYTES:
        compressed = outdir / "compressed_1080.mp4"
        if compress_video_to_size(final_path, compressed, target_bytes=47 * 1024 * 1024, duration_sec=duration):
            final_path = compressed
            w, h, duration = probe_video_dimensions(final_path)

    return info, final_path, w, h, duration


def download_audio_file(url: str, outdir: Path) -> Tuple[Dict[str, Any], Path]:
    """
    Audioni to'liq va toza MP3 formatda tez yuklaydi (192 kbps).
    Fatal YouTube xatolarida (unavailable/bot-check) ortiqcha kutmasdan darhol failover'ga o'tadi.
    """
    outtmpl = str(outdir / "%(id)s.%(ext)s")

    client_attempts: List[Optional[List[str]]] = [None]
    if is_youtube_url(url):
        client_attempts = [None, ["web", "mweb"]]

    last_err: Optional[Exception] = None
    info: Optional[Dict[str, Any]] = None

    for clients in client_attempts:
        opts = get_base_ydl_opts(outtmpl, youtube_clients=clients)
        opts["format"] = (
            SOUNDCLOUD_AUDIO_FORMAT if is_soundcloud_url(url) else "bestaudio[ext=m4a]/bestaudio/best"
        )
        opts["postprocessors"] = [{
            "key": "FFmpegExtractAudio",
            "preferredcodec": "mp3",
            "preferredquality": "192",
        }]
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(url, download=True)
            break
        except Exception as e:
            last_err = e
            log.warning("Audio yuklash urinishi (clients=%s) xato: %s", clients, e)
            if _is_fatal_yt_error(e):
                break

    if info is None:
        if last_err:
            raise last_err
        raise RuntimeError("Audio fayl yuklab olinmadi.")

    mp3_files = [p for p in outdir.iterdir() if p.suffix.lower() == ".mp3"]
    if mp3_files:
        return info, max(mp3_files, key=lambda p: p.stat().st_size)

    all_files = [p for p in outdir.iterdir() if p.is_file() and not p.name.endswith(".part")]
    if not all_files:
        raise RuntimeError("Audio fayl topilmadi.")

    path = max(all_files, key=lambda p: p.stat().st_size)
    return info, path


def search_youtube_videos(query: str, count: int = 5) -> List[Dict[str, Any]]:
    """
    YouTube bo'yicha musiqa qidirish.
    Natijalar ro'yxatini qaytaradi (source, id, title, artist, duration, url, rank).
    """
    opts = get_base_ydl_opts("%(id)s.%(ext)s")
    opts["extract_flat"] = True
    opts["skip_download"] = True

    with yt_dlp.YoutubeDL(opts) as ydl:
        data = ydl.extract_info(f"ytsearch{count}:{query}", download=False)

    results: List[Dict[str, Any]] = []
    for idx, entry in enumerate((data or {}).get("entries", [])):
        if not entry or not entry.get("id"):
            continue
        vid_id = entry["id"]
        results.append({
            "source": "youtube",
            "id": vid_id,
            "title": (entry.get("title") or "Nomsiz").strip(),
            "artist": (entry.get("uploader") or entry.get("channel") or "").strip(),
            "duration": int(entry.get("duration") or 0),
            "url": f"https://www.youtube.com/watch?v={vid_id}",
            "rank": idx,
        })
    return results


def search_soundcloud_tracks(query: str, count: int = 10) -> List[Dict[str, Any]]:
    """
    SoundCloud bo'yicha qo'shiq qidirish (cookie talab qilmaydi, serverlarni kam bloklaydi).
    Natijalar: (source, id, title, artist, duration, url, rank).
    """
    opts = get_base_ydl_opts("%(id)s.%(ext)s")
    opts["extract_flat"] = True
    opts["skip_download"] = True

    with yt_dlp.YoutubeDL(opts) as ydl:
        data = ydl.extract_info(f"scsearch{count}:{query}", download=False)

    results: List[Dict[str, Any]] = []
    for idx, entry in enumerate((data or {}).get("entries", [])):
        if not entry:
            continue
        url = entry.get("webpage_url") or entry.get("url") or ""
        if not url.startswith("https://"):
            continue
        artists = entry.get("artists") or []
        artist = (artists[0] if artists else entry.get("uploader") or "").strip()
        results.append({
            "source": "soundcloud",
            "id": str(entry.get("id") or ""),
            "title": (entry.get("title") or "Nomsiz").strip(),
            "artist": artist,
            "duration": int(entry.get("duration") or 0),
            "url": url,
            "rank": idx,
        })
    return results


def extract_instagram_post_media(url: str) -> List[Dict[str, Any]]:
    """
    Instagram postining barcha elementlarini (rasm va video, karusel bilan) yt-dlp orqali olish.
    yt-dlp rasmli postlarda "No video formats found" deb to'xtaydi — bu xato faqat formatlarni
    qayta ishlash bosqichida chiqadi, shuning uchun process=False bilan xom ma'lumot olinadi:
    rasm — image_versions2 (thumbnails) ning eng kattasi, video — to'g'ridan-to'g'ri mp4 havolasi.
    Qaytaradi: [{"kind": "photo"|"video", "url", "width", "height"}] (post tartibida).
    """
    opts = get_base_ydl_opts("%(id)s.%(ext)s")
    opts["skip_download"] = True
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(url, download=False, process=False) or {}

    entries = info.get("entries") if info.get("_type") == "playlist" else [info]
    items: List[Dict[str, Any]] = []
    for entry in list(entries or []):
        if not isinstance(entry, dict):
            continue
        progressive = [
            f for f in (entry.get("formats") or [])
            if str(f.get("url", "")).startswith("https://")
            and not f.get("manifest_url")
            and f.get("vcodec") != "none"
        ]
        if progressive:
            best = max(progressive, key=lambda f: (f.get("width") or 0) * (f.get("height") or 0))
            items.append({"kind": "video", "url": best["url"], "width": best.get("width"), "height": best.get("height")})
            continue
        thumbs = [t for t in (entry.get("thumbnails") or []) if str(t.get("url", "")).startswith("https://")]
        if thumbs:
            best = max(thumbs, key=lambda t: (t.get("width") or 0) * (int(t.get("height") or 0)))
            items.append({"kind": "photo", "url": best["url"], "width": best.get("width"), "height": best.get("height")})
    return items
