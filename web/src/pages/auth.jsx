import { useEffect, useState } from "react";
import { api, authStore, navigate, toast, useApi, useTitle, useUser, fmtDate } from "../lib.jsx";
import { copyText, Spinner } from "../ui.jsx";

function AuthShell({ title, children }) {
  return (
    <div className="auth-page">
      <div className="auth-box">
        <div className="logo big">{window.__SITE__ || "HGVM"}</div>
        <h1>{title}</h1>
        {children}
      </div>
    </div>
  );
}

export function Login() {
  useTitle("Đăng nhập");
  const [f, setF] = useState({ username: "", password: "", totp: "" });
  const [needTotp, setNeedTotp] = useState(false);
  const [err, setErr] = useState(null);
  const [busy, setBusy] = useState(false);
  const submit = async (e) => {
    e.preventDefault(); setBusy(true); setErr(null);
    try {
      const r = await api("/api/auth/login", { method: "POST", body: f });
      if (r.need_totp) { setNeedTotp(true); setBusy(false); return; }
      authStore.set(r.user);
      const next = new URLSearchParams(location.search).get("next");
      navigate(next && next.startsWith("/") ? next : "/", { replace: true });
    } catch (e2) { setErr(e2.message); }
    setBusy(false);
  };
  return (
    <AuthShell title="Đăng nhập">
      <form onSubmit={submit} className="form">
        <label>Tên đăng nhập<input autoFocus autoComplete="username" value={f.username} onChange={(e) => setF({ ...f, username: e.target.value })} /></label>
        <label>Mật khẩu<input type="password" autoComplete="current-password" value={f.password} onChange={(e) => setF({ ...f, password: e.target.value })} /></label>
        {needTotp && <label>Mã xác thực 2 lớp<input inputMode="numeric" autoFocus autoComplete="one-time-code" value={f.totp} onChange={(e) => setF({ ...f, totp: e.target.value })} /></label>}
        {err && <div className="form-err">{err}</div>}
        <button className="btn primary big" disabled={busy}>{busy ? "Đang đăng nhập…" : "Đăng nhập"}</button>
        <p className="muted small">Chưa có tài khoản? Hãy xin quản trị viên một link mời.</p>
      </form>
    </AuthShell>
  );
}

export function Setup() {
  useTitle("Khởi tạo");
  const [f, setF] = useState({ username: "", display_name: "", password: "", password2: "" });
  const [err, setErr] = useState(null);
  const submit = async (e) => {
    e.preventDefault(); setErr(null);
    if (f.password !== f.password2) { setErr("Hai mật khẩu không khớp"); return; }
    try {
      const r = await api("/api/auth/setup", { method: "POST", body: f });
      authStore.set(r.user); navigate("/admin", { replace: true });
      toast("Đã tạo tài khoản quản trị. Hệ thống đang quét thư viện lần đầu.");
      api("/api/admin/scan", { method: "POST", body: { mode: "full" } }).catch(() => {});
    } catch (e2) { setErr(e2.message); }
  };
  return (
    <AuthShell title="Tạo tài khoản quản trị">
      <p className="muted">Lần chạy đầu tiên. Tài khoản này có toàn quyền và chỉ tạo được từ mạng trong nhà.</p>
      <form onSubmit={submit} className="form">
        <label>Tên đăng nhập<input autoFocus value={f.username} onChange={(e) => setF({ ...f, username: e.target.value })} /></label>
        <label>Tên hiển thị<input value={f.display_name} onChange={(e) => setF({ ...f, display_name: e.target.value })} /></label>
        <label>Mật khẩu (tối thiểu 8 ký tự)<input type="password" autoComplete="new-password" value={f.password} onChange={(e) => setF({ ...f, password: e.target.value })} /></label>
        <label>Nhập lại mật khẩu<input type="password" autoComplete="new-password" value={f.password2} onChange={(e) => setF({ ...f, password2: e.target.value })} /></label>
        {err && <div className="form-err">{err}</div>}
        <button className="btn primary big">Tạo tài khoản</button>
      </form>
    </AuthShell>
  );
}

export function Invite({ code }) {
  useTitle("Lời mời");
  const info = useApi(`/api/auth/invite/${code}`);
  const [f, setF] = useState({ username: "", display_name: "", password: "", password2: "" });
  const [err, setErr] = useState(null);
  if (info.loading) return <Spinner full />;
  if (!info.data || !info.data.valid) return <AuthShell title="Lời mời không hợp lệ"><p>Link mời đã được dùng hoặc đã hết hạn. Hãy xin link mới.</p></AuthShell>;
  const submit = async (e) => {
    e.preventDefault(); setErr(null);
    if (f.password !== f.password2) { setErr("Hai mật khẩu không khớp"); return; }
    try {
      const r = await api("/api/auth/register", { method: "POST", body: { ...f, code } });
      authStore.set(r.user); navigate("/", { replace: true }); toast("Chào mừng bạn!");
    } catch (e2) { setErr(e2.message); }
  };
  return (
    <AuthShell title="Tạo tài khoản">
      <form onSubmit={submit} className="form">
        <label>Tên đăng nhập<input autoFocus value={f.username} onChange={(e) => setF({ ...f, username: e.target.value })} /></label>
        <label>Tên hiển thị<input value={f.display_name} onChange={(e) => setF({ ...f, display_name: e.target.value })} placeholder="Ví dụ: Bố, Mẹ, Bé Na" /></label>
        <label>Mật khẩu<input type="password" autoComplete="new-password" value={f.password} onChange={(e) => setF({ ...f, password: e.target.value })} /></label>
        <label>Nhập lại mật khẩu<input type="password" autoComplete="new-password" value={f.password2} onChange={(e) => setF({ ...f, password2: e.target.value })} /></label>
        {err && <div className="form-err">{err}</div>}
        <button className="btn primary big">Tạo tài khoản</button>
      </form>
    </AuthShell>
  );
}

