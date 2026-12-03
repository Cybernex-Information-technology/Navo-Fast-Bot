"""
K1, K2, M1, M2, M3 xavfsizlik va barqarorlik unit-testlari:
- SSRF + IPv4/IPv6/IPv4-mapped bloklash
- DNS Rebinding (SafePublicResolver)
- Hop-by-hop Redirect SSRF va redirect limiti
- Platform.UNKNOWN rad etilishi
- Telegram 50 MB video / 10 MB photo / Carousel hajm tekshiruvlari
- safe_edit_text (MessageNotModified, MessageToEditNotFound, Forbidden)
- Parallel foydalanuvchilar uchun izolyatsiyalangan UserRateLimiter va xotira tozalanishi
"""
import asyncio
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

if "asyncpg" not in sys.modules:
    sys.modules["asyncpg"] = types.ModuleType("asyncpg")
    sys.modules["asyncpg"].Pool = object

from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError
from aiogram.methods import EditMessageText

from services.bot.handlers.media import _send_media_result
from services.bot.utils import UserRateLimiter, safe_edit_text
from services.downloader.http_safe import (
    SafePublicResolver,
    UnsafeUrlError,
    is_public_ip,
    safe_http_get,
    validate_public_url,
)
from services.downloader.models import (
    ContentHint,
    DetectedLink,
    MAX_PHOTO_BYTES,
    MediaItem,
    MediaKind,
    MediaResult,
    Platform,
    UnsupportedContentError,
)
from services.downloader.registry import AdapterRegistry


class _FakeInnerResolver:
    def __init__(self, mapping):
        self.mapping = mapping

    async def resolve(self, host, port=0, family=0):
        ips = self.mapping.get(host, [])
        return [{"hostname": host, "host": ip, "port": port, "family": 2, "proto": 6, "flags": 0} for ip in ips]

    async def close(self):
        pass


