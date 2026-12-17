"""
Musiqa handlerlarining to'liq oqimi (Telegram obyektlari soxta, tarmoq yo'q):
- matn bilan qidiruv → 1-sahifa ro'yxati
- video ostidagi «Qo'shiqni yuklab olish» → aniqlangan qo'shiq variantlari ro'yxati
- aniqlanmasa → parcha yuborilmaydi, «asl ovoz» tugmasi taklif qilinadi
- ovozli xabar → Whisper matni bo'yicha qidiruv
- sahifalash va raqam tanlash callbacklari
"""
import asyncio
import json
import unittest
from pathlib import Path
from unittest import mock


def run(coro):
    return asyncio.run(coro)


class FakeMessage:
    _next_id = 1

    def __init__(self, user_id=42, voice=None):
        self.from_user = type("U", (), {"id": user_id})()
        self.voice = voice
        self.audio = None
        self.video = None
        self.video_note = None
        self.sent = []      # (kind, text/args, kwargs)
        self.edits = []
        self.deleted = False
        self.message_id = FakeMessage._next_id
        FakeMessage._next_id += 1

    async def answer(self, text, **kw):
        msg = FakeMessage(self.from_user.id)
        msg.parent = self
        self.sent.append(("text", text, kw))
        return msg

    async def answer_audio(self, **kw):
        self.sent.append(("audio", kw.get("title"), kw))
        return type("M", (), {"audio": None})()

    async def edit_text(self, text, parse_mode=None, reply_markup=None):
        self.edits.append((text, reply_markup))

    async def delete(self):
        self.deleted = True


class FakeCall:
    def __init__(self, data, message=None, user_id=42):
        self.data = data
        self.message = message or FakeMessage(user_id)
        self.from_user = type("U", (), {"id": user_id})()
        self.answers = []

    async def answer(self, text=None, show_alert=False):
        self.answers.append(text)


class FakeDB:
    def __init__(self):
        self.buttons = {}
        self.cache = {}

    async def save_button_data(self, key, data):
        self.buttons[key] = json.loads(json.dumps(data))

    async def get_button_data(self, key):
        return self.buttons.get(key)

    async def get_cached_media(self, url, media_type="video"):
        return self.cache.get((url, media_type))

    async def set_cached_media(self, url, media_type, file_id, title="", extra=None):
        self.cache[(url, media_type)] = (file_id, extra or {})

    async def increment_user_downloads(self, user_id, media_type):
        pass


RESULTS = [
    {"source": "hitmotop", "url": f"https://rus.hitmotop.com/get/music/{i}.mp3",
     "title": f"Kosandra {i}", "artist": "Miyagi & Andy Panda", "duration": 221}
    for i in range(14)
]


