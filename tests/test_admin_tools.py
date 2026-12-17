"""
Admin vositalari: /cookies orqali cookie faylini yangilash va /logs.
"""
import asyncio
import io
import tempfile
import unittest
from pathlib import Path
from unittest import mock


def run(coro):
    return asyncio.run(coro)


class FakeDoc:
    def __init__(self, data: bytes):
        self.data = data
        self.file_size = len(data)


class FakeMsg:
    def __init__(self, user_id=42, document=None, text=None):
        self.from_user = type("U", (), {"id": user_id})()
        self.document = document
        self.text = text
        self.answers = []
        self.deleted = False

    async def answer(self, text, **kw):
        self.answers.append(text)

    async def answer_document(self, document, caption=None):
        self.answers.append(("doc", caption))

    async def delete(self):
        self.deleted = True


class FakeBot:
    async def download(self, doc, destination):
        if isinstance(destination, io.BytesIO):
            destination.write(doc.data)


IG = b".instagram.com\tTRUE\t/\tTRUE\t1829205129\tsessionid\t1%3Ax\n"
YT = ".youtube.com\tTRUE\t/\tTRUE\t1829205129\tSID\tabc\n"


class TestCookieUploadHandler(unittest.TestCase):
    def setUp(self):
        from services.bot.handlers import admin
        import core.config as cfg
        self.admin = admin
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "cookies.txt"
        self.path.write_text(YT)
        self.patches = [
            mock.patch.object(admin, "ADMIN_IDS", {42}),
            mock.patch.object(cfg, "COOKIES_PATH", str(self.path)),
        ]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    def test_admin_upload_merges_and_deletes_message(self):
        msg = FakeMsg(document=FakeDoc(IG))
        run(self.admin.cmd_cookies_upload(msg, FakeBot()))
        content = self.path.read_text()
        self.assertIn("sessionid", content)
        self.assertIn("SID", content)          # YouTube cookie saqlanib qoldi
        self.assertTrue(msg.deleted)            # maxfiy xabar chatdan o'chirildi
        self.assertIn("Cookie yangilandi", msg.answers[-1])
        self.assertIn("Instagram akkaunt (sessionid): ✅", msg.answers[-1])
        self.assertNotIn("1%3Ax", msg.answers[-1])  # cookie qiymati javobda chiqmaydi

    def test_non_admin_cannot_upload(self):
        msg = FakeMsg(user_id=7, document=FakeDoc(IG))
        run(self.admin.cmd_cookies_upload(msg, FakeBot()))
        self.assertNotIn("sessionid", self.path.read_text())
        self.assertIn("faqat bot adminlari", msg.answers[-1])

    def test_invalid_file_keeps_old_cookies(self):
        msg = FakeMsg(document=FakeDoc(b"bu cookie emas"))
        run(self.admin.cmd_cookies_upload(msg, FakeBot()))
        self.assertEqual(self.path.read_text(), YT)
        self.assertTrue(msg.deleted)
        self.assertIn("yaroqli Netscape", msg.answers[-1])

    def test_logs_command_returns_recent_lines(self):
        import logging
        from core.logbuffer import LOG_BUFFER
        lg = logging.getLogger("navo_admin_test")
        lg.setLevel(logging.INFO)
        lg.addHandler(LOG_BUFFER)
        try:
            lg.error("sinov xatosi 123")
        finally:
            lg.removeHandler(LOG_BUFFER)
        msg = FakeMsg(text="/logs 5 xato")
        run(self.admin.cmd_logs(msg))
        self.assertIn("sinov xatosi 123", msg.answers[-1])


if __name__ == "__main__":
    unittest.main()
