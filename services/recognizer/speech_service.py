"""
Ovozli xabarni matnga aylantirish (Speech-to-Text) — faster-whisper, serverning o'zida.
Foydalanuvchi ovozli xabarda "Miyagi" yoki "Shahzoda Ko'zlarim" desa, bot shu matn
bo'yicha qo'shiq qidiradi (SongFast kabi).

- Model birinchi so'rovda (yoki bot ishga tushganda fonda) bir marta yuklanadi.
- Bir vaqtda faqat 1 ta transkripsiya (CPU ni band qilib qo'ymaslik uchun).
- faster-whisper o'rnatilmagan yoki WHISPER_ENABLED=false bo'lsa, jimgina None qaytaradi.
"""
import asyncio
import logging
import re
import subprocess
import threading
from pathlib import Path
from typing import Any, Optional

from core.config import (
    WHISPER_CACHE_DIR,
    WHISPER_ENABLED,
    WHISPER_MODEL,
    WHISPER_THREADS,
)

log = logging.getLogger("speech")

# Qisqa so'rovlarda Whisper'ni qo'shiq/ijrochi nomlariga yo'naltiruvchi kontekst
_INITIAL_PROMPT = (
    "Qo'shiq yoki ijrochi nomi. Название песни или исполнителя. "
    "Miyagi, Andy Panda, Jah Khalib, Shahzoda, Ummon, Xamdam Sobirov, Ozoda, "
    "Konsta, Rayhon, The Weeknd, Eminem."
)

# Whisper ba'zan sukunatda "to'qib" chiqaradigan tipik iboralar
_HALLUCINATIONS = {
    "продолжение следует", "субтитры", "спасибо за просмотр", "thank you",
    "thanks for watching", "subscribe", "редактор субтитров", "you",
}

_model: Any = None
_model_lock = threading.Lock()
_model_failed = False
_TRANSCRIBE_SEMAPHORE = asyncio.Semaphore(1)


def clean_transcript(text: Optional[str]) -> Optional[str]:
    """Whisper natijasini qidiruv so'roviga yaroqli holga keltirish."""
    if not text:
        return None
    cleaned = re.sub(r"\s+", " ", text).strip()
    cleaned = cleaned.strip(" .,!?;:…\"'«»-—")
    if len(cleaned) < 2:
        return None
    if cleaned.lower() in _HALLUCINATIONS:
        return None
    # Faqat tinish belgilari yoki raqamlardan iborat natijani rad etish
    if not re.search(r"[^\W\d_]", cleaned):
        return None
    return cleaned[:80]


def _load_model() -> Any:
    global _model, _model_failed
    if _model is not None or _model_failed:
        return _model
    with _model_lock:
        if _model is not None or _model_failed:
            return _model
        try:
            from faster_whisper import WhisperModel

            Path(WHISPER_CACHE_DIR).mkdir(parents=True, exist_ok=True)
            log.info("Whisper modeli yuklanmoqda: %s (cpu, int8)...", WHISPER_MODEL)
            _model = WhisperModel(
                WHISPER_MODEL,
                device="cpu",
                compute_type="int8",
                cpu_threads=max(1, WHISPER_THREADS),
                download_root=WHISPER_CACHE_DIR,
            )
            log.info("Whisper modeli tayyor: %s", WHISPER_MODEL)
        except Exception as e:
            _model_failed = True
            log.warning("Whisper modelini yuklab bo'lmadi (ovozli qidiruv o'chirildi): %s", e)
    return _model


SAMPLE_RATE = 16000
MAX_VOICE_SECONDS = 60


def decode_audio_ffmpeg(audio_path: Path, max_seconds: int = MAX_VOICE_SECONDS):
    """
    Audioni ffmpeg orqali 16 kHz mono float32 massivga o'qish.
    faster-whisper'ning o'z PyAV dekoderi yangi PyAV versiyalarida ishlamaydi
    ("open() got an unexpected keyword argument 'metadata_errors'"), shuning uchun
    serverdagi ffmpeg ishlatiladi — kutubxona versiyalariga bog'liq emas.
    """
    import numpy as np

    cmd = [
        "ffmpeg", "-nostdin", "-loglevel", "error",
        "-i", str(audio_path),
        "-t", str(max_seconds),
        "-f", "s16le", "-acodec", "pcm_s16le",
        "-ac", "1", "-ar", str(SAMPLE_RATE),
        "-",
    ]
    res = subprocess.run(cmd, capture_output=True, timeout=30)
    if res.returncode != 0 or not res.stdout:
        raise RuntimeError(f"ffmpeg audioni o'qiy olmadi: {res.stderr.decode(errors='ignore')[-200:]}")
    return np.frombuffer(res.stdout, dtype=np.int16).astype(np.float32) / 32768.0


def _transcribe_sync(audio_path: Path) -> Optional[str]:
    model = _load_model()
    if model is None:
        return None
    audio = decode_audio_ffmpeg(audio_path)
    if audio.size < SAMPLE_RATE // 4:  # 0.25 soniyadan qisqa
        return None
    segments, info = model.transcribe(
        audio,
        beam_size=5,
        vad_filter=True,
        condition_on_previous_text=False,
        without_timestamps=True,
        initial_prompt=_INITIAL_PROMPT,
    )
    parts = []
    for seg in segments:
        # Juda ishonchsiz yoki "nutq yo'q" segmentlarni tashlab yuborish
        if getattr(seg, "no_speech_prob", 0.0) > 0.8:
            continue
        parts.append(seg.text)
    text = " ".join(parts)
    log.info(
        "Whisper natijasi (til=%s, p=%.2f): %r",
        getattr(info, "language", "?"),
        float(getattr(info, "language_probability", 0.0) or 0.0),
        text[:120],
    )
    return clean_transcript(text)


def is_enabled() -> bool:
    return WHISPER_ENABLED and not _model_failed


async def warmup() -> None:
    """Bot ishga tushganda modelni fonda oldindan yuklab qo'yish (birinchi ovoz tez javob olsin)."""
    if not WHISPER_ENABLED:
        return
    await asyncio.to_thread(_load_model)


async def transcribe_voice(audio_path: Path, timeout: float = 40.0) -> Optional[str]:
    """Ovozli xabarni matnga aylantiradi. Xato yoki o'chirilgan bo'lsa None qaytaradi."""
    if not is_enabled():
        return None
    try:
        async with _TRANSCRIBE_SEMAPHORE:
            return await asyncio.wait_for(
                asyncio.to_thread(_transcribe_sync, audio_path), timeout=timeout
            )
    except asyncio.TimeoutError:
        log.warning("Whisper transkripsiyasi vaqti tugadi (%ss)", timeout)
    except Exception as e:
        log.warning("Whisper transkripsiyasida xato: %s", e)
    return None
