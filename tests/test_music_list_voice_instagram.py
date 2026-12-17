"""
Yangi imkoniyatlar testlari:
- SongFast uslubidagi natijalar ro'yxati (10 tadan, sahifalash, raqamli tugmalar)
- Ovozli xabar: Shazam + Whisper tanlov mantig'i
- Whisper matnini tozalash
- gallery-dl natijasini o'qish va Instagram adapterining yo'llari
- Instagram share / story / highlight havolalarini aniqlash
"""
import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from services.downloader.models import (
    ContentHint,
    DetectedLink,
    MediaItem,
    MediaKind,
    Platform,
    UnsupportedContentError,
)


def run(coro):
    return asyncio.run(coro)


def make_results(n):
    return [
        {
            "source": "hitmotop" if i % 2 else "youtube",
            "url": f"https://example.com/t{i}.mp3",
            "title": f"Qo'shiq <{i}>",
            "artist": "Miyagi & Andy Panda",
            "duration": 200 + i,
        }
        for i in range(n)
    ]


class FakeDB:
    """Database.save_button_data / get_button_data uchun xotiradagi o'rinbosar."""

    def __init__(self):
        self.store = {}

    async def save_button_data(self, key, data):
        self.store[key] = json.loads(json.dumps(data))

    async def get_button_data(self, key):
        return self.store.get(key)


class TestSearchResultsPaging(unittest.TestCase):
    def setUp(self):
        from services.recognizer import search_service as ss
        self.ss = ss
        self.session = {"q": "Miyagi", "h": "🔍 Miyagi", "r": [ss._compact_track(t) for t in make_results(25)]}

    def _callbacks(self, kb):
        return [[b.callback_data for b in row] for row in kb.inline_keyboard]

    def test_first_page_has_ten_numbers_and_next(self):
        text, kb = self.ss.render_results_page(self.session, "abc123def0", 0)
        rows = self._callbacks(kb)
        self.assertEqual(rows[0], [f"mt:abc123def0:{i}" for i in range(5)])
        self.assertEqual(rows[1], [f"mt:abc123def0:{i}" for i in range(5, 10)])
        self.assertEqual(rows[2], ["mx:abc123def0", "mp:abc123def0:1"])
        self.assertIn("<b>1.</b>", text)
        self.assertIn("<b>10.</b>", text)
        self.assertNotIn("<b>11.</b>", text)
        self.assertIn("1/3", text)

    def test_middle_and_last_page_navigation(self):
        _, kb = self.ss.render_results_page(self.session, "s1", 1)
        self.assertEqual(self._callbacks(kb)[-1], ["mp:s1:0", "mx:s1", "mp:s1:2"])
        text, kb = self.ss.render_results_page(self.session, "s1", 2)
        rows = self._callbacks(kb)
        self.assertEqual(rows[0], [f"mt:s1:{i}" for i in range(20, 25)])
        self.assertEqual(rows[-1], ["mp:s1:1", "mx:s1"])
        self.assertIn("<b>21.</b>", text)
        # Sahifa raqami chegaradan chiqsa — oxirgi sahifaga tushadi
        text_over, _ = self.ss.render_results_page(self.session, "s1", 99)
        self.assertIn("<b>25.</b>", text_over)

    def test_single_page_has_only_close_button(self):
        session = {"q": "x", "h": "", "r": [self.ss._compact_track(t) for t in make_results(3)]}
        _, kb = self.ss.render_results_page(session, "s2", 0)
        rows = self._callbacks(kb)
        self.assertEqual(rows[0], ["mt:s2:0", "mt:s2:1", "mt:s2:2"])
        self.assertEqual(rows[-1], ["mx:s2"])

    def test_html_escaped_and_callback_data_fits_telegram_limit(self):
        text, kb = self.ss.render_results_page(self.session, "a" * 10, 2)
        self.assertIn("&lt;20&gt;", text)
        self.assertNotIn("<20>", text)
        for row in kb.inline_keyboard:
            for b in row:
                self.assertLessEqual(len(b.callback_data.encode()), 64)

    def test_display_name_and_duration(self):
        self.assertEqual(self.ss.display_name({"title": "Kosandra", "artist": "Miyagi"}), "Miyagi - Kosandra")
        self.assertEqual(self.ss.display_name({"title": "Miyagi - Kosandra", "artist": "Miyagi"}), "Miyagi - Kosandra")
        self.assertEqual(self.ss.format_duration(221), "3:41")
        self.assertEqual(self.ss.format_duration(3725), "1:02:05")
        self.assertEqual(self.ss.format_duration(0), "--:--")

    def test_youtube_channel_not_prefixed_when_title_has_artist(self):
        yt = {"source": "youtube", "title": "Miyagi & Andy Panda - Kosandra (Official Audio)", "artist": "Hajime"}
        self.assertEqual(self.ss.display_name(yt), "Miyagi & Andy Panda - Kosandra (Official Audio)")
        yt_plain = {"source": "youtube", "title": "Kosandra", "artist": "Miyagi"}
        self.assertEqual(self.ss.display_name(yt_plain), "Miyagi - Kosandra")
        hm = {"source": "hitmotop", "title": "Kosandra", "artist": "Miyagi & Andy Panda"}
        self.assertEqual(self.ss.display_name(hm), "Miyagi & Andy Panda - Kosandra")

    def test_session_roundtrip_through_database(self):
        fake = FakeDB()
        with mock.patch.object(self.ss, "Database", fake):
            text, kb = run(self.ss.build_search_response("Miyagi", make_results(12), header="🔍 Miyagi"))
            sid = kb.inline_keyboard[0][0].callback_data.split(":")[1]
            session = run(self.ss.load_search_session(sid))
            self.assertIsNotNone(session)
            self.assertEqual(len(session["r"]), 12)
            self.assertEqual(session["r"][0]["url"], "https://example.com/t0.mp3")
            self.assertIsNone(run(self.ss.load_search_session("yo'q")))
            self.assertIsNone(run(self.ss.load_search_session("x" * 40)))


