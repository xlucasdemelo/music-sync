FROM python:3.12-slim

WORKDIR /app
COPY pyproject.toml README.md LICENSE ./
COPY music_sync ./music_sync
RUN pip install --no-cache-dir . && rm -rf build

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
