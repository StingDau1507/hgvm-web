# Kế hoạch app Android TV – HGVM Movie

> Trạng thái: **kế hoạch, chưa viết code**. Soạn ngày 24/11/2026 dựa trên mã hiện có:
> `app/auth.py`, `app/web.py`, `app/catalog.py`, `app/stream/api.py`, `app/stream/manager.py`, `web/src/player/engine.js`.
> Nguyên tắc: **web hiện tại không bị ảnh hưởng** – mọi thay đổi server là bổ sung (endpoint mới, cột mới, nhánh mới).

---

## 0. Tóm tắt quyết định

| Vấn đề | Chọn | Lý do ngắn |
|---|---|---|
| Đăng nhập trên TV | **Mã ghép thiết bị** (kiểu RFC 8628): TV hiện mã + QR, xác nhận trên điện thoại/web đã đăng nhập | Không phải gõ mật khẩu bằng remote; thu hồi được từng TV |
| Phiên của TV | Dùng lại bảng `sessions`, thêm `kind='tv'`; gửi bằng `Authorization: Bearer` | `_load_user` chỉ cần thêm 1 nhánh; trang "Thiết bị đăng nhập" sẵn có tự hiện TV |
| Phát video | **Thêm chế độ HLS chuẩn (VOD playlist, AES-128 theo phiên) cho thiết bị đã ghép** | ExoPlayer làm hết phần khó (tua, đệm, chọn track, phụ đề); app gọn và bền |
| Khung app | Kotlin + Jetpack Compose for TV + Media3 (ExoPlayer + HLS + OkHttp) | Chuẩn hiện tại của Google cho TV |
| Phân phối | APK cài tay (sideload) + tự kiểm tra bản mới qua API | Không lên Play Store |
| Âm thanh 5.1 | Tự động theo khả năng TV/soundbar, không chắc thì AAC stereo | Không bao giờ mất tiếng (mục 2.6) |
| Thiết bị đích | Google TV (Android 10+), mỗi TV 1 tài khoản, không 2FA khi ghép | Theo trả lời của người dùng 24/11/2026 |
| Tổng ước lượng | **~22–33 ngày công** chia 7 giai đoạn | Xem mục 5 |

---

## 1. Đăng nhập trên TV bằng mã ghép thiết bị

### 1.1 Luồng

```
TV (chưa đăng nhập)                Server                         Điện thoại / máy tính (đã đăng nhập web)
──────────────────                 ──────                         ─────────────────────────────────────────
POST /api/device/code  ─────────►  tạo device_code (bí mật, 32B)
  {name:"Mi Box phòng khách",      + user_code "K7PQ-4XMT" (8 ký tự,
   model, app_version}             bỏ ký tự dễ nhầm 0/O/1/I/L)
                       ◄─────────  {device_code, user_code,
                                    verify_url, expires_in:600, interval:5}
Hiện mã to + QR
(https://phim.vuminh.online/tv?code=K7PQ-4XMT)
                                                                  Mở /tv (quét QR hoặc gõ), nhập/thấy sẵn mã
                                                                  GET /api/device/lookup?code=…  → hiện "Mi Box
                                                                  phòng khách · Android TV 11 · IP 192.168.88.x
                                                                  (trong nhà)" + nút [Cho phép] [Từ chối]
                                   ◄────────────────────────────  POST /api/device/approve {user_code, allow:true}
POST /api/device/token  (mỗi 5s)
  {device_code}        ─────────►  pending → {status:"pending"}
                       ◄─────────  đã duyệt → {status:"ok", token, user}
Lưu token (Android Keystore),
vào trang chủ
```

### 1.2 Chi tiết bảo mật

- **Bảng mới `device_codes`**: `device_code_hash, user_code, name, model, app_version, ip, created_at, expires_at,
  approved_by, approved_at, denied, consumed`. Chỉ lưu hash của `device_code`. Mã hết hạn sau 10 phút, dùng 1 lần.
- **Giới hạn tần suất** (dùng `rate_limit` có sẵn): `device/code` 10 lần/giờ/IP; `device/token` theo `interval`
  (gọi nhanh hơn → `{status:"slow_down"}`); `device/lookup` + `approve` 20 lần/15 phút/người dùng để không dò mã.
- **User code 8 ký tự** từ bảng 28–30 ký tự ≈ 39 bit, sống 10 phút, có rate limit → không dò được.
- **Không bắt 2FA khi duyệt** (đã chốt): chỉ cần phiên web đang đăng nhập.
- **Màn xác nhận hiện IP + "trong nhà / Internet"** của TV để người dùng nhận ra yêu cầu lạ.
- **Mỗi TV một tài khoản; một tài khoản đăng nhập được nhiều TV/thiết bị** (đã chốt). Chưa làm màn "Ai đang xem?".
  Đổi tài khoản trên TV = Đăng xuất rồi ghép lại.
- **Lưu ý giới hạn xem đồng thời đang có sẵn**: `users.max_streams` (mặc định **2**, admin 5) đã được áp cho mọi phiên
  xem. Nếu 3 TV dùng chung 1 tài khoản cùng xem, TV thứ 3 sẽ làm đóng phiên cũ nhất (nếu phiên đó đứng yên > 20 s)
  hoặc nhận lỗi 429. Muốn chưa giới hạn thì tăng `max_streams` của tài khoản đó trong /admin; giới hạn thật sẽ làm sau
  (có thể tách giới hạn theo thiết bị: mỗi TV 1 luồng, tổng N luồng/tài khoản).

### 1.3 Cấp phiên/token cho thiết bị

- Dùng lại bảng `sessions`, **thêm cột** (migration bổ sung, không đổi cột cũ):
  `kind TEXT NOT NULL DEFAULT 'web'`, `device_name TEXT`, `device_id TEXT`.
