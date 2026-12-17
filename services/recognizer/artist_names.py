"""
Ovozli qidiruv uchun mashhur ijrochilar ro'yxati va Whisper natijasini to'g'rilash.

Whisper qisqa ovozli xabarlarda o'zbek/rus ismlarini ko'pincha noto'g'ri yozadi
("Шахзода", "Shaxsoda", "Шахриёр" ...). Bu modul:
1) Whisper'ga ism yozilishini o'rgatuvchi prompt matnini beradi;
2) eshitilgan matnni lotinga o'girib, ro'yxatdagi eng yaqin ijrochi nomiga to'g'rilaydi.
"""
import re
from difflib import SequenceMatcher
from typing import List, Optional, Tuple

# Kanonik yozilish (qidiruvda shu ko'rinishda ishlatiladi)
ARTISTS: List[str] = [
    # O'zbek estradasi
    "Shahzoda", "Ummon", "Rayhon", "Ozoda", "Lola Yuldasheva", "Sevara Nazarxon",
    "Jaloliddin Ahmadaliyev", "Xamdam Sobirov", "Munisa Rizayeva", "Shohruhxon",
    "Ziyoda", "Yulduz Usmonova", "Sherali Jo'rayev", "Shohjahon Jo'rayev",
    "Ulug'bek Rahmatullayev", "Konsta", "Bojalar", "Benom", "Dilshod Rahmonov",
    "Kamron", "Nilufar Usmonova", "Manzura", "Gulsanam Mamazoitova", "Mohirjon",
    "Sardor Rahimxon", "Asal Shodiyeva", "Alisher Fayz", "Davron Ergashev",
    "Ruxshona", "Muxlisa Bonu", "G'aybulla Tursunov", "Yodgor Mirzajonov",
    "Dilnoza Ismiyaminova", "Xurshid Rasulov", "Sanjar Ergashev", "Ozodbek Nazarbekov",
    "Shaxriyor", "Lola", "Bahrom Nazarov", "Feruza Jumaniyozova", "Sardor Mamadaliyev",
    "Ulug'bek Yuldoshev", "Jasur Umirov", "Dilso'z", "Xojiakbar Hamidov",
    # Rus va MDH
    "Miyagi", "Andy Panda", "Эндшпиль", "Jah Khalib", "Macan", "Скриптонит", "Баста",
    "Zivert", "Konfuz", "Morgenshtern", "HammAli & Navai", "Navai", "Rauf & Faik",
    "Artik & Asti", "Егор Крид", "Элджей", "JONY", "Xcho", "Bakr", "Tanir & Tyomcha",
    "Andro", "Mona", "Канги", "Ramil'", "Мот", "Тимати", "Ани Лорак", "Каспийский Груз",
    # Xorijiy
    "The Weeknd", "Eminem", "Imagine Dragons", "Billie Eilish", "Ed Sheeran", "Dua Lipa",
    "Rihanna", "Shakira", "Taylor Swift", "Drake", "Travis Scott", "Bad Bunny", "BTS",
    "Tarkan", "Bruno Mars", "Sia", "Adele", "Coldplay",
]

_CYR = {
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "yo", "ж": "j", "з": "z",
    "и": "i", "й": "y", "к": "k", "л": "l", "м": "m", "н": "n", "о": "o", "п": "p", "р": "r",
    "с": "s", "т": "t", "у": "u", "ф": "f", "х": "x", "ц": "ts", "ч": "ch", "ш": "sh", "щ": "sh",
    "ъ": "", "ы": "i", "ь": "", "э": "e", "ю": "yu", "я": "ya", "ў": "o", "қ": "k", "ғ": "g", "ҳ": "h",
}


def normalize_name(text: str) -> str:
    """Taqqoslash uchun: lotinga o'girish va o'xshash tovushlarni birxillashtirish."""
    s = (text or "").lower()
    s = "".join(_CYR.get(ch, ch) for ch in s)
    s = re.sub(r"[ʻʼ'`’‘]", "", s)
    s = s.replace("&", " ")
    # x/h, q/k, kh/h kabi o'zgarishlar bir xil hisoblanadi
    s = s.replace("kh", "h").replace("x", "h").replace("q", "k").replace("w", "v")
    s = re.sub(r"(.)\1+", r"\1", s)  # takroriy harflar: "shahzoda" == "shahzodda"
    s = re.sub(r"[^a-z0-9 ]+", " ", s)
    return re.sub(r"\s+", " ", s).strip()


_NORMALIZED = [(normalize_name(a), a) for a in ARTISTS]


def whisper_prompt() -> str:
    """Whisper'ga beriladigan qisqa kontekst (prompt ~200 tokendan oshmasligi kerak)."""
    return "Qo'shiq yoki ijrochi nomi. Название песни или исполнителя. " + ", ".join(ARTISTS[:60]) + "."


def correct_artist_query(text: str, threshold: float = 0.8) -> Tuple[str, Optional[str]]:
    """
    Eshitilgan matndagi ijrochi nomini ro'yxatdagi to'g'ri yozilishga almashtiradi.
    Qaytaradi: (tuzatilgan so'rov, topilgan ijrochi yoki None).
    Matnda qo'shiq nomi ham bo'lsa ("shaxzoda ko'zlarim") — ijrochi qismi tuzatiladi, qolgani saqlanadi.
    """
    if not text:
        return text, None
    words = text.split()
    norm_words = [normalize_name(w) for w in words]

    # Nomzodlar: (qamragan so'zlar soni, moslik, boshlanish, tugash, ijrochi)
    candidates: List[Tuple[int, float, int, int, str]] = []
    for norm_artist, canonical in _NORMALIZED:
        n_tokens = max(1, len(norm_artist.split()))
        short_name = len(norm_artist.replace(" ", "")) <= 4
        for size in {n_tokens, n_tokens + 1, max(1, n_tokens - 1)}:
            for start in range(0, max(1, len(words) - size + 1)):
                window = " ".join(w for w in norm_words[start:start + size] if w)
                if not window:
                    continue
                ratio = SequenceMatcher(None, window, norm_artist).ratio()
                # Juda qisqa nomlar (Sia, BTS, Mona, Мот) faqat aynan mos kelsa qabul qilinadi
                if ratio >= threshold and (not short_name or ratio == 1.0):
                    covered = len(norm_words[start:start + size])
                    candidates.append((covered, ratio, start, start + size, canonical))

    if not candidates:
        return text, None
    # Ko'proq so'zni qamragan (to'liqroq) ism ustun: "lola yo'ldosheva" → "Lola Yuldasheva", "Lola" emas
    covered, ratio, start, end, canonical = max(candidates, key=lambda c: (c[0], c[1]))
    corrected = " ".join(words[:start] + [canonical] + words[end:]).strip()
    return corrected, canonical
