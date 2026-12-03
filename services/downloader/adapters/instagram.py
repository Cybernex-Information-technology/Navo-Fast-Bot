"""
Instagram adapteri:
- Ochiq Reels va Video postlar (/reel/, /p/)
- Ochiq Rasmli postlar (OpenGraph public image fallback)
- Stories va Highlights uchun aniq aniqlash (yopiq akkauntlar qat'iyan rad etiladi)
"""
import logging
from pathlib import Path

from services.downloader.adapters.base import (
    BaseMediaAdapter,
    download_http_file,
    fetch_public_og_meta,
    guess_image_ext,
    is_private_or_auth_error,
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

log = logging.getLogger("adapters.instagram")


class InstagramAdapter(BaseMediaAdapter):
    platforms = (Platform.INSTAGRAM,)

    async def download(self, link: DetectedLink, workdir: Path) -> MediaResult:
        # 1. Stories va Highlights (hozircha 1-bosqichda faqat aniq aniqlanadi, ruxsatsiz kirilmaydi)
        if link.content_hint in (ContentHint.STORY, ContentHint.HIGHLIGHT):
            raise UnsupportedContentError(
                "ℹ️ Instagram Stories va Highlights yuklash funksiyasi keyingi bosqichda "
                "ruxsatli autentifikatsiya bilan yoqiladi.\n"
                "Hozircha ochiq Reels, video va rasmli postlarni yuklab olishingiz mumkin.",
                reason=f"instagram_{link.content_hint.value}_not_enabled",
            )

        # 2. Avval yt-dlp orqali Reels / Video postni yuklash
        try:
            return await self._download_video_ytdlp(
                link,
                workdir,
                supports_music=True,
                supports_round=True,
            )
        except Exception as ytdlp_err:
            log.info("Instagram yt-dlp urinishi natija bermadi (%s): %s", link.content_hint.value, ytdlp_err)

            # 3. Agar /p/ post bo'lsa — ochiq rasmli post bo'lishi mumkin (OpenGraph tekshiruvi)
            if link.content_hint in (ContentHint.POST, ContentHint.PHOTO, ContentHint.UNKNOWN):
                meta = await fetch_public_og_meta(link.normalized_url)
                og_images = [
                    u for u in meta.get("og:image", [])
                    if u.startswith("http") and "static.cdninstagram.com/rsrc.php" not in u
                ]
                if og_images:
                    img_url = og_images[0]
                    ext = guess_image_ext(img_url)
                    img_path = workdir / f"ig_photo{ext}"
                    try:
                        await download_http_file(img_url, img_path, expected_prefix="image")
                        title = (meta.get("og:title") or [""])[0]
                        return MediaResult(
                            platform=Platform.INSTAGRAM,
                            kind=MediaKind.PHOTO,
                            items=[MediaItem(kind=MediaKind.PHOTO, path=img_path)],
                            title=title,
                            original_url=link.normalized_url,
                            supports_music_extract=False,
                            supports_round_video=False,
                        )
                    except Exception as img_err:
                        log.warning("Instagram ochiq rasmni yuklashda xato: %s", img_err)

            if is_private_or_auth_error(ytdlp_err):
                raise UnsupportedContentError(
                    "🔒 Bu Instagram posti yopiq (private) profilga tegishli yoki tizimga kirishni talab qiladi.\n"
                    "Bot faqat ochiq profillardagi kontentni yuklab beradi.",
                    reason="instagram_private_or_login",
                )
            raise ytdlp_err
