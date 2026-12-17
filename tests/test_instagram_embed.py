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
             mock.patch.object(ig, "fetch_instagram_media", gdl_fail), \
             mock.patch.object(ig, "fetch_embed_items", embed_items), \
             mock.patch.object(ig, "download_http_file", fake_dl):
            res = run(adapter.download(link, Path(d)))
        self.assertEqual(res.kind, MediaKind.CAROUSEL)
        self.assertEqual(len(res.items), 2)


if __name__ == "__main__":
    unittest.main()
