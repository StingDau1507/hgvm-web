#!/usr/bin/env python3
"""Sinh thư viện phim giả lập theo đúng quy ước trên NAS (chỉ dùng để test).

Cấu trúc giống thật:
  <root>/xpen240/Movies/<Danh-muc>/[part-NN/]<Ten EN (Nam) {tmdb-ID}>/[Ten Viet] {1080p} {WEB-DL}.mkv
  <root>/xpen240|xpen250/TV_Shows/<Danh-muc>/[part-NN/]<Ten EN (Nam) {tmdb-ID}>/[Ten Viet] - S01E01 - {1080p} {WEB-DL}.mkv
"""
import json
import os
import subprocess
import sys

from PIL import Image, ImageDraw

ROOT = sys.argv[1] if len(sys.argv) > 1 else "/tmp/hgvm-media"
DUR = int(os.environ.get("TEST_DUR", "75"))


def ff(args):
    cmd = ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y"] + args
    subprocess.run(cmd, check=True)


def video(path, vcodec="h264", audio=("aac",), subs_embedded=False, dur=DUR, color="blue"):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    if os.path.exists(path):
        return
    inputs = ["-f", "lavfi", "-i", f"testsrc2=size=640x360:rate=24:duration={dur}",
              "-f", "lavfi", "-i", f"color=c={color}:size=640x360:rate=24:duration={dur}"]
    n_in = 2
    amaps = []
    for i, _ in enumerate(audio):
        inputs += ["-f", "lavfi", "-i", f"sine=frequency={440 + 220 * i}:sample_rate=48000:duration={dur}"]
        amaps.append(n_in)
        n_in += 1
    sub_in = None
    if subs_embedded:
        srt = path + ".tmp.srt"
        with open(srt, "w", encoding="utf-8") as f:
            for k in range(0, dur, 5):
                f.write(f"{k // 5 + 1}\n00:00:{k:02d},000 --> 00:00:{k + 4:02d},000\nPhụ đề nhúng giây {k}\n\n" if k < 60 else
                        f"{k // 5 + 1}\n00:01:{k - 60:02d},000 --> 00:01:{k - 56:02d},000\nPhụ đề nhúng giây {k}\n\n")
        inputs += ["-i", srt]
        sub_in = n_in
    args = list(inputs)
    args += ["-filter_complex", "[0:v][1:v]blend=all_mode=average[v]", "-map", "[v]"]
    for a in amaps:
        args += ["-map", f"{a}:a"]
    if sub_in is not None:
        args += ["-map", f"{sub_in}:s", "-c:s", "srt", "-metadata:s:s:0", "language=vie"]
    if vcodec == "h264":
        args += ["-c:v", "libx264", "-preset", "veryfast", "-g", "48", "-pix_fmt", "yuv420p", "-profile:v", "high"]
    elif vcodec == "hevc10":
        args += ["-c:v", "libx265", "-preset", "ultrafast", "-pix_fmt", "yuv420p10le", "-x265-params", "keyint=48:log-level=error", "-tag:v", "hvc1"]
    elif vcodec == "hevc":
        args += ["-c:v", "libx265", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-x265-params", "keyint=48:log-level=error", "-tag:v", "hvc1"]
    elif vcodec == "vp9":
        args += ["-c:v", "libvpx-vp9", "-deadline", "realtime", "-cpu-used", "8", "-g", "48", "-b:v", "500k"]
    langs = ["vie", "eng", "kor"]
    for i, ac in enumerate(audio):
        if ac == "aac":
            args += [f"-c:a:{i}", "aac", f"-b:a:{i}", "96k"]
        elif ac == "ac3":
            args += [f"-c:a:{i}", "ac3", f"-ac:a:{i}", "6", f"-b:a:{i}", "192k"]
        elif ac == "opus":
            args += [f"-c:a:{i}", "libopus", f"-b:a:{i}", "64k"]
        args += [f"-metadata:s:a:{i}", f"language={langs[i]}",
                 f"-metadata:s:a:{i}", f"title={'Thuyết minh' if langs[i] == 'vie' else langs[i].upper()}"]
    args += [path]
    ff(args)
    if subs_embedded:
        os.remove(path + ".tmp.srt")


def vtt(path, label):
    lines = ["WEBVTT", ""]
    for k in range(0, DUR, 6):
        s, e = k, k + 5
        lines += [f"00:{s // 60:02d}:{s % 60:02d}.000 --> 00:{e // 60:02d}:{e % 60:02d}.000", f"{label} – giây {k}", ""]
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))


