# -*- coding: utf-8 -*-
# File: /opt/docker-stack/HGVM/Movie/tools/importer/auto_import.py (chuyển từ bản cũ)
import os
import sys
import re
import shutil
import select
import subprocess
import hashlib
import signal
from datetime import datetime
from tmdb_client import fetch_movie_from_tmdb

# Bước chuẩn hoá (tên file, phụ đề, âm thanh, poster)
from standardize import VALID_VIDEO_EXTS, api_headless_import

# ==========================================
# CỜ BÁO HIỆU DỪNG AN TOÀN (CTRL + C)
# ==========================================
stop_requested = False
consecutive_download_failures = 0

def handle_sigint(sig, frame):
    global stop_requested
    if not stop_requested:
        stop_requested = True
        print("\n\n🛑 [TÍN HIỆU NGẮT] Đã nhận lệnh Ctrl + C từ Quản trị viên!")
        print("⏳ Hệ thống sẽ DỪNG AN TOÀN ngay sau khi xử lý xong bộ phim/tập phim hiện tại để tránh hỏng file. Vui lòng chờ...")
    else:
        print("\n⚠️ Hệ thống đang hoàn tất quá trình copy dở dang. Vui lòng không tắt ngang!")

signal.signal(signal.SIGINT, handle_sigint)

# CẤU HÌNH ĐƯỜNG DẪN LOCAL
DOWNLOAD_MOVIES_ROOT = "/mnt/xpen240/Download-new/Movies"
DOWNLOAD_TV_ROOT = "/mnt/xpen240/Download-new/TV Shows"
# Nhập phim YÊU CẦU (hgvm-import-runner): chỉ xử lý vùng riêng chứa phim vừa chép từ cloud, không đụng Download-new chung,
# và không tự tải thêm từ cloud (runner đã chép đủ file, phim bộ chép từng 3 tập theo lượt).
DOWNLOAD_MOVIES_ROOT = os.environ.get("HGVM_IMPORT_MOVIES_ROOT") or DOWNLOAD_MOVIES_ROOT
DOWNLOAD_TV_ROOT = os.environ.get("HGVM_IMPORT_TV_ROOT") or DOWNLOAD_TV_ROOT
SKIP_CLOUD_SYNC = os.environ.get("HGVM_IMPORT_NO_CLOUD") == "1"

MOVIES_FINAL_ROOT = "/mnt/xpen240/Movies"

# CẤU HÌNH ĐA Ổ ĐĨA (MULTI-VOLUME) CHO TV SHOWS
TV_FINAL_ROOTS = [
    "/mnt/xpen250/TV_Shows", # Ổ cũ (Lưu phim <= 2023)
    "/mnt/xpen240/TV_Shows"  # Ổ mới (Lưu phim >= 2024)
]
DEFAULT_NEW_TV_ROOT = "/mnt/xpen240/TV_Shows" # Mặc định dự phòng

# HỖ TRỢ QUÉT ĐỐI SOÁT PHIM BỘ TRÊN CLOUD
CLOUD_TV_ROOTS = [
    "/home/vuminh/workspace/mnt/TV1K1/TV Shows",
    "/home/vuminh/workspace/mnt/TV1K/TV Shows",
]

# HỖ TRỢ QUÉT ĐỐI SOÁT PHIM LẺ TRÊN CLOUD
CLOUD_MOVIE_ROOTS = [
    "/home/vuminh/workspace/mnt/TV1K1/Movies",
]

MOVIES_SOURCE_MAP = {
    "animation": "Hoat-Hinh",
    "animation [short films]": "Hoat-Hinh",
    "hot": "Chieu-Rap"
}

TV_SOURCE_MAP = {
    "animation": "Animation",
    "apple tv": "US_UK",
    "us": "US_UK",
    "us_01": "US_UK",
    "us_02": "US_UK",
    "documentary": "Docu",
    "reality": "Reality",
    "asian [tvb]": "TVB",
    "asian [japanese]": "Japan",
    "asian [thai]": "ThaiLan",
    "asian [vietnamese]": "Vietnam",
    "asian [chinese]": "China",
    "asian [korean]": "Korea",
    "asian [khác]": "Other"
}

def clear_screen():
    os.system('clear' if os.name == 'posix' else 'cls')

def extract_episode_identifier(filename):
    match_se = re.search(r'[Ss](\d+)[Ee](\d+)', filename, re.IGNORECASE) or \
        re.search(r'(?<![A-Za-z])[Ss](\d{1,2})[._\s]+[Ee](\d{1,3})(?!\d)', filename)  # dạng "S02.E01"
    if match_se:
        return f"S{int(match_se.group(1)):02d}E{int(match_se.group(2)):02d}"
    
    match_ep = re.search(r'(?:[Ee][Pp]?|[Ee])\.?\s*(\d{1,3})(?!\d)', filename, re.IGNORECASE)
    if match_ep:
        return f"E{int(match_ep.group(1)):02d}"
        
    match_tap = re.search(r't[aậ]p\.?\s*(\d{1,3})(?!\d)', filename, re.IGNORECASE)
    if match_tap:
        return f"E{int(match_tap.group(1)):02d}"
        
    return None

def get_latest_part_directory(base_dir):
    target_dir = base_dir
    if os.path.exists(base_dir):
        part_folders = []
        for d in os.listdir(base_dir):
            if d.lower().startswith('part-') and os.path.isdir(os.path.join(base_dir, d)):
                try:
                    num = int(d.split('-')[1])
                    part_folders.append((num, d))
                except:
                    pass
        if part_folders:
            part_folders.sort(key=lambda x: x[0], reverse=True)
            target_dir = os.path.join(base_dir, part_folders[0][1])
    return target_dir

def is_movie_already_on_nas(tmdb_id, folder_name=None):
    if not os.path.exists(MOVIES_FINAL_ROOT):
        return False, None
    for root, dirs, files in os.walk(MOVIES_FINAL_ROOT):
        for d in dirs:
            if tmdb_id:
                match = re.search(r'tmdb-([a-zA-Z0-9_-]+)', d, re.IGNORECASE)
                if match and match.group(1).strip() == str(tmdb_id):
                    existing_path = os.path.join(root, d)
                    video_files = [f for f in os.listdir(existing_path) if f.lower().endswith(VALID_VIDEO_EXTS)]
                    if video_files: return True, existing_path
                    else: return False, existing_path
            elif folder_name and d.lower() == folder_name.lower():
                existing_path = os.path.join(root, d)
                video_files = [f for f in os.listdir(existing_path) if f.lower().endswith(VALID_VIDEO_EXTS)]
                if video_files: return True, existing_path
                else: return False, existing_path
    return False, None

