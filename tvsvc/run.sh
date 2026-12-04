#!/bin/sh
# Chạy dịch vụ TV (container hgvm-tv, cổng 8092 trong mạng nhà) bằng image hgvm-movie – KHÔNG đụng container hgvm-movie.
# Dùng chung ./data (DB, cache ảnh/phụ đề) và NAS (chỉ đọc). Mạng host: gọi web qua 127.0.0.1:8090 (proxy tin cậy).
set -e
cd "$(dirname "$0")/.."
# TV nằm ở mạng IoT riêng (Wi-Fi HGVM-IoT, 192.168.40.0/24; router chỉ mở cổng 8092): coi là mạng nhà CHỈ cho dịch vụ TV
# (ghép TV, phát gốc không hạ chất lượng). Web hgvm-movie vẫn theo HGVM_LAN_CIDRS trong .env.
LAN=$(grep -E '^HGVM_LAN_CIDRS=' .env | cut -d= -f2-)
TV_LAN="${LAN:-192.168.88.0/24,127.0.0.0/8,::1/128},${HGVM_TV_EXTRA_LAN:-192.168.40.0/24}"
# Caddy (mạng docker 172.18.0.0/16) chuyển cổng gia nhập đường hầm /hgvm/enroll vào đây -> tin X-Forwarded-For của nó
TP=$(grep -E '^HGVM_TRUSTED_PROXIES=' .env | cut -d= -f2-)
TV_TP="${TP:-127.0.0.0/8,::1/128},172.18.0.0/16"
docker rm -f hgvm-tv >/dev/null 2>&1 || true
exec docker run -d --name hgvm-tv --restart unless-stopped --network host \
  --gpus all --device /dev/dri:/dev/dri --group-add 44 --group-add 993 -u 1000:1000 \
  --security-opt no-new-privileges:true --log-opt max-size=10m --log-opt max-file=3 \
  --env-file .env -e HGVM_LAN_CIDRS="$TV_LAN" -e HGVM_TRUSTED_PROXIES="$TV_TP" -e TZ=Asia/Ho_Chi_Minh -e NVIDIA_DRIVER_CAPABILITIES=compute,video,utility \
  -e HGVM_ROOTS=xpen240=/media/xpen240,xpen250=/media/xpen250 -e HGVM_HOST_ROOTS=xpen240=/mnt/xpen240,xpen250=/mnt/xpen250 \
  -e HGVM_VAAPI_DEVICE=/dev/dri/renderD128 -e HGVM_DATA_DIR=/data \
  -e HGVM_TV_MAIN=http://127.0.0.1:${HGVM_HOST_PORT:-8090} -e HGVM_TV_PUBLIC_URL=${HGVM_TV_PUBLIC_URL:-http://192.168.88.243:8092} \
  --mount type=bind,source=/mnt/xpen240,target=/media/xpen240,readonly,bind-propagation=rslave \
  --mount type=bind,source=/mnt/xpen250,target=/media/xpen250,readonly,bind-propagation=rslave \
  -v "$PWD/data:/data" -v "$PWD/tvsvc:/app/tvsvc:ro" \
  --health-cmd "python3 -c \"import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8092/healthz', timeout=4).status==200 else 1)\"" \
  hgvm-movie:latest uvicorn tvsvc.server:app --host 0.0.0.0 --port 8092 --workers 1 --no-server-header
