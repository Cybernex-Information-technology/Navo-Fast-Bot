"""
Instagram postini cookie'siz olish: ochiq "embed" sahifasi (instagram.com/p/<kod>/embed/captioned/).
Bu sahifa saytlarga post joylash uchun mo'ljallangan, tizimga kirishni talab qilmaydi va
ichida postning rasm/video havolalari (karusel elementlari bilan) JSON ko'rinishida bo'ladi.

Tahlil tartibi:
1. Sahifadagi (ko'pincha ikki marta "escape" qilingan) JSON dan `shortcode_media` obyektini ajratish
   — karuselning barcha elementlari (edge_sidecar_to_children) va video havolalari shu yerda;
2. bo'lmasa — matndagi barcha "display_url"/"video_url" qiymatlari;
3. bo'lmasa — <img class="EmbeddedMediaImage" src="..."> (kamida birinchi rasm).
"""
import html as html_lib
import json
import logging
import re
from typing import Any, Dict, List, Optional
from urllib.parse import urlparse

from services.downloader.http_safe import safe_http_get

log = logging.getLogger("adapters.instagram_embed")

_SHORTCODE_RE = re.compile(r"/(?:p|reel|reels|tv)/([A-Za-z0-9_-]{5,})")
_EMBED_IMG_RE = re.compile(r'<img[^>]+class="[^"]*EmbeddedMediaImage[^"]*"[^>]+src="([^"]+)"', re.IGNORECASE)
_URL_FIELD_RE = re.compile(r'"(display_url|video_url)"\s*:\s*"(https://[^"]+)"')

EMBED_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9,ru;q=0.8",
    "Sec-Fetch-Mode": "navigate",
    "Sec-Fetch-Dest": "iframe",
}


def extract_shortcode(url: str) -> Optional[str]:
    m = _SHORTCODE_RE.search(urlparse(url).path or "")
    return m.group(1) if m else None


def _unescape(text: str) -> str:
    """Sahifadagi JSON qatlamlarini ochish: \\\\" → ", \\/ → /, \\u0026 → & (bir necha qavat)."""
    out = text
    for _ in range(3):
        prev = out
        out = (
            out.replace('\\\\"', '"')
            .replace('\\"', '"')
            .replace("\\/", "/")
            .replace("\\\\u0026", "&")
            .replace("\\u0026", "&")
            .replace("\\\\", "\\")
        )
        if out == prev:
            break
    return out


def _item(kind: str, url: str) -> Dict[str, str]:
    return {"kind": kind, "url": html_lib.unescape(url)}


def _items_from_media(media: Dict[str, Any]) -> List[Dict[str, str]]:
    nodes: List[Dict[str, Any]] = []
    sidecar = (media.get("edge_sidecar_to_children") or {}).get("edges") or []
    for edge in sidecar:
        node = edge.get("node") if isinstance(edge, dict) else None
        if isinstance(node, dict):
            nodes.append(node)
    if not nodes:
        nodes = [media]
    items: List[Dict[str, str]] = []
    for node in nodes:
        if node.get("is_video") and node.get("video_url"):
            items.append(_item("video", node["video_url"]))
        elif node.get("display_url"):
            items.append(_item("photo", node["display_url"]))
    return items


def _find_shortcode_media(text: str) -> Optional[Dict[str, Any]]:
    decoder = json.JSONDecoder()
    for key in ('"shortcode_media"', '"xdt_shortcode_media"'):
        pos = text.find(key)
        while pos != -1:
            brace = text.find("{", pos + len(key))
            if brace != -1:
                try:
                    obj, _ = decoder.raw_decode(text[brace:])
                    if isinstance(obj, dict) and (obj.get("display_url") or obj.get("edge_sidecar_to_children")):
                        return obj
                except ValueError:
                    pass
            pos = text.find(key, pos + 1)
    return None


def _dedupe(items: List[Dict[str, str]]) -> List[Dict[str, str]]:
    seen = set()
    out = []
    for it in items:
        key = urlparse(it["url"]).path
        if key and key not in seen:
            seen.add(key)
            out.append(it)
    return out


def parse_embed_html(page: str) -> List[Dict[str, str]]:
    """Embed sahifasidan media ro'yxati: [{"kind": "photo"|"video", "url": ...}] (tartib saqlanadi)."""
    text = _unescape(page)

    media = _find_shortcode_media(text)
    if media:
        items = _dedupe(_items_from_media(media))
        if items:
            return items

    # JSON obyektini ajratib bo'lmasa — barcha display_url/video_url qiymatlari
    found = [
        _item("video" if field == "video_url" else "photo", url)
        for field, url in _URL_FIELD_RE.findall(text)
    ]
    if found:
        videos = [f for f in found if f["kind"] == "video"]
        photos = [f for f in found if f["kind"] == "photo"]
        # Video bo'lsa, uning muqova rasmini alohida yubormaslik uchun faqat videolar + qolgan rasmlar
        items = _dedupe(videos + photos) if videos and len(photos) <= len(videos) else _dedupe(found)
        if items:
            return items

    img = _EMBED_IMG_RE.search(page)
    if img:
        return [_item("photo", img.group(1))]
    return []


async def fetch_embed_items(url: str) -> List[Dict[str, str]]:
    """Post havolasi bo'yicha embed sahifasini yuklab, media ro'yxatini qaytaradi."""
    code = extract_shortcode(url)
    if not code:
        return []
    embed_url = f"https://www.instagram.com/p/{code}/embed/captioned/"
    async with safe_http_get(embed_url, headers=EMBED_HEADERS, timeout_sec=15.0, max_redirects=3) as (resp, final_url):
        if resp.status != 200:
            log.info("Instagram embed status %s (%s)", resp.status, code)
            return []
        if "/accounts/login" in final_url:
            log.info("Instagram embed login sahifasiga yo'naltirdi (%s)", code)
            return []
        raw = await resp.content.read(4 * 1024 * 1024)
    items = parse_embed_html(raw.decode("utf-8", errors="ignore"))
    log.info("Instagram embed: %d ta media topildi (%s)", len(items), code)
    return [it for it in items if it["url"].startswith("https://")]
