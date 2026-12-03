"""
Barcha platforma adapterlari uchun umumiy baza klassi va qayta ishlatiladigan yordamchilar.
Barcha HTTP yuklashlar http_safe orqali (SSRF + Redirect + DNS Rebinding himoyasi) bajariladi.
"""
import asyncio
from abc import ABC, abstractmethod
import html
import logging
import re
from pathlib import Path
from typing import Dict, List, Optional, Tuple
from urllib.parse import urlparse

from core.config import MAX_BYTES
from services.downloader.http_safe import (
    DEFAULT_HEADERS,
    safe_download_to_path,
    safe_http_get,
    verify_host_resolves_public,
)
from services.downloader.models import (
    DetectedLink,
    MAX_PHOTO_BYTES,
    MediaItem,
    MediaKind,
    MediaResult,
    Platform,
)
from services.downloader.ytdlp_engine import download_video_file

log = logging.getLogger("adapters.base")

DEFAULT_HTTP_HEADERS = DEFAULT_HEADERS

_META_TAG_RE = re.compile(
    r'<meta\s+[^>]*(?:property|name)=["\']([^"\']+)["\'][^>]*content=["\']([^"\']+)["\']',
    re.IGNORECASE,
)
_META_TAG_REV_RE = re.compile(
    r'<meta\s+[^>]*content=["\']([^"\']+)["\'][^>]*(?:property|name)=["\']([^"\']+)["\']',
    re.IGNORECASE,
)

PRIVATE_ERROR_MARKERS = (
    "private",
    "login required",
    "sign in",
    "logged-in",
    "not available",
    "account is private",
    "cookies",
    "authentication",
)


def is_private_or_auth_error(err: Exception) -> bool:
    low = str(err).lower()
    return any(m in low for m in PRIVATE_ERROR_MARKERS)


async def download_http_file(
    url: str,
    dest_path: Path,
    headers: Optional[Dict[str, str]] = None,
    max_bytes: Optional[int] = None,
    expected_prefix: Optional[str] = None,
) -> Path:
    """
    Ommaviy HTTP havoladan rasm yoki video faylni xavfsiz yuklab olish.
    Rasm uchun Telegram 10 MB (MAX_PHOTO_BYTES), video uchun 49 MB (MAX_BYTES) chegarasi qo'llanadi.
    """
    effective_limit = max_bytes
    if effective_limit is None:
        effective_limit = MAX_PHOTO_BYTES if expected_prefix == "image" else MAX_BYTES

    return await safe_download_to_path(
        url=url,
        dest_path=dest_path,
        max_bytes=effective_limit,
        headers=headers,
        expected_prefix=expected_prefix,
        min_bytes=1024,
        max_redirects=5,
        timeout_sec=40.0,
    )


async def fetch_public_og_meta(url: str, headers: Optional[Dict[str, str]] = None) -> Dict[str, List[str]]:
    """Faqat ochiq sahifadan OpenGraph (og:image, og:video, og:title) metama'lumotlarini xavfsiz o'qish."""
    try:
        async with safe_http_get(url, headers=headers, timeout_sec=12.0, max_redirects=5) as (resp, _):
            if resp.status != 200:
                return {}
            # Sahifa HTML ini 2 MB bilan cheklash (xotira himoyasi)
            raw = await resp.content.read(2 * 1024 * 1024)
            page = raw.decode("utf-8", errors="ignore")
    except Exception as e:
        log.debug("OG meta o'qishda xato (%s): %s", url[:60], e)
        return {}

    meta: Dict[str, List[str]] = {}
    for prop, content in _META_TAG_RE.findall(page):
        meta.setdefault(prop.lower(), []).append(html.unescape(content.strip()))
    for content, prop in _META_TAG_REV_RE.findall(page):
        val = html.unescape(content.strip())
        bucket = meta.setdefault(prop.lower(), [])
        if val not in bucket:
            bucket.append(val)
    return meta


def guess_image_ext(url: str) -> str:
    path = urlparse(url).path.lower()
    for ext in (".jpg", ".jpeg", ".png", ".webp"):
        if path.endswith(ext):
            return ".jpg" if ext == ".jpeg" else ext
    return ".jpg"


class BaseMediaAdapter(ABC):
    """Har bir platforma adapteri amal qiladigan umumiy interfeys."""

    platforms: Tuple[Platform, ...] = ()

    def supports(self, link: DetectedLink) -> bool:
        return link.platform in self.platforms

    @abstractmethod
    async def download(self, link: DetectedLink, workdir: Path) -> MediaResult:
        """Havoladan media (video, rasm yoki carousel) yuklab MediaResult qaytaradi."""

    async def _download_video_ytdlp(
        self,
        link: DetectedLink,
        workdir: Path,
        supports_music: bool = True,
        supports_round: bool = True,
    ) -> MediaResult:
        """Umumiy yt-dlp video yuklash yordamchisi (tarmoqdan oldin DNS global IP tekshiruvi bilan)."""
        await verify_host_resolves_public(link.normalized_url)
        info, video_path, width, height, duration = await asyncio.to_thread(
            download_video_file, link.normalized_url, workdir
        )
        return MediaResult(
            platform=link.platform,
            kind=MediaKind.VIDEO,
            items=[
                MediaItem(
                    kind=MediaKind.VIDEO,
                    path=video_path,
                    width=width,
                    height=height,
                    duration=duration,
                )
            ],
            title=str(info.get("title") or ""),
            original_url=link.normalized_url,
            supports_music_extract=supports_music,
            supports_round_video=supports_round,
        )
