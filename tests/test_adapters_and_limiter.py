"""
Adapter Registry, Instagram/Telegram xavfsizlik cheklovlari, Rate-Limiter
va Carousel (media_group 10 tadan bo'lish) unit-testlari.
"""
import asyncio
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

# Lokal venv da asyncpg o'rnatilmagan holat uchun mock
if "asyncpg" not in sys.modules:
    sys.modules["asyncpg"] = types.ModuleType("asyncpg")
    sys.modules["asyncpg"].Pool = object

from services.bot.handlers.media import UserRateLimiter, _send_media_result
from services.downloader.models import (
    ContentHint,
    DetectedLink,
    MediaItem,
    MediaKind,
    MediaResult,
    Platform,
    UnsupportedContentError,
)
from services.downloader.registry import AdapterRegistry


class TestAdaptersAndLimiter(unittest.TestCase):
    def test_registry_covers_all_9_platforms(self):
        reg = AdapterRegistry()
        for plat in (
            Platform.INSTAGRAM,
            Platform.TIKTOK,
            Platform.YOUTUBE,
            Platform.FACEBOOK,
            Platform.TWITTER,
            Platform.PINTEREST,
            Platform.THREADS,
            Platform.REDDIT,
            Platform.TELEGRAM,
        ):
            link = DetectedLink("https://x", "https://x", "https://x", plat, ContentHint.POST)
            self.assertIsNotNone(reg.get_adapter(link), f"Missing adapter for {plat}")

    def test_instagram_story_and_highlight_safely_rejected(self):
        reg = AdapterRegistry()
        with tempfile.TemporaryDirectory() as tmp:
            for hint in (ContentHint.STORY, ContentHint.HIGHLIGHT):
                link = DetectedLink(
                    "https://www.instagram.com/stories/u/1/",
                    "https://www.instagram.com/stories/u/1/",
                    "https://www.instagram.com/stories/u/1/",
                    Platform.INSTAGRAM,
                    hint,
                )
                with self.assertRaises(UnsupportedContentError):
                    asyncio.run(reg.download(link, Path(tmp)))

    def test_telegram_private_channel_safely_rejected(self):
        reg = AdapterRegistry()
        with tempfile.TemporaryDirectory() as tmp:
            link = DetectedLink(
                "https://t.me/c/123456/10",
                "https://t.me/c/123456/10",
                "https://t.me/c/123456/10",
                Platform.TELEGRAM,
                ContentHint.PRIVATE_POST,
            )
            with self.assertRaises(UnsupportedContentError):
                asyncio.run(reg.download(link, Path(tmp)))

    def test_user_rate_limiter(self):
        limiter = UserRateLimiter(max_active=2, min_interval=0.0)
        ok1, _ = limiter.acquire(101)
        ok2, _ = limiter.acquire(101)
        ok3, msg3 = limiter.acquire(101)
        self.assertTrue(ok1)
        self.assertTrue(ok2)
        self.assertFalse(ok3)
        self.assertIsNotNone(msg3)

        # Boshqa foydalanuvchi bloklanmasligi kerak
        ok_other, _ = limiter.acquire(202)
        self.assertTrue(ok_other)

        limiter.release(101)
        ok4, _ = limiter.acquire(101)
        self.assertTrue(ok4)

    def test_carousel_chunking_over_10_items(self):
        """12 ta rasm Telegram API limiti bo'yicha 10 + 2 qilib 2 ta media_group da yuborilishi kerak."""
        with tempfile.TemporaryDirectory() as tmp:
            items = []
            for i in range(12):
                p = Path(tmp) / f"img_{i}.jpg"
                p.write_bytes(b"\xff\xd8\xff\xe0" + b"0" * 2048)
                items.append(MediaItem(kind=MediaKind.PHOTO, path=p))

            result = MediaResult(
                platform=Platform.INSTAGRAM,
                kind=MediaKind.CAROUSEL,
                items=items,
                title="Test Carousel",
                original_url="https://www.instagram.com/p/TEST/",
            )

            mock_msg = MagicMock()
            mock_msg.from_user.id = 777
            sent_group_sizes = []

            async def fake_answer_media_group(media):
                sent_group_sizes.append(len(media))
                out = []
                for idx in range(len(media)):
                    m = MagicMock()
                    m.video = None
                    ph = MagicMock()
                    ph.file_id = f"fid_{len(sent_group_sizes)}_{idx}"
                    m.photo = [ph]
                    out.append(m)
                return out

            mock_msg.answer_media_group = AsyncMock(side_effect=fake_answer_media_group)

            with patch("services.bot.handlers.media.Database.set_cached_media", new=AsyncMock()) as mock_cache, \
                 patch("services.bot.handlers.media.Database.increment_user_downloads", new=AsyncMock()):
                asyncio.run(_send_media_result(mock_msg, result, result.original_url, "btn123"))

            self.assertEqual(sent_group_sizes, [10, 2])
            mock_cache.assert_awaited_once()
            cached_extra = mock_cache.call_args.kwargs["extra"]
            self.assertEqual(len(cached_extra["items"]), 12)


if __name__ == "__main__":
    unittest.main()
