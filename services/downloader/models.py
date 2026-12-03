"""
Universal Media Downloader uchun yagona ma'lumot modellari.
Barcha platforma adapterlari aynan shu MediaResult formatini qaytaradi.
"""
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any, Dict, List, Optional

# Telegram Bot API cheklovlari:
# - sendPhoto / InputMediaPhoto: 10 MB (xavfsiz zaxira bilan 9.75 MB)
# - sendVideo / sendAudio / sendDocument: 50 MB (core.config.MAX_BYTES = 49 MB)
MAX_PHOTO_BYTES = 9 * 1024 * 1024 + 768 * 1024


class Platform(str, Enum):
    INSTAGRAM = "instagram"
    TIKTOK = "tiktok"
    YOUTUBE = "youtube"
    FACEBOOK = "facebook"
    TWITTER = "twitter"
    PINTEREST = "pinterest"
    THREADS = "threads"
    REDDIT = "reddit"
    TELEGRAM = "telegram"
    UNKNOWN = "unknown"


class ContentHint(str, Enum):
    REEL = "reel"
    VIDEO = "video"
    POST = "post"
    PHOTO = "photo"
    CAROUSEL = "carousel"
    STORY = "story"
    HIGHLIGHT = "highlight"
    SHORTS = "shorts"
    PUBLIC_POST = "public_post"
    PRIVATE_POST = "private_post"
    UNKNOWN = "unknown"


class MediaKind(str, Enum):
    VIDEO = "video"
    PHOTO = "photo"
    CAROUSEL = "carousel"
    AUDIO = "audio"


@dataclass
class DetectedLink:
    """Foydalanuvchi yuborgan havolani tahlil qilish natijasi."""
    raw_url: str
    resolved_url: str
    normalized_url: str
    platform: Platform
    content_hint: ContentHint = ContentHint.UNKNOWN
    is_shortlink: bool = False


@dataclass
class MediaItem:
    """Bitta media fayl (rasm, video yoki audio)."""
    kind: MediaKind
    path: Path
    width: Optional[int] = None
    height: Optional[int] = None
    duration: Optional[int] = None
    caption: Optional[str] = None


@dataclass
class MediaResult:
    """Adapter yuklab bergan yakuniy natija (bitta video, bitta rasm yoki carousel albom)."""
    platform: Platform
    kind: MediaKind
    items: List[MediaItem] = field(default_factory=list)
    title: str = ""
    original_url: str = ""
    supports_music_extract: bool = False
    supports_round_video: bool = False
    extra: Dict[str, Any] = field(default_factory=dict)


class UnsupportedContentError(Exception):
    """Foydalanuvchiga tushunarli xabar bilan qaytariladigan cheklov (masalan: yopiq akkaunt yoki story)."""
    def __init__(self, user_message: str, reason: str = ""):
        super().__init__(reason or user_message)
        self.user_message = user_message
        self.reason = reason
