"""
Instagram embed sahifasidan (cookie'siz) rasm va karusel elementlarini ajratish.
"""
import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from services.downloader.adapters import instagram_embed as emb
from services.downloader.models import ContentHint, DetectedLink, MediaKind, Platform


def run(coro):
    return asyncio.run(coro)


CAROUSEL = {
    "shortcode_media": {
        "__typename": "GraphSidecar",
        "display_url": "https://scontent.cdninstagram.com/v/t51/cover.jpg?a=1&b=2",
        "edge_sidecar_to_children": {"edges": [
            {"node": {"is_video": False, "display_url": "https://scontent.cdninstagram.com/v/t51/one.jpg?x=1&y=2"}},
            {"node": {"is_video": True, "display_url": "https://scontent.cdninstagram.com/v/t51/thumb.jpg",
                      "video_url": "https://scontent.cdninstagram.com/v/t50/clip.mp4?z=1"}},
            {"node": {"is_video": False, "display_url": "https://scontent.cdninstagram.com/v/t51/three.jpg"}},
        ]},
    }
}


def double_escaped_page(obj) -> str:
    inner = json.dumps({"gql_data": obj})             # 1-qavat
    context = json.dumps(inner)                        # 2-qavat (contextJSON qatori)
    return f'<html><script>window.__x = {{"contextJSON":{context}}};</script></html>'.replace("/", "\\/")


class TestEmbedParsing(unittest.TestCase):
    def test_shortcode_from_urls(self):
        self.assertEqual(emb.extract_shortcode("https://www.instagram.com/p/DgfuIBGCPlx/?img_index=5"), "DgfuIBGCPlx")
        self.assertEqual(emb.extract_shortcode("https://www.instagram.com/reel/Dg98bvjN4MG/"), "Dg98bvjN4MG")
        self.assertIsNone(emb.extract_shortcode("https://www.instagram.com/stories/user/1/"))

    def test_double_escaped_carousel_json(self):
        items = emb.parse_embed_html(double_escaped_page(CAROUSEL))
        self.assertEqual([i["kind"] for i in items], ["photo", "video", "photo"])
        self.assertEqual(items[0]["url"], "https://scontent.cdninstagram.com/v/t51/one.jpg?x=1&y=2")
        self.assertEqual(items[1]["url"], "https://scontent.cdninstagram.com/v/t50/clip.mp4?z=1")

    def test_unicode_escaped_ampersands(self):
        page = '{"display_url":"https:\\/\\/scontent.cdninstagram.com\\/v\\/a.jpg?x=1\\u0026y=2"}'
        self.assertEqual(emb.parse_embed_html(page), [{"kind": "photo", "url": "https://scontent.cdninstagram.com/v/a.jpg?x=1&y=2"}])

    def test_img_tag_fallback(self):
        page = '<div><img class="EmbeddedMediaImage" alt="x" src="https://scontent.cdninstagram.com/v/p.jpg?a=1&amp;b=2"></div>'
        self.assertEqual(emb.parse_embed_html(page), [{"kind": "photo", "url": "https://scontent.cdninstagram.com/v/p.jpg?a=1&b=2"}])

    def test_nothing_found(self):
        self.assertEqual(emb.parse_embed_html("<html>login</html>"), [])


class TestAdapterUsesEmbed(unittest.TestCase):
    def test_photo_carousel_without_cookies_via_embed(self):
        from services.downloader.adapters import instagram as ig

        async def ytdlp_fail(*a, **k):
            raise RuntimeError("Instagram sent an empty media response")

        async def gdl_fail(*a, **k):
            raise ig.GalleryDLError("no media", auth_required=True)

        async def embed_items(url):
            return [{"kind": "photo", "url": "https://scontent.cdninstagram.com/a.jpg"},
                    {"kind": "photo", "url": "https://scontent.cdninstagram.com/b.jpg"}]

        async def fake_dl(url, dest, expected_prefix=None, **kw):
            Path(dest).write_bytes(b"\xff\xd8" + b"x" * 3000)
            return dest

        url = "https://www.instagram.com/p/DgfuIBGCPlx/"
        link = DetectedLink(raw_url=url, resolved_url=url, normalized_url=url,
                            platform=Platform.INSTAGRAM, content_hint=ContentHint.POST)
        adapter = ig.InstagramAdapter()
        with tempfile.TemporaryDirectory() as d, \
             mock.patch.object(adapter, "_download_video_ytdlp", ytdlp_fail), \
             mock.patch.object(ig, "extract_instagram_post_media", lambda url: []), \
             mock.patch.object(ig, "fetch_instagram_media", gdl_fail), \
             mock.patch.object(ig, "fetch_embed_items", embed_items), \
             mock.patch.object(ig, "download_http_file", fake_dl):
            res = run(adapter.download(link, Path(d)))
        self.assertEqual(res.kind, MediaKind.CAROUSEL)
        self.assertEqual(len(res.items), 2)


