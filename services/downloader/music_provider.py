"""
Ko'p manbali tezkor musiqa qidiruv va yuklash dvigateli (Hitmotop Studio MP3 + YouTube).
Serverda YouTube cheklovi (bot-check / 403) bo'lgan taqdirda ham to'liq MP3 qo'shiqlarni
barqaror va yuqori tezlikda yuklab beradi.
"""
import asyncio
from difflib import SequenceMatcher
import html
import json
import logging
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import quote_plus

import aiohttp

from core.config import MAX_AUDIO_MINUTES, MAX_BYTES
from services.downloader.ytdlp_engine import download_audio_file, search_youtube_videos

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

_UNWANTED_KEYWORDS = (
    "karaoke", "кавер", "cover", "piano version", "minus", "минус",
    "instrumental", "инструментал", "ringtone", "рингтон",
    "8d audio", "1 hour", "10 hour", "uslubida", "parodiya",
)


def _normalize_text(text: str) -> str:
    """Taqqoslash uchun matnni kichik harf va faqat harf/raqamlarga keltirish."""
    cleaned = re.sub(r"\([^)]*\)|\[[^\]]*\]", " ", text.lower())
    cleaned = re.sub(r"[^\w\s]", " ", cleaned)
    return re.sub(r"\s+", " ", cleaned).strip()


def _token_set(text: str) -> set:
    return {t for t in _normalize_text(text).split() if len(t) >= 2}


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
    # HTML yoki JSON sahifa bo'lsa rad etish
    stripped = head.lstrip()[:16].lower()
    if stripped.startswith((b"<!doctype", b"<html", b"<head", b"{", b"error")):
        return False
    # MP3 (ID3 tag yoki MPEG frame sync), M4A/MP4, OGG, FLAC, WAV
    if head.startswith((b"ID3", b"OggS", b"fLaC", b"RIFF")):
        return True
    if head[0] == 0xFF and (head[1] & 0xE0) == 0xE0:
        return True
    if len(head) >= 8 and head[4:8] == b"ftyp":
        return True
    return True


async def search_hitmotop(query: str, limit: int = 8) -> List[Dict[str, Any]]:
    """Hitmotop katalogidan to'g'ridan-to'g'ri MP3 qo'shiqlarni qidirish."""
    search_url = f"{HITMOTOP_BASE}/search?q={quote_plus(query)}"
    timeout = aiohttp.ClientTimeout(total=12)
    try:
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.get(search_url, headers=HTTP_HEADERS) as resp:
                if resp.status != 200:
                    log.debug("Hitmotop status %s for query=%s", resp.status, query)
                    return []
                page_html = await resp.text()
    except Exception as e:
        log.warning("Hitmotop qidiruvda xatolik: %s", e)
        return []

    raw_tracks: List[Dict[str, Any]] = []
    for match in _TRACK_BLOCK_RE.finditer(page_html):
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

            # /get/music/ yuqori bitreyt (256-320 kbps), /get/cuts/ 128 kbps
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
            })
        except Exception:
            continue

    # Bir xil (artist, title) takrorlarini olib tashlash, yuqori bitreytlisini saqlash
    deduped: Dict[str, Dict[str, Any]] = {}
    for tr in raw_tracks:
        key = _normalize_text(f"{tr['artist']} {tr['title']}")
        existing = deduped.get(key)
        if existing is None or (tr["is_hq"] and not existing["is_hq"]):
            deduped[key] = tr

    return list(deduped.values())[:limit]


async def download_hitmotop_mp3(url: str, outdir: Path) -> Path:
    """To'g'ridan-to'g'ri HTTP orqali MP3 faylni yuklab olish va tekshirish."""
    out_path = outdir / "track.mp3"
    timeout = aiohttp.ClientTimeout(total=45, sock_read=20)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        async with session.get(url, headers=HTTP_HEADERS, allow_redirects=True) as resp:
            if resp.status != 200:
                raise RuntimeError(f"MP3 yuklashda HTTP xato: {resp.status}")

            total = 0
            first_chunk = b""
            with open(out_path, "wb") as f:
                async for chunk in resp.content.iter_chunked(65536):
                    if not first_chunk:
                        first_chunk = chunk[:32]
                        if not _is_valid_audio_bytes(first_chunk):
                            raise RuntimeError("Yuklangan fayl haqiqiy audio emas.")
                    total += len(chunk)
                    if total > MAX_BYTES:
                        raise RuntimeError("Audio fayl 50 MB limitidan oshib ketdi.")
                    f.write(chunk)

    if total < 30_000:
        out_path.unlink(missing_ok=True)
        raise RuntimeError(f"Audio fayl juda kichik ({total} bayt).")

    return out_path


