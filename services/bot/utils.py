"""
Bot handlerlari uchun umumiy xavfsiz yordamchi vositalar:
- UserRateLimiter (per-user parallel so'rov va interval nazorati + xotirani tozalash)
- safe_edit_text (MessageNotModified, MessageToEditNotFound, Forbidden, RetryAfter himoyasi)
- safe_delete_message
"""
from collections import defaultdict
import logging
import time
from typing import Dict, Optional, Tuple

from aiogram.exceptions import (
    TelegramBadRequest,
    TelegramForbiddenError,
    TelegramRetryAfter,
)
from aiogram.types import Message

log = logging.getLogger("bot_utils")


class UserRateLimiter:
    """
    Har bir foydalanuvchi uchun alohida parallel so'rov va tezlik cheklovi.
    Bitta foydalanuvchi ko'p so'rov yuborsa boshqa foydalanuvchilarga xalaqit bermaydi.
    """

    def __init__(
        self,
        max_active: int = 2,
        min_interval: float = 1.5,
        max_tracked_users: int = 5000,
    ):
        self.max_active = max_active
        self.min_interval = min_interval
        self.max_tracked_users = max_tracked_users
        self._active: Dict[int, int] = defaultdict(int)
        self._last_ts: Dict[int, float] = {}

    def _prune_stale(self, now: float) -> None:
        if len(self._last_ts) <= self.max_tracked_users:
            return
        cutoff = now - max(self.min_interval * 10, 60.0)
        stale_ids = [
            uid for uid, ts in self._last_ts.items()
            if ts < cutoff and self._active.get(uid, 0) == 0
        ]
        for uid in stale_ids:
            self._last_ts.pop(uid, None)

    def acquire(self, user_id: int) -> Tuple[bool, Optional[str]]:
        now = time.monotonic()
        self._prune_stale(now)

        if self._active[user_id] >= self.max_active:
            return (
                False,
                f"⏳ Avvalgi so'rovlaringiz tugashini kuting (bir vaqtda maksimal {self.max_active} ta so'rov).",
            )

        last = self._last_ts.get(user_id, 0.0)
        if now - last < self.min_interval:
            return False, "⏳ Biroz shoshmang, 1–2 soniyadan so'ng qayta urinib ko'ring."

        self._active[user_id] += 1
        self._last_ts[user_id] = now
        return True, None

    def release(self, user_id: int) -> None:
        if self._active.get(user_id, 0) > 0:
            self._active[user_id] -= 1
        if self._active.get(user_id, 0) == 0:
            self._active.pop(user_id, None)


async def safe_edit_text(
    status: Optional[Message],
    text: str,
    parse_mode: Optional[str] = None,
    reply_markup=None,
    fallback_message: Optional[Message] = None,
) -> bool:
    """
    Telegram API edit_text xatolarini (MessageNotModified, MessageToEditNotFound,
    MessageCantBeEdited, Forbidden, RetryAfter) xavfsiz qayta ishlaydi.
    Status xabari topilmasa/o'chirilgan bo'lsa va fallback_message berilsa, yangi xabar yuboradi.
    """
    if status is not None:
        try:
            await status.edit_text(text, parse_mode=parse_mode, reply_markup=reply_markup)
            return True
        except TelegramBadRequest as e:
            low = str(e).lower()
            if "message is not modified" in low:
                return True
            log.debug("safe_edit_text TelegramBadRequest: %s", e)
        except TelegramRetryAfter as e:
            log.warning("safe_edit_text RetryAfter (%ss): %s", getattr(e, "retry_after", "?"), e)
            return False
        except TelegramForbiddenError:
            return False
        except Exception as e:
            log.debug("safe_edit_text kutilmagan xato: %s", e)

    if fallback_message is not None:
        try:
            await fallback_message.answer(text, parse_mode=parse_mode, reply_markup=reply_markup)
            return True
        except Exception as e:
            log.debug("safe_edit_text fallback answer xatosi: %s", e)
    return False


async def safe_delete_message(msg: Optional[Message]) -> None:
    """Status xabarini xavfsiz o'chirish."""
    if msg is None:
        return
    try:
        await msg.delete()
    except Exception:
        pass
