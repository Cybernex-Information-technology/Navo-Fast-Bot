"""
Musiqa bilan ishlash bo'limi (@SongFastBot darajasida va undan tezroq):
- Nom yoki ijrochi bo'yicha qidiruv (Hitmotop + YouTube parallel qidiruv, original xitlar ustun)
- Videodan to'liq original MP3 qo'shiqni topib berish (ko'p bosqichli Shazam AI + Hitmotop/YouTube)
- Ovozli xabar (voice) yoki audio/video fayllardan musiqani aniqlash
- Zaxira (failover) tizimi + per-user rate-limit + xavfsiz Telegram status boshqaruvi
"""
import asyncio
import html
import logging
from pathlib import Path
from typing import Any, Dict, Optional

from aiogram import Bot, F, Router
from aiogram.types import CallbackQuery, FSInputFile, Message

from core.config import (
    BOT_USERNAME,
    CONCURRENCY_LIMIT,
    MAX_AUDIO_MINUTES,
    MAX_BYTES,
    TEAM_NAME,
)
from core.database import Database
from core.fun_phrases import FUN_PHRASES
from services.bot.keyboards.inline import make_promo_keyboard
from services.bot.utils import (
    UserRateLimiter,
    safe_delete_message,
    safe_edit_text,
)
from services.downloader.cleaner import temporary_directory
from services.downloader.music_provider import (
    download_hitmotop_mp3,
    download_track_with_fallback,
    find_full_song_candidates,
    make_track_cache_key,
    search_music_tracks,
)
from services.downloader.ytdlp_engine import download_audio_file, is_youtube_url
from services.recognizer.search_service import build_search_response
from services.recognizer.shazam_service import is_generic_audio, recognize_track

log = logging.getLogger("music_handler")
router = Router(name="music")

AUDIO_SEMAPHORE = asyncio.Semaphore(CONCURRENCY_LIMIT)
# Har bir foydalanuvchi uchun alohida musiqa rate-limiter (boshqa foydalanuvchilarga xalaqit bermaydi)
MUSIC_LIMITER = UserRateLimiter(max_active=2, min_interval=1.2)

THANKS = "🙏 Bizni tanlaganingiz uchun rahmat!"
AUDIO_CAPTION = f"🎧 {BOT_USERNAME} orqali yuklab olindi\n{THANKS}"


async def animate_audio_progress(status_msg: Message, task: asyncio.Task):
    """Musiqa yuklanayotganda qiziqarli xabarlar ko'rsatish."""
    idx = 0
    while not task.done():
        await asyncio.wait({task}, timeout=2.8)
        if task.done():
            break
        idx += 1
        await safe_edit_text(status_msg, FUN_PHRASES[idx % len(FUN_PHRASES)])


async def process_music_search(message: Message, query: str):
    """Qo'shiq yoki ijrochi nomi bo'yicha ko'p manbali tezkor qidiruv."""
    user_id = message.from_user.id
    allowed, reason_msg = MUSIC_LIMITER.acquire(user_id)
    if not allowed:
        await message.answer(reason_msg)
        return

    status: Optional[Message] = None
    try:
        status = await message.answer("🔎 Qo'shiq qidirilmoqda...")
        results = await search_music_tracks(query, limit=5)

        if not results:
            await safe_edit_text(
                status,
                "😕 Hech narsa topilmadi.\n"
                "Qo'shiq yoki ijrochi nomini biroz boshqacha yozib ko'ring.",
                fallback_message=message,
            )
            return

        text, keyboard = await build_search_response(query, results)
        await safe_edit_text(
            status,
            text,
            parse_mode="HTML",
            reply_markup=keyboard,
            fallback_message=message,
        )
    except Exception as e:
        log.exception("Qidiruvda xatolik: %s", e)
        await safe_edit_text(
            status,
            "⚠️ Qidirish jarayonida xatolik yuz berdi. Qaytadan urinib ko'ring.",
            fallback_message=message,
        )
    finally:
        MUSIC_LIMITER.release(user_id)


