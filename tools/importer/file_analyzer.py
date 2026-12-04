# Chép từ bản cũ /opt/docker-stack/HGVM/modules (giữ nguyên logic)
import re
import os
import subprocess
import json

def parse_folder_name(folder_name):
    """Bóc tách Tên tiếng Anh, Năm và TMDB ID (hoặc IMDb ID) từ tên thư mục"""
    tmdb_match = re.search(r'\{tmdb-(\d+)\}', folder_name)
    tmdb_id = tmdb_match.group(1) if tmdb_match else None

    # Bổ sung: Nếu không có mã TMDB, tự động quét tìm mã IMDb (dạng {imdb-tt1234567} hoặc imdb-tt1234567)
    if not tmdb_id:
        imdb_match = re.search(r'(?:\{imdb-|\bimdb-)?(tt\d+)\}?', folder_name, re.IGNORECASE)
        if imdb_match:
            tmdb_id = imdb_match.group(1).lower() # Lưu tạm mã tt... vào đây để tmdb_client tự quy đổi

    year_match = re.search(r'\((\d{4})\)', folder_name)
    year = int(year_match.group(1)) if year_match else None

    clean_title_en = folder_name
    if year_match:
        clean_title_en = folder_name.split('(')[0].strip()
    elif tmdb_match:
        clean_title_en = folder_name.split('{')[0].strip()
    elif 'imdb' in folder_name.lower():
        clean_title_en = re.sub(r'\{?imdb-tt\d+\}?', '', clean_title_en, flags=re.IGNORECASE).strip()
    
    clean_title_en = re.sub(r'[\-\_\.]', ' ', clean_title_en).strip()
    clean_title_en = re.sub(r'\s+', ' ', clean_title_en)

    return clean_title_en, year, tmdb_id

def analyze_audio_track(file_path):
    """Sử dụng ffprobe để phát hiện luồng thuyết minh tiếng Việt"""
    try:
        cmd = [
            'ffprobe', '-v', 'quiet', '-print_format', 'json',
            '-show_streams', file_path
        ]
        result = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        data = json.loads(result.stdout)
        
        for stream in data.get('streams', []):
            if stream.get('codec_type') == 'audio':
                tags = stream.get('tags', {})
                lang = tags.get('language', '').lower()
                title = tags.get('title', '').lower()
                
                # Khớp ngôn ngữ "vi", "vie" hoặc nhãn có chữ "thuyết minh", "vietnamese"
                if lang in ['vi', 'vie', 'vtm'] or 'viet' in lang or 'viet' in title or 'thuyết minh' in title:
                    return "Thuyết Minh"
        return "Phụ Đề"
    except Exception as e:
        print(f"⚠️ Không thể chạy ffprobe cho {os.path.basename(file_path)}: {e}")
        return "Phụ Đề" # Mặc định là phụ đề nếu gặp lỗi phân tích kĩ thuật

def get_media_properties(file_name):
    """Phân tích độ phân giải và chất lượng từ tên file thô"""
    resolution = "1080p"
    if "2160" in file_name or "4k" in file_name.lower():
        resolution = "2160p"
    elif "720" in file_name:
        resolution = "720p"
        
    quality = "WEB-DL"
    file_name_lower = file_name.lower()
    if "bluray" in file_name_lower or "remux" in file_name_lower:
        quality = "BluRay"
    elif "hdtv" in file_name_lower:
        quality = "HDTV"

    return resolution, quality
