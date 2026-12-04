# -*- coding: utf-8 -*-
"""Bước CHUẨN HOÁ sau khi nhập phim (tách từ scan_engine.py của bản cũ, giữ nguyên logic):
đổi tên thư mục/file/phụ đề theo chuẩn, tải poster/backdrop, phụ đề -> .vtt,
âm thanh tiếng Việt lên đầu + AAC, .ts -> .mkv.
Không ghi cơ sở dữ liệu nào: website HGVM Movie tự quét NAS sau mỗi lượt nhập."""
import os
import re
import json
import shutil
import subprocess

from file_analyzer import parse_folder_name, analyze_audio_track, get_media_properties
from file_handler import apply_physical_changes
from tmdb_client import fetch_movie_from_tmdb

VALID_VIDEO_EXTS = ('.mkv', '.mp4', '.ts', '.avi', '.mov', '.m4v', '.flv')


def sync_subtitle_filenames(folder_path):
    try:
        vid_files = [f for f in os.listdir(folder_path) if f.lower().endswith(VALID_VIDEO_EXTS)]
        sub_files = [f for f in os.listdir(folder_path) if f.lower().endswith(('.vtt', '.srt', '.ass', '.ssa'))]
        if not vid_files or not sub_files: return
            
        if len(vid_files) == 1:
            vid_base = os.path.splitext(vid_files[0])[0]
            for sub in sub_files:
                sub_ext = os.path.splitext(sub)[1]
                match_lang = re.search(r'(\.[a-zA-Z]{2,3})\.(vtt|srt|ass|ssa)$', sub, re.IGNORECASE)
                new_sub_name = vid_base + (match_lang.group(1) if match_lang else "") + sub_ext
                if sub != new_sub_name:
                    old_path = os.path.join(folder_path, sub)
                    new_path = os.path.join(folder_path, new_sub_name)
                    if not os.path.exists(new_path):
                        shutil.move(old_path, new_path)
                        
        elif len(vid_files) > 1:
            for vid in vid_files:
                vid_base = os.path.splitext(vid)[0]
                ep_match = re.search(r'([Ss]\d+[Ee]\d+|[Ee]\d+)', vid)
                if not ep_match: continue
                ep_str = ep_match.group(1).lower()
                
                for sub in sub_files:
                    if ep_str in sub.lower():
                        sub_ext = os.path.splitext(sub)[1]
                        match_lang = re.search(r'(\.[a-zA-Z]{2,3})\.(vtt|srt|ass|ssa)$', sub, re.IGNORECASE)
                        new_sub_name = vid_base + (match_lang.group(1) if match_lang else "") + sub_ext
                        if sub != new_sub_name:
                            old_path = os.path.join(folder_path, sub)
                            new_path = os.path.join(folder_path, new_sub_name)
                            if not os.path.exists(new_path):
                                shutil.move(old_path, new_path)
                        break
    except Exception as e:
        print(f"   -> ⚠️ Lỗi đồng bộ phụ đề: {e}")

