"""SQLite (WAL) – đủ cho quy mô gia đình, không cần thêm container database."""
import json
import os
import sqlite3
import threading
import time

from . import config

_local = threading.local()

SCHEMA = [
    # v1
    """
    CREATE TABLE users (
        id INTEGER PRIMARY KEY,
        username TEXT UNIQUE NOT NULL COLLATE NOCASE,
        display_name TEXT,
        pw_hash TEXT NOT NULL,
        role TEXT NOT NULL DEFAULT 'user',          -- admin | editor | user
        is_active INTEGER NOT NULL DEFAULT 1,
        max_streams INTEGER NOT NULL DEFAULT 2,
        max_remote_height INTEGER NOT NULL DEFAULT 1080,
        allowed_categories TEXT,                    -- JSON list slug, NULL = tất cả
        is_kid INTEGER NOT NULL DEFAULT 0,
        expires_at INTEGER,
        totp_secret TEXT,
        created_at INTEGER NOT NULL,
        last_login_at INTEGER
    );
    CREATE TABLE sessions (
        token_hash TEXT PRIMARY KEY,
        user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        created_at INTEGER NOT NULL,
        expires_at INTEGER NOT NULL,
        last_seen_at INTEGER NOT NULL,
        ip TEXT, user_agent TEXT
    );
    CREATE INDEX sessions_user ON sessions(user_id);
    CREATE TABLE invites (
        code TEXT PRIMARY KEY,
        role TEXT NOT NULL DEFAULT 'user',
        note TEXT,
        created_by INTEGER,
        created_at INTEGER NOT NULL,
        expires_at INTEGER NOT NULL,
        used_by INTEGER, used_at INTEGER
    );
    CREATE TABLE categories (
        id INTEGER PRIMARY KEY,
        kind TEXT NOT NULL,                         -- movie | tv
        slug TEXT NOT NULL,
        name TEXT NOT NULL,
        folders TEXT NOT NULL DEFAULT '[]',         -- JSON: tên thư mục cấp 1 ánh xạ vào danh mục
        sort INTEGER NOT NULL DEFAULT 100,
        kid_safe INTEGER NOT NULL DEFAULT 0,
        UNIQUE(kind, slug)
    );
    CREATE TABLE titles (
        id TEXT PRIMARY KEY,                        -- mã mờ, ví dụ m_8fK2xQp1
        kind TEXT NOT NULL,
        ext_id TEXT NOT NULL,                       -- 693134 | vn-ab12c | auto-xxxx
        tmdb_id INTEGER,
        title_vi TEXT, title_en TEXT, original_title TEXT,
        year INTEGER, overview TEXT, tagline TEXT,
        genres TEXT NOT NULL DEFAULT '[]', countries TEXT NOT NULL DEFAULT '[]',
        rating REAL, vote_count INTEGER, runtime INTEGER, content_rating TEXT,
        directors TEXT NOT NULL DEFAULT '[]', cast TEXT NOT NULL DEFAULT '[]',
        trailer_key TEXT, collection TEXT,
        poster TEXT, backdrop TEXT, logo TEXT,      -- tên file ảnh trong cache
        category_id INTEGER REFERENCES categories(id),
        root_key TEXT, rel_dir TEXT,
        status TEXT NOT NULL DEFAULT 'active',      -- active | hidden | review | missing
        missing_since INTEGER,
        meta_source TEXT, meta_locked INTEGER NOT NULL DEFAULT 0,
        featured INTEGER NOT NULL DEFAULT 0,
        added_at INTEGER NOT NULL, updated_at INTEGER NOT NULL, latest_at INTEGER,
        tmdb_fetched_at INTEGER,
        search TEXT,
        UNIQUE(kind, ext_id)
    );
    CREATE INDEX titles_cat ON titles(category_id, status);
    CREATE INDEX titles_added ON titles(added_at);
    CREATE TABLE seasons (
        title_id TEXT NOT NULL REFERENCES titles(id) ON DELETE CASCADE,
        number INTEGER NOT NULL,
        name TEXT, overview TEXT, poster TEXT, air_date TEXT,
        PRIMARY KEY(title_id, number)
    );
    CREATE TABLE episodes (
        id TEXT PRIMARY KEY,
        title_id TEXT NOT NULL REFERENCES titles(id) ON DELETE CASCADE,
        season INTEGER NOT NULL, episode INTEGER NOT NULL,
        name TEXT, overview TEXT, still TEXT, air_date TEXT, runtime INTEGER,
        added_at INTEGER NOT NULL,
        UNIQUE(title_id, season, episode)
    );
    CREATE TABLE files (
        id TEXT PRIMARY KEY,
        title_id TEXT NOT NULL REFERENCES titles(id) ON DELETE CASCADE,
        episode_id TEXT REFERENCES episodes(id) ON DELETE CASCADE,
        root_key TEXT NOT NULL, rel_path TEXT NOT NULL,
        size INTEGER, mtime INTEGER,
        quality TEXT, source TEXT,
        duration REAL, container TEXT, vcodec TEXT, vprofile TEXT, pix_fmt TEXT,
        width INTEGER, height INTEGER, bitrate INTEGER, color_transfer TEXT,
        audio TEXT NOT NULL DEFAULT '[]', subs TEXT NOT NULL DEFAULT '[]',
        probed_at INTEGER, probe_error TEXT,
        status TEXT NOT NULL DEFAULT 'active',      -- active | missing
        missing_since INTEGER,
        added_at INTEGER NOT NULL,
        UNIQUE(root_key, rel_path)
    );
    CREATE INDEX files_title ON files(title_id);
    CREATE TABLE progress (
        user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        title_id TEXT NOT NULL REFERENCES titles(id) ON DELETE CASCADE,
        episode_id TEXT,
        position REAL NOT NULL, duration REAL,
        finished INTEGER NOT NULL DEFAULT 0,
        updated_at INTEGER NOT NULL,
        PRIMARY KEY(user_id, title_id, episode_id)
    );
    CREATE TABLE watchlist (
        user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        title_id TEXT NOT NULL REFERENCES titles(id) ON DELETE CASCADE,
        added_at INTEGER NOT NULL,
        PRIMARY KEY(user_id, title_id)
    );
    CREATE TABLE plays (
        id INTEGER PRIMARY KEY,
        user_id INTEGER, title_id TEXT, episode_id TEXT, file_id TEXT,
        started_at INTEGER NOT NULL, ended_at INTEGER,
        ip TEXT, remote INTEGER, mode TEXT, bytes INTEGER NOT NULL DEFAULT 0
    );
    CREATE INDEX plays_time ON plays(started_at);
    CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT);
    CREATE TABLE dir_state (root_key TEXT NOT NULL, rel_dir TEXT NOT NULL, mtime REAL NOT NULL,
        PRIMARY KEY(root_key, rel_dir));
    CREATE TABLE audit (
        id INTEGER PRIMARY KEY, ts INTEGER NOT NULL, user_id INTEGER,
        action TEXT NOT NULL, detail TEXT, ip TEXT
    );
    CREATE TABLE scans (
        id INTEGER PRIMARY KEY, started_at INTEGER NOT NULL, finished_at INTEGER,
        mode TEXT, status TEXT, stats TEXT, error TEXT
    );
    CREATE VIRTUAL TABLE titles_fts USING fts5(search, content='titles', content_rowid='rowid',
        tokenize='unicode61 remove_diacritics 2');
    CREATE TRIGGER titles_ai AFTER INSERT ON titles BEGIN
        INSERT INTO titles_fts(rowid, search) VALUES (new.rowid, new.search); END;
    CREATE TRIGGER titles_ad AFTER DELETE ON titles BEGIN
        INSERT INTO titles_fts(titles_fts, rowid, search) VALUES('delete', old.rowid, old.search); END;
    CREATE TRIGGER titles_au AFTER UPDATE OF search ON titles BEGIN
        INSERT INTO titles_fts(titles_fts, rowid, search) VALUES('delete', old.rowid, old.search);
        INSERT INTO titles_fts(rowid, search) VALUES (new.rowid, new.search); END;
    """,
    # v2: yêu cầu phim
    """
    CREATE TABLE requests (
        id INTEGER PRIMARY KEY,
        user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        kind TEXT NOT NULL, tmdb_id INTEGER, title TEXT NOT NULL, year INTEGER, poster_url TEXT,
        note TEXT, status TEXT NOT NULL DEFAULT 'pending',   -- pending | approved | rejected | available
        created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL
    );
    """,
    # v3: cache bản dịch tóm tắt (Ollama nội bộ) – khoá theo hash văn bản gốc
    """
    CREATE TABLE translations (
        src_hash TEXT PRIMARY KEY,
        src TEXT NOT NULL,
        text TEXT,                 -- NULL = dịch lỗi (xem attempts)
        model TEXT, attempts INTEGER NOT NULL DEFAULT 0, error TEXT,
        created_at INTEGER NOT NULL
    );
    """,
    # v4: chỉ mục files.episode_id – thiếu nó, câu dọn tập mồ côi (và ON DELETE CASCADE) quét toàn bảng files
    # cho từng tập, giữ khoá ghi vài phút mỗi lần quét → "database is locked"
    """
    CREATE INDEX IF NOT EXISTS files_episode ON files(episode_id);
    """,
    # v5: ngày thêm = mtime của file (trước đây = lúc quét lần đầu, nên cả thư viện mang nhãn "Mới" suốt 7 ngày)
    """
    UPDATE files SET added_at=MIN(added_at, mtime) WHERE mtime > 0;
    UPDATE episodes SET added_at=MIN(added_at, COALESCE((SELECT MIN(added_at) FROM files f WHERE f.episode_id=episodes.id), added_at));
    UPDATE titles SET added_at=MIN(added_at, COALESCE((SELECT MIN(added_at) FROM files f WHERE f.title_id=titles.id), added_at)),
        latest_at=(SELECT MAX(added_at) FROM files f WHERE f.title_id=titles.id AND f.status='active');
    """,
    # v6: ngày phát hành (TMDB) – nhãn "Mới ra mắt"
    """
    ALTER TABLE titles ADD COLUMN release_date TEXT;
    """,
    # v7: tra phim theo mã TMDB (hàng xếp hạng nền tảng)
    """
    CREATE INDEX IF NOT EXISTS titles_tmdb ON titles(kind, tmdb_id);
    """,
    # v8: yêu cầu phim -> gắn phim khi đã có, và lúc người yêu cầu đã xem thông báo
    """
    ALTER TABLE requests ADD COLUMN title_id TEXT;
    ALTER TABLE requests ADD COLUMN seen_at INTEGER;
    """,
    # v9: chỉ mục nguồn cloud (5 ổ Google Drive) + hàng đợi tải phim theo yêu cầu
    """
    CREATE TABLE cloud_items (
        id INTEGER PRIMARY KEY,
        source TEXT NOT NULL, rel TEXT NOT NULL,        -- nguồn (TV1K…) + đường dẫn thư mục phim trong nguồn
        kind TEXT,                                      -- movie | tv | NULL (chưa rõ)
        year INTEGER, tmdb_id INTEGER, label TEXT,      -- label: tên thư mục
        seen_at INTEGER NOT NULL,
        UNIQUE(source, rel)
    );
    CREATE INDEX cloud_items_tmdb ON cloud_items(tmdb_id);
    CREATE TABLE cloud_names (item_id INTEGER NOT NULL REFERENCES cloud_items(id) ON DELETE CASCADE, name TEXT NOT NULL);
    CREATE INDEX cloud_names_name ON cloud_names(name);
    ALTER TABLE requests ADD COLUMN candidates TEXT;   -- JSON các nguồn tìm được (kèm chất lượng)
    ALTER TABLE requests ADD COLUMN resolved_at INTEGER;
    CREATE TABLE fetch_jobs (
        id INTEGER PRIMARY KEY,
        req_key TEXT NOT NULL,                          -- "kind:tmdb_id" – gom mọi yêu cầu cùng phim
        kind TEXT NOT NULL, tmdb_id INTEGER NOT NULL, title TEXT, year INTEGER,
        source TEXT NOT NULL, rel TEXT NOT NULL, category TEXT NOT NULL, dest_name TEXT NOT NULL,
        files TEXT NOT NULL,                            -- JSON [{rel, size, ep}]
        quality TEXT, auto INTEGER NOT NULL DEFAULT 0, by_user TEXT,
        status TEXT NOT NULL DEFAULT 'queued',          -- queued | copying | importing | done | error | cancelled
        files_done INTEGER NOT NULL DEFAULT 0, bytes_done INTEGER NOT NULL DEFAULT 0, bytes_total INTEGER NOT NULL DEFAULT 0,
        error TEXT, created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL, finished_at INTEGER
    );
    CREATE INDEX fetch_jobs_key ON fetch_jobs(req_key, status);
    """,
    # v10: yêu cầu tồn đọng (quản trị thêm hàng loạt, vd. phim có trên cloud mà NAS chưa có) – chỉ tải khi không còn
    # việc của thành viên
    """
    ALTER TABLE requests ADD COLUMN backlog INTEGER NOT NULL DEFAULT 0;
    ALTER TABLE fetch_jobs ADD COLUMN backlog INTEGER NOT NULL DEFAULT 0;
    CREATE INDEX requests_status ON requests(status, backlog);
    """,
    # v11: quản trị xác nhận nguồn cloud KHÔNG đúng phim (không bao giờ tự tải nguồn đó cho phim đó) + hàng "Xử lý sau"
    """
    CREATE TABLE cloud_rejects (
        kind TEXT NOT NULL, tmdb_id INTEGER NOT NULL, source TEXT NOT NULL, rel TEXT NOT NULL,
        by_user TEXT, created_at INTEGER NOT NULL, PRIMARY KEY (kind, tmdb_id, source, rel)
    );
    ALTER TABLE requests ADD COLUMN hold INTEGER NOT NULL DEFAULT 0;
    ALTER TABLE requests ADD COLUMN hold_note TEXT;
    """,
    # v12: tiếng Việt (thuyết minh/phụ đề Việt) – kiểm tra thật từng file thư viện; quản trị xác nhận phim thiếu
    """
    ALTER TABLE files ADD COLUMN vi_audio INTEGER;
    ALTER TABLE files ADD COLUMN vi_sub INTEGER;
    ALTER TABLE files ADD COLUMN vi_checked_at INTEGER;
    ALTER TABLE titles ADD COLUMN vi_ok INTEGER NOT NULL DEFAULT 0;
    ALTER TABLE titles ADD COLUMN vi_note TEXT;
    CREATE INDEX files_vi ON files(vi_checked_at);
    """,
    # v13: nâng cấp phim chỉ có phụ đề Việt lên bản thuyết minh (dò cloud định kỳ, tải thay khi chắc chắn)
    """
    ALTER TABLE titles ADD COLUMN upg_checked_at INTEGER;
    ALTER TABLE titles ADD COLUMN upg_note TEXT;
    ALTER TABLE fetch_jobs ADD COLUMN upgrade INTEGER NOT NULL DEFAULT 0;
    """,
    # v14: kho phim TMDB chưa có trong thư viện (mục Khám phá) – bảng riêng, không lẫn vào titles
    """
    CREATE TABLE discover (
        id INTEGER PRIMARY KEY,
        kind TEXT NOT NULL, tmdb_id INTEGER NOT NULL,
        title_vi TEXT, title_en TEXT, original_title TEXT, lang TEXT,
        year INTEGER, release_date TEXT, overview TEXT,
        genres TEXT NOT NULL DEFAULT '[]', countries TEXT NOT NULL DEFAULT '[]',
        rating REAL, vote_count INTEGER, popularity REAL,
        poster_path TEXT, backdrop_path TEXT,
        src INTEGER NOT NULL DEFAULT 0,             -- nguồn cloud: 2 = trùng mã TMDB, 1 = trùng tên + năm, 0 = chưa thấy
        hidden INTEGER NOT NULL DEFAULT 0,          -- quản trị ẩn (phim không phù hợp gia đình…)
        search TEXT, seen_at INTEGER NOT NULL,
        UNIQUE(kind, tmdb_id)
    );
    CREATE INDEX discover_pop ON discover(kind, popularity);
    CREATE VIRTUAL TABLE discover_fts USING fts5(search, content='discover', content_rowid='id',
        tokenize='unicode61 remove_diacritics 2');
    CREATE TRIGGER discover_ai AFTER INSERT ON discover BEGIN
        INSERT INTO discover_fts(rowid, search) VALUES (new.id, new.search); END;
    CREATE TRIGGER discover_ad AFTER DELETE ON discover BEGIN
        INSERT INTO discover_fts(discover_fts, rowid, search) VALUES('delete', old.id, old.search); END;
    CREATE TRIGGER discover_au AFTER UPDATE OF search ON discover BEGIN
        INSERT INTO discover_fts(discover_fts, rowid, search) VALUES('delete', old.id, old.search);
        INSERT INTO discover_fts(rowid, search) VALUES (new.id, new.search); END;
    """,
    # v15: lịch sử xem chi tiết theo thành viên (thời gian xem thực, thiết bị, đoạn đã xem)
    """
    ALTER TABLE plays ADD COLUMN watch_sec INTEGER;     -- giây thực sự phát (không tính lúc tạm dừng); NULL = bản ghi cũ
    ALTER TABLE plays ADD COLUMN pos_start REAL;
    ALTER TABLE plays ADD COLUMN pos_end REAL;
    ALTER TABLE plays ADD COLUMN device TEXT;           -- "Điện thoại Android · Chrome", "TV XGIMI ELFIN"...
    ALTER TABLE plays ADD COLUMN client TEXT;           -- web | tv
    ALTER TABLE plays ADD COLUMN height INTEGER;
    CREATE INDEX plays_user ON plays(user_id, started_at);
    """,
    # v16: nhật ký lỗi của thành viên + nhịp sống của lượt xem (giới hạn thiết bị tính chung web + TV)
    """
    CREATE TABLE app_errors (
        id INTEGER PRIMARY KEY,
        first_at INTEGER NOT NULL, last_at INTEGER NOT NULL, count INTEGER NOT NULL DEFAULT 1,
        user_id INTEGER, source TEXT NOT NULL,          -- web | tv | server
        kind TEXT NOT NULL,                             -- play | js | api | limit | report
        message TEXT NOT NULL, detail TEXT, note TEXT,  -- note: lời thành viên khi tự báo lỗi
        title_id TEXT, episode_id TEXT, device TEXT, ip TEXT, url TEXT,
        fp TEXT,                                        -- dấu vân tay để gộp lỗi giống nhau
        status TEXT NOT NULL DEFAULT 'new',             -- new | fixing | fixed | ignored
        admin_note TEXT, resolved_at INTEGER, resolved_by INTEGER
    );
    CREATE INDEX app_errors_fp ON app_errors(fp, status);
    CREATE INDEX app_errors_time ON app_errors(status, last_at);
    ALTER TABLE plays ADD COLUMN last_seen INTEGER;
    ALTER TABLE plays ADD COLUMN stop_req TEXT;         -- yêu cầu dừng từ thiết bị khác/quản trị (dịch vụ TV đọc để đóng luồng)
    """,
    # v17: hồ sơ trong một tài khoản (Ba, Mẹ, Bé…) – mỗi hồ sơ là một dòng users có parent_id = tài khoản chính (không
    # đăng nhập được), nên xem tiếp/danh sách/yêu cầu/lịch sử tự tách theo hồ sơ. Phiên (sessions) trỏ tới hồ sơ đang
    # dùng; account_id = tài khoản chính (giới hạn thiết bị, hạn dùng, khoá… tính theo tài khoản chính).
    """
    ALTER TABLE users ADD COLUMN parent_id INTEGER REFERENCES users(id) ON DELETE CASCADE;
    ALTER TABLE users ADD COLUMN avatar TEXT;
    ALTER TABLE users ADD COLUMN pin_hash TEXT;
    ALTER TABLE users ADD COLUMN profile_sort INTEGER NOT NULL DEFAULT 0;
    CREATE INDEX users_parent ON users(parent_id);
    ALTER TABLE sessions ADD COLUMN account_id INTEGER;
    ALTER TABLE sessions ADD COLUMN profile_picked INTEGER NOT NULL DEFAULT 0;
    UPDATE sessions SET account_id=user_id;
    ALTER TABLE users ADD COLUMN notif_seen_at INTEGER;
    CREATE INDEX IF NOT EXISTS episodes_added ON episodes(added_at);
    """,
    # AIOStreams (Stremio addon): mã IMDb của phim (lấy từ TMDB external_ids) để hỏi nguồn theo tt…
    """
    ALTER TABLE titles ADD COLUMN imdb_id TEXT;
    """,
    # Dọn phim đã xem: phim tải về theo yêu cầu thành viên, có nhiều nguồn -> xem xong N ngày thì chuyển vào thùng rác
    # (dịch vụ trên host làm), phim hiếm giữ vĩnh viễn. keep=1: quản trị giữ lại.
    """
    ALTER TABLE titles ADD COLUMN keep INTEGER NOT NULL DEFAULT 0;
    CREATE TABLE cleanups (
        id INTEGER PRIMARY KEY,
        kind TEXT NOT NULL, tmdb_id INTEGER NOT NULL, title_id TEXT, title TEXT,
        root_key TEXT NOT NULL, rel_dir TEXT NOT NULL, size INTEGER,
        state TEXT NOT NULL,           -- notice | queued | trashed | purged | restore | restored | cancelled | error
        reason TEXT, rarity TEXT,      -- JSON: số nguồn đếm được lúc quyết định
        due_at INTEGER, notified_at INTEGER, trashed_at INTEGER, trash_rel TEXT, purged_at INTEGER, error TEXT,
        created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL
    );
    CREATE INDEX cleanups_key ON cleanups(kind, tmdb_id, state);
    """,
    # Dọn thư viện theo dung lượng ổ (Xpen = bộ nhớ đệm của cloud chính TV1K): scope='lib'; phim thành viên: 'member'
    """
    ALTER TABLE cleanups ADD COLUMN scope TEXT NOT NULL DEFAULT 'member';
    ALTER TABLE cleanups ADD COLUMN source TEXT;
    """,
    # Duyệt trước khi dọn/chuyển (Telegram + trang quản trị); chuyển phim giữa 2 Xpen; giữ chờ N ngày rồi mới xoá hẳn
    """
    CREATE TABLE clean_batches (
        id INTEGER PRIMARY KEY, scope TEXT NOT NULL, root_key TEXT,
        state TEXT NOT NULL,            -- proposed | approved | rejected
        text TEXT, tg_mid INTEGER, created_at INTEGER NOT NULL, decided_at INTEGER, decided_by TEXT
    );
    ALTER TABLE cleanups ADD COLUMN action TEXT NOT NULL DEFAULT 'clean';   -- clean | move
    ALTER TABLE cleanups ADD COLUMN batch INTEGER;
    ALTER TABLE cleanups ADD COLUMN src_root TEXT;
    ALTER TABLE cleanups ADD COLUMN dest_root TEXT;
    ALTER TABLE cleanups ADD COLUMN approved_at INTEGER;
    ALTER TABLE cleanups ADD COLUMN approved_by TEXT;
    ALTER TABLE cleanups ADD COLUMN held_at INTEGER;
    ALTER TABLE cleanups ADD COLUMN hold_until INTEGER;
    ALTER TABLE titles ADD COLUMN moved_from TEXT;   -- đã được chuyển từ ổ này sang (ưu tiên dọn trước khi ổ hiện tại đầy)
    ALTER TABLE titles ADD COLUMN moved_at INTEGER;
    """,
    """
    -- tiếng Việt dính trên hình / không gắn nhãn ngôn ngữ (biết từ nguồn tải AIOStreams): 'tm' | 'sub'
    ALTER TABLE files ADD COLUMN vi_burn TEXT;
    """,
    """
    -- phim lẻ dưới 720p: lần dò bản tốt hơn trên cloud gần nhất + ghi chú (cloud.lowres_step)
    ALTER TABLE titles ADD COLUMN res_checked_at INTEGER;
    ALTER TABLE titles ADD COLUMN res_note TEXT;
    """,
    """
    -- video YouTube đã lưu: tên kênh (từ info.json / yêu cầu) để lọc theo kênh; '' = không rõ (đã thử)
    ALTER TABLE titles ADD COLUMN channel TEXT;
    """,
    """
    -- kết quả nghe thử/OCR (tools/videtect): 'tm' | 'sub' | 'none' – 'none' = xác nhận không có tiếng Việt (dịch phụ đề máy)
    ALTER TABLE files ADD COLUMN vi_probe TEXT;
    """,
    """
    -- gói ổn định 05/12/2026: ON DELETE CASCADE từ cloud_items quét cả cloud_names khi thiếu chỉ mục này
    -- (xoá 2.331 dòng TV1K giữ khoá ghi 13,5 s; LTTA_Meback ~60 s -> "database is locked", web đứng)
    CREATE INDEX IF NOT EXISTS cloud_names_item ON cloud_names(item_id);
    """,
]

