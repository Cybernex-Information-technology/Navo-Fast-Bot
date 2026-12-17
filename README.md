# 🚀 Navo Fast Bot — Production Microservice Architecture

> **CyberNexTeam** tomonidan ishlab chiqilgan yuqori tezlikdagi media yuklovchi va musiqa aniqlovchi Telegram bot.

---

## 📌 Asosiy Imkoniyatlar va Yechilgan Muammolar

1. **🎬 Yuqori Sifatli Video (1080p gacha):**
   - Video sifati avvalgidek 360p ga tushib ketmaydi.
   - Vertikal videolarda (Instagram Reels, TikTok, YouTube Shorts) eni-bo'yi cho'zilib ketishi yoki qora hoshiyalar (black bars) paydo bo'lishining oldi olingan (`ffprobe` o'lchamlar tahlili).
2. **🎵 To'liq MP3 Qo'shiq (SongFast uslubida):**
   - Video ostidagi «Qo'shiqni yuklab olish» — Shazam aniqlagan qo'shiqning to'liq variantlari
     `1. Ijrochi - Nom 3:41` ro'yxati bilan chiqadi, raqam tanlanganda to'liq MP3 yuboriladi.
   - Qo'shiq aniqlanmasa parcha o'z-o'zidan yuborilmaydi — «asl ovozni yuklash» tugmasi taklif qilinadi.
   - Nom bo'yicha qidiruv: 30 tagacha natija, 10 tadan sahifa, 1..10 tugmalar va ⬅️ ❌ ➡️ navigatsiya.
   - 🎙 Ovozli qidiruv: ovozli xabarda «Miyagi» desangiz — Whisper (serverda, bepul) matnga aylantirib qidiradi;
     qo'shiq yozib yuborilsa — Shazam aniqlaydi.
3. **📸 Instagram to'liq:**
   - Reels — cookie bilan eng tiniq (1080p) video; rasmli postlar va albomlar (20 tagacha); Stories va Highlights.
   - `instagram.com/share/...` va highlight ulashish havolalari ham taniladi.
4. **⚡ Tugmalar Hech Qachon Eskirmaydi:**
   - Server qayta ishga tushganda yoki bot to'xtab qolganda `Bu tugma eskirgan...` xatosi chiqmaydi (to'g'ridan-to'g'ri YouTube ID va PostgreSQL bazasi).
5. **📊 To'liq Admin Panel va Statistika:**
   - `/admin` yoki `/stat` orqali jami foydalanuvchilar soni, 24 soatlik faol odamlar va yuklashlar statistikasi.
   - `/broadcast <matn>` orqali barcha foydalanuvchilarga xabar tarqatish.
6. **🛡️ Server IP Bloklanishlaridan Himoya:**
   - YouTube `429 Too Many Requests` yoki `Sign in to confirm you're not a bot` muammolari uchun proksi va `cookies.txt` qo'llab-quvvatlanadi.
7. **💾 Ma'lumotlar Bazasi (PostgreSQL):**
   - `asyncpg` connection pool, ulanish `.env` dagi `DATABASE_URL` orqali.
   - Eski SQLite (`data/bot.db`) ma'lumotlarini ko'chirish: `python scripts/migrate_sqlite_to_postgres.py data/bot.db`
8. **🎉 Kreativ va Xushchaqchaq Yuklash Xabarlari:**
   - Yuklash jarayonida kayfiyatni ko'taruvchi qiziqarli gaplar almashib turadi.

---

## 🏗️ Arxitektura (Microservices & Modular Design)

```
├── core/
│   ├── config.py             # Muhit sozlamalari (.env)
│   ├── database.py           # Ma'lumotlar bazasi (Users, Kesh, Statistika)
│   └── fun_phrases.py        # Kreativ yuklash xabarlari
├── services/
│   ├── downloader/           # 1-Xizmat: Video va Audio yuklash (yt-dlp + ffprobe)
│   ├── recognizer/           # 2-Xizmat: Musiqani aniqlash (Shazam + Qidiruv)
│   └── bot/                  # 3-Xizmat: Telegram interfeysi (aiogram 3.x)
│       ├── handlers/         # Start, Media, Musiqa, Admin
│       ├── keyboards/        # Inline tugmalar
│       └── middlewares/      # Foydalanuvchilarni avtomatik ro'yxatga olish
├── bot.py                    # Asosiy ishga tushirish fayli
├── Dockerfile                # Docker konteyner
├── docker-compose.yml        # 1-buyruq bilan serverda ko'tarish
├── .env.example              # To'liq izohlangan konfiguratsiya
└── requirements.txt          # Kerakli kutubxonalar
```