- Token TV: `secrets.token_urlsafe(32)` có tiền tố `hgvmtv_` (dễ nhận diện khi lỡ lộ trong log), lưu `token_hash` như web.
- Hạn: **180 ngày, gia hạn trượt** – mỗi lần dùng (đã có cập nhật `last_seen_at` mỗi 5 phút) thì nếu còn < 150 ngày
  đẩy `expires_at` lên lại 180 ngày. TV bỏ không 6 tháng thì phải ghép lại.
- `web._load_user`: ngoài cookie `hgvm_s`, đọc thêm `Authorization: Bearer hgvmtv_…`. Cache 30 giây giữ nguyên.
- Thu hồi: trang "Thiết bị đăng nhập" (`/api/auth/sessions`) trả thêm `kind`, `device_name` → web hiện icon TV;
  xoá như phiên web. Đổi mật khẩu đã xoá mọi phiên khác → TV cũng bị đăng xuất (đúng ý).
- **Giới hạn quyền của token TV**: `require_role` từ chối `kind='tv'` (TV không bao giờ vào được API quản trị dù
  tài khoản là admin). `max_streams`, `max_remote_height`, `allowed_categories`, `is_kid` áp dụng y như web.
- CSRF: `route()` bắt header `X-HGVM: 1` cho request ghi – app luôn gửi header này (Bearer vốn không bị CSRF,
  nhưng giữ nguyên để không phải sửa decorator).
- Trong app: token lưu trong DataStore, mã hoá bằng khoá AES của **Android Keystore** (không dùng
  `androidx.security:security-crypto` vì đã ngừng phát triển). Gửi qua OkHttp interceptor cho cả API, ảnh `/img/…`
  (Coil dùng chung OkHttpClient) và video.

---

## 2. Phát video trên ExoPlayer / Media3

### 2.1 Giao thức web hiện tại (để đối chiếu)

- `POST /api/play` → `sid`, `epoch`, `key` (AES-256 base64), `token` (HMAC `seg`, 5 phút), `codecs`, danh sách audio/phụ đề.
- Segment: `GET /api/stream/{sid}/{epoch}/{init|n}` cần cookie + `X-Tok` + `X-Pos`; thân = `IV(12) ‖ AES-GCM(data, AAD=sid)`.
  Hết phim / chờ / epoch cũ / thử lại trả **204 + `X-State`** (end/wait/epoch/retry).
- Không có playlist cho client: client tự đếm `n`, tự biết hết bằng `X-Last`. Thời lượng segment chỉ biết **sau khi**
  ffmpeg tạo xong (`X-Dur`, `X-Start`).
- Tua ra ngoài vùng đã có → `POST /seek` → ffmpeg chạy lại từ vị trí mới (**epoch mới**), client xoá buffer, nạp init mới.
- Đổi audio/chất lượng/bản phim = gọi lại `/api/play` (phiên mới).
- `guard_fetch` chặn `Sec-Fetch-Mode: navigate` – app Android không gửi các header này nên tự qua; chỉ còn `X-Tok`.

### 2.2 Phương án A – DataSource tự giải mã AES-GCM trong app (giữ nguyên server)

Cách làm: viết lại `engine.js` bằng Kotlin. Một `DataSource` nối `init + s0 + s1 + …` thành **một luồng fMP4 liên tục**
(giải mã GCM từng segment, gặp `wait`/`retry` thì chặn chờ, gặp `end` thì trả EOF), đưa vào `ProgressiveMediaSource`
với `FragmentedMp4Extractor`. Tua: tự gọi `/seek`, rồi dựng lại MediaSource ở epoch mới.

| Ưu | Nhược |
|---|---|
| Không sửa server; cùng cơ chế bảo vệ với web | Luồng fMP4 không có `sidx` → ExoPlayer coi là **không tua được**; phải tự viết `SeekMap`/dựng lại player mỗi lần tua (giật, mất trạng thái track) |
| | Không biết trước độ dài segment → thanh tua, ước lượng đệm, `LoadControl` phải tự làm |
| | Phụ đề rời phải nạp tay rồi `prepare` lại; đổi audio = dựng lại hết |
| | Rất nhiều mã "ống nước" media tự viết, dễ vỡ khi nâng Media3; khó gỡ lỗi trên box yếu |
| | Mã hoá GCM toàn segment trong Java trên CPU ARM yếu: chấp nhận được nhưng tốn pin/CPU hơn đường giải mã có sẵn |

### 2.3 Phương án B – Thêm chế độ HLS chuẩn cho thiết bị đã ghép

Server có thêm một "mặt" HLS **VOD** cho phiên tạo bởi token TV:

```
#EXTM3U
#EXT-X-VERSION:7
#EXT-X-PLAYLIST-TYPE:VOD
#EXT-X-TARGETDURATION:7
#EXT-X-INDEPENDENT-SEGMENTS
#EXT-X-MAP:URI="init.mp4"
#EXT-X-KEY:METHOD=AES-128,URI="hgvm-key://s_abcd…",IV=0x00000000000000000000000000000000
#EXTINF:6.006,
seg/0.m4s
#EXT-X-KEY:METHOD=AES-128,URI="hgvm-key://s_abcd…",IV=0x00000000000000000000000000000001
#EXTINF:5.839,
seg/1.m4s
…
#EXT-X-ENDLIST
```

- **Biết trước toàn bộ mốc segment** ngay khi tạo phiên:
  - Chuyển mã: mốc đều `i × 4s` (ép keyframe tại đúng mốc bằng `-force_key_frames expr:gte(t,B+n_forced*4)`).
  - Remux (copy): mốc = keyframe thật của file → cần **chỉ mục keyframe** (đọc khối `Cues` của MKV / `stss` của MP4 –
    chỉ vài trăm KB, nhanh qua NAS; không có thì `ffprobe -show_packets` quét toàn file chạy nền). Lưu cache theo `file_id+mtime`.
    Trong lúc chưa có chỉ mục → phiên đó tạm chuyển mã.
