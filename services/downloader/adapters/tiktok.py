"""
TikTok adapteri:
- Ochiq TikTok videolari (suv belgisiz HD video + qo'shiq/dumaloq video tugmalari)
- TikTok /photo/ slayd-shou havolalarini aniqlash
"""
import logging
from pathlib import Path

from services.downloader.adapters.base import (
    BaseMediaAdapter,
    download_http_file,
    fetch_public_og_meta,
    guess_image_ext,
)
from services.downloader.models import (
    ContentHint,
    DetectedLink,
    MediaItem,
    MediaKind,
    MediaResult,
    Platform,
    UnsupportedContentError,
)

log = logging.getLogger("adapters.tiktok")


class TikTokAdapter(BaseMediaAdapter):
    platforms = (Platform.TIKTOK,)

    async def download(self, link: DetectedLink, workdir: Path) -> MediaResult:
        # TikTok /photo/ slideshow bo'lsa
        if link.content_hint == ContentHint.PHOTO:
            meta = await fetch_public_og_meta(link.normalized_url)
            og_images = [u for u in meta.get("og:image", []) if u.startswith("http")]
            if og_images:
                img_path = workdir / f"tt_photo{guess_image_ext(og_images[0])}"
                try:
                    await download_http_file(og_images[0], img_path, expected_prefix="image")
                    return MediaResult(
                        platform=Platform.TIKTOK,
                        kind=MediaKind.PHOTO,
                        items=[MediaItem(kind=MediaKind.PHOTO, path=img_path)],
                        title=(meta.get("og:title") or [""])[0],
                        original_url=link.normalized_url,
                        supports_music_extract=False,
                        supports_round_video=False,
                    )
                except Exception as e:
                    log.warning("TikTok photo yuklashda xato: %s", e)
            raise UnsupportedContentError(
                "ℹ️ Bu TikTok rasmli karusel (Photo Slideshow). Hozircha TikTok videolari to'liq qo'llab-quvvatlanadi.",
                reason="tiktok_photo_slideshow",
            )

        return await self._download_video_ytdlp(
            link,
            workdir,
            supports_music=True,
            supports_round=True,
        )
