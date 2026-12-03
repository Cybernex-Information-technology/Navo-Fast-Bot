"""
Xavfsiz HTTP mijoz (SSRF + Redirect SSRF + DNS Rebinding himoyasi).
Barcha tashqi HTTP so'rovlar shu modul orqali o'tadi:
1. Faqat http/https protokollari va global (ommaviy) IP manzillarga ruxsat.
2. SafePublicResolver: TCP ulanish paytining o'zida DNS natijasini tekshiradi (DNS Rebinding = 0).
3. allow_redirects=False + qo'lda hop-by-hop redirect tekshiruvi (Redirect SSRF = 0).
4. Content-Length va streaming hajm nazorati (xotira va disk himoyasi).
"""
from contextlib import asynccontextmanager
import ipaddress
import logging
from pathlib import Path
from typing import AsyncIterator, Dict, List, Optional, Tuple
from urllib.parse import urljoin, urlparse

import aiohttp
from aiohttp.abc import AbstractResolver
from aiohttp.resolver import DefaultResolver

log = logging.getLogger("http_safe")

DEFAULT_HEADERS: Dict[str, str] = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "en-US,en;q=0.9,uz;q=0.8",
}

REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})
BLOCKED_HOSTNAMES = frozenset({
    "localhost",
    "localhost.localdomain",
    "host.docker.internal",
    "gateway.docker.internal",
    "metadata.google.internal",
    "metadata.goog",
    "instance-data",
})
BLOCKED_SUFFIXES = (".local", ".internal", ".localhost", ".lan", ".home", ".arpa")


class UnsafeUrlError(ValueError):
    """SSRF, private IP, ruxsat etilmagan protokol yoki xavfli redirect xatosi."""


def is_public_ip(ip_str: str) -> bool:
    """
    IPv4 va IPv6 (jumladan IPv4-mapped ::ffff:127.0.0.1) manzillari
    faqat haqiqiy ommaviy (global) internet IP ekanligini qat'iy tekshiradi.
    """
    try:
        ip = ipaddress.ip_address(ip_str)
    except ValueError:
        return False

    # IPv4-mapped IPv6 (masalan ::ffff:127.0.0.1 yoki ::ffff:169.254.169.254)
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped

    if (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    ):
        return False

    return bool(ip.is_global)


def validate_public_url(url: str) -> str:
    """
    URL sintaksisini qat'iy tekshiradi:
    - Faqat http / https
    - Embedded user:pass@ yo'q
    - Localhost, ichki domen, private/loopback/reserved IP literal yo'q
    """
    if not url or not isinstance(url, str):
        raise UnsafeUrlError("Bo'sh yoki noto'g'ri URL.")

    cleaned = url.strip()
    parsed = urlparse(cleaned)

    if parsed.scheme not in ("http", "https"):
        raise UnsafeUrlError(f"Ruxsat etilmagan protokol: {parsed.scheme!r}")

    if parsed.username or parsed.password:
        raise UnsafeUrlError("URL ichida login/parol bo'lishi taqiqlangan.")

    host = (parsed.hostname or "").strip().lower().rstrip(".")
    if not host:
        raise UnsafeUrlError("URL da host nomi topilmadi.")

    if host in BLOCKED_HOSTNAMES or host.endswith(BLOCKED_SUFFIXES):
        raise UnsafeUrlError(f"Ichki hostga ulanish taqiqlangan: {host}")

    # Agar host literal IP bo'lsa, darhol is_public_ip bilan tekshirish
    parsed_ip = None
    try:
        parsed_ip = ipaddress.ip_address(host)
    except ValueError:
        parsed_ip = None

    if parsed_ip is not None:
        if not is_public_ip(host):
            raise UnsafeUrlError(f"Private/reserved IP manzil bloklandi: {host}")
        return cleaned

    if "." not in host:
        raise UnsafeUrlError(f"Noto'g'ri yoki ichki host nomi: {host}")

    return cleaned


class SafePublicResolver(AbstractResolver):
    """
    DNS Rebinding himoyali resolver:
    aiohttp TCP ulanish o'rnatayotgan paytda barcha resolved IP larni tekshiradi.
    Agar birorta ham IP ichki/private/loopback/reserved bo'lsa, ulanishni bloklaydi!
    """

    def __init__(self, inner: Optional[AbstractResolver] = None) -> None:
        self._inner = inner or DefaultResolver()

    async def resolve(
        self, host: str, port: int = 0, family: int = 0
    ) -> List[Dict[str, object]]:
        low_host = (host or "").strip().lower().rstrip(".")
        if low_host in BLOCKED_HOSTNAMES or low_host.endswith(BLOCKED_SUFFIXES):
            raise UnsafeUrlError(f"Ichki host bloklandi: {host}")

        records = await self._inner.resolve(host, port, family)
        if not records:
            raise UnsafeUrlError(f"DNS manzil topilmadi: {host}")

        safe_records: List[Dict[str, object]] = []
        for rec in records:
            ip_str = str(rec.get("host") or "")
            if not is_public_ip(ip_str):
                log.warning("SSRF/DNS bloklandi: host=%s -> ip=%s", host, ip_str)
                raise UnsafeUrlError(f"Xavfli/ichki IP manzilga ulanish bloklandi: {host} -> {ip_str}")
            safe_records.append(rec)

        return safe_records

    async def close(self) -> None:
        await self._inner.close()


