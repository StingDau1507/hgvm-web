# HGVM Phim trên TV – hướng dẫn cho cả nhà

Ứng dụng xem phim HGVM cho Android TV / Google TV / máy chiếu Android. **Chỉ dùng được khi TV ở trong nhà
(cùng Wi-Fi/mạng nhà)**.

## 1. Cài lần đầu (mỗi TV làm 1 lần)

1. Trên TV mở **Cửa hàng Play** → tìm và cài **Downloader** (biểu tượng cam, của AFTVnews).
2. Bật quyền cài ứng dụng cho Downloader:
   **Cài đặt → Ứng dụng → Bảo mật & hạn chế → Nguồn không xác định → Downloader: Bật**
   (máy chiếu XGIMI: Cài đặt → Ứng dụng → Cài ứng dụng không rõ nguồn).
3. Mở Downloader, gõ địa chỉ: **`http://192.168.88.243:8092/apk`** → **Go** → chờ tải xong → **Cài đặt**.
4. Mở **HGVM Phim** (có trong mục Ứng dụng; có thể thêm vào hàng Ứng dụng yêu thích).

## 2. Đăng nhập TV bằng điện thoại

Màn hình TV hiện **mã QR** và **mã 8 ký tự**.

- Điện thoại (đang dùng Wi-Fi nhà) quét mã QR, **hoặc** mở `http://192.168.88.243:8092/tv` rồi nhập mã.
- Nhập **tên đăng nhập + mật khẩu HGVM của mình** → bấm **Cho phép TV này**.
- TV tự vào trang chủ sau vài giây. Mỗi người nên dùng tài khoản riêng để "Xem tiếp" và danh sách không lẫn nhau.
- Đổi người: TV → **Cài đặt → Đăng xuất TV này** → đăng nhập lại bằng tài khoản khác.

## 3. Dùng điều khiển

| Ở đâu | Phím | Tác dụng |
|---|---|---|
| Trang chủ | ◀ ▶ ▲ ▼, OK | chọn phim; thẻ "Xem tiếp" bấm OK là phát ngay |
| Trang phim | OK trên **Xem / Xem tiếp** | phát; phim bộ chọn Phần rồi chọn tập |
| Đang phát | OK | tạm dừng / phát tiếp |
| Đang phát | ◀ / ▶ | lùi / tới 10 giây |
| Đang phát | ▲ hoặc Menu | chọn **âm thanh** (Thuyết minh / tiếng gốc) và **phụ đề** |
| Đang phát | Back | thoát, vị trí đang xem được lưu |

- Phim tiếng nước ngoài tự bật phụ đề tiếng Việt (nếu có).
- Phim bộ tự chuyển sang tập kế tiếp.
- Tìm kiếm: gõ không dấu cũng được (vd. `thanh bai`). Bàn phím TV đang kiểu Telex nên gõ tên tiếng Anh
  có chữ r/s/f/x/j có thể bị thành dấu – gõ không dấu tên tiếng Việt cho dễ.

## 3b. Khám phá & Yêu cầu phim

- **Khám phá** (thanh trên cùng, hoặc hàng "Khám phá thêm" ở trang chủ): phim **chưa có** trong thư viện, thẻ ghi
  "Chưa có". Mặc định chỉ hiện phim **có nguồn** (yêu cầu là tự tải về, thường vài giờ); bỏ chọn để xem tất cả.
  Mở phim → **＋ Yêu cầu phim này**.
- **Yêu cầu phim**: gõ tên phim (chọn Phim lẻ / Phim bộ) → phim đã có hiện **Đã có – Xem**, chưa có thì bấm **Yêu cầu**.
  Bên dưới là **Yêu cầu của tôi** với trạng thái (Chờ duyệt / Đã duyệt, đang tìm / Đã có → **Xem ngay**).
- Tìm kiếm cũng hiện phim chưa có (thẻ "Chưa có") để yêu cầu luôn.

## 3c. Hồ sơ gia đình (Ai đang xem?) – từ bản 1.3.0

- Tài khoản có nhiều hồ sơ (Ba, Mẹ, Bé…) thì TV hỏi **"Ai đang xem?"** sau khi đăng nhập. Mỗi hồ sơ có Xem tiếp,
  Danh sách và Yêu cầu phim riêng.