def _score_track(track: Dict[str, Any], query: str, target_artist: str = "", target_title: str = "") -> float:
    """Qo'shiqning qidiruv so'roviga moslik ballini hisoblash."""
    q_tokens = _token_set(query)
    full_name = f"{track.get('artist', '')} {track.get('title', '')}"
    t_tokens = _token_set(full_name)
    low_name = full_name.lower()
    low_query = query.lower()

    score = 0.0
    if q_tokens:
        overlap = len(q_tokens & t_tokens) / len(q_tokens)
        score += overlap * 50.0

    # Agar aniq target_title va target_artist berilgan bo'lsa (Shazam natijasi)
    if target_title:
        tt_tokens = _token_set(target_title)
        if tt_tokens:
            title_overlap = len(tt_tokens & _token_set(track.get("title", "") + " " + full_name)) / len(tt_tokens)
            score += title_overlap * 40.0
    if target_artist:
        ta_norm = _normalize_text(target_artist)
        tr_artist_norm = _normalize_text(track.get("artist", ""))
        full_norm = _normalize_text(full_name)
        ta_tokens = _token_set(target_artist)
        if ta_tokens:
            artist_overlap = len(ta_tokens & t_tokens) / len(ta_tokens)
            score += artist_overlap * 30.0
            if ta_tokens & _token_set(track.get("artist", "")):
                score += 15.0
        # Fuzzy (taxminiy) solishtirish: Shakhzoda <-> Shahzoda, Shohruh <-> Shoxrux kabi farqlar uchun
        if ta_norm and tr_artist_norm:
            sim = SequenceMatcher(None, ta_norm, tr_artist_norm).ratio()
            if sim >= 0.72:
                score += sim * 45.0
            elif sim < 0.35 and ta_norm not in full_norm:
                score -= 20.0
        elif ta_norm and ta_norm in full_norm:
            score += 30.0

    # Davomiylik tekshiruvi: normal qo'shiq 1:00 - 8:00 oralig'ida bo'ladi
    dur = int(track.get("duration") or 0)
    if 60 <= dur <= 480:
        score += 15.0
    elif dur > 900:  # 15+ daqiqalik albom/mikslar
        score -= 35.0
    elif 0 < dur < 45:  # juda qisqa parcha
        score -= 25.0

    # Keraksiz cover/karaoke/1 hour larni pasaytirish (agar foydalanuvchi o'zi so'ramagan bo'lsa)
    for bad in _UNWANTED_KEYWORDS:
        if bad in low_name and bad not in low_query:
            score -= 25.0

    # Hitmotop studiya MP3 bo'lsa (serverda tez va YouTube blokisiz) qo'shimcha ustunlik
    if track.get("source") == "hitmotop":
        score += 12.0 if track.get("is_hq") else 8.0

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