async def verify_host_resolves_public(url: str, resolver: Optional[AbstractResolver] = None) -> None:
    """URL hosti DNS orqali faqat ommaviy IP ga yechilishini tasdiqlash (yt-dlp oldidan)."""
    clean_url = validate_public_url(url)
    parsed = urlparse(clean_url)
    host = parsed.hostname or ""
    port = parsed.port or (443 if parsed.scheme == "https" else 80)

    # Literal IP bo'lsa validate_public_url allaqachon tekshirdi
    try:
        ipaddress.ip_address(host)
        return
    except ValueError:
        pass

    safe_res = SafePublicResolver(inner=resolver)
    try:
        await safe_res.resolve(host, port)
    finally:
        if resolver is None:
            await safe_res.close()


@asynccontextmanager
async def safe_http_get(
    url: str,
    headers: Optional[Dict[str, str]] = None,
    timeout_sec: float = 25.0,
    sock_read_sec: Optional[float] = None,
    max_redirects: int = 5,
    resolver: Optional[AbstractResolver] = None,
) -> AsyncIterator[Tuple[aiohttp.ClientResponse, str]]:
    """
    SSRF-himoyali HTTP GET kontekst menejeri:
    - Har bir redirect hop'ini allow_redirects=False bilan qo'lda tekshiradi
    - Har bir hop SafePublicResolver orqali ulanadi (DNS rebinding himoyasi)
    - Redirect limiti (max_redirects) qat'iy nazorat qilinadi
    """
    req_headers = dict(DEFAULT_HEADERS)
    if headers:
        req_headers.update(headers)

    safe_resolver = SafePublicResolver(inner=resolver)
    connector = aiohttp.TCPConnector(resolver=safe_resolver)
    timeout = aiohttp.ClientTimeout(total=timeout_sec, sock_read=sock_read_sec or min(timeout_sec, 20.0))

    current_url = validate_public_url(url)
    session = aiohttp.ClientSession(connector=connector, timeout=timeout)
    resp: Optional[aiohttp.ClientResponse] = None

    try:
        for hop in range(max_redirects + 1):
            current_url = validate_public_url(current_url)
            resp = await session.get(current_url, headers=req_headers, allow_redirects=False)

            if resp.status in REDIRECT_STATUSES and "Location" in resp.headers:
                location = resp.headers["Location"].strip()
                await resp.release()
                resp = None
                if hop >= max_redirects:
                    raise UnsafeUrlError(f"Juda ko'p redirect (limit={max_redirects}).")
                next_url = urljoin(current_url, location)
                current_url = validate_public_url(next_url)
                continue

            yield resp, current_url
            return

        raise UnsafeUrlError(f"Juda ko'p redirect (limit={max_redirects}).")
    finally:
        if resp is not None:
            await resp.release()
        await session.close()


async def safe_resolve_redirects(
    url: str,
    headers: Optional[Dict[str, str]] = None,
    max_redirects: int = 5,
    timeout_sec: float = 10.0,
    resolver: Optional[AbstractResolver] = None,
) -> str:
    """Qisqa havolani har bir hop'ni tekshirib yakuniy xavfsiz URL ga ochish."""
    async with safe_http_get(
        url,
        headers=headers,
        timeout_sec=timeout_sec,
        max_redirects=max_redirects,
        resolver=resolver,
    ) as (_, final_url):
        return final_url


async def safe_download_to_path(
    url: str,
    dest_path: Path,
    max_bytes: int,
    headers: Optional[Dict[str, str]] = None,
    expected_prefix: Optional[str] = None,
    min_bytes: int = 1024,
    max_redirects: int = 5,
    timeout_sec: float = 45.0,
    first_chunk_validator=None,
) -> Path:
    """
    Faylni SSRF + DNS Rebinding + Redirect + Content-Length + Streaming hajm nazorati bilan yuklash.
    Xatolik bo'lsa qisman yuklangan faylni diskdan darhol o'chiradi.
    """
    try:
        async with safe_http_get(
            url,
            headers=headers,
            timeout_sec=timeout_sec,
            sock_read_sec=20.0,
            max_redirects=max_redirects,
        ) as (resp, final_url):
            if resp.status != 200:
                raise RuntimeError(f"HTTP {resp.status} xatosi ({final_url[:60]})")

            ctype = (resp.headers.get("Content-Type") or "").lower()
            if expected_prefix and expected_prefix not in ctype and "octet-stream" not in ctype:
                raise RuntimeError(f"Kutilmagan Content-Type: {ctype}")

            # Content-Length bo'lsa, 1 bayt ham yuklamasdan oldin limitni tekshirish
            raw_cl = resp.headers.get("Content-Length")
            if raw_cl and raw_cl.isdigit():
                declared_size = int(raw_cl)
                if declared_size > max_bytes:
                    raise ValueError(
                        f"Fayl hajmi ({declared_size // (1024 * 1024)} MB) ruxsat etilgan limitdan oshib ketdi."
                    )

            total = 0
            checked_first = False
            with open(dest_path, "wb") as f:
                async for chunk in resp.content.iter_chunked(65536):
                    if not checked_first:
                        checked_first = True
                        if first_chunk_validator and not first_chunk_validator(chunk[:32]):
                            raise RuntimeError("Yuklangan fayl formati yaroqsiz.")
                    total += len(chunk)
                    if total > max_bytes:
                        raise ValueError("Fayl hajmi ruxsat etilgan limitdan oshib ketdi.")
                    f.write(chunk)

        if total < min_bytes:
            dest_path.unlink(missing_ok=True)
            raise RuntimeError(f"Yuklangan fayl juda kichik ({total} bayt).")
        return dest_path
    except Exception:
        dest_path.unlink(missing_ok=True)
        raise
