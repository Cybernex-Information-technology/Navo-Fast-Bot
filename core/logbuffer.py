"""
Oxirgi log yozuvlarini xotirada saqlovchi halqa bufer (admin /logs buyrug'i uchun).
Server konsoliga kirmasdan, Telegram orqali so'nggi xato va ogohlantirishlarni ko'rish imkonini beradi.
"""
import logging
from collections import deque
from typing import Deque, List

# Juda ko'p yoziladigan, foydasiz INFO yozuvlar (xatolari baribir saqlanadi)
_NOISY_INFO_PREFIXES = ("aiogram", "shazamio_core", "symphonia", "httpx", "faster_whisper")


class RingBufferHandler(logging.Handler):
    def __init__(self, capacity: int = 400):
        super().__init__(level=logging.INFO)
        self.records: Deque[str] = deque(maxlen=capacity)
        self.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s", "%m-%d %H:%M:%S"))

    def emit(self, record: logging.LogRecord) -> None:
        try:
            if record.levelno < logging.WARNING and record.name.startswith(_NOISY_INFO_PREFIXES):
                return
            self.records.append(self.format(record))
        except Exception:
            pass

    def tail(self, count: int = 40, min_level: int = logging.INFO) -> List[str]:
        items = list(self.records)
        if min_level > logging.INFO:
            names = {logging.getLevelName(lvl) for lvl in (logging.WARNING, logging.ERROR, logging.CRITICAL) if lvl >= min_level}
            items = [line for line in items if any(f"[{n}]" in line for n in names)]
        return items[-max(1, count):]


LOG_BUFFER = RingBufferHandler()
