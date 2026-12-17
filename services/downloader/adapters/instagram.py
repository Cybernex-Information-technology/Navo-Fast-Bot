"""
Instagram adapteri:
- Reels va video postlar — yt-dlp (cookie bo'lsa DASH orqali eng tiniq 1080p video+audio birlashtiriladi)
- Rasmli postlar va albomlar (carousel, 20 tagacha element) — gallery-dl
- Stories va Highlights — gallery-dl + cookie (Instagram ularni faqat tizimga kirgan holda beradi)
- Zaxira: ochiq postning OpenGraph rasmi
"""
import asyncio
import logging
from pathlib import Path

from services.downloader.adapters.base import (
    BaseMediaAdapter,
    download_http_file,
    fetch_public_og_meta,
    guess_image_ext,
    is_private_or_auth_error,
)
from services.downloader.adapters.instagram_embed import fetch_embed_items
from services.downloader.adapters.instagram_gdl import (
    GalleryDLError,
    fetch_instagram_media,
    has_instagram_cookies,
)
from services.downloader.media_probe import probe_video_dimensions
from services.downloader.ytdlp_engine import extract_instagram_post_media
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
    "😕 Instagram bu postni hozir bermadi.\n"
    "Bu yopiq profil yoki Instagram'ning vaqtinchalik cheklovi bo'lishi mumkin.\n"
    "Ochiq post bo'lsa, birozdan keyin qayta yuborib ko'ring."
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

        # 2. /p/ post: avval tarkibini aniqlash (rasm, karusel yoki video) — cookie'siz ishlaydi
        if link.content_hint in (ContentHint.POST, ContentHint.PHOTO, ContentHint.UNKNOWN):
            try:
                found = await asyncio.wait_for(
                    asyncio.to_thread(extract_instagram_post_media, link.normalized_url), timeout=45
                )
                only_one_video = len(found) == 1 and found[0]["kind"] == "video"
                if found and not only_one_video:
                    items = await self._download_found_items(found[:20], workdir, "ig_post")
                    if items:
                        log.info("Instagram post (yt-dlp xom ma'lumot): %d ta element", len(items))
                        return _result_from_items(link, items)
            except Exception as e:
                log.info("Instagram post tarkibini aniqlab bo'lmadi: %s", e)

        # 3. Reels / video post — yt-dlp (eng yuqori sifat)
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

        # 4. Rasmli post / albom (carousel) — gallery-dl (cookie bo'lsa)
        gdl_auth_required = False
        try:
            items = await fetch_instagram_media(link.normalized_url, workdir)
            return _result_from_items(link, items)
        except GalleryDLError as e:
            gdl_auth_required = e.auth_required
            log.info("Instagram gallery-dl urinishi natija bermadi: %s", e)
        except Exception as e:
            log.warning("Instagram gallery-dl kutilmagan xato: %s", e)

        # 5. Cookie'siz zaxira: ochiq "embed" sahifasidagi rasmlar va karusel elementlari
        try:
            items = await self._download_embed(link, workdir)
            if items:
                return _result_from_items(link, items)
        except Exception as e:
            log.info("Instagram embed urinishi natija bermadi: %s", e)

        # 6. Zaxira: ochiq postning OpenGraph rasmi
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

    async def _download_embed(self, link: DetectedLink, workdir: Path):
        """Embed sahifasidan topilgan rasm/videolarni yuklab olish (20 tagacha)."""
        found = (await fetch_embed_items(link.normalized_url))[:20]
        return await self._download_found_items(found, workdir, "ig_embed") if found else []

    async def _download_found_items(self, found, workdir: Path, subdir: str):
        """[{"kind", "url"}] ro'yxatidagi fayllarni SSRF-himoyali yuklovchi bilan parallel yuklash."""
        target = workdir / subdir
        target.mkdir(exist_ok=True)
        sem = asyncio.Semaphore(4)

        async def _one(idx: int, it):
            is_video = it["kind"] == "video"
            dest = target / f"{idx:03d}{'.mp4' if is_video else guess_image_ext(it['url'])}"
            async with sem:
                try:
                    await download_http_file(it["url"], dest, expected_prefix="video" if is_video else "image")
                except Exception as e:
                    log.warning("Instagram fayli yuklanmadi (%s %d): %s", subdir, idx, e)
                    return None
            if is_video:
                w, h, d = await asyncio.to_thread(probe_video_dimensions, dest)
                return MediaItem(kind=MediaKind.VIDEO, path=dest, width=w, height=h, duration=d)
            return MediaItem(kind=MediaKind.PHOTO, path=dest, width=it.get("width"), height=it.get("height"))

        results = await asyncio.gather(*(_one(i, it) for i, it in enumerate(found, 1)))
        return [r for r in results if r is not None]