class TestVoiceRecognitionChoice(unittest.TestCase):
    def setUp(self):
        from services.bot.handlers import music
        self.music = music

    def _run_voice(self, shazam, stt, grace=0.05):
        async def fake_shazam(_path, media_info=None):
            delay, value = shazam
            await asyncio.sleep(delay)
            return value

        async def fake_stt(_path, timeout=40.0):
            delay, value = stt
            await asyncio.sleep(delay)
            return value

        with mock.patch.object(self.music, "recognize_track", fake_shazam), \
             mock.patch.object(self.music, "transcribe_voice", fake_stt), \
             mock.patch.object(self.music, "SHAZAM_GRACE_SEC", grace):
            return run(self.music._recognize_voice(Path("/tmp/x.ogg")))

    def test_shazam_result_wins(self):
        self.assertEqual(
            self._run_voice((0.01, ("Kosandra", "Miyagi")), (0.05, "Miyagi")),
            (("Kosandra", "Miyagi"), None),
        )

    def test_spoken_name_used_when_shazam_finds_nothing(self):
        self.assertEqual(self._run_voice((0.01, None), (0.02, "Miyagi")), (None, "Miyagi"))

    def test_slow_shazam_gets_short_grace_then_spoken_text(self):
        self.assertEqual(self._run_voice((5.0, ("X", "Y")), (0.01, "Miyagi"), grace=0.05), (None, "Miyagi"))

    def test_shazam_finishing_within_grace_beats_text(self):
        self.assertEqual(
            self._run_voice((0.1, ("Kosandra", "Miyagi")), (0.01, "kosandra"), grace=1.0),
            (("Kosandra", "Miyagi"), None),
        )

    def test_shazam_exception_does_not_break_flow(self):
        async def boom(_path, media_info=None):
            raise RuntimeError("shazam down")

        async def fake_stt(_path, timeout=40.0):
            return "Shahzoda"

        with mock.patch.object(self.music, "recognize_track", boom), \
             mock.patch.object(self.music, "transcribe_voice", fake_stt):
            self.assertEqual(run(self.music._recognize_voice(Path("/tmp/x.ogg"))), (None, "Shahzoda"))


