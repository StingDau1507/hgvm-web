"""API mục "Khám phá": phim TMDB chưa có trong thư viện (library/discover.py), xem thông tin và gửi yêu cầu tải.

Tài khoản bị giới hạn danh mục / tài khoản trẻ em không thấy mục này (giống thẻ "chưa có" ở hàng Đang hot).
"""
import json

from starlette.routing import Route

from . import access, db
from .catalog import _fts_query, _jl
from .library import cloud, discover, genres as genre_lib, tmdb
from .web import ApiError, ok, route

SORTS = {"popular": "d.popularity DESC", "rating": "d.rating DESC, d.vote_count DESC", "new": "d.release_date DESC NULLS LAST",
         "votes": "d.vote_count DESC"}
LANGS = [("ko", "Hàn Quốc"), ("zh", "Trung Quốc"), ("cn", "Hồng Kông (Quảng Đông)"), ("ja", "Nhật Bản"), ("th", "Thái Lan"),
         ("vi", "Việt Nam"), ("en", "Âu Mỹ (tiếng Anh)"), ("other", "Khác")]
NOT_OWNED = """NOT EXISTS (SELECT 1 FROM titles t WHERE t.kind=d.kind AND t.tmdb_id=d.tmdb_id AND t.status IN ('active','review'))"""


def _restricted(user):
    return access.allowed_category_ids(user) is not None


def _asked_all(user):
    """{(kind, tmdb_id): 'mine' | 'other'} – yêu cầu đang chờ của mình / của người khác."""
    out = {}
    for r in db.q("SELECT kind, tmdb_id, user_id FROM requests WHERE status IN ('pending','approved') AND tmdb_id IS NOT NULL AND backlog=0"):
        k = (r["kind"], r["tmdb_id"])
        if r["user_id"] == user["id"]:
            out[k] = "mine"
        else:
            out.setdefault(k, "other")
    return out


def ext_card(r, asked):
    st = asked.get((r["kind"], r["tmdb_id"]))
    return {"id": f"x-{r['kind']}-{r['tmdb_id']}", "external": True, "kind": r["kind"], "tmdb_id": r["tmdb_id"],
            "name": r["title_vi"], "name_en": r["title_en"], "year": r["year"],
            "rating": round(r["rating"], 1) if r["rating"] else None, "genres": _jl(r["genres"], [])[:3],
            "poster": tmdb.IMG + "w342" + r["poster_path"] if r["poster_path"] else None,
            "source": r["src"] > 0, "requested": st == "mine", "requested_other": st == "other"}


def search_external(user, q, limit=24):
    """Phim chưa có khớp từ khoá (cho trang Tìm kiếm)."""
    if _restricted(user):
        return []
    fq = _fts_query(q)
    if not fq:
        return []
    rs = db.q(f"""SELECT d.* FROM discover d JOIN (SELECT rowid AS rid, rank FROM discover_fts WHERE discover_fts MATCH ?) s
                  ON s.rid=d.id WHERE d.hidden=0 AND {NOT_OWNED}
                  ORDER BY s.rank * (1 + MIN(COALESCE(d.popularity, 0), 200) / 100.0) LIMIT ?""", (fq, limit))
    asked = _asked_all(user)
    return [ext_card(r, asked) for r in rs]


def home_row(user, limit=24):
    """Hàng trang chủ: phim phổ biến chưa có nhưng đã có nguồn trên cloud (bấm yêu cầu là tải được)."""
    if _restricted(user):
        return None
    rs = db.q(f"""SELECT d.* FROM discover d WHERE d.hidden=0 AND d.src>0 AND {NOT_OWNED}
                  ORDER BY d.popularity DESC LIMIT ?""", (limit,))
    if not rs:
        return None
    asked = _asked_all(user)
    return {"key": "explore", "title": "Khám phá thêm", "subtitle": "Chưa có trong thư viện · có nguồn, bấm yêu cầu để tải về",
            "items": [ext_card(r, asked) for r in rs], "link": "/kham-pha?source=1"}


