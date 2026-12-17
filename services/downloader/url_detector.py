"""
Universal Link Router & URL Detector.
9 ta platforma havolalarini avtomatik taniydi, qisqa linklarni (pin.it, vm.tiktok.com, fb.watch,
redd.it, t.co, instagr.am) hop-by-hop SSRF + DNS Rebinding himoyasi bilan ochadi va
query-parametrlarni buzmasdan tozalaydi.
"""
import logging
from typing import Dict, Set, Tuple
from urllib.parse import parse_qs, urlencode, urlparse, urlunparse

from services.downloader.http_safe import (
    DEFAULT_HEADERS,
    UnsafeUrlError,
    safe_resolve_redirects,
    validate_public_url,
)
from services.downloader.models import ContentHint, DetectedLink, Platform

log = logging.getLogger("url_detector")

# Qisqa havola domenlari (redirect orqali asl URL ochiladi)
SHORTLINK_HOSTS: Set[str] = {
    "pin.it",
    "vm.tiktok.com",
    "vt.tiktok.com",
    "m.tiktok.com",
    "fb.watch",
    "redd.it",
    "t.co",
    "instagr.am",
    "youtu.be",
}

# Platformaga qarab saqlab qolinishi SHART bo'lgan query parametrlar
KEEP_QUERY_PARAMS: Dict[Platform, Set[str]] = {
    Platform.YOUTUBE: {"v", "t"},
    Platform.FACEBOOK: {"v", "story_fbid", "id", "fbid"},
    Platform.INSTAGRAM: {"story_media_id"},
    Platform.TIKTOK: set(),
    Platform.TWITTER: set(),
    Platform.PINTEREST: set(),
    Platform.THREADS: set(),
    Platform.REDDIT: set(),
    Platform.TELEGRAM: {"single"},
    Platform.UNKNOWN: set(),
}


def _strip_www(host: str) -> str:
    h = host.lower().strip()
    if ":" in h:
        h = h.split(":", 1)[0]
    for prefix in ("www.", "m.", "mobile.", "old.", "web."):
        if h.startswith(prefix):
            h = h[len(prefix):]
    return h


def is_safe_public_url(url: str) -> bool:
    """
    SSRF himoyasi: faqat http/https ommaviy manzillarga ruxsat beradi.
    localhost, loopback, private/reserved IPv4/IPv6 va ichki domenlarni bloklaydi.
    """
    try:
        validate_public_url(url)
        return True
    except UnsafeUrlError:
        return False


def classify_url(url: str) -> Tuple[Platform, ContentHint]:
    """URL domen va yo'liga (path) qarab platforma va kontent turini aniqlash."""
    parsed = urlparse(url)
    host = _strip_www(parsed.netloc)
    raw_host = parsed.netloc.lower()
    path = (parsed.path or "").lower()

    # 1. Instagram
    if host in ("instagram.com", "instagr.am") or host.endswith(".instagram.com"):
        if "/stories/highlights/" in path or path.startswith("/s/aglnagxpz2h0"):  # base64("highlight")
            return Platform.INSTAGRAM, ContentHint.HIGHLIGHT
        if "/stories/" in path:
            return Platform.INSTAGRAM, ContentHint.STORY
        if "/reel/" in path or "/reels/" in path or "/tv/" in path:
            return Platform.INSTAGRAM, ContentHint.REEL
        if "/p/" in path:
            return Platform.INSTAGRAM, ContentHint.POST
        return Platform.INSTAGRAM, ContentHint.UNKNOWN

    # 2. TikTok
    if host == "tiktok.com" or host.endswith(".tiktok.com"):
        if "/photo/" in path:
            return Platform.TIKTOK, ContentHint.PHOTO
        if "/video/" in path:
            return Platform.TIKTOK, ContentHint.VIDEO
        return Platform.TIKTOK, ContentHint.UNKNOWN

    # 3. YouTube
    if host in ("youtube.com", "youtu.be", "music.youtube.com") or host.endswith(".youtube.com"):
        if "/shorts/" in path:
            return Platform.YOUTUBE, ContentHint.SHORTS
        return Platform.YOUTUBE, ContentHint.VIDEO

    # 4. Facebook
    if host in ("facebook.com", "fb.watch", "fb.com") or host.endswith(".facebook.com"):
        if "/reel/" in path or "/reels/" in path:
            return Platform.FACEBOOK, ContentHint.REEL
        if "/photo" in path or "/photos/" in path:
            return Platform.FACEBOOK, ContentHint.PHOTO
        if "/watch" in path or "/videos/" in path or raw_host == "fb.watch":
            return Platform.FACEBOOK, ContentHint.VIDEO
        return Platform.FACEBOOK, ContentHint.POST

    # 5. X (Twitter)
    if host in ("x.com", "twitter.com", "fxtwitter.com", "vxtwitter.com", "t.co"):
        if "/status/" in path:
            return Platform.TWITTER, ContentHint.POST
        return Platform.TWITTER, ContentHint.UNKNOWN

    # 6. Pinterest
    if host == "pin.it" or host == "pinterest.com" or host.startswith("pinterest.") or ".pinterest." in host:
        if "/pin/" in path:
            return Platform.PINTEREST, ContentHint.POST
        return Platform.PINTEREST, ContentHint.UNKNOWN

    # 7. Threads
    if host in ("threads.net", "threads.com") or host.endswith((".threads.net", ".threads.com")):
        if "/post/" in path:
            return Platform.THREADS, ContentHint.POST
        return Platform.THREADS, ContentHint.UNKNOWN

    # 8. Reddit
    if host in ("reddit.com", "redd.it", "v.redd.it", "i.redd.it") or host.endswith(".reddit.com"):
        if host == "i.redd.it":
            return Platform.REDDIT, ContentHint.PHOTO
        if host == "v.redd.it":
            return Platform.REDDIT, ContentHint.VIDEO
        if "/comments/" in path or "/s/" in path:
            return Platform.REDDIT, ContentHint.POST
        return Platform.REDDIT, ContentHint.UNKNOWN

    # 9. Telegram public posts
    if host in ("t.me", "telegram.me", "telegram.dog"):
        parts = [p for p in parsed.path.split("/") if p]
        if parts and parts[0] == "c":
            return Platform.TELEGRAM, ContentHint.PRIVATE_POST
        if parts and parts[0].startswith("+"):
            return Platform.TELEGRAM, ContentHint.PRIVATE_POST
        if len(parts) >= 2 and parts[-1].isdigit():
            return Platform.TELEGRAM, ContentHint.PUBLIC_POST
        return Platform.TELEGRAM, ContentHint.UNKNOWN

    return Platform.UNKNOWN, ContentHint.UNKNOWN


