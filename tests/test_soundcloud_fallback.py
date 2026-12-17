"""
SoundCloud zaxira manbasi:
- YouTube bloklansa, xuddi shu qo'shiq SoundCloud'dan yuklanadi
- Boshqa (mos kelmaydigan) qo'shiq va 30 soniyalik "preview" parchalar qabul qilinmaydi
- YouTube kanal nomi ("Hajime") zaxira qidiruv so'rovini buzmaydi
"""
import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest import mock


def run(coro):
    return asyncio.run(coro)


YT_TRACK = {
    "source": "youtube",
    "url": "https://www.youtube.com/watch?v=abc",
    "title": "Miyagi & Andy Panda - Kosandra (Official Audio)",
    "artist": "Hajime",
    "duration": 221,
}


class TestSoundCloudFallback(unittest.TestCase):
    def setUp(self):
        from services.downloader import music_provider as mp
        self.mp = mp
        mp._youtube_blocked_until = 0.0  # har bir test toza holatdan boshlansin
        self.tmp = tempfile.TemporaryDirectory()
        self.out = Path(self.tmp.name)

    def tearDown(self):
        self.mp._youtube_blocked_until = 0.0
        self.tmp.cleanup()

    def test_youtube_breaker_skips_blocked_youtube_and_ranks_it_lower(self):
        yt = {"source": "youtube", "title": "Miyagi - Kosandra", "artist": "Miyagi", "duration": 221, "rank": 0}
        sc = {"source": "soundcloud", "title": "Kosandra", "artist": "Miyagi", "duration": 221, "rank": 0}
        self.assertFalse(self.mp.youtube_download_blocked())
        self.mp.note_youtube_result(RuntimeError("Some other network error"))
        self.assertFalse(self.mp.youtube_download_blocked())
        self.mp.note_youtube_result(RuntimeError("ERROR: Sign in to confirm you're not a bot"))
        self.assertTrue(self.mp.youtube_download_blocked())
        self.assertGreater(self.mp._score_track(sc, "Miyagi Kosandra"), self.mp._score_track(yt, "Miyagi Kosandra"))
        self.mp.note_youtube_result(None)
        self.assertFalse(self.mp.youtube_download_blocked())

    def test_second_pick_does_not_waste_time_on_blocked_youtube(self):
        sc = [{"source": "soundcloud", "id": "2", "url": "https://soundcloud.com/x/kosandra",
               "title": "Kosandra", "artist": "Miyagi & Andy Panda", "duration": 221, "rank": 0}]
        downloads = {"https://soundcloud.com/x/kosandra": ({"duration": 221}, True)}
        _, first_calls = self._run_fallback(sc, downloads)
        self.assertEqual(first_calls[0], YT_TRACK["url"])            # 1-marta YouTube sinaladi va bloklanadi
        _, second_calls = self._run_fallback(sc, downloads)
        self.assertNotIn(YT_TRACK["url"], second_calls)              # 2-marta YouTube o'tkazib yuboriladi
        self.assertEqual(second_calls, ["https://soundcloud.com/x/kosandra"])

    def test_audio_tags_use_artist_from_youtube_title(self):
        self.assertEqual(self.mp.audio_tags_for(YT_TRACK), ("Kosandra", "Miyagi & Andy Panda"))
        self.assertEqual(
            self.mp.audio_tags_for({"source": "soundcloud", "title": "Kosandra", "artist": "Miyagi"}),
            ("Kosandra", "Miyagi"),
        )
        self.assertEqual(
            self.mp.audio_tags_for({"source": "youtube", "title": "Kosandra", "artist": "Miyagi"}),
            ("Kosandra", "Miyagi"),
        )

    def test_clean_query_ignores_youtube_channel(self):
        self.assertEqual(
            self.mp.clean_fallback_query(YT_TRACK["title"], YT_TRACK["artist"]),
            "Miyagi & Andy Panda - Kosandra",
        )
        self.assertEqual(self.mp.clean_fallback_query("Kosandra", "Miyagi"), "Miyagi Kosandra")

    def _run_fallback(self, sc_results, downloads):
        """downloads: url -> (info, ok)"""
        calls = []

        def fake_download(url, outdir):
            calls.append(url)
            if "youtube.com" in url:
                raise RuntimeError("Sign in to confirm you're not a bot")
            info, _ok = downloads[url]
            p = Path(outdir) / "a.mp3"
            p.write_bytes(b"ID3" + b"\x00" * 50)
            return info, p

        async def fake_sc(q, count=6):
            return list(sc_results)

        async def no_results(*a, **k):
            return []

        with mock.patch.object(self.mp, "download_audio_file", fake_download), \
             mock.patch.object(self.mp, "_safe_soundcloud_search", fake_sc), \
             mock.patch.object(self.mp, "search_hitmotop", no_results), \
             mock.patch.object(self.mp, "_safe_youtube_search", no_results):
            try:
                return run(self.mp.download_track_with_fallback(dict(YT_TRACK), self.out)), calls
            except RuntimeError as e:
                return e, calls

    def test_youtube_blocked_soundcloud_same_song_is_used(self):
        sc = [
            {"source": "soundcloud", "id": "1", "url": "https://soundcloud.com/x/silhouette",
             "title": "Silhouette", "artist": "Miyagi", "duration": 290, "rank": 0},
            {"source": "soundcloud", "id": "2", "url": "https://soundcloud.com/x/kosandra",
             "title": "Kosandra", "artist": "Miyagi & Andy Panda", "duration": 221, "rank": 1},
        ]
        downloads = {
            "https://soundcloud.com/x/kosandra": ({"duration": 221, "title": "Kosandra"}, True),
            "https://soundcloud.com/x/silhouette": ({"duration": 290, "title": "Silhouette"}, True),
        }
        (path, meta), calls = self._run_fallback(sc, downloads)
        self.assertEqual(meta["source"], "soundcloud")
        self.assertIn("https://soundcloud.com/x/kosandra", calls)
        self.assertNotIn("https://soundcloud.com/x/silhouette", calls)  # noto'g'ri qo'shiq olinmadi
        self.assertEqual(meta["title"], YT_TRACK["title"])

    def test_preview_clip_is_rejected(self):
        sc = [{"source": "soundcloud", "id": "3", "url": "https://soundcloud.com/x/kosandra-preview",
               "title": "Kosandra", "artist": "Miyagi & Andy Panda", "duration": 221, "rank": 0}]
        downloads = {"https://soundcloud.com/x/kosandra-preview": ({"duration": 30}, True)}
        result, calls = self._run_fallback(sc, downloads)
        self.assertIsInstance(result, RuntimeError)
        self.assertIn("https://soundcloud.com/x/kosandra-preview", calls)

    def test_unrelated_songs_are_not_downloaded(self):
        sc = [{"source": "soundcloud", "id": "4", "url": "https://soundcloud.com/y/other",
               "title": "Butunlay boshqa qo'shiq", "artist": "Kimdir", "duration": 200, "rank": 0}]
        result, calls = self._run_fallback(sc, {})
        self.assertIsInstance(result, RuntimeError)
        self.assertEqual(calls, [YT_TRACK["url"]])

    def test_search_includes_soundcloud(self):
        async def hm(q, limit=20):
            return []

        async def yt(q, count=15):
            return [{"source": "youtube", "id": "y1", "url": "https://www.youtube.com/watch?v=y1",
                     "title": "Miyagi - Kosandra", "artist": "Hajime", "duration": 221, "rank": 0,
                     "display_title": "Miyagi - Kosandra"}]

        async def sc(q, count=10):
            return [{"source": "soundcloud", "id": "s1", "url": "https://soundcloud.com/m/minor",
                     "title": "Minor", "artist": "Miyagi", "duration": 183, "rank": 0,
                     "display_title": "Miyagi - Minor"}]

        with mock.patch.object(self.mp, "search_hitmotop", hm), \
             mock.patch.object(self.mp, "_safe_youtube_search", yt), \
             mock.patch.object(self.mp, "_safe_soundcloud_search", sc):
            res = run(self.mp.search_music_tracks("Miyagi Kosandra"))
        self.assertIn("soundcloud", {r["source"] for r in res})


