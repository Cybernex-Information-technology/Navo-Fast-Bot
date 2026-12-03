FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

# Tizim paketlari: FFmpeg (audio/video konvertatsiya) va Node.js (yt-dlp YouTube JS runtime)
RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg curl nodejs \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Kutubxonalarni o'rnatish
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Loyiha kodlarini nusxalash
COPY core/ ./core/
COPY services/ ./services/
COPY scripts/ ./scripts/
COPY bot.py .

# Deno: yt-dlp YouTube JS runtime (asosiy). Node.js zaxira sifatida qoladi.
COPY --from=denoland/deno:bin /deno /usr/local/bin/deno

# Ma'lumotlar va vaqtinchalik papkalar
RUN mkdir -p /app/data /app/temp

CMD ["python", "bot.py"]