def robust_move(src, dest):
    try:
        shutil.move(src, dest)
        return True
    except Exception as e:
        print(f"    - ⚠️ Lỗi Python Move ({e}). Kích hoạt OS Move lệnh hệ thống...")
        try:
            subprocess.run(["mv", "-f", src, dest], check=True, stderr=subprocess.PIPE)
            return True
        except subprocess.CalledProcessError as ex:
            error_msg = ex.stderr.decode('utf-8').strip() if ex.stderr else str(ex)
            print(f"    - ❌ Lỗi OS Move thất bại: {error_msg}")
            return False

DOWNLOAD_ATTEMPTS = 5  # số lần thử tải 1 file từ Cloud trước khi bỏ cuộc (file hiện có luôn được giữ)

def folder_has_video(path):
    """Thư mục tải về đã có sẵn video (kể cả trong thư mục con Season)."""
    for root, dirs, files in os.walk(path):
        if any(f.lower().endswith(VALID_VIDEO_EXTS) for f in files):
            return True
    return False

def two_passes(root, passes=(True, False)):
    """Duyệt theo lượt: True = chỉ phim ĐÃ CÓ video, False = thư mục mồi cần tải Cloud.
    Nhờ vậy khi Cloud hết quota (dừng ở lỗi 5/5), mọi phim có sẵn video đã được xử lý xong."""
    for want_video in passes:
        if want_video is False and len(passes) > 1:
            print("\n🔁 Đã xử lý xong các phim có sẵn video. Chuyển sang các thư mục mồi cần tải từ Cloud...")
        for src_folder in os.listdir(root):
            yield src_folder, want_video

def run_all(run_api):
    """Toàn bộ: phim lẻ có video -> phim bộ có video -> thư mục mồi phim lẻ -> thư mục mồi phim bộ."""
    auto_process_movies(run_api=run_api, passes=(True,))
    auto_process_tv_shows(run_api=run_api, passes=(True,))
    print("\n🔁 Đã xử lý xong mọi phim có sẵn video. Chuyển sang các thư mục mồi cần tải từ Cloud...")
    auto_process_movies(run_api=run_api, passes=(False,))
    auto_process_tv_shows(run_api=run_api, passes=(False,))

def safe_fetch(src_file, dest_file, label=""):
    """Tải file từ Cloud về file tạm cạnh đích, kiểm tra dung lượng rồi mới thay (os.replace).
    Lỗi sau DOWNLOAD_ATTEMPTS lần -> xoá file tạm, GIỮ NGUYÊN file cũ (nếu có). Trả True nếu tải thành công."""
    tmp = dest_file + ".hgvm-part"
    for attempt in range(DOWNLOAD_ATTEMPTS):
        try:
            shutil.copy2(src_file, tmp)
            local_size = os.path.getsize(tmp)
            cloud_size = os.path.getsize(src_file)
            if local_size > 0 and abs(local_size - cloud_size) <= (5 * 1024 * 1024):
                os.replace(tmp, dest_file)
                print(f"      └─> ✅ Tải thành công{label}: {os.path.basename(dest_file)}")
                return True
            print(f"      └─> ⚠️ Tải hụt dung lượng (Lần {attempt + 1}/{DOWNLOAD_ATTEMPTS}). Đang thử lại...")
        except Exception as e:
            print(f"      └─> ⚠️ Lỗi gián đoạn copy (Lần {attempt + 1}/{DOWNLOAD_ATTEMPTS}): {e}. Đang thử lại...")
        if os.path.exists(tmp):
            try: os.remove(tmp)
            except: pass
    return False

def normalize_episode_ids(ids):
    """Đổi các mã chỉ có số tập ("E05") thành "S01E05" KHI cả nhóm chỉ có mùa 1, để "- E05 -" và "- S01E05 -"
    được coi là cùng một tập (trước đây không khớp nên thư mục có 2 file cho 1 tập).
    Phim nhiều mùa thì giữ nguyên "E05" (không đoán được mùa nào) – an toàn, không thay/xoá nhầm."""
    ids = [i for i in ids if i]
    multi = any(i.startswith("S") and not i.startswith("S01") for i in ids)
    return lambda i: i if (not i or multi or i.startswith("S")) else "S01" + i


_RE_SEASON_DIR = re.compile(r'^(?:s|season|mùa|mua|phần|phan)[ ._-]*(\d{1,2})$', re.IGNORECASE)
_RE_BARE_EP = re.compile(r'(?<![A-Za-z0-9])(?:[Ee][Pp]?[_.-]?)(\d{1,3})(?!\d)')


def season_from_dir(path):
    """Số mùa từ tên thư mục con kiểu "S03", "Season 2", "Mùa 2"; không có thì None."""
    m = _RE_SEASON_DIR.match(os.path.basename(os.path.normpath(path)).strip())
    return int(m.group(1)) if m else None


def with_season(filename, season):
    """'Taxi Driver 3 - E15 (ViE).mkv' + mùa 3 -> 'Taxi Driver 3 - S03E15 (ViE).mkv'.
    Chỉ đổi khi tên chưa có mùa (SxxEyy) – để khi gom phẳng thư mục mùa không bị mất số mùa."""
    if not season or re.search(r'[Ss]\d+[._\s]*[Ee]\d+', filename):
        return filename
    return _RE_BARE_EP.sub(lambda m: f"S{season:02d}E{int(m.group(1)):02d}", filename, count=1)


def remove_with_sidecars(dir_path, video_name, keep=()):
    """Xoá video + phụ đề/json cùng tên gốc, trừ các file trong keep."""
    base_name = os.path.splitext(video_name)[0]
    for f in os.listdir(dir_path):
        if f.startswith(base_name) and f not in keep and not f.endswith(".hgvm-part"):
            try: os.remove(os.path.join(dir_path, f))
            except: pass

def get_video_duration(file_path):
    try:
        cmd = [
            "ffprobe", "-v", "error", "-show_entries",
            "format=duration", "-of",
            "default=noprint_wrappers=1:nokey=1", file_path
        ]
        result = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=15)
        if result.stdout.strip():
            return float(result.stdout.strip())
    except Exception:
        pass
    return -1.0