class TestSoundCloudEngine(unittest.TestCase):
    def test_soundcloud_download_never_takes_preview_formats(self):
        from services.downloader import ytdlp_engine as eng
        captured = {}

        class FakeYDL:
            def __init__(self, opts):
                captured.update(opts)

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def extract_info(self, url, download=True):
                Path(captured["outtmpl"].replace("%(id)s.%(ext)s", "t.mp3")).write_bytes(b"x")
                return {"duration": 200}

        with tempfile.TemporaryDirectory() as d, mock.patch.object(eng.yt_dlp, "YoutubeDL", FakeYDL):
            eng.download_audio_file("https://soundcloud.com/a/b", Path(d))
        self.assertIn("format_id!*=preview", captured["format"])

    def test_search_soundcloud_parses_flat_entries(self):
        from services.downloader import ytdlp_engine as eng

        class FakeYDL:
            def __init__(self, opts):
                self.opts = opts

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def extract_info(self, query, download=False):
                assert query.startswith("scsearch")
                return {"entries": [
                    {"id": 11, "title": "Kosandra", "uploader": "miyagi_official", "artists": ["Miyagi & Andy Panda"],
                     "duration": 221.4, "webpage_url": "https://soundcloud.com/miyagi/kosandra"},
                    {"id": 12, "title": "No url"},
                    None,
                ]}

        with mock.patch.object(eng.yt_dlp, "YoutubeDL", FakeYDL):
            res = eng.search_soundcloud_tracks("Kosandra", 5)
        self.assertEqual(len(res), 1)
        self.assertEqual(res[0]["artist"], "Miyagi & Andy Panda")
        self.assertEqual(res[0]["duration"], 221)
        self.assertEqual(res[0]["source"], "soundcloud")


if __name__ == "__main__":
    unittest.main()