- **Tua do server tự xử lý**: client xin `seg/k` nằm ngoài vùng ffmpeg đang tạo (xa hơn ~3 segment) → server chạy lại ffmpeg
  từ mốc `B_k` với `-start_number k` (epoch mới, nội bộ). Client không biết đến epoch. Nhờ `-copyts` + `frag_discont`
  (đã có) nên `tfdt` là thời gian tuyệt đối, khớp playlist.
- **Mã hoá**: AES-128-CBC từng segment bằng khoá 16 byte riêng của phiên, IV = số thứ tự segment. Media3 giải mã sẵn
  (`Aes128DataSource`). Khoá lấy qua URI riêng `hgvm-key://{sid}`; app chặn scheme này bằng `ResolvingDataSource`
  → gọi `GET /api/tv/stream/{sid}/key` kèm Bearer. Khoá không bao giờ là URL HTTP công khai.
  `init.mp4` không chứa hình/tiếng nên để không mã hoá (bớt rủi ro tương thích).
- **Phụ đề**: master playlist khai báo `EXT-X-MEDIA:TYPE=SUBTITLES` cho từng phụ đề (1 segment WebVTT dài cả phim).
  ExoPlayer chỉ tải phụ đề người dùng chọn. Phụ đề nhúng đang trích (`pending`) → server giữ request tối đa ~30 giây,
  quá thì 503 + `Retry-After` để ExoPlayer thử lại.
- **Chống tải trước** (`HGVM_MAX_AHEAD`): HLS không dùng được 204; server **giữ request** segment quá xa vị trí đang xem
  (vị trí lấy từ `ping`/header `X-Pos`) tối đa ~20 giây rồi trả, hoặc 503 + `Retry-After`. App đặt `LoadControl`
  đệm tối đa ~60 giây nên bình thường không chạm giới hạn.

| Ưu | Nhược |
|---|---|
| ExoPlayer lo hết: thanh tua chính xác, tua tức thì trong vùng đệm, đệm thích ứng, chọn phụ đề, giải mã AES sẵn | Phải làm thêm ở server: playlist VOD, ánh xạ segment↔epoch, chỉ mục keyframe cho remux |
| App mỏng (~1/3 mã player so với A), ít lỗi trên box rẻ | AES-128-CBC không có xác thực như GCM (không quan trọng: mục tiêu là chống tải link, không phải chống sửa dữ liệu) |
| Dùng lại cho client khác sau này (Chromecast, Infuse…) vì là HLS chuẩn | Rủi ro kỹ thuật: mốc cắt của ffmpeg khi copy phải khớp chỉ mục keyframe → cần thử ngay ở GĐ0 (dự phòng: `-f segment -segment_times`) |
| Vẫn giữ: khoá riêng từng phiên, không URL công khai, chỉ token TV thu hồi được mới tải được | |

### 2.4 Chọn **phương án B**

1. Khó khăn thật của streaming (tua, đệm, đổi track, mốc thời gian) nằm ở chỗ ExoPlayer làm tốt nhất; phương án A buộc
   ta tự viết lại đúng những phần đó, và đã thấy ở web là phần dễ lỗi nhất (xoá buffer, epoch, edit list…).
2. Mối đe doạ chính (IDM bắt link trên PC) **không tồn tại trên TV**; trên TV điều cần giữ là "không có URL tải
   trực tiếp, phải có token thiết bị". B giữ được điều đó.
3. Phần server thêm vào là **nhánh mới**, không chạm đường web: web vẫn dùng `/api/play` + GCM + `X-Tok` như cũ.
4. Chỉ mục keyframe + playlist VOD sau này cũng giúp web (thanh tua chính xác hơn, tua ít phải khởi động lại ffmpeg).

Loại bỏ thêm phương án C (bọc web hiện tại trong WebView): nhanh nhưng D-pad kém, HEVC qua MSE trong WebView không chắc,
box yếu giật – chỉ nên dùng làm bản tạm nếu cần gấp.

### 2.5 Khả năng thiết bị (caps) app gửi lên

Dò bằng `MediaCodecList` + `Display.HdrCapabilities`:
`{hevc, hevc10, maxh (720/1080/2160 theo màn), hdr10, dv, audio:{ac3, eac3, aac51, max_ch}, secure:true, client:"tv", app_version}`.
Server `decide()` dùng `hevc/hevc10/maxh` như web. `hdr10` cho phép **giữ HDR** khi remux thay vì tone-map
(chỉ áp dụng khi chuyển mã).

### 2.6 Âm thanh gốc 5.1 – tự động theo thiết bị thực tế

Trả lời câu hỏi "giữ âm thanh gốc mà thiết bị không có thì có phát được không": **có, nếu làm tự động như sau** –
server chỉ giữ âm gốc khi TV báo chắc chắn phát được; còn lại chuyển như hiện nay, nên không bao giờ mất tiếng.

1. **App dò khả năng mỗi lần bấm Phát** (không cache lâu, vì soundbar có thể cắm/rút):
   - `AudioCapabilities` của Media3 (+ `AudioManager.getDirectProfilesForAttributes` trên Android 13+) → TV/soundbar
     có nhận **passthrough** AC3 / E-AC3 qua HDMI/ARC không, tối đa mấy kênh.
   - `MediaCodecList` → TV có **bộ giải mã** AC3/E-AC3 riêng không (đa số Google TV có giấy phép Dolby, nhưng không phải tất cả).
