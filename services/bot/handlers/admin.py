"""
Admin panel va statistika buyruqlari (/admin, /stat, /broadcast).
Bot egasiga botni to'liq nazorat qilish imkoniyatini beradi.
"""
import asyncio
import io
import logging
from pathlib import Path

from aiogram import Bot, F, Router
from aiogram.filters import Command
from aiogram.types import Message
from core.config import ADMIN_IDS
from core.database import Database

log = logging.getLogger("admin")
router = Router(name="admin")


def is_admin(user_id: int) -> bool:
    """Foydalanuvchi admin ekanligini tekshirish."""
    return user_id in ADMIN_IDS


@router.message(Command("admin", "stat", "stats"))
async def cmd_admin_stats(message: Message):
    user_id = message.from_user.id
    
    # Agar foydalanuvchi admin bo'lmasa, unga o'z ID raqamini ko'rsatish
    if not is_admin(user_id):
        await message.answer(
            f"🔒 <b>Siz admin emassiz!</b>\n\n"
            f"Sizning Telegram ID raqamingiz: <code>{user_id}</code>\n\n"
            f"💡 <i>Admin huquqini olish uchun ushbu ID raqamni loyihadagi <b>.env</b> fayliga quyidagicha yozing:</i>\n"
            f"<code>ADMIN_IDS={user_id}</code>\n\n"
            f"So'ng botni qayta ishga tushiring.",
            parse_mode="HTML"
        )
        return

    stats = await Database.get_statistics()
    text = (
        "📊 <b>Navo Fast Bot — Nazorat Paneli</b>\n\n"
        f"👥 <b>Jami foydalanuvchilar:</b> {stats['total_users']} ta\n"
        f"🟢 <b>Bugun faol bo'lganlar (24s):</b> {stats['today_users']} ta\n"
        f"📥 <b>Jami amalga oshirilgan yuklashlar:</b> {stats['total_downloads']} ta\n"
        f"⚡ <b>Bugungi yuklashlar:</b> {stats['today_downloads']} ta\n"
        f"💾 <b>Keshdagi tayyor mediafayllar:</b> {stats['cache_count']} ta\n\n"
        "📢 <b>Xabar tarqatish:</b>\n"
        "Barcha foydalanuvchilarga xabar yuborish uchun quyidagicha yozing:\n"
        "<code>/broadcast Sizning xabaringiz matni...</code>\n"
        "<i>(Yoki biror xabarga reply qilib /broadcast yuboring)</i>"
    )
    await message.answer(text, parse_mode="HTML")


@router.message(Command("broadcast"))
async def cmd_broadcast(message: Message, bot: Bot):
    if not is_admin(message.from_user.id):
        await message.answer("🔒 Bu buyruq faqat bot adminlari uchun.")
        return

    # Tarqatiladigan xabarni aniqlash
    broadcast_msg = message.reply_to_message or message
    text_to_send = message.text.replace("/broadcast", "", 1).strip() if not message.reply_to_message else None

    if not message.reply_to_message and not text_to_send:
        await message.answer(
            "⚠️ Tarqatish uchun matn yozing yoki biror xabarga reply qilib /broadcast buyrug'ini yuboring.\n"
            "Masalan: <code>/broadcast Yangi imkoniyatlar qo'shildi!</code>",
            parse_mode="HTML",
        )
        return

    user_ids = await Database.get_all_user_ids()
    total = len(user_ids)
    if total == 0:
        await message.answer("Bazada foydalanuvchilar mavjud emas.")
        return

    status = await message.answer(f"📢 Xabar yuborish boshlandi. Jami qabul qiluvchilar: {total} ta...")

    sent_count = 0
    failed_count = 0

    for idx, uid in enumerate(user_ids, 1):
        try:
            if message.reply_to_message:
                await broadcast_msg.copy_to(chat_id=uid)
            else:
                await bot.send_message(chat_id=uid, text=text_to_send, parse_mode="HTML")
            sent_count += 1
        except Exception:
            failed_count += 1

        # Telegram FloodLimit cheklovini buzmaslik uchun har 25 ta xabardan so'ng biroz kutish
        if idx % 25 == 0:
            await asyncio.sleep(1.0)

    await status.edit_text(
        f"✅ <b>Xabar tarqatish yakunlandi!</b>\n\n"
        f"📤 Yuborildi: <b>{sent_count}</b> ta\n"
        f"❌ Yetib bormadi (bloklaganlar): <b>{failed_count}</b> ta",
        parse_mode="HTML"
    )


# ---------------------------------------------------------------------------
# Server diagnostikasi va loglar (faqat adminlar uchun)
# ---------------------------------------------------------------------------

def _as_text_file(text: str, filename: str):
    from aiogram.types import BufferedInputFile
    return BufferedInputFile(text.encode("utf-8"), filename=filename)


async def _send_long(message: Message, text: str, filename: str) -> None:
    """Qisqa bo'lsa xabar, uzun bo'lsa .txt fayl sifatida yuborish."""
    import html as _html
    if len(text) <= 3800:
        await message.answer(f"<pre>{_html.escape(text)}</pre>", parse_mode="HTML")
    else:
        await message.answer_document(_as_text_file(text, filename), caption="📄 To'liq natija faylda")


