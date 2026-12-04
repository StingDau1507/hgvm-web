#!/bin/sh
# Build + phát hành app Windows (chạy trên Ubuntu host): VERSION=0.1.1 NOTES="..." ./tunnel/build-pc.sh
# -> data/tv-app/hgvm-pc.exe + pc.json; tải ở http://192.168.88.243:8092/pc.exe, app tự thấy bản mới qua /pc/app.
set -e
cd "$(dirname "$0")"
: "${VERSION:?đặt VERSION=x.y.z}"
docker run --rm -v "$PWD:/src" -w /src -v "$HOME/.cache/hgvm-go/gopath:/go" -v "$HOME/.cache/hgvm-go/gocache:/root/.cache/go-build" \
  -e GOFLAGS=-buildvcs=false -e CGO_ENABLED=0 -e GOOS=windows -e GOARCH=amd64 golang:1.26-bookworm \
  sh -c "go build -trimpath -ldflags '-s -w -H windowsgui -X main.Version=$VERSION' -o bin/HGVM-Phim.exe ./cmd/hgvm-pc && chown $(id -u):$(id -g) bin/HGVM-Phim.exe"
cp bin/HGVM-Phim.exe ../data/tv-app/hgvm-pc.exe
python3 - "$VERSION" "${NOTES:-}" <<'EOF'
import json, sys
json.dump({"version": sys.argv[1], "version_name": sys.argv[1], "notes": sys.argv[2]},
          open("../data/tv-app/pc.json", "w"), ensure_ascii=False)
EOF
curl -s http://127.0.0.1:8092/pc/app; echo