def check_and_sync_missing_movie(tmdb_id, local_dir_path, src_folder, movie_dir):
    global consecutive_download_failures
    if SKIP_CLOUD_SYNC:
        return
    corrupt_local = None
    print(f"   -> 🔍 Khởi chạy tiến trình đối soát phim lẻ trên Cloud...")
    cloud_target_dir = None

    real_cloud_src = re.sub(r'_\d+$', '', src_folder.lower())

    for cloud_root in CLOUD_MOVIE_ROOTS:
        if not os.path.exists(cloud_root):
            continue
        cloud_base_dir = None
        for d in os.listdir(cloud_root):
            if d.lower() == real_cloud_src:
                cloud_base_dir = os.path.join(cloud_root, d)
                break
        if not cloud_base_dir:
            cloud_base_dir = cloud_root
            
        exact_path = os.path.join(cloud_base_dir, movie_dir)
        clean_dir_name = re.sub(r'\s*\{tmdb-[a-zA-Z0-9_-]+\}', '', movie_dir, flags=re.IGNORECASE).strip()
        clean_path = os.path.join(cloud_base_dir, clean_dir_name)

        if os.path.exists(exact_path):
            cloud_target_dir = exact_path
            print(f"   -> ⚡ Đã tìm thấy thư mục phim (Khớp tên tuyệt đối) tại: {cloud_base_dir}")
            break
        elif os.path.exists(clean_path):
            cloud_target_dir = clean_path
            print(f"   -> ⚡ Đã tìm thấy thư mục phim (Khớp tên sạch đã gọt mã) tại: {cloud_base_dir}")
            break
        else:
            if tmdb_id:
                for f in os.listdir(cloud_base_dir):
                    if os.path.isdir(os.path.join(cloud_base_dir, f)):
                        match = re.search(r'tmdb-([a-zA-Z0-9_-]+)', f, re.IGNORECASE)
                        if match and match.group(1).strip() == str(tmdb_id):
                            cloud_target_dir = os.path.join(cloud_base_dir, f)
                            print(f"   -> ⚡ Đã tìm thấy thư mục phim (Khớp mã ID) tại: {cloud_base_dir}")
                            break
        if cloud_target_dir:
            break

    if not cloud_target_dir:
        print(f"   -> ⚠️ Bỏ qua: Không tìm thấy thư mục phim này trên bất kỳ ổ Cloud nào.")
        return

    local_videos = [f for f in os.listdir(local_dir_path) if f.lower().endswith(VALID_VIDEO_EXTS)]
    
    if local_videos:
        local_vid_path = os.path.join(local_dir_path, local_videos[0])
        cloud_vid_path = None
        for f in os.listdir(cloud_target_dir):
            if f.lower().endswith(VALID_VIDEO_EXTS):
                cloud_vid_path = os.path.join(cloud_target_dir, f)
                break
        
        if cloud_vid_path:
            local_size = os.path.getsize(local_vid_path)
            cloud_size = os.path.getsize(cloud_vid_path)
            is_corrupt = False
            
            if local_size < (cloud_size * 0.8):
                print(f"   -> 🚨 PHÁT HIỆN LỖI DUNG LƯỢNG SIÊU THẤP (Local: {local_size/(1024*1024):.1f}MB < 80% Cloud: {cloud_size/(1024*1024):.1f}MB)")
                is_corrupt = True
            else:
                local_duration = get_video_duration(local_vid_path)
                cloud_duration = get_video_duration(cloud_vid_path)
                # chỉ coi là lỗi khi đo được thời lượng Cloud (ffprobe local lỗi do NAS chậm không đủ để kết luận)
                if cloud_duration > 0 and (local_duration <= 0 or abs(cloud_duration - local_duration) > 2.0):
                    print(f"   -> 🚨 PHÁT HIỆN LỆCH THỜI LƯỢNG (Local: {local_duration:.1f}s | Cloud: {cloud_duration:.1f}s)")
                    is_corrupt = True
            
            if is_corrupt:
                # KHÔNG xoá ngay: chỉ xoá bản lỗi sau khi đã tải được bản tốt từ Cloud
                print("   -> 🔁 Sẽ tải lại từ Cloud; bản hiện tại được GIỮ cho tới khi tải xong bản mới.")
                corrupt_local = local_videos[0]
                local_videos = []

    if local_videos:
        return

    print(f"   -> 🚨 THIẾU HOẶC LỖI FILE PHIM: Đang copy trực tiếp toàn bộ file từ Cloud về NAS...")
    for root, dirs, files in os.walk(cloud_target_dir):
        for f in files:
            if f.lower().endswith(VALID_VIDEO_EXTS) or f.lower().endswith(('.srt', '.ass', '.vtt', '.json')):
                src_file = os.path.join(root, f)
                dest_file = os.path.join(local_dir_path, f)
                is_video = f.lower().endswith(VALID_VIDEO_EXTS)

                if not os.path.exists(dest_file) or (is_video and corrupt_local == f):
                    download_success = safe_fetch(src_file, dest_file)
                    if download_success and is_video:
                        consecutive_download_failures = 0
                        if corrupt_local and corrupt_local != f:  # bản mới đã về đủ -> mới xoá bản lỗi cũ
                            print(f"   -> 🧹 Đã có bản mới, xoá bản lỗi cũ: {corrupt_local}")
                            remove_with_sidecars(local_dir_path, corrupt_local, keep=set(os.listdir(cloud_target_dir)))
                        corrupt_local = None

                    if not download_success and corrupt_local and is_video:
                        # Có file hiện tại để dùng: KHÔNG tính lỗi liên tiếp, vẫn tạo LOCKED để lần sau tải lại
                        print(f"   -> 🛟 Tải lại thất bại: GIỮ NGUYÊN và tiếp tục xử lý bản hiện có trên NAS ({corrupt_local}).")
                        recovery_path = os.path.join(DOWNLOAD_MOVIES_ROOT, src_folder, "LOCKED", movie_dir)
                        os.makedirs(recovery_path, exist_ok=True)
                        print(f"   -> ♻️ Đã tạo lại thư mục mồi tại {recovery_path} để lần sau tải lại (không tính lỗi liên tiếp).")
                        return
                    if not download_success:
                        # Không có file hiện tại để xử lý: mới tính là lỗi liên tiếp
                        if f.lower().endswith(VALID_VIDEO_EXTS):
                            consecutive_download_failures += 1
                            
                        print(f"   -> ⚠️ Lỗi tải file {f}. Chuyển sang phim tiếp theo... (Lỗi liên tiếp: {consecutive_download_failures}/5)")
                        recovery_path = os.path.join(DOWNLOAD_MOVIES_ROOT, src_folder, "LOCKED", movie_dir)
                        os.makedirs(recovery_path, exist_ok=True)
                        print(f"   -> ♻️ Đã tạo lại thư mục mồi tại {recovery_path} để cách ly.")
                        
                        if consecutive_download_failures >= 5:
                            print(f"   -> 🛑 LỖI NGHIÊM TRỌNG: Tải VIDEO thất bại 5 LẦN LIÊN TIẾP (Nghi ngờ hết Quota toàn cục)!")
                            print(f"   -> 🚨 ĐANG DỪNG TOÀN BỘ KỊCH BẢN ĐỂ BẢO VỆ HỆ THỐNG...")
                            sys.exit(1)
                            
                        return 

