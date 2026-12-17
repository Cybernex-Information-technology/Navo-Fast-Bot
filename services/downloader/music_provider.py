"""
Ko'p manbali tezkor musiqa qidiruv va yuklash dvigateli (Hitmotop Studio MP3 + YouTube).
Original qo'shiqlarni remix/DJ/cover versiyalaridan ustun qo'yadi va
ikki tomonlama zaxira (failover) orqali barqaror MP3 yetkazib beradi.
"""
import asyncio
from difflib import SequenceMatcher
import html
import json
import logging
import re
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import quote_plus

from core.config import MAX_AUDIO_MINUTES, MAX_BYTES
from services.downloader.http_safe import safe_download_to_path, safe_http_get
from services.downloader.ytdlp_engine import (
    download_audio_file,
    search_soundcloud_tracks,
    search_youtube_videos,
)

log = logging.getLogger("music_provider")

HITMOTOP_BASE = "https://rus.hitmotop.com"
HTTP_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "ru-RU,ru;q=0.9,en-US;q=0.8,en;q=0.7,uz;q=0.6",
    "Referer": f"{HITMOTOP_BASE}/",
}

_TRACK_BLOCK_RE = re.compile(
    r"data-musmeta='(\{.*?\})'.*?<div class=\"track__fulltime\">(\d{1,2}:\d{2}(?::\d{2})?)</div>",
    re.DOTALL,
)

# Original bo'lmagan (karaoke/cover/minus) kalit so'zlar
_UNWANTED_KEYWORDS = (
    "karaoke", "кавер", "cover", "piano version", "minus", "минус",
    "instrumental", "инструментал", "ringtone", "рингтон",
    "8d audio", "1 hour", "10 hour", "uslubida", "parodiya",
    "nightcore", "bass boosted",
)

# Remix / DJ / Extended versiyalarni asl qo'shiqdan pastga tushirish uchun
_REMIX_KEYWORDS = (
    "remix", "ремикс", " mix", "(mix", "extended", "bootleg",
    "mashup", "sped up", "slowed", "reverb", "dj ", "club edit",
    "radio edit", "vip edit", "afro soul",
)

# YouTube nomlaridan zaxira qidiruv (failover) uchun keraksiz teglarni tozalash
_YT_NOISE_RE = re.compile(
    r"(\(|\[)[^)\]]*(official|video|videoklip|klip|audio|lyric|lyrics|hd|4k|m/v|premyera|music|live|hd\s*\d+)[^)\]]*(\)|\])"
    r"|#\S+|\|\s*\d{4}.*$",
    re.IGNORECASE,
)


# ---------------------------------------------------------------------------
# YouTube "o'chirgichi": server IP si bot-tekshiruvga tushsa, har safar YouTube'ga
# urinib vaqt yo'qotmaslik uchun 30 daqiqa to'g'ridan-to'g'ri zaxira manbalarga o'tiladi.
# ---------------------------------------------------------------------------
YOUTUBE_BLOCK_SECONDS = 30 * 60
_YT_BLOCK_MARKERS = (
    "sign in to confirm",
    "not a bot",
    "requested format is not available",
    "only images are available",
    "http error 403",
)
_youtube_blocked_until = 0.0


def youtube_download_blocked() -> bool:
    return time.monotonic() < _youtube_blocked_until


