"""
Universal Media Handler (9 platforma: Instagram, TikTok, YouTube, Facebook,
X/Twitter, Pinterest, Threads, Reddit, Telegram ochiq postlar).
- Avtomatik havola va platforma aniqlash (Universal Link Router + SSRF himoya)
- Video (50 MB), Rasm (10 MB / >10 MB document) va Carousel/Albom (send_media_group)
- PostgreSQL kesh (video, photo, carousel, video_note)
- Ko'p foydalanuvchili barqarorlik (per-user rate limit + alohida Download/FFmpeg semaphore)
"""
import asyncio
import time
import logging
import re
import uuid
from typing import Dict, List, Optional

from aiogram import Bot, F, Router
from aiogram.types import (
    CallbackQuery,
    FSInputFile,
    InputMediaPhoto,
    InputMediaVideo,
    Message,
)
import yt_dlp

from core.config import (
    BOT_USERNAME,
    CONCURRENCY_LIMIT,
    MAX_BYTES,
)
from core.database import Database
from core.fun_phrases import FUN_PHRASES, get_random_phrase
from services.bot.keyboards.inline import make_media_keyboard, make_promo_keyboard
from services.bot.utils import (
    UserRateLimiter,
    safe_delete_message,
    safe_edit_text,
)
from services.downloader.cleaner import temporary_directory
from services.downloader.http_safe import UnsafeUrlError
from services.downloader.media_probe import make_round_video_note
from services.downloader.models import (
    DetectedLink,
    MAX_PHOTO_BYTES,
    MediaKind,
    MediaResult,
    UnsupportedContentError,
)
from services.downloader.registry import default_registry, get_platform_label
from services.downloader.url_detector import detect_url, is_safe_public_url
from services.downloader.ytdlp_engine import download_video_file

log = logging.getLogger("media_handler")
router = Router(name="media")

URL_REGEX = re.compile(r"https?://\S+")