class TestTranscriptCleaning(unittest.TestCase):
    def test_clean_transcript(self):
        from services.recognizer.speech_service import clean_transcript
        self.assertEqual(clean_transcript("  Miyagi. "), "Miyagi")
        self.assertEqual(clean_transcript("«Shahzoda — Ko'zlarim»!"), "Shahzoda — Ko'zlarim")
        self.assertIsNone(clean_transcript(""))
        self.assertIsNone(clean_transcript(" . "))
        self.assertIsNone(clean_transcript("123 456"))
        self.assertIsNone(clean_transcript("Продолжение следует..."))
        self.assertEqual(len(clean_transcript("a" * 200)), 80)

    def test_ffmpeg_decode_and_numpy_passed_to_whisper(self):
        """PyAV'ga bog'liq emas: audio ffmpeg bilan o'qilib, Whisper'ga numpy massiv sifatida beriladi."""
        import shutil
        import subprocess
        import numpy as np
        from services.recognizer import speech_service

        if not shutil.which("ffmpeg"):
            self.skipTest("ffmpeg o'rnatilmagan (CI muhiti)")

        with tempfile.TemporaryDirectory() as d:
            sample = Path(d) / "voice.ogg"
            subprocess.run(
                ["ffmpeg", "-nostdin", "-loglevel", "error", "-y", "-f", "lavfi",
                 "-i", "sine=frequency=440:duration=2", "-c:a", "libopus", str(sample)],
                check=True, capture_output=True,
            )
            audio = speech_service.decode_audio_ffmpeg(sample)
            self.assertEqual(audio.dtype, np.float32)
            self.assertAlmostEqual(len(audio) / speech_service.SAMPLE_RATE, 2.0, delta=0.1)

            seen = {}

            class Seg:
                text = " Miyagi."
                no_speech_prob = 0.1

            class Info:
                language = "uz"
                language_probability = 0.9

            class FakeModel:
                def transcribe(self, audio_arg, **kw):
                    seen["type"] = type(audio_arg)
                    return iter([Seg()]), Info()

            with mock.patch.object(speech_service, "_load_model", lambda: FakeModel()):
                self.assertEqual(speech_service._transcribe_sync(sample), "Miyagi")
            self.assertIs(seen["type"], np.ndarray)

    def test_artist_name_correction(self):
        from services.recognizer.artist_names import correct_artist_query as fix
        self.assertEqual(fix("Шахзода"), ("Shahzoda", "Shahzoda"))
        self.assertEqual(fix("Мияги"), ("Miyagi", "Miyagi"))
        self.assertEqual(fix("Hamdam Sobirov"), ("Xamdam Sobirov", "Xamdam Sobirov"))
        self.assertEqual(fix("shaxzoda ko'zlarim"), ("Shahzoda ko'zlarim", "Shahzoda"))
        self.assertEqual(fix("lola yo'ldosheva"), ("Lola Yuldasheva", "Lola Yuldasheva"))
        # Ro'yxatda yo'q so'zlar va qisqa o'xshash so'zlar o'zgarmaydi
        self.assertEqual(fix("Ойдин тун"), ("Ойдин тун", None))
        self.assertEqual(fix("siz"), ("siz", None))
        self.assertEqual(fix("mana"), ("mana", None))

    def test_transcribe_returns_none_when_disabled(self):
        from services.recognizer import speech_service
        with mock.patch.object(speech_service, "WHISPER_ENABLED", False):
            self.assertIsNone(run(speech_service.transcribe_voice(Path("/tmp/none.ogg"))))


GDL_SAMPLE = json.dumps([
    [2, {"post_shortcode": "DgfuIBGCPlx", "count": 4}],
    [3, "https://scontent.cdninstagram.com/v/a.jpg?x=1", {"extension": "jpg", "num": 2, "media_id": "222", "width": 1080, "height": 1350}],
    [3, "https://scontent.cdninstagram.com/v/b.webp", {"extension": "webp", "num": 1, "media_id": "111"}],
    [3, "ytdl:https://www.instagram.com/p/DgfuIBGCPlx/3.mp4", {"extension": "mp4", "num": 3, "media_id": "333", "video_url": "https://scontent.cdninstagram.com/v/c.mp4"}],
    [3, "https://scontent.cdninstagram.com/v/d.heic", {"extension": "heic", "num": 4, "media_id": "444"}],
    [3, "http://insecure.example.com/e.jpg", {"extension": "jpg", "num": 5}],
    [-1, {"error": "AuthorizationError", "message": "Login required"}],
])