@router.message(Command("diag"))
async def cmd_diag(message: Message):
    """/diag [instagram_havola] — server ichidan yt-dlp, cookie, Hitmotop, YouTube, Whisper tekshiruvi."""
    if not is_admin(message.from_user.id):
        await message.answer("🔒 Bu buyruq faqat bot adminlari uchun.")
        return

    from services.bot.diagnostics import run_diagnostics

    parts = (message.text or "").split(maxsplit=1)
    ig_url = parts[1].strip() if len(parts) > 1 and "instagram.com" in parts[1] else None
    status = await message.answer("🩺 Tekshirilmoqda (30-60 soniya)...")
    try:
        report = await asyncio.wait_for(run_diagnostics(ig_url), timeout=150)
    except asyncio.TimeoutError:
        report = "⏱ Tekshiruv 150 soniyada tugamadi."
    except Exception as e:
        log.exception("Diagnostika xatosi: %s", e)
        report = f"⚠️ Diagnostika xatosi: {type(e).__name__}: {e}"
    try:
        await status.delete()
    except Exception:
        pass
    await _send_long(message, report, "diag.txt")


@router.message(Command("logs"))
async def cmd_logs(message: Message):
    """/logs [soni] [xato] — oxirgi log yozuvlari; 'xato' qo'shilsa faqat WARNING/ERROR."""
    if not is_admin(message.from_user.id):
        await message.answer("🔒 Bu buyruq faqat bot adminlari uchun.")
        return

    from core.logbuffer import LOG_BUFFER

    args = (message.text or "").split()[1:]
    count = next((int(a) for a in args if a.isdigit()), 40)
    count = max(1, min(count, 400))
    only_errors = any(a.lower() in ("xato", "error", "errors", "warn") for a in args)
    lines = LOG_BUFFER.tail(count, min_level=logging.WARNING if only_errors else logging.INFO)
    if not lines:
        await message.answer("📭 Hozircha log yozuvlari yo'q.")
        return
    await _send_long(message, "\n".join(lines), "logs.txt")


# ---------------------------------------------------------------------------
# Cookie faylini Telegram orqali yangilash (serverga kirmasdan)
# ---------------------------------------------------------------------------

COOKIES_HELP = (
    "🍪 <b>Cookie yangilash</b>\n\n"
    "1. Brauzerning <b>inkognito</b> oynasida QO'SHIMCHA YouTube va/yoki Instagram akkauntga kiring.\n"
    "2. «Get cookies.txt LOCALLY» kengaytmasi bilan <b>Export</b> qiling (Netscape formatida).\n"
    "3. Faylni shu botga <b>hujjat</b> sifatida yuboring va izohiga <code>/cookies</code> deb yozing.\n"
    "4. Inkognito oynani yoping (akkauntdan chiqmang!).\n\n"
    "ℹ️ Faqat Instagram cookie'si yuborilsa — YouTube cookie'lari saqlanib qoladi (va aksincha).\n"
    "🔐 Bot faylni saqlagach, xabaringizni chatdan o'chiradi."
)


@router.message(Command("cookies"))
async def cmd_cookies_help(message: Message):
    if not is_admin(message.from_user.id):
        await message.answer("🔒 Bu buyruq faqat bot adminlari uchun.")
        return
    await message.answer(COOKIES_HELP, parse_mode="HTML")


@router.message(F.document & F.caption.startswith("/cookies"))
async def cmd_cookies_upload(message: Message, bot: Bot):
    """Admin cookies.txt faylini «/cookies» izohi bilan yuborganda — tekshirib, serverdagi faylga saqlash."""
    if not is_admin(message.from_user.id):
        await message.answer("🔒 Bu buyruq faqat bot adminlari uchun.")
        return

    from core.config import COOKIES_PATH
    from core.cookies import MAX_COOKIE_FILE_BYTES, login_flags, merge_cookies, parse_cookie_lines, summarize, write_cookie_file

    doc = message.document
    if doc.file_size and doc.file_size > MAX_COOKIE_FILE_BYTES:
        await message.answer("😕 Fayl juda katta (512 KB dan oshmasligi kerak).")
        return

    try:
        buf = io.BytesIO()
        await bot.download(doc, destination=buf)
        new_text = buf.getvalue().decode("utf-8", errors="ignore")
        try:
            existing = Path(COOKIES_PATH).read_text(encoding="utf-8", errors="ignore")
        except FileNotFoundError:
            existing = ""
        merged, sites = merge_cookies(existing, new_text)
        write_cookie_file(COOKIES_PATH, merged)
    except ValueError as ve:
        await message.answer(f"😕 {ve}\nNetscape formatidagi cookies.txt yuboring.")
        return
    except Exception as e:
        log.exception("Cookie yangilashda xato: %s", e)
        await message.answer("⚠️ Cookie faylini saqlab bo'lmadi. /logs xato orqali sababini ko'ring.")
        return
    finally:
        # Maxfiy fayl chatda qolmasin
        try:
            await message.delete()
        except Exception:
            pass

    all_lines = parse_cookie_lines(merged)
    yt_ok, ig_ok = login_flags(all_lines)
    stats = summarize(all_lines)
    site_lines = "\n".join(
        f"• {site}: {info['count']} ta" for site, info in sorted(stats.items())
    )
    log.info("Cookie fayli admin tomonidan yangilandi: saytlar=%s", ",".join(sites))
    await message.answer(
        "✅ <b>Cookie yangilandi</b> (qayta ishga tushirish shart emas)\n\n"
        f"Yangilangan saytlar: {', '.join(sites)}\n{site_lines}\n\n"
        f"▶️ YouTube akkaunt: {'✅' if yt_ok else '❌'}\n"
        f"📸 Instagram akkaunt (sessionid): {'✅' if ig_ok else '❌'}\n\n"
        "Tekshirish: /diag",
        parse_mode="HTML",
    )
