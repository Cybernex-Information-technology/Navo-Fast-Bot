"""
Server ichidan tizim tekshiruvi (admin /diag buyrug'i uchun).
Har bir tekshiruv alohida, vaqt chegarasi bilan; maxfiy qiymatlar (cookie, token) hech qachon chiqarilmaydi.
"""
import asyncio
import os
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from core.config import (
    WHISPER_ENABLED,
    WHISPER_MODEL,
    YTDLP_PROXY,
)

TEST_YOUTUBE_URL = "https://www.youtube.com/watch?v=jV-ECJJf19w"
TEST_QUERY = "Miyagi Kosandra"


def _short(text: Any, limit: int = 160) -> str:
    s = str(text).replace("\n", " ").strip()
    return s if len(s) <= limit else s[: limit - 1] + "…"


def _bin_version(cmd: List[str]) -> str:
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=10)
        out = (res.stdout or res.stderr).strip().splitlines()
        return out[0][:80] if out else f"kod {res.returncode}"
    except FileNotFoundError:
        return "❌ o'rnatilmagan"
    except Exception as e:
        return f"❌ {_short(e, 60)}"


def check_versions() -> List[str]:
    lines = []
    try:
        import yt_dlp
        lines.append(f"yt-dlp: {yt_dlp.version.__version__}")
    except Exception as e:
        lines.append(f"yt-dlp: ❌ {_short(e, 60)}")
    try:
        import yt_dlp_ejs  # noqa: F401
        lines.append("yt-dlp-ejs (JS yechuvchi skriptlar): ✅")
    except Exception:
        lines.append("yt-dlp-ejs: ❌ yo'q (yt-dlp[default] o'rnatilmagan)")
    try:
        import gallery_dl
        lines.append(f"gallery-dl: {gallery_dl.version.__version__}")
    except Exception:
        lines.append("gallery-dl: ❌ o'rnatilmagan")
    try:
        import faster_whisper
        lines.append(f"faster-whisper: {faster_whisper.__version__}")
    except Exception:
        lines.append("faster-whisper: ❌ o'rnatilmagan")
    lines.append(f"deno: {_bin_version(['deno', '--version'])}")
    lines.append(f"node: {_bin_version(['node', '--version'])}")
    lines.append(f"ffmpeg: {_bin_version(['ffmpeg', '-version'])[:40]}")
    return lines


def check_system() -> List[str]:
    lines = []
    try:
        info = {}
        for ln in Path("/proc/meminfo").read_text().splitlines():
            k, v = ln.split(":", 1)
            info[k] = int(v.strip().split()[0]) // 1024
        lines.append(f"RAM: jami {info.get('MemTotal', 0)} MB, bo'sh {info.get('MemAvailable', 0)} MB, "
                     f"swap {info.get('SwapTotal', 0)} MB")
    except Exception as e:
        lines.append(f"RAM: ❌ {_short(e, 60)}")
    try:
        import shutil
        du = shutil.disk_usage("/app" if Path("/app").exists() else "/")
        lines.append(f"Disk: bo'sh {du.free // (1024 ** 3)} GB / jami {du.total // (1024 ** 3)} GB")
    except Exception as e:
        lines.append(f"Disk: ❌ {_short(e, 60)}")
    try:
        load = os.getloadavg()
        lines.append(f"Yuklama (1/5/15 daq): {load[0]:.2f} / {load[1]:.2f} / {load[2]:.2f}, CPU: {os.cpu_count()}")
    except Exception:
        pass
    return lines


def check_cookies() -> List[str]:
    from core.config import COOKIES_PATH, active_cookies_file
    from core.cookies import login_flags, parse_cookie_lines, summarize

    path = active_cookies_file()
    if not path:
        return [f"{COOKIES_PATH}: ❌ fayl yo'q yoki bo'sh — botga cookies.txt ni «/cookies» izohi bilan yuboring"]
    try:
        lines = parse_cookie_lines(Path(path).read_text(encoding="utf-8", errors="ignore"))
    except Exception as e:
        return [f"{path}: ❌ o'qib bo'lmadi ({_short(e, 60)})"]

    stats = summarize(lines)
    yt_ok, ig_ok = login_flags(lines)
    yt_count = sum(int(stats.get(s, {}).get("count", 0)) for s in ("youtube.com", "google.com"))
    ig_count = int(stats.get("instagram.com", {}).get("count", 0))
    return [
        f"Fayl: {path} ({Path(path).stat().st_size} bayt, {len(lines)} ta cookie)",
        f"YouTube/Google cookie: {yt_count} ta — kirgan akkaunt: {'✅' if yt_ok else '❌'}",
        f"Instagram cookie: {ig_count} ta — kirgan akkaunt (sessionid): {'✅' if ig_ok else '❌'}",
        f"Proksi: {'bor' if YTDLP_PROXY else 'yo‘q'}",
    ]


