"""Gói ổn định 4 (06/12/2026): /api/home và các GET danh mục chạy truy vấn SQLite ở luồng phụ.

Lý do: 12:24:47 vòng sự kiện đứng 1,1 s trong /api/home (catalog.home -> hero_items -> db.q) khi TV gọi /api/home
liên tục – gói 3 mới đưa API worker/quản trị ra luồng phụ. Cách sửa giống gói 3: hàm route `def` -> route() chạy
kiểm quyền + hàm ở threadpool (web.route, wrapper.offloaded).
"""
import inspect
import time

from test_stability3 import _call, _load, fresh  # noqa: F401  (fixture + công cụ đo của gói 3)

from app import catalog, explore, web

USER = {"id": 1, "role": "admin", "username": "ad", "display_name": None}

# GET danh mục / trang chủ / tìm kiếm / chi tiết mà app web, ĐT, TV gọi (qua tvsvc) – đều phải chạy luồng phụ
CATALOG_GET = ["/api/home", "/api/categories", "/api/hot", "/api/theatrical", "/api/titles", "/api/search",
               "/api/titles/{id}", "/api/watchlist", "/api/history", "/api/requests", "/api/requests/search",
               "/api/notifications", "/api/explore", "/api/explore/{kind}/{tmdb_id}", "/api/profiles", "/api/yt/requests"]


def _routes():
    from app import main
    by = {}
    for r in main.app.routes:
        if getattr(r, "path", None):
            by.setdefault(r.path, []).append(r)
    return by


def test_catalog_gets_offloaded():
    by = _routes()
    for p in CATALOG_GET:
        assert p in by, p
        gets = [r for r in by[p] if "GET" in (r.methods or ())]
        assert gets, p
        for r in gets:
            fn = r.endpoint
            # /api/notifications đã tự chạy luồng phụ (await run_in_threadpool) từ trước
            assert getattr(fn, "offloaded", False) or p == "/api/notifications", p


def test_offloaded_catalog_handlers_are_get_only():
    """Hàm thường (luồng phụ) không đọc body được -> chỉ được gắn với GET/HEAD."""
    by = _routes()
    for p in CATALOG_GET:
        for r in by[p]:
            if getattr(r.endpoint, "offloaded", False):
                assert set(r.methods) <= {"GET", "HEAD"}, (p, r.methods)


def test_no_loop_bound_calls_in_offloaded_handlers():
    for mod, names in ((catalog, ["categories", "hot", "home", "browse", "search", "title_detail", "my_list", "history",
                                  "request_search", "requests_list", "theatrical_list"]), (explore, ["explore", "explore_detail"])):
        for n in names:
            fn = getattr(mod, n)
            src = inspect.getsource(fn.__wrapped__)
            assert not inspect.iscoroutinefunction(fn.__wrapped__), n
            for bad in ("await ", "asyncio", "create_task"):
                assert bad not in src, (n, bad)


def test_repro_home_does_not_block_loop(fresh, monkeypatch):
    """Tái hiện 12:24:47: /api/home chậm (truy vấn hero 1,2 s) – healthz phải trả lời ngay trong lúc đó."""
    monkeypatch.setattr(web, "_load_user", lambda request: USER)

    def slow_cw(user):
        time.sleep(1.2)
        return []
    monkeypatch.setattr(catalog, "continue_watching", slow_cw)
    hits = []
    f = _call("GET", "/api/home")
    lat = _load(2.6, [lambda loop: hits.append(f(loop)[0]), lambda loop: hits.append(f(loop)[0])])
    assert hits and set(hits) == {200}
    assert max(lat) < 0.3, f"healthz chờ {max(lat):.2f} s trong lúc /api/home chạy"


def test_repro_browse_and_search_do_not_block_loop(fresh, monkeypatch):
    monkeypatch.setattr(web, "_load_user", lambda request: USER)
    real_q = catalog.db.q

    def slow_q(*a, **k):
        time.sleep(0.6)
        return real_q(*a, **k)
    monkeypatch.setattr(catalog.db, "q", slow_q)
    hits = []
    fb = _call("GET", "/api/titles")
    fs = _call("GET", "/api/search")
    lat = _load(2.6, [lambda loop: hits.append(fb(loop)[0]), lambda loop: hits.append(fs(loop)[0])])
    assert hits and all(h in (200, 400) for h in hits), hits
    assert max(lat) < 0.3, f"healthz chờ {max(lat):.2f} s trong lúc duyệt/tìm"


def test_home_still_returns_rows(fresh, monkeypatch):
    """Chạy ở luồng phụ vẫn trả đúng dữ liệu (rows) như trước."""
    monkeypatch.setattr(web, "_load_user", lambda request: USER)
    res = []
    _load(0.3, [lambda loop: res.append(_call("GET", "/api/home")(loop))])
    assert res and res[0][0] == 200 and "rows" in res[0][1]