def process_audio_subtitle(path):
    if os.path.isdir(path):
        for root, dirs, files in os.walk(path):
            sync_subtitle_filenames(root)
            for file in files:
                if file.lower().endswith(VALID_VIDEO_EXTS):
                    process_audio_subtitle(os.path.join(root, file))
        return

    video_path = path
    parent_dir = os.path.dirname(video_path)
    sync_subtitle_filenames(parent_dir)
    
    print(f"\n⚙️ BỘ LỌC MEDIA: Đang kiểm tra file...")
    base_name = os.path.splitext(os.path.basename(video_path))[0]
    vtt_path = os.path.join(parent_dir, base_name + ".vtt")
    
    if os.path.exists(vtt_path):
        print("   -> ✅ Phụ đề rời (.vtt) đã tồn tại.")
    else:
        valid_sub_exts = ('.srt', '.ass', '.ssa')
        ext_sub_files = [f for f in os.listdir(parent_dir) if f.lower().endswith(valid_sub_exts)]
        if ext_sub_files:
            target_sub = next((f for f in ext_sub_files if "vie" in f.lower() or "vi." in f.lower()), None)
            if not target_sub:
                target_sub = next((f for f in ext_sub_files if f.startswith(base_name)), ext_sub_files[0])
            sub_path = os.path.join(parent_dir, target_sub)
            try:
                subprocess.run(["ffmpeg", "-y", "-i", sub_path, vtt_path], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True)
                print("   -> ✅ Chuyển đổi phụ đề rời (.vtt) thành công!")
            except subprocess.CalledProcessError:
                if os.path.exists(vtt_path): os.remove(vtt_path)
                    
        if not os.path.exists(vtt_path):
            sub_map = "0:s:0"
            try:
                probe_out = subprocess.check_output(["ffprobe", "-v", "error", "-select_streams", "s", "-show_entries", "stream=index:stream_tags=language", "-of", "json", video_path], text=True, errors='ignore')
                for i, s in enumerate(json.loads(probe_out).get("streams", [])):
                    if s.get("tags", {}).get("language", "").lower() in ["vie", "vi"]:
                        sub_map = f"0:s:{i}"
                        break
            except Exception: pass

            try:
                subprocess.run(["ffmpeg", "-y", "-fflags", "+genpts", "-i", video_path, "-map", sub_map, "-c:s", "webvtt", vtt_path], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True)
                print("   -> ✅ Trích xuất phụ đề nhúng thành công!")
            except subprocess.CalledProcessError:
                if os.path.exists(vtt_path): os.remove(vtt_path)

    try:
        probe_out = subprocess.check_output(["ffprobe", "-v", "error", "-select_streams", "a", "-show_entries", "stream=index,codec_name:stream_tags=language,title", "-of", "json", video_path], text=True, errors='ignore')
        audio_streams = json.loads(probe_out).get("streams", [])
        total_audio_tracks = len(audio_streams)
    except Exception:
        audio_streams = []
        total_audio_tracks = 0

    if total_audio_tracks == 0: return

    viet_idx, eng_idx = None, None
    for i, s in enumerate(audio_streams):
        lang = s.get("tags", {}).get("language", "").lower()
        title = s.get("tags", {}).get("title", "").lower()
        if viet_idx is None and (lang in ["vie", "vi", "vietnamese"] or any(kw in title for kw in ["viet", "vie", "tm", "thuyet minh", "long tieng", "lt", "vi."])):
            viet_idx = i
        if eng_idx is None and (lang in ["eng", "en", "english"] or any(kw in title for kw in ["english", "eng", "en."])):
            eng_idx = i

    selected_audio_maps = []
    if total_audio_tracks == 1:
        selected_audio_maps.append(0)
    else:
        first_track = viet_idx if viet_idx is not None else 0
        selected_audio_maps.append(first_track)
        if eng_idx is not None and eng_idx != first_track:
            selected_audio_maps.append(eng_idx)
        elif first_track != 1 and total_audio_tracks > 1:
            selected_audio_maps.append(1 if first_track != 1 else 0)

    is_ts_file = video_path.lower().endswith('.ts')
    current_is_already_vie_first = (total_audio_tracks == 1) or (viet_idx is None and selected_audio_maps[0] == 0) or (viet_idx == 0)
    need_convert_codec = any(audio_streams[i].get("codec_name", "") not in ["aac", "mp3"] for i in selected_audio_maps)
    
    if is_ts_file or not current_is_already_vie_first or need_convert_codec or (len(selected_audio_maps) < total_audio_tracks):
        out_codec = "aac" if need_convert_codec else "copy"
        print("   -> 🔄 Tiến hành chuẩn hóa Âm thanh (Tối ưu kho lưu trữ)...")
        target_ext = ".mp4" if is_ts_file else os.path.splitext(video_path)[1]
        target_final_path = os.path.splitext(video_path)[0] + target_ext
        temp_path = os.path.join(parent_dir, f"_temp_{os.getpid()}_clean{target_ext}")
        
        cmd_audio = ["ffmpeg", "-y", "-err_detect", "ignore_err", "-fflags", "+genpts", "-threads", "0", "-i", video_path, "-map", "0:v:0?"]
        for m_idx in selected_audio_maps: cmd_audio.extend(["-map", f"0:a:{m_idx}?"])
        cmd_audio.extend(["-c:v", "copy"])
        if out_codec == "aac": cmd_audio.extend(["-c:a", "aac", "-ac", "2", "-b:a", "192k"])
        else: cmd_audio.extend(["-c:a", "copy"])
        cmd_audio.extend(["-disposition:a:0", "default", temp_path])

        try:
            subprocess.run(cmd_audio, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True)
            if is_ts_file and os.path.exists(video_path): os.remove(video_path)
            shutil.move(temp_path, target_final_path)
            print("   -> ✅ Xử lý chuẩn hóa thành công.")
        except subprocess.CalledProcessError:
            if os.path.exists(temp_path): os.remove(temp_path)
    else:
        print("   -> ✅ Luồng âm thanh đã chuẩn. Giữ nguyên.")
    print("-" * 50)