async def check_hitmotop() -> List[str]:
    from services.downloader.http_safe import safe_http_get
    from services.downloader.music_provider import HITMOTOP_BASE, HTTP_HEADERS, search_hitmotop

    lines = []
    try:
        async with safe_http_get(
            f"{HITMOTOP_BASE}/search?q=Miyagi", headers=HTTP_HEADERS, timeout_sec=12.0, max_redirects=3
        ) as (resp, final_url):
            body = await resp.content.read(300_000)
            lines.append(f"HTTP {resp.status}, {len(body)} bayt, oxirgi manzil: {_short(final_url, 60)}")
    except Exception as e:
        lines.append(f"HTTP ❌ {type(e).__name__}: {_short(e)}")
    try:
        res = await asyncio.wait_for(search_hitmotop(TEST_QUERY, limit=5), timeout=20)
        lines.append(f"Qidiruv «{TEST_QUERY}»: {len(res)} ta natija")
        if res:
            lines.append(f"1-natija: {_short(res[0].get('artist', '') + ' - ' + res[0].get('title', ''), 70)}")
    except Exception as e:
        lines.append(f"Qidiruv ❌ {type(e).__name__}: {_short(e)}")
    return lines


class _CollectLogger:
    def __init__(self) -> None:
        self.messages: List[str] = []

    def debug(self, msg: str) -> None:
        pass

    def info(self, msg: str) -> None:
        pass

    def warning(self, msg: str) -> None:
        self.messages.append("⚠️ " + msg)

    def error(self, msg: str) -> None:
        self.messages.append("❌ " + msg)


def _youtube_formats_sync(url: str) -> Tuple[Dict[str, Any], List[str]]:
    import yt_dlp
    from services.downloader.ytdlp_engine import get_base_ydl_opts

    collector = _CollectLogger()
    opts = get_base_ydl_opts("%(id)s.%(ext)s")
    opts["logger"] = collector
    opts["skip_download"] = True
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(url, download=False)
    return info or {}, collector.messages


async def check_youtube(url: str = TEST_YOUTUBE_URL) -> List[str]:
    from services.downloader.ytdlp_engine import search_youtube_videos

    lines = []
    try:
        res = await asyncio.wait_for(asyncio.to_thread(search_youtube_videos, TEST_QUERY, 3), timeout=25)
        lines.append(f"Qidiruv: {len(res)} ta natija")
    except Exception as e:
        lines.append(f"Qidiruv ❌ {type(e).__name__}: {_short(e)}")

    try:
        info, warnings = await asyncio.wait_for(asyncio.to_thread(_youtube_formats_sync, url), timeout=60)
        formats = info.get("formats") or []
        audio = [f for f in formats if f.get("acodec") not in (None, "none") and f.get("vcodec") in (None, "none")]
        video = [f for f in formats if f.get("vcodec") not in (None, "none")]
        lines.append(f"Formatlar: audio {len(audio)} ta, video {len(video)} ta (jami {len(formats)})")
        lines.append("Yuklab olish: " + ("✅ mumkin" if audio else "❌ audio format yo'q"))
        for w in warnings[:4]:
            lines.append(_short(w, 200))
    except Exception as e:
        lines.append(f"Formatlar ❌ {_short(e, 260)}")
    return lines


def _soundcloud_formats_sync(url: str) -> Tuple[int, int]:
    import yt_dlp
    from services.downloader.ytdlp_engine import get_base_ydl_opts

    opts = get_base_ydl_opts("%(id)s.%(ext)s")
    opts["logger"] = _CollectLogger()
    opts["skip_download"] = True
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(url, download=False) or {}
    formats = info.get("formats") or []
    full = [f for f in formats if "preview" not in str(f.get("format_id", ""))]
    return len(full), len(formats) - len(full)


