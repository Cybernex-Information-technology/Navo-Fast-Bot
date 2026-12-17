import os
from pathlib import Path
from dotenv import load_dotenv

load_dotenv()

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
DATA_DIR.mkdir(exist_ok=True)
TEMP_DIR = BASE_DIR / "temp"
TEMP_DIR.mkdir(exist_ok=True)

BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()

# Adminlar ID ro'yxati (vergul bilan ajratilgan, masalan: 12345678,87654321)
raw_admins = os.getenv("ADMIN_IDS", "").strip()
ADMIN_IDS = set()
if raw_admins:
    for aid in raw_admins.split(","):
        aid = aid.strip()
        if aid.isdigit():
            ADMIN_IDS.add(int(aid))

# Ijtimoiy tarmoqlar va brending
INSTAGRAM_URL = os.getenv("INSTAGRAM_URL", "").strip()
CHANNEL_URL = os.getenv("CHANNEL_URL", "").strip()
BOT_USERNAME = os.getenv("BOT_USERNAME", "@navofast_bot").strip()
if not BOT_USERNAME.startswith("@") and BOT_USERNAME:
    BOT_USERNAME = f"@{BOT_USERNAME}"
TEAM_NAME = os.getenv("TEAM_NAME", "CyberNexTeam").strip()

# Ma'lumotlar bazasi (PostgreSQL)
# Masalan: postgresql://navo:parol@localhost:5432/navo_bot
DATABASE_URL = os.getenv("DATABASE_URL", "").strip()
DB_POOL_MIN = int(os.getenv("DB_POOL_MIN", "1"))
DB_POOL_MAX = int(os.getenv("DB_POOL_MAX", "10"))

# yt-dlp proksi va cookie sozlamalari (server bloklanishining oldini olish uchun)
YTDLP_PROXY = os.getenv("YTDLP_PROXY", "").strip() or None
# Cookie fayl manzili: .env dagi COOKIES_FILE yoki standart /app/cookies.txt (docker-compose ulaydi).
# Admin cookie'ni Telegram orqali (/cookies) yangilaganda shu faylga yoziladi — qayta ishga tushirish shart emas.
COOKIES_PATH = os.getenv("COOKIES_FILE", "").strip() or str(BASE_DIR / "cookies.txt")
COOKIES_FILE = COOKIES_PATH if Path(COOKIES_PATH).is_file() else None


def active_cookies_file():
    """Hozir mavjud va bo'sh bo'lmagan cookie fayl manzili (yo'q bo'lsa None). Har chaqiruvda qayta tekshiriladi."""
    try:
        p = Path(COOKIES_PATH)
        if p.is_file() and p.stat().st_size > 0:
            return str(p)
    except OSError:
        pass
    return None

# Ovozli qidiruv (faster-whisper, serverning o'zida ishlaydi)
# WHISPER_MODEL: tiny | base | small | medium  (small — aniq va tez, ~1 GB RAM; RAM kam bo'lsa base ~400 MB)
WHISPER_ENABLED = os.getenv("WHISPER_ENABLED", "true").strip().lower() in ("1", "true", "yes", "on")
WHISPER_MODEL = os.getenv("WHISPER_MODEL", "small").strip() or "small"
WHISPER_THREADS = int(os.getenv("WHISPER_THREADS", "2"))
WHISPER_CACHE_DIR = os.getenv("WHISPER_CACHE_DIR", str(DATA_DIR / "whisper")).strip()

# Instagram: stories/highlights va rasmli postlar uchun gallery-dl (cookie fayli COOKIES_FILE dan olinadi)
INSTAGRAM_MAX_ITEMS = int(os.getenv("INSTAGRAM_MAX_ITEMS", "20"))

# Cheklovlar
MAX_BYTES = 49 * 1024 * 1024  # Telegram Bot API limiti (50 MB)
MAX_AUDIO_MINUTES = 25
CONCURRENCY_LIMIT = int(os.getenv("CONCURRENCY_LIMIT", "4"))