2. **Server chọn theo bảng** (mở rộng `build_cmd`, nhánh web giữ nguyên AAC stereo):

   | Âm thanh gốc | TV báo được | Server gửi |
   |---|---|---|
   | AAC 2.0 | — | copy (như hiện nay) |
   | AC3 / E-AC3 5.1 | passthrough hoặc có decoder AC3/E-AC3 | **copy nguyên gốc** |
   | DTS / TrueHD / FLAC 5.1+ | có E-AC3 (passthrough/decoder) | chuyển **E-AC3 5.1** 640 kbps |
   | bất kỳ 5.1 | chỉ AAC, `max_ch ≥ 6` | AAC 5.1 384 kbps (ExoPlayer tự downmix nếu loa chỉ 2 kênh) |
   | còn lại / không chắc | — | **AAC stereo 192 kbps** (như hiện nay – an toàn tuyệt đối) |

3. **Lưới an toàn trong app**: nếu ExoPlayer báo lỗi audio decoder/AudioTrack khi bắt đầu phát → tự gọi lại
   `/api/tv/play` với `caps.audio = {}` (ép AAC stereo) tại cùng vị trí, ghi nhớ cho thiết bị đó. Cài đặt có công tắc
   "Âm thanh: Tự động / Luôn stereo".
4. Nếu đang xem mà đổi đầu ra (rút soundbar), Android phát sự kiện `ACTION_HDMI_AUDIO_PLUG` → app mở lại phiên với caps mới.

Ước lượng thêm ~1–1,5 ngày (server + app), xếp vào GĐ4.

---

## 3. Endpoint cần thêm / sửa (không phá web)

### 3.1 Ghép thiết bị & phiên

| Method | Đường dẫn | Quyền | Mô tả |
|---|---|---|---|
| POST | `/api/device/code` | public | `{name, model, app_version, device_id}` → `{device_code, user_code, verify_url, expires_in, interval}` |
| POST | `/api/device/token` | public | `{device_code}` → `{status: pending\|slow_down\|denied\|expired}` hoặc `{status:"ok", token, user}` (luôn 200) |
| GET | `/api/device/lookup?code=` | user (web) | Thông tin TV chờ duyệt để hiện màn xác nhận |
| POST | `/api/device/approve` | user (web) | `{user_code, allow}` (không cần 2FA) |
| — | trang web `/tv` | user | Màn "Kết nối TV" (nhập mã, hiện thông tin, Cho phép/Từ chối); route mới trong SPA |

**Sửa (bổ sung, tương thích ngược):**
- `app/web.py::_load_user` – đọc thêm `Authorization: Bearer`.
- `app/web.py::require_role` – từ chối phiên `kind='tv'`.
- `app/db.py` – migration: cột `kind, device_name, device_id` cho `sessions`; bảng `device_codes`; bảng `keyframes` (mục 2.3).
- `GET /api/auth/sessions` – thêm trường `kind`, `device_name` (web cũ bỏ qua trường lạ).
- `POST /api/auth/logout` – đã dùng `session_hash` nên chạy được với Bearer, không cần sửa.

### 3.2 Nội dung (dùng nguyên, không sửa)

`/api/home`, `/api/categories`, `/api/titles` (browse), `/api/search`, `/api/titles/{id}`, `/api/hot`, `/api/theatrical`,
`/api/watchlist` (+ toggle), `/api/history` (+ xoá), `/api/watched`, `/api/requests*`, `/img/{id}/{kind}/{w}`
– đều qua `require_user` nên Bearer dùng được ngay.

Lưu ý cho app: trường `link` trong `rows` của `/api/home` là đường dẫn web (`/browse?kind=movie&sort=added`,
`/hot`, `/chieu-rap`) – app tự ánh xạ sang màn tương ứng (parse query string), không cần đổi server.
Bổ sung **tuỳ chọn** về sau: `GET /api/titles/{id}/season/{n}` nếu bộ phim quá nhiều tập làm `/api/titles/{id}` nặng
(TVB vài trăm tập).

### 3.3 Phát video cho TV (nhánh mới)

| Method | Đường dẫn | Mô tả |
|---|---|---|
| POST | `/api/tv/play` | Như `/api/play` nhưng chỉ cho phiên `kind='tv'`; nhận thêm `audio_pref: "vi"\|"orig"` (thuyết minh hay tiếng gốc). Trả `{sid, master: "/api/tv/stream/{sid}/master.m3u8", duration, start, audio[], audio_idx, subs[], qualities[], files[], episode, next, mode, reason}` |
| GET | `/api/tv/stream/{sid}/master.m3u8` | Master: 1 biến thể video+audio + nhóm SUBTITLES |
| GET | `/api/tv/stream/{sid}/media.m3u8` | Playlist VOD đầy đủ (mục 2.3) |
| GET | `/api/tv/stream/{sid}/init.mp4` | Init segment của epoch hiện tại |
| GET | `/api/tv/stream/{sid}/seg/{k}.m4s` | Segment k, AES-128-CBC; tự khởi động lại ffmpeg nếu k ngoài vùng |
| GET | `/api/tv/stream/{sid}/key` | 16 byte khoá phiên; chỉ Bearer của đúng người, `Cache-Control: no-store` |
| GET | `/api/tv/stream/{sid}/subs/{idx}.m3u8` / `.vtt` | Playlist 1 segment + nội dung WebVTT (dùng lại `subs.get_vtt`) |
| POST | `/api/stream/{sid}/ping`, `/stop` | **Dùng nguyên** (lưu tiến độ, giữ phiên sống, đóng phiên) |
| GET | `/api/tv/app` | `{version_code, version_name, apk_url, sha256, notes}` để app tự cập nhật |

Không cần `/seek` cho TV (server tự xử lý khi segment xin nằm ngoài vùng). Đổi audio/chất lượng/bản phim:
gọi lại `/api/tv/play` với `start = vị trí hiện tại` (giống web), app `stop` phiên cũ.

**Thay đổi nội bộ server (không lộ ra web):**
- `manager.Session`: thêm `proto = "web" | "hls"`, `bounds: list[float]`, khoá 16 byte cho HLS, hàm `ensure_segment(k)`
  (quyết định chờ / khởi động lại ffmpeg ở mốc `B_k`), `seal_cbc(data, k)`.
