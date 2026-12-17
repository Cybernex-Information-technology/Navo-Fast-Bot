"""
Musiqa bilan ishlash bo'limi (@SongFastBot darajasida):
- Nom yoki ijrochi bo'yicha qidiruv: 10 tadan natija, 1..10 raqamli tugmalar, ◀ ❌ ▶ sahifalash
- Video ostidagi «Qo'shiqni yuklab olish» — Shazam aniqlagan qo'shiqning to'liq variantlari
  ro'yxati chiqadi, foydalanuvchi raqamni tanlaydi va to'liq MP3 yuboriladi
  (videoning 10-15 soniyalik parchasi o'z-o'zidan yuborilmaydi)
- Ovozli xabar: avval Shazam (qo'shiq yangrayotgan bo'lsa), bo'lmasa Whisper orqali
  aytilgan so'zni ("Miyagi") matnga aylantirib qidiradi
- Audio/video fayldan musiqani aniqlash
- Zaxira (failover) tizimi + per-user rate-limit + xavfsiz Telegram status boshqaruvi
"""
import asyncio
import html
import logging
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from aiogram import Bot, F, Router
from aiogram.types import (
    CallbackQuery,
    FSInputFile,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)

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
    audio_tags_for,
    download_track_with_fallback,
    make_track_cache_key,
    search_music_tracks,
)
from services.downloader.ytdlp_engine import download_audio_file
from services.recognizer.artist_names import correct_artist_query
from services.recognizer.search_service import (
    build_search_response,
    load_search_session,
    render_results_page,
)
from services.recognizer.shazam_service import is_generic_audio, recognize_track
from services.recognizer.speech_service import transcribe_voice

log = logging.getLogger("music_handler")
router = Router(name="music")

AUDIO_SEMAPHORE = asyncio.Semaphore(CONCURRENCY_LIMIT)
# Har bir foydalanuvchi uchun alohida musiqa rate-limiter (boshqa foydalanuvchilarga xalaqit bermaydi)
MUSIC_LIMITER = UserRateLimiter(max_active=2, min_interval=1.2)

THANKS = "🙏 Bizni tanlaganingiz uchun rahmat!"
AUDIO_CAPTION = f"🎧 {BOT_USERNAME} orqali yuklab olindi\n{THANKS}"

SEARCH_POOL_SIZE = 30
# Ovozli xabarda Shazam natijasini STT natijasidan keyin qancha kutish (soniya)
SHAZAM_GRACE_SEC = 2.5


async def animate_audio_progress(status_msg: Message, task: asyncio.Task):
    """Musiqa yuklanayotganda qiziqarli xabarlar ko'rsatish."""
    idx = 0
    while not task.done():
        await asyncio.wait({task}, timeout=2.8)
        if task.done():
            break
        idx += 1
        await safe_edit_text(status_msg, FUN_PHRASES[idx % len(FUN_PHRASES)])


def _not_found_text(query: str) -> str:
    return (
        f"😕 «{html.escape(query[:60], quote=False)}» bo'yicha hech narsa topilmadi.\n"
        "Qo'shiq yoki ijrochi nomini biroz boshqacha yozib ko'ring."
    )


async def show_search_results(
    status: Optional[Message],
    fallback: Message,
    query: str,
    header: Optional[str] = None,
    target_artist: str = "",
    target_title: str = "",
) -> bool:
    """Qidiruvni bajarib natijalarni (1-sahifa) status xabari o'rniga chiqarish."""
    results = await search_music_tracks(
        query,
        limit=SEARCH_POOL_SIZE,
        target_artist=target_artist,
        target_title=target_title,
    )
    if not results:
        await safe_edit_text(status, _not_found_text(query), parse_mode="HTML", fallback_message=fallback)
        return False

    text, keyboard = await build_search_response(query, results, header=header)
    await safe_edit_text(
        status,
        text,
        parse_mode="HTML",
        reply_markup=keyboard,
        fallback_message=fallback,
    )
    return True


async def process_music_search(message: Message, query: str):
    """Qo'shiq yoki ijrochi nomi bo'yicha ko'p manbali tezkor qidiruv (SongFast uslubida)."""
    user_id = message.from_user.id
    allowed, reason_msg = MUSIC_LIMITER.acquire(user_id)
    if not allowed:
        await message.answer(reason_msg)
        return

    status: Optional[Message] = None
    try:
        status = await message.answer("🔎 Qo'shiq qidirilmoqda...")
        await show_search_results(status, message, query, header=f"🔍 {query}")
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
    title, artist = audio_tags_for(track)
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
        started = time.monotonic()
        status = await message.answer("⏳ To'liq MP3 qo'shiq yuklanmoqda...")
        with temporary_directory("navo_aud_") as workdir:
            async def _job():
                async with AUDIO_SEMAPHORE:
                    return await download_track_with_fallback(track, workdir)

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

            log.info("⏱ Qo'shiq tayyor: %.1f s (manba=%s) %s", time.monotonic() - started, meta.get("source"), title[:60])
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


