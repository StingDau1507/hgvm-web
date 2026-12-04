"""API cho người xem: trang chủ, duyệt/lọc, chi tiết phim, tìm kiếm, danh sách của tôi, lịch sử, ảnh, yêu cầu phim."""
import datetime
import json
import re
import zlib

from starlette.concurrency import run_in_threadpool
from starlette.responses import FileResponse, Response
from starlette.routing import Route

from . import access, config, db, notify, security
from .library import genres as genre_lib, images, theatrical, thumbs, tmdb, wishes
from .web import ApiError, body, ok, require_user, route


def _jl(s, d):
    try:
        return json.loads(s) if s else d
    except Exception:
        return d


def img(tid, kind, has, w):
    return f"/img/{tid}/{kind}/{w}?v={zlib.crc32(has.encode()) % 100000}" if has else None


def quality_badge(h):
    if not h:
        return None
    return "4K" if h >= 2000 else "FHD" if h >= 1000 else "HD" if h >= 700 else "SD"


CARD_SQL = """SELECT t.id, t.kind, t.title_vi, t.title_en, t.original_title, t.year, t.rating, t.genres, t.poster, t.backdrop, t.logo,
    t.overview, t.added_at, t.latest_at, t.status, t.category_id, t.content_rating, t.runtime, t.release_date, t.tmdb_id, t.vote_count, t.featured, t.ext_id, t.channel,
    (SELECT MAX(f.height) FROM files f WHERE f.title_id=t.id AND f.status='active') AS max_h,
    (SELECT MAX(f.duration) FROM files f WHERE f.title_id=t.id AND f.status='active' AND t.ext_id IS NOT NULL) AS max_dur,
    (SELECT MAX(e.air_date) FROM episodes e WHERE e.title_id=t.id AND e.season>0 AND e.air_date<=date('now','localtime')
        AND EXISTS (SELECT 1 FROM files f WHERE f.episode_id=e.id AND f.status='active')) AS last_air,
    (SELECT COUNT(*) FROM episodes e WHERE e.title_id=t.id AND e.season>0) AS ep_count
    FROM titles t"""


def _days_ago(n):
    return (datetime.date.today() - datetime.timedelta(days=n)).isoformat()


def badge(r):
    """Nhãn trên poster. Ưu tiên phát hành/lên sóng (TMDB) hơn ngày chép lên NAS."""
    s = config.settings
    today = datetime.date.today().isoformat()
    if r["kind"] == "movie":
        rd = r["release_date"]
        if rd and _days_ago(s.badge_release_days) <= rd <= today:
            return "Mới ra mắt"
    else:
        la = r["last_air"]
        if la and la >= _days_ago(s.badge_air_days):
            return "Tập mới"
    if r["latest_at"] and r["latest_at"] > db.now() - s.badge_added_days * 86400:
        return "Mới thêm"
    return None


def card(r, detail=False):
    g = _jl(r["genres"], [])
    c = {"id": r["id"], "kind": r["kind"], "name": r["title_vi"] or r["title_en"], "name_en": r["title_en"],
         "year": r["year"], "rating": round(r["rating"], 1) if r["rating"] else None, "genres": g[:3],
         "poster": img(r["id"], "poster", r["poster"], 342), "backdrop": img(r["id"], "backdrop", r["backdrop"], 1280),
         "logo": img(r["id"], "logo", r["logo"], 600), "quality": quality_badge(r["max_h"]),
         "episodes": r["ep_count"] if r["kind"] == "tv" else None, "review": r["status"] == "review",
         "badge": badge(r)}
    c["new"] = bool(c["badge"])  # giữ cho client cũ
    if (r["ext_id"] or "")[:3] in ("yt-", "fb-"):   # video YouTube/Facebook đã lưu: ảnh 16:9, client vẽ thẻ ngang
        c["yt"] = r["ext_id"][3:]
        if r["ext_id"].startswith("fb-"):
            c["site"] = "fb"
        c["channel"] = r["channel"] or None
        dur = r["max_dur"] if "max_dur" in r.keys() else None
        c["duration"] = int(dur) if dur else None   # thẻ kiểu YouTube: thời lượng góc ảnh + "x ngày trước"
        c["added"] = r["added_at"]
        c["thumb"] = img(r["id"], "backdrop", r["backdrop"], 640) or img(r["id"], "poster", r["poster"], 640)
    elif (r["ext_id"] or "").startswith("ser-"):   # phim bộ gom từ video YouTube/Facebook: ảnh vốn 16:9 -> thẻ ngang
        c["wide"] = True
        c["thumb"] = img(r["id"], "backdrop", r["backdrop"], 640) or img(r["id"], "poster", r["poster"], 640)
    if detail:
        c["overview"] = r["overview"]
    return c


def _visible(user):
    return access.title_filter(user)


THEATRICAL_SLUG = "chieu-rap"
# "Phim chiếu rạp" là danh mục tự động -> phim trong thư mục Chieu-Rap được xem trong "Phim lẻ tổng hợp"
CATEGORY_MERGE = {"tong-hop": ["tong-hop", "chieu-rap"]}


def _cat_slugs(slug):
    return CATEGORY_MERGE.get(slug, [slug])


def _cat_ids_sql(slug):
    return "SELECT id FROM categories WHERE slug IN (" + ",".join("?" * len(_cat_slugs(slug))) + ")"


@route()
async def categories(request):
    user = request.state.user
    ids = access.allowed_category_ids(user)
    rs = db.q("""SELECT c.id, c.kind, c.slug, c.name, (SELECT COUNT(*) FROM titles t WHERE t.category_id=c.id AND t.status IN ('active','review')) n
                 FROM categories c ORDER BY c.kind, c.sort""")
    out = []
    by_slug = {r["slug"]: r["n"] for r in rs}
    for r in rs:
        r = dict(r)
        if r["slug"] in YT_CATS:   # Âm nhạc / Karaoke / Video YouTube: mục riêng "YouTube", không hiện trong Phim lẻ
            continue
        if r["slug"] == THEATRICAL_SLUG:
            vis, params = _visible(user)
            r["n"] = len(theatrical_cards(user, vis, params)[0])
            r["link"] = "/chieu-rap"
        elif r["slug"] in CATEGORY_MERGE:
            r["n"] = sum(by_slug.get(x, 0) for x in CATEGORY_MERGE[r["slug"]])
        if r["n"] > 0 and (ids is None or r["id"] in ids):
            out.append(r)
    return ok({"categories": out})


