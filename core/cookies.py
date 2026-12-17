"""
Netscape formatidagi cookies.txt ni tekshirish va birlashtirish (admin /cookies buyrug'i uchun).

Qoidalar:
- Faqat to'g'ri Netscape qatorlari qabul qilinadi (7 ta TAB bilan ajratilgan maydon).
- Yangi faylda qaysi saytlar bo'lsa (youtube.com, google.com, instagram.com ...), eski fayldagi
  o'sha saytlarning cookie'lari almashtiriladi; boshqa saytlarniki saqlanib qoladi.
  Masalan, faqat Instagram cookie'si yuborilsa — YouTube cookie'lari o'chmaydi.
- Fayl joyida qayta yoziladi (docker bind-mount qilingan bitta fayl bo'lgani uchun rename ishlatilmaydi).
"""
from pathlib import Path
from typing import Dict, List, Set, Tuple

HEADER = "# Netscape HTTP Cookie File\n# Navo Fast Bot tomonidan yangilangan\n"
MAX_COOKIE_FILE_BYTES = 512 * 1024


def _site(domain: str) -> str:
    """'.www.youtube.com' → 'youtube.com' (oxirgi ikki bo'lak)."""
    d = domain.strip().lstrip(".").lower()
    if d.startswith("#httponly_"):
        d = d[len("#httponly_"):]
    parts = [p for p in d.split(".") if p]
    return ".".join(parts[-2:]) if len(parts) >= 2 else d


def parse_cookie_lines(text: str) -> List[str]:
    """Faqat yaroqli Netscape cookie qatorlarini qaytaradi (izohlar va bo'sh qatorlarsiz)."""
    valid: List[str] = []
    for raw in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        line = raw.rstrip("\n")
        if not line.strip():
            continue
        # "#HttpOnly_" prefiksi — izoh emas, haqiqiy cookie
        if line.startswith("#") and not line.startswith("#HttpOnly_"):
            continue
        fields = line.split("\t")
        if len(fields) != 7:
            continue
        domain, flag, path, secure, expiry, name, _value = fields
        if not domain or not name or flag.upper() not in ("TRUE", "FALSE") or secure.upper() not in ("TRUE", "FALSE"):
            continue
        if not expiry.strip().lstrip("-").isdigit():
            continue
        valid.append(line)
    return valid


def summarize(lines: List[str]) -> Dict[str, Dict[str, object]]:
    """Saytlar bo'yicha qisqa hisobot: cookie soni va kirgan akkaunt belgisi (qiymatlarsiz)."""
    out: Dict[str, Dict[str, object]] = {}
    for line in lines:
        f = line.split("\t")
        site = _site(f[0])
        entry = out.setdefault(site, {"count": 0, "names": set()})
        entry["count"] = int(entry["count"]) + 1
        entry["names"].add(f[5])  # type: ignore[union-attr]
    return out


def login_flags(lines: List[str]) -> Tuple[bool, bool]:
    """(YouTube/Google akkaunt bor, Instagram sessionid bor)."""
    names_by_site = {site: info["names"] for site, info in summarize(lines).items()}
    yt_names: Set[str] = set(names_by_site.get("youtube.com", set())) | set(names_by_site.get("google.com", set()))
    yt = bool(yt_names & {"SID", "__Secure-1PSID", "__Secure-3PSID", "LOGIN_INFO", "SAPISID"})
    ig = "sessionid" in names_by_site.get("instagram.com", set())
    return yt, ig


def merge_cookies(existing_text: str, new_text: str) -> Tuple[str, List[str]]:
    """
    Yangi cookie'larni mavjud faylga birlashtiradi.
    Qaytaradi: (yangi fayl matni, yangilangan saytlar ro'yxati).
    """
    new_lines = parse_cookie_lines(new_text)
    if not new_lines:
        raise ValueError("Faylda yaroqli Netscape cookie qatorlari topilmadi.")
    new_sites = {_site(l.split("\t")[0]) for l in new_lines}
    kept = [l for l in parse_cookie_lines(existing_text) if _site(l.split("\t")[0]) not in new_sites]
    merged = HEADER + "\n" + "\n".join(kept + new_lines) + "\n"
    return merged, sorted(new_sites)


def write_cookie_file(path: str, content: str) -> None:
    """
    Faylni joyida qayta yozish (bind-mount uchun xavfsiz). Egasi va ruxsatlari o'zgarmaydi —
    serverdagi deploy skripti zaxira olishda faylni o'qiy olishi kerak.
    """
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "w", encoding="utf-8") as f:
        f.write(content)