---

## 🚀 Serverda Ishga Tushirish (Linux / Ubuntu VPS)

### 1-Usul: Docker Compose orqali (Tavsiya etiladi - Eng osoni)

1. Serverda Docker va Docker Compose o'rnatilganiga ishonch hosil qiling:
   ```bash
   sudo apt update && sudo apt install -y docker.io docker-compose
   ```
2. Loyihani serverga yuklang va papkaga kiring:
   ```bash
   cd my-project
   cp .env.example .env
   nano .env
   ```
   *(.env fayliga BOT_TOKEN, ADMIN_IDS va DATABASE_URL ni yozing, saqlash uchun `Ctrl+O`, chiqish uchun `Ctrl+X`)*

3. Botni ishga tushiring:
   ```bash
   docker-compose up -d --build
   ```
4. Loglarni ko'rish:
   ```bash
   docker-compose logs -f
   ```

---

### 2-Usul: To'g'ridan-to'g'ri Python orqali (Systemd yoki PM2)

1. Tizim paketlarini o'rnatish:
   ```bash
   sudo apt update
   sudo apt install -y python3 python3-pip python3-venv ffmpeg
   ```
2. Virtual muhit yaratish va kutubxonalarni o'rnatish:
   ```bash
   python3 -m venv venv
   source venv/bin/activate
   pip install --upgrade pip
   pip install -r requirements.txt
   ```
3. `.env` faylini to'ldirish:
   ```bash
   cp .env.example .env
   nano .env
   ```
4. Botni tekshirish:
   ```bash
   python3 bot.py
   ```

---

## 🔑 YouTube "Sign In" va Bloklanishlarni 100% Hal Qilish

Agar serveringizda `Musiqani yuklab bo'lmadi` yoki `Sign in` xatosi chiqsa:
1. Kompyuteringizdagi Chrome brauzeriga **"Get cookies.txt LOCALLY"** kengaytmasini o'rnating.
2. `youtube.com` ga kiring va kengaytma orqali `cookies.txt` faylini yuklab oling.
3. Ushbu `cookies.txt` faylini serverdagi bot papkasiga tashlang.
4. `.env` faylida quyidagi qatorni yoqing:
   ```env
   COOKIES_FILE=cookies.txt
   ```
5. Botni qayta ishga tushiring. Shundan so'ng hech qachon cheklovga tushmaysiz!

---

## 🍪 Cookie fayli (YouTube + Instagram) va ovozli qidiruv

1. Qo'shimcha (asosiy emas!) YouTube va Instagram akkauntlariga brauzerning inkognito oynasida kiring.
2. «Get cookies.txt LOCALLY» kengaytmasi bilan youtube.com va instagram.com cookie'larini **Export** qiling
   (Netscape formatida), ikkalasini bitta `cookies.txt` fayliga birlashtiring, inkognito oynani yoping.
3. Serverda loyiha papkasidagi `cookies.txt` ga qo'ying (u GitHub ga yuklanmaydi, docker-compose uni ulaydi).
4. `.env` da: `COOKIES_FILE=/app/cookies.txt`
5. Ovozli qidiruv: `WHISPER_ENABLED=true`, `WHISPER_MODEL=base` (~400 MB RAM). Aniqroq natija uchun `small` (~1 GB).
   Model birinchi ishga tushishda `data/whisper` ga bir marta yuklanadi.

Tekshirish:
```bash
docker exec navo_fast_bot deno --version
docker exec navo_fast_bot yt-dlp --cookies /app/cookies.txt -F "https://www.youtube.com/watch?v=jV-ECJJf19w"
docker exec navo_fast_bot python -m gallery_dl -j --cookies /app/cookies.txt "https://www.instagram.com/p/<POST_KOD>/" | head -40
```

---

## 👑 Admin Buyruqlari

- `/stat` yoki `/admin` — Foydalanuvchilar va yuklashlar statistikasini ko'rish.
- `/broadcast <xabar>` — Barcha foydalanuvchilarga xabar tarqatish.
