// Tiện ích dùng chung: gọi API, định tuyến, định dạng.
import { useEffect, useState, useSyncExternalStore, useCallback, useRef } from "react";

// Viết hoa chữ cái đầu mỗi từ (giữ nguyên phần còn lại: FBI, BURN·E, iPhone, 90s) – cùng quy tắc với app/library/titles.py
export function titleCase(s) {
  if (!s) return s;
  return String(s).split(/(\s+)/).map((tok) => {
    if (["x", "vs", "vs.", "v."].includes(tok)) return tok; // Hunter x Hunter, Godzilla vs. Kong
    const m = tok.match(/\p{L}/u);
    if (!m) return tok;
    const i = m.index, ch = tok[i], next = tok[i + 1] || "";
    if (ch !== ch.toLowerCase() || /\d/.test(tok.slice(0, i)) || (next && next === next.toUpperCase() && next !== next.toLowerCase())) return tok;
    return tok.slice(0, i) + ch.toUpperCase() + tok.slice(i + 1);
  }).join("");
}

export class ApiError extends Error {
  constructor(status, message, data) { super(message); this.status = status; this.data = data; }
}

// Mở từ ứng dụng đã cài (PWA) hay trình duyệt thường
export const isApp = () => typeof window !== "undefined" && !!(window.matchMedia && window.matchMedia("(display-mode: standalone)").matches || navigator.standalone);

// Gửi lỗi về quản trị (Quản trị → Lỗi). Lỗi giống nhau chỉ gửi 1 lần/phút; không bao giờ ném lỗi ra ngoài.
const _sent = new Map();
export function reportError(kind, message, extra = {}) {
  try {
    if (!authStore.get()) return;
    const msg = String(message || "").slice(0, 500);
    const k = kind + "|" + msg;
    if (kind !== "report" && Date.now() - (_sent.get(k) || 0) < 60000) return;
    _sent.set(k, Date.now());
    fetch("/api/errors", { method: "POST", credentials: "same-origin", headers: { "Content-Type": "application/json", "X-HGVM": "1" },
      body: JSON.stringify({ kind, message: msg, url: location.pathname + location.search, caps: { app: isApp() }, ...extra }) }).catch(() => {});
  } catch { /* bỏ qua */ }
}

export async function api(path, { method = "GET", body, signal, raw } = {}) {
  const opts = { method, credentials: "same-origin", signal, headers: {} };
  if (method !== "GET") opts.headers["X-HGVM"] = "1";
  if (body !== undefined) { opts.headers["Content-Type"] = "application/json"; opts.body = JSON.stringify(body); }
  const r = await fetch(path, opts);
  if (raw) return r;
  let data = null;
  try { data = await r.json(); } catch { data = null; }
  if (!r.ok) {
    if (r.status === 401 && !path.startsWith("/api/auth/")) authStore.set(null);
    throw new ApiError(r.status, (data && data.error) || `Lỗi ${r.status}`, data);
  }
  return data;
}

// ---- store nhỏ cho người dùng hiện tại ----
function createStore(initial) {
  let v = initial; const subs = new Set();
  return { get: () => v, set: (n) => { v = n; subs.forEach((f) => f()); }, sub: (f) => { subs.add(f); return () => subs.delete(f); } };
}
export const authStore = createStore(undefined); // undefined = đang tải, null = chưa đăng nhập
export const useUser = () => useSyncExternalStore(authStore.sub, authStore.get);

// ---- toast ----
export const toastStore = createStore([]);
let toastId = 0;
export function toast(msg, kind = "info") {
  const id = ++toastId;
  toastStore.set([...toastStore.get(), { id, msg, kind }]);
  setTimeout(() => toastStore.set(toastStore.get().filter((t) => t.id !== id)), 4000);
}