def check_and_sync_missing_episodes(tmdb_id, local_dir_path, src_folder, tv_dir):
    global consecutive_download_failures
    if SKIP_CLOUD_SYNC:
        return
    print(f"   -> 🔍 Khởi chạy tiến trình đối soát tập phim trên TẤT CẢ các ổ Cloud...")
    
    real_cloud_src = re.sub(r'_\d+$', '', src_folder.lower())
    cloud_target_dirs = []

    for cloud_root in CLOUD_TV_ROOTS:
        if not os.path.exists(cloud_root):
            continue
        cloud_base_dir = None
        for d in os.listdir(cloud_root):
            if d.lower() == real_cloud_src:
                cloud_base_dir = os.path.join(cloud_root, d)
                break
        if not cloud_base_dir:
            continue
            
        exact_path = os.path.join(cloud_base_dir, tv_dir)
        clean_dir_name = re.sub(r'\s*\{tmdb-[a-zA-Z0-9_-]+\}', '', tv_dir, flags=re.IGNORECASE).strip()
        clean_path = os.path.join(cloud_base_dir, clean_dir_name)

        if os.path.exists(exact_path):
            cloud_target_dirs.append(exact_path)
            print(f"   -> ⚡ Đã tìm thấy nguồn Cloud: {cloud_base_dir}")
        elif os.path.exists(clean_path):
            cloud_target_dirs.append(clean_path)
            print(f"   -> ⚡ Đã tìm thấy nguồn Cloud (Tên sạch): {cloud_base_dir}")
        else:
            if tmdb_id:
                for f in os.listdir(cloud_base_dir):
                    if os.path.isdir(os.path.join(cloud_base_dir, f)):
                        match = re.search(r'tmdb-([a-zA-Z0-9_-]+)', f, re.IGNORECASE)
                        if match and match.group(1).strip() == str(tmdb_id):
                            found_dir = os.path.join(cloud_base_dir, f)
                            cloud_target_dirs.append(found_dir)
                            print(f"   -> ⚡ Đã tìm thấy nguồn Cloud (Khớp ID): {cloud_base_dir}")

    if not cloud_target_dirs:
        print(f"   -> ⚠️ Bỏ qua: Không tìm thấy thư mục của phim này trên bất kỳ ổ Cloud nào.")
        return

    local_eps = {}
    if os.path.exists(local_dir_path):
        for f in os.listdir(local_dir_path):
            if f.lower().endswith(VALID_VIDEO_EXTS):
                ep_num = extract_episode_identifier(f)
                if ep_num is not None:
                    local_eps[ep_num] = os.path.join(local_dir_path, f)

    cloud_eps = {}
    for cloud_dir in cloud_target_dirs:
        for root, dirs, files in os.walk(cloud_dir):
            for f in files:
                if f.lower().endswith(VALID_VIDEO_EXTS):
                    ep_num = extract_episode_identifier(with_season(f, season_from_dir(root)))
                    if ep_num is not None:
                        if ep_num not in cloud_eps:
                            cloud_eps[ep_num] = {
                                "abs_path": os.path.join(root, f),
                                "filename": f
                            }

    _norm = normalize_episode_ids(list(local_eps) + list(cloud_eps))
    _ce = {}
    for k, v in cloud_eps.items():
        _ce.setdefault(_norm(k), v)
    cloud_eps = _ce
    _le = {}
    for k, v in local_eps.items():
        _le.setdefault(_norm(k), []).append(v)

    def _pick_local(paths, cloud_item):
        # Một tập có 2 file (vd "- E05 -" và "- S01E05 -"): ưu tiên file trùng dung lượng với bản cloud
        # để không báo "lỗi" rồi tải lại oan. KHÔNG xoá file thừa ở đây.
        if cloud_item and len(paths) > 1:
            try:
                cs = os.path.getsize(cloud_item["abs_path"])
                for p in paths:
                    if os.path.getsize(p) == cs:
                        return p
            except OSError:
                pass
        return paths[0]
    local_eps = {k: _pick_local(v, cloud_eps.get(k)) for k, v in _le.items()}

    eps_to_remove_from_local = []
    for ep, local_path in local_eps.items():
        if ep in cloud_eps:
            cloud_path = cloud_eps[ep]["abs_path"]
            local_size = os.path.getsize(local_path)
            cloud_size = os.path.getsize(cloud_path)
            is_corrupt = False
            
            if local_size < (cloud_size * 0.8):
                print(f"   -> 🚨 PHÁT HIỆN LỖI DUNG LƯỢNG QUÁ NHỎ [Tập {ep}] (Local: {local_size/(1024*1024):.1f}MB < 80% Cloud: {cloud_size/(1024*1024):.1f}MB)")
                is_corrupt = True
            else:
                local_duration = get_video_duration(local_path)
                cloud_duration = get_video_duration(cloud_path)
                if cloud_duration > 0 and (local_duration <= 0 or abs(cloud_duration - local_duration) > 2.0):
                    print(f"   -> 🚨 PHÁT HIỆN LỆCH THỜI LƯỢNG [Tập {ep}] (Local: {local_duration:.1f}s | Cloud: {cloud_duration:.1f}s)")
                    is_corrupt = True
            
            if is_corrupt:
                # KHÔNG xoá ngay: chỉ xoá sau khi đã tải được bản tốt của tập này
                print(f"   -> 🔁 [Tập {ep}] sẽ tải lại; bản hiện tại được GIỮ cho tới khi tải xong.")
                eps_to_remove_from_local.append(ep)

    corrupt_eps = {}
    for ep in eps_to_remove_from_local:
        corrupt_eps[ep] = os.path.basename(local_eps.pop(ep))

    missing_eps = set(cloud_eps.keys()) - set(local_eps.keys())
    
    if not missing_eps:
        print("   -> ✅ Đối soát hoàn tất: Thư mục Local trên NAS đã có đầy đủ toàn bộ các tập từ mọi nguồn Cloud.")
        return

    print(f"   -> 🚨 PHÁT HIỆN THIẾU TẬP: Cần kéo bổ sung các tập: {sorted(list(missing_eps))}")
    
    if not os.path.exists(local_dir_path):
        os.makedirs(local_dir_path, exist_ok=True)

    for ep in sorted(list(missing_eps)):
        item = cloud_eps[ep]
        cloud_file_path = item["abs_path"]
        local_dest_path = os.path.join(local_dir_path, with_season(item["filename"], season_from_dir(os.path.dirname(cloud_file_path))))
        
        print(f"   -> ⏳ Đang copy trực tiếp [Tập {ep}] từ Cloud thả vào gốc NAS...")
        download_success = safe_fetch(cloud_file_path, local_dest_path, f" [Tập {ep}]")
        if download_success:
            consecutive_download_failures = 0
            old = corrupt_eps.get(ep)
            new_name = os.path.basename(local_dest_path)
            if old and old != new_name:  # bản mới đã về đủ -> mới xoá bản lỗi cũ
                print(f"   -> 🧹 Đã có bản mới [Tập {ep}], xoá bản lỗi cũ: {old}")
                remove_with_sidecars(local_dir_path, old, keep={new_name})
        elif corrupt_eps.get(ep):
            # Có file hiện tại của tập này: KHÔNG tính lỗi liên tiếp, giữ file, tạo LOCKED để lần sau tải lại, xử lý tiếp
            print(f"   -> 🛟 Tải lại [Tập {ep}] thất bại: GIỮ NGUYÊN và tiếp tục dùng bản hiện có trên NAS (không tính lỗi liên tiếp).")
            recovery_path = os.path.join(DOWNLOAD_TV_ROOT, src_folder, "LOCKED", tv_dir)
            os.makedirs(recovery_path, exist_ok=True)
            print(f"   -> ♻️ Đã tạo lại thư mục mồi tại {recovery_path} để lần sau tải lại.")
            continue

        if not download_success:
            # Tập này không có file hiện tại để xử lý: mới tính là lỗi liên tiếp
            consecutive_download_failures += 1
            print(f"   -> ⚠️ Lỗi tải [Tập {ep}]. Chuyển sang phim tiếp theo... (Lỗi liên tiếp: {consecutive_download_failures}/5)")
            recovery_path = os.path.join(DOWNLOAD_TV_ROOT, src_folder, "LOCKED", tv_dir)
            os.makedirs(recovery_path, exist_ok=True)
            print(f"   -> ♻️ Đã tạo lại thư mục mồi tại {recovery_path} để cách ly.")
            
            if consecutive_download_failures >= 5:
                print(f"   -> 🛑 LỖI NGHIÊM TRỌNG: Tải video thất bại 5 LẦN LIÊN TIẾP (Nghi ngờ hết Quota toàn cục)!")
                print(f"   -> 🚨 ĐANG DỪNG TOÀN BỘ KỊCH BẢN ĐỂ BẢO VỆ HỆ THỐNG...")
                sys.exit(1)
                
            return 

