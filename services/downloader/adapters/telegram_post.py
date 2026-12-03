"""
Telegram ochiq kanal postlari adapteri (https://t.me/<channel>/<post_id>).
Faqat ochiq (public) kanallardan rasm, albom (carousel) va video yuklaydi.
Yopiq kanallar (t.me/c/... yoki taklif havolalari) xavfsiz rad etiladi.
"""
import html
import logging
import re
from pathlib import Path
from typing import List
from urllib.parse import urlparse

from services.downloader.adapters.base import (
    BaseMediaAdapter,
    DEFAULT_HTTP_HEADERS,
    download_http_file,
    guess_image_ext,
)
from services.downloader.http_safe import safe_http_get
from services.downloader.models import (
    ContentHint,
    DetectedLink,
    MediaItem,
    MediaKind,
    MediaResult,
    Platform,
    UnsupportedContentError,
)

log = logging.getLogger("adapters.telegram")

_TG_PHOTO_RE = re.compile(
    r"tgme_widget_message_photo_wrap[^>]+style=\"[^\"]*background-image:url\('([^']+)'\)",
    re.IGNORECASE,
)


class TelegramPublicAdapter(BaseMediaAdapter):
    platforms = (Platform.TELEGRAM,)

    async def download(self, link: DetectedLink, workdir: Path) -> MediaResult:
        if link.content_hint == ContentHint.PRIVATE_POST:
            raise UnsupportedContentError(
                "🔒 Bu yopiq (private) Telegram kanali yoki guruhi havolasi.\n"
                "Bot faqat ochiq (public) Telegram kanallaridagi postlarni yuklab beradi.",
                reason="telegram_private_channel",
            )

        parsed = urlparse(link.normalized_url)
        parts = [p for p in parsed.path.split("/") if p]
        if len(parts) < 2 or not parts[-1].isdigit():
            raise UnsupportedContentError(
                "ℹ️ Telegram post havolasi to'liq emas (masalan: https://t.me/kanal_nomi/123).",
                reason="telegram_not_a_post",
            )

        channel, post_id = parts[-2], parts[-1]
        embed_url = f"https://t.me/{channel}/{post_id}?embed=1&mode=tme"

        # 1. Avval video embed borligini yt-dlp orqali tekshirish
        try:
            return await self._download_video_ytdlp(
                link,
                workdir,
                supports_music=True,
                supports_round=True,
            )
        except Exception as yt_err:
            log.debug("Telegram postda video topilmadi, ochiq rasmlar tekshiriladi: %s", yt_err)

        # 2. Ochiq embed HTML sahifasidan rasm / albom (carousel) ajratib olish
        try:
            async with safe_http_get(embed_url, headers=DEFAULT_HTTP_HEADERS, timeout_sec=12.0, max_redirects=3) as (resp, _):
                if resp.status != 200:
                    raise RuntimeError(f"Telegram embed HTTP {resp.status}")
                raw = await resp.content.read(2 * 1024 * 1024)
                page = raw.decode("utf-8", errors="ignore")
        except Exception as e:
            log.warning("Telegram ochiq post sahifasini o'qishda xato: %s", e)
            raise UnsupportedContentError(
                "😕 Bu Telegram postini ochib bo'lmadi. Kanal ochiq (public) ekanligini tekshiring.",
                reason="telegram_fetch_failed",
            )

        if "tgme_widget_message_error" in page:
            raise UnsupportedContentError(
                "🔒 Bu post topilmadi yoki yopiq kanalga tegishli.",
                reason="telegram_post_unavailable",
            )

        photo_urls = list(dict.fromkeys(html.unescape(u) for u in _TG_PHOTO_RE.findall(page)))
        items: List[MediaItem] = []
        for idx, u in enumerate(photo_urls[:10], 1):
            p = workdir / f"tg_{idx}{guess_image_ext(u)}"
            try:
                await download_http_file(u, p, expected_prefix="image")
                items.append(MediaItem(kind=MediaKind.PHOTO, path=p))
            except Exception as e:
                log.debug("Telegram rasm yuklanmadi (%d): %s", idx, e)

        if not items:
            raise UnsupportedContentError(
                "ℹ️ Bu Telegram postida yuklab olinadigan ochiq rasm yoki video topilmadi.",
                reason="telegram_no_media",
            )

        return MediaResult(
            platform=Platform.TELEGRAM,
            kind=MediaKind.CAROUSEL if len(items) > 1 else MediaKind.PHOTO,
            items=items,
            title=f"@{channel}/{post_id}",
            original_url=link.normalized_url,
        )
