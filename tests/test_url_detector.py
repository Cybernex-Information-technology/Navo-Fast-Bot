"""
Universal Link Router (url_detector.py) uchun avtomatlashtirilgan unit-testlar.
Barcha 9 ta platforma, kontent turlari, URL normalizatsiya va SSRF himoyasini tekshiradi.
"""
import asyncio
import unittest

from services.downloader.models import ContentHint, Platform
from services.downloader.url_detector import (
    classify_url,
    detect_url,
    is_safe_public_url,
    normalize_url,
)


class TestUrlDetector(unittest.TestCase):
    def test_instagram_variants(self):
        cases = [
            ("https://www.instagram.com/reel/Cxyz123/?igsh=abc", Platform.INSTAGRAM, ContentHint.REEL),
            ("https://www.instagram.com/p/Cxyz123/?utm_source=ig", Platform.INSTAGRAM, ContentHint.POST),
            ("https://www.instagram.com/stories/user/123456/", Platform.INSTAGRAM, ContentHint.STORY),
            ("https://www.instagram.com/stories/highlights/17890/", Platform.INSTAGRAM, ContentHint.HIGHLIGHT),
        ]
        for url, exp_plat, exp_hint in cases:
            plat, hint = classify_url(url)
            self.assertEqual(plat, exp_plat, url)
            self.assertEqual(hint, exp_hint, url)

    def test_all_other_platforms(self):
        cases = [
            ("https://www.tiktok.com/@u/video/712345", Platform.TIKTOK, ContentHint.VIDEO),
            ("https://www.tiktok.com/@u/photo/712345", Platform.TIKTOK, ContentHint.PHOTO),
            ("https://www.youtube.com/watch?v=DXcOGVOHcuM&si=track", Platform.YOUTUBE, ContentHint.VIDEO),
            ("https://www.youtube.com/shorts/abc12345678", Platform.YOUTUBE, ContentHint.SHORTS),
            ("https://youtu.be/DXcOGVOHcuM?si=xyz", Platform.YOUTUBE, ContentHint.VIDEO),
            ("https://www.facebook.com/reel/123456", Platform.FACEBOOK, ContentHint.REEL),
            ("https://www.facebook.com/watch/?v=987654&fbclid=xyz", Platform.FACEBOOK, ContentHint.VIDEO),
            ("https://x.com/user/status/123456", Platform.TWITTER, ContentHint.POST),
            ("https://twitter.com/user/status/123456", Platform.TWITTER, ContentHint.POST),
            ("https://www.pinterest.com/pin/123456/", Platform.PINTEREST, ContentHint.POST),
            ("https://pin.it/abc123", Platform.PINTEREST, ContentHint.UNKNOWN),
            ("https://www.threads.net/@user/post/Cxyz", Platform.THREADS, ContentHint.POST),
            ("https://www.threads.com/@user/post/Cxyz", Platform.THREADS, ContentHint.POST),
            ("https://www.reddit.com/r/videos/comments/abc/title/", Platform.REDDIT, ContentHint.POST),
            ("https://i.redd.it/abc123.jpg", Platform.REDDIT, ContentHint.PHOTO),
            ("https://t.me/durov/100", Platform.TELEGRAM, ContentHint.PUBLIC_POST),
            ("https://t.me/c/123456789/50", Platform.TELEGRAM, ContentHint.PRIVATE_POST),
            ("https://t.me/+AbCdEfGhIjK", Platform.TELEGRAM, ContentHint.PRIVATE_POST),
        ]
        for url, exp_plat, exp_hint in cases:
            plat, hint = classify_url(url)
            self.assertEqual(plat, exp_plat, url)
            self.assertEqual(hint, exp_hint, url)

    def test_normalization_preserves_required_query_params(self):
        # Facebook watch ?v= saqlanishi SHART, fbclid o'chishi kerak
        fb = normalize_url("https://www.facebook.com/watch/?v=123456&fbclid=TRACK", Platform.FACEBOOK)
        self.assertIn("v=123456", fb)
        self.assertNotIn("fbclid", fb)

        # YouTube ?v= va ?t= saqlanadi, si= o'chadi
        yt = normalize_url("https://www.youtube.com/watch?v=DXcOGVOHcuM&si=TRACK&t=15", Platform.YOUTUBE)
        self.assertIn("v=DXcOGVOHcuM", yt)
        self.assertIn("t=15", yt)
        self.assertNotIn("si=", yt)

        # Instagram tracking tozalanadi
        ig = normalize_url("https://www.instagram.com/reel/ABC123?igsh=TRACK", Platform.INSTAGRAM)
        self.assertEqual(ig, "https://www.instagram.com/reel/ABC123/")

    def test_ssrf_protection(self):
        unsafe = [
            "http://localhost:8000/admin",
            "http://127.0.0.1/secret",
            "http://192.168.1.1/",
            "http://10.0.0.5/db",
            "http://172.16.0.2/",
            "http://host.docker.internal:5432/",
            "file:///etc/passwd",
            "ftp://example.com/file",
        ]
        for u in unsafe:
            self.assertFalse(is_safe_public_url(u), f"Should block unsafe URL: {u}")

        self.assertTrue(is_safe_public_url("https://www.instagram.com/reel/ABC/"))
        self.assertTrue(is_safe_public_url("https://t.me/durov/100"))

    def test_detect_url_offline_mode(self):
        link = asyncio.run(detect_url("https://www.facebook.com/watch/?v=999&utm_source=x", resolve_redirects=False))
        self.assertEqual(link.platform, Platform.FACEBOOK)
        self.assertEqual(link.content_hint, ContentHint.VIDEO)
        self.assertIn("v=999", link.normalized_url)
        self.assertNotIn("utm_source", link.normalized_url)


if __name__ == "__main__":
    unittest.main()