def srt(path, label):
    out = []
    for i, k in enumerate(range(0, DUR, 6), 1):
        s, e = k, k + 5
        out += [str(i), f"00:{s // 60:02d}:{s % 60:02d},000 --> 00:{e // 60:02d}:{e % 60:02d},000", f"{label} srt {k}", ""]
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(out))


def image(path, text, size, color):
    img = Image.new("RGB", size, color)
    d = ImageDraw.Draw(img)
    d.rectangle([10, 10, size[0] - 10, size[1] - 10], outline=(255, 255, 255), width=4)
    d.text((30, size[1] // 2), text, fill=(255, 255, 255))
    img.save(path, quality=85)


def folder_assets(folder, title, info, color):
    os.makedirs(folder, exist_ok=True)
    image(os.path.join(folder, "poster.jpg"), title, (500, 750), color)
    image(os.path.join(folder, "backdrop.jpg"), title, (1280, 720), color)
    with open(os.path.join(folder, "info.json"), "w", encoding="utf-8") as f:
        json.dump(info, f, ensure_ascii=False, indent=4)


def main():
    m = os.path.join(ROOT, "xpen240", "Movies")
    # 1. Phim lẻ H.264 + AAC + phụ đề .vtt, nằm trong part-01
    d = os.path.join(m, "Chieu-Rap", "part-01", "Dune Part Two (2024) {tmdb-693134}")
    folder_assets(d, "Dune 2", {"tmdb_id": "693134", "media_type": "movie", "title_vi": "Dune: Hành Tinh Cát – Phần Hai",
                                "title_en": "Dune Part Two", "original_title": "Dune: Part Two", "year": "2024",
                                "runtime": 166, "genres": ["Khoa Học Viễn Tưởng", "Phiêu Lưu"], "rating": 8.2,
                                "overview": "Paul Atreides hợp lực cùng Chani và người Fremen.", "country": "US",
                                "director": "Denis Villeneuve", "cast": "Timothée Chalamet, Zendaya"}, (120, 80, 40))
    video(os.path.join(d, "[Dune Hành Tinh Cát – Phần Hai] {1080p} {WEB-DL}.mkv"), "h264", ("aac", "ac3"))
    vtt(os.path.join(d, "[Dune Hành Tinh Cát – Phần Hai] {1080p} {WEB-DL}.vtt"), "Dune VI")

    # 2. Phim lẻ HEVC 10-bit + AC3 (cần chuyển mã âm thanh) – không part
    d = os.path.join(m, "Hoat-Hinh", "Inside Out 2 (2024) {tmdb-1022789}")
    folder_assets(d, "Inside Out 2", {"tmdb_id": "1022789", "media_type": "movie", "title_vi": "Những Mảnh Ghép Cảm Xúc 2",
                                      "title_en": "Inside Out 2", "year": "2024", "genres": [{"id": 16, "name": "Animation"}, {"id": 10751, "name": "Phim Gia Đình"}],
                                      "rating": 7.6, "overview": "Teenager Riley's mind headquarters is undergoing a sudden demolition to make room for something entirely unexpected: new Emotions!",
                                      # đúng định dạng script tải phim thật: chuỗi JSON lồng trong JSON, có ảnh TMDB
                                      "director": json.dumps([{"name": "Kelsey Mann", "job": "Director", "profile": "/kelsey.jpg"}]),
                                      "cast": json.dumps([{"name": "Amy Poehler", "character": "Joy (voice)", "profile": "/amy.jpg"},
                                                          {"name": "Maya Hawke", "character": "Anxiety (voice)", "profile": None}])},
                  (200, 60, 120))
    video(os.path.join(d, "[Những Mảnh Ghép Cảm Xúc 2] {2160p} {WEB-DL}.mkv"), "hevc10", ("ac3",), color="red")
    srt(os.path.join(d, "[Những Mảnh Ghép Cảm Xúc 2] {2160p} {WEB-DL}.vi.srt"), "IO2")

    # 3. Phim lẻ VP9 + Opus (luôn phải chuyển mã)
    d = os.path.join(m, "Tai-Lieu", "Our Planet (2019) {tmdb-83880}")
    # không có tên Việt trong info.json -> app tự đặt (Ollama)
    folder_assets(d, "Our Planet", {"tmdb_id": "83880", "media_type": "movie",
                                    "title_en": "Our Planet", "year": "2019", "genres": ["Tài Liệu"]}, (30, 120, 60))
    video(os.path.join(d, "[Hành Tinh Của Chúng Ta] {1080p} {WEB-DL}.mkv"), "vp9", ("opus",), color="green")

    # 4. Phim Việt mã offline, chỉ có info.json, phụ đề nhúng
    d = os.path.join(m, "Tong-Hop", "part-02", "Bo Gia (2021) {tmdb-vn-ab12c}")
    folder_assets(d, "Bố Già", {"title_vi": "Bố Già", "title_en": "Bo Gia", "year": "2021", "genres": ["Gia Đình", "Hài"],
                                "overview": "Chuyện gia đình ông Ba Sang."}, (90, 90, 160))
    video(os.path.join(d, "[Bố Già] {1080p} {WEB-DL}.mp4"), "h264", ("aac",), color="yellow")
    # 5. Thư mục chưa chuẩn hoá (không có mã) – phải vào hàng "Cần xác nhận"
    d = os.path.join(m, "Tong-Hop", "Some Random Movie 2018")
    os.makedirs(d, exist_ok=True)
    video(os.path.join(d, "Some.Random.Movie.2018.720p.mkv"), "h264", ("aac",), dur=20, color="gray")

    # Phim bộ Hàn – xpen250 (trước 2024), part-01, 2 tập, 2 track âm thanh, phụ đề nhúng
    t = os.path.join(ROOT, "xpen250", "TV_Shows", "Korea", "part-01", "Crash Landing on You (2019) {tmdb-94796}")
    folder_assets(t, "CLOY", {"tmdb_id": "94796", "media_type": "tv", "title_vi": "Hạ Cánh Nơi Anh",
                              "title_en": "Crash Landing on You", "year": "2019", "genres": ["Chính Kịch", "Lãng Mạn"],
                              "rating": 8.7, "origin_country": "KR", "overview": "Nữ thừa kế rơi xuống Bắc Triều Tiên."},
                  (160, 40, 40))
    for ep in (1, 2):
        video(os.path.join(t, f"[Hạ Cánh Nơi Anh] - S01E{ep:02d} - {{1080p}} {{WEB-DL}}.mkv"), "h264", ("aac", "aac"),
              subs_embedded=True, color="purple")
    # Phim bộ TVB 2024 – xpen240, tập dạng E01 (không có mùa)
    t = os.path.join(ROOT, "xpen240", "TV_Shows", "TVB", "The Queen of News (2023) {tmdb-218145}")
    folder_assets(t, "TVB", {"tmdb_id": "218145", "media_type": "tv", "title_vi": "Bản Tin Mật",
                             "title_en": "The Queen of News", "year": "2023", "genres": ["Chính Kịch"]}, (40, 40, 160))
    for ep in (1, 2, 3):
        video(os.path.join(t, f"[Bản Tin Mật] - E{ep:02d} - {{1080p}} {{WEB-DL}}.mp4"), "hevc", ("aac",), dur=40, color="orange")
        vtt(os.path.join(t, f"[Bản Tin Mật] - E{ep:02d} - {{1080p}} {{WEB-DL}}.vtt"), f"TVB E{ep}")
    print("OK", ROOT)


if __name__ == "__main__":
    main()