async def send_track_mp3(
    message: Message,
    track: Dict[str, Any],
    user_id: int,
    cache_key_url: Optional[str] = None,
) -> bool:
    """
    Tanlangan qo'shiqning to'liq MP3 faylini yuklab olib yuborish.
    Asosiy manba xato bersa, avtomatik zaxira manbadan yuklaydi.
    """
    url = track.get("url", "")
    title = track.get("title") or ""
    artist = track.get("artist") or ""
    cache_url = cache_key_url or url
    keyboard = make_promo_keyboard()

    # 1. Keshni tekshirish (avval URL bo'yicha, keyin normalizatsiyalangan qo'shiq nomi bo'yicha)
    norm_cache_key = make_track_cache_key(title, artist) if title else ""
    for ck in [k for k in (cache_url, norm_cache_key) if k]:
        cached = await Database.get_cached_media(ck, "audio")
        if cached:
            file_id, extra = cached
            if file_id:
                try:
                    await message.answer_audio(
                        audio=file_id,
                        title=title or (extra.get("title") if extra else None),
                        performer=artist or (extra.get("artist") if extra else None),
                        caption=AUDIO_CAPTION,
                        reply_markup=keyboard,
                    )
                    await Database.increment_user_downloads(user_id, "audio")
                    return True
                except Exception as e:
                    log.warning("Keshdagi audio yuborilmadi (%s): %s", ck, e)

    allowed, reason_msg = MUSIC_LIMITER.acquire(user_id)
    if not allowed:
        await message.answer(reason_msg)
        return False

    # 2. Yuklab olish (failover bilan)
    status: Optional[Message] = None
    try:
        status = await message.answer("⏳ To'liq MP3 qo'shiq yuklanmoqda...")
        with temporary_directory("navo_aud_") as workdir:
            async def _job():
                async with AUDIO_SEMAPHORE:
                    return await download_track_with_fallback(
                        track, workdir, fallback_query=f"{artist} {title}".strip()
                    )

            task = asyncio.create_task(_job())
            await animate_audio_progress(status, task)
            audio_path, meta = await task

            duration = int(meta.get("duration") or track.get("duration") or 0)
            if duration > MAX_AUDIO_MINUTES * 60:
                await safe_edit_text(
                    status,
                    f"😕 Audio davomiyligi juda uzun ({MAX_AUDIO_MINUTES} daqiqadan ko'p).",
                    fallback_message=message,
                )
                return False

            if audio_path.stat().st_size > MAX_BYTES:
                await safe_edit_text(
                    status,
                    "😕 Audio fayl hajmi Telegram bot limitidan (50 MB) oshib ketdi.",
                    fallback_message=message,
                )
                return False

            final_title = title or meta.get("title") or "Musiqa"
            final_artist = artist or meta.get("artist") or TEAM_NAME

            sent_msg = await message.answer_audio(
                audio=FSInputFile(audio_path),
                title=final_title,
                performer=final_artist,
                duration=duration or None,
                caption=AUDIO_CAPTION,
                reply_markup=keyboard,
            )

            # Keshga saqlash (URL hamda normalizatsiyalangan qo'shiq nomi bo'yicha)
            if sent_msg.audio:
                final_norm_key = make_track_cache_key(final_title, final_artist)
                for ck in dict.fromkeys(k for k in (cache_url, final_norm_key) if k):
                    await Database.set_cached_media(
                        url=ck,
                        media_type="audio",
                        file_id=sent_msg.audio.file_id,
                        title=final_title,
                        extra={"title": final_title, "artist": final_artist},
                    )

            await Database.increment_user_downloads(user_id, "audio")
            await safe_delete_message(status)
            return True

    except Exception as e:
        log.exception("MP3 yuklash/yuborishda xato: %s", e)
        await safe_edit_text(
            status,
            "😕 Bu qo'shiqni yuklab bo'lmadi.\n"
            "Iltimos, ro'yxatdan boshqa raqamni tanlang yoki qo'shiq nomini qayta yozing.",
            fallback_message=message,
        )
        return False
    finally:
        MUSIC_LIMITER.release(user_id)


@router.callback_query(F.data.startswith("dl_trk:"))
async def on_pick_search_track(call: CallbackQuery):
    """Qidiruv ro'yxatidan raqam tanlanganda (Hitmotop yoki YouTube, avtomatik failover bilan)."""
    await call.answer()
    key = call.data.split(":", 1)[1]
    data = await Database.get_button_data(key)
    if not data or not data.get("url"):
        await call.message.answer("⌛ Bu qidiruv tugmasi eskirgan, qo'shiq nomini qaytadan yozing.")
        return

    await send_track_mp3(call.message, data, call.from_user.id)


