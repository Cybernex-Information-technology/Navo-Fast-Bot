"""
Platforma adapterlari reyestri (Adapter Registry).
Faqat ruxsat etilgan 9 ta platforma adapterlariga yo'naltiradi;
Platform.UNKNOWN havolalarini yt-dlp generic extractor'ga o'tkazmaydi!
Yuklab olishdan oldin URL + DNS global IP tekshiruvini amalga oshiradi.
"""
import logging
from pathlib import Path
from typing import Dict, List, Optional

from services.downloader.adapters import (
    BaseMediaAdapter,
    InstagramAdapter,
    SocialMediaAdapter,
    TelegramPublicAdapter,
    TikTokAdapter,
    YouTubeAdapter,
)
from services.downloader.http_safe import (
    UnsafeUrlError,
    validate_public_url,
)
from services.downloader.models import (
    DetectedLink,
    MediaResult,
    Platform,
    UnsupportedContentError,
)

log = logging.getLogger("adapter_registry")

PLATFORM_LABELS: Dict[Platform, str] = {
    Platform.INSTAGRAM: "Instagram",
    Platform.TIKTOK: "TikTok",
    Platform.YOUTUBE: "YouTube",
    Platform.FACEBOOK: "Facebook",
    Platform.TWITTER: "X (Twitter)",
    Platform.PINTEREST: "Pinterest",
    Platform.THREADS: "Threads",
    Platform.REDDIT: "Reddit",
    Platform.TELEGRAM: "Telegram",
    Platform.UNKNOWN: "Noma'lum",
}


def get_platform_label(platform: Platform) -> str:
    return PLATFORM_LABELS.get(platform, "Media")


class AdapterRegistry:
    """Barcha ruxsat etilgan platforma adapterlarini boshqaruvchi markaziy dispetcher."""

    def __init__(self) -> None:
        self._adapters: List[BaseMediaAdapter] = [
            InstagramAdapter(),
            TikTokAdapter(),
            YouTubeAdapter(),
            SocialMediaAdapter(),
            TelegramPublicAdapter(),
        ]

    def get_adapter(self, link: DetectedLink) -> Optional[BaseMediaAdapter]:
        for adapter in self._adapters:
            if adapter.supports(link):
                return adapter
        return None

    async def download(self, link: DetectedLink, workdir: Path) -> MediaResult:
        # 1. Faqat ruxsat etilgan 9 ta platforma (Platform.UNKNOWN qat'iyan rad etiladi!)
        adapter = self.get_adapter(link)
        if adapter is None or link.platform == Platform.UNKNOWN:
            raise UnsupportedContentError(
                "ℹ️ Bu havola qo'llab-quvvatlanadigan platformalar ro'yxatida emas.\n\n"
                "✅ Qo'llab-quvvatlanadigan platformalar:\n"
                "Instagram, TikTok, YouTube, Facebook, X (Twitter), Pinterest, Threads, Reddit va ochiq Telegram kanallar.",
                reason="unsupported_platform",
            )

        # 2. URL sintaksis tekshiruvi (DNS tekshiruvi har bir tarmoq/yt-dlp chaqiruvida bajariladi)
        try:
            validate_public_url(link.normalized_url)
        except UnsafeUrlError as ue:
            log.warning("Xavfsizlik tekshiruvidan o'tmadi: %s", ue)
            raise UnsupportedContentError(
                "⚠️ Bu havola xavfsizlik tekshiruvidan o'tmadi va rad etildi.",
                reason="unsafe_url_blocked",
            )

        log.info(
            "Adapter tanlandi: platform=%s hint=%s adapter=%s url=%s",
            link.platform.value,
            link.content_hint.value,
            adapter.__class__.__name__,
            link.normalized_url[:100],
        )
        return await adapter.download(link, workdir)


default_registry = AdapterRegistry()
