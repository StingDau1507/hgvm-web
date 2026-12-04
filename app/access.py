"""Phạm vi phim một người dùng được thấy (danh mục cho phép, tài khoản trẻ em)."""
import json
import time

from . import db


def _parse_ids(raw):
    if not raw:
        return None
    try:
        ids = json.loads(raw)
        return [int(i) for i in ids] if isinstance(ids, list) else None
    except Exception:
        return None


def allowed_category_ids(user):
    """None = mọi danh mục. Hồ sơ trẻ em: danh mục an toàn cho trẻ, giao với giới hạn của tài khoản (nếu có)."""
    acct = _parse_ids(user.get("allowed_categories"))
    if user.get("is_kid"):
        kid = [r["id"] for r in db.q("SELECT id FROM categories WHERE kid_safe=1")]
        return [i for i in kid if i in acct] if acct is not None else kid
    return acct


ACCOUNT_FIELDS = ("is_active", "expires_at", "max_streams", "max_remote_height", "allowed_categories")


def session_user(token_hash):
    """Phiên -> người dùng (hồ sơ đang dùng) kèm các thiết lập của tài khoản chính. None nếu phiên/tài khoản hết hiệu lực.
    Dùng chung cho web và dịch vụ TV."""
    r = db.q1("""SELECT u.*, s.expires_at AS s_exp, s.last_seen_at AS s_seen, s.profile_picked AS s_picked,
                        a.id AS a_id, a.username AS a_username, a.role AS a_role, a.is_active AS a_is_active,
                        a.expires_at AS a_expires_at, a.max_streams AS a_max_streams, a.max_remote_height AS a_max_remote_height,
                        a.allowed_categories AS a_allowed_categories, a.is_kid AS a_is_kid, a.totp_secret AS a_totp,
                        (SELECT COUNT(*) FROM users c WHERE c.parent_id=a.id) AS n_children
                 FROM sessions s JOIN users u ON u.id=s.user_id JOIN users a ON a.id=COALESCE(u.parent_id, u.id)
                 WHERE s.token_hash=?""", (token_hash,))
    if not r:
        return None
    now = time.time()
    if r["s_exp"] <= now or not r["a_is_active"] or (r["a_expires_at"] and r["a_expires_at"] < now):
        return None
    user = {k: r[k] for k in r.keys() if k not in ("pw_hash", "totp_secret", "pin_hash", "a_totp") and not k.startswith("a_")}
    for f in ACCOUNT_FIELDS:
        user[f] = r["a_" + f]
    user["is_kid"] = int(bool(r["is_kid"] or r["a_is_kid"]))
    user["account_id"] = r["a_id"]
    user["account_username"] = r["a_username"]
    user["is_main_profile"] = r["parent_id"] is None
    user["profiles_count"] = 1 + (r["n_children"] or 0)
    user["profile_picked"] = bool(r["s_picked"])
    user["has_pin"] = bool(r["pin_hash"])
    user["has_totp"] = bool(r["a_totp"])
    user["session_hash"] = token_hash
    return user


def family_ids(account_id):
    return [r["id"] for r in db.q("SELECT id FROM users WHERE id=? OR parent_id=?", (account_id, account_id))]


def title_filter(user, alias="t"):
    """SQL điều kiện + tham số để lọc phim người dùng được xem."""
    sql = f"{alias}.status IN ('active','review')"
    params = []
    ids = allowed_category_ids(user)
    if ids is not None:
        if not ids:
            return sql + " AND 0", params
        sql += f" AND {alias}.category_id IN ({','.join('?' * len(ids))})"
        params += ids
    return sql, params


def can_see(user, title_id):
    sql, params = title_filter(user)
    return db.q1(f"SELECT 1 FROM titles t WHERE t.id=? AND {sql}", (title_id, *params)) is not None