@router.callback_query(F.data.startswith("dl_yt:"))
async def on_pick_youtube_song(call: CallbackQuery):
    """Eski xabarlardagi dl_yt:{video_id} tugmalari bilan to'liq moslik (oEmbed failover bilan)."""
    await call.answer()
    video_id = call.data.split(":", 1)[1]
    track = {
        "source": "youtube",
        "id": video_id,
        "url": f"https://www.youtube.com/watch?v={video_id}",
        "title": "",
        "artist": "",
        "duration": 0,
    }
    await send_track_mp3(call.message, track, call.from_user.id)


@router.callback_query(F.data.startswith("dl_aud:"))
async def on_extract_song_from_video(call: CallbackQuery):
    """
    Video ostidagi «Qo'shiqni yuklab olish (To'liq MP3)» tugmasi bosilganda:
    1. Keshda tayyor to'liq MP3 bo'lsa darhol yuboradi.
    2. YouTube uzun klip bo'lsa qayta yuklamasdan tayyor MP3 ni yuboradi.
    3. Qisqa video/reel bo'lsa Shazam AI orqali aniqlab to'liq original MP3 ni yuklaydi.
    """
    await call.answer()
    key = call.data.split(":", 1)[1]
    data = await Database.get_button_data(key)

    if not data or "url" not in data:
        await call.message.answer("⌛ Bu havola eskirgan, videoni botga qaytadan yuboring.")
        return

    url = data["url"]
    user_id = call.from_user.id
    keyboard = make_promo_keyboard()

    # 1. Keshda bu video uchun tayyor to'liq qo'shiq file_id bormi?
    cached_full = await Database.get_cached_media(url, "full_song_mp3")
    if cached_full:
        file_id, extra = cached_full
        if file_id:
            try:
                await call.message.answer_audio(
                    audio=file_id,
                    title=(extra.get("title") if extra else None),
                    performer=(extra.get("artist") if extra else None),
                    caption=AUDIO_CAPTION,
                    reply_markup=keyboard,
                )
                await Database.increment_user_downloads(user_id, "audio")
                return
            except Exception as e:
                log.warning("Keshdagi full_song_mp3 yuborilmadi: %s", e)

    allowed, reason_msg = MUSIC_LIMITER.acquire(user_id)
    if not allowed:
        await call.message.answer(reason_msg)
        return

    status: Optional[Message] = None
    try:
        status = await call.message.answer("🎧 Videodagi qo'shiq aniqlanmoqda (Shazam AI)...")
        with temporary_directory("navo_shz_") as workdir:
            # 2. Videoning audiosini ajratib olish
            async with AUDIO_SEMAPHORE:
                info, audio_clip = await asyncio.to_thread(download_audio_file, url, workdir)

            # 2.5. YouTube dagi tayyor to'liq qo'shiq/klip bo'lsa (90s..15min), qayta yuklamasdan yuborish
            clip_duration = int(info.get("duration") or 0)
            if is_youtube_url(url) and 90 <= clip_duration <= 900 and audio_clip.stat().st_size <= MAX_BYTES:
                yt_title = info.get("track") or info.get("title") or "Musiqa"
                yt_artist = info.get("artist") or info.get("uploader") or TEAM_NAME
                sent_msg = await call.message.answer_audio(
                    audio=FSInputFile(audio_clip),
                    title=yt_title,
                    performer=yt_artist,
                    duration=clip_duration,
                    caption=AUDIO_CAPTION,
                    reply_markup=keyboard,
                )
                if sent_msg.audio:
                    await Database.set_cached_media(
                        url=url,
                        media_type="full_song_mp3",
                        file_id=sent_msg.audio.file_id,
                        title=yt_title,
                        extra={"title": yt_title, "artist": yt_artist},
                    )
                    norm_k = make_track_cache_key(yt_title, yt_artist)
                    if norm_k:
                        await Database.set_cached_media(
                            url=norm_k,
                            media_type="audio",
                            file_id=sent_msg.audio.file_id,
                            title=yt_title,
                            extra={"title": yt_title, "artist": yt_artist},
                        )
                await Database.increment_user_downloads(user_id, "audio")
                await safe_delete_message(status)
                return

            # 3. Musiqani aniqlash (metama'lumot -> ko'p bosqichli Shazam -> sarlavha)
            recognized = await recognize_track(audio_clip, media_info=info)

            if recognized:
                title, artist = recognized
                clean_artist = artist if not is_generic_audio(artist) else ""
                safe_title = html.escape(title)
                safe_artist = html.escape(clean_artist)
                label = f"{safe_artist} — {safe_title}" if safe_artist else safe_title

                # Avval normalizatsiyalangan qo'shiq nomi keshda bormi tekshirish
                norm_k = make_track_cache_key(title, clean_artist)
                if norm_k:
                    cached_norm = await Database.get_cached_media(norm_k, "audio")
                    if cached_norm and cached_norm[0]:
                        try:
                            await call.message.answer_audio(
                                audio=cached_norm[0],
                                title=title,
                                performer=clean_artist or TEAM_NAME,
                                caption=AUDIO_CAPTION,
                                reply_markup=keyboard,
                            )
                            await Database.set_cached_media(
                                url=url,
                                media_type="full_song_mp3",
                                file_id=cached_norm[0],
                                title=title,
                                extra={"title": title, "artist": clean_artist},
                            )
                            await Database.increment_user_downloads(user_id, "audio")
                            await safe_delete_message(status)
                            return
                        except Exception as e:
                            log.warning("Keshdagi norm audio yuborilmadi: %s", e)

                await safe_edit_text(
                    status,
                    f"✨ <b>Topildi:</b> {label}\n"
                    "🚀 <b>To'liq original MP3 yuklanmoqda...</b>",
                    parse_mode="HTML",
                )

                # 4. Hitmotop + YouTube dan to'liq original MP3 nomzodlarini qidirish
                candidates = await find_full_song_candidates(title, clean_artist)
                log.info("Topilgan to'liq qo'shiq nomzodlari (%s): %d ta", label, len(candidates))

                for idx_c, cand in enumerate(candidates):
                    cand_dir = workdir / f"cand_{idx_c}"
                    cand_dir.mkdir(exist_ok=True)
                    try:
                        async with AUDIO_SEMAPHORE:
                            if cand.get("source") == "hitmotop":
                                full_path = await download_hitmotop_mp3(cand["url"], cand_dir)
                                full_dur = int(cand.get("duration") or 0) or None
                            else:
                                yt_info, full_path = await asyncio.to_thread(
                                    download_audio_file, cand["url"], cand_dir
                                )
                                full_dur = int(yt_info.get("duration") or cand.get("duration") or 0) or None

                        if full_path.stat().st_size > MAX_BYTES:
                            continue

                        sent_msg = await call.message.answer_audio(
                            audio=FSInputFile(full_path),
                            title=title,
                            performer=clean_artist or cand.get("artist") or TEAM_NAME,
                            duration=full_dur,
                            caption=AUDIO_CAPTION,
                            reply_markup=keyboard,
                        )

                        if sent_msg.audio:
                            await Database.set_cached_media(
                                url=url,
                                media_type="full_song_mp3",
                                file_id=sent_msg.audio.file_id,
                                title=title,
                                extra={"title": title, "artist": clean_artist},
                            )
                            if norm_k:
                                await Database.set_cached_media(
                                    url=norm_k,
                                    media_type="audio",
                                    file_id=sent_msg.audio.file_id,
                                    title=title,
                                    extra={"title": title, "artist": clean_artist},
                                )

                        await Database.increment_user_downloads(user_id, "audio")
                        await safe_delete_message(status)
                        return

                    except Exception as cand_err:
                        log.warning(
                            "Nomzod yuklanmadi (%s / %s): %s",
                            cand.get("source"),
                            cand.get("title"),
                            cand_err,
                        )
                        continue

                # Agar Shazam nomi topgan bo'lsa-yu, barcha manbalardan yuklab bo'lmasa
                if audio_clip.stat().st_size > MAX_BYTES:
                    await safe_edit_text(
                        status,
                        f"🎵 <b>Aniqlangan qo'shiq:</b> {label}\n"
                        "😕 Fayl hajmi Telegram limitidan (50 MB) oshib ketdi. Qo'shiq nomini yozib qidirib ko'ring.",
                        parse_mode="HTML",
                        fallback_message=call.message,
                    )
                    return

                duration = int(info.get("duration") or 0) or None
                await safe_delete_message(status)
                await call.message.answer_audio(
                    audio=FSInputFile(audio_clip),
                    title=title,
                    performer=clean_artist or TEAM_NAME,
                    duration=duration,
                    caption=(
                        f"🎵 <b>Aniqlangan qo'shiq:</b> {label}\n"
                        f"{AUDIO_CAPTION}\n\n"
                        "ℹ️ <i>To'liq versiyasini yuklashda vaqtincha cheklov bo'ldi, "
                        "hozircha videoning asl audiosi yuborildi. Qo'shiq nomini yozib qidirib ko'ring.</i>"
                    ),
                    parse_mode="HTML",
                    reply_markup=keyboard,
                )
                return

            # 5. Videoda alohida qo'shiq bo'lmasa (nutq/hazil/effekt)
            if audio_clip.stat().st_size > MAX_BYTES:
                await safe_edit_text(
                    status,
                    "😕 Audio fayl hajmi Telegram bot limitidan (50 MB) oshib ketdi.",
                    fallback_message=call.message,
                )
                return

            duration = int(info.get("duration") or 0) or None
            await safe_delete_message(status)
            await call.message.answer_audio(
                audio=FSInputFile(audio_clip),
                title=info.get("title") or "Original Sound",
                performer=TEAM_NAME,
                duration=duration,
                caption=(
                    f"{AUDIO_CAPTION}\n\n"
                    "ℹ️ <i>Videoda alohida qo'shiq aniqlanmadi (asl ovozi yuborildi).\n"
                    "Boshqa qo'shiq kerak bo'lsa uning nomini yozib yuboring.</i>"
                ),
                parse_mode="HTML",
                reply_markup=keyboard,
            )

    except Exception as e:
        log.exception("Audioni ajratishda xatolik: %s", e)
        await safe_edit_text(
            status,
            "⚠️ Qo'shiqni ajratib olishda xatolik yuz berdi.",
            fallback_message=call.message,
        )
    finally:
        MUSIC_LIMITER.release(user_id)