# ---------------------------------------------------------------------------
# Qidiruv natijalari: raqam tanlash, sahifalash, yopish
# ---------------------------------------------------------------------------

def _parse_cb(data: str, parts: int) -> Optional[List[str]]:
    chunks = (data or "").split(":")
    if len(chunks) != parts:
        return None
    return chunks


@router.callback_query(F.data.startswith("mt:"))
async def on_pick_result(call: CallbackQuery):
    """Ro'yxatdan raqam tanlanganda (mt:<sid>:<index>) to'liq MP3 ni yuborish."""
    parsed = _parse_cb(call.data, 3)
    if not parsed or not parsed[2].isdigit():
        await call.answer()
        return
    _, sid, idx_str = parsed
    session = await load_search_session(sid)
    if not session:
        await call.answer("⌛ Bu ro'yxat eskirgan, qo'shiq nomini qaytadan yozing.", show_alert=True)
        return

    results = session.get("r") or []
    idx = int(idx_str)
    if idx >= len(results):
        await call.answer()
        return

    track = results[idx]
    await call.answer(f"⏳ {idx + 1}-qo'shiq yuklanmoqda...")
    await send_track_mp3(call.message, track, call.from_user.id)


@router.callback_query(F.data.startswith("mp:"))
async def on_page_results(call: CallbackQuery):
    """◀ / ▶ — natijalar sahifasini almashtirish (mp:<sid>:<page>)."""
    parsed = _parse_cb(call.data, 3)
    if not parsed or not parsed[2].isdigit():
        await call.answer()
        return
    _, sid, page_str = parsed
    session = await load_search_session(sid)
    if not session:
        await call.answer("⌛ Bu ro'yxat eskirgan, qo'shiq nomini qaytadan yozing.", show_alert=True)
        return

    text, keyboard = render_results_page(session, sid, int(page_str))
    await call.answer()
    await safe_edit_text(call.message, text, parse_mode="HTML", reply_markup=keyboard)


@router.callback_query(F.data.startswith("mx:"))
async def on_close_results(call: CallbackQuery):
    """❌ — natijalar ro'yxatini yopish (xabarni o'chirish)."""
    await call.answer()
    await safe_delete_message(call.message)


@router.callback_query(F.data.startswith("dl_trk:"))
async def on_pick_search_track(call: CallbackQuery):
    """Eski (oldingi versiyadagi) qidiruv xabarlaridagi dl_trk tugmalari bilan moslik."""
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


# ---------------------------------------------------------------------------
# Video ostidagi «Qo'shiqni yuklab olish» tugmasi
# ---------------------------------------------------------------------------

def _original_audio_keyboard(key: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="🎧 Videoning asl ovozini yuklash", callback_data=f"dl_orig:{key}")
    ]])


def _song_label(title: str, artist: str) -> str:
    return f"{artist} — {title}" if artist else title


async def _recognize_video_song(url: str, workdir: Path) -> Optional[Tuple[str, str]]:
    """
    Video havolasidagi qo'shiqni aniqlash (natija keshlanadi — qayta bosilganda
    videoni qayta yuklab, Shazam'ga yubormaydi).
    """
    cached = await Database.get_cached_media(url, "shazam_track")
    if cached:
        _, extra = cached
        if extra and extra.get("title"):
            return extra["title"], extra.get("artist", "")

    async with AUDIO_SEMAPHORE:
        info, audio_clip = await asyncio.to_thread(download_audio_file, url, workdir)

    recognized = await recognize_track(audio_clip, media_info=info)
    if recognized:
        title, artist = recognized
        clean_artist = artist if not is_generic_audio(artist) else ""
        await Database.set_cached_media(
            url=url,
            media_type="shazam_track",
            file_id="",
            title=title,
            extra={"title": title, "artist": clean_artist},
        )
        return title, clean_artist
    return None