DEFAULT_CATEGORIES = [
    # kind, slug, name, folders, sort, kid_safe
    ("movie", "chieu-rap", "Phim chiếu rạp", ["Chieu-Rap"], 10, 0),
    ("movie", "hoat-hinh", "Phim hoạt hình", ["Hoat-Hinh"], 20, 1),
    ("movie", "tai-lieu", "Phim tài liệu", ["Tai-Lieu"], 30, 1),
    ("movie", "tong-hop", "Phim lẻ tổng hợp", ["Tong-Hop"], 40, 0),
    ("tv", "han-quoc", "Phim Hàn Quốc", ["Korea"], 10, 0),
    ("tv", "trung-quoc", "Phim Trung Quốc", ["China"], 20, 0),
    ("tv", "tvb", "Phim TVB", ["TVB"], 30, 0),
    ("tv", "au-my", "Phim Âu Mỹ", ["US_UK"], 40, 0),
    ("tv", "viet-nam", "Phim Việt Nam", ["Vietnam"], 50, 0),
    ("tv", "nhat-ban", "Phim Nhật Bản", ["Japan"], 60, 0),
    ("tv", "thai-lan", "Phim Thái Lan", ["ThaiLan"], 70, 0),
    ("tv", "hoat-hinh-bo", "Hoạt hình bộ", ["Animation"], 80, 1),
    ("tv", "tai-lieu-bo", "Tài liệu bộ", ["Docu"], 90, 1),
    ("tv", "truyen-hinh-thuc-te", "Truyền hình thực tế", ["Reality"], 100, 0),
    ("tv", "khac", "Phim bộ khác", ["Other"], 110, 0),
]