@router.message(F.voice | F.audio | F.video | F.video_note)
async def on_user_media_message(message: Message, bot: Bot):
    """
    Foydalanuvchi ovozli xabar, audio yoki video fayl yuborganda
    musiqani aniqlab to'liq variantini topib berish.
    """
    media = message.voice or message.audio or message.video or message.video_note
    if not media:
        return

    # Standart Telegram Bot API getFile limiti 20 MB
    if media.file_size and media.file_size > 20 * 1024 * 1024:
        await message.answer("😕 Fayl hajmi juda katta (20 MB dan kichik audio yoki video yuboring).")
        return

    user_id = message.from_user.id
    allowed, reason_msg = MUSIC_LIMITER.acquire(user_id)
    if not allowed:
        await message.answer(reason_msg)
        return

    status: Optional[Message] = None
    try:
        status = await message.answer("🎧 Musiqa aniqlanmoqda (Shazam AI)...")
        with temporary_directory("navo_identify_") as workdir:
            ext = ".mp4" if (message.video or message.video_note) else ".ogg"
            if message.audio and message.audio.file_name:
                ext = Path(message.audio.file_name).suffix or ".mp3"

            sample_path = workdir / f"input{ext}"
            await bot.download(media, destination=sample_path)

            recognized = await recognize_track(sample_path)
            if not recognized:
                await safe_edit_text(
                    status,
                    "😕 Musiqa aniqlanmadi.\n"
                    "Iltimos, musiqa aniqroq eshitiladigan 10-15 soniyalik parcha yuboring yoki qo'shiq nomini yozing.",
                    fallback_message=message,
                )
                return

            title, artist = recognized
            safe_title = html.escape(title)
            safe_artist = html.escape(artist)
            query = f"{artist} {title}".strip()
            label = f"{safe_artist} — {safe_title}" if safe_artist else safe_title

            await safe_edit_text(
                status,
                f"✨ <b>Topildi:</b> {label}\n🔎 To'liq MP3 variantlari qidirilmoqda...",
                parse_mode="HTML",
            )

            results = await search_music_tracks(query, limit=5)
            if not results:
                await safe_edit_text(
                    status,
                    f"🎵 <b>{label}</b>\n😕 To'liq audio topilmadi.",
                    parse_mode="HTML",
                    fallback_message=message,
                )
                return

            text, keyboard = await build_search_response(f"{artist} — {title}".strip(" —"), results)
            await safe_edit_text(
                status,
                text,
                parse_mode="HTML",
                reply_markup=keyboard,
                fallback_message=message,
            )

    except Exception as e:
        log.exception("Media faylni aniqlashda xato: %s", e)
        await safe_edit_text(
            status,
            "⚠️ Faylni tahlil qilishda xatolik yuz berdi.",
            fallback_message=message,
        )
    finally:
        MUSIC_LIMITER.release(user_id)