def auto_process_movies(target_folder=None, run_api=False, passes=(True, False)):
    global stop_requested
    msg = f" DANH MỤC PHIM LẺ: '{target_folder}' " if target_folder else " TOÀN BỘ DANH MỤC PHIM LẺ (MOVIES)"
    mode_msg = " [TOÀN DIỆN]" if run_api else " [CHỈ ĐỒNG BỘ VẬT LÝ]"
    print("\n==================================================")
    print(f"🎬 BẮT ĐẦU XỬ LÝ{msg} {mode_msg}...")
    print("==================================================")
    
    if not os.path.exists(DOWNLOAD_MOVIES_ROOT):
        print("❌ Thư mục nguồn Movies không tồn tại!")
        return

    current_year = str(datetime.now().year)

    for src_folder, want_video in two_passes(DOWNLOAD_MOVIES_ROOT, passes):
        if target_folder and src_folder != target_folder:
            continue
            
        if stop_requested:
            print("\n👋 Hẹn gặp lại! Kịch bản đã dừng an toàn theo yêu cầu.")
            sys.exit(0)

        src_folder_path = os.path.join(DOWNLOAD_MOVIES_ROOT, src_folder)
        if not os.path.isdir(src_folder_path):
            continue
            
        for movie_dir in os.listdir(src_folder_path):
            if movie_dir.upper() == "LOCKED":
                continue
                
            movie_dir_path = os.path.join(src_folder_path, movie_dir)
            if not os.path.isdir(movie_dir_path):
                continue
            if folder_has_video(movie_dir_path) != want_video:
                continue  # để dành cho lượt còn lại
                
            print(f"\n➔ Đang xử lý Phim lẻ: [{src_folder}] -> \"{movie_dir}\"")
            
            match = re.search(r'\{tmdb-([a-zA-Z0-9_-]+)\}', movie_dir, re.IGNORECASE)
            if match:
                tmdb_id = match.group(1).strip()
            else:
                prefix = "vn" if "vietnam" in src_folder.lower() else "local"
                hash_str = hashlib.md5(movie_dir.lower().encode('utf-8')).hexdigest()[:5]
                tmdb_id = f"{prefix}-{hash_str}"
                print(f"  🏷️ Phim không có mã TMDB. Đã phát sinh mã Offline: {tmdb_id}")
                new_movie_dir = f"{movie_dir} {{tmdb-{tmdb_id}}}"
                os.rename(os.path.join(src_folder_path, movie_dir), os.path.join(src_folder_path, new_movie_dir))
                movie_dir = new_movie_dir
                movie_dir_path = os.path.join(src_folder_path, movie_dir)
            
            clean_src_folder = re.sub(r'_\d+$', '', src_folder.lower())
            dest_subfolder = MOVIES_SOURCE_MAP.get(clean_src_folder, "Tong-Hop")

            if tmdb_id.isdigit():
                metadata = fetch_movie_from_tmdb(tmdb_id, "", media_type="movie")
                if metadata:
                    genres_str = " ".join(metadata.get('genres', [])).lower()
                    if "tài liệu" in genres_str or "documentary" in genres_str:
                        dest_subfolder = "Tai-Lieu"
                    elif clean_src_folder == "hot":
                        if str(metadata.get('year', '')) == current_year:
                            dest_subfolder = "Chieu-Rap"
                        else:
                            dest_subfolder = "Tong-Hop"
                else:
                    print(f"  ⚠️ Mạng lỗi: Không lấy được TMDB cho ID {tmdb_id}. Đang dùng phân loại Offline...")
            else:
                print(f"  🏷️ Phát hiện mã Offline [{tmdb_id}]. Bỏ qua quét Web, dùng phân loại gốc...")
                
            final_parent_dir = os.path.join(MOVIES_FINAL_ROOT, dest_subfolder)
            os.makedirs(final_parent_dir, exist_ok=True)
            
            target_parent_dir = get_latest_part_directory(final_parent_dir)
            
            already_has_video, existing_path = is_movie_already_on_nas(tmdb_id, movie_dir)
            has_new_video = any(f.lower().endswith(VALID_VIDEO_EXTS) for f in os.listdir(movie_dir_path))

            is_update_scenario = False
            old_files_to_replace = []

            if existing_path:
                is_update_scenario = True
                new_movie_dir_path = existing_path
                print(f"  🔄 PHIM ĐÃ TỒN TẠI TRÊN LOCAL ({os.path.basename(existing_path)}).")
                
                if has_new_video:
                    # ghi nhớ file cũ, CHỈ xoá sau khi video mới đã chuyển vào thành công (xem bên dưới)
                    print(f"  🔁 Có bản cập nhật mới: file cũ sẽ được xoá SAU KHI bản mới chuyển vào thành công.")
                    old_files_to_replace = [old_f for old_f in os.listdir(new_movie_dir_path)
                                            if old_f.lower().endswith(VALID_VIDEO_EXTS) or old_f.lower().endswith(('.srt', '.ass', '.vtt', '.json'))]
                else:
                    print(f"  ⚠️ CẢNH BÁO: Thư mục tải về trống file video! Hệ thống sẽ giữ nguyên file cũ trên NAS.")
            else:
                new_movie_dir_path = os.path.join(target_parent_dir, movie_dir)
                os.makedirs(new_movie_dir_path, exist_ok=True)
                print(f"  🆕 Phim mới. Đang di chuyển về kho chính: {dest_subfolder}/{os.path.basename(target_parent_dir)}/{movie_dir}")
            
            moved_videos = False
            move_failed = False
            moved_names = set()
            for root, dirs, files in os.walk(movie_dir_path):
                for f in files:
                    if f.lower().endswith(VALID_VIDEO_EXTS) or f.lower().endswith(('.srt', '.ass', '.vtt', '.json')):
                        src_file = os.path.join(root, f)
                        dest_file = os.path.join(new_movie_dir_path, f)
                        # cùng tên: move (rename) sẽ ghi đè; không xoá trước để lỗi move không làm mất bản cũ
                        if robust_move(src_file, dest_file):
                            moved_names.add(f)
                            if f.lower().endswith(VALID_VIDEO_EXTS):
                                moved_videos = True
                        else:
                            move_failed = True

            if moved_videos and old_files_to_replace:
                removed_old = [x for x in old_files_to_replace if x not in moved_names]
                for old_f in removed_old:
                    try: os.remove(os.path.join(new_movie_dir_path, old_f))
                    except: pass
                print(f"  🧹 Bản mới đã vào thư viện: đã xoá {len(removed_old)} file cũ.")
            elif old_files_to_replace:
                print(f"  🛟 Không chuyển được video mới: GIỮ NGUYÊN bản cũ trên NAS.")

            if move_failed:
                print(f"  🛟 Có file chuyển lỗi: GIỮ LẠI thư mục tải về để lần sau xử lý tiếp: {movie_dir_path}")
            else:
                shutil.rmtree(movie_dir_path, ignore_errors=True)
            check_and_sync_missing_movie(tmdb_id, new_movie_dir_path, src_folder, movie_dir)
            
            try:
                if not os.path.exists(new_movie_dir_path):
                    os.makedirs(new_movie_dir_path, exist_ok=True)
                local_videos = [f for f in os.listdir(new_movie_dir_path) if f.lower().endswith(VALID_VIDEO_EXTS)]
                if local_videos:
                    if run_api:
                        print("  -> 🧠 Đang gọi Scan Engine xử lý Web (Audio/Sub & Database)...")
                        api_headless_import(new_movie_dir_path, "movie", tmdb_id, is_update=is_update_scenario)
                    else:
                        print("  -> ✅ Đã đồng bộ vật lý thành công (Bỏ qua bước xử lý Web).")
                else:
                    print(f"  ⚠️ Thư mục vẫn trống file video sau khi đối soát.")
            except Exception as e:
                print(f"  ❌ Lỗi truy cập thư mục đích sau đối soát: {e}")

            if stop_requested:
                print("\n👋 Kịch bản đã xử lý xong phim hiện tại. Đang tiến hành dừng an toàn theo yêu cầu...")
                sys.exit(0)

            if "--auto-full" not in sys.argv and "--sync-only" not in sys.argv:
                print(f"\n⏱️ Chờ 2 giây trước khi chuyển sang phim tiếp theo...")
                rlist, _, _ = select.select([sys.stdin], [], [], 2.0)
                if rlist:
                    if sys.stdin.readline().strip().lower() == 'q': return

