import { createRoot } from "react-dom/client";
import { useEffect, useState } from "react";
import { api, authStore, match, navigate, reportError, useLocation, useUser } from "./lib.jsx";
import { Header, Spinner, TabBar, Toasts, Empty } from "./ui.jsx";
import { Home, Browse, Search, TitlePage, MyList, History, Requests, Hot, Theatrical, Explore, ExternalTitle, YouTube } from "./pages/viewer.jsx";
import { Login, Setup, Invite, Account } from "./pages/auth.jsx";
import { ProfilePicker, ManageProfiles } from "./pages/profiles.jsx";
import Player from "./player/Player.jsx";

// Trang quản trị: nạp động từ chunk riêng – máy chủ chỉ trả chunk này cho quản trị viên trong mạng nhà.
let adminMod = null;
function AdminRoute({ path, user }) {
  const [mod, setMod] = useState(adminMod);
  const [err, setErr] = useState(null);
  useEffect(() => {
    if (!mod) import("./admin/admin.jsx").then((m) => { adminMod = m; setMod(m); },
      () => setErr("Không mở được trang quản trị (chỉ mở trong mạng nhà hoặc Tailscale)."));
  }, []);
  if (err) return <div className="page"><Empty>{err}</Empty></div>;
  if (!mod) return <div className="page"><Spinner /></div>;
  const { AdminShell, Dashboard, Library, TitleEdit, Users, UserStats, ErrorsAdmin, RequestsAdmin, Categories, Settings, Audit, Importer, HomeAdmin } = mod;
  let inner, m;
  if (path === "/admin") inner = <Dashboard />;
  else if (path === "/admin/library") inner = <Library />;
  else if ((m = match("/admin/title/:id", path))) inner = <TitleEdit id={m.id} />;
  else if (path === "/admin/users" && user.role === "admin") inner = <Users />;
  else if ((m = match("/admin/users/:id", path)) && user.role === "admin") inner = <UserStats id={m.id} />;
  else if (path === "/admin/errors" && user.role === "admin") inner = <ErrorsAdmin />;
  else if (path === "/admin/requests") inner = <RequestsAdmin />;
  else if (path === "/admin/categories" && user.role === "admin") inner = <Categories />;
  else if (path === "/admin/settings" && user.role === "admin") inner = <Settings />;
  else if (path === "/admin/home" && user.role === "admin") inner = <HomeAdmin />;
  else if (path === "/admin/audit" && user.role === "admin") inner = <Audit />;
  else if (path === "/admin/import" && user.role === "admin") inner = <Importer />;
  else inner = <Empty>Không tìm thấy trang.</Empty>;
  return <AdminShell>{inner}</AdminShell>;
}
import "./styles.css";

const PUBLIC = ["/login", "/setup", "/invite/:code"];

function Redirect({ to }) {
  useEffect(() => { navigate(to, { replace: true }); }, [to]);
  return null;
}

function App() {
  const user = useUser();
  const { path, full } = useLocation();
  const [status, setStatus] = useState(null);

  useEffect(() => {
    api("/api/auth/status").then((s) => {
      setStatus(s);
      window.__SITE__ = s.site_name;
      authStore.set(s.user);
    }).catch(() => authStore.set(null));
  }, []);

  if (user === undefined || !status) return <Spinner full />;
  const isPublic = PUBLIC.some((p) => match(p, path));
  if (status.setup_needed && !user && path !== "/setup") return <Redirect to="/setup" />;
  if (!user && !isPublic) return <Redirect to={"/login?next=" + encodeURIComponent(full)} />;
  if (user && (path === "/login" || path === "/setup")) return <Redirect to="/" />;

  let m;
  if ((m = match("/invite/:code", path))) return <><Invite code={m.code} /><Toasts /></>;
  if (path === "/login") return <><Login /><Toasts /></>;
  if (path === "/setup") return <><Setup /><Toasts /></>;
  // tài khoản có nhiều hồ sơ, phiên này chưa chọn -> "Ai đang xem?" (trừ trang quản lý hồ sơ)
  if (user.need_profile && path !== "/profiles") return <><ProfilePicker /><Toasts /></>;
  if (path === "/profiles/switch") return <><ProfilePicker canCancel /><Toasts /></>;
  if ((m = match("/watch/:id", path))) return <><Player key={m.id + (m.id === "yt" ? (new URLSearchParams(window.location.search).get("v") || "") : "")} titleId={m.id} /><Toasts /></>;

  let page;
  const staff = user.role === "admin" || user.role === "editor";
  if (path === "/") page = <Home />;
  else if (path === "/chieu-rap" || (path === "/browse" && /[?&]category=chieu-rap(&|$)/.test(full))) page = <Theatrical />;
  else if (path === "/browse") page = <Browse />;
  else if (path === "/hot") page = <Hot />;
  else if (path === "/search") page = <Search />;
  else if (path === "/kham-pha") page = <Explore />;
  else if ((m = match("/x/:kind/:id", path))) page = <ExternalTitle key={path} kind={m.kind} tmdbId={m.id} />;
  else if ((m = match("/title/:id", path))) page = <TitlePage key={m.id} id={m.id} />;
  else if (path === "/my-list") page = <MyList />;
  else if (path === "/history") page = <History />;
  else if (path === "/requests") page = <Requests />;
  else if (path === "/youtube") page = <YouTube />;
  else if (path === "/account") page = <Account />;
  else if (path === "/profiles") page = <ManageProfiles />;
  else if (path.startsWith("/admin") && staff) {
    page = <AdminRoute path={path} user={user} />;
  } else page = <div className="page"><Empty>Không tìm thấy trang.</Empty></div>;

  return (
    <>
      <Header />
      <div className="content">{page}</div>
      <footer className="foot">{window.__SITE__ || "HGVM"} · Thư viện phim gia đình</footer>
      <TabBar />
      <Toasts />
    </>
  );
}

// lỗi giao diện chưa bắt được -> gửi về quản trị (bỏ lỗi từ tiện ích trình duyệt / script ngoài)
const NOISE = /ResizeObserver|AbortError|Load failed|NetworkError|Failed to fetch|cancel/i;
window.addEventListener("error", (e) => {
  if (e.filename && !e.filename.startsWith(location.origin)) return;
  const m = e.message || String(e.error || "");
  if (!m || NOISE.test(m)) return;
  reportError("js", m, { detail: { src: e.filename, line: e.lineno, col: e.colno, stack: e.error && e.error.stack ? String(e.error.stack).slice(0, 1500) : null } });
});
window.addEventListener("unhandledrejection", (e) => {
  const r = e.reason;
  if (r && r.status && r.status < 500) return; // lỗi API bình thường (đăng nhập, không tìm thấy...) đã hiện cho người dùng
  const m = (r && r.message) || String(r || "");
  if (!m || NOISE.test(m)) return;
  reportError("js", m, { detail: { stack: r && r.stack ? String(r.stack).slice(0, 1500) : null } });
});
createRoot(document.getElementById("root")).render(<App />);

// Cài như ứng dụng (PWA): service worker chỉ chạy qua HTTPS
if ("serviceWorker" in navigator && location.protocol === "https:") {
  navigator.serviceWorker.register("/sw.js").catch(() => {});
}