class TestGalleryDLParsing(unittest.TestCase):
    def setUp(self):
        from services.downloader.adapters import instagram_gdl
        self.g = instagram_gdl

    def test_parse_orders_items_and_resolves_dash_videos(self):
        files, errors = self.g.parse_gdl_output(GDL_SAMPLE)
        self.assertEqual([f["media_id"] for f in files], ["111", "222", "333"])
        self.assertEqual([f["kind"] for f in files], [MediaKind.PHOTO, MediaKind.PHOTO, MediaKind.VIDEO])
        self.assertEqual(files[2]["url"], "https://scontent.cdninstagram.com/v/c.mp4")
        self.assertEqual(files[1]["width"], 1080)
        self.assertEqual(errors, ["AuthorizationError: Login required"])

    def test_parse_handles_garbage(self):
        self.assertEqual(self.g.parse_gdl_output(""), ([], []))
        files, errors = self.g.parse_gdl_output("not json")
        self.assertEqual(files, [])
        self.assertTrue(errors)

    def test_story_filter_by_id(self):
        files = [{"media_id": "3700_123"}, {"media_id": "3800_123"}]
        url = "https://www.instagram.com/stories/someone/3800/"
        self.assertEqual(self.g.filter_story_item(files, url), [{"media_id": "3800_123"}])
        # Mos keladigan story bo'lmasa — hammasi qoladi
        self.assertEqual(self.g.filter_story_item(files, "https://www.instagram.com/stories/someone/9/"), files)
        self.assertEqual(self.g.filter_story_item(files, "https://www.instagram.com/p/abc/"), files)

    def test_command_uses_cookies_and_never_rewrites_them(self):
        with mock.patch.object(self.g, "active_cookies_file", lambda: "/app/cookies.txt"):
            cmd = self.g.build_gdl_command("https://www.instagram.com/p/abc/", 20)
            self.assertIn("--cookies", cmd)
            self.assertIn("/app/cookies.txt", cmd)
            self.assertTrue(self.g.has_instagram_cookies())
        self.assertIn("cookies-update=false", cmd)
        self.assertIn("-j", cmd)
        self.assertEqual(cmd[cmd.index("--range") + 1], "1-20")
        with mock.patch.object(self.g, "active_cookies_file", lambda: None):
            self.assertNotIn("--cookies", self.g.build_gdl_command("https://www.instagram.com/p/abc/", 5))

    def test_fetch_downloads_all_items(self):
        async def fake_run(url, max_items, timeout):
            return GDL_SAMPLE

        downloaded = []

        async def fake_dl(url, dest, expected_prefix=None):
            downloaded.append((url, expected_prefix))
            Path(dest).write_bytes(b"x" * 2048)
            return dest

        with tempfile.TemporaryDirectory() as d, \
             mock.patch.object(self.g, "_run_gdl", fake_run), \
             mock.patch.object(self.g, "download_http_file", fake_dl), \
             mock.patch.object(self.g, "probe_video_dimensions", lambda p: (720, 1280, 15)):
            items = run(self.g.fetch_instagram_media("https://www.instagram.com/p/DgfuIBGCPlx/", Path(d)))
            self.assertEqual([i.kind for i in items], [MediaKind.PHOTO, MediaKind.PHOTO, MediaKind.VIDEO])
            self.assertEqual(items[2].duration, 15)
            self.assertEqual([p for _, p in downloaded], ["image", "image", "video"])

    def test_fetch_without_media_reports_auth(self):
        async def fake_run(url, max_items, timeout):
            return json.dumps([[-1, {"error": "AuthRequired", "message": "login required"}]])

        with tempfile.TemporaryDirectory() as d, mock.patch.object(self.g, "_run_gdl", fake_run), \
             mock.patch.object(self.g, "active_cookies_file", lambda: None):
            with self.assertRaises(self.g.GalleryDLError) as ctx:
                run(self.g.fetch_instagram_media("https://www.instagram.com/stories/x/1/", Path(d)))
            self.assertTrue(ctx.exception.auth_required)


def _link(hint, url="https://www.instagram.com/p/abc/"):
    return DetectedLink(raw_url=url, resolved_url=url, normalized_url=url, platform=Platform.INSTAGRAM, content_hint=hint)


