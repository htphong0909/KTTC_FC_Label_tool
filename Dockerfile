FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    IMAGEIO_FFMPEG_EXE=/usr/bin/ffmpeg

RUN apt-get update && apt-get install -y --no-install-recommends \
    ffmpeg \
    curl \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

RUN pip install --upgrade pip && \
    pip install "Flask>=2.2.0" "opencv-python-headless==4.11.0.86" "Pillow==11.1.0" "gunicorn>=22.0.0"

COPY tools ./tools

RUN mkdir -p /app/VIDEO /app/KET_QUA /app/outputs/cut_clips /app/outputs/playback_proxies

EXPOSE 5055

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD curl -sf http://127.0.0.1:5055/api/health || exit 1

CMD ["gunicorn", "-w", "1", "--threads", "16", "-b", "0.0.0.0:5055", "--timeout", "300", "tools.video_labeler.wsgi:app"]