async def search_music_tracks(query: str, limit: int = 5) -> List[Dict[str, Any]]:
    """
    Foydalanuvchi qo'shiq yoki ijrochi nomini yozganda:
    Hitmotop va YouTube dan parallel qidirib, eng sifatli va mos natijalarni qaytaradi.
    """
    hm_res, yt_res = await asyncio.gather(
        search_hitmotop(query, limit=8),
        _safe_youtube_search(query, count=6),
    )

    combined = list(hm_res) + list(yt_res)
    if not combined:
        return []

    # Ball bo'yicha saralash
    combined.sort(key=lambda tr: _score_track(tr, query), reverse=True)

    # Takrorlarni olib tashlash (lekin eng yaxshi versiyasini saqlash)
    final: List[Dict[str, Any]] = []
    seen_keys = set()
    for tr in combined:
        norm = _normalize_text(tr.get("display_title") or tr.get("title", ""))
        if not norm:
            continue
        # Juda uzun albomlarni ro'yxat boshida tiqmaslik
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
    Hitmotop va YouTube dan parallel qidirib, eng aniq mosliklarni tartiblab beradi.
    """
    clean_query = f"{artist} {title}".strip() if artist else title.strip()
    yt_query = f"{clean_query} audio"

    hm_res, yt_res = await asyncio.gather(
        search_hitmotop(clean_query, limit=6),
        _safe_youtube_search(yt_query, count=5),
    )

    # Agar artist + title bo'yicha Hitmotop topolmasa, faqat title bilan ham tekshirish
    if not hm_res and artist and len(title) >= 4:
        hm_res = await search_hitmotop(title, limit=4)

    candidates: List[Dict[str, Any]] = []

    # Agar Shazam o'zi rasmiy YouTube havolasini bergan bo'lsa
    if shazam_yt_url:
        candidates.append({
            "source": "youtube",
            "id": shazam_yt_url,
            "title": title,
            "artist": artist,
            "display_title": f"{artist} - {title}" if artist else title,
            "duration": 0,
            "url": shazam_yt_url,
            "_priority": 105.0,
        })

    for tr in hm_res + yt_res:
        sc = _score_track(tr, clean_query, target_artist=artist, target_title=title)
        # Moslik juda past bo'lgan tasodifiy natijalarni chiqarib tashlash
        if sc < 20.0:
            continue
        tr_copy = dict(tr)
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
    Agar asosiy manba (masalan YouTube) xato bersa, avtomatik ravishda zaxira manbadan
    (Hitmotop yoki YouTube) xuddi shu qo'shiqning to'liq MP3 sini yuklab beradi!
    """
    source = track.get("source", "youtube")
    url = track.get("url", "")
    title = track.get("title") or ""
    artist = track.get("artist") or ""
    duration = int(track.get("duration") or 0)
    query = fallback_query or f"{artist} {title}".strip()

    # 1-urinish: Asosiy manbadan yuklash
    try:
        if source == "hitmotop":
            path = await download_hitmotop_mp3(url, outdir)
            return path, {"title": title, "artist": artist, "duration": duration, "source": "hitmotop"}
        else:
            info, path = await asyncio.to_thread(download_audio_file, url, outdir)
            return path, {
                "title": title or info.get("track") or info.get("title") or "Musiqa",
                "artist": artist or info.get("artist") or info.get("uploader") or "",
                "duration": int(info.get("duration") or duration or 0),
                "source": "youtube",
            }
    except Exception as primary_err:
        log.warning("Asosiy manbadan (%s) yuklab bo'lmadi: %s. Zaxira manba sinab ko'riladi...", source, primary_err)

    # 2-urinish: Zaxira manba (YouTube xato bersa -> Hitmotop, Hitmotop xato bersa -> YouTube)
    if not query:
        raise RuntimeError("Zaxira qidiruv uchun qo'shiq nomi yo'q.")

    if source == "youtube":
        hm_alts = await search_hitmotop(query, limit=3)
        for alt in hm_alts:
            try:
                path = await download_hitmotop_mp3(alt["url"], outdir)
                return path, {
                    "title": alt["title"] or title,
                    "artist": alt["artist"] or artist,
                    "duration": alt["duration"] or duration,
                    "source": "hitmotop",
                }
            except Exception as e:
                log.warning("Zaxira Hitmotop urinishi xato: %s", e)
    else:
        yt_alts = await _safe_youtube_search(f"{query} audio", count=3)
        for alt in yt_alts:
            try:
                info, path = await asyncio.to_thread(download_audio_file, alt["url"], outdir)
                return path, {
                    "title": title or info.get("track") or info.get("title") or "Musiqa",
                    "artist": artist or info.get("artist") or info.get("uploader") or "",
                    "duration": int(info.get("duration") or duration or 0),
                    "source": "youtube",
                }
            except Exception as e:
                log.warning("Zaxira YouTube urinishi xato: %s", e)

    raise RuntimeError("Qo'shiqni barcha manbalardan ham yuklab bo'lmadi.")