def api_headless_import(movie_dir_path, media_type, tmdb_id, is_update=False):
    try:

        video_files = [os.path.join(r, f) for r, d, fs in os.walk(movie_dir_path) for f in fs if f.lower().endswith(VALID_VIDEO_EXTS)]
        if not video_files: return False
            
        full_video_path = video_files[0]
        resolution, quality = get_media_properties(os.path.basename(full_video_path))
        audio_type = analyze_audio_track(full_video_path)
        
        folder_name = os.path.basename(movie_dir_path)
        parent_dir = os.path.dirname(movie_dir_path)
        title_en, year, parsed_id = parse_folder_name(folder_name)
        
        # Nhận diện Offline ID trực tiếp từ tên folder nếu hàm phân tích gốc không hỗ trợ chữ cái
        match_id = re.search(r'\{tmdb-([a-zA-Z0-9_-]+)\}', folder_name, re.IGNORECASE)
        if match_id:
            tmdb_id = match_id.group(1).strip()
        else:
            if not tmdb_id: tmdb_id = parsed_id
        if not tmdb_id: return False

        if not str(tmdb_id).isdigit():
            info_json_path = os.path.join(movie_dir_path, "info.json")
            if os.path.exists(info_json_path):
                try:
                    with open(info_json_path, 'r', encoding='utf-8') as f:
                        metadata = json.load(f)
                        metadata['tmdb_id'] = tmdb_id
                        metadata['media_type'] = media_type
                except:
                    metadata = {'title_vi': title_en, 'title_en': title_en, 'year': year, 'tmdb_id': tmdb_id, 'media_type': media_type}
            else:
                metadata = {'title_vi': title_en, 'title_en': title_en, 'year': year, 'tmdb_id': tmdb_id, 'media_type': media_type}
        else:
            metadata = fetch_movie_from_tmdb(tmdb_id, title_en, media_type=media_type)
            if not metadata: return False
            
        metadata['audio_type'] = audio_type
        if metadata.get('title_vi'): metadata['title_vi'] = re.sub(r'[\'":?*<>|/\\;]', '', metadata['title_vi']).strip()
        if metadata.get('title_en'): metadata['title_en'] = re.sub(r'[\'":?*<>|/\\;]', '', metadata['title_en']).strip()

        new_video_path, poster_local, backdrop_local = apply_physical_changes(parent_dir, folder_name, metadata, resolution, quality)
        target_sync = new_video_path if os.path.isdir(new_video_path) else os.path.dirname(new_video_path)
        sync_subtitle_filenames(target_sync)
        
        metadata['poster_local_path'] = poster_local
        metadata['backdrop_local_path'] = backdrop_local

        process_audio_subtitle(new_video_path)
        print(f"    [API] ✨ Đã chuẩn hoá xong: \"{metadata.get('title_vi', '')}\"")
        return True
    except Exception as e:
        print(f"    [API] ❌ Lỗi xử lý ngầm: {e}")
        return False
