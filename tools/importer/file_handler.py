# Chép từ bản cũ /opt/docker-stack/HGVM/modules (giữ nguyên logic)
import os
import urllib.request
import json
import re

def download_asset(url_path, save_path):
    """Tải ảnh chất lượng cao từ TMDB CDN"""
    if not url_path:
        return False
    base_url = "https://image.tmdb.org/t/p/original"
    try:
        req = urllib.request.Request(f"{base_url}{url_path}", headers={'User-Agent': 'Mozilla/5.0'})
        with urllib.request.urlopen(req, timeout=5) as response:
            with open(save_path, 'wb') as out_file:
                out_file.write(response.read())
        return True
    except Exception as e:
        print(f"⚠️ Không thể tải ảnh {url_path}: {e}")
        return False

def extract_episode_code(filename):
    """
    Trích xuất ký hiệu tập phim (SxxExx hoặc Exx hoặc Episode xx) từ tên file.
    Ví dụ: 'Luat.Su.Bong.Ma.S01E05.1080p.mkv' -> 'S01E05'
           'Phantom.Lawyer.Ep02.mkv' -> 'E02'
    """
    # Loại bỏ ngoặc tròn/ngoặc vuông (chứa Năm hoặc độ phân giải) để không bắt nhầm
    clean_filename = re.sub(r'\(.*?\)|\[.*?\]|\{.*?\}', '', filename)

    # Tìm dạng S01E01, s1e12, S01.E02... (Sử dụng chốt đầu cuối để không lẫn vào chữ khác)
    match_s_e = re.search(r'(?<![a-zA-Z])[Ss](\d+)[._\s]*[Ee](\d+)(?!\d)', clean_filename)
    if match_s_e:
        return f"S{int(match_s_e.group(1)):02d}E{int(match_s_e.group(2)):02d}"
        
    # Tìm dạng E01, Ep01, EP_01, Episode 01... (Chỉ bắt 1-3 chữ số, đứng độc lập)
    match_ep = re.search(r'(?<![a-zA-Z])(?:[Ee][Pp]?[_.-]?|Episode\s*)(\d{1,3})(?!\d)', clean_filename, re.IGNORECASE)
    if match_ep:
        return f"E{int(match_ep.group(1)):02d}"
        
    return ""