def db_path():
    p = os.path.join(config.settings.data_dir, "hgvm.db")
    if config.settings.standby:
        # Dự phòng: hgvm.db là symlink tới bản sao mới nhất (db-slots/…). Đồng bộ đổi symlink (nguyên tử) ->
        # conn() thấy đường dẫn thật khác -> mỗi thread tự mở kết nối tới bản mới (mỗi bản có -wal/-shm riêng).
        return os.path.realpath(p)
    return p


def connect(path=None):
    path = path or db_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    conn = sqlite3.connect(path, timeout=30, check_same_thread=False, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=30000")
    return conn


def conn():
    """Kết nối riêng cho mỗi thread."""
    c = getattr(_local, "conn", None)
    p = db_path()
    if c is None or getattr(_local, "path", None) != p:
        c = connect(p)
        _local.conn = c
        _local.path = p
    return c


def migrate():
    c = conn()
    ver = c.execute("PRAGMA user_version").fetchone()[0]
    for i, script in enumerate(SCHEMA[ver:], start=ver + 1):
        c.executescript("BEGIN;" + script + f"; PRAGMA user_version={i}; COMMIT;")
    if c.execute("SELECT COUNT(*) FROM categories").fetchone()[0] == 0:
        for kind, slug, name, folders, sort, kid in DEFAULT_CATEGORIES:
            c.execute("INSERT INTO categories(kind,slug,name,folders,sort,kid_safe) VALUES(?,?,?,?,?,?)",
                      (kind, slug, name, json.dumps(folders), sort, kid))


def q(sql, params=()):
    return conn().execute(sql, params).fetchall()


def q1(sql, params=()):
    return conn().execute(sql, params).fetchone()


def x(sql, params=()):
    return conn().execute(sql, params)


class tx:
    """with db.tx(): ...  – giao dịch ngắn."""

    def __enter__(self):
        conn().execute("BEGIN IMMEDIATE")
        return conn()

    def __exit__(self, et, ev, tb):
        conn().execute("COMMIT" if et is None else "ROLLBACK")
        return False


def prefix_hi(pre):
    """Cận trên (không gồm) của mọi chuỗi bắt đầu bằng pre: dùng "col >= pre AND col < prefix_hi(pre)" thay cho
    "substr(col,1,len(pre)) = pre" -> SQLite dùng được chỉ mục (UNIQUE(root_key, rel_path)). So sánh BINARY (mặc định)
    = thứ tự byte UTF-8 = thứ tự mã ký tự, nên tương đương chính xác. (gói ổn định 05/12/2026: substr quét ~90 nghìn
    dòng files mỗi thư mục phim -> một lượt quét nhanh 9–10 phút CPU)"""
    if not pre:
        raise ValueError("tiền tố rỗng")
    return pre[:-1] + chr(ord(pre[-1]) + 1)


def now():
    return int(time.time())


def get_setting(key, default=None):
    r = q1("SELECT value FROM settings WHERE key=?", (key,))
    if not r:
        return default
    try:
        return json.loads(r["value"])
    except Exception:
        return r["value"]


def set_setting(key, value):
    x("INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
      (key, json.dumps(value)))


def audit(action, user_id=None, detail=None, ip=None):
    x("INSERT INTO audit(ts,user_id,action,detail,ip) VALUES(?,?,?,?,?)",
      (now(), user_id, action, json.dumps(detail, ensure_ascii=False) if detail is not None else None, ip))


def row(r):
    return dict(r) if r is not None else None


def rows(rs):
    return [dict(r) for r in rs]