// ---- định tuyến ----
const locStore = createStore(location.pathname + location.search);
window.addEventListener("popstate", () => locStore.set(location.pathname + location.search));
export function navigate(to, { replace = false } = {}) {
  if (to === location.pathname + location.search) return;
  history[replace ? "replaceState" : "pushState"]({}, "", to);
  locStore.set(to);
  if (!replace) window.scrollTo(0, 0);
}
export function useLocation() {
  const full = useSyncExternalStore(locStore.sub, locStore.get);
  const [path, qs = ""] = full.split("?");
  return { path, query: new URLSearchParams(qs), full };
}
export function match(pattern, path) {
  const a = pattern.split("/").filter(Boolean), b = path.split("/").filter(Boolean);
  if (a.length !== b.length) return null;
  const params = {};
  for (let i = 0; i < a.length; i++) {
    if (a[i].startsWith(":")) params[a[i].slice(1)] = decodeURIComponent(b[i]);
    else if (a[i] !== b[i]) return null;
  }
  return params;
}
export function Link({ to, children, className, onClick, ...rest }) {
  return (
    <a href={to} className={className} {...rest}
      onClick={(e) => {
        if (onClick) onClick(e);
        if (e.defaultPrevented || e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey) return;
        e.preventDefault(); navigate(to);
      }}>{children}</a>
  );
}

// ---- hooks ----
export function useApi(path, deps = []) {
  const [state, setState] = useState({ data: null, error: null, loading: true });
  const reload = useCallback(() => {
    if (!path) return;
    const ctl = new AbortController();
    setState((s) => ({ ...s, loading: true }));
    api(path, { signal: ctl.signal })
      .then((data) => setState({ data, error: null, loading: false }))
      .catch((e) => { if (e.name !== "AbortError") setState({ data: null, error: e, loading: false }); });
    return () => ctl.abort();
  }, [path, ...deps]);
  useEffect(() => reload(), [reload]);
  return { ...state, reload };
}

export function useDebounced(value, ms = 300) {
  const [v, setV] = useState(value);
  useEffect(() => { const t = setTimeout(() => setV(value), ms); return () => clearTimeout(t); }, [value, ms]);
  return v;
}

export function useTitle(t) {
  useEffect(() => { document.title = t ? `${t} · ${window.__SITE__ || "HGVM"}` : (window.__SITE__ || "HGVM"); }, [t]);
}

export function useInterval(fn, ms) {
  const ref = useRef(fn); ref.current = fn;
  useEffect(() => { if (!ms) return; const t = setInterval(() => ref.current(), ms); return () => clearInterval(t); }, [ms]);
}

// ---- định dạng ----
export function fmtTime(s) {
  if (!isFinite(s) || s < 0) s = 0;
  s = Math.floor(s);
  const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60), sec = s % 60;
  return (h ? h + ":" + String(m).padStart(2, "0") : m) + ":" + String(sec).padStart(2, "0");
}
export function fmtDuration(s) {
  if (!s) return "";
  const m = Math.round(s / 60);
  return m >= 60 ? `${Math.floor(m / 60)} giờ ${m % 60} phút` : `${m} phút`;
}
export function fmtBytes(b) {
  if (!b) return "0 B";
  const u = ["B", "KB", "MB", "GB", "TB"]; let i = 0;
  while (b >= 1024 && i < u.length - 1) { b /= 1024; i++; }
  return `${b.toFixed(b >= 100 || i === 0 ? 0 : 1)} ${u[i]}`;
}
export function fmtDate(ts) {
  if (!ts) return "—";
  return new Date(ts * 1000).toLocaleString("vi-VN", { dateStyle: "short", timeStyle: "short" });
}
export function ago(ts) {
  if (!ts) return "—";
  const d = Date.now() / 1000 - ts;
  if (d < 60) return "vừa xong";
  if (d < 3600) return `${Math.floor(d / 60)} phút trước`;
  if (d < 86400) return `${Math.floor(d / 3600)} giờ trước`;
  return `${Math.floor(d / 86400)} ngày trước`;
}
export const COUNTRY = { US: "Mỹ", GB: "Anh", KR: "Hàn Quốc", CN: "Trung Quốc", TW: "Đài Loan", HK: "Hồng Kông", JP: "Nhật Bản", TH: "Thái Lan",
  VN: "Việt Nam", FR: "Pháp", DE: "Đức", IN: "Ấn Độ", CA: "Canada", AU: "Úc", ES: "Tây Ban Nha", IT: "Ý" };
export const countryName = (c) => COUNTRY[c] || c;

// màu ảnh đại diện hồ sơ (khớp danh sách AVATARS trên máy chủ)
export const AVATAR_COLORS = { red: "#e11d48", orange: "#f97316", yellow: "#eab308", green: "#16a34a", teal: "#0d9488",
  blue: "#2563eb", purple: "#7c3aed", pink: "#db2777", gray: "#6b7280" };
export const avatarColor = (a) => AVATAR_COLORS[a] || AVATAR_COLORS.red;
