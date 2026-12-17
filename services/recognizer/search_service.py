"""
Qo'shiqlarni qidirish natijalarini SongFast uslubida chiqarish xizmati:
- Har sahifada 10 tagacha natija: "1. Ijrochi - Qo'shiq 3:41"
- Ostida 1..10 raqamli tugmalar (2 qator x 5) va ◀ ✖ ▶ navigatsiya qatori
- Butun natijalar ro'yxati PostgreSQL da sessiya sifatida saqlanadi
  (bot qayta ishga tushsa ham tugmalar eskirmaydi)
"""
import html
import re
import uuid
from typing import Any, Dict, List, Optional, Tuple

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from core.database import Database

PAGE_SIZE = 10
MAX_SESSION_RESULTS = 30
SESSION_PREFIX = "srch:"


def format_duration(sec: int) -> str:
    """Soniyalarni m:ss (yoki h:mm:ss) formatiga o'tkazish."""
    if not sec:
        return "--:--"
    if sec >= 3600:
        return f"{sec // 3600}:{(sec % 3600) // 60:02d}:{sec % 60:02d}"
    return f"{sec // 60}:{sec % 60:02d}"


_HAS_ARTIST_SEP = re.compile(r"\s[-–—]\s")


def display_name(track: Dict[str, Any]) -> str:
    """Ro'yxatda ko'rinadigan 'Ijrochi - Qo'shiq' nomi."""
    display = (track.get("display_title") or track.get("title") or "Nomsiz").strip()
    artist = (track.get("artist") or "").strip()
    # YouTube'da "artist" — bu kanal nomi (masalan "Hajime"); sarlavhada ijrochi allaqachon bo'lsa qo'shmaymiz
    if track.get("source") == "youtube" and _HAS_ARTIST_SEP.search(display):
        return display
    if artist and artist.lower() not in display.lower():
        display = f"{artist} - {display}"
    return display


def _compact_track(track: Dict[str, Any]) -> Dict[str, Any]:
    """Sessiyada saqlash uchun faqat kerakli maydonlar (baza hajmini tejash)."""
    return {
        "source": track.get("source", "youtube"),
        "url": track.get("url") or f"https://www.youtube.com/watch?v={track.get('id', '')}",
        "title": track.get("title") or display_name(track),
        "artist": track.get("artist") or "",
        "duration": int(track.get("duration") or 0),
        "display": display_name(track)[:90],
    }


async def create_search_session(
    query: str,
    results: List[Dict[str, Any]],
    header: Optional[str] = None,
) -> str:
    """Qidiruv natijalarini bazaga saqlab, sessiya ID sini qaytaradi."""
    sid = uuid.uuid4().hex[:10]
    await Database.save_button_data(
        SESSION_PREFIX + sid,
        {
            "q": query,
            "h": header or "",
            "r": [_compact_track(t) for t in results[:MAX_SESSION_RESULTS]],
        },
    )
    return sid


async def load_search_session(sid: str) -> Optional[Dict[str, Any]]:
    if not sid or len(sid) > 16:
        return None
    data = await Database.get_button_data(SESSION_PREFIX + sid)
    if not data or not isinstance(data.get("r"), list):
        return None
    return data


def page_count(total: int) -> int:
    return max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)


def render_results_page(
    session: Dict[str, Any], sid: str, page: int = 0
) -> Tuple[str, InlineKeyboardMarkup]:
    """Sessiyadagi natijalarning bitta sahifasini matn + tugmalar ko'rinishida tayyorlash."""
    results: List[Dict[str, Any]] = session.get("r") or []
    pages = page_count(len(results))
    page = max(0, min(page, pages - 1))
    start = page * PAGE_SIZE
    chunk = results[start:start + PAGE_SIZE]

    header = session.get("h") or f"🔍 {session.get('q', '')}"
    lines = [f"<b>{html.escape(header, quote=False)}</b>", ""]
    for offset, tr in enumerate(chunk):
        num = start + offset + 1
        name = html.escape(tr.get("display") or tr.get("title") or "Nomsiz", quote=False)
        dur = format_duration(int(tr.get("duration") or 0))
        lines.append(f"<b>{num}.</b> {name} <b>{dur}</b>")

    footer = "\n👇 <i>Raqamni tanlang — to'liq MP3 yuboriladi</i>"
    if pages > 1:
        footer += f"\n📄 {page + 1}/{pages}"
    lines.append(footer)

    number_buttons = [
        InlineKeyboardButton(text=str(start + i + 1), callback_data=f"mt:{sid}:{start + i}")
        for i in range(len(chunk))
    ]
    rows: List[List[InlineKeyboardButton]] = [
        number_buttons[j:j + 5] for j in range(0, len(number_buttons), 5)
    ]

    nav: List[InlineKeyboardButton] = []
    if page > 0:
        nav.append(InlineKeyboardButton(text="⬅️", callback_data=f"mp:{sid}:{page - 1}"))
    nav.append(InlineKeyboardButton(text="❌", callback_data=f"mx:{sid}"))
    if page < pages - 1:
        nav.append(InlineKeyboardButton(text="➡️", callback_data=f"mp:{sid}:{page + 1}"))
    rows.append(nav)

    return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=rows)


async def build_search_response(
    query: str,
    results: List[Dict[str, Any]],
    header: Optional[str] = None,
) -> Tuple[str, InlineKeyboardMarkup]:
    """Yangi qidiruv sessiyasini yaratib, birinchi sahifani qaytarish."""
    sid = await create_search_session(query, results, header=header)
    session = {"q": query, "h": header or "", "r": [_compact_track(t) for t in results[:MAX_SESSION_RESULTS]]}
    return render_results_page(session, sid, 0)
