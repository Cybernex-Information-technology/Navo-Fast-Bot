"""
YouTube adapteri (Video va YouTube Shorts — 1080p Full HD, 50 MB chegarada avto-siqish).
"""
from pathlib import Path

from services.downloader.adapters.base import BaseMediaAdapter
from services.downloader.models import DetectedLink, MediaResult, Platform


class YouTubeAdapter(BaseMediaAdapter):
    platforms = (Platform.YOUTUBE,)

    async def download(self, link: DetectedLink, workdir: Path) -> MediaResult:
        return await self._download_video_ytdlp(
            link,
            workdir,
            supports_music=True,
            supports_round=True,
        )