- `build_cmd`: thêm `-start_number k`; với transcode dùng mốc ép keyframe tuyệt đối; với copy dùng `hls_time` theo
  chỉ mục keyframe (hoặc `-f segment -segment_times`).
- Hàm phân tích keyframe mới `app/library/keyframes.py` (MKV Cues / MP4 stss / ffprobe dự phòng) + cache.
- Tách phần chung của `play()` (chọn file, probe, chọn audio, quyết định plan, tạo phiên) thành hàm dùng chung để
  `/api/play` và `/api/tv/play` cùng gọi – hành vi `/api/play` giữ nguyên, có pytest bảo vệ.
- Admin "Phiên đang xem" hiện thêm cột "TV/Web".

**Kiểm thử thêm**: pytest cho ghép mã (hết hạn, từ chối, dùng lại mã, rate limit, admin bị chặn với token TV),
playlist VOD (tổng EXTINF ≈ duration), segment xa → epoch mới, giải mã CBC đúng, chạy lại 12 test cũ + e2e web
để chắc web không đổi.

---

## 4. Khung app

### 4.1 Công nghệ

- **Kotlin 2.x**, Gradle KTS, `minSdk 29` (Android 10 – Google TV đời đầu đều từ Android 10 trở lên), `targetSdk 35`.
  Google TV hầu hết có giải mã HEVC 10-bit + HDR10 phần cứng → phần lớn phim sẽ **remux, không tốn GPU server**.
- **Compose for TV**: `androidx.tv:tv-material` (Carousel, Card, NavigationDrawer, Tab) + Compose Foundation
  (`LazyRow/LazyColumn` có focus TV).
- **Media3**: `media3-exoplayer`, `media3-exoplayer-hls`, `media3-datasource-okhttp`, `media3-ui` (chỉ phần
  `PlayerView` surface; lớp điều khiển tự vẽ bằng Compose).
- Mạng: OkHttp + Retrofit + kotlinx.serialization. Ảnh: Coil 3 (chung OkHttpClient có Bearer).
- DI thủ công (1 `AppContainer`) – app nhỏ, khỏi Hilt. Trạng thái: ViewModel + StateFlow. Điều hướng: Navigation Compose.
- Leanback launcher: `LEANBACK_LAUNCHER` intent, banner 320×180, `android.software.leanback` required=false.

### 4.2 Cấu trúc module (1 module `app`, chia package)

```
data/      ApiService, AuthStore (Keystore+DataStore), Repository (home, detail, search…), models
player/    PlayerFactory (OkHttp DataSource + Bearer + hgvm-key://), CapsDetector, PlaybackSession
           (play/ping 10s/stop, đổi audio/phụ đề/chất lượng), LoadErrorPolicy (503 → thử lại)
ui/pair    PairScreen (mã to + QR, đếm ngược, tự làm mới mã)
ui/home    HomeScreen (hero carousel + các hàng ngang)
ui/detail  DetailScreen, EpisodesScreen
ui/search  SearchScreen
ui/browse  BrowseScreen (lưới theo danh mục / sắp xếp)
ui/player  PlayerScreen + overlay điều khiển, bảng chọn track, đếm ngược tập tiếp
ui/settings SettingsScreen
```

### 4.3 Màn hình

1. **Ghép nối** – mã `K7PQ-4XMT` cỡ lớn, QR, dòng "Mở phim.vuminh.online/tv trên điện thoại", đếm ngược; hết hạn tự xin mã mới.
2. ~~Ai đang xem?~~ – bỏ (mỗi TV một tài khoản). Tên tài khoản hiện ở menu trái + nút Đăng xuất trong Cài đặt.
3. **Trang chủ** – thanh menu trái thu gọn (Trang chủ, Tìm kiếm, Phim lẻ, Phim bộ, Danh mục, Danh sách của tôi, Cài đặt).
   Hero carousel từ `hero`; các hàng từ `rows`: **Xem tiếp** (thẻ ngang có thanh tiến độ, `wide:true`),
   Danh sách của tôi, Đang hot, Phim lẻ mới thêm, Phim bộ mới cập nhật, từng danh mục. Nhãn `badge`, `quality`.
   Khi focus một thẻ, nền đổi sang backdrop của phim đó (debounce 300 ms để không tải ảnh dồn dập).
4. **Chi tiết** – backdrop + logo/tên, năm · thời lượng · rating · độ tuổi · thể loại, tóm tắt, diễn viên.
   Nút: **Phát / Xem tiếp (còn 34 phút)**, Chọn tập (phim bộ), Thêm vào danh sách, Bản phim (khi >1 file),
   Đánh dấu đã xem. Hàng "Phim tương tự".
5. **Tập phim bộ** – cột trái các Phần (Tab dọc), phải danh sách tập (ảnh still, tên, thời lượng, thanh tiến độ, nhãn
   "Mới"); focus mặc định vào `up_next`. Bộ nhiều tập: nhảy nhanh theo nhóm 1–50, 51–100…
6. **Tìm kiếm** – ô nhập + bàn phím ảo của hệ thống; gõ không dấu vẫn ra (server đã `fold`). Gợi ý theo từng ký tự
   (debounce 400 ms). Tìm bằng giọng nói qua `RecognizerIntent` nếu remote có mic. Không có kết quả → nút "Yêu cầu phim"
   (`/api/requests/search` + `POST /api/requests`).
7. **Tiếp tục xem / Lịch sử** – hàng "Xem tiếp" ở trang chủ + màn Lịch sử (`/api/history`) có xoá từng mục.
8. **Player** – xem mục 4.4.
9. **Cài đặt** – Ưu tiên âm thanh: *Thuyết minh/Lồng tiếng Việt* hay *Tiếng gốc + phụ đề Việt*; cỡ/nền phụ đề;
   chất lượng mặc định (Tự động/1080p/720p); tự phát tập tiếp; địa chỉ máy chủ (mặc định `https://phim.vuminh.online`);
   danh sách hồ sơ, đăng xuất; phiên bản + kiểm tra cập nhật.

