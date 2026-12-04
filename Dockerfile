# HGVM Movie – ubuntu 24.04 + ffmpeg (NVENC/VAAPI/QSV) + Python (Starlette/uvicorn)

# ---- build frontend ----
FROM node:22-bookworm-slim AS web
WORKDIR /web
COPY web/package.json web/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY web/ ./
RUN npm run build

# ---- runtime ----
FROM ubuntu:24.04
ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 \
    PATH=/opt/venv/bin:$PATH \
    LIBVA_DRIVER_NAME=iHD \
    NVIDIA_DRIVER_CAPABILITIES=compute,video,utility
RUN apt-get update && apt-get install -y --no-install-recommends \
        ffmpeg intel-media-va-driver-non-free libmfx-gen1.2 libvpl2 vainfo \
        python3 python3-venv ca-certificates tini tzdata fonts-dejavu-core \
    && rm -rf /var/lib/apt/lists/*
COPY requirements.txt /tmp/requirements.txt
RUN python3 -m venv /opt/venv && pip install --no-cache-dir -r /tmp/requirements.txt && rm /tmp/requirements.txt
WORKDIR /app
COPY app/ ./app/
COPY tools/ ./tools/
COPY --from=web /web/dist ./web/dist
# node: JS runtime cho yt-dlp (giải chữ ký YouTube khi phát tạm)
COPY --from=web /usr/local/bin/node /usr/local/bin/node
ENV HGVM_DATA_DIR=/data HGVM_WEB_DIR=/app/web/dist
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD python3 -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=4).status==200 else 1)"
ENTRYPOINT ["/usr/bin/tini", "--"]
# 1 worker: phiên xem (ffmpeg, khoá AES) nằm trong bộ nhớ tiến trình
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1", "--no-server-header", "--timeout-graceful-shutdown", "10"]
