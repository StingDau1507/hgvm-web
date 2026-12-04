# GĐ0 – Thử nghiệm HLS VOD + AES-128 cho app Android TV

Mã **thử nghiệm**, không phải production. Không dùng/không sửa `app/`, `web/`, container `hgvm-movie`.
Kế hoạch tổng: [docs/android-tv-plan.md](../../docs/android-tv-plan.md).

## Thành phần

| File | Vai trò |
|---|---|
| `keyframes.py` | Chỉ mục keyframe: đọc khối **Cues** của MKV (0,02–0,2 s/file qua NAS), dự phòng `ffprobe` quét gói (MP4: ~9 s/file) |
| `mp4box.py` | Đọc hộp MP4: tách init, `tfdt`, `trun` (cto), `elst` → thời điểm trình chiếu của fragment |
| `server.py` | Server mẫu (Starlette, cổng 8091): playlist VOD, init, segment AES-128, khoá, tự khởi động lại ffmpeg khi tua xa |
| `samples.json` | 6 phim mẫu trên NAS (chỉ đọc) |
| `test_client.py` | Client HLS bằng Python: tua ngẫu nhiên, giải mã, kiểm tra mốc + giải mã được |
| `run.sh` | Chạy server trong container `hgvm-tvproto` (image hgvm-movie, GPU, NAS chỉ đọc) |
| `av_check.py` | Kiểm tra đồng bộ tiếng/hình của luồng: audio liên tục giữa segment, mốc audio giống nhau giữa các epoch |
| `tv.sh` | adb tới TV (trong container): `install`, `auto <mẫu> [mode]` mở Tự kiểm tra từ xa, `shell …` |
| `build-apk.sh` | Build APK trong container JDK; SDK/Gradle ở `~/.cache/hgvm-android` |
| `android/` | App thử nghiệm (Kotlin, Media3 1.5.1, Views): danh sách mẫu, Phát / Chuyển mã / Tự kiểm tra |

Token: `.env.proto` (tự sinh, chmod 600, không commit). Cache phiên + báo cáo của app: `.cache/`.

## Cách server cắt segment (kết quả chính của GĐ0)

1. Mốc segment biết trước:
   - remux: tham lam trên danh sách keyframe – segment mới bắt đầu ở keyframe đầu tiên ≥ mốc trước + 6 s;
   - chuyển mã: đều 4 s, ép keyframe `-force_key_frames expr:gte(t,n_forced*4)`. **Lưu ý:** `t` trong biểu thức tính từ
     điểm `-ss`, KHÔNG phải mốc tuyệt đối của `-copyts` (thử `gte(t,B+n_forced*4)` thì NVENC không ép được keyframe nào).
2. ffmpeg xuất **một file fMP4 liên tục** mỗi epoch: `-f mp4 -movflags +frag_keyframe+empty_moov+default_base_moof+frag_discont+delay_moov`
   - `delay_moov` là bắt buộc: thiếu nó `tfdt` bị đưa về 0 (muxer `segment` cũng bị như vậy);
   - mỗi GOP = 1 fragment (moof+mdat); init (ftyp+moov) **giống hệt nhau** giữa các lần khởi động lại (đã kiểm cả remux và NVENC).
3. Thời điểm fragment = `tfdt + cto(mẫu đầu) − elst.media_time` (HEVC có B-frame: `tfdt` là dts, lệch ~0,12 s so với pts).
4. Segment k = các fragment có thời điểm trong `[B_k − ε, B_k+1 − ε)`; ε = 0,05 s (remux), 0,25 s (chuyển mã).
5. Tua: client xin segment xa hơn 3 segment so với đoạn đang tạo → kill ffmpeg, chạy lại từ `B_k`.
   - remux: `-ss B_k + 0,14 -noaccurate_seek` (ffmpeg tự trừ ~0,13 s khi có B-frame; rơi vào keyframe trước cũng vô hại
     vì fragment thừa bị bỏ, rơi sau mới hỏng);
   - chuyển mã: `-ss B_k` (tua chính xác).
6. Không phụ thuộc quy tắc cắt của muxer `hls`/`segment` (muxer hls cắt theo lưới tính từ điểm bắt đầu → lệch giữa các epoch).

## Kết quả kiểm thử bằng `test_client.py` (máy chủ, 24/11/2026)

| Mẫu | Chế độ | Keyframe | Tua: trung vị / tối đa | Lỗi mốc/giải mã | init khác nhau |
|---|---|---|---|---|---|
| Shin (H.264, GOP 4 s) | remux | Cues 0,02 s | 129 / 150 ms | 0 | 0 |
| Triệu Hồi (H.264, GOP không đều) | remux | Cues 0,03 s | 300 / 421 ms | 0 | 0 |
| RoboCop (HEVC 10-bit, GOP 10 s) | remux | Cues 0,03 s | 239 / 259 ms | 0 | 0 |
| Đêm Tối… (HEVC 8-bit, 2 audio) | remux | Cues 0,15 s | 229 / 319 ms | 0 | 0 |
| Beauty… (MP4) | remux | ffprobe 9 s | 128 / 136 ms | 0 | 0 |
| Thánh Bài 1 (MPEG-2) | chuyển mã NVENC | đều 4 s | 3082 / 3132 ms | 0 | 0 |
| Triệu Hồi | chuyển mã NVENC | đều 4 s | 2988 / 3236 ms | 0 | 0 |

(Độ trễ đo tại server, chưa gồm mạng/giải mã trên TV.)

Sau 2 bản sửa từ lần chạy TV đầu (`-output_ts_offset 10` cho tfdt audio âm; request cũ không được khởi động lại ffmpeg),
chạy lại `test_client.py` 8 lần tua: robocop 129/256 ms, winner (NVENC) 3129/3429 ms, shin 253/489 ms, longdays 135/284 ms – đều ĐẠT.
Kết quả trên TV: xem mục 7 của kế hoạch.

## Chạy

```bash
./run.sh                                   # server mẫu ở :8091
. ./.env.proto && export PROTO_TOKEN && python3 -I test_client.py robocop auto 10
./build-apk.sh                             # -> .cache/hgvm-tvproto.apk, tải trên TV: http://192.168.88.243:8091/apk
curl -s -H "Authorization: Bearer $PROTO_TOKEN" localhost:8091/tv/stats | python3 -m json.tool   # báo cáo app gửi về
docker rm -f hgvm-tvproto                  # dừng
```