# Tarmoq yuklashlari va CPU-og'ir FFmpeg vazifalari uchun alohida semaphore'lar
DOWNLOAD_SEMAPHORE = asyncio.Semaphore(CONCURRENCY_LIMIT)
FFMPEG_SEMAPHORE = asyncio.Semaphore(max(2, CONCURRENCY_LIMIT // 2))

# Per-user rate limiter (bir foydalanuvchi parallel max 2 ta so'rov + 1.5s interval)
USER_LIMITER = UserRateLimiter(max_active=2, min_interval=1.5)

THANKS = "🙏 Bizni tanlaganingiz uchun rahmat!"
CAPTION = f"📥 {BOT_USERNAME} orqali yuqori sifatda yuklab olindi\n{THANKS}"
PHOTO_CAPTION = f"🖼 {BOT_USERNAME} orqali yuklab olindi\n{THANKS}"


async def animate_progress(status_msg: Message, task: asyncio.Task, prefix: str = ""):
    """Foydalanuvchiga yuklash jarayoni statusini jonli ko'rsatib turish."""
    idx = 0
    while not task.done():
        await asyncio.wait({task}, timeout=3.2)
        if task.done():
            break
        idx += 1
        phrase = FUN_PHRASES[idx % len(FUN_PHRASES)]
        text = f"{prefix}\n{phrase}" if prefix else phrase
        await safe_edit_text(status_msg, text)


@router.message(F.text)
async def on_text_message(message: Message):
    text = message.text.strip()
    if text.startswith("/"):
        return

    match = URL_REGEX.search(text)
    if match:
        raw_url = match.group(0)
        if not is_safe_public_url(raw_url):
            await message.answer("⚠️ Noto'g'ri yoki ruxsat etilmagan havola yuborildi.")
            return
        await process_universal_download(message, raw_url)
    elif 2 <= len(text) <= 120:
        from services.bot.handlers.music import process_music_search
        await process_music_search(message, text)


async def _try_send_from_cache(message: Message, url: str, platform_value: str) -> bool:
    """Video, rasm yoki carousel albom keshda bo'lsa, darhol Telegram file_id orqali yuborish."""
    # 1. Video keshi
    cached_vid = await Database.get_cached_media(url, "video")
    if cached_vid and cached_vid[0]:
        file_id, _ = cached_vid
        button_key = uuid.uuid4().hex[:12]
        await Database.save_button_data(button_key, {"url": url, "platform": platform_value})
        try:
            await message.answer_video(
                video=file_id,
                caption=CAPTION,
                reply_markup=make_media_keyboard(button_key=button_key),
                supports_streaming=True,
            )
            await Database.increment_user_downloads(message.from_user.id, "video")
            return True
        except Exception as e:
            log.warning("Keshdagi video file_id yuborilmadi: %s", e)

    # 2. Rasm keshi
    cached_photo = await Database.get_cached_media(url, "photo")
    if cached_photo and cached_photo[0]:
        file_id, _ = cached_photo
        try:
            await message.answer_photo(
                photo=file_id,
                caption=PHOTO_CAPTION,
                reply_markup=make_promo_keyboard(),
            )
            await Database.increment_user_downloads(message.from_user.id, "photo")
            return True
        except Exception as e:
            log.warning("Keshdagi photo file_id yuborilmadi: %s", e)

    # 3. Carousel / Albom keshi
    cached_carousel = await Database.get_cached_media(url, "carousel")
    if cached_carousel:
        _, extra = cached_carousel
        cached_items = (extra or {}).get("items", [])
        if cached_items:
            try:
                await _send_cached_media_groups(message, cached_items)
                await Database.increment_user_downloads(message.from_user.id, "carousel")
                return True
            except Exception as e:
                log.warning("Keshdagi carousel yuborilmadi: %s", e)

    return False


async def _send_cached_media_groups(message: Message, cached_items: List[Dict[str, str]]) -> None:
    """Keshdagi file_id ro'yxatini 10 tadan bo'lib media_group ko'rinishida yuborish."""
    for chunk_idx in range(0, len(cached_items), 10):
        chunk = cached_items[chunk_idx:chunk_idx + 10]
        group = []
        for idx, item in enumerate(chunk):
            cap = PHOTO_CAPTION if (chunk_idx == 0 and idx == 0) else None
            if item.get("kind") == "video":
                group.append(InputMediaVideo(media=item["file_id"], caption=cap, supports_streaming=True))
            else:
                group.append(InputMediaPhoto(media=item["file_id"], caption=cap))
        if group:
            await message.answer_media_group(media=group)


async def _send_media_result(
    message: Message,
    result: MediaResult,
    url: str,
    button_key: Optional[str] = None,
) -> None:
    """
    MediaResult ni Telegram Bot API limitlariga (video 50 MB, photo 10 MB, media_group 10 ta)
    qat'iy moslab yuborish va PostgreSQL ga keshlash.
    """
    items = result.items
    if not items:
        raise RuntimeError("Yuboriladigan media fayllar topilmadi.")

    # 1. Bitta video
    if result.kind == MediaKind.VIDEO or (len(items) == 1 and items[0].kind == MediaKind.VIDEO):
        item = items[0]
        file_size = item.path.stat().st_size
        if file_size > MAX_BYTES:
            raise UnsupportedContentError(
                "😕 Video hajmi Telegram bot limitidan (50 MB) oshib ketdi.\n"
                "Iltimos, qisqaroq video havolasini yuboring.",
                reason="video_exceeds_50mb",
            )

        needs_buttons = result.supports_music_extract or result.supports_round_video
        if needs_buttons:
            key = button_key or uuid.uuid4().hex[:12]
            await Database.save_button_data(key, {"url": url, "platform": result.platform.value})
            keyboard = make_media_keyboard(button_key=key)
        else:
            keyboard = make_promo_keyboard()

        sent_msg = await message.answer_video(
            video=FSInputFile(item.path),
            caption=CAPTION,
            reply_markup=keyboard,
            width=item.width,
            height=item.height,
            duration=item.duration,
            supports_streaming=True,
        )
        if sent_msg.video:
            await Database.set_cached_media(
                url=url,
                media_type="video",
                file_id=sent_msg.video.file_id,
                title=result.title,
            )
        await Database.increment_user_downloads(message.from_user.id, "video")
        return

    # 2. Bitta rasm (Telegram sendPhoto limiti 10 MB; 10..49 MB bo'lsa hujjat sifatida yuboriladi)
    if result.kind == MediaKind.PHOTO or (len(items) == 1 and items[0].kind == MediaKind.PHOTO):
        item = items[0]
        file_size = item.path.stat().st_size
        if file_size > MAX_BYTES:
            raise UnsupportedContentError(
                "😕 Rasm fayli hajmi Telegram bot limitidan (50 MB) oshib ketdi.",
                reason="photo_exceeds_50mb",
            )

        if file_size > MAX_PHOTO_BYTES:
            await message.answer_document(
                document=FSInputFile(item.path),
                caption=PHOTO_CAPTION,
                reply_markup=make_promo_keyboard(),
            )
            await Database.increment_user_downloads(message.from_user.id, "photo")
            return

        sent_msg = await message.answer_photo(
            photo=FSInputFile(item.path),
            caption=PHOTO_CAPTION,
            reply_markup=make_promo_keyboard(),
        )
        if sent_msg.photo:
            await Database.set_cached_media(
                url=url,
                media_type="photo",
                file_id=sent_msg.photo[-1].file_id,
                title=result.title,
            )
        await Database.increment_user_downloads(message.from_user.id, "photo")
        return

    # 3. Carousel / Albom (har bir element Telegram 50 MB / 10 MB limitiga tekshiriladi)
    valid_items = []
    for item in items:
        size = item.path.stat().st_size
        if item.kind == MediaKind.VIDEO and size <= MAX_BYTES:
            valid_items.append(item)
        elif item.kind == MediaKind.PHOTO and size <= MAX_PHOTO_BYTES:
            valid_items.append(item)
        else:
            log.warning("Carousel elementi limitdan oshdi (%s, %d bayt) — o'tkazib yuborildi", item.kind.value, size)

    if not valid_items:
        raise UnsupportedContentError(
            "😕 Albomdagi fayllar hajmi Telegram bot limitidan (rasm 10 MB / video 50 MB) oshib ketdi.",
            reason="carousel_items_oversized",
        )

    cached_entries: List[Dict[str, str]] = []
    for chunk_idx in range(0, len(valid_items), 10):
        chunk = valid_items[chunk_idx:chunk_idx + 10]
        media_group = []
        for idx, item in enumerate(chunk):
            cap = PHOTO_CAPTION if (chunk_idx == 0 and idx == 0) else None
            if item.kind == MediaKind.VIDEO:
                media_group.append(
                    InputMediaVideo(
                        media=FSInputFile(item.path),
                        caption=cap,
                        width=item.width,
                        height=item.height,
                        duration=item.duration,
                        supports_streaming=True,
                    )
                )
            else:
                media_group.append(InputMediaPhoto(media=FSInputFile(item.path), caption=cap))

        sent_msgs = await message.answer_media_group(media=media_group)
        for m in sent_msgs:
            if m.video:
                cached_entries.append({"kind": "video", "file_id": m.video.file_id})
            elif m.photo:
                cached_entries.append({"kind": "photo", "file_id": m.photo[-1].file_id})

    if cached_entries:
        await Database.set_cached_media(
            url=url,
            media_type="carousel",
            file_id=cached_entries[0]["file_id"],
            title=result.title,
            extra={"items": cached_entries},
        )
    await Database.increment_user_downloads(message.from_user.id, "carousel")


async def process_universal_download(message: Message, raw_url: str):
    """Universal Link Router orqali istalgan ruxsat etilgan platformadan media yuklab berish."""
    user_id = message.from_user.id
    allowed, reason_msg = USER_LIMITER.acquire(user_id)
    if not allowed:
        await message.answer(reason_msg)
        return

    status: Optional[Message] = None
    try:
        # 1. Havolani tahlil qilish (SSRF-xavfsiz redirect + platforma + kontent turi)
        link: DetectedLink = await detect_url(raw_url, resolve_redirects=True)
        url = link.normalized_url
        platform_label = get_platform_label(link.platform)

        # 2. Keshni tekshirish (faqat keshda bo'lsa darhol yuboradi)
        if await _try_send_from_cache(message, url, link.platform.value):
            return

        # 3. Yangitdan yuklab olish
        status_prefix = f"📥 {platform_label} dan yuklanmoqda..."
        status = await message.answer(f"{status_prefix}\n{get_random_phrase()}")

        with temporary_directory("navo_media_") as workdir:
            async def _download_job() -> MediaResult:
                async with DOWNLOAD_SEMAPHORE:
                    return await asyncio.wait_for(
                        default_registry.download(link, workdir),
                        timeout=120.0,
                    )

            started = time.monotonic()
            job_task = asyncio.create_task(_download_job())
            await animate_progress(status, job_task, prefix=status_prefix)
            result = await job_task
            log.info("⏱ %s yuklandi: %.1f s (%s)", platform_label, time.monotonic() - started, url[:80])

            await _send_media_result(message, result, url)
            await safe_delete_message(status)

    except UnsafeUrlError as ue:
        log.warning("Xavfsiz bo'lmagan havola bloklandi: %s", ue)
        await safe_edit_text(
            status,
            "⚠️ Bu havola xavfsizlik tekshiruvidan o'tmadi va rad etildi.",
            fallback_message=message,
        )
    except UnsupportedContentError as uce:
        log.info("Qo'llab-quvvatlanmagan/cheklangan kontent (%s): %s", uce.reason, raw_url[:80])
        await safe_edit_text(status, uce.user_message, fallback_message=message)
    except asyncio.TimeoutError:
        log.warning("Yuklash vaqti tugadi (timeout): %s", raw_url[:80])
        await safe_edit_text(
            status,
            "⏱ Yuklash juda uzoq davom etdi (timeout). Birozdan so'ng qayta urinib ko'ring.",
            fallback_message=message,
        )
    except yt_dlp.utils.DownloadError as de:
        log.warning("yt-dlp yuklab ololmadi (%s): %s", raw_url[:80], de)
        await safe_edit_text(
            status,
            "😕 Bu havoladan media yuklab bo'lmadi.\n"
            "Havola to'g'riligini yoki profil yopiq (private) emasligini tekshiring.",
            fallback_message=message,
        )
    except Exception as e:
        log.exception("Kutilmagan media yuklash xatosi (%s): %s", raw_url[:80], e)
        await safe_edit_text(
            status,
            "⚠️ Xatolik yuz berdi. Birozdan so'ng qayta urinib ko'ring.",
            fallback_message=message,
        )
    finally:
        USER_LIMITER.release(user_id)


@router.callback_query(F.data.startswith("dl_round:"))
async def on_make_round_video(call: CallbackQuery, bot: Bot):
    """
    Videoni Telegram Dumaloq video (Teleskop / Video Note / Krujochek) qilib berish.
    Alohida FFMPEG_SEMAPHORE bilan ishlaydi (boshqa yuklashlarni sekinlashtirmaydi).
    """
    await call.answer()
    key = call.data.split(":", 1)[1]
    data = await Database.get_button_data(key)
    if not data or "url" not in data:
        await call.message.answer("⌛ Bu havola eskirgan, videoni botga qaytadan yuboring.")
        return

    url = data["url"]

    cached_round = await Database.get_cached_media(url, "video_note")
    if cached_round:
        file_id, _ = cached_round
        if file_id:
            try:
                await bot.send_video_note(chat_id=call.message.chat.id, video_note=file_id)
                await Database.increment_user_downloads(call.from_user.id, "round_video")
                return
            except Exception as e:
                log.warning("Keshdagi video_note yuborilmadi: %s", e)

    user_id = call.from_user.id
    allowed, reason_msg = USER_LIMITER.acquire(user_id)
    if not allowed:
        await call.message.answer(reason_msg)
        return

    status = await call.message.answer("🔄 Dumaloq video (Teleskop) tayyorlanmoqda...")
    try:
        with temporary_directory("navo_round_") as workdir:
            async with DOWNLOAD_SEMAPHORE:
                _, vid_path, _, _, _ = await asyncio.to_thread(download_video_file, url, workdir)
            async with FFMPEG_SEMAPHORE:
                out_round = workdir / "round_note.mp4"
                await asyncio.to_thread(make_round_video_note, vid_path, out_round)

            if out_round.stat().st_size > MAX_BYTES:
                await safe_edit_text(
                    status,
                    "😕 Dumaloq video hajmi Telegram limitidan oshib ketdi.",
                    fallback_message=call.message,
                )
                return

            sent_note = await bot.send_video_note(
                chat_id=call.message.chat.id,
                video_note=FSInputFile(out_round),
                length=480,
            )

            if sent_note.video_note:
                await Database.set_cached_media(
                    url=url,
                    media_type="video_note",
                    file_id=sent_note.video_note.file_id,
                )

            await Database.increment_user_downloads(call.from_user.id, "round_video")
            await safe_delete_message(status)

    except Exception as e:
        log.exception("Dumaloq video tayyorlashda xatolik: %s", e)
        await safe_edit_text(
            status,
            "⚠️ Dumaloq video tayyorlashda xatolik yuz berdi.",
            fallback_message=call.message,
        )
    finally:
        USER_LIMITER.release(user_id)
