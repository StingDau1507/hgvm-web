import { useEffect, useRef, useState, useSyncExternalStore } from "react";
import { api, avatarColor, Link, navigate, toast, toastStore, useUser, useLocation, authStore, fmtDuration, titleCase } from "./lib.jsx";

const PATHS = {
  play: "M8 5v14l11-7z", pause: "M6 5h4v14H6zM14 5h4v14h-4z", back: "M20 11H7.8l5.6-5.6L12 4l-8 8 8 8 1.4-1.4L7.8 13H20z",
  rewind: "M11 18V6l-8.5 6zm.5-6 8.5 6V6z",
  forward: "M4 18l8.5-6L4 6zm9-12v12l8.5-6z",
  volume: "M3 9v6h4l5 5V4L7 9zm13.5 3A4.5 4.5 0 0 0 14 8v8a4.5 4.5 0 0 0 2.5-4zM14 3.2v2.1a7 7 0 0 1 0 13.4v2.1a9 9 0 0 0 0-17.6z",
  mute: "M16.5 12A4.5 4.5 0 0 0 14 8v2.2l2.5 2.5zM19 12a7 7 0 0 1-.6 2.8l1.5 1.5A9 9 0 0 0 14 3.2v2.1a7 7 0 0 1 5 6.7zM4.3 3 3 4.3 7.7 9H3v6h4l5 5v-6.7l4.3 4.3a7 7 0 0 1-2.3 1.2v2.1a9 9 0 0 0 3.7-1.8l2 2 1.3-1.3zM12 4 9.9 6.1 12 8.2z",
  subs: "M20 4H4a2 2 0 0 0-2 2v12a2 2 0 0 0 2 2h16a2 2 0 0 0 2-2V6a2 2 0 0 0-2-2zM4 12h4v2H4zm10 6H4v-2h10zm6 0h-4v-2h4zm0-4H10v-2h10z",
  gear: "M19.1 12.9a7 7 0 0 0 0-1.8l2-1.6-2-3.4-2.4 1a7 7 0 0 0-1.6-.9L14.8 3h-4l-.4 2.5a7 7 0 0 0-1.6.9l-2.4-1-2 3.4 2 1.6a7 7 0 0 0 0 1.8l-2 1.6 2 3.4 2.4-1a7 7 0 0 0 1.6.9l.4 2.5h4l.4-2.5a7 7 0 0 0 1.6-.9l2.4 1 2-3.4zM12.8 15.5a3.5 3.5 0 1 1 0-7 3.5 3.5 0 0 1 0 7z",
  fs: "M7 14H5v5h5v-2H7zm-2-4h2V7h3V5H5zm12 7h-3v2h5v-5h-2zM14 5v2h3v3h2V5z",
  "fs-exit": "M5 16h3v3h2v-5H5zm3-8H5v2h5V5H8zm6 11h2v-3h3v-2h-5zm2-11V5h-2v5h5V8z",
  pip: "M19 11h-8v6h8zm4 8V5a2 2 0 0 0-2-2H3a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h18a2 2 0 0 0 2-2zm-2 0H3V5h18z",
  next: "M6 18l8.5-6L6 6zM16 6v12h2V6z", plus: "M19 13h-6v6h-2v-6H5v-2h6V5h2v6h6z", check: "M9 16.2 4.8 12l-1.4 1.4L9 19 21 7l-1.4-1.4z",
  info: "M11 7h2v2h-2zm0 4h2v6h-2zm1-9a10 10 0 1 0 0 20 10 10 0 0 0 0-20zm0 18a8 8 0 1 1 0-16 8 8 0 0 1 0 16z",
  search: "M15.5 14h-.8l-.3-.3A6.5 6.5 0 1 0 14 15.5l.3.3v.8l5 5 1.5-1.5zm-6 0a4.5 4.5 0 1 1 0-9 4.5 4.5 0 0 1 0 9z",
  close: "M19 6.4 17.6 5 12 10.6 6.4 5 5 6.4 10.6 12 5 17.6 6.4 19l5.6-5.6 5.6 5.6 1.4-1.4-5.6-5.6z",
  left: "M15.4 7.4 14 6l-6 6 6 6 1.4-1.4L10.8 12z", right: "M8.6 16.6 10 18l6-6-6-6-1.4 1.4 4.6 4.6z",
  star: "M12 17.3 18.2 21l-1.6-7L22 9.2l-7.2-.6L12 2 9.2 8.6 2 9.2 7.5 14l-1.7 7z", menu: "M3 18h18v-2H3zm0-5h18v-2H3zm0-7v2h18V6z",
  user: "M12 12a4 4 0 1 0 0-8 4 4 0 0 0 0 8zm0 2c-2.7 0-8 1.3-8 4v2h16v-2c0-2.7-5.3-4-8-4z",
  home: "M10 20v-6h4v6h5v-8h3L12 3 2 12h3v8z",
  bell: "M12 22a2 2 0 0 0 2-2h-4a2 2 0 0 0 2 2zm6-6v-5c0-3.1-1.6-5.6-4.5-6.3V4a1.5 1.5 0 0 0-3 0v.7C7.6 5.4 6 7.9 6 11v5l-2 2v1h16v-1z",
  film: "M18 4l2 4h-3l-2-4h-2l2 4h-3l-2-4H8l2 4H7L5 4H4a2 2 0 0 0-2 2v12a2 2 0 0 0 2 2h16a2 2 0 0 0 2-2V4z",
  tv: "M21 3H3a2 2 0 0 0-2 2v12a2 2 0 0 0 2 2h5v2h8v-2h5a2 2 0 0 0 1.99-2L23 5a2 2 0 0 0-2-2zm0 14H3V5h18z",
  bookmark: "M17 3H7a2 2 0 0 0-2 2v16l7-3 7 3V5a2 2 0 0 0-2-2z",
};

