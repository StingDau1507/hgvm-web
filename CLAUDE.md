# HGVM Movie – bàn giao cho Claude Code trên máy Ubuntu (vuminh-home)

Trả lời người dùng bằng **tiếng Việt**. Mỗi lệnh ghi rõ chạy ở đâu (Ubuntu host / trong container).
Kế hoạch tổng thể: https://claude.ai/artifact/QuvqGLzYAF12wyVu43cGjK

## Mục tiêu
Website xem phim gia đình kiểu Netflix, đọc thư viện trên 2 NAS Xpen, xem được trong LAN và qua Internet
(home.vuminh.online, Caddy), giấu đường dẫn thật, chống IDM bắt link. Sau này làm app Android TV dùng chung API.

## Thư viện thật (CHỈ ĐỌC – tuyệt đối không ghi/đổi tên/xoá file trên NAS)
- /mnt/xpen240/Movies/{Chieu-Rap,Hoat-Hinh,Tai-Lieu,Tong-Hop}/[part-NN/]<Ten EN (Nam) {tmdb-ID}>/
- /mnt/xpen240/TV_Shows, /mnt/xpen250/TV_Shows/{Korea,China,TVB,US_UK,Vietnam,Japan,ThaiLan,Animation,Docu,Reality,Other}/...
- File phim lẻ: `[Tên Việt] {1080p} {WEB-DL}.mkv`; tập: `[Tên Việt] - S01E05 - {1080p} {WEB-DL}.mkv` (hoặc `- E05 -`)
- Cạnh video: phụ đề .vtt/.srt cùng tên, poster.jpg, backdrop.jpg, info.json. Mã offline: `{tmdb-vn-xxxxx}`, `{tmdb-local-xxxxx}`.
- Codec (mẫu 200 file): 63% H.264, 18% HEVC 8-bit, 17.5% HEVC 10-bit, 1.5% VP9. Âm thanh chủ yếu AAC.

## Phần cứng
i7-13700K, Intel UHD 770 (/dev/dri), RTX 3060 (NVENC). Ubuntu 24.04. Đang có Docker + container caddy (80/443),
thư mục /opt/docker-stack/HGVM (bản demo cũ "hgvm" – giữ chạy tới khi bản mới ổn rồi mới chuyển Caddy).

## Kiến trúc đã chốt (khác bản kế hoạch ban đầu)
- Backend: Python 3 + Starlette + uvicorn (app/). DB: SQLite WAL + FTS5 (data/hgvm.db). Không dùng Postgres/Redis.
- Frontend: React 19 bundle bằng esbuild (web/src -> web/dist, đã build sẵn).
- Stream: ffmpeg -> fMP4 HLS trong cache; mỗi segment mã hoá AES-GCM bằng khoá riêng của phiên (AAD = sid);
  player tự viết (web/src/player/engine.js) giải mã bằng WebCrypto + MediaSource. Segment chỉ lấy được bằng fetch
  có cookie + header X-Tok (HMAC, hạn 5 phút); chặn Sec-Fetch-Mode=navigate; chặn tải trước > HGVM_MAX_AHEAD giây.
- H.264 8-bit: remux (copy). HEVC: copy nếu trình duyệt báo hỗ trợ, không thì chuyển mã. Khác: chuyển mã H.264.
  Encoder tự dò: nvenc -> vaapi -> qsv -> libx264 (app/stream/encoders.py). HDR -> tone-map zscale.
- Cần HTTPS (WebCrypto) khi xem qua Internet; LAN không HTTPS thì phát không mã hoá.
- Admin chỉ mở từ LAN/Tailscale (HGVM_ADMIN_CIDRS). Cấu hình qua biến môi trường: xem app/config.py.

## Trạng thái
- pytest tests/test_api.py: 12/12 đạt (cần /tmp/hgvm-media: `python3 tools/make_test_library.py /tmp/hgvm-media`).
- node tests/e2e.mjs (Playwright + Chrome): 18/19 đạt. Còn lại: console Chrome ghi "Failed to load resource 404/409"
  – do server trả 404 {"end":true} khi hết segment và 409 khi epoch cũ sau tua. Sửa: trả 200/204 kèm trạng thái
  (vd. 204 + header X-End: 1) thay vì mã lỗi, cập nhật engine.js tương ứng, rồi chạy lại cả 2 bộ test.