def continue_watching(user, limit=20):
    vis, params = _visible(user)
    rs = db.q(f"""SELECT p.title_id, p.episode_id, p.position, p.duration, p.updated_at FROM progress p
                  JOIN titles t ON t.id=p.title_id WHERE p.user_id=? AND p.finished=0 AND {vis}
                  ORDER BY p.updated_at DESC""", (user["id"], *params))
    out, seen = [], set()
    for r in rs:
        if r["title_id"] in seen:
            continue
        seen.add(r["title_id"])
        t = db.q1(CARD_SQL + " WHERE t.id=?", (r["title_id"],))
        c = card(t)
        c["progress"] = round(100 * r["position"] / r["duration"]) if r["duration"] else 0
        c["resume"] = {"episode_id": r["episode_id"] or None, "position": r["position"]}
        if r["episode_id"]:
            e = db.q1("SELECT season, episode, name, still FROM episodes WHERE id=?", (r["episode_id"],))
            if e:
                c["resume"]["label"] = f"S{e['season']} · Tập {e['episode']}" if e["season"] > 1 else f"Tập {e['episode']}"
                if thumbs.has_still(e["still"]):
                    c["backdrop"] = f"/img/{t['id']}/still/780?n={r['episode_id']}"
        out.append(c)
        if len(out) >= limit:
            break
    # phim bộ đã xem xong tập: gợi ý tập tiếp theo
    return out


PLATFORMS = ["Netflix", "Disney+", "Prime Video", "Apple TV+", "HBO Max"]


def hot_sections(user, vis, params):
    """Phim đang hot theo nền tảng (library/charts.py), mỗi nền tảng một mục theo thứ hạng.
    Netflix: Top 10 chính thức Việt Nam (phim lẻ + phim bộ); nền tảng khác: phổ biến trên TMDB.
    Phim đã có -> thẻ bình thường; chưa có -> thẻ mờ để yêu cầu. Tài khoản bị giới hạn danh mục chỉ thấy phim đã có."""
    charts = (db.get_setting("platform_charts") or {}).get("rows", [])
    restricted = access.allowed_category_ids(user) is not None
    asked = {(r["kind"], r["tmdb_id"]) for r in db.q("SELECT kind, tmdb_id FROM requests WHERE user_id=? AND status='pending' AND backlog=0",
                                                     (user["id"],))}

    def to_card(it):
        t = db.q1(CARD_SQL + f" WHERE t.kind=? AND t.tmdb_id=? AND {vis} LIMIT 1", (it["kind"], it["tmdb_id"], *params))
        if t:
            c = card(t)
        elif restricted:
            return None
        else:
            c = {"id": f"x-{it['kind']}-{it['tmdb_id']}", "external": True, "kind": it["kind"], "tmdb_id": it["tmdb_id"],
                 "name": it["title"], "year": it["year"], "genres": [],
                 "poster": tmdb.IMG + "w342" + it["poster_path"] if it.get("poster_path") else None,
                 "requested": (it["kind"], it["tmdb_id"]) in asked}
        c["platform"] = it["platform"]
        c["rank"] = it["rank"]
        return c

    by_key = {r["key"]: r for r in charts}
    sections = []
    for key, title in (("netflix-movie", "Netflix · Top 10 phim lẻ Việt Nam"), ("netflix-tv", "Netflix · Top 10 phim bộ Việt Nam")):
        if key in by_key:
            sections.append({"key": key, "platform": "Netflix", "title": title,
                             "subtitle": f"Bảng xếp hạng chính thức · {by_key[key].get('subtitle') or ''}".strip(" ·"),
                             "items": by_key[key]["items"]})
    others = by_key.get("platforms", {}).get("items", [])
    for pf in PLATFORMS[1:]:
        items = sorted((it for it in others if it["platform"] == pf), key=lambda it: it["rank"])
        if items:
            sections.append({"key": "pf-" + pf.lower().replace(" ", "-").replace("+", "plus"), "platform": pf,
                             "title": f"{pf} · Phổ biến nhất", "subtitle": "Theo độ phổ biến trên TMDB (thị trường Mỹ)",
                             "items": items})
    seen = set()
    for sec in sections:
        cards = []
        for it in sec["items"]:
            c = to_card(it)
            if c and c["id"] not in seen:
                seen.add(c["id"])
                cards.append(c)
        sec["items"] = cards
    return [s for s in sections if s["items"]]


def _asked(user):
    return {(r["kind"], r["tmdb_id"]) for r in db.q(
        "SELECT kind, tmdb_id FROM requests WHERE user_id=? AND status='pending' AND backlog=0", (user["id"],))}


def theatrical_cards(user, vis, params):
    """Phim chiếu rạp 12 tháng (library/theatrical.py): phim đã có -> thẻ thường; chưa có -> thẻ mờ để yêu cầu
    (tài khoản bị giới hạn danh mục chỉ thấy phim đã có)."""
    rows, updated = theatrical.items()
    restricted = access.allowed_category_ids(user) is not None
    asked = _asked(user)
    out = []
    for it in rows:
        t = db.q1(CARD_SQL + f" WHERE t.kind='movie' AND t.tmdb_id=? AND {vis} LIMIT 1", (it["tmdb_id"], *params))
        if t:
            c = card(t)
        elif restricted or not it.get("poster_path"):
            continue
        else:
            c = {"id": f"x-movie-{it['tmdb_id']}", "external": True, "kind": "movie", "tmdb_id": it["tmdb_id"],
                 "name": it["title"], "year": it["year"], "genres": [], "poster": tmdb.IMG + "w342" + it["poster_path"],
                 "requested": ("movie", it["tmdb_id"]) in asked}
        c["release"] = it["date"]
        c["release_country"] = it["country"]
        out.append(c)
    return out, updated


def hot_mixed(sections):
    """Xen kẽ các nền tảng theo thứ hạng: Netflix lẻ #1, Netflix bộ #1, Disney+ #1, … rồi tới #2."""
    out, i = [], 0
    while any(i < len(s["items"]) for s in sections):
        out += [s["items"][i] for s in sections if i < len(s["items"])]
        i += 1
    return out


@route()
async def hot(request):
    """Trang "Đang hot trên các nền tảng" (Xem tất cả)."""
    user = request.state.user
    vis, params = _visible(user)
    cur = db.get_setting("platform_charts") or {}
    return ok({"sections": hot_sections(user, vis, params), "platforms": PLATFORMS, "updated": cur.get("updated")})