### 4.4 Player & phụ đề Việt / thuyết minh

- Mở phim: `POST /api/tv/play {caps, audio_pref, start}` → `MediaItem` từ `master.m3u8`; `start` từ tiến độ đã lưu
  (hỏi "Xem tiếp từ 34:12 / Xem từ đầu" nếu tiến độ > 2 phút).
- **Âm thanh**: danh sách `audio[]` từ server (nhãn như "Tiếng Việt · Thuyết minh", "Tiếng Anh (6.0)"). Server đã ưu tiên
  track `vie`; với `audio_pref:"orig"` thì ưu tiên track gốc. Đổi track = phiên mới tại vị trí hiện tại (~1–2 s chờ).
- **Phụ đề**: track SUBTITLES trong HLS; mặc định chọn phụ đề `vi` khi âm thanh không phải tiếng Việt, tắt khi đang nghe
  thuyết minh. Kiểu chữ qua `CaptionStyleCompat` (cỡ S/M/L, viền đen, nền mờ).
- **Ping 10 s** (`pos`, `paused`) để lưu tiến độ và gia hạn phiên; `stop` khi thoát (kể cả `onStop` của Activity).
- **Tập tiếp**: còn ~30 s (hoặc tới mốc credits nếu sau này có) hiện thẻ "Tập tiếp theo · 10 s"; OK = phát ngay.
- **Lỗi**: 429 (vượt số thiết bị) / 503 (server chuyển mã quá tải) / 404 (NAS tắt) → hiện thông báo tiếng Việt từ `error`.

### 4.5 Điều khiển D-pad

| Phím | Ngoài player | Trong player |
|---|---|---|
| Lên/Xuống | chuyển hàng | hiện thanh điều khiển; Lên khi đang hiện → bảng Âm thanh/Phụ đề/Chất lượng |
| Trái/Phải | chuyển thẻ trong hàng | tua −10/+10 s (giữ lâu tăng dần 30 s, 60 s); hiện ảnh xem trước nếu sau này có |
| OK / Center | mở | Phát/Tạm dừng |
| Back | quay lại (giữ focus thẻ cũ) | ẩn điều khiển → lần nữa thoát player (lưu tiến độ) |
| Media Play/Pause, FF/REW, Next | — | đúng chức năng; Next = tập tiếp |
| Menu | tuỳ chọn thẻ (thêm danh sách, đánh dấu đã xem) | bảng track |

Quy tắc focus: mỗi màn có focus ban đầu rõ ràng (Phát / thẻ đầu "Xem tiếp" / tập `up_next`); quay lại màn trước khôi
phục đúng thẻ (lưu `FocusRequester` theo key hàng + id); thẻ focus phóng 1.1× + viền; không bẫy focus ở cuối hàng.

---

## 5. Giai đoạn triển khai & ước lượng

Ước lượng theo ngày công làm cùng Claude Code (đã gồm test), chưa gồm thời gian chờ người dùng thử trên TV.

| GĐ | Nội dung | Ước lượng | Xong khi |
|---|---|---|---|
| **0. Thử nghiệm kỹ thuật** | Mẫu server: playlist VOD cho 1 phim chuyển mã + 1 phim remux có chỉ mục keyframe, AES-128; app Media3 tối thiểu phát + tua ngẫu nhiên 20 lần trên **TV thật** | 2–3 | Tua mượt, không lệch tiếng/hình, mốc segment remux khớp playlist |
| **1. Ghép thiết bị (server + web)** | Bảng/migration, 4 endpoint `device/*`, Bearer trong `_load_user`, chặn admin, trang web `/tv`, pytest | 2–3 | Ghép được bằng curl; web cũ qua đủ test |
| **2. HLS cho TV (server)** | `/api/tv/play`, master/media/init/seg/key/subs, epoch tự động, chỉ mục keyframe + cache + job nền, chống tải trước, admin hiện TV, pytest | 4–6 | ffplay/VLC phát được playlist (với khoá); 12 test cũ + e2e web vẫn đạt |
| **3. Khung app + ghép nối + duyệt** | Dự án Gradle, theme, AuthStore, Pair, Home, Detail, Episodes, ảnh | 4–6 | Duyệt toàn bộ thư viện bằng remote |
| **4. Player** | PlayerScreen, caps, track âm thanh/phụ đề, âm thanh 5.1 tự động (2.6), tiến độ/ping/stop, tập tiếp, xử lý lỗi, D-pad | 5–6,5 | Xem trọn 1 tập phim bộ, tự sang tập sau, tiến độ đồng bộ với web |
| **5. Tìm kiếm, danh mục, danh sách, cài đặt** | Search (+giọng nói), Browse, Watchlist, History, Yêu cầu phim, Settings | 3–4 | Đủ tính năng ngang web cho người xem |
| **6. Hoàn thiện & phát hành** | Tối ưu box yếu (ảnh nhỏ, Baseline Profile), ký APK, `/api/tv/app` + tự cập nhật, hướng dẫn cài (Downloader/ADB) | 2–4 | Cài được trên mọi TV trong nhà, tự lên bản mới |
| | **Tổng** | **22–33** | |

Có thể chạy song song: GĐ1 (server) với phần UI duyệt của GĐ3 (dùng đăng nhập tạm bằng cookie copy từ web khi dev).

### Môi trường build
- Đề xuất build trong **container Docker** (image có JDK 17 + Android SDK command-line tools) trên máy Ubuntu để khỏi cài
  gói hệ thống; cài APK vào TV qua `adb connect <ip-tv>:5555` (bật Gỡ lỗi mạng trên TV). Emulator Android TV cần KVM
  – chỉ để thử nhanh, kiểm chứng cuối phải trên TV thật.