@router.callback_query(F.data.startswith("dl_aud:"))
async def on_extract_song_from_video(call: CallbackQuery):
    """
    Video ostidagi «Qo'shiqni yuklab olish (To'liq MP3)» tugmasi:
    1. Videodagi qo'shiq Shazam AI (ko'p bosqichli) orqali aniqlanadi.
    2. Shu qo'shiqning to'liq variantlari 1..10 raqamli ro'yxat ko'rinishida chiqadi.
    3. Foydalanuvchi raqamni tanlaydi — to'liq MP3 yuboriladi.
    Qo'shiq aniqlanmasa — parcha jimgina yuborilmaydi, foydalanuvchiga tanlov beriladi.
    """
    await call.answer()
    key = call.data.split(":", 1)[1]
    data = await Database.get_button_data(key)

    if not data or "url" not in data:
        await call.message.answer("⌛ Bu havola eskirgan, videoni botga qaytadan yuboring.")
        return

    url = data["url"]
    user_id = call.from_user.id

    allowed, reason_msg = MUSIC_LIMITER.acquire(user_id)
    if not allowed:
        await call.message.answer(reason_msg)
        return

    status: Optional[Message] = None
    try:
        status = await call.message.answer("🎧 Videodagi qo'shiq aniqlanmoqda (Shazam AI)...")
        with temporary_directory("navo_shz_") as workdir:
            recognized = await _recognize_video_song(url, workdir)

        if not recognized:
            await safe_edit_text(
                status,
                "😕 Videodagi qo'shiq aniqlanmadi (ovoz juda past, nutq yoki aralash musiqa bo'lishi mumkin).\n\n"
                "✍️ Qo'shiq yoki ijrochi nomini yozing\n"
                "🎙 yoki ovozli xabarda ayting — bot topib beradi.",
                reply_markup=_original_audio_keyboard(key),
                fallback_message=call.message,
            )
            return

        title, artist = recognized
        label = _song_label(title, artist)
        await safe_edit_text(
            status,
            f"✨ <b>Topildi:</b> {html.escape(label, quote=False)}\n🔎 To'liq variantlari qidirilmoqda...",
            parse_mode="HTML",
        )

        found = await show_search_results(
            status,
            call.message,
            query=f"{artist} {title}".strip(),
            header=f"🎵 Videodagi qo'shiq: {label}",
            target_artist=artist,
            target_title=title,
        )
        if not found:
            # Ijrochi bilan topilmasa, faqat qo'shiq nomi bilan yana bir urinish
            if artist and len(title) >= 3:
                await show_search_results(
                    status,
                    call.message,
                    query=title,
                    header=f"🎵 Videodagi qo'shiq: {label}",
                    target_artist=artist,
                    target_title=title,
                )

    except Exception as e:
        log.exception("Videodagi qo'shiqni aniqlashda xatolik: %s", e)
        await safe_edit_text(
            status,
            "⚠️ Qo'shiqni aniqlashda xatolik yuz berdi. Qo'shiq nomini yozib qidirib ko'ring.",
            fallback_message=call.message,
        )
    finally:
        MUSIC_LIMITER.release(user_id)


@router.callback_query(F.data.startswith("dl_orig:"))
async def on_send_original_audio(call: CallbackQuery):
    """Foydalanuvchi o'zi so'rasa — videoning asl ovozini (parchani) MP3 qilib yuborish."""
    await call.answer()
    key = call.data.split(":", 1)[1]
    data = await Database.get_button_data(key)
    if not data or "url" not in data:
        await call.message.answer("⌛ Bu havola eskirgan, videoni botga qaytadan yuboring.")
        return

    url = data["url"]
    user_id = call.from_user.id
    allowed, reason_msg = MUSIC_LIMITER.acquire(user_id)
    if not allowed:
        await call.message.answer(reason_msg)
        return

    status: Optional[Message] = None
    try:
        status = await call.message.answer("⏳ Videoning asl ovozi tayyorlanmoqda...")
        with temporary_directory("navo_orig_") as workdir:
            async with AUDIO_SEMAPHORE:
                info, audio_clip = await asyncio.to_thread(download_audio_file, url, workdir)

            if audio_clip.stat().st_size > MAX_BYTES:
                await safe_edit_text(
                    status,
                    "😕 Audio fayl hajmi Telegram bot limitidan (50 MB) oshib ketdi.",
                    fallback_message=call.message,
                )
                return

            await call.message.answer_audio(
                audio=FSInputFile(audio_clip),
                title=(info.get("title") or "Original Sound")[:64],
                performer=TEAM_NAME,
                duration=int(info.get("duration") or 0) or None,
                caption=AUDIO_CAPTION,
                reply_markup=make_promo_keyboard(),
            )
            await Database.increment_user_downloads(user_id, "audio")
            await safe_delete_message(status)
    except Exception as e:
        log.exception("Asl ovozni yuborishda xato: %s", e)
        await safe_edit_text(
            status,
            "⚠️ Videoning asl ovozini yuklab bo'lmadi.",
            fallback_message=call.message,
        )
    finally:
        MUSIC_LIMITER.release(user_id)