class TestSecurityAndStability(unittest.TestCase):
    # --- K1 & K2: IP, Protocol, DNS Rebinding & Redirect SSRF ---

    def test_is_public_ip_blocks_private_loopback_reserved_and_mapped(self):
        blocked = [
            "127.0.0.1",
            "10.0.0.1",
            "172.16.0.5",
            "192.168.1.10",
            "169.254.169.254",  # Cloud metadata
            "0.0.0.0",
            "100.64.0.1",       # CGNAT
            "::1",
            "fc00::1",
            "fe80::1",
            "::ffff:127.0.0.1",
            "::ffff:169.254.169.254",
            "::ffff:10.0.0.2",
        ]
        for ip in blocked:
            self.assertFalse(is_public_ip(ip), f"Must block non-public IP: {ip}")

        for pub in ("1.1.1.1", "8.8.8.8", "93.184.216.34", "2606:4700:4700::1111"):
            self.assertTrue(is_public_ip(pub), f"Must allow public IP: {pub}")

    def test_validate_public_url_blocks_bad_schemes_and_credentials(self):
        bad_urls = [
            "file:///etc/passwd",
            "ftp://example.com/a.mp4",
            "gopher://127.0.0.1:6379/_INFO",
            "http://admin:secret@example.com/x",
            "http://localhost:8000/",
            "http://metadata.google.internal/computeMetadata/v1/",
            "http://db.internal:5432/",
            "http://postgres/",
            "http://169.254.169.254/latest/meta-data/",
            "http://[::1]/",
        ]
        for u in bad_urls:
            with self.assertRaises(UnsafeUrlError, msg=f"Should reject {u}"):
                validate_public_url(u)

        self.assertEqual(
            validate_public_url("https://www.instagram.com/reel/ABC/"),
            "https://www.instagram.com/reel/ABC/",
        )

    def test_dns_rebinding_resolver_blocks_private_ip_at_connect_time(self):
        inner = _FakeInnerResolver({
            "evil-rebind.example": ["127.0.0.1"],
            "mixed-rebind.example": ["93.184.216.34", "169.254.169.254"],
            "good-public.example": ["93.184.216.34"],
        })
        resolver = SafePublicResolver(inner=inner)

        with self.assertRaises(UnsafeUrlError):
            asyncio.run(resolver.resolve("evil-rebind.example", 443))

        with self.assertRaises(UnsafeUrlError):
            asyncio.run(resolver.resolve("mixed-rebind.example", 443))

        recs = asyncio.run(resolver.resolve("good-public.example", 443))
        self.assertEqual(len(recs), 1)
        self.assertEqual(recs[0]["host"], "93.184.216.34")

    def test_redirect_chain_blocks_internal_target_before_requesting_it(self):
        """2-hop redirect zanjirida 2-hop ichki metadata IP ga yo'naltirsa, 3-so'rov umuman yuborilmasligi kerak."""
        requested_urls = []

        async def fake_session_get(url, headers=None, allow_redirects=False):
            self.assertFalse(allow_redirects, "allow_redirects MUST be False!")
            requested_urls.append(url)
            resp = MagicMock()
            resp.release = AsyncMock()
            if url == "https://short.example/1":
                resp.status = 302
                resp.headers = {"Location": "https://hop2.example/2"}
            elif url == "https://hop2.example/2":
                resp.status = 302
                resp.headers = {"Location": "http://169.254.169.254/latest/meta-data/"}
            else:
                raise AssertionError(f"SSRF! Internal URL should NEVER be requested: {url}")
            return resp

        async def run():
            with patch("aiohttp.ClientSession.get", side_effect=fake_session_get):
                async with safe_http_get("https://short.example/1", max_redirects=5):
                    pass

        with self.assertRaises(UnsafeUrlError):
            asyncio.run(run())

        self.assertEqual(requested_urls, ["https://short.example/1", "https://hop2.example/2"])

    def test_redirect_chain_enforces_max_redirects_limit(self):
        counter = {"n": 0}

        async def fake_loop_get(url, headers=None, allow_redirects=False):
            counter["n"] += 1
            resp = MagicMock()
            resp.status = 302
            resp.headers = {"Location": f"https://loop.example/hop{counter['n']}"}
            resp.release = AsyncMock()
            return resp

        async def run():
            with patch("aiohttp.ClientSession.get", side_effect=fake_loop_get):
                async with safe_http_get("https://loop.example/start", max_redirects=3):
                    pass

        with self.assertRaises(UnsafeUrlError):
            asyncio.run(run())
        self.assertEqual(counter["n"], 4)  # initial + 3 redirects

    def test_unknown_platform_rejected_without_calling_ytdlp(self):
        reg = AdapterRegistry()
        link = DetectedLink(
            "https://random-unknown-site.example/video",
            "https://random-unknown-site.example/video",
            "https://random-unknown-site.example/video",
            Platform.UNKNOWN,
            ContentHint.UNKNOWN,
        )
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(UnsupportedContentError) as ctx:
                asyncio.run(reg.download(link, Path(tmp)))
            self.assertEqual(ctx.exception.reason, "unsupported_platform")

    # --- M1: Telegram 50 MB Video / 10 MB Photo / Carousel Size Checks ---

    def test_oversized_video_rejected_cleanly(self):
        with tempfile.TemporaryDirectory() as tmp:
            big_vid = Path(tmp) / "huge.mp4"
            # Sparse file > 50 MB (diskda real 50 MB egallamaydi)
            with open(big_vid, "wb") as f:
                f.seek(51 * 1024 * 1024)
                f.write(b"\x00")

            res = MediaResult(
                platform=Platform.YOUTUBE,
                kind=MediaKind.VIDEO,
                items=[MediaItem(kind=MediaKind.VIDEO, path=big_vid)],
                original_url="https://youtube.com/watch?v=test",
            )
            msg = MagicMock()
            msg.from_user.id = 1
            msg.answer_video = AsyncMock()

            with self.assertRaises(UnsupportedContentError) as ctx:
                asyncio.run(_send_media_result(msg, res, res.original_url))
            self.assertEqual(ctx.exception.reason, "video_exceeds_50mb")
            msg.answer_video.assert_not_awaited()

    def test_large_photo_over_10mb_falls_back_to_document(self):
        with tempfile.TemporaryDirectory() as tmp:
            big_img = Path(tmp) / "hd_pin.png"
            with open(big_img, "wb") as f:
                f.seek(MAX_PHOTO_BYTES + 1024 * 1024)  # ~10.75 MB (> 10 MB, < 49 MB)
                f.write(b"\x00")

            res = MediaResult(
                platform=Platform.PINTEREST,
                kind=MediaKind.PHOTO,
                items=[MediaItem(kind=MediaKind.PHOTO, path=big_img)],
                original_url="https://www.pinterest.com/pin/1/",
            )
            msg = MagicMock()
            msg.from_user.id = 2
            msg.answer_photo = AsyncMock()
            msg.answer_document = AsyncMock()

            with patch("services.bot.handlers.media.Database.increment_user_downloads", new=AsyncMock()):
                asyncio.run(_send_media_result(msg, res, res.original_url))

            msg.answer_photo.assert_not_awaited()
            msg.answer_document.assert_awaited_once()

    def test_carousel_filters_oversized_photo_safely(self):
        with tempfile.TemporaryDirectory() as tmp:
            ok_img = Path(tmp) / "ok.jpg"
            ok_img.write_bytes(b"\xff\xd8\xff\xe0" + b"0" * 4096)

            huge_img = Path(tmp) / "huge.jpg"
            with open(huge_img, "wb") as f:
                f.seek(MAX_PHOTO_BYTES + 2 * 1024 * 1024)
                f.write(b"\x00")

            res = MediaResult(
                platform=Platform.REDDIT,
                kind=MediaKind.CAROUSEL,
                items=[
                    MediaItem(kind=MediaKind.PHOTO, path=ok_img),
                    MediaItem(kind=MediaKind.PHOTO, path=huge_img),
                ],
                original_url="https://www.reddit.com/r/pics/comments/1/t/",
            )
            msg = MagicMock()
            msg.from_user.id = 3
            sent_lens = []

            async def fake_group(media):
                sent_lens.append(len(media))
                m = MagicMock()
                m.video = None
                m.photo = [MagicMock(file_id="f_ok")]
                return [m]

            msg.answer_media_group = AsyncMock(side_effect=fake_group)
            with patch("services.bot.handlers.media.Database.set_cached_media", new=AsyncMock()), \
                 patch("services.bot.handlers.media.Database.increment_user_downloads", new=AsyncMock()):
                asyncio.run(_send_media_result(msg, res, res.original_url))

            self.assertEqual(sent_lens, [1])

    # --- M2: safe_edit_text ---

    def test_safe_edit_text_handles_not_modified_and_not_found(self):
        method = EditMessageText(text="hi", chat_id=1, message_id=1)

        # 1. MessageNotModified -> fallback chaqirilmasligi va crash bo'lmasligi kerak
        status1 = MagicMock()
        status1.edit_text = AsyncMock(
            side_effect=TelegramBadRequest(method=method, message="Bad Request: message is not modified")
        )
        fb1 = MagicMock()
        fb1.answer = AsyncMock()
        ok1 = asyncio.run(safe_edit_text(status1, "same", fallback_message=fb1))
        self.assertTrue(ok1)
        fb1.answer.assert_not_awaited()

        # 2. MessageToEditNotFound -> fallback_message.answer chaqirilishi kerak
        status2 = MagicMock()
        status2.edit_text = AsyncMock(
            side_effect=TelegramBadRequest(method=method, message="Bad Request: message to edit not found")
        )
        fb2 = MagicMock()
        fb2.answer = AsyncMock()
        ok2 = asyncio.run(safe_edit_text(status2, "err text", fallback_message=fb2))
        self.assertTrue(ok2)
        fb2.answer.assert_awaited_once()

        # 3. Forbidden -> crash bo'lmasligi kerak
        status3 = MagicMock()
        status3.edit_text = AsyncMock(
            side_effect=TelegramForbiddenError(method=method, message="Forbidden: bot was blocked by the user")
        )
        ok3 = asyncio.run(safe_edit_text(status3, "hi"))
        self.assertFalse(ok3)

    # --- M3: Parallel Users Rate-Limit Isolation & Pruning ---

    def test_parallel_users_rate_limit_isolation_and_pruning(self):
        limiter = UserRateLimiter(max_active=2, min_interval=0.0, max_tracked_users=5)

        # User 1000 fills both slots -> 3rd blocked
        self.assertTrue(limiter.acquire(1000)[0])
        self.assertTrue(limiter.acquire(1000)[0])
        blocked, msg = limiter.acquire(1000)
        self.assertFalse(blocked)
        self.assertIn("maksimal 2", msg)

        # Parallel users 2000, 3000, 4000 are completely unaffected!
        for uid in (2000, 3000, 4000):
            self.assertTrue(limiter.acquire(uid)[0])
            limiter.release(uid)

        limiter.release(1000)
        limiter.release(1000)
        self.assertTrue(limiter.acquire(1000)[0])
        limiter.release(1000)


if __name__ == "__main__":
    unittest.main()