def apply_physical_changes(parent_dir, current_folder_name, metadata, resolution, quality):
    """
    Thực thi chuẩn hóa thư mục, đổi tên TOÀN BỘ các tập phim (đối với TV Show) 
    hoặc file phim lẻ đơn lẻ, đồng bộ cả phụ đề rời tương ứng.
    """
    current_path = os.path.join(parent_dir, current_folder_name)
    media_type = metadata.get('media_type', 'movie')
    
    # 1. Định hình và đổi tên thư mục cha
    new_folder_name = f"{metadata['title_en']} ({metadata['year']}) {{tmdb-{metadata['tmdb_id']}}}"
    new_path = os.path.join(parent_dir, new_folder_name)
    
    if current_path != new_path:
        os.rename(current_path, new_path)
        print(f"-> Đã chuẩn hóa tên thư mục: {new_folder_name}")
        
    # BỔ SUNG ĐẦY ĐỦ CÁC ĐỊNH DẠNG VIDEO VA PHỤ ĐỀ HỢP LỆ
    video_extensions = ('.mkv', '.mp4', '.ts', '.avi', '.mov', '.m4v', '.flv')
    subtitle_extensions = ('.srt', '.ass', '.vtt', '.ssa')
    
    # 2. PHÂN NHÁNH XỬ LÝ ĐỔI TÊN FILE VẬT LÝ
    if media_type == 'tv':
        # ---------- KỊCH BẢN CHO PHIM BỘ (TV SHOW) ----------
        all_files = os.listdir(new_path)
        
        # Bước A: Đổi tên toàn bộ các file video tập phim
        for filename in all_files:
            if filename.lower().endswith(video_extensions):
                old_file_path = os.path.join(new_path, filename)
                file_ext = os.path.splitext(filename)[1]
                
                # Trích xuất mã tập (Ví dụ: S01E01)
                ep_code = extract_episode_code(filename)
                
                # Tạo tên mới chuẩn cho tập phim bộ
                if ep_code:
                    new_filename = f"[{metadata['title_vi']}] - {ep_code} - {{{resolution}}} {{{quality}}}{file_ext}"
                else:
                    # Fallback nếu không quét được tập phim, giữ lại tên gốc của file kèm hậu tố mới
                    name_without_ext = os.path.splitext(filename)[0]
                    new_filename = f"[{metadata['title_vi']}] - {name_without_ext} - {{{resolution}}} {{{quality}}}{file_ext}"
                    
                new_file_path = os.path.join(new_path, new_filename)
                if old_file_path != new_file_path:
                    os.rename(old_file_path, new_file_path)
                    print(f"  └─> Đã chuẩn hóa tập phim: {new_filename}")
                    
        # Bước B: Đọc lại thư mục để đổi tên file phụ đề tương ứng theo file video mới
        # (Để khớp phụ đề chính xác nhất, ta tìm file phụ đề có cùng mã tập 'ep_code' với file video đã đổi tên)
        updated_files = os.listdir(new_path)
        video_files = [f for f in updated_files if f.lower().endswith(video_extensions)]
        sub_files = [f for f in updated_files if f.lower().endswith(subtitle_extensions)]
        
        for sub_file in sub_files:
            sub_ep = extract_episode_code(sub_file)
            if not sub_ep:
                continue
                
            # Tìm file video đã đổi tên có cùng mã tập phim bộ
            matching_video = None
            for vid_file in video_files:
                if sub_ep in vid_file:
                    matching_video = vid_file
                    break
                    
            if matching_video:
                video_name_base = os.path.splitext(matching_video)[0]
                sub_parts = sub_file.split('.')
                
                # Giữ lại nhãn ngôn ngữ nếu có (Ví dụ: .vi.srt)
                full_sub_ext = f".{sub_parts[-2]}.{sub_parts[-1]}" if len(sub_parts) > 2 else f".{sub_parts[-1]}"
                
                old_sub_path = os.path.join(new_path, sub_file)
                new_sub_name = f"{video_name_base}{full_sub_ext}"
                new_sub_path = os.path.join(new_path, new_sub_name)
                
                if old_sub_path != new_sub_path:
                    os.rename(old_sub_path, new_sub_path)
                    print(f"  └─> Đã khớp phụ đề tập {sub_ep}: {new_sub_name}")
                    
        # Trả về đường dẫn thư mục phim bộ để lưu Database
        main_video_return_path = new_path 

    else:
        # ---------- KỊCH BẢN CHO PHIM LẺ (MOVIE) ----------
        files = [f for f in os.listdir(new_path) if f.lower().endswith(video_extensions)]
        if not files:
            raise FileNotFoundError("Không tìm thấy file video chính trong thư mục!")
            
        old_video_name = files[0]
        file_ext = os.path.splitext(old_video_name)[1]
        
        new_video_name_base = f"[{metadata['title_vi']}] {{{resolution}}} {{{quality}}}"
        new_video_name = f"{new_video_name_base}{file_ext}"
        
        old_video_path = os.path.join(new_path, old_video_name)
        new_video_path = os.path.join(new_path, new_video_name)
        
        if old_video_path != new_video_path:
            os.rename(old_video_path, new_video_path)
            print(f"-> Đã đổi tên file video sang: {new_video_name}")
            
        # Đổi tên phụ đề rời cho Phim Lẻ
        all_files = os.listdir(new_path)
        for filename in all_files:
            if filename.lower().endswith(subtitle_extensions):
                parts = filename.split('.')
                full_ext = f".{parts[-2]}.{parts[-1]}" if len(parts) > 2 else f".{parts[-1]}"
                
                old_sub_path = os.path.join(new_path, filename)
                new_sub_name = f"{new_video_name_base}{full_ext}"
                new_sub_path = os.path.join(new_path, new_sub_name)
                
                if old_sub_path != new_sub_path:
                    os.rename(old_sub_path, new_sub_path)
                    print(f"-> Đã chuẩn hóa phụ đề rời: {new_sub_name}")
                    
        main_video_return_path = new_video_path

    # 3. TẢI ẢNH BÌA & BACKGROUND OFFLINE
    poster_local = os.path.join(new_path, "poster.jpg")
    backdrop_local = os.path.join(new_path, "backdrop.jpg")
    
    download_asset(metadata['poster_path'], poster_local)
    download_asset(metadata['backdrop_path'], backdrop_local)
    
    # 4. GHI FILE TRUY XUẤT NHANH OFFLINE INFO.JSON
    info_json_path = os.path.join(new_path, "info.json")
    metadata_clean = metadata.copy()
    metadata_clean.pop('poster_path', None)
    metadata_clean.pop('backdrop_path', None)
    
    with open(info_json_path, 'w', encoding='utf-8') as f:
        json.dump(metadata_clean, f, ensure_ascii=False, indent=4)
        
    return main_video_return_path, "poster.jpg", "backdrop.jpg"
