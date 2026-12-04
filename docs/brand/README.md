# Icon HGVM (29/11/2026)
- icon.svg: icon vuông bo (web, Windows, app cũ); fg.svg + bgl.svg: icon thích ứng Android (nền + nút play, vùng an toàn 61%); banner.svg: banner Android TV 640x360.
- Xuất PNG (host Ubuntu, container tạm, font Noto từ máy):
  docker run --rm -u "$(id -u):$(id -g)" -e HOME=/tmp -v "$PWD":/w -v /usr/share/fonts/truetype/noto:/fonts:ro -w /w node:22-bookworm-slim \
    sh -c 'npm i --silent @resvg/resvg-js@2.6.2 && node render.mjs "[[\"icon.svg\",\"icon-512.png\",512]]"'
- Nơi dùng: android-tv & android-phone res/mipmap-{xxhdpi,xxxhdpi,anydpi-v26}, android-tv res/drawable-xhdpi/banner.png,
  web/public/icon{.svg,-192.png,-512.png}, tunnel/cmd/hgvm-pc/icon.ico (convert w16..w256.png).