class TestMusicHandlerFlows(unittest.TestCase):
    def setUp(self):
        from services.bot.handlers import music
        from services.recognizer import search_service
        self.music = music
        self.db = FakeDB()
        self.searches = []

        async def fake_search(query, limit=30, target_artist="", target_title=""):
            self.searches.append((query, target_artist, target_title))
            return [] if "topilmaydi" in query else list(RESULTS)

        self.patches = [
            mock.patch.object(music, "Database", self.db),
            mock.patch.object(search_service, "Database", self.db),
            mock.patch.object(music, "search_music_tracks", fake_search),
        ]
        for p in self.patches:
            p.start()
        # Har bir test uchun yangi limiter (interval cheklovi testlarga xalaqit bermasin)
        self.music.MUSIC_LIMITER = self.music.UserRateLimiter(max_active=5, min_interval=0)

    def tearDown(self):
        for p in self.patches:
            p.stop()

    def test_text_search_shows_paged_list(self):
        msg = FakeMessage()
        run(self.music.process_music_search(msg, "Miyagi"))
        self.assertEqual(self.searches[0][0], "Miyagi")
        # Status xabari yaratilgan va ro'yxatga aylantirilgan
        self.assertEqual(msg.sent[0][1], "🔎 Qo'shiq qidirilmoqda...")
        status = self._find_status(msg)
        text, kb = status.edits[-1]
        self.assertIn("<b>10.</b>", text)
        self.assertIn("🔍 Miyagi", text)
        self.assertEqual(len(kb.inline_keyboard), 3)  # 5 + 5 raqam + navigatsiya
        self.assertEqual(kb.inline_keyboard[-1][-1].text, "➡️")

    def _find_status(self, msg):
        """answer() qaytargan oxirgi status xabari (ro'yxat shu xabar o'rniga chiqadi)."""
        return self._status_holder[-1]

    def test_not_found_message(self):
        msg = FakeMessage()
        run(self.music.process_music_search(msg, "topilmaydi qo'shiq"))
        status = self._status_holder[-1]
        self.assertIn("hech narsa topilmadi", status.edits[-1][0])

    def run(self, result=None):
        # FakeMessage.answer qaytargan status xabarlarini kuzatish
        self._status_holder = []
        original_answer = FakeMessage.answer
        holder = self._status_holder

        async def tracking_answer(msg_self, text, **kw):
            status = await original_answer(msg_self, text, **kw)
            holder.append(status)
            return status

        with mock.patch.object(FakeMessage, "answer", tracking_answer):
            return super().run(result)

    def test_video_song_button_shows_candidates_list(self):
        self.db.buttons["k1"] = {"url": "https://www.instagram.com/reel/abc/"}

        async def fake_recognize(url, workdir):
            return ("Kosandra", "Miyagi & Andy Panda")

        call = FakeCall("dl_aud:k1")
        with mock.patch.object(self.music, "_recognize_video_song", fake_recognize):
            run(self.music.on_extract_song_from_video(call))
        status = self._status_holder[-1]
        text, kb = status.edits[-1]
        self.assertIn("Videodagi qo'shiq: Miyagi &amp; Andy Panda — Kosandra", text)
        self.assertIn("<b>1.</b>", text)
        self.assertEqual(self.searches[-1], ("Miyagi & Andy Panda Kosandra", "Miyagi & Andy Panda", "Kosandra"))
        # Hech qanday audio (parcha) o'z-o'zidan yuborilmagan
        self.assertFalse([s for s in call.message.sent if s[0] == "audio"])

    def test_video_song_not_recognized_offers_original_audio_button(self):
        self.db.buttons["k2"] = {"url": "https://www.instagram.com/reel/xyz/"}

        async def fake_recognize(url, workdir):
            return None

        call = FakeCall("dl_aud:k2")
        with mock.patch.object(self.music, "_recognize_video_song", fake_recognize):
            run(self.music.on_extract_song_from_video(call))
        status = self._status_holder[-1]
        text, kb = status.edits[-1]
        self.assertIn("aniqlanmadi", text)
        self.assertEqual(kb.inline_keyboard[0][0].callback_data, "dl_orig:k2")
        self.assertFalse([s for s in call.message.sent if s[0] == "audio"])

    def test_paging_and_pick_callbacks(self):
        msg = FakeMessage()
        run(self.music.process_music_search(msg, "Miyagi"))
        status = self._status_holder[-1]
        kb = status.edits[-1][1]
        next_cb = kb.inline_keyboard[-1][-1].callback_data
        self.assertTrue(next_cb.startswith("mp:"))

        page_msg = FakeMessage()
        run(self.music.on_page_results(FakeCall(next_cb, message=page_msg)))
        text, kb2 = page_msg.edits[-1]
        self.assertIn("<b>11.</b>", text)
        self.assertIn("<b>14.</b>", text)
        self.assertEqual(kb2.inline_keyboard[0][0].text, "11")

        picked = []

        async def fake_send(message, track, user_id, cache_key_url=None):
            picked.append(track)
            return True

        pick_cb = kb2.inline_keyboard[0][0].callback_data
        with mock.patch.object(self.music, "send_track_mp3", fake_send):
            call = FakeCall(pick_cb)
            run(self.music.on_pick_result(call))
        self.assertEqual(picked[0]["url"], RESULTS[10]["url"])
        self.assertIn("11-qo'shiq", call.answers[0])

        # Eskirgan sessiya
        stale = FakeCall("mt:deadbeef00:0")
        run(self.music.on_pick_result(stale))
        self.assertIn("eskirgan", stale.answers[0])

        # Yopish
        close_msg = FakeMessage()
        run(self.music.on_close_results(FakeCall(kb2.inline_keyboard[-1][1].callback_data, message=close_msg)))
        self.assertTrue(close_msg.deleted)

    def test_voice_message_spoken_name_search(self):
        voice = type("V", (), {"file_size": 12000})()
        msg = FakeMessage(voice=voice)

        class FakeBot:
            async def download(self, media, destination):
                Path(destination).write_bytes(b"OggS" + b"\x00" * 100)

        async def fake_voice(path):
            return None, "Miyagi"

        with mock.patch.object(self.music, "_recognize_voice", fake_voice):
            run(self.music.on_user_media_message(msg, FakeBot()))
        status = self._status_holder[-1]
        texts = [t for t, _ in status.edits]
        self.assertTrue(any("Siz aytdingiz: «Miyagi»" in t for t in texts))
        self.assertIn("🎙 Miyagi", texts[-1])
        self.assertEqual(self.searches[-1][0], "Miyagi")


if __name__ == "__main__":
    unittest.main()