export function Icon({ name, size = 24 }) {
  return <svg viewBox="0 0 24 24" width={size} height={size} aria-hidden="true" fill="currentColor"><path d={PATHS[name] || ""} /></svg>;
}

export function Spinner({ full }) {
  return <div className={full ? "center-full" : "center-pad"}><div className="spinner" /></div>;
}

export function ErrorBox({ error, retry }) {
  return (
    <div className="center-pad error-box">
      <p>{error && error.message ? error.message : String(error)}</p>
      {retry && <button className="btn" onClick={retry}>Thử lại</button>}
    </div>
  );
}

export function Modal({ children, onClose, wide }) {
  useEffect(() => {
    const k = (e) => e.key === "Escape" && onClose();
    window.addEventListener("keydown", k);
    document.body.classList.add("noscroll");
    return () => { window.removeEventListener("keydown", k); document.body.classList.remove("noscroll"); };
  }, [onClose]);
  return (
    <div className="modal-bg" onMouseDown={(e) => e.target === e.currentTarget && onClose()}>
      <div className={"modal" + (wide ? " wide" : "")}>
        <button className="icon-btn modal-x" onClick={onClose} aria-label="Đóng"><Icon name="close" /></button>
        {children}
      </div>
    </div>
  );
}

export function Toasts() {
  const list = useSyncExternalStore(toastStore.sub, toastStore.get);
  return <div className="toasts">{list.map((t) => <div key={t.id} className={"toast " + t.kind}>{t.msg}</div>)}</div>;
}

export function Poster({ item, className = "" }) {
  return item.poster
    ? <img className={"poster " + className} src={item.poster} alt={item.name} loading="lazy" decoding="async" />
    : <div className={"poster ph " + className}><span>{item.name}</span></div>;
}

const PLATFORM_CLASS = { "Netflix": "nf", "Disney+": "dp", "Prime Video": "pv", "Apple TV+": "at", "HBO Max": "hb" };

function PlatformTag({ item }) {
  if (!item.platform) return null;
  return <span className={"plat " + (PLATFORM_CLASS[item.platform] || "")}>{item.platform}{item.rank ? " #" + item.rank : ""}</span>;
}