@route()
async def explore(request):
    user = request.state.user
    p = request.query_params
    if _restricted(user):
        return ok({"items": [], "total": 0, "restricted": True})
    where, args = ["d.hidden=0", NOT_OWNED], []
    if p.get("kind") in ("movie", "tv"):
        where.append("d.kind=?")
        args.append(p["kind"])
    if p.get("genre"):
        where.append("EXISTS (SELECT 1 FROM json_each(d.genres) j WHERE j.value=?)")
        args.append(genre_lib.short(p["genre"]))
    lang = p.get("lang")
    if lang == "other":
        where.append("d.lang NOT IN (" + ",".join("?" * (len(LANGS) - 1)) + ")")
        args += [k for k, _ in LANGS[:-1]]
    elif lang:
        where.append("d.lang=?")
        args.append(lang)
    y = p.get("year") or ""
    if len(y) == 5 and y[:4].isdigit() and y[4] == "s":
        where.append("d.year BETWEEN ? AND ?")
        args += [int(y[:4]), int(y[:4]) + 9]
    elif y.isdigit():
        where.append("d.year=?")
        args.append(int(y))
    if p.get("source") == "1":
        where.append("d.src>0")
    if p.get("q"):
        fq = _fts_query(p["q"])
        if fq:
            where.append("d.id IN (SELECT rowid FROM discover_fts WHERE discover_fts MATCH ?)")
            args.append(fq)
    order = SORTS.get(p.get("sort") or "popular", SORTS["popular"])
    try:
        page = max(1, int(p.get("page") or 1))
        size = min(96, max(12, int(p.get("size") or 48)))
    except ValueError:
        raise ApiError(400, "Tham số không hợp lệ")
    w = " AND ".join(where)
    total = db.q1(f"SELECT COUNT(*) FROM discover d WHERE {w}", args)[0]
    rs = db.q(f"SELECT d.* FROM discover d WHERE {w} ORDER BY {order} LIMIT ? OFFSET ?", (*args, size, (page - 1) * size))
    asked = _asked_all(user)
    out = {"items": [ext_card(r, asked) for r in rs], "total": total, "page": page, "size": size}
    if p.get("facets") == "1":
        kw, ka = "d.hidden=0", []
        if p.get("kind") in ("movie", "tv"):
            kw += " AND d.kind=?"
            ka.append(p["kind"])
        out["facets"] = {"genres": [r[0] for r in db.q(f"""SELECT j.value, COUNT(*) n FROM discover d, json_each(d.genres) j
                                                         WHERE {kw} GROUP BY j.value ORDER BY n DESC LIMIT 40""", ka)],
                         "langs": [{"key": k, "name": n} for k, n in LANGS]}
        out["state"] = {k: v for k, v in discover.status().items() if k in ("count", "with_source", "updated")}
    return ok(out)


def _source_state(kind, tmdb_id, row):
    """Có nguồn trên cloud không: theo cột src của kho, hoặc tra thẳng chỉ mục cloud (phim ngoài kho, vd. hàng Đang hot)."""
    if row and row["src"]:
        return True
    return db.q1("SELECT 1 FROM cloud_items WHERE tmdb_id=? AND (kind IS NULL OR kind=?) LIMIT 1", (tmdb_id, kind)) is not None


