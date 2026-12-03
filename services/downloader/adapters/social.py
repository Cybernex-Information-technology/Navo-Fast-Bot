"""
Ijtimoiy tarmoqlar uchun umumiy adapter:
- Facebook (Reels, Watch, Video, ochiq rasmli post)
- X / Twitter (Video tweet, ochiq rasmli tweet)
- Pinterest (Video pin, HD rasm pin, pin.it redirect)
- Threads (threads.net / threads.com ochiq video/rasm post)
- Reddit (Ovozli video post, i.redd.it rasm, multi-image Reddit galereya / carousel)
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
    fetch_public_og_meta,
    guess_image_ext,
    is_private_or_auth_error,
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
from services.downloader.url_detector import is_safe_public_url

log = logging.getLogger("adapters.social")

_PINIMG_SIZE_RE = re.compile(r"https://i\.pinimg\.com/\d+x/")


class SocialMediaAdapter(BaseMediaAdapter):
    platforms = (
        Platform.FACEBOOK,
        Platform.TWITTER,
        Platform.PINTEREST,
        Platform.THREADS,
        Platform.REDDIT,
    )

    async def download(self, link: DetectedLink, workdir: Path) -> MediaResult:
        if link.platform == Platform.REDDIT:
            return await self._download_reddit(link, workdir)
        if link.platform == Platform.PINTEREST:
            return await self._download_pinterest(link, workdir)
        if link.platform == Platform.THREADS:
            return await self._download_threads(link, workdir)
        return await self._download_video_or_og_photo(link, workdir)

    async def _download_video_or_og_photo(self, link: DetectedLink, workdir: Path) -> MediaResult:
        """Facebook va X/Twitter uchun: avval yt-dlp (video), bo'lmasa ochiq og:image (rasm)."""
        try:
            return await self._download_video_ytdlp(
                link,
                workdir,
                supports_music=True,
                supports_round=True,
            )
        except Exception as ytdlp_err:
            log.info("%s yt-dlp xatosi, ochiq rasm tekshiriladi: %s", link.platform.value, ytdlp_err)
            meta = await fetch_public_og_meta(link.normalized_url)
            og_images = [u for u in meta.get("og:image", []) if u.startswith("http")]
            if og_images:
                img_path = workdir / f"{link.platform.value}_photo{guess_image_ext(og_images[0])}"
                try:
                    await download_http_file(og_images[0], img_path, expected_prefix="image")
                    return MediaResult(
                        platform=link.platform,
                        kind=MediaKind.PHOTO,
                        items=[MediaItem(kind=MediaKind.PHOTO, path=img_path)],
                        title=(meta.get("og:title") or [""])[0],
                        original_url=link.normalized_url,
                    )
                except Exception as img_err:
                    log.debug("%s og:image yuklanmadi: %s", link.platform.value, img_err)

            if is_private_or_auth_error(ytdlp_err):
                raise UnsupportedContentError(
                    f"🔒 Bu {link.platform.value.capitalize()} posti yopiq yoki tizimga kirishni talab qiladi.\n"
                    "Bot faqat ochiq (public) postlarni yuklab beradi.",
                    reason=f"{link.platform.value}_private",
                )
            raise ytdlp_err

    async def _download_pinterest(self, link: DetectedLink, workdir: Path) -> MediaResult:
        """Pinterest: video pin bo'lsa yt-dlp, rasm pin bo'lsa original HD rasm."""
        try:
            return await self._download_video_ytdlp(
                link,
                workdir,
                supports_music=False,
                supports_round=True,
            )
        except Exception as ytdlp_err:
            log.info("Pinterest video topilmadi, HD rasm pin tekshiriladi: %s", ytdlp_err)
            meta = await fetch_public_og_meta(link.normalized_url)
            og_images = [u for u in meta.get("og:image", []) if "pinimg.com" in u]
            if og_images:
                img_url = og_images[0]
                # Pinterest kichik preview o'rniga /originals/ HD versiyasini sinab ko'rish
                orig_url = _PINIMG_SIZE_RE.sub("https://i.pinimg.com/originals/", img_url)
                for candidate_url in dict.fromkeys((orig_url, img_url)):
                    img_path = workdir / f"pin{guess_image_ext(candidate_url)}"
                    try:
                        await download_http_file(candidate_url, img_path, expected_prefix="image")
                        return MediaResult(
                            platform=Platform.PINTEREST,
                            kind=MediaKind.PHOTO,
                            items=[MediaItem(kind=MediaKind.PHOTO, path=img_path)],
                            title=(meta.get("og:title") or [""])[0],
                            original_url=link.normalized_url,
                        )
                    except Exception:
                        continue
            raise UnsupportedContentError(
                "😕 Pinterest pinidan media yuklab bo'lmadi. Havola ochiq pin ekanligini tekshiring.",
                reason="pinterest_no_media",
            )

    async def _download_threads(self, link: DetectedLink, workdir: Path) -> MediaResult:
        """Threads (.net / .com): ochiq OpenGraph video/rasm."""
        meta = await fetch_public_og_meta(link.normalized_url)
        og_videos = [u for u in meta.get("og:video", []) + meta.get("og:video:secure_url", []) if u.startswith("http")]
        if og_videos:
            vid_path = workdir / "threads_video.mp4"
            try:
                await download_http_file(og_videos[0], vid_path, expected_prefix="video")
                return MediaResult(
                    platform=Platform.THREADS,
                    kind=MediaKind.VIDEO,
                    items=[MediaItem(kind=MediaKind.VIDEO, path=vid_path)],
                    title=(meta.get("og:title") or [""])[0],
                    original_url=link.normalized_url,
                    supports_music_extract=True,
                    supports_round_video=True,
                )
            except Exception as e:
                log.warning("Threads og:video yuklanmadi: %s", e)

        og_images = [
            u for u in meta.get("og:image", [])
            if u.startswith("http") and "static.cdninstagram.com/rsrc.php" not in u
        ]
        if og_images:
            img_path = workdir / f"threads_photo{guess_image_ext(og_images[0])}"
            try:
                await download_http_file(og_images[0], img_path, expected_prefix="image")
                return MediaResult(
                    platform=Platform.THREADS,
                    kind=MediaKind.PHOTO,
                    items=[MediaItem(kind=MediaKind.PHOTO, path=img_path)],
                    title=(meta.get("og:title") or [""])[0],
                    original_url=link.normalized_url,
                )
            except Exception as e:
                log.warning("Threads og:image yuklanmadi: %s", e)

        raise UnsupportedContentError(
            "ℹ️ Bu Threads postidan ochiq media topilmadi yoki profil yopiq.\n"
            "Threads uchun to'liq carousel/video qo'llab-quvvatlash keyingi bosqichda kengaytiriladi.",
            reason="threads_no_public_media",
        )

    async def _download_reddit(self, link: DetectedLink, workdir: Path) -> MediaResult:
        """Reddit: i.redd.it rasm, multi-image galereya (.json API) va ovozli video (yt-dlp)."""
        # 1. To'g'ridan-to'g'ri i.redd.it rasmi
        if link.content_hint == ContentHint.PHOTO and "i.redd.it" in link.normalized_url.lower():
            img_path = workdir / f"reddit{guess_image_ext(link.normalized_url)}"
            await download_http_file(link.normalized_url, img_path, expected_prefix="image")
            return MediaResult(
                platform=Platform.REDDIT,
                kind=MediaKind.PHOTO,
                items=[MediaItem(kind=MediaKind.PHOTO, path=img_path)],
                original_url=link.normalized_url,
            )

        # 2. Avval yt-dlp (video postlar uchun ovoz+video birlashtiradi)
        try:
            return await self._download_video_ytdlp(
                link,
                workdir,
                supports_music=True,
                supports_round=True,
            )
        except Exception as ytdlp_err:
            log.info("Reddit video topilmadi, rasm/galereya tekshiriladi: %s", ytdlp_err)

        # 3. Ochiq Reddit .json API orqali rasm yoki ko'p rasmli galereyani olish
        parsed = urlparse(link.normalized_url)
        json_url = f"https://www.reddit.com{parsed.path.rstrip('/')}.json"
        if not is_safe_public_url(json_url):
            raise UnsupportedContentError("😕 Reddit havolasi noto'g'ri.", reason="reddit_bad_url")

        headers = dict(DEFAULT_HTTP_HEADERS)
        headers["User-Agent"] = "NavoFastBot/2.0 (public media fetcher)"
        try:
            async with safe_http_get(json_url, headers=headers, timeout_sec=12.0, max_redirects=3) as (resp, _):
                if resp.status != 200:
                    raise RuntimeError(f"Reddit JSON HTTP {resp.status}")
                payload = await resp.json()
        except Exception as e:
            log.warning("Reddit JSON xato: %s", e)
            raise UnsupportedContentError(
                "😕 Bu Reddit postidan media yuklab bo'lmadi.",
                reason="reddit_json_failed",
            )

        post = payload[0]["data"]["children"][0]["data"]
        title = str(post.get("title") or "")
        img_urls: List[str] = []

        # Multi-image gallery (carousel)
        if post.get("is_gallery") and post.get("gallery_data") and post.get("media_metadata"):
            meta_map = post["media_metadata"]
            for entry in post["gallery_data"].get("items", [])[:10]:
                mid = entry.get("media_id")
                m = meta_map.get(mid) or {}
                src = (m.get("s") or {}).get("u") or (m.get("s") or {}).get("gif")
                if src:
                    img_urls.append(html.unescape(src))
        else:
            dest = str(post.get("url_overridden_by_dest") or "")
            if any(dest.lower().endswith(ext) for ext in (".jpg", ".jpeg", ".png", ".webp")):
                img_urls.append(dest)

        items: List[MediaItem] = []
        for idx, u in enumerate(img_urls[:10], 1):
            p = workdir / f"reddit_{idx}{guess_image_ext(u)}"
            try:
                await download_http_file(u, p, expected_prefix="image")
                items.append(MediaItem(kind=MediaKind.PHOTO, path=p))
            except Exception as e:
                log.debug("Reddit galereya rasmi yuklanmadi (%d): %s", idx, e)

        if not items:
            raise UnsupportedContentError(
                "😕 Bu Reddit postida yuklab olinadigan rasm yoki video topilmadi.",
                reason="reddit_no_media",
            )

        return MediaResult(
            platform=Platform.REDDIT,
            kind=MediaKind.CAROUSEL if len(items) > 1 else MediaKind.PHOTO,
            items=items,
            title=title,
            original_url=link.normalized_url,
        )