async def check_soundcloud() -> List[str]:
    from services.downloader.ytdlp_engine import search_soundcloud_tracks

    try:
        res = await asyncio.wait_for(asyncio.to_thread(search_soundcloud_tracks, TEST_QUERY, 5), timeout=25)
    except Exception as e:
        return [f"Qidiruv ❌ {type(e).__name__}: {_short(e)}"]
    lines = [f"Qidiruv «{TEST_QUERY}»: {len(res)} ta natija"]
    if res:
        first = res[0]
        lines.append(f"1-natija: {_short(first['artist'] + ' - ' + first['title'], 70)} ({first['duration']} s)")
        try:
            full, preview = await asyncio.wait_for(
                asyncio.to_thread(_soundcloud_formats_sync, first["url"]), timeout=40
            )
            lines.append(f"Formatlar: to'liq {full} ta, preview {preview} ta — "
                         + ("✅ yuklab olish mumkin" if full else "❌ faqat parcha"))
        except Exception as e:
            lines.append(f"Formatlar ❌ {_short(e, 200)}")
    return lines


def _whisper_selftest_sync() -> str:
    """Sintetik 1 soniyalik audio bilan butun zanjirni (ffmpeg → Whisper) sinash."""
    import tempfile
    from services.recognizer import speech_service

    with tempfile.TemporaryDirectory() as d:
        sample = Path(d) / "selftest.ogg"
        subprocess.run(
            ["ffmpeg", "-nostdin", "-loglevel", "error", "-y", "-f", "lavfi",
             "-i", "sine=frequency=440:duration=1", "-c:a", "libopus", str(sample)],
            check=True, capture_output=True, timeout=20,
        )
        speech_service._transcribe_sync(sample)
    return "✅ ovozni o'qish va tahlil qilish zanjiri ishlayapti"


async def check_whisper() -> List[str]:
    from services.recognizer import speech_service

    state = "yuklangan ✅" if speech_service._model is not None else (
        "❌ yuklab bo'lmadi" if speech_service._model_failed else "hali yuklanmagan (fonda yuklanmoqda)"
    )
    lines = [f"Yoqilgan: {'ha' if WHISPER_ENABLED else 'yo‘q'}, model: {WHISPER_MODEL}, holat: {state}"]
    if speech_service._model is not None:
        try:
            lines.append(await asyncio.wait_for(asyncio.to_thread(_whisper_selftest_sync), timeout=60))
        except Exception as e:
            lines.append(f"Sinov ❌ {type(e).__name__}: {_short(e, 200)}")
    return lines


async def check_instagram(url: str) -> List[str]:
    lines = await _check_instagram_gdl(url)
    try:
        from services.downloader.adapters.instagram_embed import fetch_embed_items
        items = await asyncio.wait_for(fetch_embed_items(url), timeout=30)
        kinds = ", ".join(f"{k}: {sum(1 for i in items if i['kind'] == k)}" for k in ("photo", "video"))
        lines.append(f"Embed (cookie'siz): {len(items)} ta media ({kinds})")
    except Exception as e:
        lines.append(f"Embed ❌ {type(e).__name__}: {_short(e, 160)}")
    return lines


async def _check_instagram_gdl(url: str) -> List[str]:
    from services.downloader.adapters.instagram_gdl import _run_gdl, parse_gdl_output

    try:
        raw = await _run_gdl(url, 20, 45)
        files, errors = parse_gdl_output(raw)
        lines = [f"gallery-dl: {len(files)} ta fayl topildi"]
        if files:
            kinds = ", ".join(sorted({f["kind"].value for f in files}))
            lines.append(f"Turlari: {kinds}")
        for err in errors[:3]:
            lines.append("⚠️ " + _short(err, 200))
        return lines
    except Exception as e:
        return [f"gallery-dl ❌ {type(e).__name__}: {_short(e, 220)}"]


async def run_diagnostics(instagram_url: Optional[str] = None) -> str:
    sections: List[Tuple[str, List[str]]] = [
        ("🖥 Server", check_system()),
        ("🧩 Versiyalar", await asyncio.to_thread(check_versions)),
        ("🍪 Cookie fayli", check_cookies()),
    ]
    hitmotop, youtube, soundcloud = await asyncio.gather(check_hitmotop(), check_youtube(), check_soundcloud())
    sections.append(("🎵 Hitmotop", hitmotop))
    sections.append(("▶️ YouTube", youtube))
    sections.append(("☁️ SoundCloud", soundcloud))
    sections.append(("🎙 Whisper", await check_whisper()))
    if instagram_url:
        sections.append(("📸 Instagram", await check_instagram(instagram_url)))

    out = ["🩺 Navo Fast Bot — tizim tekshiruvi", ""]
    for title, lines in sections:
        out.append(title)
        out.extend(f"  • {ln}" for ln in lines)
        out.append("")
    return "\n".join(out).strip()
