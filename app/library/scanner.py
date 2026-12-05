"""Quét thư viện (chỉ đọc NAS): nhận diện phim/mùa/tập/file, metadata, ffprobe, phát hiện file mất.

Các pha: walk -> enrich (TMDB) -> probe (ffprobe) -> missing (chỉ khi quét đầy đủ) -> merge.
"""
import hashlib
import json
import logging
import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from .. import config, db, security
from . import genres, images, parse, probe, thumbs, titles, tmdb, translate, wishes

log = logging.getLogger("hgvm.scan")
RE_SEASON_DIR = re.compile(r"(?:season|mùa|mua|phần|phan|s)[ ._-]*(\d{1,2})$", re.I)


class ScanBusy(Exception):
    pass


def _jload(s, default):
    try:
        return json.loads(s) if s else default
    except Exception:
        return default


def search_text(t):
    parts = [t.get("title_vi"), t.get("title_en"), t.get("original_title"), str(t.get("year") or "")]
    parts += _jload(t.get("directors"), []) if isinstance(t.get("directors"), str) else (t.get("directors") or [])
    cast = _jload(t.get("cast"), []) if isinstance(t.get("cast"), str) else (t.get("cast") or [])
    parts += [c.get("name") for c in cast if isinstance(c, dict)]
    return security.fold(" ".join(p for p in parts if p))


_GENERIC_EP = re.compile(r"^\s*(episode|ep\.?|tập|tap)\s*\d+\s*$", re.I)


def _ep_name(name):
    """Tên tập kiểu "Episode 5" của TMDB -> None để giao diện hiện "Tập 5"."""
    return None if not name or _GENERIC_EP.match(name) else name


def _placeholder(text):
    """Chuỗi giữ chỗ script tải phim ghi khi TMDB chưa có tóm tắt -> coi như trống."""
    t = (text or "").strip().lower().rstrip(".")
    return not t or t in ("chưa có tóm tắt nội dung", "chưa có tóm tắt", "đang cập nhật", "no overview", "n/a") \
        or translate.junk(t)