RAW_CAROUSEL = {
    "_type": "playlist",
    "entries": [
        {"formats": [], "thumbnails": [
            {"url": "https://scontent.cdninstagram.com/s150.jpg", "width": 150, "height": 150},
            {"url": "https://scontent.cdninstagram.com/s1080.jpg", "width": 1080, "height": 1350},
            {"url": "https://scontent.cdninstagram.com/s640.jpg", "width": 640, "height": 800},
        ]},
        {"formats": [
            {"url": "https://scontent.cdninstagram.com/v480.mp4", "width": 480, "height": 854},
            {"url": "https://scontent.cdninstagram.com/v720.mp4", "width": 720, "height": 1280},
            {"url": "https://scontent.cdninstagram.com/dash.m4s", "manifest_url": "x", "width": 1080, "height": 1920},
        ], "thumbnails": [{"url": "https://scontent.cdninstagram.com/cover.jpg", "width": 720}]},
    ],
}


class FakeYDL:
    info = RAW_CAROUSEL

    def __init__(self, opts):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def extract_info(self, url, download=False, process=True):
        assert process is False, "rasmli postlar uchun process=False bo'lishi shart"
        return self.info


class TestInstagramRawExtraction(unittest.TestCase):
    def test_carousel_photos_and_progressive_video(self):
        from services.downloader import ytdlp_engine as eng
        with mock.patch.object(eng.yt_dlp, "YoutubeDL", FakeYDL):
            items = eng.extract_instagram_post_media("https://www.instagram.com/p/DgfuIBGCPlx/")
        self.assertEqual([i["kind"] for i in items], ["photo", "video"])
        self.assertEqual(items[0]["url"], "https://scontent.cdninstagram.com/s1080.jpg")   # eng katta rasm
        self.assertEqual(items[1]["url"], "https://scontent.cdninstagram.com/v720.mp4")    # DASH emas, to'liq mp4

    def test_single_photo_post(self):
        from services.downloader import ytdlp_engine as eng

        class Single(FakeYDL):
            info = {"formats": [], "thumbnails": [{"url": "https://scontent.cdninstagram.com/p.jpg", "width": 1080}]}

        with mock.patch.object(eng.yt_dlp, "YoutubeDL", Single):
            items = eng.extract_instagram_post_media("https://www.instagram.com/p/abc/")
        self.assertEqual(items, [{"kind": "photo", "url": "https://scontent.cdninstagram.com/p.jpg", "width": 1080, "height": None}])

    def _adapter_run(self, raw_items, video_ok=True):
        from services.downloader.adapters import instagram as ig
        calls = {"video": 0}

        async def video_dl(link, workdir, supports_music=True, supports_round=True):
            calls["video"] += 1
            from services.downloader.models import MediaItem, MediaResult
            p = Path(workdir) / "v.mp4"
            p.write_bytes(b"x")
            return MediaResult(platform=Platform.INSTAGRAM, kind=MediaKind.VIDEO,
                               items=[MediaItem(kind=MediaKind.VIDEO, path=p)])

        async def fake_dl(url, dest, expected_prefix=None, **kw):
            Path(dest).write_bytes(b"x" * 2048)
            return dest

        url = "https://www.instagram.com/p/DgfuIBGCPlx/"
        link = DetectedLink(raw_url=url, resolved_url=url, normalized_url=url,
                            platform=Platform.INSTAGRAM, content_hint=ContentHint.POST)
        adapter = ig.InstagramAdapter()
        with tempfile.TemporaryDirectory() as d, \
             mock.patch.object(adapter, "_download_video_ytdlp", video_dl), \
             mock.patch.object(ig, "extract_instagram_post_media", lambda u: raw_items), \
             mock.patch.object(ig, "download_http_file", fake_dl), \
             mock.patch.object(ig, "probe_video_dimensions", lambda p: (720, 1280, 9)):
            res = run(adapter.download(link, Path(d)))
        return res, calls

    def test_adapter_sends_whole_carousel_without_cookies(self):
        res, calls = self._adapter_run([
            {"kind": "photo", "url": "https://scontent.cdninstagram.com/1.jpg"},
            {"kind": "photo", "url": "https://scontent.cdninstagram.com/2.jpg"},
            {"kind": "video", "url": "https://scontent.cdninstagram.com/3.mp4"},
        ])
        self.assertEqual(res.kind, MediaKind.CAROUSEL)
        self.assertEqual([i.kind for i in res.items], [MediaKind.PHOTO, MediaKind.PHOTO, MediaKind.VIDEO])
        self.assertEqual(calls["video"], 0)

    def test_single_video_post_still_uses_best_quality_path(self):
        res, calls = self._adapter_run([{"kind": "video", "url": "https://scontent.cdninstagram.com/v.mp4"}])
        self.assertEqual(calls["video"], 1)
        self.assertEqual(res.kind, MediaKind.VIDEO)


if __name__ == "__main__":
    unittest.main()
