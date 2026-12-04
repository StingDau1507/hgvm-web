# Kế hoạch: hệ YouTube độc lập trên máy Ubuntu 192.168.88.178

Ngày lập: 04/12/2026. Máy đích: vỏ Xpen240 cũ (i5-8500 + UHD 630, 16 GB RAM, SSD ~128 GB, HDD 16 TB).
Nguyên tắc người dùng: "Phần youtube này tách biệt hoàn toàn. Chỉ sử dụng dữ liệu từ xpen240, local."
Bàn giao: phiên Claude Code mới chạy TRÊN máy .178, không làm trên máy vuminh-home.

## 1. Kiến trúc đích
| Thành phần | Chọn |
|---|---|
| Hệ điều hành | Ubuntu Server 24.04, cài trên SSD |
| Ổ dữ liệu | HDD 16 TB ext4 gắn `/srv/yt` (thư mục Video, Am-Nhac, Karaoke, Phim-Bo) |
| Ứng dụng | `hgvm-yt` (Docker): Starlette + uvicorn, React 19/esbuild, SQLite WAL + FTS5 `yt.db` để trên SSD |
| Bộ tải | runner yt-dlp (systemd trên host) dùng 2 đường mạng FPT .211 + Viettel .213, chặn bot thì nghỉ 30 phút (mang logic YtBotWall sang) |
| Phát | phát trực tiếp file mp4/webm trên HDD; chuyển mã qua Intel QSV/VAAPI (UHD 630) khi cần; "Phát tạm" dùng cache trên SSD |
| Đăng nhập | (a) dùng token HGVM chung: gọi `phim…/api/me` để xác minh (khuyên dùng) hoặc (b) tài khoản riêng |
| Truy cập | LAN + NetBird (hgvm-gate); site Caddy riêng (hỏi trước khi sửa Caddyfile) |
| App | app điện thoại/TV: tab YouTube trỏ địa chỉ máy mới qua cấu hình; về sau làm app riêng (xem youtube-split-plan) |
| Sao lưu | mỗi đêm sao lưu `yt.db` + video không tải lại được về Xpen240 `.hgvm-backup/yt` (cần người dùng duyệt quyền ghi) |

## 2. Giai đoạn
- **GĐ0 – Phần cứng/OS (người dùng):** thay nguồn yếu, cài Ubuntu 24.04 + openssh-server, IP tĩnh .178, thêm SSH key,
  tạo kết nối SSH trong app Claude. Kiểm tra SMART của HDD 16 TB.
- **GĐ1 – Nền (≈1 ngày):** mount HDD `/srv/yt`, Docker, `/dev/dri` (QSV), `vainfo`, yt-dlp + ffmpeg, cron sao lưu.
  Cài gói hệ thống phải hỏi người dùng trước.
- **GĐ2 – Tách mã (≈2 ngày):** lấy từ repo HGVM Movie: `app/youtube*.py`, `yt_play.py`, `yt_series.py`, `yt_trash.py`,
  `yt_move.py`, phần YouTube trong `catalog.py`, các trang web `viewer.jsx`/`/youtube`, runner YtFetcher/YtSeries/YtTrash/YtMove.
  Bỏ phụ thuộc thư viện phim; chuyển sang đọc/ghi `/srv/yt`. Viết lại test (pytest) cho phần đã tách.
- **GĐ3 – Chuyển dữ liệu (≈1–2 ngày):** rsync CHỈ ĐỌC từ Xpen240 `Media/{Video,Am-Nhac,Karaoke,Phim-Bo}` (~2,4 TB) sang `/srv/yt`;
  xuất 10 bảng `yt_*` + ~8.611 title YouTube + tiến độ xem từ `hgvm.db` sang `yt.db` (đổi đường dẫn). Đối chiếu số lượng/kích thước.
- **GĐ4 – Chạy song song (≈2 ngày):** máy mới chạy thật, web cũ vẫn giữ; thử phát mỗi loại (Video/Nhạc/Karaoke/Phim bộ),
  thử tải qua 2 đường, thử app điện thoại/TV trỏ sang.
- **GĐ5 – Chuyển hẳn (≈1 ngày):** web phim tắt tab YouTube (hoặc chuyển hướng), runner cũ ngừng YtFetcher;
  quyết định số phận bản 2,4 TB trên Xpen240 (giữ làm bản sao lưu / dọn – phải người dùng duyệt).

Tổng ≈ 7–10 ngày.

## 3. Quy tắc an toàn (mang sang phiên mới)
- Trả lời tiếng Việt, ghi rõ lệnh chạy ở đâu.
- Không ghi/xoá trên `/mnt/xpen240`, `/mnt/xpen250` (chỉ đọc để rsync), không đụng router MikroTik.
- Hỏi trước khi: dùng sudo/cài gói, sửa Caddyfile, mở port, khởi động lại dịch vụ đang chạy trên vuminh-home.
- Không đọc `data/yt-cookies.txt` (cookie Premium); chỉ chép file khi cần, không in nội dung. Không in API key.
- Không tạo phiên/token trong DB thật của web phim.

## 4. Việc cần người dùng quyết
1. Đăng nhập: (a) dùng chung tài khoản HGVM hay (b) tài khoản riêng.
2. Tên miền/địa chỉ cho hệ mới.
3. Đường mạng cho máy mới (FPT/Viettel/VNPT) – cấu hình định tuyến trên router do người dùng làm.
4. Bản 2,4 TB cũ trên Xpen240 sau khi chuyển: giữ hay dọn.