// Phim chưa có trong thư viện (bảng xếp hạng, chiếu rạp, Khám phá): thẻ mờ, bấm mở trang thông tin để yêu cầu
function ExternalCard({ item, ranked, index }) {
  const cta = item.requested ? "Đã yêu cầu" : item.requested_other ? "Đang được yêu cầu" : item.source ? "Có nguồn · Yêu cầu" : "+ Yêu cầu";
  return (
    <Link to={`/x/${item.kind}/${item.tmdb_id}`} className={"card external" + (ranked ? " ranked" : "") + (item.source ? " has-src" : "")}
      title="Chưa có trong thư viện – bấm để xem và yêu cầu">
      {ranked && <span className="rank">{item.rank || index + 1}</span>}
      <div className="card-img">
        <Poster item={item} />
        <span className={"ext-cta" + (item.requested || item.requested_other ? " asked" : "")}>{cta}</span>
        <PlatformTag item={item} />
      </div>
      <div className="card-name">{item.name}</div>
      <div className="card-sub">{item.release ? releaseLabel(item) : [item.year, item.genres && item.genres[0], "Chưa có"].filter(Boolean).join(" · ")}</div>
    </Link>
  );
}

// "Chiếu rạp 25/09/2026" (ngày chiếu ở VN; nước khác thì ghi kèm mã nước)
export function releaseLabel(item) {
  const [y, m, d] = (item.release || "").split("-");
  return `Chiếu rạp ${d}/${m}/${y}${item.release_country && item.release_country !== "VN" ? ` (${item.release_country})` : ""}`;
}

export function Card({ item, ranked, index }) {
  if (item.external) return <ExternalCard item={item} ranked={ranked} index={index} />;
  const yt = !!item.yt;   // video YouTube: ảnh 16:9 đúng khung video, không cắt thành poster dọc
  const wide = yt || !!item.wide;   // phim bộ gom từ YouTube/Facebook: cũng thẻ ngang, mở trang phim bộ
  return (
    <Link to={yt ? `/watch/${item.id}` : `/title/${item.id}`} className={"card" + (ranked ? " ranked" : "") + (wide ? " yt" : "")}>
      {ranked && <span className="rank">{item.rank || index + 1}</span>}
      <div className="card-img">
        <Poster item={wide ? { ...item, poster: item.thumb || item.backdrop || item.poster } : item} />
        <PlatformTag item={item} />
        <div className="badges">
          {item.quality && <span className="badge q">{item.quality}</span>}
          {item.badge && <span className={"badge new" + (item.badge === "Mới thêm" ? " added" : "")}>{item.badge}</span>}
        </div>
        {item.kind === "tv" && item.episodes ? <span className="badge eps">{item.episodes} tập</span> : null}
      </div>
      <div className="card-name">{item.name}</div>
      {!yt && <div className="card-sub">{item.release ? releaseLabel(item) : [item.year, item.genres && item.genres[0]].filter(Boolean).join(" · ")}</div>}
    </Link>
  );
}

export function WideCard({ item }) {
  const r = item.resume || {};
  const to = `/watch/${item.id}?${r.episode_id ? "e=" + r.episode_id + "&" : ""}t=${Math.floor(r.position || 0)}`;
  return (
    <Link to={to} className="wcard">
      <div className="wcard-img">
        {item.backdrop ? <img src={item.backdrop} alt="" loading="lazy" /> : <Poster item={item} />}
        <div className="wcard-play"><Icon name="play" size={34} /></div>
        <div className="pbar"><div style={{ width: `${item.progress || 0}%` }} /></div>
      </div>
      <div className="card-name">{item.name}</div>
      <div className="card-sub">{r.label || (item.yt ? (item.channel || "YouTube") : item.kind === "tv" ? "Phim bộ" : "Phim lẻ")}</div>
    </Link>
  );
}

export function Row({ row }) {
  const ref = useRef(null);
  const scroll = (d) => { const el = ref.current; el.scrollBy({ left: d * el.clientWidth * 0.85, behavior: "smooth" }); };
  return (
    <section className="row-sec">
      <div className="row-head">
        <h2>{titleCase(row.title)}</h2>
        {row.subtitle && <span className="row-sub">{row.subtitle}</span>}
        {row.link && <Link to={row.link} className="see-all">Xem tất cả ›</Link>}
      </div>
      <div className="row-wrap">
        <button className="row-arrow l" onClick={() => scroll(-1)} aria-label="Trước"><Icon name="left" size={32} /></button>
        <div className={"row-track" + (row.wide ? " wide" : "") + (row.yt ? " yt" : "") + (row.ranked ? " ranked" : "")} ref={ref}>
          {row.items.map((it, i) => (row.wide ? <WideCard key={it.id} item={it} /> : <Card key={it.id} item={it} ranked={row.ranked} index={i} />))}
        </div>
        <button className="row-arrow r" onClick={() => scroll(1)} aria-label="Sau"><Icon name="right" size={32} /></button>
      </div>
    </section>
  );
}

