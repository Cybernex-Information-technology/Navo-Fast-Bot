"""
Musiqani audio va videodan aniqlash xizmati (Shazam AI + Metadata).
Instagram Reels, TikTok va YouTube videolaridan to'liq original qo'shiqni
ko'p bosqichli Shazam tahlili (ovoz normallashtirish + tezlashtirilgan/sekinlashtirilgan
reel'larni to'g'rilash) orqali aniq topib beradi.
"""
import asyncio
import json
import logging
import re
import subprocess
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

log = logging.getLogger("recognizer")

# Instagram/TikTok ning foydalanuvchi o'zi qo'ygan asl ovoz belgilari (haqiqiy qo'shiq nomi emas)
GENERIC_PHRASES = (
    "original audio",
    "original sound",
    "asl audio",
    "asl ovoz",
    "original ton",
    "son original",
    "suono originale",
    "sonido original",
    "ursprünglicher ton",
    "som original",
    "orijinal ses",
    "оригинальный звук",
    "оригинальное аудио",
    "video by ",
    "audio by ",
    "sound by ",
    "reel by ",
    "instagram video",
    "tiktok video",
)

GENERIC_EXACT = {
    "original", "sound", "audio", "unknown", "nomsiz",
    "voice", "audio track", "track", "music", "video", "reel",
}


def is_generic_audio(name: Optional[str]) -> bool:
    """Audio nomi Instagram/TikTok dagi umumiy 'original sound' ekanligini tekshirish."""
    if not name:
        return True
    cleaned = str(name).strip().lower()
    if len(cleaned) < 2:
        return True
    if cleaned in GENERIC_EXACT:
        return True
    for phrase in GENERIC_PHRASES:
        if phrase in cleaned:
            return True
    return False


def extract_song_from_caption(text: str) -> Optional[Tuple[str, str]]:
    """
    Faqat aniq 'Ijrochi - Qo'shiq nomi' ko'rinishidagi sarlavhadan ajratib olish.
    Oddiy Instagram izohlarini (caption) qo'shiq nomi deb adashtirmaydi.
    """
    if not text:
        return None
    first_line = text.strip().splitlines()[0].strip()
    cleaned = re.sub(r"[#@]\S+", "", first_line)
    cleaned = re.sub(r"https?://\S+", "", cleaned).strip()
    if len(cleaned) < 5 or len(cleaned) > 75 or is_generic_audio(cleaned):
        return None
    for sep in (" — ", " – ", " - "):
        if sep in cleaned:
            parts = cleaned.split(sep, 1)
            artist = parts[0].strip(" -—–|•\"'")
            title = parts[1].strip(" -—–|•\"'")
            if 2 <= len(artist) <= 35 and 2 <= len(title) <= 45:
                if not is_generic_audio(artist) and not is_generic_audio(title):
                    return title, artist
    return None


def _probe_audio_duration(file_path: Path) -> float:
    """Audio fayl davomiyligini soniyalarda aniqlash."""
    try:
        cmd = [
            "ffprobe", "-v", "error",
            "-show_entries", "format=duration",
            "-of", "json",
            str(file_path),
        ]
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=10)
        data = json.loads(res.stdout)
        dur = data.get("format", {}).get("duration")
        return float(dur) if dur else 0.0
    except Exception:
        return 0.0


def _make_shazam_sample(
    input_path: Path,
    output_path: Path,
    start_sec: float = 0.0,
    duration_sec: float = 15.0,
    atempo: Optional[float] = None,
) -> bool:
    """Shazam uchun toza, balandligi normallashtirilgan (loudnorm) mono WAV namuna tayyorlash."""
    try:
        filters = ["loudnorm"]
        if atempo and atempo != 1.0:
            filters.append(f"atempo={atempo:.2f}")

        cmd = ["ffmpeg", "-y"]
        if start_sec > 0.5:
            cmd.extend(["-ss", f"{start_sec:.1f}"])
        cmd.extend([
            "-i", str(input_path),
            "-t", f"{duration_sec:.1f}",
            "-vn",
            "-af", ",".join(filters),
            "-ac", "1",
            "-ar", "44100",
            str(output_path),
        ])
        subprocess.run(cmd, check=True, capture_output=True, timeout=30)
        return output_path.is_file() and output_path.stat().st_size > 8000
    except Exception as e:
        log.debug("Shazam sample tayyorlashda xatolik: %s", e)
        return False


async def _try_shazam(shazam: Any, audio_path: Path) -> Optional[Tuple[str, str]]:
    """Bitta audio namunasini Shazam orqali tahlil qilish."""
    try:
        out = await asyncio.wait_for(shazam.recognize(str(audio_path)), timeout=10.0)
        track = out.get("track") if isinstance(out, dict) else None
        if track and track.get("title"):
            title = str(track.get("title", "")).strip()
            subtitle = str(track.get("subtitle", "")).strip()
            if title:
                return title, subtitle
    except Exception as e:
        log.debug("Shazam urinishi xato (%s): %s", audio_path.name, e)
    return None