# ---------- banner trang chủ ----------
# 5 ô, mỗi ô một lý do: (1) ghim tay / Netflix #1 · (2) phim lẻ mới ra mắt · (3) phim bộ có tập mới ·
# (4) gợi ý theo thể loại người này hay xem · (5) phim hay nên xem. Chỉ lấy phim có ảnh nền thật, bỏ phim đã xem hết,
# không trùng, trộn phim lẻ/phim bộ và thể loại. Đổi mỗi ngày theo từng người (trong ngày tải lại vẫn giữ nguyên).
# video YouTube đã lưu (ext_id 'yt-…') có kind='movie' nhưng là mục riêng: không lẫn vào phim lẻ, banner, phim tương tự
# phim bộ gom từ video YouTube/Facebook ('ser-…') cũng thuộc mục YouTube: không lên trang chủ / phim bộ thường (02/12/2026)
NOYT = "(t.ext_id IS NULL OR (t.ext_id NOT LIKE 'yt-%' AND t.ext_id NOT LIKE 'fb-%' AND t.ext_id NOT LIKE 'ser-%'))"
YT_CATS = ("am-nhac", "karaoke", "youtube-video", "phim-bo-online")
HERO_BASE = "t.backdrop IS NOT NULL AND t.backdrop NOT LIKE 'frame:%' AND " + NOYT


def _chart_ranks():
    """{(kind, tmdb_id): (platform, rank)} – Netflix trước, rồi các nền tảng khác."""
    out = {}
    for ch in (db.get_setting("platform_charts") or {}).get("rows", []):
        for it in ch["items"]:
            out.setdefault((it["kind"], it["tmdb_id"]), (it["platform"], it["rank"]))
    return out


def _finished_ids(user):
    """Phim lẻ đã xem hết + phim bộ đã xem hết mọi tập."""
    movies = {r["title_id"] for r in db.q("""SELECT p.title_id FROM progress p JOIN titles t ON t.id=p.title_id
                                             WHERE p.user_id=? AND p.finished=1 AND t.kind='movie'""", (user["id"],))}
    tv = {r["title_id"] for r in db.q("""SELECT p.title_id FROM progress p JOIN titles t ON t.id=p.title_id
            WHERE p.user_id=? AND p.finished=1 AND t.kind='tv' GROUP BY p.title_id
            HAVING COUNT(*) >= (SELECT COUNT(*) FROM episodes e WHERE e.title_id=p.title_id AND e.season>0)""", (user["id"],))}
    return movies | tv


def _fav_genres(user):
    """Thể loại người này xem nhiều nhất (90 ngày), theo thứ tự giảm dần."""
    cnt = {}
    for r in db.q("""SELECT t.genres FROM progress p JOIN titles t ON t.id=p.title_id
                     WHERE p.user_id=? AND p.updated_at>? GROUP BY p.title_id""", (user["id"], db.now() - 90 * 86400)):
        for g in _jl(r["genres"], [])[:2]:
            cnt[g] = cnt.get(g, 0) + 1
    return [g for g, _ in sorted(cnt.items(), key=lambda x: -x[1])]


def hero_items(user, vis, params):
    import random
    rnd = random.Random(f"{datetime.date.today()}|{user['id']}")
    ranks = _chart_ranks()
    skip = _finished_ids(user)
    picked, kinds, genres_used = [], {"movie": 0, "tv": 0}, set()

    def q(where, args=(), order="t.vote_count DESC", limit=40):
        return db.q(CARD_SQL + f" WHERE {HERO_BASE} AND {vis} AND {where} ORDER BY {order} LIMIT {limit}", (*params, *args))

    def fits(r, strict):
        if r["id"] in skip or any(p[0]["id"] == r["id"] for p in picked):
            return False
        if strict:
            g = (_jl(r["genres"], []) or [None])[0]
            if kinds[r["kind"]] >= 3 or (g and g in genres_used):
                return False
        return True

    def take(rows, reason, top=5):
        """Chọn ngẫu nhiên (theo ngày) trong vài ứng viên tốt nhất; ưu tiên có logo, giữ đa dạng."""
        for strict in (True, False):
            cand = [r for r in rows if fits(r, strict)]
            cand.sort(key=lambda r: not r["logo"])  # sort ổn định: giữ thứ tự ưu tiên, phim có logo lên trước
            if cand:
                r = rnd.choice(cand[:top])
                picked.append((r, reason(r) if callable(reason) else reason))
                kinds[r["kind"]] += 1
                g = (_jl(r["genres"], []) or [None])[0]
                if g:
                    genres_used.add(g)
                return True
        return False

    # 1. ghim tay, không có thì Netflix #1 đã có trong thư viện
    if not take(q("t.featured=1", order="t.updated_at DESC"), "Đề xuất", top=10):
        nf = [(rk, k, tid) for (k, tid), (pf, rk) in ranks.items() if pf == "Netflix"]
        for rk, k, tid in sorted(nf):
            if take(q("t.kind=? AND t.tmdb_id=?", (k, tid), limit=1), f"Top {rk} Netflix Việt Nam", top=1):
                break
    # 2. phim lẻ mới ra mắt: trong top nền tảng trước, rồi theo độ phổ biến
    rel = q("t.kind='movie' AND t.release_date>=? AND t.release_date<=?",
            (_days_ago(config.settings.badge_release_days), datetime.date.today().isoformat()), limit=60)
    take(sorted(rel, key=lambda r: (ranks.get(("movie", _tmdb(r)), ("", 99))[1], -(r["vote_count"] or 0))), "Mới ra mắt")
    # 3. phim bộ có tập mới lên sóng
    tv = [r for r in q("t.kind='tv' AND t.latest_at>?", (db.now() - 60 * 86400,), order="t.latest_at DESC", limit=80)
          if r["last_air"] and r["last_air"] >= _days_ago(config.settings.badge_air_days)]
    take(sorted(tv, key=lambda r: (ranks.get(("tv", _tmdb(r)), ("", 99))[1], -(r["vote_count"] or 0))), "Tập mới")
    # 4. gợi ý theo thể loại hay xem (chưa có lịch sử: thể loại xoay vòng theo ngày)
    favs = _fav_genres(user)
    pool = favs[:3] if favs else ["Hành Động", "Chính Kịch", "Hài", "Hình Sự", "Phiêu Lưu", "Lãng Mạn"]
    rnd.shuffle(pool)
    for g in pool:
        label = f"Vì bạn hay xem {g.lower()}" if favs else f"Gợi ý {g.lower()}"
        if take(q("t.genres LIKE ? AND t.rating>=7 AND t.vote_count>=200", (f'%"{g}"%',), limit=40), label):
            break
    # 5. + lấp ô trống: phim hay nên xem (điểm cao, nhiều lượt đánh giá), xoay vòng mỗi ngày
    best = list(q("t.rating>=7.5 AND t.vote_count>=1000", limit=300))
    rnd.shuffle(best)
    while len(picked) < 5 and take(best, "Phim hay nên xem", top=len(best)):
        pass
    # dự phòng (thư viện chưa có điểm TMDB…): phim mới thêm có ảnh nền, kể cả ảnh tự cắt từ video
    if len(picked) < 5:
        recent = db.q(CARD_SQL + f" WHERE t.backdrop IS NOT NULL AND {NOYT} AND {vis} ORDER BY COALESCE(t.latest_at,t.added_at) DESC LIMIT 20", params)
        while len(picked) < 5 and take(recent, "Mới thêm", top=1):
            pass
    out = []
    for r, reason in picked[:5]:
        c = card(r, detail=True)
        c["reason"] = reason
        out.append(c)
    return out