export function Hero({ items }) {
  const [i, setI] = useState(0);
  useEffect(() => {
    if (items.length < 2) return;
    const t = setInterval(() => setI((x) => (x + 1) % items.length), 9000);
    return () => clearInterval(t);
  }, [items.length]);
  if (!items.length) return null;
  const it = items[i];
  return (
    <div className="hero">
      {items.map((x, k) => <div key={x.id} className={"hero-bg" + (k === i ? " on" : "")} style={{ backgroundImage: x.backdrop ? `url(${x.backdrop})` : "none" }} />)}
      <div className="hero-fade" />
      <div className="hero-body">
        {it.reason && <div className="hero-reason">{it.reason}</div>}
        {it.logo ? <img className="hero-logo" src={it.logo} alt={it.name} /> : <h1>{it.name}</h1>}
        <div className="meta">{[it.year, it.rating && `★ ${it.rating}`, it.quality, it.kind === "tv" ? `${it.episodes || ""} tập` : null, ...(it.genres || [])].filter(Boolean).join(" · ")}</div>
        <p className="hero-ov">{it.overview}</p>
        <div className="row gap">
          <button className="btn primary big" onClick={() => navigate(it.kind === "tv" ? `/title/${it.id}` : `/watch/${it.id}`)}><Icon name="play" /> Xem ngay</button>
          <Link to={`/title/${it.id}`} className="btn big ghost"><Icon name="info" /> Chi tiết</Link>
        </div>
      </div>
      {items.length > 1 && <div className="hero-dots">{items.map((x, k) => <button key={x.id} className={k === i ? "on" : ""} onClick={() => setI(k)} aria-label={`Banner ${k + 1}`} />)}</div>}
    </div>
  );
}

// ---- "Cài ứng dụng" (PWA) ----
let installEvt = null;
const installSubs = new Set();
if (typeof window !== "undefined") {
  window.addEventListener("beforeinstallprompt", (e) => { e.preventDefault(); installEvt = e; installSubs.forEach((f) => f()); });
  window.addEventListener("appinstalled", () => { installEvt = null; installSubs.forEach((f) => f()); });
}
const isStandalone = () => window.matchMedia("(display-mode: standalone)").matches || window.navigator.standalone === true;
const isIOS = () => /iphone|ipad|ipod/i.test(navigator.userAgent) || (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);

function useInstall() {
  const [, force] = useState(0);
  useEffect(() => { const f = () => force((x) => x + 1); installSubs.add(f); return () => installSubs.delete(f); }, []);
  if (isStandalone()) return null;
  if (installEvt) return { kind: "prompt", run: async () => { const e = installEvt; installEvt = null; e.prompt(); await e.userChoice.catch(() => {}); } };
  if (isIOS()) return { kind: "ios" };
  return null;
}

function InstallButton({ onIOS }) {
  const inst = useInstall();
  if (!inst) return null;
  return <button onClick={() => { if (inst.kind === "prompt") inst.run(); else onIOS(); }}>Cài Ứng Dụng</button>;
}

function IOSInstallHelp({ onClose }) {
  return (
    <Modal onClose={onClose}>
      <h3>Cài HGVM lên iPhone/iPad</h3>
      <ol className="install-help">
        <li>Mở trang này bằng <b>Safari</b>.</li>
        <li>Bấm nút <b>Chia sẻ</b> (ô vuông có mũi tên lên) ở thanh dưới.</li>
        <li>Chọn <b>Thêm vào MH chính</b> rồi bấm <b>Thêm</b>.</li>
      </ol>
      <p className="muted small">Sau đó mở HGVM từ biểu tượng trên màn hình chính như một ứng dụng.</p>
      <div className="row gap"><button className="btn primary" onClick={onClose}>Đã hiểu</button></div>
    </Modal>
  );
}

