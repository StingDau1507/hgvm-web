"""Yêu cầu phim: tự chuyển "Đã có" khi phim về thư viện.

fulfill(): gọi sau mỗi lượt quét. Yêu cầu Chờ/Đã duyệt có (loại, mã TMDB) trùng phim đang có -> "Đã có" + gắn title_id.
Người yêu cầu thấy thông báo trên trang chủ cho tới khi bấm xem/đóng (seen_at).
Phim đang được tải từ cloud (còn việc tải chưa xong, vd. phim bộ mới chép 3 tập đầu) thì chưa chuyển.
Nguồn cloud + tự tải: xem library/cloud.py.
"""
import logging

from .. import db

log = logging.getLogger("hgvm.wishes")


def fulfill():
    """Đánh dấu "Đã có" cho yêu cầu đã có phim trong thư viện. Trả số yêu cầu vừa cập nhật."""
    rows = db.q("""SELECT r.id, (SELECT t.id FROM titles t WHERE t.kind=r.kind AND t.tmdb_id=r.tmdb_id
                                 AND t.status IN ('active','review') LIMIT 1) AS tid
                   FROM requests r WHERE r.tmdb_id IS NOT NULL
                   AND (r.status IN ('pending','approved') OR (r.status='available' AND r.title_id IS NULL))
                   AND NOT EXISTS (SELECT 1 FROM fetch_jobs j WHERE j.req_key=r.kind || ':' || r.tmdb_id
                                   AND j.status IN ('preparing','queued','copying','importing'))""")
    n = 0
    for r in rows:
        if r["tid"]:
            n += db.x("UPDATE requests SET status='available', title_id=?, updated_at=? WHERE id=?",
                      (r["tid"], db.now(), r["id"])).rowcount
    if n:
        log.info("yêu cầu phim: %d yêu cầu đã có phim", n)
        try:
            from .. import notify
            names = [r["title"] for r in db.q("""SELECT DISTINCT title FROM requests WHERE status='available' AND updated_at>=?
                                                 AND backlog=0 LIMIT 10""", (db.now() - 5,))]
            if names:
                notify.send("requests", "✅ Phim yêu cầu đã có: " + ", ".join(names))
        except Exception:  # noqa
            pass
    return n