class TestInstagramAdapterRoutes(unittest.TestCase):
    def setUp(self):
        from services.downloader.adapters import instagram
        self.ig = instagram
        self.adapter = instagram.InstagramAdapter()
        self.tmp = tempfile.TemporaryDirectory()
        self.workdir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    @staticmethod
    def _raw_fail(url):
        raise RuntimeError("Instagram API is not granting access")

    def _items(self, kinds):
        out = []
        for i, k in enumerate(kinds):
            p = self.workdir / f"{i}.bin"
            p.write_bytes(b"x")
            out.append(MediaItem(kind=k, path=p))
        return out

    def test_story_without_cookies_is_explained(self):
        with mock.patch.object(self.ig, "has_instagram_cookies", lambda: False):
            with self.assertRaises(UnsupportedContentError):
                run(self.adapter.download(_link(ContentHint.STORY), self.workdir))

    def test_story_with_cookies_uses_gallery_dl(self):
        async def fake_fetch(url, workdir, max_items=None, timeout=60.0):
            return self._items([MediaKind.VIDEO])

        with mock.patch.object(self.ig, "has_instagram_cookies", lambda: True), \
             mock.patch.object(self.ig, "fetch_instagram_media", fake_fetch):
            res = run(self.adapter.download(_link(ContentHint.STORY), self.workdir))
        self.assertEqual(res.kind, MediaKind.VIDEO)
        self.assertTrue(res.supports_music_extract)

    def test_photo_post_falls_back_to_gallery_dl_carousel(self):
        async def ytdlp_fail(*a, **k):
            raise RuntimeError("There is no video in this post")

        async def fake_fetch(url, workdir, max_items=None, timeout=60.0):
            return self._items([MediaKind.PHOTO, MediaKind.PHOTO, MediaKind.VIDEO])

        with mock.patch.object(self.adapter, "_download_video_ytdlp", ytdlp_fail), \
             mock.patch.object(self.ig, "extract_instagram_post_media", self._raw_fail), \
             mock.patch.object(self.ig, "fetch_instagram_media", fake_fetch):
            res = run(self.adapter.download(_link(ContentHint.POST), self.workdir))
        self.assertEqual(res.kind, MediaKind.CAROUSEL)
        self.assertEqual(len(res.items), 3)
        self.assertFalse(res.supports_music_extract)

    def test_private_post_gives_login_message(self):
        async def ytdlp_fail(*a, **k):
            raise RuntimeError("Instagram sent an empty media response")

        async def gdl_fail(*a, **k):
            raise self.ig.GalleryDLError("no media", auth_required=True)

        async def no_og(url, headers=None):
            return {}

        async def no_embed(url):
            return []

        with mock.patch.object(self.adapter, "_download_video_ytdlp", ytdlp_fail), \
             mock.patch.object(self.ig, "extract_instagram_post_media", self._raw_fail), \
             mock.patch.object(self.ig, "fetch_instagram_media", gdl_fail), \
             mock.patch.object(self.ig, "fetch_embed_items", no_embed), \
             mock.patch.object(self.ig, "fetch_public_og_meta", no_og):
            with self.assertRaises(UnsupportedContentError) as ctx:
                run(self.adapter.download(_link(ContentHint.POST), self.workdir))
        self.assertEqual(ctx.exception.reason, "instagram_private_or_login")


class TestInstagramLinkDetection(unittest.TestCase):
    def test_share_links_are_resolved_and_story_params_kept(self):
        from services.downloader import url_detector as ud

        async def fake_resolve(url, max_redirects=5):
            return "https://www.instagram.com/reel/DgxA0fnoOv5/?igsh=abc"

        with mock.patch.object(ud, "resolve_shortlink", fake_resolve), \
             mock.patch.object(ud, "validate_public_url", lambda u: u):
            link = run(ud.detect_url("https://www.instagram.com/share/KmaQOk4rz"))
        self.assertTrue(link.is_shortlink)
        self.assertEqual(link.content_hint, ContentHint.REEL)
        self.assertEqual(link.normalized_url, "https://www.instagram.com/reel/DgxA0fnoOv5/")

        self.assertEqual(
            ud.normalize_url("https://www.instagram.com/s/aGlnaGxpZ2h0OjE3OTA?story_media_id=37&igsh=x", Platform.INSTAGRAM),
            "https://www.instagram.com/s/aGlnaGxpZ2h0OjE3OTA?story_media_id=37",
        )
        self.assertEqual(
            ud.classify_url("https://www.instagram.com/s/aGlnaGxpZ2h0OjE3OTA?story_media_id=37"),
            (Platform.INSTAGRAM, ContentHint.HIGHLIGHT),
        )
        self.assertEqual(
            ud.classify_url("https://www.instagram.com/stories/user/3801/"),
            (Platform.INSTAGRAM, ContentHint.STORY),
        )