// Thanh tab dưới đáy (điện thoại) – giống app
const TABS = [
  { to: "/", icon: "home", label: "Trang chủ", on: (p) => p === "/" },
  { to: "/browse?kind=movie", icon: "film", label: "Phim lẻ", on: (p, f) => p === "/browse" && /kind=movie/.test(f) },
  { to: "/browse?kind=tv", icon: "tv", label: "Phim bộ", on: (p, f) => p === "/browse" && /kind=tv/.test(f) },
  { to: "/search", icon: "search", label: "Tìm kiếm", on: (p) => p === "/search" },
  { to: "/my-list", icon: "bookmark", label: "Của tôi", on: (p) => ["/my-list", "/history", "/requests", "/account"].includes(p) },
];

export function TabBar() {
  const { path, full } = useLocation();
  return (
    <nav className="tabbar">
      {TABS.map((t) => (
        <Link key={t.to} to={t.to} className={t.on(path, full) ? "on" : ""}
          onClick={() => { if (t.on(path, full)) window.scrollTo({ top: 0, behavior: "smooth" }); }}>
          <Icon name={t.icon} size={24} /><span>{t.label}</span>
        </Link>
      ))}
    </nav>
  );
}

/** Chuông thông báo: tập mới của phim đang theo dõi / xem dở, phim yêu cầu đã có. */
function Bell() {
  const [data, setData] = useState(null);
  const [open, setOpen] = useState(false);
  const load = () => api("/api/notifications").then(setData).catch(() => {});
  useEffect(() => { load(); const t = setInterval(load, 300000); return () => clearInterval(t); }, []);
  const toggle = () => {
    const o = !open;
    setOpen(o);
    if (o && data && data.unread) api("/api/notifications/seen", { method: "POST" }).then(() => setData({ ...data, unread: 0 })).catch(() => {});
  };
  return (
    <div className="usermenu bell">
      <button className="icon-btn" onClick={toggle} aria-label="Thông báo"><Icon name="bell" size={22} />{data && data.unread > 0 && <span className="bell-n">{data.unread > 9 ? "9+" : data.unread}</span>}</button>
      {open && (
        <div className="dropdown notif" onClick={() => setOpen(false)}>
          <div className="dd-name">Thông báo</div>
          {!data || !data.items.length ? <div className="muted small notif-empty">Chưa có gì mới. Thêm phim bộ vào Danh sách để được báo khi có tập mới.</div> :
            data.items.map((n, i) => (
              <Link key={i} to={`/title/${n.title_id}`} className={"notif-item" + (n.unread ? " unread" : "")}>
                {n.poster ? <img src={n.poster} alt="" loading="lazy" /> : <span className="notif-ph" />}
                <span className="grow"><b>{n.name}</b><span className="small">{n.text}</span><span className="muted small">{agoText(n.ts)}</span></span>
              </Link>))}
        </div>
      )}
    </div>
  );
}

function agoText(ts) {
  const s = Date.now() / 1000 - ts;
  if (s < 3600) return `${Math.max(1, Math.round(s / 60))} phút trước`;
  if (s < 86400) return `${Math.round(s / 3600)} giờ trước`;
  return `${Math.round(s / 86400)} ngày trước`;
}