def _tmdb(r):
    return r["tmdb_id"]


def collection_rows(vis, params):
    """Bộ sưu tập quản trị tự tạo (Cài đặt trang chủ): giữ đúng thứ tự phim đã xếp, bỏ phim người xem không được thấy."""
    out = []
    for c in db.get_setting("home_collections") or []:
        ids = [i for i in c.get("title_ids") or [] if isinstance(i, str)][:60]
        if not ids or not c.get("title"):
            continue
        rs = {r["id"]: r for r in db.q(CARD_SQL + f" WHERE t.id IN ({','.join('?' * len(ids))}) AND {vis}", (*ids, *params))}
        items = [card(rs[i]) for i in ids if i in rs]
        if items:
            out.append({"key": f"col-{c['id']}", "title": c["title"], "subtitle": c.get("subtitle") or None, "items": items})
    return out


def apply_home_layout(rows, user, vis, params):
    """Thứ tự + ẩn hàng theo quản trị (settings.home_layout); bộ sưu tập mặc định đứng sau 'Đang hot'."""
    cols = collection_rows(vis, params)
    if cols:
        at = next((i + 1 for i, r in enumerate(rows) if r["key"] == "hot"), min(2, len(rows)))
        rows = rows[:at] + cols + rows[at:]
    lay = db.get_setting("home_layout") or {}
    hidden = set(lay.get("hidden") or [])
    rows = [r for r in rows if r["key"] not in hidden]
    order = {k: i for i, k in enumerate(lay.get("order") or [])}
    if order:
        # hàng có trong danh sách thứ tự xếp theo đó; hàng mới (chưa có trong danh sách) giữ vị trí tương đối, đứng sau
        base = len(order)
        rows = [r for _, r in sorted(enumerate(rows), key=lambda x: (order.get(x[1]["key"], base + x[0]),))]
    return rows


def notifications_for(user, days=21):
    """Thông báo của hồ sơ: tập mới của phim trong danh sách/đang xem dở + phim yêu cầu đã có. Mới nhất trước."""
    vis, params = _visible(user)
    since = db.now() - days * 86400
    items = []
    rs = db.q(f"""SELECT t.id, t.title_vi, t.title_en, t.poster, COUNT(e.id) AS n, MAX(e.added_at) AS ts,
                         MIN(e.season * 10000 + e.episode) AS first_se, MAX(e.season * 10000 + e.episode) AS last_se
                  FROM episodes e JOIN titles t ON t.id=e.title_id
                  WHERE e.added_at > ? AND e.season > 0 AND t.kind='tv' AND {vis}
                    AND EXISTS (SELECT 1 FROM files f WHERE f.episode_id=e.id AND f.status='active')
                    AND (t.id IN (SELECT title_id FROM watchlist WHERE user_id=?)
                         OR t.id IN (SELECT title_id FROM progress WHERE user_id=? AND updated_at > ?))
                    AND e.added_at > COALESCE((SELECT MAX(p.updated_at) FROM progress p WHERE p.user_id=? AND p.title_id=t.id
                                               AND p.episode_id=(SELECT e2.id FROM episodes e2 WHERE e2.title_id=t.id
                                                   ORDER BY e2.season DESC, e2.episode DESC LIMIT 1)), 0)
                  GROUP BY t.id ORDER BY ts DESC LIMIT 30""",
              (since, *params, user["id"], user["id"], db.now() - 120 * 86400, user["id"]))
    for r in rs:
        def se(v):
            return f"S{v // 10000}E{v % 10000:02d}"
        rng = se(r["first_se"]) if r["first_se"] == r["last_se"] else f"{se(r['first_se'])}–{se(r['last_se'])}"
        items.append({"kind": "episodes", "ts": r["ts"], "title_id": r["id"], "name": r["title_vi"] or r["title_en"],
                      "text": f"{r['n']} tập mới ({rng})" if r["n"] > 1 else f"Tập mới {rng}",
                      "poster": img(r["id"], "poster", r["poster"], 185)})
    for r in db.q("""SELECT r.id, r.title_id, r.title, r.updated_at, t.title_vi, t.poster FROM requests r JOIN titles t ON t.id=r.title_id
                     WHERE r.user_id=? AND r.status='available' AND r.backlog=0 AND r.updated_at > ?
                     ORDER BY r.updated_at DESC LIMIT 30""", (user["id"], since)):
        items.append({"kind": "request", "ts": r["updated_at"], "title_id": r["title_id"], "name": r["title_vi"] or r["title"],
                      "text": "Phim bạn yêu cầu đã có", "poster": img(r["title_id"], "poster", r["poster"], 185)})
    items.sort(key=lambda x: -x["ts"])
    seen = (db.q1("SELECT notif_seen_at FROM users WHERE id=?", (user["id"],)) or [None])[0] or 0
    for it in items:
        it["unread"] = it["ts"] > seen
    return items[:40]


@route()
async def notifications(request):
    items = await run_in_threadpool(notifications_for, request.state.user)
    return ok({"items": items, "unread": sum(1 for i in items if i["unread"])})


@route()
async def notifications_seen(request):
    u = request.state.user
    db.x("UPDATE users SET notif_seen_at=? WHERE id=?", (db.now(), u["id"]))
    return ok()