class TestAdminLogBuffer(unittest.TestCase):
    def test_ring_buffer_keeps_recent_and_filters_noise(self):
        import logging
        from core.logbuffer import RingBufferHandler

        buf = RingBufferHandler(capacity=3)
        lg = logging.getLogger("navo_test_logbuffer")
        lg.setLevel(logging.INFO)
        lg.addHandler(buf)
        noisy = logging.getLogger("aiogram.event")
        noisy.setLevel(logging.INFO)
        noisy.addHandler(buf)
        try:
            noisy.info("Update is handled")          # shovqin — saqlanmaydi
            noisy.warning("aiogram muhim ogohlantirish")  # saqlanadi
            for i in range(4):
                lg.info("xabar %d", i)
            lg.error("katta xato")
        finally:
            lg.removeHandler(buf)
            noisy.removeHandler(buf)
        lines = buf.tail(10)
        self.assertEqual(len(lines), 3)
        self.assertIn("katta xato", lines[-1])
        self.assertFalse(any("Update is handled" in ln for ln in lines))
        self.assertEqual(len(buf.tail(10, min_level=logging.WARNING)), 1)


YT_EXPORT = (
    "# Netscape HTTP Cookie File\n"
    ".youtube.com\tTRUE\t/\tTRUE\t1829205129\tLOGIN_INFO\tAFx\n"
    ".youtube.com\tTRUE\t/\tTRUE\t1829205129\tSID\tg.a1\n"
    "#HttpOnly_.youtube.com\tTRUE\t/\tTRUE\t1829205129\tHSID\tAj\n"
    "bad line without tabs\n"
)
IG_EXPORT = (
    "# Netscape HTTP Cookie File\r\n"
    ".instagram.com\tTRUE\t/\tTRUE\t1829205129\tsessionid\t123%3Aabc\r\n"
    ".instagram.com\tTRUE\t/\tTRUE\t1829205129\tcsrftoken\txyz\r\n"
)


class TestCookieMerge(unittest.TestCase):
    def test_parse_skips_comments_and_garbage_but_keeps_httponly(self):
        from core.cookies import parse_cookie_lines
        lines = parse_cookie_lines(YT_EXPORT)
        self.assertEqual(len(lines), 3)
        self.assertTrue(any(l.startswith("#HttpOnly_") for l in lines))

    def test_instagram_upload_keeps_youtube_and_replaces_old_instagram(self):
        from core.cookies import login_flags, merge_cookies, parse_cookie_lines
        old = YT_EXPORT + ".instagram.com\tTRUE\t/\tTRUE\t1700000000\tig_did\told\n"
        merged, sites = merge_cookies(old, IG_EXPORT)
        self.assertEqual(sites, ["instagram.com"])
        lines = parse_cookie_lines(merged)
        self.assertEqual(len(lines), 5)          # 3 YouTube + 2 yangi Instagram
        self.assertNotIn("ig_did", merged)       # eski Instagram cookie almashtirildi
        self.assertEqual(login_flags(lines), (True, True))
        self.assertTrue(merged.startswith("# Netscape HTTP Cookie File"))
        self.assertNotIn("\r", merged)

    def test_youtube_upload_replaces_only_youtube(self):
        from core.cookies import merge_cookies
        merged, sites = merge_cookies(IG_EXPORT, YT_EXPORT)
        self.assertEqual(sites, ["youtube.com"])
        self.assertIn("sessionid", merged)
        self.assertIn("LOGIN_INFO", merged)

    def test_invalid_file_rejected(self):
        from core.cookies import merge_cookies
        with self.assertRaises(ValueError):
            merge_cookies(YT_EXPORT, "salom, bu cookie emas")

    def test_write_in_place(self):
        from core.cookies import write_cookie_file
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "cookies.txt"
            path.write_text("eski")
            inode = path.stat().st_ino
            write_cookie_file(str(path), "yangi")
            self.assertEqual(path.read_text(), "yangi")
            self.assertEqual(path.stat().st_ino, inode)  # bind-mount uchun fayl almashtirilmaydi


if __name__ == "__main__":
    unittest.main()