- Mã app đặt ở thư mục riêng `android/` trong repo này.

---

## 6. Rủi ro & câu hỏi cần người dùng trả lời

**Rủi ro**
1. Mốc cắt segment khi remux không khớp chỉ mục keyframe → giật/lặp hình khi tua. Giảm thiểu: GĐ0 thử trước; dự phòng
   `-f segment -segment_times`; cuối cùng là chuyển mã cho TV.
2. File cũ không có Cues (AVI, MKV hỏng) → quét toàn file qua NAS chậm. Giảm thiểu: chạy nền, chưa có thì chuyển mã.
3. Box rẻ báo hỗ trợ HEVC 10-bit nhưng giật → thêm công tắc "Luôn chuyển mã H.264" trong Cài đặt (gửi `caps.hevc=false`).
4. NVENC bản tiêu dùng giới hạn số phiên đồng thời → đã có `HGVM_MAX_TRANSCODES`; TV ưu tiên remux nên ít tốn GPU hơn web.
5. Stream qua Cloudflare proxy vi phạm điều khoản → `phim.vuminh.online` để DNS-only (như đã ghi trong CLAUDE.md).

**Đã chốt với người dùng (24/11/2026)**
1. TV trong nhà: đa số **Google TV** (cài app từ CH Play) → `minSdk 29`, ưu tiên remux HEVC/HDR.
2. **Mỗi TV một tài khoản**, một tài khoản dùng được trên nhiều thiết bị; giới hạn xem đồng thời làm sau
   (hiện `max_streams` mặc định 2 vẫn đang áp dụng – xem mục 1.3).
3. **Không bắt 2FA** khi duyệt ghép TV.
4. **Cài APK bằng tay**, không đưa lên Play Store (vấn đề bản quyền).
5. Âm thanh gốc 5.1: **tự động theo thiết bị thực tế**, không phát được thì chuyển AAC stereo (mục 2.6).

**Cài APK trên Google TV (ghi chú cho GĐ6)**
- Bật Chế độ nhà phát triển: Cài đặt → Hệ thống → Giới thiệu → bấm 7 lần vào "Bản dựng hệ điều hành Android TV".
- Cách 1: cài app **Downloader** (có trên CH Play) → cho phép "Cài ứng dụng không rõ nguồn gốc" → mở
  `https://phim.vuminh.online/tv/app.apk`.
- Cách 2: Cài đặt → Hệ thống → Tuỳ chọn nhà phát triển → Gỡ lỗi mạng → từ máy Ubuntu `adb connect <ip-tv>:5555` + `adb install`.
- Play Protect có thể cảnh báo "ứng dụng không xác định" lần đầu → chọn "Vẫn cài đặt". Bản sau tự cập nhật trong app
  (cần quyền `REQUEST_INSTALL_PACKAGES`, người dùng bấm xác nhận 1 lần mỗi bản).
- Ký mọi bản bằng **cùng một khoá** (giữ file keystore cẩn thận, mất là phải gỡ app cài lại).

## 7. Kết quả GĐ0 (24/11/2026)

Chi tiết: [proto/tv-hls/README.md](../proto/tv-hls/README.md). Phía server **đã đạt**:
- Chỉ mục keyframe đọc từ Cues của MKV mất 0,02–0,2 s/file, khớp 100% với ffprobe quét toàn file; MP4 dùng ffprobe ~9 s (GĐ2: đọc `stss`, cache DB).
- Mốc segment remux khớp tuyệt đối với keyframe ở mọi lần tua (H.264, HEVC 8/10-bit, GOP đều/không đều); chuyển mã NVENC khớp lưới 4 s.
- Thay đổi so với mục 2.3: **không dùng muxer `hls`** (nó cắt theo lưới tính từ điểm bắt đầu nên lệch giữa các lần khởi động lại).
  ffmpeg xuất 1 file fMP4 liên tục (`frag_keyframe+delay_moov`), server tự ghép fragment theo mốc. Init giống hệt nhau giữa các epoch.
- Tua (đo ở server): remux 130–420 ms; chuyển mã ~3 s (phải mã hoá đủ 4 s) → GĐ2 cân nhắc segment 2 s cho chuyển mã.
- Còn lại: chạy app thử nghiệm (Media3 1.5.1) trên Google TV thật – tua mượt? lệch tiếng/hình? khoá `hgvm-key://` hoạt động?

**Lần chạy TV đầu (XGIMI XK03H – máy chiếu Google TV, Android 10/API 29, màn 1080p60, HDR10/HLG):**
- Khoá AES-128 qua `hgvm-key://` + Bearer **hoạt động**; giải mã phần cứng `OMX.MS.AVC/HEVC` (HEVC Main10 + HDR10 có, AV1/VP9 có).
- Shin (H.264, AAC gốc) và Đêm Tối (HEVC 8-bit, AAC gốc) **phát + tua được**, không lỗi; khung đầu 1,7–4,3 s.
- RoboCop / Thánh Bài (audio phải mã hoá lại AAC) báo `Top bit not zero: -1008/-2038`: bộ mã hoá AAC có độ trễ đầu → `tfdt`
  audio của fragment đầu **âm**, Media3 đọc `tfdt` v1 là số không dấu nên từ chối. **Đã sửa:** ffmpeg `-output_ts_offset 10`
  (mọi epoch dời cùng +10 s, server trừ lại khi tính mốc). → **Bắt buộc mang vào GĐ2.**
- Chuyển mã, tua lùi: server khởi động lại ffmpeg luân phiên 363↔368 (request cũ đang chờ bị thay epoch rồi tự khởi động lại về chỗ
  của nó). **Đã sửa:** request không còn là request mới nhất thì trả 503, không khởi động lại.
- Passthrough báo khác nhau giữa 2 lần mở app (lần 1 AC3/EAC3/DTS = có, lần 2 = không) → phải dò lại `AudioCapabilities` mỗi lần phát
  (và nghe sự kiện thay đổi) chứ không cache theo thiết bị. DTS decoder chỉ báo 1 kênh → không tin `max_ch` của decoder DTS.