export function Account() {
  useTitle("Tài khoản");
  const user = useUser();
  const sessions = useApi("/api/auth/sessions");
  const [pw, setPw] = useState({ old_password: "", new_password: "", again: "" });
  const [totp, setTotp] = useState(null);
  const [code, setCode] = useState("");
  const [disablePw, setDisablePw] = useState("");
  const changePw = async (e) => {
    e.preventDefault();
    if (pw.new_password !== pw.again) { toast("Hai mật khẩu mới không khớp", "error"); return; }
    try { await api("/api/auth/password", { method: "POST", body: pw }); toast("Đã đổi mật khẩu, các thiết bị khác đã bị đăng xuất"); setPw({ old_password: "", new_password: "", again: "" }); sessions.reload(); }
    catch (e2) { toast(e2.message, "error"); }
  };
  const beginTotp = async () => setTotp(await api("/api/auth/totp/begin", { method: "POST" }));
  const enableTotp = async () => {
    try { await api("/api/auth/totp/enable", { method: "POST", body: { ...totp, code } }); toast("Đã bật xác thực 2 lớp"); setTotp(null);
      authStore.set({ ...user, has_totp: true }); } catch (e) { toast(e.message, "error"); }
  };
  const disableTotp = async () => {
    try { await api("/api/auth/totp/disable", { method: "POST", body: { password: disablePw } }); toast("Đã tắt xác thực 2 lớp"); authStore.set({ ...user, has_totp: false }); }
    catch (e) { toast(e.message, "error"); }
  };
  const revoke = async (id) => { await api(`/api/auth/sessions/${id}`, { method: "DELETE" }); sessions.reload(); };
  return (
    <div className="page narrow">
      <h1>Tài khoản</h1>
      <div className="card-box">
        <h3>{user.display_name} <span className="muted">@{user.username} · {user.role === "admin" ? "Quản trị" : user.role === "editor" ? "Biên tập" : "Người xem"}</span></h3>
      </div>
      <div className="card-box">
        <h3>Đổi mật khẩu</h3>
        <form className="form" onSubmit={changePw}>
          <label>Mật khẩu hiện tại<input type="password" autoComplete="current-password" value={pw.old_password} onChange={(e) => setPw({ ...pw, old_password: e.target.value })} /></label>
          <label>Mật khẩu mới<input type="password" autoComplete="new-password" value={pw.new_password} onChange={(e) => setPw({ ...pw, new_password: e.target.value })} /></label>
          <label>Nhập lại mật khẩu mới<input type="password" autoComplete="new-password" value={pw.again} onChange={(e) => setPw({ ...pw, again: e.target.value })} /></label>
          <button className="btn primary">Đổi mật khẩu</button>
        </form>
      </div>
      <div className="card-box">
        <h3>Xác thực 2 lớp {user.has_totp ? <span className="status available">Đang bật</span> : <span className="status">Đang tắt</span>}</h3>
        {!user.has_totp && !totp && <><p className="muted">Bắt buộc nên bật cho tài khoản quản trị. Dùng Google Authenticator, Microsoft Authenticator hoặc 2FAS.</p><button className="btn" onClick={beginTotp}>Bật xác thực 2 lớp</button></>}
        {totp && (
          <div className="form">
            <p>Trong ứng dụng xác thực, chọn “Nhập khoá thiết lập” và nhập khoá sau (loại: dựa trên thời gian):</p>
            <div className="row gap"><code className="secret">{totp.secret}</code><button className="btn small" onClick={() => copyText(totp.secret)}>Sao chép</button></div>
            <label>Mã 6 số trong ứng dụng<input inputMode="numeric" value={code} onChange={(e) => setCode(e.target.value)} /></label>
            <button className="btn primary" onClick={enableTotp}>Xác nhận</button>
          </div>
        )}
        {user.has_totp && (
          <div className="row gap"><input type="password" placeholder="Mật khẩu để tắt" value={disablePw} onChange={(e) => setDisablePw(e.target.value)} /><button className="btn" onClick={disableTotp}>Tắt</button></div>
        )}
      </div>
      <div className="card-box">
        <h3>Thiết bị đang đăng nhập</h3>
        <div className="list">
          {sessions.data && sessions.data.sessions.map((s) => (
            <div className="list-item" key={s.id}>
              <div className="grow"><div className="strong small">{s.user_agent || "Không rõ"}</div><div className="muted small">{s.ip} · lần cuối {fmtDate(s.last_seen_at)}</div></div>
              {s.current ? <span className="status available">Thiết bị này</span> : <button className="btn small" onClick={() => revoke(s.id)}>Đăng xuất</button>}
            </div>
          ))}
        </div>
      </div>
    </div>
  );
}