@route()
async def explore_detail(request):
    user = request.state.user
    kind, raw = request.path_params["kind"], request.path_params["tmdb_id"]
    if kind not in ("movie", "tv") or not raw.isdigit():
        raise ApiError(404, "Không tìm thấy phim")
    tmdb_id = int(raw)
    vis, params = access.title_filter(user)
    own = db.q1(f"SELECT t.id FROM titles t WHERE t.kind=? AND t.tmdb_id=? AND {vis} LIMIT 1", (kind, tmdb_id, *params))
    if own:
        return ok({"title_id": own["id"]})
    if _restricted(user):
        raise ApiError(404, "Không tìm thấy phim")
    row = db.q1("SELECT * FROM discover WHERE kind=? AND tmdb_id=?", (kind, tmdb_id))
    if row and row["hidden"]:
        raise ApiError(404, "Không tìm thấy phim")
    try:
        d = tmdb.details(kind, tmdb_id)
    except tmdb.TmdbError as e:
        if not row:
            raise ApiError(404 if "Không tìm thấy" in str(e) else 502, str(e))
        d = {}
    if d.get("adult"):
        raise ApiError(404, "Không tìm thấy phim")
    name = (row["title_vi"] if row else None) or d.get("title_vi") or d.get("title_en") or d.get("original_title")
    out = {"id": f"x-{kind}-{tmdb_id}", "external": True, "kind": kind, "tmdb_id": tmdb_id, "name": name,
           "name_en": d.get("title_en") or (row["title_en"] if row else None),
           "original_title": d.get("original_title") or (row["original_title"] if row else None),
           "year": d.get("year") or (row["year"] if row else None),
           "rating": round(d["rating"], 1) if d.get("rating") else (round(row["rating"], 1) if row and row["rating"] else None),
           "vote_count": d.get("vote_count"), "runtime": d.get("runtime"), "content_rating": d.get("content_rating"),
           "tagline": d.get("tagline"), "overview": d.get("overview") or (row["overview"] if row else None),
           "genres": genre_lib.normalize(d.get("genres") or []) or (_jl(row["genres"], []) if row else []),
           "countries": d.get("countries") or (_jl(row["countries"], []) if row else []),
           "directors": d.get("directors") or [], "collection": d.get("collection"), "trailer_key": d.get("trailer_key"),
           "seasons_count": len([s for s in d.get("seasons") or [] if (s.get("number") or 0) > 0]) or None}
    poster = d.get("poster_path") or (row["poster_path"] if row else None)
    backdrop = d.get("backdrop_path") or (row["backdrop_path"] if row else None)
    out["poster"] = tmdb.IMG + "w342" + poster if poster else None
    out["backdrop_hd"] = tmdb.IMG + "w1280" + backdrop if backdrop else None
    out["logo"] = tmdb.IMG + "w500" + d["logo_path"] if d.get("logo_path") else None
    out["cast"] = [{"name": c.get("name"), "character": c.get("character"),
                    "photo": tmdb.IMG + "w185" + c["profile"] if c.get("profile") else None} for c in (d.get("cast") or [])[:12]]
    # trạng thái yêu cầu + tải
    mine = db.q1("""SELECT id, status, created_at FROM requests WHERE user_id=? AND kind=? AND tmdb_id=? AND backlog=0
                    ORDER BY created_at DESC LIMIT 1""", (user["id"], kind, tmdb_id))
    others = db.q1("""SELECT COUNT(DISTINCT user_id) FROM requests WHERE kind=? AND tmdb_id=? AND user_id<>? AND backlog=0
                      AND status IN ('pending','approved')""", (kind, tmdb_id, user["id"]))[0]
    job = db.q1(f"""SELECT status, source, bytes_done, bytes_total, files_done, files FROM fetch_jobs WHERE req_key=?
                    AND status IN ('preparing','queued','copying','importing') ORDER BY id DESC LIMIT 1""", (f"{kind}:{tmdb_id}",))
    out["request"] = {"mine": dict(mine) if mine and mine["status"] in ("pending", "approved") else None,
                      "rejected": bool(mine and mine["status"] == "rejected"), "others": others}
    if job:
        out["download"] = {"status": job["status"], "source": job["source"], "pct": round(100 * job["bytes_done"] / job["bytes_total"]) if job["bytes_total"] else 0,
                           "files_done": job["files_done"], "files_total": len(_jl(job["files"], []))}
    out["source"] = _source_state(kind, tmdb_id, row)
    from . import aio
    out["aio"] = aio.conf()["enabled"]  # cloud không có -> hiện "Tìm nguồn khác (AIOStreams)"
    out["quota_paused"] = bool(cloud.quota_paused()) if out["source"] else False
    # phim cùng thể loại chưa có (gợi ý khám phá tiếp)
    g = out["genres"][:2]
    if g:
        rs = db.q(f"""SELECT d.* FROM discover d WHERE d.hidden=0 AND d.kind=? AND d.tmdb_id<>? AND {NOT_OWNED}
                      AND EXISTS (SELECT 1 FROM json_each(d.genres) j WHERE j.value IN (SELECT value FROM json_each(?)))
                      ORDER BY d.src>0 DESC, d.popularity DESC LIMIT 18""", (kind, tmdb_id, json.dumps(g)))
        asked = _asked_all(user)
        out["similar"] = [ext_card(r, asked) for r in rs]
    return ok(out)


routes = [
    Route("/api/explore", explore),
    Route("/api/explore/{kind}/{tmdb_id}", explore_detail),
]
