"""
Instagram adapteri:
- Reels va video postlar — yt-dlp (cookie bo'lsa DASH orqali eng tiniq 1080p video+audio birlashtiriladi)
- Rasmli postlar va albomlar (carousel, 20 tagacha element) — gallery-dl
- Stories va Highlights — gallery-dl + cookie (Instagram ularni faqat tizimga kirgan holda beradi)
- Zaxira: ochiq postning OpenGraph rasmi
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
from services.downloader.adapters.instagram_gdl import (
    GalleryDLError,
    fetch_instagram_media,
    has_instagram_cookies,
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

NEEDS_LOGIN_MESSAGE = (
    "🔒 Bu Instagram kontenti faqat tizimga kirgan holda ochiladi "
    "(yopiq profil, story yoki highlight).\n"
    "Bot faqat ochiq profillardagi kontentni yuklab beradi."
)
STORIES_DISABLED_MESSAGE = (
    "ℹ️ Instagram Stories va Highlights yuklash hozircha sozlanmagan.\n"
    "Ochiq Reels, video va rasmli postlarni yuklab olishingiz mumkin."
)


def _result_from_items(link: DetectedLink, items, title: str = "") -> MediaResult:
    single_video = len(items) == 1 and items[0].kind == MediaKind.VIDEO
    if len(items) == 1:
        kind = items[0].kind
    else:
        kind = MediaKind.CAROUSEL
    return MediaResult(
        platform=Platform.INSTAGRAM,
        kind=kind,
        items=list(items),
        title=title,
        original_url=link.normalized_url,
        supports_music_extract=single_video,
        supports_round_video=single_video,
    )


class InstagramAdapter(BaseMediaAdapter):
    platforms = (Platform.INSTAGRAM,)

    async def download(self, link: DetectedLink, workdir: Path) -> MediaResult:
        # 1. Stories va Highlights — faqat cookie (tizimga kirgan akkaunt) bilan
        if link.content_hint in (ContentHint.STORY, ContentHint.HIGHLIGHT):
            if not has_instagram_cookies():
                raise UnsupportedContentError(
                    STORIES_DISABLED_MESSAGE,
                    reason=f"instagram_{link.content_hint.value}_no_cookies",
                )
            try:
                items = await fetch_instagram_media(link.normalized_url, workdir)
                return _result_from_items(link, items)
            except GalleryDLError as e:
                log.warning("Instagram story/highlight yuklanmadi: %s", e)
                raise UnsupportedContentError(
                    "😕 Story yoki highlight topilmadi.\n"
                    "Story 24 soatdan keyin o'chadi; profil yopiq bo'lsa ham yuklab bo'lmaydi.",
                    reason=f"instagram_{link.content_hint.value}_failed",
                )

        # 2. Reels / video post — yt-dlp (eng yuqori sifat)
        ytdlp_err: Exception
        try:
            return await self._download_video_ytdlp(
                link,
                workdir,
                supports_music=True,
                supports_round=True,
            )
        except Exception as e:
            ytdlp_err = e
            log.info("Instagram yt-dlp urinishi natija bermadi (%s): %s", link.content_hint.value, e)

        # 3. Rasmli post / albom (carousel) — gallery-dl
        gdl_auth_required = False
        try:
            items = await fetch_instagram_media(link.normalized_url, workdir)
            return _result_from_items(link, items)
        except GalleryDLError as e:
            gdl_auth_required = e.auth_required
            log.info("Instagram gallery-dl urinishi natija bermadi: %s", e)
        except Exception as e:
            log.warning("Instagram gallery-dl kutilmagan xato: %s", e)

        # 4. Zaxira: ochiq postning OpenGraph rasmi
        if link.content_hint in (ContentHint.POST, ContentHint.PHOTO, ContentHint.UNKNOWN):
            meta = await fetch_public_og_meta(link.normalized_url)
            og_images = [
                u for u in meta.get("og:image", [])
                if u.startswith("http") and "static.cdninstagram.com/rsrc.php" not in u
            ]
            if og_images:
                img_url = og_images[0]
                img_path = workdir / f"ig_photo{guess_image_ext(img_url)}"
                try:
                    await download_http_file(img_url, img_path, expected_prefix="image")
                    title = (meta.get("og:title") or [""])[0]
                    return _result_from_items(
                        link, [MediaItem(kind=MediaKind.PHOTO, path=img_path)], title=title
                    )
                except Exception as img_err:
                    log.warning("Instagram ochiq rasmni yuklashda xato: %s", img_err)

        if is_private_or_auth_error(ytdlp_err) or gdl_auth_required:
            raise UnsupportedContentError(NEEDS_LOGIN_MESSAGE, reason="instagram_private_or_login")
        raise ytdlp_err