def normalize_url(url: str, platform: Platform) -> str:
    """
    Tracking parametrlarini (utm_*, igsh, si, fbclid) tozalaydi,
    lekin platforma uchun muhim parametrlarni (?v=..., ?fbid=...) saqlab qoladi!
    """
    try:
        parsed = urlparse(url.strip())
        keep = KEEP_QUERY_PARAMS.get(platform, set())
        query_params = parse_qs(parsed.query)
        clean_query = {k: v for k, v in query_params.items() if k in keep}

        path = parsed.path
        if platform == Platform.INSTAGRAM and ("/reel/" in path or "/p/" in path):
            path = path.rstrip("/") + "/"

        return urlunparse((
            parsed.scheme or "https",
            parsed.netloc,
            path,
            "",
            urlencode(clean_query, doseq=True),
            "",
        ))
    except Exception:
        return url.strip()


async def resolve_shortlink(url: str, max_redirects: int = 5) -> str:
    """
    Qisqa havolani hop-by-hop SSRF + DNS Rebinding himoyasi bilan ochish.
    Agar birorta redirect hop ichki IP yoki taqiqlangan protokolga olib borsa, UnsafeUrlError ko'taradi!
    """
    return await safe_resolve_redirects(
        url,
        headers=DEFAULT_HEADERS,
        max_redirects=max_redirects,
        timeout_sec=8.0,
    )


async def detect_url(raw_url: str, resolve_redirects: bool = True) -> DetectedLink:
    """
    Havolani to'liq tahlil qiladi:
    1. Boshlang'ich URL sintaksisini tekshiradi (UnsafeUrlError bo'lsa darhol rad etadi).
    2. Qisqa havola bo'lsa hop-by-hop redirect ochadi va har bir qadamni tekshiradi.
    3. Platforma va kontent turini aniqlaydi va xavfsiz normalizatsiya qiladi.
    """
    cleaned = validate_public_url(raw_url.strip().rstrip(".,)>]}"))
    parsed = urlparse(cleaned)
    raw_host = (parsed.hostname or "").lower()
    raw_path = parsed.path or ""
    is_short = (
        raw_host in SHORTLINK_HOSTS
        or (raw_host.endswith(".reddit.com") and "/s/" in raw_path)
        # Instagram "Ulashish" havolalari: instagram.com/share/<kod> → /reel/... yoki /p/...
        or (
            (raw_host == "instagram.com" or raw_host.endswith(".instagram.com"))
            and raw_path.startswith("/share/")
        )
    )

    resolved = cleaned
    if resolve_redirects and is_short and raw_host != "youtu.be":
        try:
            resolved = await resolve_shortlink(cleaned)
        except UnsafeUrlError:
            raise
        except Exception as e:
            log.debug("Qisqa havolani ochishda ogohlantirish (%s): %s", cleaned[:60], e)
            resolved = cleaned

    # Yakuniy URL ham xavfsiz ommaviy URL ekanini qayta tasdiqlash
    resolved = validate_public_url(resolved)
    platform, hint = classify_url(resolved)
    normalized = normalize_url(resolved, platform)

    return DetectedLink(
        raw_url=cleaned,
        resolved_url=resolved,
        normalized_url=normalized,
        platform=platform,
        content_hint=hint,
        is_shortlink=is_short,
    )