- Chưa có số liệu "Tự kiểm tra" (app bản 0.1 chỉ gửi khi đủ 35 lần tua). Bản 0.2 gửi cả kết quả dở dang.

**Lần chạy TV thứ hai (sau 2 bản sửa, app 0.3 cài/chạy từ xa bằng adb – `proto/tv-hls/tv.sh`):** mỗi phim 35 lần tua
(20 ngẫu nhiên, 8×+10 s, 4×−30 s, 3×+5 phút), "đạt" = sẵn sàng và phát tiếp ≥ 2,5 s trong 4 s.

| Phim | Chế độ | Khung đầu | Tua ngẫu nhiên (trung vị/max) | ±10–30 s | Lỗi | Rebuffer/rơi khung |
|---|---|---|---|---|---|---|
| RoboCop (HEVC 10-bit, GOP 10 s, AAC mã hoá lại) | remux | 3,8 s | 1,4 / 3,4 s | 0,2–2,1 s | 0/35 | 0 / 0 |
| Thánh Bài 1 (MPEG-2) | chuyển mã NVENC | 4,9 s | 3,8 / 4,3 s | 0,6–1,0 s | 0/35 | 0 / 0 |
| Shin (H.264, GOP 4 s) | remux | 2,7 s | 1,4 / 2,3 s | 0,7–2,5 s | 0/35 | 0 / 0 |

Kết luận GĐ0: phương án B (HLS VOD + AES-128 + segment theo keyframe) **chạy được trên Media3 thật**, tua không lỗi,
không rebuffer, không rơi khung. Tua trên TV chậm hơn đo ở server ~1 s (giải mã từ keyframe tới điểm tua; GOP 10 s của RoboCop
làm max 3,4 s). Chuyển mã ~4 s/lần tua → GĐ2 thử segment 2 s. Lệch tiếng/hình: chỉ đánh giá được bằng mắt (không đo tự động).

**Lệch tiếng/hình ("có lúc bị lệch") – đã tìm nguyên nhân:**
- Luồng server **không lệch** (`proto/tv-hls/av_check.py`): audio liên tục giữa segment (hở/chồng ≤ 1 ms), cùng segment lấy từ
  2 epoch khác nhau lệch ≤ 1 ms (remux) / ≤ 19 ms (chuyển mã – lưới khung AAC theo điểm bắt đầu), dưới ngưỡng cảm nhận (~45 ms).
- Máy chiếu phát tiếng qua **loa Bluetooth A2DP**: HAL báo trễ 220–319 ms, đo thật ~378 ms; mỗi lần tua/dừng A2DP suspend→start lại,
  `AudioTrack.getTimestamp` báo "device stall" / "retrograde timestamp" vài giây → Media3 lấy đồng hồ tiếng sai tạm thời.
- **Mang vào app chính thức (GĐ4):** cài đặt "Bù trễ tiếng" (−500…+1000 ms) **lưu theo loại loa** (Bluetooth / HDMI / ARC / loa trong),
  làm bằng `ForwardingAudioSink` trừ offset vào `getCurrentPositionUs` (đã thử ở app 0.4: ▲/▼ khi ẩn thanh điều khiển);
  cân nhắc nâng Media3 lên bản mới hơn (xử lý timestamp A2DP tốt hơn) và thử lại.
- Xem bình thường bằng app 0.4 (không bù, 0 ms) qua loa Bluetooth: người dùng thấy **khớp**. Lệch chỉ xuất hiện thoáng qua lúc
  "Tự kiểm tra" tua dồn dập (A2DP khởi động lại liên tục) → không chặn GĐ1. Vẫn giữ mục "Bù trễ tiếng" (mặc định 0) cho loa khác.

**Kết luận GĐ0: ĐẠT** – tua mượt (0/105 lỗi trên TV), mốc segment remux khớp keyframe, không lệch tiếng/hình do luồng.
Bắt buộc mang sang GĐ2: `-output_ts_offset`, request cũ không khởi động lại ffmpeg, đọc keyframe từ Cues; GĐ4: dò lại khả năng
audio mỗi lần phát, bù trễ tiếng theo loại loa.

## 8. Bản thử nghiệm cho gia đình (24/11/2026)

- **Server `tvsvc/`** (container `hgvm-tv`, cổng 8092, LAN): ghép TV bằng mã/QR + điện thoại, proxy API web có giới hạn,
  HLS fMP4 + AES-128 (remux theo keyframe, chuyển mã NVENC khi cần), nhiều luồng âm thanh, phụ đề VTT, lưu tiến độ,
  phát hành APK (`/tv/app`, `/tv/apk`, `/apk`). Kiểm thử: `tvsvc/test_tv.py`.
- **App `android-tv/`** (Compose for TV + Media3): Trang chủ, Phim lẻ/Phim bộ theo danh mục, Tìm kiếm, Danh sách của tôi,
  Trang phim (phần/tập, tương tự), Trình phát (âm thanh/phụ đề, ±10 s, tập kế tiếp, bù trễ tiếng), Cài đặt, tự cập nhật.
- Đã thử trên XGIMI XK03H: ghép TV, duyệt, phát, đổi âm thanh/phụ đề, tự cập nhật 1.0.4 → 1.0.5 qua PackageInstaller.
  Bản hiện tại: 1.1.0 (11) – thêm Khám phá + Yêu cầu phim; – có nút Cập nhật ở trang chủ và Cài đặt → Kiểm tra cập nhật.
- Hướng dẫn cài cho gia đình: `docs/tv-app-huong-dan.md`.
- Còn lại: dùng qua Internet (Caddy + HTTPS, cần hỏi), đo thực tế nhiều TV cùng lúc, góp ý từ gia đình.