# ---------------------------------------------------------------------------
# Ovozli xabar / audio / video fayl
# ---------------------------------------------------------------------------

def _task_value(task: "asyncio.Task[Any]") -> Any:
    """Tugagan vazifa natijasini xavfsiz olish (xato yoki bekor qilingan bo'lsa None)."""
    if not task.done() or task.cancelled():
        return None
    if task.exception() is not None:
        log.warning("Fon vazifasi xato bilan tugadi: %s", task.exception())
        return None
    return task.result()


async def _recognize_voice(sample_path: Path) -> Tuple[Optional[Tuple[str, str]], Optional[str]]:
    """
    Ovozli xabar uchun Shazam va Whisper'ni parallel ishga tushiradi.
    Qaytaradi: (shazam_natija, aytilgan_matn). Shazam topsa — u ustun.
    """
    shazam_task = asyncio.create_task(recognize_track(sample_path))
    stt_task = asyncio.create_task(transcribe_voice(sample_path))
    try:
        await asyncio.wait({shazam_task, stt_task}, timeout=45.0, return_when=asyncio.FIRST_COMPLETED)

        found = _task_value(shazam_task)
        if found:
            return found, None

        # Whisper natijasini kutish
        await asyncio.wait({stt_task}, timeout=45.0)
        spoken = _task_value(stt_task)

        if not shazam_task.done():
            # Matn tayyor — Shazam'ga qisqa imkon beramiz (qo'shiq yozib yuborilgan bo'lishi mumkin)
            grace = SHAZAM_GRACE_SEC if spoken else 40.0
            await asyncio.wait({shazam_task}, timeout=grace)

        found = _task_value(shazam_task)
        if found:
            return found, None
        return None, spoken
    finally:
        for t in (shazam_task, stt_task):
            if not t.done():
                t.cancel()


@router.message(F.voice | F.audio | F.video | F.video_note)
async def on_user_media_message(message: Message, bot: Bot):
    """
    Foydalanuvchi ovozli xabar, audio yoki video fayl yuborganda:
    - Ichida qo'shiq yangrasa — Shazam aniqlaydi va to'liq variantlar ro'yxati chiqadi.
    - Ovozli xabarda ijrochi/qo'shiq nomi aytilsa ("Miyagi") — Whisper matnga aylantiradi va qidiradi.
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

    is_voice = message.voice is not None
    status: Optional[Message] = None
    try:
        status = await message.answer(
            "🎙 Ovozli xabar tahlil qilinmoqda..." if is_voice else "🎧 Musiqa aniqlanmoqda (Shazam AI)..."
        )
        with temporary_directory("navo_identify_") as workdir:
            ext = ".mp4" if (message.video or message.video_note) else ".ogg"
            if message.audio and message.audio.file_name:
                ext = Path(message.audio.file_name).suffix or ".mp3"

            sample_path = workdir / f"input{ext}"
            await bot.download(media, destination=sample_path)

            spoken: Optional[str] = None
            if is_voice:
                t0 = time.monotonic()
                recognized, spoken = await _recognize_voice(sample_path)
                log.info("⏱ Ovozli xabar tahlili: %.1f s (shazam=%s, matn=%r)", time.monotonic() - t0, bool(recognized), spoken)
            else:
                recognized = await recognize_track(sample_path)

        if recognized:
            title, artist = recognized
            clean_artist = artist if not is_generic_audio(artist) else ""
            label = _song_label(title, clean_artist)
            await safe_edit_text(
                status,
                f"✨ <b>Topildi:</b> {html.escape(label, quote=False)}\n🔎 To'liq variantlari qidirilmoqda...",
                parse_mode="HTML",
            )
            await show_search_results(
                status,
                message,
                query=f"{clean_artist} {title}".strip(),
                header=f"🎵 {label}",
                target_artist=clean_artist,
                target_title=title,
            )
            return

        if spoken:
            query, matched_artist = correct_artist_query(spoken)
            if matched_artist:
                log.info("Ovozli so'rov tuzatildi: %r -> %r", spoken, query)
            await safe_edit_text(
                status,
                f"🎙 Siz aytdingiz: «{html.escape(query, quote=False)}»\n🔎 Qidirilmoqda...",
                parse_mode="HTML",
            )
            await show_search_results(
                status, message, query=query, header=f"🎙 {query}", target_artist=matched_artist or "",
            )
            return

        await safe_edit_text(
            status,
            "😕 Musiqa aniqlanmadi.\n"
            "Qo'shiq aniqroq eshitiladigan 10-15 soniyalik parcha yuboring,\n"
            "yoki ovozli xabarda ijrochi/qo'shiq nomini aniq ayting (masalan: «Miyagi»).",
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
