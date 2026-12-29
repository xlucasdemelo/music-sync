FROM python:3.12-slim
LABEL org.opencontainers.image.source=https://github.com/xlucasdemelo/music-sync

RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY pyproject.toml README.md LICENSE ./
COPY music_sync ./music_sync
# deno: yt-dlp needs it for YouTube
RUN pip install --no-cache-dir . deno && rm -rf build

COPY docker/entrypoint.sh /entrypoint.sh
ENV PYTHONUNBUFFERED=1 \
    MUSIC_SYNC_DATA=/data \
    MUSIC_SYNC_LIBRARY=/music \
    MUSIC_SYNC_LISTEN=0.0.0.0
VOLUME /data
EXPOSE 8765
HEALTHCHECK --interval=1m --start-period=20s --timeout=5s \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8765/', timeout=4)"]
ENTRYPOINT ["sh", "/entrypoint.sh"]
CMD ["web", "--no-browser"]