- Hồ sơ có 🔒 cần mã PIN 4 số: bấm phím số trên điều khiển, hoặc chọn số trên màn hình rồi bấm OK.
- Hồ sơ **Trẻ em** chỉ thấy phim trong danh mục an toàn cho trẻ.
- Đổi hồ sơ: **Cài đặt → Đổi hồ sơ**. Thêm/sửa hồ sơ, đặt PIN: làm trên web (menu tài khoản → Quản lý hồ sơ).
- Mọi hồ sơ dùng chung giới hạn số thiết bị xem cùng lúc của tài khoản.

## 3d. Điều khiển TV bằng điện thoại – từ app TV 1.5.0 + app điện thoại 0.6.0

- **Phát trên TV**: mở phim trong app điện thoại → bấm **📺 Phát trên TV** → chọn TV. Với phim bộ, bấm biểu tượng 📺
  cạnh từng tập (hoặc nhấn giữ tập). TV phải **đang mở app HGVM Phim** và đăng nhập cùng tài khoản
  (TV đang tắt màn hình hay đang ở màn chờ thì không nhận lệnh – Android không cho mở app từ nền).
- **Điều khiển**: khi TV đang phát, trang chủ điện thoại có thanh đỏ "Đang phát trên …" – bấm vào để tạm dừng, tua ±10/±30 giây,
  kéo thanh thời gian, bật/tắt phụ đề, sang tập tiếp, dừng, chỉnh âm lượng TV. Tab **Tôi → Điều khiển TV** cũng mở được.
- **Ghép TV mới**: tab **Tôi → Ghép TV mới**, nhập mã đang hiện trên TV (dạng ABCD-1234). Không cần mật khẩu,
  nhưng điện thoại phải đang ở Wi-Fi nhà.

## 3e. App điện thoại 0.7.0 – thông báo, xem nổi, gỡ thiết bị

- **Thông báo**: lần đầu mở app sẽ hỏi "Cho phép gửi thông báo" – bấm **Cho phép**. Sau đó, kể cả khi app đóng, điện thoại
  tự hỏi máy chủ khoảng 30 phút một lần và báo khi phim bộ trong Danh sách có tập mới hoặc phim bạn yêu cầu đã có.
  Bấm vào thông báo là mở đúng trang phim. Ở ngoài nhà, app tự mở đường hầm vài giây để hỏi rồi đóng lại.
- **Xem nổi (hình trong hình)**: đang xem mà bấm nút Home, phim thu nhỏ thành cửa sổ nổi; vuốt cửa sổ xuống đáy để tắt.
- **Mất điện thoại / TV**: người quản trị vào **Quản trị → Người dùng → (tên) → Thống kê → Đang đăng nhập**, bấm **Gỡ**
  cạnh thiết bị đó (📱 điện thoại, 📺 TV, 🌐 trình duyệt). Thiết bị bị gỡ phải đăng nhập lại.

## 4. Cập nhật

Khi có bản mới, mở app sẽ hiện hộp **"Có bản mới …"** → bấm **Cập nhật**.
Nếu đã bấm "Để sau": trên trang chủ có nút **⬆ Cập nhật x.y.z** (góc trên, cạnh Cài đặt), hoặc vào
**Cài đặt → Ứng dụng & cập nhật → Kiểm tra cập nhật** (ở đây cũng xem được phiên bản đang dùng).

- **Lần đầu** Android sẽ mở danh sách "Cài ứng dụng không rõ nguồn": kéo xuống **HGVM Phim** → bật **Cho phép**
  → bấm **Back** → bấm **Cập nhật** lần nữa.
- Màn hình Android hỏi "Bạn có muốn cài đặt bản cập nhật…": dùng phím ▶ chọn **CÀI ĐẶT** (không phải HỦY) → OK.
- Cài xong app tự đóng – mở lại là dùng bản mới. Không cần đăng nhập lại.

## 5. Gặp lỗi

- **Không kết nối được máy chủ**: kiểm tra TV đang ở mạng nhà; báo người quản trị (máy chủ có thể đang tắt).
- **Tiếng lệch hình** (hay gặp khi dùng loa Bluetooth): Cài đặt → Bù trễ tiếng → +20 ms mỗi lần tới khi khớp.
  Giá trị lưu riêng cho loa TV / Bluetooth / HDMI.
- **Phim không phát / dừng giữa chừng**: Back rồi phát lại; vẫn lỗi thì chụp màn hình gửi người quản trị.

---

## Ghi chú cho người quản trị

- Dịch vụ: container **hgvm-tv** (`tvsvc/run.sh`, cổng 8092, chỉ LAN, tự chạy lại khi khởi động máy).
  Dùng chung DB/tài khoản với web HGVM.
