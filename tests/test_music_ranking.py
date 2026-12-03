"""
Musiqa moduli reyting, tozalash, kesh kaliti va YouTube fatal-xato tekshiruv unit-testlari.
"""
import unittest

from services.downloader.music_provider import (
    _score_track,
    clean_fallback_query,
    make_track_cache_key,
)
from services.downloader.ytdlp_engine import _is_fatal_yt_error


class TestMusicRanking(unittest.TestCase):
    def test_original_beats_remix_and_dj(self):
        query = "Blinding Lights"
        orig = {
            "source": "youtube",
            "title": "The Weeknd - Blinding Lights (Official Video)",
            "artist": "TheWeekndVEVO",
            "duration": 202,
            "rank": 0,
        }
        remix = {
            "source": "hitmotop",
            "title": "Don't Stop to Blinding Lights (Deep Nyvum Mix)",
            "artist": "Deep Nyvum",
            "duration": 306,
            "is_hq": True,
            "rank": 0,
        }
        dj_ext = {
            "source": "hitmotop",
            "title": "Blinding Lights (Extended)",
            "artist": "MD DJ",
            "duration": 290,
            "is_hq": True,
            "rank": 1,
        }
        self.assertGreater(_score_track(orig, query), _score_track(remix, query))
        self.assertGreater(_score_track(orig, query), _score_track(dj_ext, query))

    def test_artist_original_beats_remix(self):
        query = "Munisa Rizayeva"
        orig = {
            "source": "hitmotop",
            "title": "Yorim bo'l",
            "artist": "Munisa Rizayeva",
            "duration": 218,
            "is_hq": True,
            "rank": 2,
        }
        rmx = {
            "source": "hitmotop",
            "title": "Oka (Remix)",
            "artist": "Munisa Rizayeva",
            "duration": 155,
            "is_hq": True,
            "rank": 0,
        }
        self.assertGreater(_score_track(orig, query), _score_track(rmx, query))

    def test_fuzzy_artist_match_transliteration(self):
        shahzoda = {
            "source": "hitmotop",
            "title": "Qora ko'zlaring",
            "artist": "Shahzoda",
            "duration": 224,
            "is_hq": True,
            "rank": 1,
        }
        other = {
            "source": "hitmotop",
            "title": "Qora Ko'zlaring",
            "artist": "Shoxrux, Sema",
            "duration": 162,
            "is_hq": True,
            "rank": 0,
        }
        s1 = _score_track(shahzoda, "Shakhzoda Qora Ko'zlaring", target_artist="Shakhzoda", target_title="Qora Ko'zlaring")
        s2 = _score_track(other, "Shakhzoda Qora Ko'zlaring", target_artist="Shakhzoda", target_title="Qora Ko'zlaring")
        self.assertGreater(s1, s2)

    def test_clean_fallback_query(self):
        q = clean_fallback_query("Jaloliddin Ahmadaliyev - Kuydirma jonim mani (Official Music Video) #Premyera")
        self.assertEqual(q, "Jaloliddin Ahmadaliyev - Kuydirma jonim mani")

    def test_track_cache_key_consistency(self):
        k1 = make_track_cache_key("Kuydirma jonim mani (Official Video)", "Jaloliddin Ahmadaliyev")
        k2 = make_track_cache_key("Kuydirma jonim mani", "Jaloliddin Ahmadaliyev")
        self.assertEqual(k1, k2)
        self.assertTrue(k1.startswith("track_norm:"))

    def test_fatal_youtube_errors(self):
        self.assertTrue(_is_fatal_yt_error(RuntimeError("ERROR: [youtube] xyz: This video is unavailable")))
        self.assertTrue(_is_fatal_yt_error(RuntimeError("Sign in to confirm you're not a bot")))
        self.assertTrue(_is_fatal_yt_error(RuntimeError("Private video")))
        self.assertFalse(_is_fatal_yt_error(RuntimeError("HTTP Error 503: Service Unavailable")))


if __name__ == "__main__":
    unittest.main()