def auto_process_tv_shows(target_folder=None, run_api=False, passes=(True, False)):
    global stop_requested
    msg = f" DANH MỤC PHIM BỘ: '{target_folder}' " if target_folder else " TOÀN BỘ DANH MỤC PHIM BỘ (TV SHOWS)"
    mode_msg = " [TOÀN DIỆN]" if run_api else " [CHỈ ĐỒNG BỘ VẬT LÝ]"
    print("\n==================================================")
    print(f"📺 BẮT ĐẦU XỬ LÝ{msg} {mode_msg}...")
    print("==================================================")
    
    if not os.path.exists(DOWNLOAD_TV_ROOT):
        print("❌ Thư mục nguồn TV Shows không tồn tại!")
        return

    for src_folder, want_video in two_passes(DOWNLOAD_TV_ROOT, passes):
        if target_folder and src_folder != target_folder:
            continue
            
        if stop_requested:
            print("\n👋 Hẹn gặp lại! Kịch bản đã dừng an toàn theo yêu cầu.")
            sys.exit(0)

        src_folder_path = os.path.join(DOWNLOAD_TV_ROOT, src_folder)
        if not os.path.isdir(src_folder_path):
            continue
            
        for tv_dir in os.listdir(src_folder_path):
            if tv_dir.upper() == "LOCKED":
                continue
                
            tv_dir_path = os.path.join(src_folder_path, tv_dir)
            if not os.path.isdir(tv_dir_path):
                continue
            if folder_has_video(tv_dir_path) != want_video:
                continue  # để dành cho lượt còn lại
                
            print(f"\n➔ Đang xử lý Phim bộ: [{src_folder}] -> \"{tv_dir}\"")
            
            match = re.search(r'\{tmdb-([a-zA-Z0-9_-]+)\}', tv_dir, re.IGNORECASE)
            if match:
                tmdb_id = match.group(1).strip()
            else:
                prefix = "vn" if "vietnam" in src_folder.lower() else "local"
                hash_str = hashlib.md5(tv_dir.lower().encode('utf-8')).hexdigest()[:5]
                tmdb_id = f"{prefix}-{hash_str}"
                print(f"  🏷️ Phim không có mã TMDB. Đã phát sinh mã Offline: {tmdb_id}")
                new_tv_dir = f"{tv_dir} {{tmdb-{tmdb_id}}}"
                os.rename(os.path.join(src_folder_path, tv_dir), os.path.join(src_folder_path, new_tv_dir))
                tv_dir = new_tv_dir
                tv_dir_path = os.path.join(src_folder_path, tv_dir)
                
            clean_src_folder = re.sub(r'_\d+$', '', src_folder.lower())
            dest_subfolder = TV_SOURCE_MAP.get(clean_src_folder, "Other")
            
            tv_metadata = None
            if tmdb_id.isdigit():
                tv_metadata = fetch_movie_from_tmdb(tmdb_id, "", media_type="tv")
                if tv_metadata:
                    if dest_subfolder == "Other":
                        country = tv_metadata.get('origin_country', '')
                        if country == "KR": dest_subfolder = "Korea"
                        elif country in ["CN", "TW"]: dest_subfolder = "China"
                else:
                    print(f"  ⚠️ Mạng lỗi: Không lấy được TMDB cho ID {tmdb_id}. Đang dùng phân loại Offline...")
            else:
                print(f"  🏷️ Phát hiện mã Offline [{tmdb_id}]. Bỏ qua quét Web, dùng phân loại gốc...")
                
            existing_tv_dir = None
            
            for tv_root in TV_FINAL_ROOTS:
                if os.path.exists(tv_root):
                    for category_folder in os.listdir(tv_root):
                        category_path = os.path.join(tv_root, category_folder)
                        if not os.path.isdir(category_path):
                            continue
                        for d in os.listdir(category_path):
                            d_path = os.path.join(category_path, d)
                            if os.path.isdir(d_path):
                                if d.lower().startswith('part-'):
                                    for sub_d in os.listdir(d_path):
                                        sub_d_path = os.path.join(d_path, sub_d)
                                        if os.path.isdir(sub_d_path):
                                            match_exist = re.search(r'tmdb-([a-zA-Z0-9_-]+)', sub_d, re.IGNORECASE)
                                            if match_exist and match_exist.group(1).strip() == str(tmdb_id):
                                                existing_tv_dir = sub_d_path
                                                break
                                else:
                                    match_exist = re.search(r'tmdb-([a-zA-Z0-9_-]+)', d, re.IGNORECASE)
                                    if match_exist and match_exist.group(1).strip() == str(tmdb_id):
                                        existing_tv_dir = d_path
                                        break
                            if existing_tv_dir:
                                break
                        if existing_tv_dir:
                            break
                if existing_tv_dir:
                    break
            
            is_update_scenario = False
            old_files_to_replace = []
            if existing_tv_dir:
                is_update_scenario = True
                new_tv_dir_path = existing_tv_dir
                print(f"  🎯 PHÁT HIỆN PHIM ĐÃ CÓ TRÊN NAS ({os.path.basename(existing_tv_dir)}). Gom tập mới về đây!")
            else:
                release_year = 0
                if tv_metadata and tv_metadata.get('year'):
                    try: release_year = int(tv_metadata.get('year'))
                    except: pass
                
                if release_year == 0:
                    match_year = re.search(r'\((\d{4})\)', tv_dir)
                    if match_year:
                        release_year = int(match_year.group(1))

                if release_year >= 2024:
                    target_root = "/mnt/xpen240/TV_Shows"
                    print(f"  📅 Phim sản xuất năm {release_year} (>= 2024) ➔ Phân luồng về ổ XPEN240")
                else:
                    target_root = "/mnt/xpen250/TV_Shows"
                    print(f"  📜 Phim sản xuất năm {release_year if release_year > 0 else 'Chưa rõ'} (< 2024) ➔ Phân luồng về ổ XPEN250")

                final_parent_dir = os.path.join(target_root, dest_subfolder)
                os.makedirs(final_parent_dir, exist_ok=True)
                
                target_parent_dir = get_latest_part_directory(final_parent_dir)
                
                new_tv_dir_path = os.path.join(target_parent_dir, tv_dir)
                os.makedirs(new_tv_dir_path, exist_ok=True)
                print(f"  🆕 Phim mới. Đang di chuyển về: {target_root}/{dest_subfolder}/{os.path.basename(target_parent_dir)}/{tv_dir}")
            
            moved_files = False
            tv_move_failed = False
            for root, dirs, files in os.walk(tv_dir_path):
                for f in files:
                    is_video = f.lower().endswith(VALID_VIDEO_EXTS)
                    is_sub_or_meta = f.lower().endswith(('.srt', '.ass', '.vtt', '.json'))
                    
                    if is_video or is_sub_or_meta:
                        src_file = os.path.join(root, f)
                        # Gom phẳng thư mục mùa (S03/...): gắn số mùa vào tên nếu tên chỉ có "E15"
                        if root != tv_dir_path and not f.lower().endswith('.json'):
                            f = with_season(f, season_from_dir(root))
                        dest_file = os.path.join(new_tv_dir_path, f)
                        
                        if is_video and os.path.exists(new_tv_dir_path):
                            new_ep_id = extract_episode_identifier(f)
                            old_video_to_delete = None
                            
                            if new_ep_id is not None:
                                _olds = [o for o in os.listdir(new_tv_dir_path) if o.lower().endswith(VALID_VIDEO_EXTS)]
                                _srcs = [with_season(x, season_from_dir(_r)) for _r, _d, _fs in os.walk(tv_dir_path) for x in _fs if x.lower().endswith(VALID_VIDEO_EXTS)]
                                _norm = normalize_episode_ids([extract_episode_identifier(x) for x in _olds + _srcs])
                                new_ep_id = _norm(new_ep_id)
                                for old_item in _olds:
                                    if old_item.lower().endswith(VALID_VIDEO_EXTS):
                                        if _norm(extract_episode_identifier(old_item)) == new_ep_id:
                                            old_video_to_delete = old_item
                                            break
                            
                            if robust_move(src_file, dest_file):  # ghi đè nếu trùng tên; lỗi thì bản cũ còn nguyên
                                moved_files = True
                                if old_video_to_delete and old_video_to_delete != f:
                                    old_item_path = os.path.join(new_tv_dir_path, old_video_to_delete)
                                    old_base = os.path.splitext(old_video_to_delete)[0]
                                    try: os.remove(old_item_path)
                                    except: pass
                                    
                                    for sub_item in os.listdir(new_tv_dir_path):
                                        if sub_item.startswith(old_base) and sub_item.lower().endswith(('.srt', '.ass', '.vtt', '.json')):
                                            try: os.remove(os.path.join(new_tv_dir_path, sub_item))
                                            except: pass
                            else:
                                tv_move_failed = True
                        else:
                            if robust_move(src_file, dest_file):
                                moved_files = True
                            else:
                                tv_move_failed = True

            if tv_move_failed:
                print(f"  🛟 Có file chuyển lỗi: GIỮ LẠI thư mục tải về để lần sau xử lý tiếp: {tv_dir_path}")
            else:
                shutil.rmtree(tv_dir_path, ignore_errors=True)
            check_and_sync_missing_episodes(tmdb_id, new_tv_dir_path, src_folder, tv_dir)
            
            try:
                if not os.path.exists(new_tv_dir_path):
                    os.makedirs(new_tv_dir_path, exist_ok=True)
                local_videos = [f for f in os.listdir(new_tv_dir_path) if f.lower().endswith(VALID_VIDEO_EXTS)]
                if local_videos:
                    if run_api:
                        print("  -> 🧠 Đang gọi Scan Engine xử lý Web (Audio/Sub & Database)...")
                        api_headless_import(new_tv_dir_path, "tv", tmdb_id, is_update=is_update_scenario)
                    else:
                        print("  -> ✅ Đã đồng bộ vật lý thành công (Bỏ qua bước xử lý Web).")
            except Exception as e:
                print(f"  ❌ Lỗi truy cập thư mục đích sau đối soát: {e}")

            if stop_requested:
                print("\n👋 Kịch bản đã xử lý xong phim bộ hiện tại. Đang tiến hành dừng an toàn theo yêu cầu...")
                sys.exit(0)

            if "--auto-full" not in sys.argv and "--sync-only" not in sys.argv:
                print(f"\n⏱️ Chờ 2 giây trước khi chuyển sang phim tiếp theo...")
                rlist, _, _ = select.select([sys.stdin], [], [], 2.0)
                if rlist:
                    if sys.stdin.readline().strip().lower() == 'q': return

