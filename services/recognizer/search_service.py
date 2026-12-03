"""
Qo'shiqlarni qidirish va natijalarni formatlash xizmati.
Hitmotop (studiya MP3) va YouTube natijalarini chiroyli ko'rinishda chiqaradi.
"""
import html
import uuid
from typing import Any, Dict, List, Tuple

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from core.database import Database


def format_duration(sec: int) -> str:
    """Soniyalarni mm:ss formatiga o'tkazish."""
    if not sec:
        return "--:--"
    return f"{sec // 60}:{sec % 60:02d}"


async def build_search_response(
    query: str, results: List[Dict[str, Any]]
) -> Tuple[str, InlineKeyboardMarkup]:
    """
    Qidiruv natijalari matni va tugmalarini tayyorlash.
    Har bir tugma ma'lumotlari PostgreSQL bazasida saqlanadi (bot o'chib yonsa ham eskirmaydi).
    """
    safe_q = html.escape(query)
    lines = [f"🎵 <b>{safe_q}</b>\n"]

    buttons: List[InlineKeyboardButton] = []
    for i, r in enumerate(results, 1):
        display = r.get("display_title") or r.get("title") or "Nomsiz"
        if r.get("artist") and r["artist"].lower() not in display.lower():
            display = f"{r['artist']} — {display}"

        title_html = html.escape(display[:75])
        dur = format_duration(int(r.get("duration") or 0))
        lines.append(f"<b>{i}.</b> {title_html} <b>[{dur}]</b>")

        btn_key = uuid.uuid4().hex[:10]
        await Database.save_button_data(
            btn_key,
            {
                "source": r.get("source", "youtube"),
                "url": r.get("url") or f"https://www.youtube.com/watch?v={r.get('id', '')}",
                "title": r.get("title") or display,
                "artist": r.get("artist") or "",
                "duration": int(r.get("duration") or 0),
            },
        )
        buttons.append(
            InlineKeyboardButton(text=str(i), callback_data=f"dl_trk:{btn_key}")
        )

    lines.append("\n👇 <i>Kerakli raqamni tanlang, to'liq MP3 formatda yuboriladi:</i>")

    # 5 tagacha tugmani bir qatorda chiroyli chiqarish
    rows = [buttons[j:j + 5] for j in range(0, len(buttons), 5)]
    keyboard = InlineKeyboardMarkup(inline_keyboard=rows)
    return "\n".join(lines), keyboard