@route()
async def home(request):
    user = request.state.user
    vis, params = _visible(user)
    rows = []
    cw = continue_watching(user)
    if cw:
        rows.append({"key": "continue", "title": "Xem tiếp", "items": cw, "wide": True})
    wl = db.q(CARD_SQL + f" JOIN watchlist w ON w.title_id=t.id AND w.user_id=? WHERE {vis} ORDER BY w.added_at DESC LIMIT 30",
              (user["id"], *params))
    if wl:
        rows.append({"key": "watchlist", "title": "Danh sách của tôi", "items": [card(r) for r in wl]})
    hot_items = hot_mixed(hot_sections(user, vis, params))
    if hot_items:
        rows.append({"key": "hot", "title": "Đang hot trên các nền tảng", "subtitle": " · ".join(PLATFORMS),
                     "items": hot_items[:24], "link": "/hot"})
    new_m = db.q(CARD_SQL + f" WHERE t.kind='movie' AND {NOYT} AND {vis} ORDER BY t.added_at DESC LIMIT 24", params)
    if new_m:
        rows.append({"key": "new-movies", "title": "Phim lẻ mới thêm", "items": [card(r) for r in new_m], "link": "/browse?kind=movie&sort=added"})
    new_tv = db.q(CARD_SQL + f" WHERE t.kind='tv' AND {NOYT} AND {vis} ORDER BY COALESCE(t.latest_at,t.added_at) DESC LIMIT 24", params)
    if new_tv:
        rows.append({"key": "new-tv", "title": "Phim bộ mới cập nhật", "items": [card(r) for r in new_tv], "link": "/browse?kind=tv&sort=updated"})
    yt = db.q(CARD_SQL + f" WHERE (t.ext_id LIKE 'yt-%' OR t.ext_id LIKE 'fb-%') AND {vis} ORDER BY t.added_at DESC LIMIT 24", params)
    if yt:   # một hàng riêng "YouTube" (thay cho các hàng danh mục Âm nhạc / YouTube – Video)
        rows.append({"key": "youtube", "title": "YouTube", "subtitle": "Video & nhạc đã lưu", "items": [card(r) for r in yt],
                     "link": "/youtube", "yt": True})
    from .explore import home_row  # tránh import vòng
    ex = home_row(user)
    if ex:
        rows.append(ex)
    cats = db.q("SELECT id, slug, name, kind FROM categories ORDER BY kind, sort")
    allowed = access.allowed_category_ids(user)
    for c in cats:
        if allowed is not None and c["id"] not in allowed:
            continue
        if c["slug"] in YT_CATS:   # đã gộp vào hàng "YouTube"
            continue
        if c["slug"] == THEATRICAL_SLUG:  # danh mục tự động: phim chiếu rạp 12 tháng (có cả phim chưa có để yêu cầu)
            th, _ = theatrical_cards(user, vis, params)
            if th:
                rows.append({"key": "cat-" + c["slug"], "title": c["name"], "subtitle": "Chiếu rạp 12 tháng gần nhất",
                             "items": th[:24], "link": "/chieu-rap"})
            continue
        items = db.q(CARD_SQL + f" WHERE t.category_id IN ({_cat_ids_sql(c['slug'])}) AND {vis} "
                     "ORDER BY COALESCE(t.latest_at,t.added_at) DESC LIMIT 24", (*_cat_slugs(c["slug"]), *params))
        if items:
            cs = [card(r) for r in items]
            row = {"key": "cat-" + c["slug"], "title": c["name"], "items": cs, "link": f"/browse?category={c['slug']}"}
            if all(x.get("wide") for x in cs):   # hàng phim bộ YouTube/Facebook: thẻ ngang
                row["yt"] = True
            rows.append(row)
    rows = apply_home_layout(rows, user, vis, params)
    # yêu cầu phim đã có mà người này chưa xem thông báo
    notices = [{"id": r["id"], "title_id": r["title_id"], "name": r["title_vi"] or r["title"]}
               for r in db.q("""SELECT r.id, r.title_id, r.title, t.title_vi FROM requests r JOIN titles t ON t.id=r.title_id
                                WHERE r.user_id=? AND r.status='available' AND r.seen_at IS NULL AND r.backlog=0 ORDER BY r.updated_at DESC""",
                             (user["id"],))]
    return ok({"hero": hero_items(user, vis, params), "rows": rows, "notices": notices})


SORTS = {"added": "t.added_at DESC", "updated": "COALESCE(t.latest_at,t.added_at) DESC", "rating": "t.rating DESC NULLS LAST",
         "year": "t.year DESC NULLS LAST", "title": "t.title_vi COLLATE NOCASE ASC"}


def _fts_query(q):
    words = [w for w in re.findall(r"[a-z0-9]+", security.fold(q)) if w]
    return " ".join(f'"{w}"*' for w in words[:8])


@route()
async def browse(request):
    user = request.state.user
    p = request.query_params
    vis, params = _visible(user)
    where, args = [vis], list(params)
    if p.get("kind") in ("movie", "tv"):
        where.append("t.kind=?")
        args.append(p["kind"])
    if p.get("category") not in YT_CATS:   # duyệt phim: không lẫn video YouTube (trừ khi mở đúng danh mục YouTube)
        where.append(NOYT)
    if p.get("category"):
        where.append(f"t.category_id IN ({_cat_ids_sql(p['category'])})")
        args += _cat_slugs(p["category"])
    if p.get("genre"):
        where.append("EXISTS (SELECT 1 FROM json_each(t.genres) j WHERE j.value=?)")
        args.append(genre_lib.short(p["genre"]))  # liên kết cũ "Phim Hài" vẫn lọc được
    if p.get("country"):
        where.append("EXISTS (SELECT 1 FROM json_each(t.countries) j WHERE j.value=?)")
        args.append(p["country"])
    if p.get("year"):
        y = p["year"]
        if re.fullmatch(r"\d{4}s", y):
            where.append("t.year BETWEEN ? AND ?")
            args += [int(y[:4]), int(y[:4]) + 9]
        elif y.isdigit():
            where.append("t.year=?")
            args.append(int(y))
    if p.get("quality") == "4k":
        where.append("EXISTS (SELECT 1 FROM files f WHERE f.title_id=t.id AND f.height>=2000)")
    if p.get("q"):
        fq = _fts_query(p["q"])
        if fq:
            where.append("t.rowid IN (SELECT rowid FROM titles_fts WHERE titles_fts MATCH ?)")
            args.append(fq)
    order = SORTS.get(p.get("sort") or "updated", SORTS["updated"])
    if p.get("category") == "phim-bo-online" and not p.get("sort"):   # phim bộ YouTube: ngẫu nhiên mỗi lần mở (02/12/2026)
        order = "RANDOM()"
    try:
        page = max(1, int(p.get("page") or 1))
        size = min(96, max(12, int(p.get("size") or 48)))
    except ValueError:
        raise ApiError(400, "Tham số không hợp lệ")
    w = " AND ".join(where)
    total = db.q1(f"SELECT COUNT(*) FROM titles t WHERE {w}", args)[0]
    rs = db.q(CARD_SQL + f" WHERE {w} ORDER BY {order} LIMIT ? OFFSET ?", (*args, size, (page - 1) * size))
    facets = {}
    if p.get("facets") == "1":
        base_w, base_a = [vis] + ([] if p.get("category") in YT_CATS else [NOYT]), list(params)
        if p.get("kind") in ("movie", "tv"):
            base_w.append("t.kind=?")
            base_a.append(p["kind"])
        bw = " AND ".join(base_w)
        facets["genres"] = [r[0] for r in db.q(f"SELECT j.value, COUNT(*) n FROM titles t, json_each(t.genres) j WHERE {bw} GROUP BY j.value ORDER BY n DESC LIMIT 40", base_a)]
        facets["countries"] = [r[0] for r in db.q(f"SELECT j.value, COUNT(*) n FROM titles t, json_each(t.countries) j WHERE {bw} GROUP BY j.value ORDER BY n DESC LIMIT 30", base_a)]
        ys = [r[0] for r in db.q(f"SELECT DISTINCT t.year FROM titles t WHERE {bw} AND t.year IS NOT NULL ORDER BY t.year DESC", base_a)]
        facets["years"] = ys
    return ok({"items": [card(r) for r in rs], "total": total, "page": page, "size": size, "facets": facets})