## Việc cần làm tiếp (theo thứ tự)
1. Sửa lỗi console ở trên; chạy lại pytest + e2e (cần: ffmpeg, python3-starlette/uvicorn/cryptography/requests/pillow/pytest,
   node 22, `cd web && npm ci && npm run build`, Playwright + Chrome cho e2e – có thể bỏ e2e nếu máy không có Chrome).
2. Viết Dockerfile (ubuntu:24.04 + ffmpeg + intel-media-va-driver-non-free + python3; pip cài đúng phiên bản trong
   requirements.txt) và docker-compose.yml:
   - gpus: NVIDIA (deploy.resources.reservations.devices) + devices /dev/dri; NVIDIA_DRIVER_CAPABILITIES=compute,video,utility
   - volumes: /mnt/xpen240:/media/xpen240:ro, /mnt/xpen250:/media/xpen250:ro, ./data:/data
   - ports: 127.0.0.1:8090:8000 (cho webhook từ host); cùng network với container caddy hiện có
   - .env.example (HGVM_SECRET_KEY, TMDB_TOKEN, HGVM_LAN_CIDRS=192.168.88.0/24..., HGVM_TRUSTED_PROXIES gồm subnet docker của caddy)
3. Kiểm tra nvidia-container-toolkit (`docker run --rm --gpus all ubuntu nvidia-smi`); cài nếu thiếu (hỏi người dùng trước).
4. Chạy thử trên cổng riêng, quét đầy đủ thư viện thật, xem /admin: số phim, lỗi ffprobe, thư mục chưa gán danh mục,
   phim "Cần xác nhận". Sửa parser nếu tên thật lệch quy ước. Thử phát vài phim mỗi loại codec, xem encoder = nvenc.
5. Thêm site vào Caddyfile hiện có (hỏi trước khi sửa/khởi động lại caddy; sao lưu Caddyfile). Stream video qua Cloudflare
   proxy (đám mây cam) vi phạm điều khoản – cân nhắc subdomain DNS-only.
6. Hỏi người dùng có muốn script tải phim (auto_import.py --sync-only) gọi webhook /api/hooks/scan sau mỗi phim không.