export function Header() {
  const user = useUser();
  const [scrolled, setScrolled] = useState(false);
  const [q, setQ] = useState("");
  const [open, setOpen] = useState(false);
  const [mobile, setMobile] = useState(false);
  const [iosHelp, setIosHelp] = useState(false);
  useEffect(() => {
    const f = () => setScrolled(window.scrollY > 20);
    window.addEventListener("scroll", f, { passive: true });
    return () => window.removeEventListener("scroll", f);
  }, []);
  const submit = (e) => { e.preventDefault(); if (q.trim()) navigate(`/search?q=${encodeURIComponent(q.trim())}`); };
  const logout = async () => { await api("/api/auth/logout", { method: "POST" }).catch(() => {}); authStore.set(null); navigate("/login"); };
  const isStaff = user && (user.role === "admin" || user.role === "editor");
  return (
    <header className={"top" + (scrolled ? " solid" : "")}>
      {iosHelp && <IOSInstallHelp onClose={() => setIosHelp(false)} />}
      <button className="icon-btn only-mobile hamb" onClick={() => setMobile(!mobile)} aria-label="Menu"><Icon name="menu" /></button>
      <Link to="/" className="logo">{window.__SITE__ || "HGVM"}</Link>
      <nav className={mobile ? "open" : ""} onClick={() => setMobile(false)}>
        <Link to="/">Trang Chủ</Link>
        <Link to="/browse?kind=movie">Phim Lẻ</Link>
        <Link to="/browse?kind=tv">Phim Bộ</Link>
        <Link to="/browse?sort=added">Mới Thêm</Link>
        <Link to="/kham-pha">Khám Phá</Link>
        <Link to="/my-list">Danh Sách Của Tôi</Link>
        <Link to="/youtube" className="nav-yt"><svg viewBox="0 0 28 20" width="20" height="14" aria-hidden="true"><rect width="28" height="20" rx="5" fill="#ff0033"/><path d="M11 5.5v9l8-4.5z" fill="#fff"/></svg>YouTube</Link>
        <Link to="/requests">Yêu Cầu Phim</Link>
        {isStaff && <Link to="/admin">Quản Trị</Link>}
      </nav>
      <div className="spacer" />
      <form className="search-box" onSubmit={submit}>
        <Icon name="search" size={20} />
        <input placeholder="Tìm phim, diễn viên…" value={q} onChange={(e) => setQ(e.target.value)} />
      </form>
      {user && <Bell />}
      {user && (
        <div className="usermenu">
          <button className="avatar" style={{ background: avatarColor(user.avatar) }} onClick={() => setOpen(!open)} aria-label="Tài khoản">{(user.display_name || "?")[0].toUpperCase()}</button>
          {open && (
            <div className="dropdown" onClick={() => setOpen(false)}>
              <div className="dd-name">{user.display_name}{user.is_kid ? <span className="muted small"> · trẻ em</span> : null}</div>
              {user.profiles_count > 1 && <Link to="/profiles/switch">Đổi Hồ Sơ</Link>}
              {!user.is_kid && <Link to="/profiles">{user.profiles_count > 1 ? "Quản Lý Hồ Sơ" : "Thêm Hồ Sơ Gia Đình"}</Link>}
              <Link to="/my-list">Danh Sách Của Tôi</Link>
              <Link to="/history">Lịch Sử Xem</Link>
              <Link to="/requests">Yêu Cầu Phim</Link>
              {!user.is_kid && <Link to="/account">Tài Khoản</Link>}
              <InstallButton onIOS={() => setIosHelp(true)} />
              {isStaff && <Link to="/admin">Quản Trị</Link>}
              <button onClick={logout}>Đăng Xuất</button>
            </div>
          )}
        </div>
      )}
    </header>
  );
}

export function Grid({ items }) {
  const yt = items.length > 0 && items.every((it) => it.yt || it.wide);
  return <div className={"grid" + (yt ? " yt-grid" : "")}>{items.map((it) => <Card key={it.id} item={it} />)}</div>;
}

export function Empty({ children }) {
  return <div className="empty">{children}</div>;
}

export function EpisodeItem({ ep, titleId }) {
  const p = ep.progress;
  const pct = p && p.duration ? Math.min(100, (p.position / p.duration) * 100) : 0;
  const t = p && !p.finished ? Math.floor(p.position) : 0;
  return (
    <Link to={`/watch/${titleId}?e=${ep.id}${t ? "&t=" + t : ""}`} className="ep">
      <div className="ep-num">{ep.episode >= 1000 ? "•" : ep.episode}</div>
      <div className="ep-img">
        {ep.still ? <img src={ep.still} alt="" loading="lazy" /> : <div className="ph" />}
        <div className="wcard-play"><Icon name="play" size={28} /></div>
        {pct > 0 && <div className="pbar"><div style={{ width: `${p.finished ? 100 : pct}%` }} /></div>}
      </div>
      <div className="ep-body">
        <div className="ep-title"><span>{ep.name}</span>{ep.new && <span className="badge new">Mới</span>}<span className="muted">{fmtDuration(ep.duration)}</span></div>
        {ep.overview && <p className="ep-ov">{ep.overview}</p>}
      </div>
    </Link>
  );
}

export async function copyText(t) {
  try { await navigator.clipboard.writeText(t); toast("Đã sao chép"); } catch { prompt("Sao chép:", t); }
}