def select_target_and_run(run_api):
    while True:
        clear_screen()
        mode_str = "QUY TRÌNH TOÀN DIỆN" if run_api else "CHỈ ĐỒNG BỘ VẬT LÝ"
        print("==================================================")
        print(f"    --- CHỌN PHẠM VI XỬ LÝ [{mode_str}] ---")
        print("==================================================")
        print(" [1] ⚡ Chạy TẤT CẢ (Xử lý toàn bộ Phim Lẻ & Phim Bộ)")
        print(" [2] 📂 Chỉ xử lý một thư mục PHIM LẺ (Movies) cụ thể")
        print(" [3] 📂 Chỉ xử lý một thư mục PHIM BỘ (TV Shows) cụ thể")
        print(" [b] 🔙 Quay lại Menu trước")
        print("--------------------------------------------------")
        
        choice = input("Lựa chọn (1/2/3/b): ").strip()
        
        if choice == '1':
            clear_screen()
            run_all(run_api)
            print("\n🏁 Đã chạy xong toàn bộ danh mục!")
            input("Nhấn [Enter] để quay lại...")
            break
            
        elif choice == '2':
            try:
                folders = [f for f in os.listdir(DOWNLOAD_MOVIES_ROOT) if os.path.isdir(os.path.join(DOWNLOAD_MOVIES_ROOT, f))]
            except Exception as e:
                print(f"❌ Lỗi truy cập: {e}")
                input("\nNhấn [Enter] để quay lại...")
                continue
            if not folders:
                continue
                
            while True:
                clear_screen()
                print("=== CHỌN THƯ MỤC PHIM LẺ CẦN XỬ LÝ ===")
                for i, f in enumerate(folders, 1): print(f" [{i}] {f}")
                print(" [b] Quay lại")
                sub = input("Lựa chọn: ").strip()
                if sub.lower() == 'b': break
                if sub.isdigit() and 1 <= int(sub) <= len(folders):
                    auto_process_movies(target_folder=folders[int(sub) - 1], run_api=run_api)
                    input("\nNhấn [Enter] để quay lại...")
                    break
                    
        elif choice == '3':
            try:
                folders = [f for f in os.listdir(DOWNLOAD_TV_ROOT) if os.path.isdir(os.path.join(DOWNLOAD_TV_ROOT, f))]
            except Exception as e:
                print(f"❌ Lỗi truy cập: {e}")
                input("\nNhấn [Enter] để quay lại...")
                continue
            if not folders:
                continue
                
            while True:
                clear_screen()
                print("=== CHỌN THƯ MỤC PHIM BỘ CẦN XỬ LÝ ===")
                for i, f in enumerate(folders, 1): print(f" [{i}] {f}")
                print(" [b] Quay lại")
                sub = input("Lựa chọn: ").strip()
                if sub.lower() == 'b': break
                if sub.isdigit() and 1 <= int(sub) <= len(folders):
                    auto_process_tv_shows(target_folder=folders[int(sub) - 1], run_api=run_api)
                    input("\nNhấn [Enter] để quay lại...")
                    break
        elif choice.lower() == 'b':
            break