- **TV ở mạng IoT riêng** (Wi-Fi `HGVM-IoT`, 192.168.40.0/24): router chỉ cho IoT vào `192.168.88.243:8092`
  (cùng DNS + Internet), không vào được .242/.151 hay cổng khác. `tvsvc/run.sh` cộng thêm 192.168.40.0/24 vào
  `HGVM_LAN_CIDRS` **chỉ cho hgvm-tv** (biến `HGVM_TV_EXTRA_LAN` để đổi), để TV ghép được và phát gốc không bị hạ
  1080p. Quyền quản trị (`/tv/stats`) vẫn chỉ mạng chính. Đổi dải IoT → sửa biến đó rồi chạy lại `tvsvc/run.sh`.
  Thêm dịch vụ mới cho TV → nhờ bên mạng mở thêm luật.
- Phát hành bản mới: sửa code trong `android-tv/`, tăng `versionCode`/`versionName` trong `app/build.gradle.kts`, chạy
  `NOTES="mô tả" ./build.sh` (Ubuntu host, thư mục android-tv). APK + app.json vào `data/tv-app/`, TV tự thấy bản mới.
- **Khoá ký APK** (`android-tv/keystore/`, bản gốc ở `~/.cache/hgvm-android/`): **sao lưu ra chỗ khác** (USB/NAS
  khác ổ). Mất khoá = các TV phải gỡ app cài lại (mất đăng nhập).
- Cài/thử qua adb: `./tv.sh install|start|shot|key …` (TV phải bật Gỡ lỗi USB/ADB mạng).
- TV đã đăng nhập = dòng trong bảng `sessions` có `user_agent` bắt đầu bằng "HGVM TV · …" (hạn 180 ngày, tự gia hạn).
  Thu hồi một TV bị mất: xoá dòng đó (hoặc bấm Đăng xuất trên TV). Phiên đang phát: `http://192.168.88.243:8092/tv/stats`
  (chỉ từ mạng quản trị).
- Xem qua Internet chưa bật: cần thêm site HTTPS trong Caddy (hỏi trước khi làm).

## 3f. App Windows (HGVM Phim cho máy tính) – bản thử 0.1.0 (28/11/2026)

- Tải trong mạng nhà: http://192.168.88.243:8092/pc.exe (lưu thành `HGVM-Phim.exe`, ~35 MB, không cần quyền quản trị).
- Lần đầu chạy: Windows SmartScreen có thể báo "đã bảo vệ máy tính" (file chưa ký) → **Thông tin thêm → Vẫn chạy**.
  App tự chép vào `%LOCALAPPDATA%\HGVM\app\`, tạo lối tắt **HGVM Phim** (Start + Desktop) và **HGVM Phim - Cài đặt**.
- Cách chạy: một .exe Go (mã: `tunnel/cmd/hgvm-pc`) mở proxy `http://localhost:18093` + cửa sổ Edge chế độ app
  (hồ sơ riêng `%LOCALAPPDATA%\HGVM\browser`). Ở nhà đi thẳng Caddy 192.168.88.243:443 (phim.hgvm.io.vn);
  ở ngoài tự nối đường hầm NetBird nhúng (không cài VPN/driver). Đổi mạng tự chuyển trong ≤ 30 giây. Đóng cửa sổ = thoát.
- Đăng nhập tài khoản xem phim: ở nhà cấp ngay; từ Internet hiện mã 6 số, quản trị duyệt qua Telegram/Quản trị.
  Phiên lưu mã hoá DPAPI (chỉ đúng tài khoản Windows đó đọc được). Quản trị → Thống kê thành viên hiện 💻 "HGVM Windows · <tên máy>", gỡ được.
- Trang Cài đặt (lối tắt "HGVM Phim - Cài đặt" hoặc http://localhost:18093/__hgvm/settings trong app): kết nối đang dùng,
  "Luôn đi đường hầm" (để thử 4G khi đang ở nhà), cập nhật, đăng xuất máy này. Nhật ký: `%LOCALAPPDATA%\HGVM\hgvm-pc.log`.
- Phát hành bản mới (Ubuntu host): `VERSION=0.1.1 NOTES="..." ./tunnel/build-pc.sh` → app thấy bản mới trong trang Cài đặt.
- Đã thử trên Linux (cùng mã): đường nhà + đường hầm (P2P, nối 2 giây), mở phim remux, tải segment mã hoá, chặn mở link trực tiếp.
  Chưa thử trên Windows thật.