@route()
async def search(request):
    user = request.state.user
    q = (request.query_params.get("q") or "").strip()
    only_yt = request.query_params.get("yt") == "1"   # mục YouTube: chỉ video YouTube đã lưu, không lẫn phim
    if only_yt and not q:   # chưa gõ gì -> toàn bộ video đã tải về (mới nhất trước); cat=am-nhac|karaoke|youtube-video
        vis, params = _visible(user)
        cat = request.query_params.get("cat") or ""
        chan = (request.query_params.get("channel") or "").strip()
        w, a = "", []
        if cat in YT_CATS:
            w, a = " AND t.category_id IN (SELECT id FROM categories WHERE slug=?)", [cat]
        base = f"(t.ext_id LIKE 'yt-%' OR t.ext_id LIKE 'fb-%') AND {vis}{w}"
        # danh sách kênh (theo mục đang chọn) để chọn lọc: nhiều video trước
        chans = [{"name": r["channel"], "n": r["n"]} for r in db.q(
            f"SELECT t.channel, COUNT(*) n FROM titles t WHERE {base} AND COALESCE(t.channel,'')<>'' GROUP BY t.channel "
            "ORDER BY n DESC, t.channel COLLATE NOCASE", (*params, *a))]
        if chan:
            w, a = w + " AND t.channel=?", a + [chan]
        # tổng thật + phân trang (limit/offset; mặc định 500 như cũ cho app TV/điện thoại)
        try:
            lim = max(1, min(2000, int(request.query_params.get("limit") or 500)))
            off = max(0, int(request.query_params.get("offset") or 0))
        except ValueError:
            raise ApiError(400, "limit/offset không hợp lệ")
        total = db.q1(f"SELECT COUNT(*) FROM titles t WHERE (t.ext_id LIKE 'yt-%' OR t.ext_id LIKE 'fb-%') AND {vis}{w}", (*params, *a))[0]
        if request.query_params.get("order") == "mix":
            # app: video chính người này yêu cầu lên đầu (mới yêu cầu trước), còn lại xáo ngẫu nhiên theo seed
            # (cùng seed -> cùng thứ tự, nên tải thêm trang sau không lặp / sót video)
            import random
            try:
                seed = int(request.query_params.get("seed") or 0)
            except ValueError:
                seed = 0
            rows = db.q(f"SELECT t.id, t.ext_id FROM titles t WHERE (t.ext_id LIKE 'yt-%' OR t.ext_id LIKE 'fb-%') AND {vis}{w} ORDER BY t.id", (*params, *a))
            rank = {}
            # 02/12/2026: chỉ video mình yêu cầu đã tải xong trong 24 giờ qua (tối đa 12) lên đầu – quản trị yêu cầu gần hết
            # thư viện nên trước đây danh sách gần như luôn theo thứ tự mới tải; còn lại xáo ngẫu nhiên mỗi lần mở
            for r in db.q("SELECT yt_id, MAX(updated_at) at FROM yt_requests WHERE user_id=? AND status='ready' AND updated_at>? "
                          "GROUP BY yt_id ORDER BY at DESC LIMIT 12", (user["id"], db.now() - 86400)):
                rank[("fb-" if r["yt_id"].isdigit() and len(r["yt_id"]) > 11 else "yt-") + r["yt_id"]] = r["at"] or 0
            mine = sorted((r for r in rows if r["ext_id"] in rank), key=lambda r: -rank[r["ext_id"]])
            # hàng "Kênh": kênh có video mình yêu cầu lên trước (yêu cầu gần nhất trước), còn lại xáo cùng seed
            crank = {}
            for r in db.q("SELECT channel, ext_id FROM titles WHERE ext_id IN (%s)" % ",".join("?" * len(rank)), list(rank)) if rank else []:
                if r["channel"]:
                    crank[r["channel"]] = max(crank.get(r["channel"], 0), rank[r["ext_id"]])
            cm = sorted((c for c in chans if c["name"] in crank), key=lambda c: -crank[c["name"]])
            cr = [c for c in chans if c["name"] not in crank]
            random.Random(seed ^ 0x5EED).shuffle(cr)
            chans = cm + cr
            rest = [r for r in rows if r["ext_id"] not in rank]
            random.Random(seed).shuffle(rest)
            order = [r["id"] for r in mine + rest][off:off + lim]
            by = {r["id"]: r for r in db.q(CARD_SQL + " WHERE t.id IN (%s)" % ",".join("?" * len(order)), order)} if order else {}
            items = [dict(card(by[i]), mine=k < len(mine) - off) for k, i in enumerate(order) if i in by]
            return ok({"items": items, "external": [], "channels": chans, "total": total, "mine": len(mine)})
        rs = db.q(CARD_SQL + f" WHERE (t.ext_id LIKE 'yt-%' OR t.ext_id LIKE 'fb-%') AND {vis}{w} ORDER BY t.added_at DESC, t.id LIMIT ? OFFSET ?", (*params, *a, lim, off))
        return ok({"items": [card(r) for r in rs], "external": [], "channels": chans, "total": total})
    if len(q) < 1:
        return ok({"items": []})
    vis, params = _visible(user)
    fq = _fts_query(q)
    items = []
    if fq:
        rs = db.q(CARD_SQL + f""" JOIN (SELECT rowid AS rid, rank FROM titles_fts WHERE titles_fts MATCH ?) s ON s.rid=t.rowid
                  WHERE {vis}{" AND (t.ext_id LIKE 'yt-%' OR t.ext_id LIKE 'fb-%')" if only_yt else ""} ORDER BY s.rank LIMIT 30""", (fq, *params))
        items = [card(r) for r in rs]
        if only_yt:
            return ok({"items": items, "external": []})
    from .explore import search_external  # tránh import vòng
    return ok({"items": items, "external": search_external(user, q)})


