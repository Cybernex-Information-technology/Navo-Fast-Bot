"""
Musiqa bilan ishlash bo'limi (@SongFastBot darajasida va undan tezroq):
- Nom yoki ijrochi bo'yicha qidiruv (Hitmotop + YouTube parallel qidiruv, 5 ta variant)
- Videodan to'liq original MP3 qo'shiqni topib berish (ko'p bosqichli Shazam AI + Hitmotop/YouTube)
- Ovozli xabar (voice) yoki audio/video fayllardan musiqani aniqlash
- Zaxira (failover) tizimi: bitta manba ishlamasa avtomatik ikkinchi manbadan yuklaydi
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
from services.downloader.cleaner import temporary_directory
from services.downloader.music_provider import (
    download_hitmotop_mp3,
    download_track_with_fallback,
    find_full_song_candidates,
    search_music_tracks,
)
from services.downloader.ytdlp_engine import download_audio_file
from services.recognizer.search_service import build_search_response
from services.recognizer.shazam_service import is_generic_audio, recognize_track

log = logging.getLogger("music_handler")
router = Router(name="music")

AUDIO_SEMAPHORE = asyncio.Semaphore(CONCURRENCY_LIMIT)
THANKS = "🙏 Bizni tanlaganingiz uchun rahmat!"
AUDIO_CAPTION = f"🎧 {BOT_USERNAME} orqali yuklab olindi\n{THANKS}"


async def animate_audio_progress(status_msg: Message, task: asyncio.Task):
    """Musiqa yuklanayotganda qiziqarli xabarlar ko'rsatish."""
    idx = 0
    while not task.done():
        try:
            await asyncio.wait({task}, timeout=2.8)
            if task.done():
                break
            idx += 1
            await status_msg.edit_text(FUN_PHRASES[idx % len(FUN_PHRASES)])
        except Exception:
            pass