def _build_shazam_client():
    """Tezkor retry sozlamali Shazam klienti (bot qotib qolmasligi uchun)."""
    from shazamio import Shazam
    try:
        from aiohttp_retry import ExponentialRetry
        from shazamio.client import HTTPClient
        client = HTTPClient(
            retry_options=ExponentialRetry(
                attempts=3,
                max_timeout=6,
                statuses={500, 502, 503, 504, 429},
            )
        )
        return Shazam(http_client=client), client
    except Exception:
        return Shazam(), None


async def recognize_track(
    media_path: Path, media_info: Optional[Dict[str, Any]] = None
) -> Optional[Tuple[str, str]]:
    """
    Qo'shiq nomi va ijrochisini aniqlaydi:
    1. Rasmiy metama'lumotlar (TikTok/Instagram rasmiy track nomi).
    2. Shazam AI — ko'p nuqtali tahlil (boshi, o'rtasi, oxiriga yaqin + loudnorm).
    3. Shazam AI — sped-up / slowed (tezlashtirilgan/sekinlashtirilgan) reel'lar uchun temp to'g'rilash.
    4. Zaxira: aniq 'Ijrochi - Qo'shiq' ko'rinishidagi video sarlavhasi.
    """
    # 1. Rasmiy metama'lumotlarni tekshirish
    if media_info:
        track = media_info.get("track") or media_info.get("music_title") or media_info.get("sound_title")
        artist = media_info.get("artist") or media_info.get("music_artist") or ""
        if track and not is_generic_audio(str(track)):
            clean_track = str(track).strip()
            clean_artist = str(artist).strip() if not is_generic_audio(str(artist)) else ""
            # Agar Instagram 'artist' o'rniga foydalanuvchi nikini qo'ymagan va track aniq bo'lsa
            if clean_artist or len(clean_track) >= 3:
                log.info("Metama'lumotdan musiqa topildi: %s — %s", clean_artist, clean_track)
                return clean_track, clean_artist

    # 2. Shazam AI (ko'p bosqichli, tez va qotmaydigan)
    custom_client = None
    try:
        duration = await asyncio.to_thread(_probe_audio_duration, media_path)
        shazam, custom_client = _build_shazam_client()

        async with shazam:
            # 2.1. To'g'ridan-to'g'ri faylning o'zini tahlil qilish
            found = await _try_shazam(shazam, media_path)
            if found:
                log.info("Shazam (1-urinish, to'g'ridan-to'g'ri) aniqladi: %s — %s", found[1], found[0])
                return found

            # 2.2. Audio davomiyligiga qarab eng yaxshi nuqtalardan loudnorm WAV kesish
            offsets = []
            if duration >= 28:
                offsets = [duration * 0.25, duration * 0.58]
            elif duration >= 14:
                offsets = [duration * 0.25]
            else:
                offsets = [0.0]

            for idx, start_pos in enumerate(offsets, 2):
                sample_wav = media_path.with_name(f"shz_slice_{idx}.wav")
                ok = await asyncio.to_thread(
                    _make_shazam_sample, media_path, sample_wav, start_pos, 15.0, None
                )
                if ok:
                    found = await _try_shazam(shazam, sample_wav)
                    if found:
                        log.info("Shazam (%d-urinish, %.1fs) aniqladi: %s — %s", idx, start_pos, found[1], found[0])
                        return found

            # 2.3. Tezlashtirilgan (sped-up) yoki sekinlashtirilgan (slowed) reel'lar uchun parallel tahlil
            mid_start = duration * 0.20 if duration >= 12 else 0.0
            tempo_files = []
            for label, tempo in (("spedup", 0.87), ("slowed", 1.15)):
                tempo_wav = media_path.with_name(f"shz_{label}.wav")
                ok = await asyncio.to_thread(
                    _make_shazam_sample, media_path, tempo_wav, mid_start, 15.0, tempo
                )
                if ok:
                    tempo_files.append((label, tempo_wav))

            if tempo_files:
                results = await asyncio.gather(*(_try_shazam(shazam, p) for _, p in tempo_files))
                for (label, _), res in zip(tempo_files, results):
                    if res:
                        log.info("Shazam (%s to'g'rilash) aniqladi: %s — %s", label, res[1], res[0])
                        return res

    except Exception as e:
        log.warning("Shazam tahlilida xatolik: %s", e)
    finally:
        if custom_client is not None:
            try:
                await custom_client.close()
            except Exception:
                pass

    # 3. Zaxira: faqat aniq 'Ijrochi - Qo'shiq' formatidagi sarlavha
    if media_info:
        for field in ("title", "description"):
            val = media_info.get(field)
            if val:
                parsed = extract_song_from_caption(str(val))
                if parsed:
                    log.info("Sarlavhadan qo'shiq ajratildi: %s — %s", parsed[1], parsed[0])
                    return parsed

    return None