@route()
async def title_detail(request):
    user = request.state.user
    tid = request.path_params["id"]
    if not access.can_see(user, tid):
        raise ApiError(404, "Không tìm thấy phim")
    t = db.q1(CARD_SQL + " WHERE t.id=?", (tid,))
    full = db.q1("SELECT * FROM titles WHERE id=?", (tid,))
    c = card(t, detail=True)
    cat = db.q1("SELECT slug, name FROM categories WHERE id=?", (full["category_id"],))
    c.update({"original_title": full["original_title"], "tagline": full["tagline"], "countries": _jl(full["countries"], []),
              "directors": _jl(full["directors"], []), "cast": _jl(full["cast"], [])[:12], "trailer_key": full["trailer_key"],
              "runtime": full["runtime"], "content_rating": full["content_rating"], "collection": full["collection"],
              "vote_count": full["vote_count"], "category": dict(cat) if cat else None, "genres": _jl(full["genres"], []),
              "backdrop_hd": img(tid, "backdrop", full["backdrop"], 1920), "tmdb_id": full["tmdb_id"]})
    for person in c["cast"]:
        if person.get("profile"):
            person["photo"] = tmdb.IMG + "w185" + person.pop("profile")
    c["in_watchlist"] = db.q1("SELECT 1 FROM watchlist WHERE user_id=? AND title_id=?", (user["id"], tid)) is not None
    files = db.q("SELECT id, episode_id, quality, source, vcodec, height, duration, audio, subs, size, vi_burn, "
                  "EXISTS(SELECT 1 FROM sub_jobs j WHERE j.file_id=files.id AND j.state='done') AS vi_gen "
                  "FROM files WHERE title_id=? AND status='active'", (tid,))
    prog = {r["episode_id"]: dict(r) for r in db.q("SELECT episode_id, position, duration, finished, updated_at FROM progress WHERE user_id=? AND title_id=?", (user["id"], tid))}

    def file_info(f):
        audio = _jl(f["audio"], [])
        subs = _jl(f["subs"], [])
        return {"id": f["id"], "label": " ".join(x for x in (f["quality"], f["source"]) if x) or "Bản phim",
                "audio_count": len(audio), "has_vi_audio": f["vi_burn"] == "tm" or any(a.get("lang") in ("vie", "vi") for a in audio),
                "has_vi_sub": f["vi_burn"] == "sub" or any(s.get("lang") in ("vi", "vie") for s in subs),
                "vi_machine": bool(f["vi_gen"]), "duration": f["duration"]}

    if t["kind"] == "movie":
        c["files"] = [file_info(f) for f in files if not f["episode_id"]]
        p = prog.get("")
        c["progress"] = {"position": p["position"], "duration": p["duration"], "finished": bool(p["finished"])} if p else None
        c["duration"] = max([f["duration"] or 0 for f in files] or [0]) or None
    else:
        by_ep = {}
        for f in files:
            by_ep.setdefault(f["episode_id"], []).append(f)
        seasons = {r["number"]: dict(r) for r in db.q("SELECT number, name, overview, air_date FROM seasons WHERE title_id=?", (tid,))}
        out = {}
        for e in db.q("SELECT * FROM episodes WHERE title_id=? ORDER BY season, episode", (tid,)):
            if e["id"] not in by_ep:
                continue
            fl = by_ep[e["id"]]
            p = prog.get(e["id"])
            s = out.setdefault(e["season"], {"number": e["season"], "name": (seasons.get(e["season"]) or {}).get("name")
                                             or ("Phần bổ sung" if e["season"] == 0 else f"Phần {e['season']}"), "episodes": []})
            s["episodes"].append({"id": e["id"], "season": e["season"], "episode": e["episode"],
                                  "name": e["name"] or (f"Tập {e['episode']}" if e["season"] else "Video thêm"),
                                  "overview": e["overview"], "air_date": e["air_date"],
                                  "still": f"/img/{tid}/still/300?n={e['id']}" if thumbs.has_still(e["still"]) else None,
                                  "duration": max(f["duration"] or 0 for f in fl) or None,
                                  "new": e["added_at"] > db.now() - 3 * 86400 or bool(
                                      e["air_date"] and _days_ago(config.settings.badge_air_days) <= e["air_date"]
                                      <= datetime.date.today().isoformat()),
                                  "progress": {"position": p["position"], "duration": p["duration"], "finished": bool(p["finished"])} if p else None,
                                  "files": [file_info(f) for f in fl]})
        c["seasons"] = [out[k] for k in sorted(out, key=lambda n: (n == 0, n))]
        # tập nên xem tiếp
        last = max(prog.values(), key=lambda p: p["updated_at"]) if prog else None
        nxt = None
        all_eps = [e for s in c["seasons"] for e in s["episodes"] if e["season"] > 0]
        if last:
            idx = next((i for i, e in enumerate(all_eps) if e["id"] == last["episode_id"]), None)
            if idx is not None:
                nxt = all_eps[idx] if not last["finished"] else (all_eps[idx + 1] if idx + 1 < len(all_eps) else None)
        if not nxt and all_eps:
            nxt = all_eps[0]
        c["up_next"] = {"episode_id": nxt["id"], "label": f"S{nxt['season']} · Tập {nxt['episode']}" if len(c["seasons"]) > 1 else f"Tập {nxt['episode']}",
                        "position": (nxt["progress"] or {}).get("position") if nxt["progress"] and not nxt["progress"]["finished"] else 0} if nxt else None
    vis, params = _visible(user)
    genres = _jl(full["genres"], [])
    sim = db.q(CARD_SQL + f""" WHERE t.id<>? AND t.kind=? AND {vis} AND COALESCE(t.ext_id LIKE 'yt-%' OR t.ext_id LIKE 'fb-%', 0)={int((full["ext_id"] or "")[:3] in ("yt-", "fb-"))} ORDER BY
               (t.category_id=?) + (SELECT COUNT(*) FROM json_each(t.genres) j WHERE j.value IN (SELECT value FROM json_each(?))) DESC,
               t.rating DESC NULLS LAST LIMIT 18""", (tid, t["kind"], *params, full["category_id"], json.dumps(genres)))
    c["similar"] = [card(r) for r in sim]
    return ok(c)


@route()
async def watchlist_toggle(request):
    user = request.state.user
    tid = request.path_params["id"]
    if request.method == "DELETE":
        db.x("DELETE FROM watchlist WHERE user_id=? AND title_id=?", (user["id"], tid))
        return ok({"in_watchlist": False})
    if not access.can_see(user, tid):
        raise ApiError(404, "Không tìm thấy phim")
    db.x("INSERT OR IGNORE INTO watchlist(user_id,title_id,added_at) VALUES(?,?,?)", (user["id"], tid, db.now()))
    return ok({"in_watchlist": True})


@route()
async def my_list(request):
    user = request.state.user
    vis, params = _visible(user)
    rs = db.q(CARD_SQL + f" JOIN watchlist w ON w.title_id=t.id AND w.user_id=? WHERE {vis} ORDER BY w.added_at DESC", (user["id"], *params))
    return ok({"items": [card(r) for r in rs]})