async def process_music_search(message: Message, query: str):
    """Qo'shiq yoki ijrochi nomi bo'yicha ko'p manbali tezkor qidiruv."""
    status = await message.answer("🔎 Qo'shiq qidirilmoqda...")
    try:
        results = await search_music_tracks(query, limit=5)
    except Exception as e:
        log.exception("Qidiruvda xatolik: %s", e)
        await status.edit_text("⚠️ Qidirish jarayonida xatolik yuz berdi. Qaytadan urinib ko'ring.")
        return

    if not results:
        await status.edit_text(
            "😕 Hech narsa topilmadi.\n"
            "Qo'shiq yoki ijrochi nomini biroz boshqacha yozib ko'ring."
        )
        return

    text, keyboard = await build_search_response(query, results)
    await status.edit_text(text, parse_mode="HTML", reply_markup=keyboard)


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

    # 1. Keshni tekshirish
    if cache_url:
        cached = await Database.get_cached_media(cache_url, "audio")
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
                    log.warning("Keshdagi audio yuborilmadi: %s", e)

    # 2. Yuklab olish (failover bilan)
    status = await message.answer("⏳ To'liq MP3 qo'shiq yuklanmoqda...")
    try:
        with temporary_directory("navo_aud_") as workdir:
            async def _job():
                async with AUDIO_SEMAPHORE:
                    return await download_track_with_fallback(
                        track, workdir, fallback_query=f"{artist} {title}".strip()
                    )

            task = asyncio.create_task(_job())
            await animate_audio_progress(status, task)
            audio_path, meta = task.result()

            duration = int(meta.get("duration") or track.get("duration") or 0)
            if duration > MAX_AUDIO_MINUTES * 60:
                await status.edit_text(
                    f"😕 Audio davomiyligi juda uzun ({MAX_AUDIO_MINUTES} daqiqadan ko'p)."
                )
                return False

            if audio_path.stat().st_size > MAX_BYTES:
                await status.edit_text("😕 Audio fayl hajmi juda katta (50 MB dan oshiq).")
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

            # Keshga saqlash (faqat haqiqiy file_id olinganda)
            if sent_msg.audio and cache_url:
                await Database.set_cached_media(
                    url=cache_url,
                    media_type="audio",
                    file_id=sent_msg.audio.file_id,
                    title=final_title,
                    extra={"title": final_title, "artist": final_artist},
                )

            await Database.increment_user_downloads(user_id, "audio")
            try:
                await status.delete()
            except Exception:
                pass
            return True

    except Exception as e:
        log.exception("MP3 yuklash/yuborishda xato: %s", e)
        try:
            await status.edit_text(
                "😕 Bu qo'shiqni yuklab bo'lmadi.\n"
                "Iltimos, ro'yxatdan boshqa raqamni tanlang yoki qo'shiq nomini qayta yozing."
            )
        except Exception:
            pass
        return False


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
    """Eski xabarlardagi dl_yt:{video_id} tugmalari bilan to'liq moslik."""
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
    2. Videodagi audioni ajratib, ko'p bosqichli Shazam AI orqali asl qo'shiqni aniqlaydi.
    3. Hitmotop studiya MP3 va YouTube orqali to'liq original qo'shiqni yuklab yuboradi.
    """
    await call.answer()
    key = call.data.split(":", 1)[1]
    data = await Database.get_button_data(key)

    if not data or "url" not in data:
        await call.message.answer("⌛ Bu havola eskirgan, videoni botga qaytadan yuboring.")
        return

    url = data["url"]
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
                await Database.increment_user_downloads(call.from_user.id, "audio")
                return
            except Exception as e:
                log.warning("Keshdagi full_song_mp3 yuborilmadi: %s", e)

    status = await call.message.answer("🎧 Videodagi qo'shiq aniqlanmoqda (Shazam AI)...")
    try:
        with temporary_directory("navo_shz_") as workdir:
            # 2. Videoning audiosini ajratib olish
            async with AUDIO_SEMAPHORE:
                info, audio_clip = await asyncio.to_thread(download_audio_file, url, workdir)

            # 3. Musiqani aniqlash (metama'lumot -> ko'p bosqichli Shazam -> sarlavha)
            recognized = await recognize_track(audio_clip, media_info=info)

            if recognized:
                title, artist = recognized
                clean_artist = artist if not is_generic_audio(artist) else ""
                safe_title = html.escape(title)
                safe_artist = html.escape(clean_artist)
                label = f"{safe_artist} — {safe_title}" if safe_artist else safe_title

                await status.edit_text(
                    f"✨ <b>Topildi:</b> {label}\n"
                    "🚀 <b>To'liq original MP3 yuklanmoqda...</b>",
                    parse_mode="HTML",
                )

                # 4. Hitmotop + YouTube dan to'liq original MP3 nomzodlarini qidirish
                candidates = await find_full_song_candidates(title, clean_artist)
                log.info("Topilgan to'liq qo'shiq nomzodlari (%s): %d ta", label, len(candidates))

                for cand in candidates:
                    cand_dir = workdir / f"cand_{candidates.index(cand)}"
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

                        # Haqiqiy muvaffaqiyatli yuborilgandan keyingina keshga saqlash
                        if sent_msg.audio:
                            await Database.set_cached_media(
                                url=url,
                                media_type="full_song_mp3",
                                file_id=sent_msg.audio.file_id,
                                title=title,
                                extra={"title": title, "artist": clean_artist},
                            )

                        await Database.increment_user_downloads(call.from_user.id, "audio")
                        try:
                            await status.delete()
                        except Exception:
                            pass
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
                duration = int(info.get("duration") or 0) or None
                try:
                    await status.delete()
                except Exception:
                    pass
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

            # 5. Agar videoda alohida qo'shiq bo'lmasa (nutq/hazil/effekt)
            duration = int(info.get("duration") or 0) or None
            try:
                await status.delete()
            except Exception:
                pass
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
        try:
            await status.edit_text("⚠️ Qo'shiqni ajratib olishda xatolik yuz berdi.")
        except Exception:
            pass


@router.message(F.voice | F.audio | F.video | F.video_note)
async def on_user_media_message(message: Message, bot: Bot):
    """
    Foydalanuvchi ovozli xabar, audio yoki video fayl yuborganda
    musiqani aniqlab to'liq variantini topib berish.
    """
    media = message.voice or message.audio or message.video or message.video_note
    if not media:
        return

    if media.file_size and media.file_size > 30 * 1024 * 1024:
        await message.answer("😕 Fayl hajmi juda katta (30 MB dan kichik audio yoki video yuboring).")
        return

    status = await message.answer("🎧 Musiqa aniqlanmoqda (Shazam AI)...")
    try:
        with temporary_directory("navo_identify_") as workdir:
            ext = ".mp4" if (message.video or message.video_note) else ".ogg"
            if message.audio and message.audio.file_name:
                ext = Path(message.audio.file_name).suffix or ".mp3"

            sample_path = workdir / f"input{ext}"
            await bot.download(media, destination=sample_path)

            recognized = await recognize_track(sample_path)
            if not recognized:
                await status.edit_text(
                    "😕 Musiqa aniqlanmadi.\n"
                    "Iltimos, musiqa aniqroq eshitiladigan 10-15 soniyalik parcha yuboring yoki qo'shiq nomini yozing."
                )
                return

            title, artist = recognized
            safe_title = html.escape(title)
            safe_artist = html.escape(artist)
            query = f"{artist} {title}".strip()
            label = f"{safe_artist} — {safe_title}" if safe_artist else safe_title

            await status.edit_text(
                f"✨ <b>Topildi:</b> {label}\n🔎 To'liq MP3 variantlari qidirilmoqda...",
                parse_mode="HTML",
            )

            results = await search_music_tracks(query, limit=5)
            if not results:
                await status.edit_text(
                    f"🎵 <b>{label}</b>\n😕 To'liq audio topilmadi.",
                    parse_mode="HTML",
                )
                return

            text, keyboard = await build_search_response(f"{artist} — {title}".strip(" —"), results)
            await status.edit_text(text, parse_mode="HTML", reply_markup=keyboard)

    except Exception as e:
        log.exception("Media faylni aniqlashda xato: %s", e)
        await status.edit_text("⚠️ Faylni tahlil qilishda xatolik yuz berdi.")
