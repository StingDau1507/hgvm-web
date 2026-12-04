"""Chế độ dự phòng HGVM_STANDBY (máy .178): chặn ghi ngoài đăng nhập/xem, Telegram tắt, DB theo symlink bản sao.
Không bật -> hành vi y như cũ."""
import asyncio
import os
import sqlite3

import pytest

from app import config, db, notify
from app import main


def call(app, method, path):
    """Gọi ASGI app tối giản, trả mã HTTP."""
    out = {}

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(msg):
        if msg["type"] == "http.response.start":
            out["status"] = msg["status"]

    scope = {"type": "http", "method": method, "path": path, "headers": [], "query_string": b""}
    asyncio.run(app(scope, receive, send))
    return out["status"]


async def ok_app(scope, receive, send):
    await send({"type": "http.response.start", "status": 200, "headers": []})
    await send({"type": "http.response.body", "body": b"ok"})


@pytest.fixture
def standby(monkeypatch):
    monkeypatch.setattr(config.settings, "standby", True)


BLOCKED = [("GET", "/api/admin/users"), ("POST", "/api/admin/yt/save"), ("GET", "/api/admin"),
           ("POST", "/api/hooks/scan"), ("POST", "/api/auth/register"), ("POST", "/api/auth/setup"),
           ("POST", "/api/auth/password"), ("POST", "/api/auth/totp/begin"), ("DELETE", "/api/auth/sessions/abc"),
           ("POST", "/api/profiles"), ("PATCH", "/api/profiles/3"), ("DELETE", "/api/profiles/3"),
           ("POST", "/api/requests"), ("POST", "/api/yt/requests"), ("DELETE", "/api/yt/requests/5"),
           ("POST", "/api/yt/playlist/save"), ("POST", "/api/yt/channel/save-videos"), ("POST", "/api/aio/fetch"),
           ("DELETE", "/api/history/x1")]
ALLOWED = [("GET", "/"), ("GET", "/api/home"), ("GET", "/api/titles/m_1"), ("GET", "/healthz"),
           ("POST", "/api/auth/login"), ("POST", "/api/auth/logout"), ("POST", "/api/profiles/switch"),
           ("POST", "/api/play"), ("POST", "/api/stream/s1/seek"), ("POST", "/api/stream/s1/ping"),
           ("POST", "/api/stream/s1/stop"), ("POST", "/api/streams/7/stop"), ("POST", "/api/aio/progress"),
           ("POST", "/api/watched"), ("POST", "/api/watchlist/m_1"), ("DELETE", "/api/watchlist/m_1"),
           ("POST", "/api/errors"), ("POST", "/api/notifications/seen"), ("POST", "/api/requests/seen"),
           ("GET", "/api/stream/s1/3/12")]


@pytest.mark.parametrize("method,path", BLOCKED)
def test_standby_blocks(standby, method, path):
    assert call(main.StandbyGuard(ok_app), method, path) == 503


@pytest.mark.parametrize("method,path", ALLOWED)
def test_standby_allows(standby, method, path):
    assert call(main.StandbyGuard(ok_app), method, path) == 200


@pytest.mark.parametrize("method,path", BLOCKED + ALLOWED)
def test_not_standby_passes_everything(monkeypatch, method, path):
    monkeypatch.setattr(config.settings, "standby", False)
    assert call(main.StandbyGuard(ok_app), method, path) == 200


def test_standby_disables_telegram(standby, monkeypatch):
    monkeypatch.setattr(config.settings, "telegram_token", "123:abc", raising=False)
    monkeypatch.setattr(config.settings, "telegram_chat", "42", raising=False)
    assert notify.creds() == (None, None)


def test_db_path_unchanged_when_not_standby(monkeypatch, tmp_path):
    monkeypatch.setattr(config.settings, "standby", False)
    monkeypatch.setattr(config.settings, "data_dir", str(tmp_path))
    assert db.db_path() == os.path.join(str(tmp_path), "hgvm.db")


def test_standby_db_follows_symlink_swap(standby, monkeypatch, tmp_path):
    monkeypatch.setattr(config.settings, "data_dir", str(tmp_path))
    slots = tmp_path / "db-slots"
    slots.mkdir()
    for name, val in (("a.db", "cu"), ("b.db", "moi")):
        c = sqlite3.connect(slots / name)
        c.execute("CREATE TABLE t(v TEXT)")
        c.execute("INSERT INTO t VALUES(?)", (val,))
        c.commit()
        c.close()
    link = tmp_path / "hgvm.db"
    link.symlink_to("db-slots/a.db")
    monkeypatch.setattr(db._local, "conn", None, raising=False)
    assert db.conn().execute("SELECT v FROM t").fetchone()[0] == "cu"
    tmp = tmp_path / ".hgvm.db.new"
    tmp.symlink_to("db-slots/b.db")
    os.replace(tmp, link)  # đổi symlink nguyên tử như script đồng bộ
    assert db.conn().execute("SELECT v FROM t").fetchone()[0] == "moi"