@route()
async def history(request):
    user = request.state.user
    rs = db.q("""SELECT p.*, t.title_vi, t.kind, e.season, e.episode FROM progress p JOIN titles t ON t.id=p.title_id
                 LEFT JOIN episodes e ON e.id=p.episode_id WHERE p.user_id=? ORDER BY p.updated_at DESC LIMIT 300""", (user["id"],))
    items = []
    for r in rs:
        t = db.q1(CARD_SQL + " WHERE t.id=?", (r["title_id"],))
        c = card(t)
        c.update({"episode_id": r["episode_id"] or None, "season": r["season"], "episode": r["episode"], "position": r["position"],
                  "duration": r["duration"], "finished": bool(r["finished"]), "updated_at": r["updated_at"]})
        items.append(c)
    return ok({"items": items})


@route()
async def history_delete(request):
    user = request.state.user
    tid = request.path_params["id"]
    db.x("DELETE FROM progress WHERE user_id=? AND title_id=?", (user["id"], tid))
    return ok()


@route()
async def mark_watched(request):
    user = request.state.user
    d = await body(request)
    tid, eid, watched = d.get("title_id"), d.get("episode_id") or "", bool(d.get("watched", True))
    if not access.can_see(user, tid):
        raise ApiError(404, "Không tìm thấy phim")
    if watched:
        dur = (db.q1("SELECT MAX(duration) FROM files WHERE title_id=? AND (episode_id IS ? OR episode_id=?)", (tid, eid or None, eid)) or [0])[0] or 1
        db.x("""INSERT INTO progress(user_id,title_id,episode_id,position,duration,finished,updated_at) VALUES(?,?,?,?,?,1,?)
                ON CONFLICT(user_id,title_id,episode_id) DO UPDATE SET finished=1, position=excluded.position, updated_at=excluded.updated_at""",
             (user["id"], tid, eid, dur, dur, db.now()))
    else:
        db.x("DELETE FROM progress WHERE user_id=? AND title_id=? AND episode_id=?", (user["id"], tid, eid))
    return ok()


async def image(request):
    try:
        require_user(request)
    except ApiError:
        return Response(status_code=401)
    tid, kind, w = request.path_params["id"], request.path_params["kind"], request.path_params["w"]
    path = images.path_for(tid, kind, w, request.query_params.get("n"))
    if not path:
        return Response(status_code=404)
    return FileResponse(path, media_type="image/webp", headers={"Cache-Control": "private, max-age=604800"})


# ---------- yêu cầu phim ----------
@route()
async def request_search(request):
    q = (request.query_params.get("q") or "").strip()
    kind = request.query_params.get("kind") or "movie"
    if not q:
        return ok({"items": []})
    if not tmdb.enabled():
        raise ApiError(400, "Máy chủ chưa cấu hình TMDB")
    try:
        items = tmdb.search(kind, q)
    except tmdb.TmdbError as e:
        raise ApiError(502, str(e))
    from .library import cleanup
    cleaned = cleanup.cleaned_keys()
    for it in items:
        it["available"] = db.q1("SELECT id FROM titles WHERE kind=? AND tmdb_id=? AND status IN ('active','review')", (kind, it["tmdb_id"]))
        it["available"] = it["available"]["id"] if it["available"] else None
        it["cleaned"] = not it["available"] and (kind, it["tmdb_id"]) in cleaned  # đã dọn để tiết kiệm chỗ – yêu cầu lại được
    return ok({"items": items})


@route()
async def requests_list(request):
    user = request.state.user
    rs = db.q("SELECT r.*, u.username FROM requests r JOIN users u ON u.id=r.user_id WHERE r.user_id=? AND r.backlog=0 ORDER BY r.created_at DESC", (user["id"],))
    return ok({"items": [dict(r) for r in rs]})


@route()
async def request_create(request):
    user = request.state.user
    d = await body(request)
    title = (d.get("title") or "").strip()
    if not title:
        raise ApiError(400, "Nhập tên phim")
    if db.q1("SELECT 1 FROM requests WHERE user_id=? AND status='pending' AND backlog=0 AND ((tmdb_id IS NOT NULL AND tmdb_id=?) OR title=?)",
             (user["id"], d.get("tmdb_id"), title)):
        raise ApiError(400, "Bạn đã yêu cầu phim này rồi")
    db.x("INSERT INTO requests(user_id,kind,tmdb_id,title,year,poster_url,note,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?)",
         (user["id"], d.get("kind") if d.get("kind") in ("movie", "tv") else "movie", d.get("tmdb_id"), title[:200], d.get("year"),
          d.get("poster_url"), (d.get("note") or "")[:500], db.now(), db.now()))
    wishes.fulfill()  # phim đã có sẵn -> chuyển "Đã có" ngay
    notify.send("requests", f"🙏 {user['display_name'] or user['username']} yêu cầu: {title[:120]}"
                + (f" ({d.get('year')})" if d.get("year") else ""))
    return ok()


@route()
async def theatrical_list(request):
    user = request.state.user
    vis, params = _visible(user)
    items, updated = theatrical_cards(user, vis, params)
    return ok({"items": items, "updated": updated, "window_days": theatrical.WINDOW_DAYS})


@route()
async def requests_seen(request):
    """Người yêu cầu đã xem/đóng thông báo "phim đã có"."""
    user = request.state.user
    d = await body(request)
    ids = [int(i) for i in (d.get("ids") or [])][:100]
    for i in ids:
        db.x("UPDATE requests SET seen_at=? WHERE id=? AND user_id=?", (db.now(), i, user["id"]))
    return ok()


routes = [
    Route("/api/categories", categories),
    Route("/api/home", home),
    Route("/api/hot", hot),
    Route("/api/theatrical", theatrical_list),
    Route("/api/titles", browse),
    Route("/api/search", search),
    Route("/api/titles/{id}", title_detail),
    Route("/api/watchlist", my_list),
    Route("/api/watchlist/{id}", watchlist_toggle, methods=["POST", "DELETE"]),
    Route("/api/history", history),
    Route("/api/history/{id}", history_delete, methods=["DELETE"]),
    Route("/api/watched", mark_watched, methods=["POST"]),
    Route("/api/requests", requests_list),
    Route("/api/requests", request_create, methods=["POST"]),
    Route("/api/requests/seen", requests_seen, methods=["POST"]),
    Route("/api/notifications", notifications),
    Route("/api/notifications/seen", notifications_seen, methods=["POST"]),
    Route("/api/requests/search", request_search),
    Route("/img/{id}/{kind}/{w}", image),
]
