#!/bin/sh
# Chạy server mẫu GĐ0 trong container riêng hgvm-tvproto (cổng 8091 trong LAN). Không đụng container hgvm-movie.
cd "$(dirname "$0")"
docker rm -f hgvm-tvproto >/dev/null 2>&1
exec docker run -d --name hgvm-tvproto --env-file .env.proto -e PROTO_CACHE=/cache \
  -e HGVM_DATA_DIR=/cache/data -e HGVM_VAAPI_DEVICE=/dev/dri/renderD128 -e NVIDIA_DRIVER_CAPABILITIES=compute,video,utility \
  -u 1000:1000 --group-add 44 --group-add 993 --gpus all --device /dev/dri:/dev/dri \
  --mount type=bind,source=/mnt/xpen240,target=/media/xpen240,readonly,bind-propagation=rslave \
  -v "$PWD":/proto:ro -v "$PWD/.cache":/cache -p 8091:8091 \
  hgvm-movie:latest uvicorn server:app --app-dir /proto --host 0.0.0.0 --port 8091 --no-server-header