def interactive_menu():
    while True:
        clear_screen()
        print("==================================================")
        print("   HỆ THỐNG PRE-PROCESS VẬT LÝ & ĐỐI SOÁT CLOUD")
        print("==================================================")
        print(" [1] 🚚 CHỈ ĐỒNG BỘ VẬT LÝ (Không quét lên Web)")
        print(" [2] ⚡ QUY TRÌNH TOÀN DIỆN (Đồng bộ + Quét Web tự động)")
        print(" [0] 🚪 Thoát")
        print("--------------------------------------------------")
        
        choice = input("Nhập lựa chọn của bạn (1/2/0): ").strip()
        
        if choice == '1':
            select_target_and_run(run_api=False)
        elif choice == '2':
            select_target_and_run(run_api=True)
        elif choice == '0':
            sys.exit(0)

if __name__ == "__main__":
    if "--sync-only" in sys.argv:
        print("🚀 KHỞI ĐỘNG HỆ THỐNG (CRONJOB) - CHẾ ĐỘ CHỈ ĐỒNG BỘ VẬT LÝ...")
        run_all(run_api=False)
    elif "--auto-full" in sys.argv or "--auto" in sys.argv:
        print("🚀 KHỞI ĐỘNG HỆ THỐNG (CRONJOB) - CHẾ ĐỘ TOÀN DIỆN (SYNC + WEB)...")
        run_all(run_api=True)
    else:
        interactive_menu()