class Scanner:
    def __init__(self):
        self.queued = None
        self.lock = threading.Lock()
        self.progress = {"running": False}
        self._cats = {}
        self._fallback = {}

    # ---------- điều phối ----------
    def start(self, mode="quick", only=None, user_id=None):
        """Chạy nền. only = (root_key, rel_dir) để quét một thư mục phim."""
        if self.progress.get("running"):
            raise ScanBusy("Đang quét, vui lòng đợi")
        self.queued = None if mode == "full" else self.queued
        th = threading.Thread(target=self.run, args=(mode, only), daemon=True, name="scan")
        th.start()
        return True

    def run(self, mode="quick", only=None):
        if not self.lock.acquire(blocking=False):
            raise ScanBusy("Đang quét")
        scan_id = None
        try:
            self.progress = {"running": True, "mode": mode, "phase": "walk", "done": 0, "total": 0,
                             "started_at": time.time(), "stats": {"titles_new": 0, "files_new": 0, "files_changed": 0,
                                                                  "files_missing": 0, "probed": 0, "enriched": 0,
                                                                  "errors": [], "unmapped_folders": [], "unavailable_roots": []}}
            scan_id = db.x("INSERT INTO scans(started_at,mode,status) VALUES(?,?,?)", (db.now(), mode, "running")).lastrowid
            self._load_categories()
            self.seen_files = set()
            self.walked_roots = set()
            self.walk_errors = 0
            self.touched_titles = set()
            self.new_titles, self.new_eps = [], {}
            if only:
                self._scan_single(*only)
            else:
                self._walk(full=(mode == "full"))
            self.progress["phase"] = "enrich"
            self._enrich(force=False)
            self.progress["phase"] = "probe"
            self._probe_pending()
            # quét nhanh cũng biết mọi file còn tồn tại (kể cả thư mục không đổi) -> phát hiện được thư mục phim
            # bị xoá hẳn; chỉ làm khi lượt duyệt không gặp lỗi đọc NAS để không đánh dấu nhầm
            if not only and (mode == "full" or not self.walk_errors):
                self.progress["phase"] = "missing"
                self._mark_missing()
            self.progress["phase"] = "merge"
            self._merge_duplicates()
            self._refresh_latest()
            try:
                wishes.fulfill()  # yêu cầu phim đã có phim -> "Đã có"
            except Exception:  # noqa
                log.exception("fulfill requests")
            db.x("UPDATE scans SET finished_at=?, status=?, stats=? WHERE id=?",
                 (db.now(), "done", json.dumps(self.progress["stats"], ensure_ascii=False), scan_id))
            self._notify_new()
        except Exception as e:  # noqa
            log.exception("scan failed")
            self.progress["stats"]["errors"].append(str(e))
            if scan_id:
                db.x("UPDATE scans SET finished_at=?, status=?, error=?, stats=? WHERE id=?",
                     (db.now(), "error", str(e), json.dumps(self.progress["stats"], ensure_ascii=False), scan_id))
        finally:
            self.progress["running"] = False
            self.progress["finished_at"] = time.time()
            self.lock.release()
            queued, self.queued = getattr(self, "queued", None), None
            if queued:  # lượt quét đầy đủ được yêu cầu trong lúc đang quét
                threading.Thread(target=self.run, args=(queued, None), daemon=True, name="scan").start()
            translate.kick()  # dịch tóm tắt mới (nếu bật)
            thumbs.kick()     # ảnh thu nhỏ cho tập mới

    def _err(self, msg):
        errs = self.progress["stats"]["errors"]
        if len(errs) < 200:
            errs.append(msg)
        log.warning(msg)

    # ---------- danh mục ----------
    def _load_categories(self):
        self._cats, self._fallback = {}, {}
        for c in db.q("SELECT id, kind, slug, folders FROM categories"):
            for f in _jload(c["folders"], []):
                self._cats[(c["kind"], f.lower())] = c["id"]
            if c["slug"] in ("tong-hop", "khac"):
                self._fallback[c["kind"]] = c["id"]

    def _other_kind(self, kind, folder):
        """Thư mục danh mục chỉ khai báo cho loại kia (cùng gốc Media chứa cả phim lẻ lẫn phim bộ) -> bỏ qua ở loại này."""
        f = folder.lower()
        other = "tv" if kind == "movie" else "movie"
        return (kind, f) not in self._cats and (other, f) in self._cats

    def _category_for(self, kind, folder):
        cid = self._cats.get((kind, folder.lower()))
        if cid is None:
            un = self.progress["stats"]["unmapped_folders"]
            tag = f"{kind}:{folder}"
            if tag not in un:
                un.append(tag)
            cid = self._fallback.get(kind)
        return cid

    # ---------- pha 1: duyệt thư mục ----------
    def _walk(self, full):
        dir_state = {(r["root_key"], r["rel_dir"]): r["mtime"] for r in db.q("SELECT * FROM dir_state")}
        for kind in ("movie", "tv"):
            for root_key, root_abs, sub in config.settings.library_dirs(kind):
                base = os.path.join(root_abs, sub)
                try:
                    cat_entries = [e for e in os.scandir(base) if e.is_dir()]
                except OSError as e:
                    self.progress["stats"]["unavailable_roots"].append(f"{root_key}:{sub} ({e.strerror})")
                    continue
                if not cat_entries:
                    self.progress["stats"]["unavailable_roots"].append(f"{root_key}:{sub} (trống – NAS chưa mount?)")
                    continue
                self.walked_roots.add((kind, root_key, sub))
                for ce in sorted(cat_entries, key=lambda e: e.name):
                    if ce.name.lower() in parse.SKIP_DIRS or ce.name.startswith("."):
                        continue
                    if self._other_kind(kind, ce.name):   # vd. Media/Phim-Bo là phim bộ, Media/Video là phim lẻ
                        continue
                    cat_id = self._category_for(kind, ce.name)
                    try:
                        entries = list(os.scandir(ce.path))
                    except OSError as e:
                        self.walk_errors += 1
                        self._err(f"Không đọc được {ce.path}: {e}")
                        continue
                    for e in sorted(entries, key=lambda e: e.name):
                        try:
                            if e.is_dir():
                                if e.name.lower() in parse.SKIP_DIRS or e.name.startswith("."):
                                    continue
                                if parse.is_part_dir(e.name):
                                    for e2 in sorted(os.scandir(e.path), key=lambda x: x.name):
                                        if e2.is_dir() and e2.name.lower() not in parse.SKIP_DIRS and not e2.name.startswith("."):
                                            self._title_dir(kind, root_key, root_abs, cat_id, e2.path, full, dir_state)
                                else:
                                    self._title_dir(kind, root_key, root_abs, cat_id, e.path, full, dir_state)
                            elif e.is_file() and parse.is_video(e.name) and kind == "movie":
                                self._loose_file(root_key, root_abs, cat_id, e.path)
                        except OSError as ex:
                            self.walk_errors += 1
                            self._err(f"Lỗi đọc {e.path}: {ex}")

    def _notify_new(self):
        """Telegram: phim mới / tập mới của lượt quét này (bỏ qua lượt quét đầu tiên của thư viện trống)."""
        try:
            new_t = list(dict.fromkeys(getattr(self, "new_titles", [])))
            new_e = {k: v for k, v in getattr(self, "new_eps", {}).items() if k not in set(new_t)}
            if not new_t and not new_e:
                return
            if len(new_t) > 300:  # lượt quét đầu tiên / quét lại toàn bộ – không báo
                return
            def name(tid):
                r = db.q1("SELECT title_vi, title_en, year, status FROM titles WHERE id=?", (tid,))
                if not r or r["status"] == "hidden":
                    return None
                return f"{r['title_vi'] or r['title_en'] or '?'}" + (f" ({r['year']})" if r["year"] else "") + \
                    (" – cần xác nhận" if r["status"] == "review" else "")
            lines = []
            tn = [n for n in (name(t) for t in new_t) if n]
            if tn:
                lines.append(f"🎬 {len(tn)} phim mới:")
                lines += [f"• {n}" for n in tn[:15]] + ([f"… và {len(tn) - 15} phim khác"] if len(tn) > 15 else [])
            en = [(name(t), c) for t, c in new_e.items()]
            en = [(n, c) for n, c in en if n]
            if en:
                lines.append(f"📺 Tập mới ({sum(c for _, c in en)} tập):")
                lines += [f"• {n}: +{c} tập" for n, c in en[:15]] + ([f"… và {len(en) - 15} phim bộ khác"] if len(en) > 15 else [])
            if lines:
                from .. import notify
                notify.send("new_titles", "\n".join(lines))
        except Exception:  # noqa
            log.exception("notify new titles")

    def _scan_single(self, root_key, rel_dir):
        root_abs = config.settings.roots.get(root_key)
        if not root_abs:
            raise ValueError("Gốc thư viện không tồn tại")
        path = os.path.normpath(os.path.join(root_abs, rel_dir))
        if not path.startswith(os.path.normpath(root_abs) + os.sep):
            raise ValueError("Đường dẫn không hợp lệ")
        # xác định kind + danh mục theo vị trí
        for kind in ("movie", "tv"):
            for rk, ra, sub in config.settings.library_dirs(kind):
                base = os.path.normpath(os.path.join(ra, sub))
                if rk == root_key and path.startswith(base + os.sep):
                    parts = os.path.relpath(path, base).split(os.sep)
                    if not hasattr(self, "_cats"):
                        self._load_categories()
                    if self._other_kind(kind, parts[0]):
                        continue
                    cat_id = self._category_for(kind, parts[0])
                    if os.path.isdir(path) and len(parts) >= 2:
                        if len(parts) == 2 and parse.is_part_dir(parts[1]):
                            for e2 in os.scandir(path):
                                if e2.is_dir():
                                    self._title_dir(kind, root_key, root_abs, cat_id, e2.path, True, {})
                        else:
                            title_path = os.path.join(base, *parts[:3] if parse.is_part_dir(parts[1]) else parts[:2])
                            self._title_dir(kind, root_key, root_abs, cat_id, title_path, True, {})
                    elif os.path.isdir(path) and len(parts) == 1:
                        self._load_categories()
                        for e in os.scandir(path):
                            if e.is_dir():
                                if parse.is_part_dir(e.name):
                                    for e2 in os.scandir(e.path):
                                        if e2.is_dir():
                                            self._title_dir(kind, root_key, root_abs, cat_id, e2.path, True, {})
                                else:
                                    self._title_dir(kind, root_key, root_abs, cat_id, e.path, True, {})
                    return
        raise ValueError("Thư mục không nằm trong thư viện đã cấu hình")

    def _list_title_dir(self, path, depth=0):
        vids, subs, other = [], [], {}
        for e in os.scandir(path):
            if e.name.startswith("."):
                continue
            if e.is_dir():
                if depth < 2 and e.name.lower() not in parse.SKIP_DIRS:
                    v2, s2, _ = self._list_title_dir(e.path, depth + 1)
                    vids += v2
                    subs += s2
            elif e.is_file():
                n = e.name.lower()
                if parse.is_video(e.name):
                    st = e.stat()
                    vids.append((e.path, st.st_size, int(st.st_mtime)))
                elif parse.is_sub(e.name):
                    subs.append(e.path)
                elif depth == 0 and n in ("info.json", "poster.jpg", "poster.png", "backdrop.jpg", "fanart.jpg", "folder.jpg", "logo.png"):
                    other[n] = (e.path, int(e.stat().st_mtime))
        return vids, subs, other

    def _title_dir(self, kind, root_key, root_abs, cat_id, path, full, dir_state):
        rel_dir = os.path.relpath(path, root_abs)
        mtime = os.stat(path).st_mtime
        key = (root_key, rel_dir)
        self.progress["done"] += 1
        self.progress["current"] = rel_dir
        pre = rel_dir + os.sep
        hi = db.prefix_hi(pre)   # truy vấn khoảng dùng chỉ mục (substr quét cả bảng files: ~11 ms x mỗi thư mục)
        existing = db.q1("SELECT id FROM files WHERE root_key=? AND rel_path>=? AND rel_path<? LIMIT 1", (root_key, pre, hi))
        if not full and dir_state.get(key) == mtime and existing:
            # thư mục không đổi: coi như mọi file vẫn còn
            for r in db.q("SELECT id FROM files WHERE root_key=? AND rel_path>=? AND rel_path<?", (root_key, pre, hi)):
                self.seen_files.add(r["id"])
            return
        vids, subs, other = self._list_title_dir(path)
        if not vids:
            if existing:  # trước có video, nay đã xoá hết -> đánh dấu mất (còn thời gian ân hạn trước khi xoá khỏi DB)
                now = db.now()
                for r in db.q("SELECT id FROM files WHERE root_key=? AND rel_path>=? AND rel_path<? AND status='active'",
                              (root_key, pre, hi)):
                    db.x("UPDATE files SET status='missing', missing_since=? WHERE id=?", (now, r["id"]))
                    self.progress["stats"]["files_missing"] += 1
                db.x("""UPDATE titles SET status='missing', missing_since=? WHERE status IN ('active','review','hidden') AND
                        NOT EXISTS (SELECT 1 FROM files f WHERE f.title_id=titles.id AND f.status='active')""", (now,))
            return  # thư mục rỗng / đang tải
        info = {}
        if "info.json" in other:
            try:
                with open(other["info.json"][0], encoding="utf-8") as f:
                    info = json.load(f) or {}
            except Exception as e:
                self._err(f"info.json lỗi ở {rel_dir}: {e}")
        title_id = self._upsert_title(kind, root_key, rel_dir, os.path.basename(path), cat_id, info, other)
        self._upsert_files(kind, title_id, root_key, root_abs, path, vids, subs)
        db.x("INSERT INTO dir_state(root_key,rel_dir,mtime) VALUES(?,?,?) ON CONFLICT(root_key,rel_dir) DO UPDATE SET mtime=excluded.mtime",
             (root_key, rel_dir, mtime))

    def _loose_file(self, root_key, root_abs, cat_id, path):
        """File video nằm trực tiếp trong thư mục danh mục: coi như một phim riêng."""
        rel = os.path.relpath(path, root_abs)
        st = os.stat(path)
        name = os.path.splitext(os.path.basename(path))[0]
        title_id = self._upsert_title("movie", root_key, rel, name, cat_id, {}, {})
        self._upsert_files("movie", title_id, root_key, root_abs, os.path.dirname(path), [(path, st.st_size, int(st.st_mtime))], [], single=True)

    # ---------- phim ----------
    def _upsert_title(self, kind, root_key, rel_dir, dirname, cat_id, info, other):
        pf = parse.parse_folder(dirname)
        ext_id = pf["ext_id"] or ("dir-" + hashlib.sha1(f"{root_key}/{rel_dir}".encode()).hexdigest()[:12])
        tmdb_id = int(ext_id) if ext_id.isdigit() else None
        now = db.now()
        r = db.q1("SELECT * FROM titles WHERE kind=? AND ext_id=?", (kind, ext_id))
        meta = self._meta_from_info(info, pf, kind)
        if r is None:
            tid = security.rand_id("m" if kind == "movie" else "t")
            status = "active" if pf["ext_id"] else "review"
            row = {"id": tid, "kind": kind, "ext_id": ext_id, "tmdb_id": tmdb_id, "category_id": cat_id,
                   "root_key": root_key, "rel_dir": rel_dir, "status": status, "added_at": now, "updated_at": now,
                   "meta_source": "info" if info else "folder", **meta}
            row["search"] = search_text(row)
            cols = ",".join(row)
            db.x(f"INSERT INTO titles({cols}) VALUES({','.join('?' * len(row))})", tuple(row.values()))
            self.progress["stats"]["titles_new"] += 1
            if hasattr(self, "new_titles"):
                self.new_titles.append(tid)
        else:
            tid = r["id"]
            upd = {"category_id": cat_id, "root_key": root_key, "rel_dir": rel_dir, "missing_since": None}
            if r["status"] == "missing":
                upd["status"] = "active" if pf["ext_id"] else "review"
            if not r["meta_locked"] and r["meta_source"] in ("info", "folder"):
                upd.update(meta)
                upd["meta_source"] = "info" if info else "folder"
            if upd:
                merged = {**dict(r), **upd}
                upd["search"] = search_text(merged)
                upd["updated_at"] = now
                sets = ",".join(f"{k}=?" for k in upd)
                db.x(f"UPDATE titles SET {sets} WHERE id=?", (*upd.values(), tid))
        self.touched_titles.add(tid)
        # ảnh có sẵn trong thư mục
        for kind_img, names in (("poster", ("poster.jpg", "poster.png", "folder.jpg")), ("backdrop", ("backdrop.jpg", "fanart.jpg")), ("logo", ("logo.png",))):
            src = next((other[n] for n in names if n in other), None)
            if not src:
                continue
            marker = f"local:{src[1]}"
            cur = db.q1(f"SELECT {kind_img} FROM titles WHERE id=?", (tid,))[0]
            if cur != marker and (not cur or cur.startswith(("local:", "frame:")) or not images.has(tid, kind_img)):
                if images.store(tid, kind_img, src[0]):
                    db.x(f"UPDATE titles SET {kind_img}=? WHERE id=?", (marker, tid))
        return tid

    @staticmethod
    def _meta_from_info(info, pf, kind=None):
        def lst(v):
            if isinstance(v, list):
                return v
            if isinstance(v, str) and v.strip():
                return [x.strip() for x in v.split(",") if x.strip()]
            return []

        year = info.get("year") or pf["year"]
        try:
            year = int(str(year)[:4]) if year else None
        except ValueError:
            year = None
        def people(v):
            """info.json có thể ghi danh sách tên, chuỗi "a, b", list dict, hoặc chuỗi JSON của list dict."""
            if isinstance(v, str) and v.strip()[:1] in ("[", "{"):
                try:
                    v = json.loads(v)
                except ValueError:
                    pass
            if isinstance(v, dict):
                v = [v]
            out = []
            for x in (v if isinstance(v, list) else lst(v)):
                if isinstance(x, str) and x.strip():
                    out.append({"name": x.strip()})
                elif isinstance(x, dict) and (x.get("name") or "").strip():
                    p = x.get("profile") or x.get("profile_path")
                    out.append({"name": x["name"].strip(), "character": x.get("character") or None,
                                "job": x.get("job"), "profile": p if isinstance(p, str) and p.startswith("/") else None})
            return out

        cast = [{k: c.get(k) for k in ("name", "character", "profile")} for c in people(info.get("cast") or info.get("cast_members"))][:15]
        crew = people(info.get("director") or info.get("directors") or info.get("created_by"))
        directors = [c["name"] for c in crew if (c.get("job") or "Director") in ("Director", "Creator", "Đạo diễn")][:3] or [c["name"] for c in crew][:3]
        countries = lst(info.get("country") or info.get("origin_country") or info.get("countries"))
        rating = info.get("rating")
        try:
            rating = float(rating) if rating not in (None, "") else None
        except (TypeError, ValueError):
            rating = None
        return {
            "title_vi": titles.pick_vi({"title_vi": info.get("title_vi") or info.get("title") or pf["title"],
                                        "title_en": info.get("title_en") or pf["title"], "original_title": info.get("original_title"),
                                        "year": year, "kind": kind or info.get("media_type")}),
            "title_en": info.get("title_en") or pf["title"],
            "original_title": info.get("original_title"),
            "year": year,
            "overview": translate.localize(None if _placeholder(info.get("overview")) else info.get("overview")),
            "genres": json.dumps(genres.normalize(info.get("genres")), ensure_ascii=False),  # list/JSON/"a, b"/list dict
            "countries": json.dumps(countries),
            "rating": rating,
            "runtime": info.get("runtime") if isinstance(info.get("runtime"), int) else None,
            "directors": json.dumps(directors, ensure_ascii=False),
            "cast": json.dumps(cast, ensure_ascii=False),
        }

    # ---------- file / tập ----------
    def _upsert_files(self, kind, title_id, root_key, root_abs, title_path, vids, subs, single=False):
        now = db.now()
        sub_by_dir = {}
        for s in subs:
            sub_by_dir.setdefault(os.path.dirname(s), []).append(s)
        vids_by_dir = {}
        for v in vids:
            vids_by_dir.setdefault(os.path.dirname(v[0]), []).append(v)
        extra_ep = 1000
        listed = set()
        for path, size, mtime in sorted(vids):
            rel = os.path.relpath(path, root_abs)
            # ngày thêm = lúc file được chép lên NAS (mtime), không phải lúc bộ quét thấy lần đầu
            # (lần quét đầu tiên thấy cả thư viện cùng lúc -> phim nào cũng thành "Mới")
            added = min(now, mtime) if mtime and mtime > 0 else now
            listed.add(rel)
            name = os.path.basename(path)
            stem = os.path.splitext(name)[0]
            res, src = parse.quality_of(name)
            episode_id = None
            if kind == "tv":
                season, ep = parse.parse_episode(name)
                if season is None:
                    pm = RE_SEASON_DIR.search(os.path.basename(os.path.dirname(path)))
                    season = int(pm.group(1)) if pm and os.path.dirname(path) != title_path else 1
                if ep is None:
                    season, ep = 0, extra_ep
                    extra_ep += 1
                e = db.q1("SELECT id FROM episodes WHERE title_id=? AND season=? AND episode=?", (title_id, season, ep))
                if e:
                    episode_id = e["id"]
                else:
                    episode_id = security.rand_id("e")
                    db.x("INSERT INTO episodes(id,title_id,season,episode,name,added_at) VALUES(?,?,?,?,?,?)",
                         (episode_id, title_id, season, ep, None if season else stem, added))
                    if hasattr(self, "new_eps"):
                        self.new_eps[title_id] = self.new_eps.get(title_id, 0) + 1
            # phụ đề rời: cùng tên gốc, hoặc thư mục chỉ có 1 video
            side = []
            dir_subs = sub_by_dir.get(os.path.dirname(path), [])
            only_one = len(vids_by_dir.get(os.path.dirname(path), [])) == 1
            for sp in sorted(dir_subs):
                sn = os.path.basename(sp)
                if sn.startswith(stem) or (only_one and not single):
                    lang, forced = parse.sub_lang(sn)
                    machine = bool(re.search(r"\.vi\.mt\.(vtt|srt|ass|ssa)$", sn, re.I))   # bản dịch máy HGVM (app/subnas.py)
                    if machine:
                        lang, forced = "vi", False
                    side.append({"kind": "file", "rel": os.path.relpath(sp, root_abs), "lang": lang, "forced": forced,
                                 "fmt": os.path.splitext(sn)[1][1:].lower(), **({"machine": True} if machine else {})})
            f = db.q1("SELECT id, size, mtime, subs, title_id, status FROM files WHERE root_key=? AND rel_path=?", (root_key, rel))
            if f:
                fid = f["id"]
                emb = [s for s in _jload(f["subs"], []) if s.get("kind") == "emb"]
                changed = f["size"] != size or f["mtime"] != mtime
                db.x("""UPDATE files SET title_id=?, episode_id=?, size=?, mtime=?, quality=?, source=?, subs=?, status='active',
                        missing_since=NULL, probed_at=CASE WHEN ? THEN NULL ELSE probed_at END,
                        vi_burn=CASE WHEN ? THEN NULL ELSE vi_burn END, vi_probe=CASE WHEN ? THEN NULL ELSE vi_probe END WHERE id=?""",
                     (title_id, episode_id, size, mtime, res, src, json.dumps(side + emb, ensure_ascii=False), int(changed),
                      int(changed), int(changed), fid))
                if changed:
                    self.progress["stats"]["files_changed"] += 1
            else:
                fid = security.rand_id("f")
                db.x("""INSERT INTO files(id,title_id,episode_id,root_key,rel_path,size,mtime,quality,source,subs,added_at)
                        VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                     (fid, title_id, episode_id, root_key, rel, size, mtime, res, src, json.dumps(side, ensure_ascii=False), added))
                self.progress["stats"]["files_new"] += 1
            self.seen_files.add(fid)
        # file của phim này nằm trong thư mục nhưng không còn trên đĩa
        if not single:
            pre = os.path.relpath(title_path, root_abs) + os.sep
            for r in db.q("SELECT id, rel_path FROM files WHERE root_key=? AND rel_path>=? AND rel_path<? AND status='active'",
                          (root_key, pre, db.prefix_hi(pre))):
                if r["rel_path"] not in listed:
                    db.x("UPDATE files SET status='missing', missing_since=? WHERE id=?", (now, r["id"]))
                    self.progress["stats"]["files_missing"] += 1

    # ---------- pha 2: TMDB ----------
    def _enrich(self, force=False, only_ids=None):
        if not tmdb.enabled():
            return
        cutoff = db.now() - 30 * 86400
        if only_ids:
            rows = db.q(f"SELECT * FROM titles WHERE id IN ({','.join('?' * len(only_ids))})", tuple(only_ids))
        else:
            rows = db.q("""SELECT * FROM titles WHERE meta_locked=0 AND status IN ('active','review') AND
                           (tmdb_fetched_at IS NULL OR tmdb_fetched_at < ?
                            -- có mã TMDB nhưng thông tin còn lấy từ info.json: thử lại mỗi ngày, không phải mỗi lượt quét
                            -- (mã bị TMDB gỡ -> trước đây báo "Không tìm thấy" ở mọi lượt quét nhanh)
                            OR (tmdb_id IS NOT NULL AND meta_source<>'tmdb' AND tmdb_fetched_at < ?)
                            -- có mã TMDB mà vẫn thiếu tóm tắt: thử lại mỗi ngày (TMDB có thể vừa được bổ sung)
                            OR (tmdb_id IS NOT NULL AND (overview IS NULL OR trim(overview)='') AND tmdb_fetched_at < ?))""",
                        (cutoff, db.now() - 86400, db.now() - 86400))
        self.progress["total"] = len(rows)
        conn_fail = 0
        for i, t in enumerate(rows):
            self.progress["done"] = i
            self.progress["current"] = t["title_vi"]
            try:
                if t["tmdb_id"] is None:
                    if t["ext_id"].startswith("dir-") and t["status"] == "review":
                        self._auto_match(t)
                    db.x("UPDATE titles SET tmdb_fetched_at=? WHERE id=?", (db.now(), t["id"]))
                    continue
                self.apply_tmdb(t["id"], t["kind"], t["tmdb_id"])
                self.progress["stats"]["enriched"] += 1
                conn_fail = 0
            except tmdb.TmdbError as e:
                if "API key" in str(e):
                    self._err(f"TMDB: {e}")
                    break
                if "kết nối" in str(e) or "quá tải" in str(e):
                    # lỗi mạng tạm thời: bỏ qua phim này (lượt sau lấy lại); chỉ dừng khi mất mạng thật
                    conn_fail += 1
                    log.warning("TMDB %s: %s (%d lần liên tiếp)", t["title_vi"], e, conn_fail)
                    if conn_fail >= 5:
                        self._err(f"TMDB: mất kết nối, dừng lấy thông tin ({e})")
                        break
                    time.sleep(10 * conn_fail)
                    continue
                self._err(f"TMDB {t['title_vi']}: {e}")
                db.x("UPDATE titles SET tmdb_fetched_at=? WHERE id=?", (db.now(), t["id"]))
            except Exception as e:  # noqa – một phim lỗi không được làm hỏng cả lượt quét
                log.exception("lấy TMDB lỗi: %s", t["title_vi"])
                self._err(f"TMDB {t['title_vi']}: {e}")

    def _auto_match(self, t):
        pf = parse.parse_folder(os.path.basename(t["rel_dir"] or ""))
        res = tmdb.search(t["kind"], pf["title"], pf["year"])
        if not res:
            return
        top = res[0]
        same_title = security.fold(top["title"] or "") == security.fold(pf["title"]) or \
            security.fold(top["original_title"] or "") == security.fold(pf["title"])
        if same_title and pf["year"] and top["year"] == pf["year"]:
            db.x("UPDATE titles SET tmdb_id=?, status='active' WHERE id=?", (top["tmdb_id"], t["id"]))
            self.apply_tmdb(t["id"], t["kind"], top["tmdb_id"])

    def apply_tmdb(self, title_id, kind, tmdb_id):
        d = tmdb.details(kind, tmdb_id)
        upd = {"tmdb_id": d["tmdb_id"], "title_vi": d["title_vi"], "title_en": d["title_en"], "original_title": d["original_title"],
               "year": d["year"], "release_date": d.get("release_date"),
               "overview": translate.localize(d["overview"]), "tagline": d["tagline"],
               "genres": json.dumps(genres.normalize(d["genres"]), ensure_ascii=False), "countries": json.dumps(d["countries"]),
               "rating": d["rating"], "vote_count": d["vote_count"], "runtime": d["runtime"], "content_rating": d["content_rating"],
               "directors": json.dumps(d["directors"], ensure_ascii=False), "cast": json.dumps(d["cast"], ensure_ascii=False),
               "trailer_key": d["trailer_key"], "collection": d["collection"], "meta_source": "tmdb",
               "tmdb_fetched_at": db.now(), "updated_at": db.now()}
        cur = db.row(db.q1("SELECT poster, backdrop, logo, title_en, title_vi, overview, meta_source FROM titles WHERE id=?", (title_id,)))
        upd["title_en"] = upd["title_en"] or cur["title_en"]
        # Tên Việt / tóm tắt tiếng Việt do script tải phim đặt trong info.json được ưu tiên hơn TMDB
        upd["title_vi"] = titles.pick_vi({"title_vi": cur["title_vi"] if cur["meta_source"] == "info" else None,
                                          "title_en": upd["title_en"], "original_title": upd["original_title"],
                                          "year": upd["year"], "kind": kind}, tmdb_vi=d["title_vi"])
        if cur["overview"] and translate.is_vietnamese(cur["overview"]) and not _placeholder(cur["overview"]):
            upd["overview"] = cur["overview"]
        elif not upd["overview"] and not _placeholder(cur["overview"]):
            upd["overview"] = cur["overview"]
        for kind_img, p, size in (("poster", d["poster_path"], "w780"), ("backdrop", d["backdrop_path"], "w1280"), ("logo", d["logo_path"], "w500")):
            if p and (not cur[kind_img] or not images.has(title_id, kind_img) or cur[kind_img].startswith("frame:")
                      or (cur[kind_img].startswith("tmdb:") and cur[kind_img] != "tmdb:" + p)):
                try:
                    data = tmdb.download_image(p, size)
                except tmdb.TmdbError as e:  # lỗi mạng: giữ thông tin đã lấy, lượt quét sau tải lại ảnh
                    log.warning("tải ảnh %s lỗi: %s", kind_img, e)
                    upd["tmdb_fetched_at"] = None
                    continue
                if data and images.store(title_id, kind_img, data):
                    upd[kind_img] = "tmdb:" + p
        upd["search"] = search_text(upd)
        sets = ",".join(f"{k}=?" for k in upd)
        db.x(f"UPDATE titles SET {sets} WHERE id=?", (*upd.values(), title_id))
        if kind == "tv":
            have = {r["season"] for r in db.q("SELECT DISTINCT season FROM episodes WHERE title_id=?", (title_id,))}
            for s in d.get("seasons", []):
                if s["number"] not in have:
                    continue
                db.x("""INSERT INTO seasons(title_id,number,name,overview,air_date) VALUES(?,?,?,?,?)
                        ON CONFLICT(title_id,number) DO UPDATE SET name=excluded.name, overview=excluded.overview, air_date=excluded.air_date""",
                     (title_id, s["number"], s["name"], translate.localize(s["overview"]), s["air_date"]))
                try:
                    eps = tmdb.season(tmdb_id, s["number"])
                except tmdb.TmdbError:
                    continue
                for e in eps:
                    er = db.q1("SELECT id, still FROM episodes WHERE title_id=? AND season=? AND episode=?", (title_id, s["number"], e["episode"]))
                    if not er:
                        continue
                    still = er["still"]
                    if e["still_path"] and still != "tmdb:" + e["still_path"]:
                        try:
                            data = tmdb.download_image(e["still_path"], "w780")
                        except tmdb.TmdbError:
                            data = None  # giữ ảnh tự cắt, lần làm mới sau lấy lại
                        if data and images.store(title_id, "still", data, name=er["id"]):
                            still = "tmdb:" + e["still_path"]
                    db.x("UPDATE episodes SET name=?, overview=?, air_date=?, runtime=?, still=? WHERE id=?",
                         (_ep_name(e["name"]), translate.localize(e["overview"]), e["air_date"], e["runtime"], still, er["id"]))

    # ---------- pha 3: ffprobe ----------
    def _probe_pending(self, only_ids=None):
        rows = db.q("SELECT id, root_key, rel_path, subs FROM files WHERE status='active' AND probed_at IS NULL")
        self.progress["total"] = len(rows)
        self.progress["done"] = 0

        def work(r):
            path = os.path.join(config.settings.roots.get(r["root_key"], "/nonexistent"), r["rel_path"])
            try:
                p = probe.probe(path)
                return r, p, None
            except Exception as e:  # noqa
                return r, None, str(e)[:300]

        with ThreadPoolExecutor(max_workers=3) as ex:
            for r, p, err in ex.map(work, rows):
                self.progress["done"] += 1
                self.progress["current"] = os.path.basename(r["rel_path"])
                if err:
                    db.x("UPDATE files SET probed_at=?, probe_error=? WHERE id=?", (db.now(), err, r["id"]))
                    self._err(f"ffprobe {r['rel_path']}: {err}")
                    continue
                side = [s for s in _jload(r["subs"], []) if s.get("kind") == "file"]
                emb = [{"kind": "emb", **s} for s in p["embedded_subs"] if s["text"]]
                db.x("""UPDATE files SET duration=?, container=?, vcodec=?, vprofile=?, pix_fmt=?, width=?, height=?, bitrate=?,
                        color_transfer=?, audio=?, subs=?, probed_at=?, probe_error=NULL WHERE id=?""",
                     (p["duration"], p["container"], p["vcodec"], p["vprofile"], p["pix_fmt"], p["width"], p["height"], p["bitrate"], p["color_transfer"],
                      json.dumps(p["audio"], ensure_ascii=False), json.dumps(side + emb, ensure_ascii=False), db.now(), r["id"]))
                self.progress["stats"]["probed"] += 1

    # ---------- pha 4: file mất ----------
    def _mark_missing(self):
        now = db.now()
        walked_keys = {rk for (_, rk, _) in self.walked_roots}
        stats = self.progress["stats"]
        for r in db.q("SELECT id, root_key FROM files WHERE status='active'"):
            if r["root_key"] in walked_keys and r["id"] not in self.seen_files:
                db.x("UPDATE files SET status='missing', missing_since=? WHERE id=?", (now, r["id"]))
                stats["files_missing"] += 1
        # phim không còn file nào
        db.x("""UPDATE titles SET status='missing', missing_since=? WHERE status IN ('active','review','hidden') AND
                NOT EXISTS (SELECT 1 FROM files f WHERE f.title_id=titles.id AND f.status='active')""", (now,))
        # dọn sau thời gian ân hạn
        grace = now - config.settings.missing_grace_days * 86400
        db.x("DELETE FROM files WHERE status='missing' AND missing_since < ?", (grace,))
        gone = db.q("SELECT id FROM titles WHERE status='missing' AND missing_since < ?", (grace,))
        for g in gone:
            images.remove_title(g["id"])
            db.x("DELETE FROM titles WHERE id=?", (g["id"],))
        db.x("DELETE FROM episodes WHERE NOT EXISTS (SELECT 1 FROM files f WHERE f.episode_id=episodes.id)")

    # ---------- pha 5: gộp trùng ----------
    def _merge_duplicates(self):
        """Thư mục được đổi tên/gắn mã TMDB: chuyển lịch sử xem từ bản cũ sang bản mới."""
        dups = db.q("""SELECT a.id AS keep, b.id AS drop_id FROM titles a JOIN titles b
                       ON a.kind=b.kind AND a.tmdb_id=b.tmdb_id AND a.id<>b.id
                       WHERE a.tmdb_id IS NOT NULL AND a.status='active' AND b.status IN ('missing','review')
                       AND a.ext_id NOT LIKE 'dir-%'""")
        for d in dups:
            with db.tx():
                db.x("UPDATE OR IGNORE progress SET title_id=? WHERE title_id=?", (d["keep"], d["drop_id"]))
                db.x("UPDATE OR IGNORE watchlist SET title_id=? WHERE title_id=?", (d["keep"], d["drop_id"]))
                if not db.q1("SELECT 1 FROM files WHERE title_id=? AND status='active'", (d["drop_id"],)):
                    db.x("DELETE FROM titles WHERE id=?", (d["drop_id"],))
            images.remove_title(d["drop_id"])

    def _refresh_latest(self):
        db.x("""UPDATE titles SET latest_at=(SELECT MAX(added_at) FROM files f WHERE f.title_id=titles.id AND f.status='active'),
                added_at=MIN(added_at, COALESCE((SELECT MIN(added_at) FROM files f WHERE f.title_id=titles.id), added_at))""")
        db.x("""UPDATE episodes SET added_at=MIN(added_at, COALESCE((SELECT MIN(added_at) FROM files f WHERE f.episode_id=episodes.id), added_at))""")


scanner = Scanner()