def note_youtube_result(error: Optional[Exception] = None) -> None:
    """YouTube yuklash natijasini qayd etish: bloklanish xatosi — o'chirgich yonadi, muvaffaqiyat — o'chadi."""
    global _youtube_blocked_until
    if error is None:
        if _youtube_blocked_until:
            log.info("YouTube yana ishlayapti — o'chirgich o'chirildi.")
        _youtube_blocked_until = 0.0
        return
    if any(m in str(error).lower() for m in _YT_BLOCK_MARKERS):
        if not youtube_download_blocked():
            log.warning("YouTube serverni bloklayapti — %d daqiqa zaxira manbalardan yuklanadi.", YOUTUBE_BLOCK_SECONDS // 60)
        _youtube_blocked_until = time.monotonic() + YOUTUBE_BLOCK_SECONDS


def _normalize_text(text: str) -> str:
    """Taqqoslash uchun matnni kichik harf va faqat harf/raqamlarga keltirish."""
    cleaned = re.sub(r"\([^)]*\)|\[[^\]]*\]", " ", text.lower())
    cleaned = re.sub(r"[^\w\s]", " ", cleaned)
    return re.sub(r"\s+", " ", cleaned).strip()


def _dedup_key(text: str) -> str:
    """Takroriy natijalarni aniqlash uchun qo'shimcha teglardan tozalangan kalit."""
    stripped = _YT_NOISE_RE.sub(" ", text)
    return _normalize_text(stripped)


def _token_set(text: str) -> set:
    return {t for t in _normalize_text(text).split() if len(t) >= 2}


def clean_fallback_query(title: str, artist: str = "") -> str:
    """YouTube nomidagi (Official Video), #Premyera kabilarni tozalab sof qidiruv matni yasash."""
    clean_t = _YT_NOISE_RE.sub(" ", title or "")
    clean_t = re.sub(r"\s+", " ", clean_t).strip(" -—–|")
    clean_a = (artist or "").strip()
    # Sarlavhada "Ijrochi - Qo'shiq" bo'lsa, YouTube kanal nomini (masalan "Hajime") qo'shmaymiz
    if re.search(r"\s[-–—]\s", clean_t):
        return clean_t
    if clean_a and clean_a.lower() not in clean_t.lower():
        # YouTube kanal nomi ko'pincha 'VEVO', 'Official', 'Music' qo'shimchali bo'ladi
        clean_a = re.sub(r"\b(official|vevo|music|records|media|tv|channel|topic)\b", "", clean_a, flags=re.IGNORECASE).strip(" -")
        if clean_a:
            return f"{clean_a} {clean_t}".strip()
    return clean_t or (artist or "").strip()


def audio_tags_for(track: Dict[str, Any]) -> Tuple[str, str]:
    """
    Telegram audio uchun (nom, ijrochi). YouTube'da "artist" — bu kanal nomi (masalan "Hajime"),
    shuning uchun "Ijrochi - Qo'shiq (Official Audio)" sarlavhasidan to'g'ri ajratib olinadi.
    """
    title = (track.get("title") or "").strip()
    artist = (track.get("artist") or "").strip()
    if track.get("source") == "youtube":
        m = re.match(r"^(.+?)\s[-–—]\s(.+)$", title)
        if m:
            clean_title = re.sub(r"\s+", " ", _YT_NOISE_RE.sub(" ", m.group(2))).strip(" -—–|")
            return clean_title or m.group(2).strip(), m.group(1).strip()
    return title, artist


def make_track_cache_key(title: str, artist: str = "") -> str:
    """Bir xil qo'shiq turli URL orqali so'ralganda ham keshdan topish uchun kalit."""
    norm = _dedup_key(f"{artist} {title}")
    return f"track_norm:{norm}" if norm else ""


def _parse_duration(dur_str: str) -> int:
    parts = [int(p) for p in dur_str.split(":")]
    if len(parts) == 2:
        return parts[0] * 60 + parts[1]
    if len(parts) == 3:
        return parts[0] * 3600 + parts[1] * 60 + parts[2]
    return 0


def _is_valid_audio_bytes(head: bytes) -> bool:
    """Yuklangan fayl haqiqiy audio (HTML xato sahifasi emas) ekanligini tekshirish."""
    if not head or len(head) < 4:
        return False
    stripped = head.lstrip()[:16].lower()
    if stripped.startswith((b"<!doctype", b"<html", b"<head", b"{", b"error")):
        return False
    if head.startswith((b"ID3", b"OggS", b"fLaC", b"RIFF")):
        return True
    if head[0] == 0xFF and (head[1] & 0xE0) == 0xE0:
        return True
    if len(head) >= 8 and head[4:8] == b"ftyp":
        return True
    return True


async def fetch_youtube_oembed_info(url: str) -> Tuple[str, str]:
    """
    Eski dl_yt tugmalarida YouTube bloklansa, bot-check'siz oEmbed API orqali
    video sarlavhasi va muallifini olish (zaxira Hitmotop qidiruvi uchun).
    """
    oembed_url = f"https://www.youtube.com/oembed?url={quote_plus(url)}&format=json"
    try:
        async with safe_http_get(
            oembed_url,
            headers={"User-Agent": HTTP_HEADERS["User-Agent"]},
            timeout_sec=8.0,
            max_redirects=3,
        ) as (resp, _):
            if resp.status == 200:
                data = await resp.json()
                return str(data.get("title") or "").strip(), str(data.get("author_name") or "").strip()
    except Exception as e:
        log.debug("YouTube oEmbed xatosi (%s): %s", url, e)
    return "", ""


async def search_hitmotop(query: str, limit: int = 8) -> List[Dict[str, Any]]:
    """Hitmotop katalogidan to'g'ridan-to'g'ri MP3 qo'shiqlarni qidirish."""
    search_url = f"{HITMOTOP_BASE}/search?q={quote_plus(query)}"
    try:
        async with safe_http_get(
            search_url,
            headers=HTTP_HEADERS,
            timeout_sec=12.0,
            max_redirects=3,
        ) as (resp, _):
            if resp.status != 200:
                log.debug("Hitmotop status %s for query=%s", resp.status, query)
                return []
            raw = await resp.content.read(3 * 1024 * 1024)
            page_html = raw.decode("utf-8", errors="ignore")
    except Exception as e:
        log.warning("Hitmotop qidiruvda xatolik: %s", e)
        return []

    raw_tracks: List[Dict[str, Any]] = []
    for idx, match in enumerate(_TRACK_BLOCK_RE.finditer(page_html)):
        try:
            meta = json.loads(match.group(1))
            dur = _parse_duration(match.group(2))
            dl_url = str(meta.get("url") or "").strip()
            if not dl_url:
                continue
            if dl_url.startswith("/"):
                dl_url = HITMOTOP_BASE + dl_url

            artist = html.unescape(str(meta.get("artist") or "")).strip()
            title = html.unescape(str(meta.get("title") or "")).strip()
            if not title:
                continue

            is_hq = "/get/music/" in dl_url
            raw_tracks.append({
                "source": "hitmotop",
                "id": str(meta.get("id") or ""),
                "title": title,
                "artist": artist,
                "display_title": f"{artist} - {title}" if artist else title,
                "duration": dur,
                "url": dl_url,
                "img": str(meta.get("img") or ""),
                "is_hq": is_hq,
                "rank": idx,
            })
        except Exception:
            continue

    deduped: Dict[str, Dict[str, Any]] = {}
    for tr in raw_tracks:
        key = _normalize_text(f"{tr['artist']} {tr['title']}")
        existing = deduped.get(key)
        if existing is None or (tr["is_hq"] and not existing["is_hq"]):
            deduped[key] = tr

    return list(deduped.values())[:limit]


async def download_hitmotop_mp3(url: str, outdir: Path) -> Path:
    """To'g'ridan-to'g'ri HTTP orqali MP3 faylni SSRF va hajm nazorati bilan yuklab olish."""
    out_path = outdir / "track.mp3"
    return await safe_download_to_path(
        url=url,
        dest_path=out_path,
        max_bytes=MAX_BYTES,
        headers=HTTP_HEADERS,
        min_bytes=30_000,
        max_redirects=5,
        timeout_sec=45.0,
        first_chunk_validator=_is_valid_audio_bytes,
    )


def _score_track(
    track: Dict[str, Any],
    query: str,
    target_artist: str = "",
    target_title: str = "",
) -> float:
    """
    Qo'shiqning qidiruv so'roviga moslik ballini hisoblash:
    - Original qo'shiqlar va aniq mosliklar eng yuqori ball oladi
    - Remix / Mix / Extended / DJ / Cover versiyalari (foydalanuvchi so'ramagan bo'lsa) pastga tushiriladi
    - YouTube mashhurlik tartibi (rank 0..2) inobatga olinadi
    """
    q_norm = _normalize_text(query)
    q_tokens = _token_set(query)
    raw_title = track.get("title", "")
    raw_artist = track.get("artist", "")
    full_name = f"{raw_artist} {raw_title}"
    t_norm = _normalize_text(raw_title)
    a_norm = _normalize_text(raw_artist)
    full_norm = _normalize_text(full_name)
    t_tokens = _token_set(full_name)
    low_name = f" {full_name.lower()} "
    low_query = f" {query.lower()} "

    score = 0.0
    if q_tokens:
        overlap = len(q_tokens & t_tokens) / len(q_tokens)
        score += overlap * 50.0

    # Aniq sarlavha yoki ijrochi mosligiga katta bonus
    if q_norm:
        if t_norm == q_norm:
            score += 32.0
        elif full_norm == q_norm:
            score += 30.0
        elif a_norm and a_norm == q_norm:
            score += 26.0
        elif a_norm and q_norm in a_norm and len(a_norm) <= len(q_norm) + 8:
            score += 18.0
        elif q_norm in t_norm and len(t_norm) <= len(q_norm) + 12:
            score += 14.0

    # Agar aniq target_title va target_artist berilgan bo'lsa (Shazam natijasi)
    if target_title:
        tt_tokens = _token_set(target_title)
        if tt_tokens:
            title_overlap = len(tt_tokens & _token_set(raw_title + " " + full_name)) / len(tt_tokens)
            score += title_overlap * 40.0
    if target_artist:
        ta_norm = _normalize_text(target_artist)
        ta_tokens = _token_set(target_artist)
        if ta_tokens:
            artist_overlap = len(ta_tokens & t_tokens) / len(ta_tokens)
            score += artist_overlap * 30.0
            if ta_tokens & _token_set(raw_artist):
                score += 15.0
        if ta_norm and a_norm:
            sim = SequenceMatcher(None, ta_norm, a_norm).ratio()
            if sim >= 0.72:
                score += sim * 45.0
            elif sim < 0.35 and ta_norm not in full_norm:
                score -= 22.0
        elif ta_norm and ta_norm in full_norm:
            score += 30.0

    # Davomiylik tekshiruvi: normal qo'shiq 1:00 - 8:00 oralig'ida bo'ladi
    dur = int(track.get("duration") or 0)
    if 60 <= dur <= 480:
        score += 15.0
    elif dur > 900:
        score -= 40.0
    elif 0 < dur < 45:
        score -= 28.0

    # Keraksiz cover/karaoke/1 hour larni keskin pasaytirish
    for bad in _UNWANTED_KEYWORDS:
        if bad in low_name and bad not in low_query:
            score -= 32.0

    # Remix / Mix / Extended / DJ versiyalarini asl qo'shiqdan pastga tushirish
    for rmx in _REMIX_KEYWORDS:
        if rmx in low_name and rmx not in low_query:
            score -= 24.0
            break  # bitta remix uchun ortiqcha ko'p marta ayirmaslik

    # YouTube mashhurlik tartibi (eng ko'p ko'rilgan original xitlar 1-2 o'rinda keladi)
    source = track.get("source")
    rank = int(track.get("rank", 10))
    if source == "youtube" and youtube_download_blocked():
        # YouTube hozir yuklab bermayapti — darhol yuklanadigan manbalar ro'yxatda tepada tursin
        score -= 30.0
    if source == "youtube":
        if rank == 0:
            score += 22.0
        elif rank == 1:
            score += 14.0
        elif rank == 2:
            score += 8.0
        if any(tag in low_name for tag in ("official", "videoklip", "premyera", "vevo")):
            score += 6.0
    elif source == "soundcloud":
        # Serverdan bloklanmasdan yuklanadigan manba — teng bahoda ustunlik
        score += 5.0
        if rank == 0:
            score += 4.0
    elif source == "hitmotop":
        # Hitmotop studiya MP3 teng bahoda yutishi uchun muvozanatli bonus
        score += 6.0 if track.get("is_hq") else 3.0
        if rank == 0:
            score += 4.0

    return score


async def _safe_youtube_search(query: str, count: int = 6) -> List[Dict[str, Any]]:
    try:
        res = await asyncio.wait_for(
            asyncio.to_thread(search_youtube_videos, query, count),
            timeout=15.0,
        )
        for item in res:
            item["display_title"] = item["title"]
        return res
    except Exception as e:
        log.warning("YouTube qidiruvda xatolik (%s): %s", query, e)
        return []


async def _safe_soundcloud_search(query: str, count: int = 10) -> List[Dict[str, Any]]:
    try:
        res = await asyncio.wait_for(
            asyncio.to_thread(search_soundcloud_tracks, query, count),
            timeout=15.0,
        )
        for item in res:
            item["display_title"] = (
                item["title"] if re.search(r"\s[-–—]\s", item["title"]) or not item.get("artist")
                else f"{item['artist']} - {item['title']}"
            )
        return res
    except Exception as e:
        log.warning("SoundCloud qidiruvda xatolik (%s): %s", query, e)
        return []


async def search_music_tracks(
    query: str,
    limit: int = 30,
    target_artist: str = "",
    target_title: str = "",
) -> List[Dict[str, Any]]:
    """
    Foydalanuvchi qo'shiq yoki ijrochi nomini yozganda (yoki Shazam/ovoz orqali aniqlanganda):
    Hitmotop va YouTube dan parallel qidirib, original qo'shiqlarni yuqoriga chiqaradi.
    limit — sahifalash uchun umumiy natijalar soni (har sahifada 10 tadan ko'rsatiladi).
    """
    hm_res, yt_res, sc_res = await asyncio.gather(
        search_hitmotop(query, limit=20),
        _safe_youtube_search(query, count=15),
        _safe_soundcloud_search(query, count=10),
    )

    combined = list(hm_res) + list(yt_res) + list(sc_res)
    if not combined:
        return []

    combined.sort(
        key=lambda tr: _score_track(
            tr, query, target_artist=target_artist, target_title=target_title
        ),
        reverse=True,
    )

    final: List[Dict[str, Any]] = []
    seen_keys = set()
    for tr in combined:
        norm = _dedup_key(tr.get("display_title") or tr.get("title", ""))
        if not norm:
            continue
        if tr.get("duration", 0) > MAX_AUDIO_MINUTES * 60:
            continue
        if norm in seen_keys:
            continue
        seen_keys.add(norm)
        final.append(tr)
        if len(final) >= limit:
            break

    return final


async def find_full_song_candidates(
    title: str,
    artist: str = "",
    shazam_yt_url: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """
    Shazam aniqlagan qo'shiqning to'liq original MP3 variantlari ro'yxatini topadi.
    Hitmotop va YouTube dan parallel qidirib, eng aniq original mosliklarni tartiblab beradi.
    """
    clean_query = f"{artist} {title}".strip() if artist else title.strip()
    yt_query = f"{clean_query} audio"

    hm_res, yt_res = await asyncio.gather(
        search_hitmotop(clean_query, limit=8),
        _safe_youtube_search(yt_query, count=5),
    )

    if not hm_res and artist and len(title) >= 4:
        hm_res = await search_hitmotop(title, limit=4)

    candidates: List[Dict[str, Any]] = []

    if shazam_yt_url:
        candidates.append({
            "source": "youtube",
            "id": shazam_yt_url,
            "title": title,
            "artist": artist,
            "display_title": f"{artist} - {title}" if artist else title,
            "duration": 0,
            "url": shazam_yt_url,
            "_priority": 120.0,
        })

    for tr in hm_res + yt_res:
        sc = _score_track(tr, clean_query, target_artist=artist, target_title=title)
        if sc < 20.0:
            continue
        tr_copy = dict(tr)
        # Shazam aniq nomzodlarida Hitmotop studiya MP3 (VPS blokisiz) eng ishonchli ustunlikka ega
        if tr_copy.get("source") == "hitmotop" and sc >= 90.0:
            sc += 12.0
        tr_copy["_priority"] = sc
        candidates.append(tr_copy)

    candidates.sort(key=lambda x: x.get("_priority", 0.0), reverse=True)
    return candidates[:6]


async def download_track_with_fallback(
    track: Dict[str, Any],
    outdir: Path,
    fallback_query: Optional[str] = None,
) -> Tuple[Path, Dict[str, Any]]:
    """
    Tanlangan qo'shiqni yuklab oladi.
    Asosiy manba (masalan YouTube) xato bersa:
    - Agar nom bo'sh bo'lsa (eski dl_yt tugmasi), oEmbed orqali nomini tiklaydi.
    - So'rovni YouTube teglaridan tozalab zaxira manbadan (Hitmotop yoki YouTube) yuklaydi.
    """
    source = track.get("source", "youtube")
    url = track.get("url", "")
    title = track.get("title") or ""
    artist = track.get("artist") or ""
    duration = int(track.get("duration") or 0)

    # 1-urinish: Asosiy manbadan yuklash (YouTube bloklangan bo'lsa — vaqt yo'qotmasdan o'tkazib yuboriladi)
    if source == "youtube" and youtube_download_blocked():
        log.info("YouTube o'chirgichi yoqilgan — to'g'ridan-to'g'ri zaxira manbalarga o'tilmoqda.")
    else:
        try:
            return await _download_from_source(track, outdir, title, artist, duration)
        except Exception as primary_err:
            log.warning("Asosiy manbadan (%s) yuklab bo'lmadi: %s. Zaxira manbalar sinab ko'riladi...", source, primary_err)

    # 2-urinish: Zaxira qidiruv matnini tayyorlash (eski dl_yt tugmalari uchun oEmbed bilan)
    if not title and not fallback_query and source == "youtube" and url:
        oe_title, oe_author = await fetch_youtube_oembed_info(url)
        if oe_title:
            title = oe_title
            artist = artist or oe_author

    raw_query = fallback_query or clean_fallback_query(title, artist)
    query = clean_fallback_query(raw_query) if raw_query else ""
    if not query:
        raise RuntimeError("Zaxira qidiruv uchun qo'shiq nomi aniqlanmadi.")

    # 3. Boshqa manbalardan xuddi shu qo'shiqni topish: SoundCloud → Hitmotop → YouTube
    #    (nomzod qo'shiq nomiga yetarli darajada mos bo'lishi shart — boshqa qo'shiq kelib qolmasin)
    searchers = {
        "soundcloud": lambda q: _safe_soundcloud_search(q, count=6),
        "hitmotop": lambda q: search_hitmotop(q, limit=6),
        "youtube": lambda q: _safe_youtube_search(f"{q} audio", count=5),
    }
    for alt_source in ("soundcloud", "hitmotop", "youtube"):
        if alt_source == source or (alt_source == "youtube" and youtube_download_blocked()):
            continue
        try:
            alts = await searchers[alt_source](query)
        except Exception as e:
            log.warning("Zaxira qidiruv (%s) xato: %s", alt_source, e)
            continue
        scored = sorted(
            ((_score_track(a, query), a) for a in alts),
            key=lambda pair: pair[0],
            reverse=True,
        )
        for score, alt in scored[:3]:
            if score < FALLBACK_MIN_SCORE:
                break
            alt_dir = outdir / f"alt_{alt_source}_{alt.get('id') or abs(hash(alt.get('url', '')))}"
            alt_dir.mkdir(parents=True, exist_ok=True)
            try:
                path, meta = await _download_from_source(
                    alt,
                    alt_dir,
                    alt.get("title") or title,
                    alt.get("artist") or artist,
                    int(alt.get("duration") or duration or 0),
                )
                log.info("Zaxira manbadan yuklandi (%s, ball=%.0f): %s", alt_source, score, alt.get("title"))
                # Foydalanuvchi tanlagan nom va ijrochi saqlanadi
                meta["title"] = title or meta["title"]
                meta["artist"] = artist if artist and source != "youtube" else meta["artist"]
                return path, meta
            except Exception as e:
                log.warning("Zaxira %s urinishi xato: %s", alt_source, e)

    raise RuntimeError("Qo'shiqni barcha manbalardan ham yuklab bo'lmadi.")


# Zaxira nomzod qabul qilinishi uchun minimal moslik bali (nom so'zlari + davomiylik)
FALLBACK_MIN_SCORE = 45.0
# To'liq qo'shiq o'rniga qisqa parcha (preview) kelib qolmasligi uchun
MIN_FULL_TRACK_SECONDS = 45


async def _download_from_source(
    track: Dict[str, Any],
    outdir: Path,
    title: str,
    artist: str,
    duration: int,
) -> Tuple[Path, Dict[str, Any]]:
    """Bitta manbadan (hitmotop / soundcloud / youtube) to'liq qo'shiqni yuklash."""
    source = track.get("source", "youtube")
    url = track.get("url", "")
    if source == "hitmotop":
        path = await download_hitmotop_mp3(url, outdir)
        return path, {"title": title, "artist": artist, "duration": duration, "source": "hitmotop"}

    try:
        info, path = await asyncio.to_thread(download_audio_file, url, outdir)
    except Exception as e:
        if source == "youtube":
            note_youtube_result(e)
        raise
    if source == "youtube":
        note_youtube_result(None)
    real_duration = int(info.get("duration") or 0)
    if 0 < real_duration < MIN_FULL_TRACK_SECONDS and (duration == 0 or duration > 90):
        raise RuntimeError(f"Faqat {real_duration} soniyalik parcha mavjud (to'liq trek emas).")
    return path, {
        "title": title or info.get("track") or info.get("title") or "Musiqa",
        "artist": artist or info.get("artist") or info.get("uploader") or "",
        "duration": real_duration or duration or 0,
        "source": source,
    }