## Quy tắc an toàn
- Không ghi vào /mnt/xpen240, /mnt/xpen250. Không đụng router MikroTik.
  Ngoại lệ (người dùng đồng ý 26/11/2026): dịch vụ host tools/import_runner.py (Cleaner) được CHUYỂN thư mục phim tải theo
  yêu cầu thành viên (fetch_jobs, không tồn đọng/nâng cấp, thư viện chưa có trước đó) vào <ổ>/.hgvm-trash rồi xoá hẳn sau
  trash_days ngày – xem app/library/cleanup.py. Claude không tự xoá gì trên NAS; thử nghiệm Cleaner chỉ dùng thư mục tạm.
  Mở rộng (người dùng đồng ý 27/11/2026): dọn cả THƯ VIỆN theo dung lượng ổ – app/library/libclean.py: ổ > 80% thì dọn tới 75%,
  chỉ phim có bản tương đương trên TV1K/TV1K1 (đọc thử từng file tải được; giữ tiếng Việt), không ai xem ≥ 180 ngày, không dọn
  phim bộ đang phát sóng; phim chỉ có ở LTTA (cloud thuê)/AIOStreams giữ vĩnh viễn. Không tự đổi các ngưỡng/điều kiện này.
  Bổ sung 27/11/2026: trước khi dọn, nếu Xpen kia sau khi nhận ≤ 70% thì CHUYỂN phim sang (rsync, đổi đường dẫn DB rồi mới xoá
  bản cũ) thay vì dọn; phim đã chuyển (titles.moved_from) dọn đầu tiên khi ổ nhận tới ngưỡng (chỉ cần có ở TV1K). Chọn ít phim nhất.
  Bổ sung 27/11/2026 (thứ tự dọn): phim đã chuyển sang → phim điểm TMDB < 5.5 (≥ 50 phiếu) hoặc dưới 720p (rộng < 1200 px)
  – KHÔNG cần điều kiện 180 ngày – → phim thường (≥ 180 ngày) → sau cùng phim hot (từng vào top nền tảng trong 1 năm) và bất hủ
  (TMDB ≥ 8.0, ≥ 1.000 phiếu), vẫn cần 180 ngày. Phim lẻ dưới 720p: tự tải bản ≥ 720p chắc chắn đúng phim, tiếng Việt không kém, thay bản cũ.
  MỌI việc chuyển/dọn chờ duyệt (nút Telegram hoặc trang Quản trị). Phim bị dọn giữ chờ 14 ngày (chuyển sang Xpen kia nếu còn chỗ,
  vẫn xem được), có người xem thì giữ, không ai xem mới xoá hẳn.
  Bổ sung 29/11/2026: phần YouTube (Video + Âm nhạc) – runner được GHI video đã duyệt vào /mnt/xpen240/Media/{Video,Am-Nhac,Karaoke}
  (Karaoke thêm 29/11/2026, người dùng đồng ý; đã chuyển 252+ thư mục karaoke từ Am-Nhac sang bằng đổi tên, không xoá)
  (chỉ thư mục này, chỉ video thành viên chọn và admin duyệt). Không đụng /mnt/xpen240/Music (web cũ).
  Bổ sung 30/11/2026: admin xoá video YouTube tải nhầm (app/yt_trash.py) -> runner (YtTrash) CHUYỂN thư mục
  Media/<Video|Am-Nhac|Karaoke>/<… {tmdb-yt-ID}> vào /mnt/xpen240/.hgvm-trash/yt-<id>-…, khôi phục được, xoá hẳn sau 7 ngày.
  Bổ sung 01/12/2026 (người dùng đồng ý): admin chọn "Chuyển sang mục…" (app/yt_move.py) -> runner (YtMove) ĐỔI TÊN thư mục
  Media/<Video|Am-Nhac|Karaoke>/<… {tmdb-yt-ID}> sang Media/<mục khác>/<cùng tên> (cùng ổ, không chép/xoá; đích có rồi thì báo lỗi).
  Bổ sung 01/12/2026 (người dùng yêu cầu): runner tải video FACEBOOK công khai như YouTube (thư mục {tmdb-fb-<số>}) và PHIM BỘ
  Media/Phim-Bo/<Tên (Năm) {tmdb-ser-<mã>}>/ (app/yt_series.py, runner YtSeries): gom video đã tải = ĐỔI TÊN file video (+phụ đề)
  vào thư mục bộ thành "[Tên] - S01E05 - …", phần còn lại cất <bộ>/.goc/<tên cũ>/ (không chép, không xoá, không ghi đè);
  thêm tập từ link YouTube/Facebook có nguồn thay thế (nguồn chính lỗi thì tải nguồn kia), ghi thẳng vào thư mục bộ.
  Bổ sung 30/11/2026 (người dùng yêu cầu): runner (SubWriter, app/subnas.py) được GHI phụ đề Việt đã xử lý cạnh video trong
  Movies/ và TV_Shows/: "<tên video>.vi.srt" (cộng đồng – SubDL/OpenSubtitles) và "<tên video>.vi.mt.srt" (dịch máy Gemini).
  Chỉ tạo file MỚI, không ghi đè file có sẵn; bỏ bản cũ = chuyển đúng file runner đã ghi vào <ổ>/.hgvm-trash/subs/, xoá hẳn sau 7 ngày.
- Hỏi trước khi: sửa Caddyfile, restart container đang chạy (caddy, hgvm cũ), cài gói hệ thống, mở port ra Internet.
- Xpen có nguồn yếu, ổ hay lỗi sau khi tắt/bật: nếu thư mục NAS trống/không đọc được thì dừng lại báo người dùng,
  không chạy quét đầy đủ (bộ quét đã có chốt chặn: gốc rỗng thì không đánh dấu file mất).
