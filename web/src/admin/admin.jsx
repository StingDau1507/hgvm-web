import { useEffect, useState } from "react";
import { api, ago, fmtBytes, fmtDate, fmtTime, Link, navigate, toast, useApi, useInterval, useLocation, useTitle, useUser, useDebounced, titleCase } from "../lib.jsx";
import { copyText, Empty, ErrorBox, Icon, Modal, Poster, Spinner } from "../ui.jsx";
const fmtClock = (t) => new Date(t * 1000).toLocaleString("vi-VN", { hour: "2-digit", minute: "2-digit", day: "2-digit", month: "2-digit" });

const NAV = [["/admin", "Tổng quan"], ["/admin/library", "Thư viện"], ["/admin/import", "Nhập phim"], ["/admin/users", "Người dùng"], ["/admin/errors", "Lỗi & báo lỗi"], ["/admin/requests", "Yêu cầu phim"],
  ["/admin/categories", "Danh mục"], ["/admin/home", "Trang chủ"], ["/admin/settings", "Cài đặt"], ["/admin/audit", "Nhật ký"]];

export function AdminShell({ children }) {
  const { path } = useLocation();
  const user = useUser();
  const [errN, setErrN] = useState(0);
  const loadErr = () => { if (user.role === "admin") api("/api/admin/errors/count").then((r) => setErrN(r.new)).catch(() => {}); };
  useEffect(loadErr, [path]);
  useInterval(loadErr, 60000);
  return (
    <div className="admin">
      <aside>
        <div className="adm-title">Quản Trị</div>
        {NAV.filter(([p]) => user.role === "admin" || ["/admin", "/admin/library", "/admin/requests"].includes(p)).map(([p, l]) => (
          <Link key={p} to={p} className={(p === "/admin" ? path === p : path.startsWith(p)) ? "on" : ""}>{titleCase(l)}{p === "/admin/errors" && errN > 0 && <span className="nav-badge">{errN}</span>}</Link>
        ))}
      </aside>
      <main>{children}</main>
    </div>
  );
}

function Stat({ label, value, sub, to }) {
  const inner = <><div className="stat-v">{value}</div><div className="stat-l">{label}</div>{sub && <div className="muted small">{sub}</div>}</>;
  return to ? <Link to={to} className="stat">{inner}</Link> : <div className="stat">{inner}</div>;
}

// Thiết bị mới xin vào đường hầm từ Internet: chờ quản trị duyệt (cũng duyệt được bằng nút trong Telegram)
function TunnelPending() {
  const { data, reload } = useApi("/api/admin/tunnel");
  useInterval(reload, 4000);
  const rows = (data && data.requests) || [];
  const pend = rows.filter((r) => r.status === "pending");
  const recent = rows.filter((r) => r.status !== "pending").slice(0, 5);
  if (!pend.length && !recent.length) return null;
  const decide = async (id, approve) => {
    try { await api(`/api/admin/tunnel/${id}`, { method: "POST", body: { approve } }); toast(approve ? "Đã duyệt thiết bị" : "Đã từ chối"); }
    catch (e) { toast(e.message, "error"); }
    reload();
  };
  const st = { approved: "Đã duyệt (chờ thiết bị nhận)", done: "Đã duyệt", denied: "Đã từ chối", expired: "Hết hạn" };
  const when = (t) => new Date(t * 1000).toLocaleString("vi-VN");
  return (
    <section className="card-box" style={pend.length ? { border: "1px solid var(--accent)" } : undefined}>
      <div className="row-head"><h3>Thiết bị mới xin vào từ Internet{pend.length ? ` (${pend.length} chờ duyệt)` : ""}</h3></div>
      {pend.map((r) => (
        <div key={r.id} style={{ display: "flex", gap: 12, alignItems: "center", flexWrap: "wrap", padding: "8px 0" }}>
          <div style={{ flex: 1, minWidth: 220 }}>
            <b>{r.name}</b>{r.model ? ` · ${r.model}` : ""} – tài khoản <b>{r.display_name || r.username}</b>
            <div className="muted">IP {r.ip} · {when(r.created_at)} · mã trên thiết bị <b>{r.code}</b></div>
          </div>
          <button className="btn primary" onClick={() => decide(r.id, true)}>Duyệt</button>
          <button className="btn" onClick={() => decide(r.id, false)}>Từ chối</button>
        </div>
      ))}
      {recent.length > 0 && <div className="muted small" style={{ marginTop: 6 }}>
        {recent.map((r) => <div key={r.id}>{when(r.created_at)} · {r.name} ({r.display_name || r.username}, IP {r.ip}) – {st[r.status] || r.status}{r.decided_by ? ` · ${r.decided_by}` : ""}</div>)}
      </div>}
    </section>
  );
}

export function Dashboard() {
  useTitle("Quản trị");
  const user = useUser();
  const { data, error, reload } = useApi("/api/admin/overview");
  useInterval(reload, 5000);
  if (error) return <ErrorBox error={error} retry={reload} />;
  if (!data) return <Spinner />;
  const c = data.counts;
  const scan = data.scan || {};
  const startScan = async (mode) => {
    try {
      const r = await api("/api/admin/scan", { method: "POST", body: { mode } });
      toast(r.queued ? "Đã xếp hàng: quét đầy đủ sẽ chạy ngay khi lượt hiện tại xong" : mode === "full" ? "Bắt đầu quét đầy đủ" : "Bắt đầu quét nhanh");
      reload();
    }
    catch (e) { toast(e.message, "error"); }
  };
  const kill = async (sid) => { await api(`/api/admin/sessions/${sid}`, { method: "DELETE" }); reload(); };
  const maxDay = Math.max(1, ...data.plays_by_day.map((d) => d.n));
  return (
    <div>
      <h1>Tổng quan</h1>
      <TunnelPending />
      <div className="stats">
        <Stat label="Phim lẻ" value={c.movies} to="/admin/library?kind=movie" />
        <Stat label="Phim bộ" value={c.tv} sub={`${c.episodes} tập`} to="/admin/library?kind=tv" />
        <Stat label="Dung lượng thư viện" value={fmtBytes(c.size)} sub={`${c.files} file`} />
        <Stat label="Cần xác nhận" value={c.review} to="/admin/library?status=review" />
        <Stat label="Thiếu thông tin" value={c.incomplete} to="/admin/library?status=incomplete" sub="thiếu ảnh hoặc tóm tắt" />
        <Stat label="Thiếu file" value={c.missing} to="/admin/library?status=missing" />
        <Stat label="Yêu cầu chờ" value={c.requests} to="/admin/requests" />
        {user.role === "admin" && <Stat label="Lỗi mới" value={data.errors_new || 0} to="/admin/errors" sub="thành viên gặp / báo lỗi" />}
      </div>

      <section className="card-box">
        <div className="row-head"><h3>Đang xem ({data.sessions.length})</h3></div>
        {!data.sessions.length ? <p className="muted">Không có ai đang xem.</p> : (
          <table className="tbl">
            <thead><tr><th>Người xem</th><th>Phim</th><th>Vị trí</th><th>Cách phát</th><th>Từ</th><th>Đã gửi</th><th /></tr></thead>
            <tbody>{data.sessions.map((s) => (
              <tr key={s.sid}>
                <td>{s.user}</td><td>{s.title}{s.episode ? ` · ${s.episode}` : ""}</td>
                <td>{fmtTime(s.position)} / {fmtTime(s.duration)}{s.paused ? " (dừng)" : ""}</td>
                <td>{s.mode === "remux" ? "Phát gốc" : `Chuyển mã ${s.height}p · ${s.encoder || ""}`}<div className="muted small">{s.reason}</div></td>
                <td>{s.remote ? "Internet" : "Trong nhà"}<div className="muted small">{s.ip}</div></td>
                <td>{fmtBytes(s.bytes)}</td>
                <td>{user.role === "admin" && <button className="btn small danger" onClick={() => kill(s.sid)}>Dừng</button>}</td>
              </tr>))}</tbody>
          </table>
        )}
      </section>

      <div className="two-col">
        <section className="card-box">
          <h3>Quét thư viện</h3>
          {scan.running ? (
            <div>
              <div><b>{scan.mode === "full" ? "Quét đầy đủ" : "Quét nhanh"}</b> – đang {({ walk: "duyệt thư mục", enrich: "lấy thông tin TMDB", probe: "đọc thông số file", missing: "kiểm tra file mất", merge: "gộp trùng" })[scan.phase] || scan.phase}…</div>
              {scan.total > 0 && <div className="pbar inline"><div style={{ width: `${(scan.done / scan.total) * 100}%` }} /></div>}
              <div className="muted small clamp1">{scan.current}</div>
              <div className="row gap wrap" style={{ marginTop: 8 }}>
                {scan.queued === "full"
                  ? <span className="muted small">Đã xếp hàng: quét đầy đủ sẽ chạy ngay sau lượt này</span>
                  : scan.mode !== "full" && <button className="btn small" onClick={() => startScan("full")}>Quét đầy đủ sau lượt này</button>}
              </div>
            </div>
          ) : (
            <div className="row gap wrap">
              <button className="btn primary" onClick={() => startScan("quick")}>Quét nhanh</button>
              <button className="btn" onClick={() => startScan("full")}>Quét đầy đủ</button>
            </div>
          )}
          {scan.stats && !scan.running && (
            <div className="muted small scan-stats">
              Lần gần nhất: +{scan.stats.titles_new} phim, +{scan.stats.files_new} file, {scan.stats.files_changed} đổi, {scan.stats.files_missing} mất, {scan.stats.enriched} cập nhật TMDB.
              {scan.stats.unavailable_roots && scan.stats.unavailable_roots.length > 0 && <div className="warn">Không đọc được: {scan.stats.unavailable_roots.join(", ")}</div>}
              {scan.stats.unmapped_folders && scan.stats.unmapped_folders.length > 0 && <div className="warn">Thư mục chưa gán danh mục: {scan.stats.unmapped_folders.join(", ")} – <Link to="/admin/categories">gán ngay</Link></div>}
              {scan.stats.errors && scan.stats.errors.length > 0 && <details><summary>{scan.stats.errors.length} lỗi</summary><ul>{scan.stats.errors.slice(0, 30).map((e, i) => <li key={i}>{e}</li>)}</ul></details>}
            </div>
          )}
          {!data.tmdb && <div className="warn small">Chưa cấu hình TMDB – thông tin phim chỉ lấy từ info.json. <Link to="/admin/settings">Cài đặt</Link></div>}
        </section>
        <section className="card-box">
          <h3>Ổ đĩa & máy chủ</h3>
          {data.disks.map((d) => (
            <div key={d.key} className="disk">
              <div className="row between"><b>{d.key}</b><span className="muted small">{d.mounted ? `${fmtBytes(d.used)} / ${fmtBytes(d.total)}` : `Không truy cập được ${d.error || ""}`}</span></div>
              {d.mounted && <div className="pbar inline"><div className={d.used / d.total > 0.9 ? "red" : ""} style={{ width: `${(d.used / d.total) * 100}%` }} /></div>}
            </div>
          ))}
          <div className="muted small">Cache máy chủ: {fmtBytes(data.cache_size)}</div>
          <div className="muted small">Bộ chuyển mã: <b>{({ nvenc: "NVIDIA NVENC", vaapi: "Intel VAAPI", qsv: "Intel Quick Sync", software: "CPU (libx264)" })[data.encoder.encoder] || "đang dò…"}</b></div>
          {data.thumbs && (data.thumbs.running || data.thumbs.done > 0 || data.thumbs.last_error) && (
            <div className="muted small">Ảnh tập phim: <b>{data.thumbs.running ? `đang tạo – còn ${data.thumbs.pending}` : "xong"}</b>
              {` · đã tạo ${data.thumbs.done}`}{data.thumbs.failed ? ` · lỗi ${data.thumbs.failed}` : ""}
              {data.thumbs.last_error && <div className="red">{data.thumbs.last_error}</div>}
            </div>
          )}
          {data.translate && (
            <div className="muted small">Dịch tóm tắt sang tiếng Việt:{" "}
              {!data.translate.enabled ? <b>tắt</b> : (
                <>
                  <b>{data.translate.running ? `đang dịch – còn ${data.translate.pending}` : "sẵn sàng"}</b>
                  {` · đã dịch ${data.translate.done}`}{data.translate.failed ? ` · lỗi ${data.translate.failed}` : ""}
                  {` · ${data.translate.model}`}
                  {data.translate.last_error && <div className="red">{data.translate.last_error}</div>}
                </>
              )}
            </div>
          )}
        </section>
      </div>

      <div className="two-col">
        <section className="card-box">
          <h3>Lượt xem 30 ngày</h3>
          <div className="bars">
            {data.plays_by_day.map((d) => <div key={d.d} className="bar" title={`${d.d}: ${d.n} lượt, ${fmtBytes(d.b)}`}><div style={{ height: `${(d.n / maxDay) * 100}%` }} /></div>)}
          </div>
          {!data.plays_by_day.length && <p className="muted">Chưa có dữ liệu.</p>}
        </section>
        <section className="card-box">
          <h3>Xem nhiều nhất 30 ngày</h3>
          <ol className="top-list">{data.top_titles.map((t) => <li key={t.id}><Link to={`/title/${t.id}`}>{t.title_vi}</Link> <span className="muted">{t.n} lượt</span></li>)}</ol>
        </section>
      </div>
    </div>
  );
}

const STATUS_LABEL = { active: "Hiển thị", review: "Cần xác nhận", hidden: "Đã ẩn", missing: "Thiếu file", incomplete: "Thiếu thông tin" };

export function Library() {
  useTitle("Thư viện");
  const { query } = useLocation();
  const status = query.get("status") || "all";
  const kind = query.get("kind") || "";
  const [q, setQ] = useState("");
  const dq = useDebounced(q, 300);
  const [page, setPage] = useState(1);
  const url = `/api/admin/titles?status=${status}&kind=${kind}&page=${page}&q=${encodeURIComponent(dq)}`;
  const { data, loading } = useApi(url, [url]);
  const set = (k, v) => { const s = new URLSearchParams(query); if (v) s.set(k, v); else s.delete(k); setPage(1); navigate("/admin/library?" + s, { replace: true }); };
  return (
    <div>
      <h1>Thư viện</h1>
      <div className="filters">
        <div className="tabs">{["all", "review", "incomplete", "hidden", "missing", "active"].map((s) => <button key={s} className={status === s ? "on" : ""} onClick={() => set("status", s === "all" ? "" : s)}>{s === "all" ? "Tất cả" : STATUS_LABEL[s]}</button>)}</div>
        <div className="tabs">{[["", "Mọi loại"], ["movie", "Phim lẻ"], ["tv", "Phim bộ"]].map(([k, l]) => <button key={k} className={kind === k ? "on" : ""} onClick={() => set("kind", k)}>{l}</button>)}</div>
        <input placeholder="Tìm…" value={q} onChange={(e) => setQ(e.target.value)} />
        {data && <span className="muted">{data.total} phim</span>}
      </div>
      {loading && !data ? <Spinner /> : (
        <table className="tbl">
          <thead><tr><th /><th>Phim</th><th>Mã</th><th>Thư mục</th><th>File</th><th>Trạng thái</th></tr></thead>
          <tbody>{data.items.map((t) => (
            <tr key={t.id} className="click" onClick={() => navigate(`/admin/title/${t.id}`)}>
              <td><Poster item={t} className="micro" /></td>
              <td><b>{t.name}</b> <span className="muted">{t.year}</span><div className="muted small">{t.kind === "tv" ? "Phim bộ" : "Phim lẻ"} · nguồn: {t.meta_source}{t.meta_locked ? " · đã sửa tay" : ""}{t.featured ? " · ghim banner" : ""}</div></td>
              <td className="small">{t.tmdb_id ? `TMDB ${t.tmdb_id}` : t.ext_id}</td>
              <td className="small muted path">{t.root_key}/{t.rel_dir}</td>
              <td>{t.files}</td>
              <td><span className={"status " + t.status}>{STATUS_LABEL[t.status]}</span></td>
            </tr>))}</tbody>
        </table>
      )}
      {data && data.total > 50 && (
        <div className="row gap center">
          <button className="btn small" disabled={page <= 1} onClick={() => setPage(page - 1)}>‹ Trước</button>
          <span>Trang {page} / {Math.ceil(data.total / 50)}</span>
          <button className="btn small" disabled={page * 50 >= data.total} onClick={() => setPage(page + 1)}>Sau ›</button>
        </div>
      )}
    </div>
  );
}

export function TitleEdit({ id }) {
  const { data: t, error, reload } = useApi(`/api/admin/titles/${id}`, [id]);
  const cats = useApi("/api/admin/categories");
  const [f, setF] = useState(null);
  const [q, setQ] = useState("");
  const [res, setRes] = useState(null);
  const [busy, setBusy] = useState(false);
  useTitle(t && t.title_vi);
  useEffect(() => { if (t) { setF({ title_vi: t.title_vi || "", title_en: t.title_en || "", year: t.year || "", overview: t.overview || "", category_id: t.category_id, status: t.status, featured: !!t.featured }); setQ(t.title_en || t.title_vi || ""); } }, [t]);
  if (error) return <ErrorBox error={error} />;
  if (!t || !f) return <Spinner />;
  const save = async () => {
    try {
      const body = { ...f, year: f.year ? parseInt(f.year) : null, featured: f.featured ? 1 : 0, category_id: parseInt(f.category_id) };
      if (body.status === "missing") delete body.status;
      await api(`/api/admin/titles/${id}`, { method: "PATCH", body }); toast("Đã lưu"); reload();
    } catch (e) { toast(e.message, "error"); }
  };
  const search = async () => {
    try { setRes((await api(`/api/admin/titles/${id}/tmdb-search?q=${encodeURIComponent(q)}&kind=${t.kind}`)).items); } catch (e) { toast(e.message, "error"); }
  };
  const match = async (tmdb_id) => {
    setBusy(true);
    try { await api(`/api/admin/titles/${id}/match`, { method: "POST", body: { tmdb_id } }); toast("Đã cập nhật từ TMDB"); setRes(null); reload(); } catch (e) { toast(e.message, "error"); }
    setBusy(false);
  };
  const refresh = async () => {
    setBusy(true);
    try { await api(`/api/admin/titles/${id}/refresh`, { method: "POST" }); toast("Đã tải lại từ TMDB"); reload(); } catch (e) { toast(e.message, "error"); }
    setBusy(false);
  };
  const catOpts = (cats.data ? cats.data.categories : []).filter((c) => c.kind === t.kind);
  return (
    <div>
      <div className="row gap"><button className="btn small" onClick={() => history.back()}>‹ Quay lại</button><Link className="btn small" to={`/title/${id}`}>Xem trang phim</Link></div>
      <h1>{t.title_vi} <span className="muted">({t.year || "?"})</span></h1>
      <div className="muted small">{t.kind === "tv" ? "Phim bộ" : "Phim lẻ"} · mã thư mục {t.ext_id} · {t.tmdb_id ? `TMDB ${t.tmdb_id}` : "chưa có TMDB"} · nguồn thông tin: {t.meta_source}</div>
      <div className="two-col">
        <section className="card-box form">
          <h3>Thông tin hiển thị</h3>
          <label>Tên tiếng Việt<input value={f.title_vi} onChange={(e) => setF({ ...f, title_vi: e.target.value })} /></label>
          <label>Tên tiếng Anh<input value={f.title_en} onChange={(e) => setF({ ...f, title_en: e.target.value })} /></label>
          <label>Năm<input value={f.year} onChange={(e) => setF({ ...f, year: e.target.value })} /></label>
          <label>Nội dung<textarea rows="5" value={f.overview} onChange={(e) => setF({ ...f, overview: e.target.value })} /></label>
          <label>Danh mục<select value={f.category_id || ""} onChange={(e) => setF({ ...f, category_id: e.target.value })}>{catOpts.map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}</select></label>
          <label>Trạng thái<select value={f.status} onChange={(e) => setF({ ...f, status: e.target.value })}>
            {["active", "review", "hidden"].map((s) => <option key={s} value={s}>{STATUS_LABEL[s]}</option>)}
            {f.status === "missing" && <option value="missing">Thiếu file</option>}
          </select></label>
          <label className="chk"><input type="checkbox" checked={f.featured} onChange={(e) => setF({ ...f, featured: e.target.checked })} /> Ghim lên banner trang chủ</label>
          <p className="muted small">Sửa tên/nội dung sẽ khoá thông tin này, lần quét sau không ghi đè.</p>
          <button className="btn primary" onClick={save}>Lưu</button>
        </section>
        <section className="card-box">
          <h3>Khớp với TMDB</h3>
          <div className="row gap"><input className="grow" value={q} onChange={(e) => setQ(e.target.value)} onKeyDown={(e) => e.key === "Enter" && search()} placeholder="Tên phim hoặc TMDB ID" />
            <button className="btn" onClick={search}>Tìm</button>
            {/^\d+$/.test(q.trim()) && <button className="btn primary" disabled={busy} onClick={() => match(parseInt(q))}>Gán ID {q}</button>}
          </div>
          {t.tmdb_id && <button className="btn small" disabled={busy} onClick={refresh}>Tải lại thông tin từ TMDB</button>}
          {res && (
            <div className="list">
              {res.map((r) => (
                <div className="list-item" key={r.tmdb_id}>
                  {r.poster_url ? <img className="poster mini" src={r.poster_url} alt="" /> : <div className="poster mini ph" />}
                  <div className="grow"><b>{r.title}</b> <span className="muted">({r.year || "?"}) · {r.original_title}</span><div className="muted small clamp2">{r.overview}</div></div>
                  <button className="btn small primary" disabled={busy} onClick={() => match(r.tmdb_id)}>Chọn</button>
                </div>
              ))}
              {!res.length && <Empty>Không có kết quả.</Empty>}
            </div>
          )}
        </section>
      </div>
      <section className="card-box">
        <h3>File ({t.files.length})</h3>
        <table className="tbl small">
          <thead><tr><th>Tập</th><th>Đường dẫn</th><th>Video</th><th>Âm thanh</th><th>Phụ đề</th><th>Dung lượng</th><th>Thời lượng</th></tr></thead>
          <tbody>{t.files.map((x) => (
            <tr key={x.id} className={x.status === "missing" ? "dim" : ""}>
              <td>{x.season != null ? `S${x.season}E${x.episode}` : ""}</td>
              <td className="path">{x.root_key}/{x.rel_path}{x.probe_error && <div className="warn">{x.probe_error}</div>}{x.status === "missing" && <div className="warn">Không còn trên đĩa</div>}</td>
              <td>{(x.vcodec || "?").toUpperCase()} {x.width}×{x.height}{x.pix_fmt && x.pix_fmt.includes("10") ? " 10-bit" : ""}{["smpte2084", "arib-std-b67"].includes(x.color_transfer) ? " HDR" : ""}</td>
              <td>{x.audio.map((a) => `${a.lang} ${a.codec} ${a.channels}ch`).join(", ")}</td>
              <td>{x.subs.map((s) => `${s.lang}${s.kind === "emb" ? "*" : ""}`).join(", ")}</td>
              <td>{fmtBytes(x.size)}</td><td>{fmtTime(x.duration)}</td>
            </tr>))}</tbody>
        </table>
      </section>
    </div>
  );
}

const ROLE = { admin: "Quản trị", editor: "Biên tập", user: "Người xem" };
// giây -> "3 giờ 25 phút" (gọn)
const hm = (s) => { s = Math.round((s || 0) / 60); if (!s) return "0 phút"; const h = Math.floor(s / 60), m = s % 60; return h ? `${h} giờ${m ? ` ${m} phút` : ""}` : `${m} phút`; };
const hShort = (s) => { const h = (s || 0) / 3600; return h >= 10 ? `${Math.round(h)}h` : h >= 1 ? `${h.toFixed(1)}h` : `${Math.round((s || 0) / 60)}p`; };
const LOGIN = { login: "Đăng nhập", login_failed: "Sai mật khẩu", login_failed_totp: "Sai mã 2FA", tv_pair: "Ghép TV", register: "Đăng ký" };
const epLabel = (r) => r.season != null ? `S${String(r.season).padStart(2, "0")}E${String(r.episode).padStart(2, "0")}` : "";

function dayRange(days) {
  const out = [], d = new Date(); d.setHours(12, 0, 0, 0);
  for (let i = days - 1; i >= 0; i--) { const x = new Date(d.getTime() - i * 86400000); out.push(`${x.getFullYear()}-${String(x.getMonth() + 1).padStart(2, "0")}-${String(x.getDate()).padStart(2, "0")}`); }
  return out;
}

const SESS_KIND = { phone: "📱", tv: "📺", pc: "💻", web: "🌐" };

export function UserStats({ id }) {
  const [days, setDays] = useState(30);
  const [page, setPage] = useState(1);
  const { data, error, reload } = useApi(`/api/admin/users/${id}/stats?days=${days}&page=${page}`, [id, days, page]);
  useTitle(data ? `Thống kê · ${data.user.display_name}` : "Thống kê");
  useInterval(() => { if (data && data.streaming.length) reload(); }, 15000);
  if (error) return <ErrorBox error={error} retry={reload} />;
  if (!data) return <Spinner />;
  const { user: u, total: t } = data;
  const byDay = Object.fromEntries(data.by_day.map((d) => [d.d, d]));
  const range = dayRange(Math.min(days, 90));
  const maxDay = Math.max(1, ...range.map((d) => byDay[d]?.sec || 0));
  const maxHeat = Math.max(1, ...data.heat.flat());
  const maxG = Math.max(1, ...data.genres.map((g) => g.sec));
  const maxC = Math.max(1, ...data.categories.map((g) => g.sec));
  const pages = Math.ceil(data.history_total / data.size);
  return (
    <div className="ustats">
      <div className="row gap wrap ustats-head">
        <Link to="/admin/users" className="btn small">← Người dùng</Link>
        <h1>{u.display_name} <span className="muted small">@{u.username} · {ROLE[u.role]}{!u.is_active ? " · đã khoá" : ""}</span></h1>
        <select value={days} onChange={(e) => { setDays(parseInt(e.target.value)); setPage(1); }}>
          {[[7, "7 ngày"], [30, "30 ngày"], [90, "90 ngày"], [365, "1 năm"]].map(([v, l]) => <option key={v} value={v}>{l} qua</option>)}
        </select>
      </div>
      <p className="muted small">Tạo tài khoản {fmtDate(u.created_at)} · đăng nhập gần nhất {ago(u.last_login_at)} · tổng từ trước tới nay {hm(data.alltime.sec)} / {data.alltime.n} lượt
        {data.alltime.first ? ` (từ ${fmtDate(data.alltime.first)})` : ""}</p>

      {data.streaming.length > 0 && <section className="card-box live">
        <h3>Đang xem</h3>
        {data.streaming.map((s, i) => <div key={i} className="small row gap" style={{ alignItems: "center" }}><button className="btn small danger" onClick={async () => { if (!confirm("Dừng luồng xem này?")) return; await api(`/api/admin/plays/${s.id}/stop`, { method: "POST" }); setTimeout(reload, 2500); }}>Dừng</button> ● {s.title} · {fmtTime(s.position)} · {s.mode === "remux" ? "gốc" : `chuyển mã ${s.encoder || ""}`} {s.height ? s.height + "p" : ""} · {s.remote ? "Internet" : "trong nhà"} · {s.ip}{s.paused ? " · tạm dừng" : ""}{s.device ? ` · ${s.device}` : ""}</div>)}
      </section>}

      <div className="stats">
        <Stat label="Thời gian xem" value={hm(t.sec)} sub={`TB ${hm(t.sec / days)}/ngày`} />
        <Stat label="Lượt xem" value={t.n} />
        <Stat label="Phim khác nhau" value={t.titles} sub={`${data.finished} phim/tập đã xem hết`} />
        <Stat label="Ngày có xem" value={`${t.active_days}/${days}`} />
        <Stat label="Xem qua Internet" value={t.sec ? Math.round((100 * t.remote_sec) / t.sec) + "%" : "—"} sub={hm(t.remote_sec)} />
        <Stat label="Dữ liệu đã truyền" value={fmtBytes(t.b)} />
      </div>

      <section className="card-box">
        <h3>Thời gian xem theo ngày{days > 90 ? " (90 ngày gần nhất)" : ""}</h3>
        <div className="bars">{range.map((d) => { const x = byDay[d]; return (
          <div key={d} className="bar" title={`${d.split("-").reverse().join("/")}: ${x ? `${hm(x.sec)} · ${x.n} lượt` : "không xem"}`}><div style={{ height: `${((x?.sec || 0) / maxDay) * 100}%` }} /></div>); })}</div>
        <div className="row bars-axis muted small"><span>{range[0].split("-").reverse().slice(0, 2).join("/")}</span><span>cao nhất {hm(maxDay)}/ngày</span><span>hôm nay</span></div>
      </section>

      <div className="ustats-grid">
        <section className="card-box">
          <h3>Giờ hay xem</h3>
          <div className="heat">
            <div />{Array.from({ length: 24 }, (_, h) => <div key={h} className="heat-h muted">{h % 3 === 0 ? h : ""}</div>)}
            {[1, 2, 3, 4, 5, 6, 0].map((wd) => [<div key={"l" + wd} className="heat-l muted">{data.weekday[wd]}</div>,
              ...data.heat[wd].map((s, h) => <div key={wd + "-" + h} className="heat-c" title={`${data.weekday[wd]} ${h}h–${h + 1}h: ${hm(s)}`}
                style={{ opacity: s ? 0.15 + 0.85 * (s / maxHeat) : 0.06 }} />)])}
          </div>
          <p className="muted small">Ô càng đậm = xem càng nhiều (tính theo giờ bắt đầu xem).</p>
        </section>
        <section className="card-box">
          <h3>Thể loại yêu thích</h3>
          {data.genres.map((g) => <div key={g.g} className="hbar"><span>{g.g}</span><div><i style={{ width: `${(g.sec / maxG) * 100}%` }} /></div><b>{hShort(g.sec)}</b></div>)}
          {!data.genres.length && <p className="muted">Chưa có dữ liệu.</p>}
          <h3 className="mt">Danh mục</h3>
          {data.categories.map((g) => <div key={g.name} className="hbar"><span>{g.name}</span><div><i style={{ width: `${(g.sec / maxC) * 100}%` }} /></div><b>{hShort(g.sec)}</b></div>)}
        </section>
      </div>

      <section className="card-box">
        <h3>Xem nhiều nhất</h3>
        <div className="utop">{data.top.map((it) => (
          <Link key={it.id} to={`/title/${it.id}`} className="utop-it">
            {it.poster_url ? <img className="poster mini" src={it.poster_url} alt="" /> : <div className="poster mini ph" />}
            <div><b>{it.title_vi}</b> <span className="muted">{it.year}</span>
              <div className="small">{hm(it.sec)} · {it.n} lượt · {ago(it.last)}</div>
              <div className="muted small">{it.kind === "tv" ? `${it.eps} tập đã mở · xong ${it.eps_done}/${it.eps_total} tập` : it.pct >= 100 ? "Đã xem hết" : `Đã xem ${it.pct}%`}</div>
              <div className="pbar inline"><div style={{ width: `${it.kind === "tv" ? (100 * it.eps_done) / Math.max(1, it.eps_total) : it.pct}%` }} /></div>
            </div>
          </Link>))}</div>
        {!data.top.length && <p className="muted">Chưa xem phim nào trong khoảng này.</p>}
      </section>

      <section className="card-box">
        <h3>Lịch sử xem ({data.history_total} lượt)</h3>
        <div className="tbl-wrap"><table className="tbl small">
          <thead><tr><th>Lúc</th><th>Phim</th><th>Đã xem</th><th>Đoạn</th><th>Thiết bị</th><th>Kết nối</th><th>Chất lượng</th></tr></thead>
          <tbody>{data.history.map((r) => (
            <tr key={r.id}>
              <td>{fmtClock(r.started_at)}{!r.ended_at && <span className="status available"> đang xem</span>}</td>
              <td>{r.title_id ? <Link to={`/title/${r.title_id}`}>{r.title_vi}</Link> : "(phim đã xoá)"} {epLabel(r) && <span className="muted">{epLabel(r)}</span>}</td>
              <td>{r.approx ? "≈" : ""}{hm(r.sec)}</td>
              <td className="muted">{r.pos_end != null ? `${fmtTime(r.pos_start || 0)} → ${fmtTime(r.pos_end)}` : "—"}{r.duration && r.pos_end != null ? ` / ${fmtTime(r.duration)}` : ""}</td>
              <td>{r.device || (r.mode && r.mode.startsWith("tv-") ? "TV" : "—")}</td>
              <td>{r.remote ? "Internet" : "Trong nhà"} <span className="muted">{r.ip}</span></td>
              <td className="muted">{(r.mode || "").replace("tv-", "") === "remux" ? "Gốc" : "Chuyển mã"}{r.height ? ` ${r.height}p` : ""} · {fmtBytes(r.bytes)}</td>
            </tr>))}</tbody>
        </table></div>
        {pages > 1 && <div className="row gap pager"><button className="btn small" disabled={page <= 1} onClick={() => setPage(page - 1)}>← Mới hơn</button>
          <span className="muted small">Trang {page}/{pages}</span><button className="btn small" disabled={page >= pages} onClick={() => setPage(page + 1)}>Cũ hơn →</button></div>}
        <p className="muted small">"≈" = lượt xem cũ (trước khi có thống kê chi tiết), thời gian ước lượng từ lúc mở tới lúc đóng phim.</p>
      </section>

      <div className="ustats-grid">
        <section className="card-box">
          <h3>Thiết bị đã dùng để xem</h3>
          <table className="tbl small"><thead><tr><th>Thiết bị</th><th>Thời gian</th><th>Lượt</th><th>Gần nhất</th></tr></thead>
            <tbody>{data.devices.map((d) => <tr key={d.device}><td>{d.device}</td><td>{hm(d.sec)}</td><td>{d.n}</td><td>{ago(d.last)}</td></tr>)}</tbody></table>
          <h3 className="mt">Đang đăng nhập ({data.sessions.length})</h3>
          <table className="tbl small"><thead><tr><th>Thiết bị</th><th>IP</th><th>Hoạt động</th><th></th></tr></thead>
            <tbody>{data.sessions.map((s) => <tr key={s.id}>
              <td>{SESS_KIND[s.kind] || ""} {s.device}</td><td>{s.ip}</td><td>{ago(s.last_seen_at)}</td>
              <td><button className="btn small danger" onClick={async () => {
                if (!confirm(`Gỡ "${s.device}" khỏi tài khoản ${u.display_name}? Thiết bị này sẽ phải đăng nhập lại.`)) return;
                await api(`/api/admin/users/${id}/sessions/${s.id}`, { method: "DELETE" }); reload();
              }}>Gỡ</button></td></tr>)}</tbody></table>
          <p className="muted small">Mất điện thoại/TV hoặc cho người khác mượn: bấm Gỡ để thiết bị đó không xem được nữa.</p>
        </section>
        <section className="card-box">
          <h3>Đăng nhập gần đây</h3>
          <table className="tbl small"><tbody>{data.logins.map((l, i) => <tr key={i} className={l.action.startsWith("login_failed") ? "warn" : ""}>
            <td>{fmtClock(l.ts)}</td><td>{LOGIN[l.action] || l.action}</td><td className="muted">{l.ip}</td></tr>)}</tbody></table>
          {!data.logins.length && <p className="muted">Chưa có.</p>}
          <h3 className="mt">Yêu cầu phim</h3>
          <p className="small">{Object.keys(data.requests).length ? Object.entries(data.requests).map(([k, n]) => `${REQ[k] || k}: ${n}`).join(" · ") : "Chưa gửi yêu cầu nào."}</p>
        </section>
      </div>
    </div>
  );
}

function DefaultLimit({ value, onSaved }) {
  const [n, setN] = useState(value);
  useEffect(() => setN(value), [value]);
  const save = async (all) => {
    if (all && !confirm(`Đặt giới hạn ${n} thiết bị xem cùng lúc cho TẤT CẢ tài khoản (trừ quản trị)?`)) return;
    try { await api("/api/admin/users/defaults", { method: "POST", body: { default_max_streams: parseInt(n), apply_all: all } }); toast("Đã lưu"); onSaved(); }
    catch (e) { toast(e.message, "error"); }
  };
  return (
    <div className="card-box row gap wrap" style={{ alignItems: "center" }}>
      <span>Mặc định cho tài khoản mới: xem cùng lúc tối đa</span>
      <input type="number" min="1" max="20" value={n} onChange={(e) => setN(e.target.value)} style={{ width: 70 }} />
      <span>thiết bị</span>
      <button className="btn small primary" onClick={() => save(false)}>Lưu</button>
      <button className="btn small" onClick={() => save(true)}>Áp dụng cho mọi tài khoản</button>
      <span className="muted small">Đăng nhập và cài app trên bao nhiêu máy cũng được; chỉ giới hạn số máy đang phát phim cùng lúc (tính chung web, app điện thoại và TV). Từng người chỉnh riêng ở nút Sửa.</span>
    </div>
  );
}

export function Users() {
  useTitle("Người dùng");
  const me = useUser();
  const { data, reload } = useApi("/api/admin/users");
  const inv = useApi("/api/admin/invites");
  const cats = useApi("/api/admin/categories");
  const [edit, setEdit] = useState(null);
  const [newInv, setNewInv] = useState({ role: "user", days: 7, note: "" });
  const [created, setCreated] = useState(null);
  const createInvite = async () => {
    const r = await api("/api/admin/invites", { method: "POST", body: newInv });
    setCreated(location.origin + r.path); inv.reload();
  };
  const saveUser = async () => {
    const b = { ...edit };
    try {
      await api(`/api/admin/users/${edit.id}`, { method: "PATCH", body: {
        display_name: b.display_name, role: b.role, is_active: b.is_active ? 1 : 0, max_streams: parseInt(b.max_streams),
        max_remote_height: parseInt(b.max_remote_height), is_kid: b.is_kid ? 1 : 0, allowed_categories: b.allowed_categories,
        expires_at: b.expires_at || null, password: b.password || undefined, reset_totp: b.reset_totp || undefined } });
      toast("Đã lưu"); setEdit(null); reload();
    } catch (e) { toast(e.message, "error"); }
  };
  const del = async (u) => { if (!confirm(`Xoá tài khoản ${u.username}? Lịch sử xem của họ sẽ mất.`)) return; await api(`/api/admin/users/${u.id}`, { method: "DELETE" }); reload(); };
  if (!data) return <Spinner />;
  return (
    <div>
      <h1>Người dùng</h1>
      <DefaultLimit value={data.default_max_streams} onSaved={reload} />
      <table className="tbl">
        <thead><tr><th>Tài khoản</th><th>Vai trò</th><th>Giới hạn</th><th>Lần cuối</th><th>Xem 30 ngày</th><th /></tr></thead>
        <tbody>{data.users.map((u) => (
          <tr key={u.id} className={u.is_active ? "" : "dim"}>
            <td><Link to={`/admin/users/${u.id}`} className="user-link"><b>{u.display_name}</b> <span className="muted">@{u.username}</span></Link>{u.streaming > 0 && <span className="status available"> đang xem {u.streaming}/{u.max_streams}</span>}{u.is_kid ? <span className="status"> trẻ em</span> : null}{u.has_totp ? <span className="status"> 2FA</span> : null}{!u.is_active && <span className="status rejected"> đã khoá</span>}{u.profiles && u.profiles.length > 0 && <div className="muted small">Hồ sơ: {u.profiles.map((p) => p.name + (p.is_kid ? " (trẻ em)" : "") + (p.has_pin ? " 🔒" : "")).join(", ")}</div>}</td>
            <td>{ROLE[u.role]}</td>
            <td className="small">Xem cùng lúc ≤ {u.max_streams} thiết bị · Internet ≤ {u.max_remote_height}p{u.allowed_categories ? ` · ${u.allowed_categories.length} danh mục` : ""}{u.expires_at ? ` · hết hạn ${fmtDate(u.expires_at)}` : ""}</td>
            <td className="small">{ago(u.last_seen)}{u.last_title && <div className="muted ellip">{u.last_title}</div>}</td>
            <td className="small"><b>{hm(u.watch_30d)}</b><div className="muted">{u.plays} lượt từ trước tới nay</div></td>
            <td className="row gap"><button className="btn small" onClick={() => navigate(`/admin/users/${u.id}`)}>Thống kê</button><button className="btn small" onClick={() => setEdit({ ...u, password: "", allowed_categories: u.allowed_categories })}>Sửa</button>
              {u.id !== me.id && <button className="btn small danger" onClick={() => del(u)}>Xoá</button>}</td>
          </tr>))}</tbody>
      </table>

      <section className="card-box">
        <h3>Mời người dùng</h3>
        <div className="row gap wrap">
          <input placeholder="Ghi chú (vd. Bà ngoại)" value={newInv.note} onChange={(e) => setNewInv({ ...newInv, note: e.target.value })} />
          <select value={newInv.role} onChange={(e) => setNewInv({ ...newInv, role: e.target.value })}><option value="user">Người xem</option><option value="editor">Biên tập</option></select>
          <select value={newInv.days} onChange={(e) => setNewInv({ ...newInv, days: parseInt(e.target.value) })}>{[1, 3, 7, 14, 30].map((d) => <option key={d} value={d}>Hết hạn sau {d} ngày</option>)}</select>
          <button className="btn primary" onClick={createInvite}>Tạo link mời</button>
        </div>
        {created && <div className="row gap invite-link"><code>{created}</code><button className="btn small" onClick={() => copyText(created)}>Sao chép</button></div>}
        <table className="tbl small">
          <thead><tr><th>Ghi chú</th><th>Vai trò</th><th>Tạo lúc</th><th>Trạng thái</th><th /></tr></thead>
          <tbody>{inv.data && inv.data.invites.map((i) => (
            <tr key={i.code}><td>{i.note || "—"}</td><td>{ROLE[i.role]}</td><td>{fmtDate(i.created_at)}</td>
              <td>{i.used_by ? `Đã dùng bởi ${i.used_by_name}` : i.expires_at < Date.now() / 1000 ? "Hết hạn" : `Còn hạn đến ${fmtDate(i.expires_at)}`}</td>
              <td>{!i.used_by && <><button className="btn small" onClick={() => copyText(location.origin + "/invite/" + i.code)}>Sao chép</button> <button className="btn small" onClick={async () => { await api(`/api/admin/invites/${i.code}`, { method: "DELETE" }); inv.reload(); }}>Huỷ</button></>}</td></tr>))}</tbody>
        </table>
      </section>

      {edit && (
        <Modal onClose={() => setEdit(null)}>
          <h2>Sửa {edit.username}</h2>
          <div className="form">
            <label>Tên hiển thị<input value={edit.display_name || ""} onChange={(e) => setEdit({ ...edit, display_name: e.target.value })} /></label>
            <label>Vai trò<select value={edit.role} onChange={(e) => setEdit({ ...edit, role: e.target.value })}>{Object.entries(ROLE).map(([k, l]) => <option key={k} value={k}>{l}</option>)}</select></label>
            <div className="row gap">
              <label>Số thiết bị xem cùng lúc (web + app + TV)<input type="number" min="1" max="20" value={edit.max_streams} onChange={(e) => setEdit({ ...edit, max_streams: e.target.value })} /></label>
              <label>Chất lượng tối đa qua Internet<select value={edit.max_remote_height} onChange={(e) => setEdit({ ...edit, max_remote_height: e.target.value })}>{[480, 720, 1080, 2160].map((h) => <option key={h} value={h}>{h === 2160 ? "4K" : h + "p"}</option>)}</select></label>
            </div>
            <label className="chk"><input type="checkbox" checked={!!edit.is_kid} onChange={(e) => setEdit({ ...edit, is_kid: e.target.checked })} /> Tài khoản trẻ em (chỉ thấy danh mục an toàn cho trẻ)</label>
            <label className="chk"><input type="checkbox" checked={edit.allowed_categories !== null && edit.allowed_categories !== undefined} onChange={(e) => setEdit({ ...edit, allowed_categories: e.target.checked ? [] : null })} /> Giới hạn danh mục được xem</label>
            {Array.isArray(edit.allowed_categories) && cats.data && (
              <div className="checks">{cats.data.categories.map((c) => (
                <label key={c.id} className="chk"><input type="checkbox" checked={edit.allowed_categories.includes(c.id)}
                  onChange={(e) => setEdit({ ...edit, allowed_categories: e.target.checked ? [...edit.allowed_categories, c.id] : edit.allowed_categories.filter((x) => x !== c.id) })} /> {c.name}</label>))}</div>
            )}
            <label>Hết hạn tài khoản<input type="date" value={edit.expires_at ? new Date(edit.expires_at * 1000).toISOString().slice(0, 10) : ""} onChange={(e) => setEdit({ ...edit, expires_at: e.target.value ? Math.floor(new Date(e.target.value + "T23:59:59").getTime() / 1000) : null })} /></label>
            <label>Đặt mật khẩu mới (để trống nếu không đổi)<input type="password" autoComplete="new-password" value={edit.password} onChange={(e) => setEdit({ ...edit, password: e.target.value })} /></label>
            {edit.has_totp ? <label className="chk"><input type="checkbox" checked={!!edit.reset_totp} onChange={(e) => setEdit({ ...edit, reset_totp: e.target.checked })} /> Tắt xác thực 2 lớp (khi người dùng mất điện thoại)</label> : null}
            <label className="chk"><input type="checkbox" checked={!!edit.is_active} onChange={(e) => setEdit({ ...edit, is_active: e.target.checked })} /> Cho phép đăng nhập</label>
            <div className="row gap"><button className="btn primary" onClick={saveUser}>Lưu</button><button className="btn" onClick={() => setEdit(null)}>Huỷ</button></div>
          </div>
        </Modal>
      )}
    </div>
  );
}

const REQ = { pending: "Chờ duyệt", approved: "Đã duyệt", rejected: "Từ chối", available: "Đã có" };
const REQ_LABEL = { ...REQ, cleaned: "Đã dọn" };

const JOB = { queued: "Chờ lượt", copying: "Đang chép", importing: "Đang nhập phim", done: "Xong", error: "Lỗi", cancelled: "Đã huỷ" };
const JOB_CLS = { queued: "pending", copying: "approved", importing: "approved", done: "available", error: "rejected", cancelled: "rejected" };

function JobLine({ j, onAction }) {
  const pct = j.bytes_total ? Math.min(100, Math.round((j.bytes_done / j.bytes_total) * 100)) : 0;
  const active = ["queued", "copying", "importing"].includes(j.status);
  return (
    <div className="job-line">
      <span className={"status " + JOB_CLS[j.status]}>{JOB[j.status] || j.status}</span>{j.upgrade ? <span className="status">{j.upgrade === 3 ? "Nâng chất lượng" : j.upgrade === 2 ? "Bổ sung phụ đề Việt" : "Nâng cấp thuyết minh"}</span> : j.backlog ? <span className="status">Tồn đọng</span> : null}{" "}
      <span className="small">{j.source} · {j.category} · {j.files_done}/{j.files_total} file{j.episodes ? ` (${j.episodes} tập)` : ""} · {fmtBytes(j.bytes_done)}/{fmtBytes(j.bytes_total)}
        {j.auto ? " · tự động" : j.by_user ? ` · ${j.by_user}` : ""}</span>
      {active && <div className="progress"><div style={{ width: pct + "%" }} /></div>}
      {j.error && <div className="small warn">{j.error}</div>}
      {onAction && <span className="row gap">
        {active && <button className="btn small" onClick={() => onAction(j, "cancel")}>Huỷ</button>}
        {j.status === "error" && <button className="btn small" onClick={() => onAction(j, "retry")}>Thử lại</button>}
      </span>}
    </div>
  );
}

function FetchQueue({ tick }) {
  const { data, reload } = useApi("/api/admin/fetch");
  useInterval(reload, 5000);
  useEffect(() => { reload(); }, [tick]);
  if (!data) return null;
  const active = data.jobs.filter((j) => ["queued", "copying", "importing"].includes(j.status));
  const recent = data.jobs.filter((j) => !active.includes(j)).slice(0, 8);
  const r = data.runner || {};
  const alive = r.heartbeat && Date.now() / 1000 - r.heartbeat < 60;
  const act = async (j, action) => {
    if (action === "cancel" && !confirm(`Huỷ tải “${j.title}”?`)) return;
    try { await api(`/api/admin/fetch/${j.id}/${action}`, { method: "POST" }); reload(); } catch (e) { toast(e.message, "error"); }
  };
  if (!active.length && !recent.length) return null;
  return (
    <section className="card-box">
      <h3>Tải từ cloud {active.length > 0 && <span className="muted small">· {active.length} việc</span>}</h3>
      <p className="muted small">
        Mỗi lượt chép tối đa 3 yêu cầu (phim bộ 3 tập/lượt rồi nhường yêu cầu khác) vào Download-new, rồi tự chạy nhập phim.{" "}
        {!alive ? <span className="warn">Dịch vụ trên máy chủ (hgvm-import-runner) không phản hồi – chưa chép được.</span>
          : r.phase === "copying" ? `Đang chép${r.current ? `: ${r.current.file}` : ""}`
          : r.phase === "importing" ? "Đang chạy nhập phim…" : r.phase === "importing_wait" ? "Chờ chạy nhập phim…" : "Đang chờ."}
        {r.message && <span className="warn"> {r.message}</span>}
      </p>
      <p className="muted small">
        Thứ tự: yêu cầu của thành viên trước; tồn đọng (xen kẽ hoàn thiện tiếng Việt) chỉ chạy khi không còn yêu cầu thành viên –
        việc tồn đọng đang chép dở được làm xong rồi mới nhường.
        {data.backlog_quota && !data.backlog_quota.cap_gb && <> Tồn đọng: không giới hạn GB/ngày.</>}
        {data.backlog_quota && data.backlog_quota.cap_gb > 0 && <> Hạn mức tồn đọng: {data.backlog_quota.used_gb}/{data.backlog_quota.cap_gb} GB trong 24 giờ
          {data.backlog_quota.resume_at && <span className="warn"> – đã hết, tự chạy lại lúc {fmtClock(data.backlog_quota.resume_at)}</span>}.</>}
        {(data.quota || []).map((q) => (
          <span className="warn" key={q.source}> Nguồn {q.source} hết quota Google ({q.why}) – tự chạy lại lúc {fmtClock(q.until)}.</span>
        ))}
      </p>
      <div className="list">
        {[...active, ...recent].map((j) => (
          <div className="list-item" key={j.id}>
            <div className="grow"><b>{j.title}</b> <span className="muted">({j.year || "?"}) · {j.kind === "tv" ? "Phim bộ" : "Phim lẻ"}</span>
              <JobLine j={j} onAction={act} /></div>
          </div>
        ))}
      </div>
    </section>
  );
}

function Sources({ g, cats, onDone, replace }) {
  const [cands, setCands] = useState(g.candidates);
  const [busy, setBusy] = useState(false);
  const [cat, setCat] = useState("");
  const [open, setOpen] = useState(false);
  const research = async () => {
    setBusy(true);
    try { const r = await api("/api/admin/requests/resolve", { method: "POST", body: { kind: g.kind, tmdb_id: g.tmdb_id } }); setCands(r.candidates); setOpen(true); }
    catch (e) { toast(e.message, "error"); }
    setBusy(false);
  };
  const fetchIt = async (c) => {
    const noVi = !(c.vi && c.vi.ok);
    if (!confirm(`${noVi ? (c.vi ? "⚠ Bản này KHÔNG có thuyết minh lẫn phụ đề Việt.\n" : "⚠ Chưa kiểm tra tiếng Việt của bản này.\n") : ""}${replace ? "Tải bản này THAY bản đang có trong thư viện" : "Tải"} “${c.label}” từ ${c.source}${c.quality && c.quality.size ? ` (${fmtBytes(c.quality.size)})` : ""}?`)) return;
    setBusy(true);
    try { await api("/api/admin/fetch", { method: "POST", body: { kind: g.kind, tmdb_id: g.tmdb_id, source: c.source, rel: c.rel, category: cat || null, replace: !!replace } });
      toast("Đã thêm vào hàng đợi tải"); onDone(); }
    catch (e) { toast(e.message, "error"); }
    setBusy(false);
  };
  const reject = async (c, undo) => {
    if (!undo && !confirm(`Xác nhận “${c.label}” (${c.source}) KHÔNG phải phim “${g.title}”?\nNguồn này sẽ không bao giờ được tải cho phim này.`)) return;
    setBusy(true);
    try { const r = await api("/api/admin/requests/reject-source", { method: "POST", body: { kind: g.kind, tmdb_id: g.tmdb_id, source: c.source, rel: c.rel, undo } });
      setCands(r.candidates); if (!undo && r.candidates.every((x) => x.rejected)) { toast("Mọi nguồn đều sai – đã chuyển sang “Xử lý sau”"); onDone(); } }
    catch (e) { toast(e.message, "error"); }
    setBusy(false);
  };
  useEffect(() => { if (replace && cands == null && g.tmdb_id) research(); }, []);
  if (!g.tmdb_id) return <div className="small muted">Không có mã TMDB – không tra được cloud</div>;
  const list = cands || [];
  const exact = list.filter((c) => c.exact).length;
  const bad = list.filter((c) => c.rejected).length;
  const exactNoVi = exact > 0 && !list.some((c) => c.exact && c.vi && c.vi.ok);
  return (
    <div className="sources">
      <div className="small">
        {cands == null ? <span className="muted">Chưa tìm nguồn cloud (tự tìm trong vài phút)</span>
          : list.length ? <a href="#" onClick={(e) => { e.preventDefault(); setOpen(!open); }}>☁ {list.length} nguồn{exact ? ` · ${exact} khớp chắc chắn` : " · chưa chắc chắn – kiểm tra rồi chọn bản đúng hoặc đánh dấu sai"}{bad ? ` · ${bad} sai` : ""}{exactNoVi ? " · ⚠ không có thuyết minh/phụ đề Việt – cần xác nhận" : ""} {open ? "▴" : "▾"}</a>
          : <span className="muted">Không tìm thấy trên cloud</span>}
        {" "}<button className="btn small" disabled={busy} onClick={research}>{busy ? "Đang tìm…" : "Tìm lại"}</button>
      </div>
      {open && list.length > 0 && (
        <>
          <table className="tbl small src-tbl">
            <thead><tr><th>Nguồn</th><th>Thư mục</th><th>Chất lượng</th><th>Tiếng Việt</th><th>Dung lượng</th><th>Điểm</th><th /></tr></thead>
            <tbody>{list.map((c, i) => (
              <tr key={c.source + c.rel} className={c.rejected ? "rejected" : i === 0 && c.exact ? "best" : ""}>
                <td>{c.source}</td>
                <td><span className="path">{c.label}</span><div className={c.exact ? "ok" : "muted"}>{c.exact ? "✓ " : ""}{c.why}{c.kind ? ` · ${c.kind === "tv" ? "phim bộ" : "phim lẻ"}` : ""}</div>{c.blocked ? <div className="err">Nguồn chặn tải ({c.blocked})</div> : null}</td>
                <td>{c.label_q || "—"}{c.quality && c.quality.eps && c.quality.eps.length ? <div className="muted">{c.quality.eps.length} tập</div> : null}</td>
                <td className={c.vi ? (c.vi.ok ? "ok" : "err") : "muted"} title={c.vi ? c.vi.how : "Chưa kiểm tra – bấm Tìm lại"}>{c.vi_label || "?"}</td>
                <td>{c.quality ? fmtBytes(c.quality.size) : ""}</td>
                <td>{c.score != null ? c.score : ""}</td>
                <td className="nowrap">{c.rejected
                  ? <button className="btn small" disabled={busy} onClick={() => reject(c, true)}>Bỏ đánh dấu sai</button>
                  : <><button className="btn small" disabled={busy || (c.score != null && c.score <= -100)} onClick={() => fetchIt(c)}>Tải bản này</button>{" "}
                    <button className="btn small danger" disabled={busy} title="Thư mục này không phải phim đang yêu cầu" onClick={() => reject(c, false)}>Không đúng</button></>}</td>
              </tr>))}</tbody>
          </table>
          <label className="small">Thư mục chờ: <select value={cat} onChange={(e) => setCat(e.target.value)}>
            <option value="">Tự chọn theo TMDB</option>{(cats[g.kind] || []).map((x) => <option key={x} value={x}>{x}</option>)}</select></label>
        </>
      )}
    </div>
  );
}

/** YouTube (Video / Âm nhạc / Karaoke): duyệt yêu cầu của thành viên -> runner trên host tải về /mnt/xpen240/Media. */
// dòng báo lỗi YouTube: dán link thay thế (Facebook / YouTube) ngay tại chỗ -> tải lại; tập phim bộ vào đúng số tập
function AltLink({ x, done }) {
  const [url, setUrl] = useState("");
  const [busy, setBusy] = useState(false);
  const go = async () => {
    setBusy(true);
    try {
      const r = await api(`/api/admin/yt/requests/${x.id}/alt`, { method: "POST", body: { url: url.trim() } });
      toast(`Đang tải lại từ ${r.site === "fb" ? "Facebook" : "YouTube"}` + (x.series_ep ? " – vào đúng tập của phim bộ" : "")); setUrl(""); done();
    } catch (e) { toast(e.message, "error"); }
    setBusy(false);
  };
  return <div className="row gap" style={{ marginTop: 6 }}>
    <input className="grow" placeholder="Dán link thay thế (Facebook hoặc YouTube) để tải lại" value={url} onChange={(e) => setUrl(e.target.value)}
      onKeyDown={(e) => e.key === "Enter" && url.trim() && !busy && go()} />
    <button className="btn small primary" disabled={busy || !url.trim()} onClick={go}>{busy ? "Đang đọc link…" : "Dùng link này"}</button>
  </div>;
}

function YtAdmin() {
  const [scope, setScope] = useState("open");
  const { data, reload } = useApi(`/api/admin/yt?scope=${scope}`);
  useInterval(reload, 10000);
  if (!data) return null;
  const items = data.items || [];
  const cnt = data.counts || {};
  const r = data.runner || {};
  const alive = r.heartbeat && Date.now() / 1000 - r.heartbeat < 60;
  const act = async (ids, action, batch) => {
    if (action === "reject" && !confirm(`Từ chối ${ids.length} yêu cầu YouTube?`)) return;
    try {
      if (batch) { const r = await api(`/api/admin/yt/batches/${batch.id}/approve`, { method: "POST" }); toast(r.message); }
      else await api(`/api/admin/yt/bulk`, { method: "POST", body: { ids, action } });
      reload();
    } catch (e) { toast(e.message, "error"); }
  };
  const pending = items.filter((x) => x.status === "pending");
  const len = (s) => !s ? "" : s >= 3600 ? `${Math.floor(s / 3600)}g${String(Math.floor(s / 60) % 60).padStart(2, "0")}` : `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
  return (
    <div className="card-box">
      <div className="row gap wrap">
        <h2 style={{ margin: 0 }}>YouTube – Video, Âm nhạc & Karaoke</h2>
        <span className="muted small">Chờ duyệt {cnt.pending || 0} · đang tải {(cnt.approved || 0) + (cnt.downloading || 0)} · lỗi {cnt.error || 0} · đã có {cnt.ready || 0}</span>
        <span className={"small " + (alive ? "muted" : "warn")}>{alive ? (r.message || (r.current ? "Runner đang tải" : "Runner sẵn sàng")) : "Runner chưa chạy phần YouTube (cần khởi động lại dịch vụ)"}</span>
        <div className="grow" />
        <div className="tabs">{[["open", "Đang mở"], ["all", "Tất cả"]].map(([k, l]) => <button key={k} className={scope === k ? "on" : ""} onClick={() => setScope(k)}>{l}</button>)}</div>
        {pending.length > 1 && <button className="btn small primary" onClick={() => act(pending.map((x) => x.id), "approve")}>Duyệt tất cả ({pending.length})</button>}
      </div>
      {(data.batches || []).length > 0 && <>
        <h3>Lưu cả danh sách phát</h3>
        <div className="list">{data.batches.map((b) => {
          const c = b.counts || {}, ok = c.ready || 0, wait = (c.approved || 0) + (c.downloading || 0) + (c.importing || 0);
          const stop = async () => {
            if (!confirm(`Dừng phần chưa tải (${wait + (c.pending || 0)} video) của danh sách "${b.title}"?\nVideo đã tải xong giữ nguyên.`)) return;
            try { const r = await api(`/api/admin/yt/batches/${b.id}/stop`, { method: "POST" }); toast(`Đã dừng ${r.n} video`); reload(); } catch (e) { toast(e.message, "error"); }
          };
          return (
            <div className="list-item" key={b.id}>
              <a href={b.playlist_id.startsWith("chv:") ? `https://www.youtube.com/channel/${b.playlist_id.slice(4)}/videos` : b.playlist_id.startsWith("ch:") ? `https://www.youtube.com/channel/${b.playlist_id.slice(3)}/playlists` : `https://www.youtube.com/playlist?list=${b.playlist_id}`} target="_blank" rel="noreferrer noopener" className="grow" style={{ color: "inherit" }}>
                <div className="strong clamp2">☰ {b.title}</div>
                <div className="muted small">{b.kind_vi || b.kind} · {b.channel} · {b.display_name || b.username} · {ago(b.created_at)} ·
                  {` ${b.n} video · ${len(b.total_sec)}`} · đã tải {ok}{wait ? ` · còn ${wait}` : ""}{c.pending ? ` · chờ duyệt ${c.pending}` : ""}{c.error ? ` · lỗi ${c.error}` : ""}
                  {c.rejected ? ` · bỏ ${c.rejected}` : ""}{b.stopped_by ? ` · dừng bởi ${b.stopped_by}` : ""}</div>
                {wait > 0 && <div className="pbar" style={{ position: "relative", marginTop: 6 }}><div style={{ width: `${100 * ok / b.n}%` }} /></div>}
              </a>
              {c.pending > 0 && <button className="btn small primary" onClick={() => act([], "approve", b)}>Duyệt cả danh sách</button>}
              {(wait > 0 || c.pending > 0) && <button className="btn small" onClick={stop}>⏹ Dừng phần còn lại</button>}
              {!wait && !c.pending && <span className="status available">Xong</span>}
            </div>);
        })}</div>
        <h3>Video lẻ</h3>
      </>}
      {!items.length && <p className="muted small">Không có yêu cầu YouTube nào.</p>}
      <div className="list">
        {items.map((x) => (
          <div className="list-item yt-item" key={x.id}>
            <a href={x.url || `https://www.youtube.com/watch?v=${x.yt_id}`} target="_blank" rel="noreferrer noopener"><img className="yt-thumb" src={x.thumb} alt="" loading="lazy" /></a>
            <div className="grow">
              <div className="strong clamp2">{x.title} {x.ai && <span className="tag-ai" title={`Có chữ “${x.ai}” trong tên/kênh`}>Có thể là nhạc AI</span>}</div>
              <div className="muted small">{x.kind_vi} · {x.channel || "?"}{x.duration ? ` · ${len(x.duration)}` : ""} · {x.display_name || x.username} · {ago(x.created_at)}
                {x.decided_by ? ` · duyệt bởi ${x.decided_by}` : ""}{x.error ? <span className="warn"> · {x.error}</span> : ""}
                {x.alt_url && <> · nguồn thay thế: <a href={x.alt_url} target="_blank" rel="noreferrer noopener">{x.alt_site === "fb" ? "Facebook" : "YouTube"}</a></>}</div>
              {x.can_alt && <AltLink x={x} done={reload} />}
            </div>
            <span className={"status " + ({ ready: "available", downloading: "approved", importing: "approved", error: "rejected" }[x.status] || x.status)}>
              {x.status_vi}{x.status === "downloading" && x.progress ? ` ${Math.round(x.progress)}%` : ""}</span>
            {["pending", "error", "rejected"].includes(x.status) && <button className="btn small primary" onClick={() => act([x.id], "approve")}>{x.status === "pending" ? "Duyệt" : "Tải lại"}</button>}
            {["pending", "approved", "error"].includes(x.status) && <button className="btn small" onClick={() => act([x.id], "reject")}>Từ chối</button>}
            {x.status === "ready" && x.title_id && <Link className="btn small" to={`/title/${x.title_id}`}>Xem</Link>}
            {["rejected", "error", "ready"].includes(x.status) && <button className="btn small" title="Xoá khỏi danh sách (không xoá video đã tải)" onClick={() => act([x.id], "delete")}>Xoá</button>}
          </div>
        ))}
      </div>
    </div>
  );
}

/** Video YouTube đã xoá (tải nhầm): runner chuyển vào <ổ>/.hgvm-trash, giữ N ngày rồi xoá hẳn – khôi phục được trong thời gian đó. */
function YtTrashList() {
  const { data, reload } = useApi("/api/admin/yt/trash");
  useEffect(() => { const t = setInterval(reload, 15000); return () => clearInterval(t); }, []);
  const items = data?.items || [];
  if (!items.length) return null;
  const ST = { queued: "Đang xoá…", trashed: "Trong thùng rác", restore: "Đang khôi phục…", restored: "Đã khôi phục", purged: "Đã xoá hẳn", error: "Lỗi" };
  const restore = async (x) => {
    try { await api(`/api/admin/yt/trash/${x.id}/restore`, { method: "POST" }); toast("Đang khôi phục"); reload(); } catch (e) { toast(e.message, "error"); }
  };
  const inTrash = items.filter((x) => ["queued", "trashed", "error"].includes(x.state));
  return (
    <div className="card-box" style={{ marginTop: 16 }}>
      <h2 style={{ marginTop: 0 }}>Thùng rác YouTube <span className="muted small">({inTrash.length} video · {fmtBytes(inTrash.reduce((a, x) => a + (x.size || 0), 0))} · giữ {data.trash_days} ngày rồi xoá hẳn)</span></h2>
      <div className="list">
        {items.map((x) => (
          <div className="list-item yt-item" key={x.id}>
            <img className="yt-thumb" src={x.thumb} alt="" loading="lazy" />
            <div className="grow"><div className="strong clamp2">{x.title}</div>
              <div className="muted small">{{ "am-nhac": "Âm nhạc", karaoke: "Karaoke", "youtube-video": "Video" }[x.cat] || x.cat} · {fmtBytes(x.size || 0)} · xoá bởi {x.who} {ago(x.created_at)}
                {x.purge_at ? ` · xoá hẳn ${new Date(x.purge_at * 1000).toLocaleDateString("vi-VN")}` : ""}{x.error ? <span className="warn"> · {x.error}</span> : ""}</div></div>
            <span className={"status " + ({ trashed: "rejected", purged: "rejected", restored: "available", error: "rejected" }[x.state] || "approved")}>{ST[x.state] || x.state}</span>
            {["queued", "trashed", "error"].includes(x.state) && <button className="btn small" onClick={() => restore(x)}>Khôi phục</button>}
          </div>
        ))}
      </div>
    </div>
  );
}

/** Bài phát tạm từ YouTube (chưa lưu) – xếp theo số người nghe; "Nên lưu" khi nhiều người nghe lại. */
function YtPopular() {
  const [days, setDays] = useState(30);
  const { data, reload } = useApi(`/api/admin/yt/popular?days=${days}`);
  const [kinds, setKinds] = useState({});
  if (!data) return null;
  const items = data.items || [];
  const save = async (x) => {
    try { await api("/api/admin/yt/save", { method: "POST", body: { yt_id: x.yt_id, kind: kinds[x.yt_id] || "music" } }); toast("Đã đưa vào hàng tải"); reload(); }
    catch (e) { toast(e.message, "error"); }
  };
  const mins = (s) => s >= 3600 ? `${(s / 3600).toFixed(1)} giờ` : `${Math.round(s / 60)} phút`;
  return (
    <div className="card-box">
      <div className="row gap wrap">
        <h2 style={{ margin: 0 }}>Nghe nhiều trên YouTube <span className="muted small">(phát tạm, chưa lưu)</span></h2>
        <div className="grow" />
        <div className="tabs">{[[7, "7 ngày"], [30, "30 ngày"], [90, "90 ngày"]].map(([k, l]) => <button key={k} className={days === k ? "on" : ""} onClick={() => setDays(k)}>{l}</button>)}</div>
      </div>
      <p className="muted small">“Nên lưu”: ≥ {data.rule.plays} lượt từ ≥ {data.rule.users} người. Bấm Tải về để lưu hẳn vào Âm nhạc / Karaoke / Video.</p>
      {!items.length && <p className="muted small">Chưa ai phát tạm video YouTube nào.</p>}
      <div className="list">
        {items.map((x) => (
          <div className="list-item yt-item" key={x.yt_id}>
            <a href={`https://www.youtube.com/watch?v=${x.yt_id}`} target="_blank" rel="noreferrer noopener"><img className="yt-thumb" src={x.thumb} alt="" loading="lazy" /></a>
            <div className="grow">
              <div className="strong clamp2">{x.title || x.yt_id} {x.suggest && <span className="status approved">Nên lưu</span>} {x.ai && <span className="tag-ai">Có thể là nhạc AI</span>}</div>
              <div className="muted small">{x.channel || "?"} · {x.plays} lượt · {x.users} người ({x.who}) · nghe {mins(x.listen_sec || 0)} · {ago(x.last_at)}</div>
            </div>
            {x.available ? <Link className="btn small" to={`/title/${x.available}`}>Đã lưu</Link>
              : x.request ? <span className="status pending">Đang xử lý</span>
              : <>
                  <select value={kinds[x.yt_id] || "music"} onChange={(e) => setKinds({ ...kinds, [x.yt_id]: e.target.value })}>
                    <option value="music">Âm nhạc</option><option value="karaoke">Karaoke</option><option value="video">Video</option></select>
                  <button className="btn small primary" onClick={() => save(x)}>Tải về</button>
                </>}
          </div>
        ))}
      </div>
    </div>
  );
}

/** Cookie tài khoản YouTube (Premium) – tải file cookies.txt lên; không bao giờ hiện nội dung. */
function YtCookies() {
  const { data, reload } = useApi("/api/admin/yt/cookies");
  const [busy, setBusy] = useState(false);
  useInterval(() => data && data.checking && reload(), 4000);
  if (!data) return null;
  const check = async () => {
    try { await api("/api/admin/yt/cookies", { method: "POST", body: { check: true } }); reload(); } catch (err) { toast(err.message, "error"); }
  };
  const upload = async (e) => {
    const f = e.target.files && e.target.files[0];
    e.target.value = "";
    if (!f) return;
    setBusy(true);
    try { await api("/api/admin/yt/cookies", { method: "POST", body: { text: await f.text() } }); toast("Đã lưu cookie YouTube"); reload(); }
    catch (err) { toast(err.message, "error"); } finally { setBusy(false); }
  };
  const del = async () => {
    if (!confirm("Xoá cookie YouTube? Máy chủ sẽ tải/phát không đăng nhập.")) return;
    try { await api("/api/admin/yt/cookies", { method: "DELETE" }); reload(); } catch (err) { toast(err.message, "error"); }
  };
  return (
    <div className="card-box">
      <h2 style={{ marginTop: 0 }}>Tài khoản YouTube (cookie)</h2>
      <p className="small">{!data.present ? <span className="muted">Chưa có cookie – đang dùng YouTube không đăng nhập.</span>
        : <>{data.login ? "Đã đăng nhập" : <span className="warn">File không có cookie đăng nhập (SAPISID/LOGIN_INFO)</span>} · {data.count} cookie · cập nhật {ago(data.updated)}
            {data.expired ? <span className="warn"> · {data.expired} cookie đã hết hạn</span> : ""}
            {data.next_expiry ? ` · cái sớm nhất hết hạn ${fmtDate(data.next_expiry)}` : ""}</>}</p>
      {data.present && (
        <p className="small">
          {data.checking ? <span className="muted">Đang kiểm tra với YouTube…</span>
            : data.ok === false ? <span className="warn">✗ Cookie hỏng: {data.error} – cần tải file mới</span>
            : data.ok ? <span>✓ Còn dùng được</span> : <span className="muted">Chưa kiểm tra</span>}
          {data.checked_at ? <span className="muted"> · kiểm tra {ago(data.checked_at)}{data.source ? ` (${data.source})` : ""}</span> : ""}
          {data.refreshed_at ? <span className="muted"> · tự làm mới {ago(data.refreshed_at)}</span> : ""}
          {data.last_check_error ? <span className="muted"> · lần kiểm tra gần nhất lỗi mạng: {data.last_check_error}</span> : ""}
        </p>)}
      <p className="muted small">Máy chủ tự giữ cookie luôn mới: sau mỗi lần tải/phát và 6 giờ một lần đều ghi lại cookie YouTube vừa cấp.
        Cookie hỏng thì báo Telegram.</p>
      <p className="muted small">Cách lấy: mở cửa sổ ẩn danh, đăng nhập YouTube bằng tài khoản phụ/Premium, xuất cookies.txt (tiện ích “Get cookies.txt LOCALLY”),
        rồi đóng cửa sổ ẩn danh ngay (không đăng xuất). Khi YouTube báo “xác nhận không phải bot” hoặc cookie hết hạn thì tải lại file mới.</p>
      <div className="row gap">
        <label className="btn small primary">{busy ? "Đang lưu…" : data.present ? "Thay file cookies.txt" : "Tải lên cookies.txt"}
          <input type="file" accept=".txt,text/plain" hidden onChange={upload} disabled={busy} /></label>
        {data.present && <button className="btn small" onClick={check} disabled={data.checking}>Kiểm tra ngay</button>}
        {data.present && <button className="btn small" onClick={del}>Xoá cookie</button>}
      </div>
    </div>
  );
}

export function RequestsAdmin() {
  useTitle("Yêu cầu phim");
  const me = useUser();
  const [scope, setScope] = useState("member");
  const [st, setSt] = useState("");
  const { data, reload } = useApi(`/api/admin/requests?scope=${scope}&status=${st}`);
  const [tick, setTick] = useState(0);
  useInterval(reload, 15000);
  const set = async (g, status) => {
    try { await api(`/api/admin/requests/${g.ids[0]}`, { method: "PATCH", body: { status, ids: g.ids } }); reload(); }
    catch (e) { toast(e.message, "error"); }
  };
  const recloud = async () => {
    try { await api("/api/admin/requests/cloud", { method: "POST" }); toast("Đang quét lại 5 nguồn cloud ở nền (~2 phút)…"); }
    catch (e) { toast(e.message, "error"); }
  };
  if (!data) return <Spinner />;
  const c = data.cloud || {};
  const done = () => { reload(); setTick(tick + 1); };
  const cnt = data.counts || {};
  const sum = (sc) => ["pending", "hold", "approved", "available", "rejected"].reduce((a, k) => a + (cnt[`${sc}:${k}`] || 0), 0);
  const hold = async (g, h) => {
    const note = h ? prompt("Ghi chú (vì sao để xử lý sau)?", "") : null;
    if (h && note === null) return;
    try { await api("/api/admin/requests/hold", { method: "POST", body: { kind: g.kind, tmdb_id: g.tmdb_id, hold: h, note } }); reload(); }
    catch (e) { toast(e.message, "error"); }
  };
  const sc = scope === "backlog" ? "backlog" : "member";
  return (
    <div>
      <h1>Yêu cầu phim</h1>
      <p className="muted small">
        Yêu cầu mới được tự tìm trên 5 nguồn cloud (theo mã TMDB hoặc tên tiếng Anh/gốc/Việt + năm).
        {data.auto ? " Chỉ tự tải khi chắc chắn 100% (thư mục ghi đúng mã TMDB, hoặc trùng tên + năm và TMDB không có phim nào khác cùng tên/năm); còn lại chờ bạn chọn bản đúng hoặc bấm “Không đúng”. Mọi nguồn đều sai → chuyển “Xử lý sau”." : " Tự tải đang tắt (HGVM_CLOUD_AUTO=0) – chọn bản để tải."}
        {" "}Phim về thư viện thì yêu cầu tự chuyển “Đã có” và người yêu cầu được báo.
        <br />Chỉ mục cloud: {c.running ? "đang quét…" : c.updated ? `${c.count} thư mục phim, cập nhật ${ago(c.updated)}` : "chưa có"}
        {c.errors && c.errors.length ? <span className="warn"> · lỗi: {c.errors.join("; ")}</span> : ""}{" "}
        <button className="btn small" onClick={recloud} disabled={c.running}>Quét lại cloud</button>
      </p>
      <FetchQueue tick={tick} />
      <YtAdmin />
      {me && me.role === "admin" && <YtTrashList />}
      <YtPopular />
      {me && me.role === "admin" && <p className="muted small">Cookie tài khoản YouTube (Premium): <Link to="/admin/settings">Quản trị → Cài đặt</Link>.</p>}
      <div className="row gap wrap req-filters">
        <div className="tabs">
          <button className={scope === "member" ? "on" : ""} onClick={() => { setScope("member"); setSt(""); }}>Thành viên ({sum("member")})</button>
          <button className={scope === "backlog" ? "on" : ""} onClick={() => { setScope("backlog"); setSt("pending"); }}>Tồn đọng ({sum("backlog")})</button>
          <button className={scope === "novi" ? "on" : ""} onClick={() => setScope("novi")}>Thiếu tiếng Việt</button>
          <button className={scope === "cleanup" ? "on" : ""} onClick={() => setScope("cleanup")}>Dọn phim</button>
        </div>
        {scope !== "novi" && scope !== "cleanup" && <div className="tabs">{[["", "Tất cả"], ["pending", "Chờ"], ["hold", "Xử lý sau"], ["approved", "Đang tải"], ["available", "Đã có"], ["rejected", "Từ chối"]].map(([k, l]) =>
          <button key={k} className={st === k ? "on" : ""} onClick={() => setSt(k)}>{l}{k ? ` (${cnt[`${sc}:${k}`] || 0})` : ""}</button>)}</div>}
      </div>
      {scope === "novi" ? <NoVi /> : scope === "cleanup" ? <CleanupPanel /> : <>
      {scope === "backlog" && <p className="muted small">Yêu cầu tồn đọng (phim có trên cloud mà NAS chưa có) chỉ được tải khi không còn yêu cầu nào của thành viên:
        tối đa {data.backlog.active} phim cùng lúc, {data.backlog.gb_day} GB mỗi 24 giờ. Khớp chính xác → tự tải; không chắc chắn → chờ bạn chọn ở đây{data.items.length >= 300 ? " (hiện 300 mục đầu)" : ""}.</p>}
      {!data.items.length && <Empty>Không có yêu cầu nào.</Empty>}
      <div className="list">
        {data.items.map((g) => (
          <div className="list-item top" key={g.key}>
            {g.poster_url ? <img className="poster mini" src={g.poster_url} alt="" /> : <div className="poster mini ph" />}
            <div className="grow">
              <b>{g.title}</b> <span className="muted">({g.year || "?"}) · {g.kind === "tv" ? "Phim bộ" : "Phim lẻ"}
                {g.tmdb_id ? <> · <a href={`https://www.themoviedb.org/${g.kind}/${g.tmdb_id}`} target="_blank" rel="noreferrer">TMDB {g.tmdb_id}</a></> : ""}</span>
              <div className="muted small">{g.count > 1 ? `${g.count} người: ` : ""}{g.users.join(", ")} · {ago(g.last_at)}</div>
              {g.notes.length > 0 && <div className="muted small">{g.notes.join(" · ")}</div>}
              {g.hold ? <div className="warn small">⏸ Xử lý sau{g.hold_note ? `: ${g.hold_note}` : ""} – chỉ xem lại khi cloud có nguồn mới</div> : null}
              {g.job && (g.status !== "available" || ["queued", "copying", "importing", "error"].includes(g.job.status)) && <JobLine j={g.job} />}
              {g.status !== "available" && g.status !== "rejected" && !(g.job && ["queued", "copying", "importing"].includes(g.job.status)) &&
                <Sources key={g.resolved_at || 0} g={g} cats={data.categories} onDone={done} />}
            </div>
            {g.status === "available" && g.title_id
              ? <Link className="btn small" to={`/admin/title/${g.title_id}`}>Đã có – mở</Link>
              : <span className={"status " + g.status}>{REQ_LABEL[g.status] || g.status}</span>}
            <div className="row gap">{Object.keys(REQ).filter((s) => s !== g.status).map((s) => <button key={s} className="btn small" onClick={() => set(g, s)}>{REQ[s]}</button>)}
              {g.status === "pending" && g.tmdb_id ? <button className="btn small" onClick={() => hold(g, !g.hold)}>{g.hold ? "Đưa lại hàng chờ" : "Xử lý sau"}</button> : null}</div>
          </div>
        ))}
      </div>
      </>}
    </div>
  );
}

const CLEAN_STATE = { scheduled: ["Sắp dọn", "rejected"], waiting: ["Chờ xem xong", "pending"], rare: ["Hiếm – giữ", "available"], protected: ["Không dọn", "approved"] };
const HIST_STATE = { trashed: "Trong thùng rác", purged: "Đã xoá hẳn", restore: "Đang khôi phục…", restored: "Đã khôi phục" };

function CleanupPanel() {
  const { data, reload } = useApi("/api/admin/cleanup");
  const [busy, setBusy] = useState(false);
  const [filter, setFilter] = useState("");
  if (!data) return <Spinner />;
  const s = data.settings;
  const post = async (body, msg) => {
    setBusy(true);
    try { await api("/api/admin/cleanup", { method: "POST", body }); await reload(); if (msg) toast(msg); }
    catch (e) { toast(e.message, "error"); } finally { setBusy(false); }
  };
  const num = (k, label, min, max) => (
    <label className="inline">{label} <input type="number" min={min} max={max} defaultValue={s[k]} style={{ width: 70 }}
      onBlur={(e) => Number(e.target.value) !== s[k] && post({ settings: { [k]: Number(e.target.value) } }, "Đã lưu")} /></label>);
  const cnt = (k) => data.items.filter((i) => i.state === k).length;
  const items = data.items.filter((i) => !filter || i.state === filter);
  const gb = (b) => `${((b || 0) / 1e9).toFixed(1)} GB`;
  const day = (t) => t ? new Date(t * 1000).toLocaleDateString("vi-VN") : "";
  return (
    <div>
      <section className="card-box form">
        <h3>Dọn phim đã xem {s.enabled ? <span className="status available">Đang bật</span> : <span className="status rejected">Đang tắt</span>}
          {!data.runner && <span className="status rejected">Dịch vụ trên host chưa chạy</span>}</h3>
        <p className="muted small">Phần này cho phim <b>tải về theo yêu cầu của thành viên</b> (thư viện gốc dọn theo dung lượng ổ ở khung bên dưới).
          Chỉ dọn phim <b>có ở cloud chính TV1K/TV1K1</b> (tải lại được lâu dài; bản đang có tiếng Việt thì bản TV1K cũng phải có tiếng Việt).
          Phim chỉ có ở cloud thuê LTTA, tải từ AIOStreams hoặc không còn nguồn = <b>hiếm</b>, giữ vĩnh viễn.
          Phim nhiều nguồn: mọi người yêu cầu xem xong → giữ thêm N ngày từ lần xem cuối của bất kỳ ai; báo Telegram trước, tới hạn kiểm tra lại nguồn cloud rồi
          chuyển thư mục phim vào <code>.hgvm-trash</code> trên cùng ổ, sau vài ngày mới xoá hẳn (khôi phục được trong thời gian đó). Thành viên muốn xem lại thì bấm “Yêu cầu lại”.</p>
        <label className="chk"><input type="checkbox" checked={s.enabled} disabled={busy} onChange={(e) => post({ settings: { enabled: e.target.checked } })} /> Bật tự dọn</label>
        <div className="row gap wrap">
          {num("keep_days", "Giữ sau khi xem xong (ngày)", 1, 365)}
          {num("idle_days", "Không ai xem thì dọn sau (ngày)", 7, 3650)}
          {num("notice_days", "Báo trước (ngày)", 0, 30)}
          {num("trash_days", "Giữ trong thùng rác (ngày)", 1, 60)}
        </div>
        <div className="row gap"><span className="muted small">Đã giải phóng: {gb(data.freed)}</span>
          <button className="btn small" disabled={busy} onClick={() => post({ run: true }, "Đã tính lại")}>Tính lại ngay</button></div>
      </section>
      {data.lib && <LibCleanBox lib={data.lib} s={s} busy={busy} post={post} num={num} gb={gb} day={day} />}
      <h3>Phim thành viên yêu cầu</h3>
      <div className="tabs">{[["", `Tất cả (${data.items.length})`], ["scheduled", `Sắp dọn (${cnt("scheduled")})`], ["waiting", `Chờ xem xong (${cnt("waiting")})`],
        ["rare", `Hiếm – giữ (${cnt("rare")})`], ["protected", `Không dọn (${cnt("protected")})`]].map(([k, l]) =>
        <button key={k} className={filter === k ? "on" : ""} onClick={() => setFilter(k)}>{l}</button>)}</div>
      {!items.length && <Empty>Không có phim nào.</Empty>}
      <div className="list">
        {items.map((i) => {
          const [lab, cls] = CLEAN_STATE[i.state] || [i.state, ""];
          const c = i.cleanup;
          return (
            <div className="list-item top" key={`${i.kind}:${i.tmdb_id}`}>
              <div className="grow">
                <b>{i.title}</b> <span className="muted">({i.year || "?"}) · {i.kind === "tv" ? "Phim bộ" : "Phim lẻ"} · {gb(i.size)}</span>
                <div className="muted small">{i.why}</div>
                {i.requesters ? <div className="muted small">Người yêu cầu đã xem xong: {i.finished}/{i.requesters}{i.last_watch ? ` · xem lần cuối ${ago(i.last_watch)}` : ""}</div> : null}
                {i.state === "scheduled" && <div className="warn small">Dự kiến dọn: {day(c ? c.due_at : i.due_at)}{c && c.state === "queued" ? " – đang chờ dịch vụ trên host" : ""}</div>}
                {c && c.state === "error" && <div className="warn small">Lỗi: {c.error}</div>}
              </div>
              <span className={"status " + cls}>{lab}</span>
              <div className="row gap">
                {i.title_id && <Link className="btn small" to={`/admin/title/${i.title_id}`}>Mở</Link>}
                {i.state !== "protected" || i.why === "Quản trị chọn giữ lại"
                  ? (i.why === "Quản trị chọn giữ lại"
                    ? <button className="btn small" disabled={busy} onClick={() => post({ keep: i.title_id, value: false })}>Bỏ giữ</button>
                    : <button className="btn small" disabled={busy} onClick={() => post({ keep: i.title_id, value: true }, "Sẽ giữ phim này")}>Giữ lại</button>)
                  : null}
              </div>
            </div>);
        })}
      </div>
      {data.history.length > 0 && <>
        <h3>Đã dọn</h3>
        <div className="list">
          {data.history.map((h) => (
            <div className="list-item" key={h.id}>
              <div className="grow"><b>{h.title}</b> <span className="muted">· {gb(h.size)} · {ago(h.updated_at)}</span>
                {h.error && <div className="warn small">Lỗi: {h.error}</div>}</div>
              <span className="status">{HIST_STATE[h.state] || h.state}</span>
              {h.state === "trashed" && <button className="btn small" disabled={busy} onClick={() => confirm(`Khôi phục "${h.title}" về thư viện?`) && post({ restore: h.id }, "Đang khôi phục…")}>Khôi phục</button>}
            </div>))}
        </div></>}
    </div>
  );
}

const LIB_STATE = {
  proposed: ["Chờ duyệt", "pending"], approved: ["Đã duyệt", "approved"], moving: ["Đang chuyển", "approved"],
  switching: ["Đổi đường dẫn", "approved"], deleting_src: ["Xoá bản cũ", "approved"], moved: ["Đã chuyển", "available"],
  held: ["Giữ chờ", "pending"], purging: ["Đang xoá hẳn", "rejected"], purged: ["Đã xoá hẳn", "rejected"],
  kept: ["Giữ lại", "available"], rejected: ["Từ chối", ""], cancelled: ["Đã huỷ", ""], error: ["Lỗi", "rejected"],
};

function LibCleanBox({ lib, s, busy, post, num, gb, day }) {
  const tb = (b) => `${((b || 0) / 1e12).toFixed(1)} TB`;
  const pend = lib.batches.filter((b) => b.state === "proposed");
  return (
    <section className="card-box form">
      <h3>Giữ Xpen dưới ngưỡng {s.lib_enabled ? <span className="status available">Đang bật</span> : <span className="status rejected">Đang tắt</span>}
        {lib.running && <span className="status">Đang kiểm tra…</span>}</h3>
      <p className="muted small">Ổ dùng quá <b>{s.hi_pct}%</b> → lập đề xuất để còn <b>{s.lo_pct}%</b>, <b>chọn ít phim nhất</b>:
        (1) <b>chuyển</b> phim sang Xpen kia nếu ổ đó sau khi nhận vẫn ≤ <b>{s.move_max_pct}%</b> (không xoá gì; phim đã chuyển được ghi chú để <b>dọn đầu tiên</b> khi ổ nhận tới ngưỡng – chỉ cần có bản tải được trên TV1K);
        (2) còn thiếu mới <b>dọn</b> phim có bản tương đương trên TV1K/TV1K1 (đọc thử từng file tải được, giữ tiếng Việt), không ai xem ≥ {s.lib_idle_days} ngày, không phải phim bộ đang phát sóng.
        Mọi đề xuất gửi Telegram, <b>chỉ làm khi được duyệt</b>. Phim bị dọn được chuyển sang Xpen kia (hoặc để tại chỗ nếu ổ kia hết chỗ), <b>vẫn xem được</b>,
        giữ chờ <b>{s.hold_days} ngày</b>: có người xem → giữ lại; không ai xem → kiểm tra lại TV1K rồi mới xoá hẳn. Phim đã xoá vẫn hiện ở Khám phá để Yêu cầu tải lại.</p>
      <label className="chk"><input type="checkbox" checked={s.lib_enabled} disabled={busy} onChange={(e) => post({ settings: { lib_enabled: e.target.checked } })} /> Bật</label>
      <label className="chk"><input type="checkbox" checked={s.move_wait_ltta} disabled={busy} onChange={(e) => post({ settings: { move_wait_ltta: e.target.checked } })} /> Hoãn chuyển ổ khi còn phim chờ tải từ LTTA
        (để dành chỗ cho phim tải về) – hiện còn <b>{lib.ltta_waiting}</b> phim{s.move_wait_ltta && lib.ltta_waiting ? " → đang hoãn, không dọn thay" : ""}</label>
      <div className="row gap wrap">
        {num("hi_pct", "Ngưỡng dọn (%)", 50, 98)}
        {num("lo_pct", "Dọn tới (%)", 40, 95)}
        {num("move_max_pct", "Ổ nhận tối đa (%)", 30, 95)}
        {num("lib_idle_days", "Không ai xem (ngày)", 30, 3650)}
        {num("hold_days", "Giữ chờ trước khi xoá hẳn (ngày)", 1, 365)}
        {num("lib_batch", "Tối đa phim mỗi đề xuất", 1, 500)}
      </div>
      <div className="list">
        {lib.disks.map((d) => (
          <div className="list-item top" key={d.root}>
            <div className="grow">
              <b>{d.root}</b> {d.ok ? <span className={d.over ? "warn" : "muted"}>· {d.pct}% ({tb(d.used)} / {tb(d.total)}){d.after !== d.pct ? ` · sau các việc đã lên lịch: ${d.after}%` : ""}</span>
                : <span className="warn">· không đọc được ổ – không làm gì</span>}
              {d.ok && <div className="muted small">Nhận thêm được (tới {s.move_max_pct}%): {tb(d.room)} · có bản trên TV1K: {d.pool} phim ({tb(d.pool_size)})
                · đủ {s.lib_idle_days} ngày không xem: {d.idle} · phim chuyển tới (dọn trước): {d.moved_in} ({tb(d.moved_in_size)}){d.need > 0 ? ` · cần giảm thêm ~${tb(d.need)}` : ""}</div>}
            </div>
            {d.ok && <span className={"status " + (d.over ? "rejected" : "available")}>{d.over ? "Quá ngưỡng" : "Ổn"}</span>}
          </div>))}
      </div>
      <p className="muted small">Lịch sử xem có từ {day(lib.history_since)} → phim “không ai xem {s.lib_idle_days} ngày” sớm nhất từ {day(lib.first_due)}.
        {lib.at ? ` Lần kiểm tra cuối: ${ago(lib.at)}.` : ""} {lib.message || ""}</p>
      {pend.map((b) => {
        const rows = lib.items.filter((i) => i.batch === b.id && i.state === "proposed");
        return (
          <div className="card-box" key={b.id}>
            <h4>Đề xuất #{b.id} – chờ duyệt ({ago(b.created_at)})</h4>
            <pre className="small" style={{ whiteSpace: "pre-wrap" }}>{b.text}</pre>
            <div className="row gap">
              <button className="btn primary" disabled={busy} onClick={() => confirm(`Duyệt ${rows.length} việc của đề xuất #${b.id}?`) && post({ decide: b.id, ok: true }, "Đã duyệt")}>Duyệt tất cả</button>
              <button className="btn" disabled={busy} onClick={() => post({ decide: b.id, ok: false }, "Đã từ chối")}>Từ chối</button>
            </div>
          </div>);
      })}
      {lib.items.length > 0 && <div className="list">
        {lib.items.map((i) => {
          const [lab, cls] = LIB_STATE[i.state] || [i.state, ""];
          return (
            <div className="list-item top" key={i.id}>
              <div className="grow"><b>{i.title}</b> <span className="muted">· {i.action === "move" ? `chuyển ${i.src_root} → ${i.dest_root}` : `dọn · đang ở ${i.root_key}`} · {gb(i.size)}</span>
                <div className="muted small">{i.reason}</div>
                {i.state === "held" && <div className="warn small">Giữ chờ tới {day(i.hold_until)} – không ai xem thì xoá hẳn</div>}
                {i.error && <div className="warn small">Lỗi: {i.error}</div>}</div>
              <span className={"status " + cls}>{lab}</span>
              {["proposed", "held"].includes(i.state) && <button className="btn small" disabled={busy} onClick={() => post({ keep: i.title_id, value: true }, "Sẽ giữ phim này")}>Giữ lại</button>}
            </div>);
        })}
      </div>}
    </section>
  );
}

function NoVi() {
  const [confirmed, setConfirmed] = useState(false);
  const { data, reload } = useApi(`/api/admin/novi?confirmed=${confirmed ? 1 : 0}`);
  const [open, setOpen] = useState(null);
  const keep = async (it, okv) => {
    const note = okv ? prompt("Ghi chú (vd. phim không lời, phim Việt, chấp nhận phụ đề Anh…)", "") : null;
    if (okv && note === null) return;
    try { await api(`/api/admin/novi/${it.title_id}`, { method: "POST", body: { ok: okv, note } }); reload(); }
    catch (e) { toast(e.message, "error"); }
  };
  if (!data) return <Spinner />;
  return (
    <div>
      <p className="muted small">Phim trong thư viện không có thuyết minh lẫn phụ đề Việt (đã đọc thật âm thanh, phụ đề nhúng và nội dung phụ đề rời).
        Phim Việt được bỏ qua. Xử lý: tìm bản có tiếng Việt trên cloud để tải thay, hoặc “Giữ nguyên” nếu chấp nhận.
        {data.unchecked ? ` Đang kiểm tra: còn ${data.unchecked} file chưa kiểm tra – danh sách sẽ đủ dần.` : ""}</p>
      {data.upgrade && <p className="small"><b>Tự hoàn thiện:</b> {data.upgrade.novi} phim lẻ KHÔNG có tiếng Việt (ưu tiên, đã dò {data.upgrade.novi_checked}) –
        có bản thuyết minh hoặc phụ đề Việt chắc chắn đúng phim trên cloud thì tự tải thay; chưa có thì ghi chú bên dưới và dò lại mỗi 14 ngày.
        <br />Ưu tiên thuyết minh &gt; phụ đề Việt: <b>{data.upgrade.sub_only}</b> phim lẻ chỉ có phụ đề Việt,
        đã dò cloud {data.upgrade.checked} phim (dò lại mỗi 14 ngày). Có bản thuyết minh chắc chắn đúng phim (khớp mã/tên + năm, thời lượng khớp)
        → tự tải thay: đang tải {data.upgrade.active}, đã nâng cấp {data.upgrade.done}. Chạy khi không có yêu cầu của thành viên, trước hàng tồn đọng.
        <br /><b>Nâng chất lượng:</b> {data.upgrade.lowres} phim lẻ dưới 720p (đã dò {data.upgrade.lowres_checked}) – có bản ≥ 720p chắc chắn đúng phim,
        tiếng Việt không kém bản đang có → tự tải thay (bản cũ bị thay sau khi bản mới vào thư viện): đang tải {data.upgrade.lowres_active}, đã thay {data.upgrade.lowres_done}.</p>}
      <div className="tabs">
        <button className={!confirmed ? "on" : ""} onClick={() => setConfirmed(false)}>Cần xác nhận{!confirmed ? ` (${data.items.length})` : ""}</button>
        <button className={confirmed ? "on" : ""} onClick={() => setConfirmed(true)}>Đã xác nhận giữ{confirmed ? ` (${data.items.length})` : ""}</button>
      </div>
      {!data.items.length && <Empty>{confirmed ? "Chưa có phim nào được xác nhận giữ." : "Không có phim nào thiếu tiếng Việt."}</Empty>}
      <div className="list">
        {data.items.map((it) => (
          <div className="list-item top" key={it.title_id}>
            {it.poster_url ? <img className="poster mini" src={it.poster_url} alt="" /> : <div className="poster mini ph" />}
            <div className="grow">
              <Link to={`/admin/title/${it.title_id}`}><b>{it.title}</b></Link> <span className="muted">({it.year || "?"}) · {it.kind === "tv" ? "Phim bộ" : "Phim lẻ"}
                {it.tmdb_id ? <> · <a href={`https://www.themoviedb.org/${it.kind}/${it.tmdb_id}`} target="_blank" rel="noreferrer">TMDB {it.tmdb_id}</a></> : ""}</span>
              <div className="err small">{it.kind === "tv" ? `${it.files - it.files_vi}/${it.files} tập không có thuyết minh/phụ đề Việt` : "Không có thuyết minh lẫn phụ đề Việt"}</div>
              <div className="muted small path">{it.dir}</div>
              {it.note && <div className="muted small">Ghi chú: {it.note}</div>}
              {it.kind === "movie" && <div className="small">☁ {it.cloud_checked ? `Dò cloud ${ago(it.cloud_checked)}: ${it.cloud_note}` : "Chưa dò cloud – sẽ tự dò (ưu tiên trước phim chỉ có phụ đề Việt)"}</div>}
              {open === it.title_id && it.tmdb_id && <Sources g={{ kind: it.kind, tmdb_id: it.tmdb_id, title: it.title, candidates: null }} cats={data.categories} onDone={reload} replace />}
            </div>
            <div className="row gap">
              {!confirmed && it.tmdb_id ? <button className="btn small" onClick={() => setOpen(open === it.title_id ? null : it.title_id)}>Tìm bản có tiếng Việt</button> : null}
              {confirmed ? <button className="btn small" onClick={() => keep(it, false)}>Bỏ xác nhận</button>
                : <button className="btn small" onClick={() => keep(it, true)}>Giữ nguyên</button>}
            </div>
          </div>
        ))}
      </div>
    </div>
  );
}

export function Categories() {
  useTitle("Danh mục");
  const { data, reload } = useApi("/api/admin/categories");
  const [edit, setEdit] = useState(null);
  if (!data) return <Spinner />;
  const save = async () => {
    try { await api("/api/admin/categories", { method: "POST", body: { ...edit, folders: (edit.foldersText || "").split(",").map((s) => s.trim()).filter(Boolean) } });
      toast("Đã lưu – chạy “Quét đầy đủ” để áp dụng cho phim đã có"); setEdit(null); reload(); } catch (e) { toast(e.message, "error"); }
  };
  return (
    <div>
      <h1>Danh mục</h1>
      <p className="muted">Mỗi danh mục gom các thư mục cấp 1 trong Movies / TV_Shows. Thư mục chưa gán sẽ vào “Phim lẻ tổng hợp” hoặc “Phim bộ khác”.</p>
      {data.unmapped.length > 0 && <div className="warn">Thư mục chưa gán: {data.unmapped.join(", ")}</div>}
      <table className="tbl">
        <thead><tr><th>Tên</th><th>Loại</th><th>Thư mục</th><th>Thứ tự</th><th>Trẻ em</th><th>Số phim</th><th /></tr></thead>
        <tbody>{data.categories.map((c) => (
          <tr key={c.id}><td><b>{c.name}</b></td><td>{c.kind === "tv" ? "Phim bộ" : "Phim lẻ"}</td><td className="small">{c.folders.join(", ")}</td><td>{c.sort}</td>
            <td>{c.kid_safe ? "✓" : ""}</td><td>{c.n}</td><td><button className="btn small" onClick={() => setEdit({ ...c, foldersText: c.folders.join(", ") })}>Sửa</button></td></tr>))}</tbody>
      </table>
      <button className="btn" onClick={() => setEdit({ name: "", kind: "movie", foldersText: "", sort: 100, kid_safe: 0 })}>+ Thêm danh mục</button>
      {edit && (
        <Modal onClose={() => setEdit(null)}>
          <h2>{edit.id ? "Sửa danh mục" : "Thêm danh mục"}</h2>
          <div className="form">
            <label>Tên hiển thị<input value={edit.name} onChange={(e) => setEdit({ ...edit, name: e.target.value })} /></label>
            {!edit.id && <label>Loại<select value={edit.kind} onChange={(e) => setEdit({ ...edit, kind: e.target.value })}><option value="movie">Phim lẻ</option><option value="tv">Phim bộ</option></select></label>}
            <label>Thư mục trên NAS (cách nhau dấu phẩy)<input value={edit.foldersText} onChange={(e) => setEdit({ ...edit, foldersText: e.target.value })} placeholder="Korea, Korea_02" /></label>
            <label>Thứ tự hiển thị<input type="number" value={edit.sort} onChange={(e) => setEdit({ ...edit, sort: e.target.value })} /></label>
            <label className="chk"><input type="checkbox" checked={!!edit.kid_safe} onChange={(e) => setEdit({ ...edit, kid_safe: e.target.checked })} /> An toàn cho tài khoản trẻ em</label>
            <button className="btn primary" onClick={save}>Lưu</button>
          </div>
        </Modal>
      )}
    </div>
  );
}

function BackupBox() {
  const { data, reload } = useApi("/api/admin/backups");
  const [busy, setBusy] = useState(false);
  const [restore, setRestore] = useState(null);
  const [confirm, setConfirm] = useState("");
  if (!data) return <section className="card-box"><h3>Sao lưu database</h3><Spinner /></section>;
  const make = async () => {
    setBusy(true);
    try { const b = await api("/api/admin/backups", { method: "POST" }); toast(`Đã sao lưu ${b.name} (${fmtBytes(b.size)})`); reload(); }
    catch (e) { toast(e.message, "error"); }
    setBusy(false);
  };
  const doRestore = async () => {
    setBusy(true);
    try {
      await api("/api/admin/backups/restore", { method: "POST", body: { name: restore.name, confirm } });
      toast("Đã khôi phục. Trang sẽ tải lại."); setTimeout(() => location.reload(), 1500);
    } catch (e) { toast(e.message, "error"); }
    setBusy(false);
  };
  const last = data.items[0];
  return (
    <section className="card-box">
      <h3>Sao lưu database {last ? <span className="status available">Gần nhất {ago(last.created_at)}</span> : <span className="status rejected">Chưa có bản nào</span>}</h3>
      <p className="muted small">Tự sao lưu mỗi ngày lúc {data.hour} giờ sáng, giữ {data.keep} bản tự động gần nhất (bản thủ công và bản “trước khôi phục” giữ 30 ngày) trong <code>{data.dir}</code>.
        Gồm tài khoản, lịch sử xem, danh sách, yêu cầu phim, thông tin phim. Không gồm file phim trên NAS. Nên tải một bản về máy khác thỉnh thoảng.</p>
      {data.last_error && <p className="warn">Lần sao lưu gần nhất lỗi: {data.last_error}</p>}
      <button className="btn primary" disabled={busy || data.running} onClick={make}>{busy || data.running ? "Đang sao lưu…" : "Sao lưu ngay"}</button>
      <table className="tbl small">
        <thead><tr><th>Thời gian</th><th>Loại</th><th>Dung lượng</th><th /></tr></thead>
        <tbody>{data.items.map((b) => (
          <tr key={b.name}><td>{fmtDate(b.created_at)} <span className="muted">{fmtClock(b.created_at)}</span></td>
            <td>{{ auto: "Tự động", "thu-cong": "Thủ công", "truoc-khoi-phuc": "Trước khi khôi phục" }[b.label] || b.label}</td>
            <td>{fmtBytes(b.size)}</td>
            <td className="row gap"><a className="btn small" href={`/api/admin/backups/${encodeURIComponent(b.name)}`} download>Tải về</a>
              <button className="btn small danger" onClick={() => { setRestore(b); setConfirm(""); }}>Khôi phục</button></td></tr>))}
        </tbody>
      </table>
      {restore && (
        <Modal onClose={() => setRestore(null)}>
          <h2>Khôi phục bản {fmtDate(restore.created_at)} {fmtClock(restore.created_at)}?</h2>
          <p>Toàn bộ dữ liệu sẽ quay về thời điểm đó: lịch sử xem, danh sách, yêu cầu phim, tài khoản tạo sau thời điểm này sẽ mất.
            Hệ thống tự sao lưu bản hiện tại (“Trước khi khôi phục”) trước, nên vẫn quay lại được.</p>
          <p className="muted small">Phim trên NAS không bị ảnh hưởng. Người đang xem có thể phải đăng nhập lại.</p>
          <label>Gõ <b>KHOI PHUC</b> để xác nhận<input value={confirm} onChange={(e) => setConfirm(e.target.value)} autoFocus /></label>
          <div className="row gap"><button className="btn danger" disabled={busy || confirm !== "KHOI PHUC"} onClick={doRestore}>{busy ? "Đang khôi phục…" : "Khôi phục"}</button>
            <button className="btn" onClick={() => setRestore(null)}>Huỷ</button></div>
        </Modal>
      )}
    </section>
  );
}

function TelegramBox() {
  const { data, reload } = useApi("/api/admin/telegram");
  const [tok, setTok] = useState("");
  const [chat, setChat] = useState(null);
  const [chats, setChats] = useState(null);
  const [busy, setBusy] = useState(false);
  if (!data) return <section className="card-box"><h3>Thông báo Telegram</h3><Spinner /></section>;
  const chatV = chat ?? data.chat;
  const save = async (extra = {}) => {
    setBusy(true);
    try { await api("/api/admin/telegram", { method: "POST", body: { ...(tok ? { token: tok } : {}), chat: chatV, ...extra } }); setTok(""); setChat(null); await reload(); toast("Đã lưu"); return true; }
    catch (e) { toast(e.message, "error"); return false; } finally { setBusy(false); }
  };
  const test = async () => {
    if (!(await save())) return;
    try { await api("/api/admin/telegram/test", { method: "POST" }); toast("Đã gửi tin thử – kiểm tra Telegram"); } catch (e) { toast(e.message, "error"); }
  };
  const find = async () => {
    if (tok && !(await save())) return;
    try { const r = await api("/api/admin/telegram/chats"); setChats(r.chats); if (!r.chats.length) toast("Chưa thấy tin nào. Mở Telegram, nhắn /start cho bot rồi bấm lại.", "error"); }
    catch (e) { toast(e.message, "error"); }
  };
  const toggle = async (k, on) => {
    const ev = Object.fromEntries(data.events.map((e) => [e.key, e.key === k ? on : e.on]));
    try { await api("/api/admin/telegram", { method: "POST", body: { events: ev } }); reload(); } catch (e) { toast(e.message, "error"); }
  };
  return (
    <section className="card-box form">
      <h3>Thông báo Telegram {data.configured ? <span className="status available">Đã kết nối</span> : <span className="status rejected">Chưa kết nối</span>}</h3>
      <p className="muted small">Cách lấy: trong Telegram nhắn <b>@BotFather</b> → <code>/newbot</code> → đặt tên → nhận token. Mở bot vừa tạo, bấm <b>Start</b>, rồi bấm “Tìm chat ID” bên dưới.
        Muốn gửi vào nhóm gia đình: thêm bot vào nhóm, nhắn một tin trong nhóm rồi “Tìm chat ID”.{data.from_env ? " Token hiện lấy từ file .env." : ""}</p>
      <label>Token bot {data.has_token && <span className="muted small">(đã có – để trống nếu không đổi)</span>}
        <input type="password" value={tok} onChange={(e) => setTok(e.target.value.trim())} placeholder="123456789:AA…" autoComplete="off" /></label>
      <label>Chat ID<div className="row gap"><input value={chatV} onChange={(e) => setChat(e.target.value.trim())} placeholder="vd. 123456789 hoặc -100… (nhóm)" />
        <button className="btn small" disabled={busy || !(tok || data.has_token)} onClick={find}>Tìm chat ID</button></div></label>
      {chats && chats.length > 0 && <div className="row gap wrap">{chats.map((c) => <button key={c.id} className="btn small" onClick={() => { setChat(c.id); setChats(null); }}>{c.name} · {c.type === "private" ? "cá nhân" : "nhóm"} ({c.id})</button>)}</div>}
      <div className="row gap"><button className="btn primary" disabled={busy} onClick={() => save()}>Lưu</button>
        <button className="btn" disabled={busy || !(tok || data.has_token) || !chatV} onClick={test}>Lưu & gửi thử</button>
        {data.has_token && !data.from_env && <button className="btn small danger" onClick={() => confirm("Ngắt kết nối Telegram?") && save({ clear: true, chat: "" })}>Ngắt kết nối</button>}</div>
      <h4>Báo khi</h4>
      {data.events.map((e) => <label key={e.key} className="chk"><input type="checkbox" checked={e.on} onChange={(x) => toggle(e.key, x.target.checked)} /> {e.label}</label>)}
    </section>
  );
}

// AIOStreams: URL cài đặt …/manifest.json (bí mật – chỉ lưu ở máy chủ, trang chỉ hiện host)
function AioBox() {
  const { data, reload } = useApi("/api/admin/aio");
  const [url, setUrl] = useState("");
  const [busy, setBusy] = useState(false);
  const [test, setTest] = useState(null);
  if (!data) return <section className="card-box"><h3>AIOStreams</h3><Spinner /></section>;
  const save = async (body) => {
    setBusy(true);
    try { await api("/api/admin/aio", { method: "POST", body }); setUrl(""); await reload(); toast("Đã lưu"); return true; }
    catch (e) { toast(e.message, "error"); return false; } finally { setBusy(false); }
  };
  const check = async () => {
    setBusy(true); setTest(null);
    try { setTest(await api("/api/admin/aio/test", { method: "POST", body: url ? { url } : {} })); }
    catch (e) { setTest({ ok: false, error: e.message }); } finally { setBusy(false); }
  };
  const m = test && test.ok && test.manifest;
  return (
    <section className="card-box form">
      <h3>AIOStreams {data.enabled ? <span className="status available">Đang bật</span> : <span className="status rejected">{data.configured ? "Đang tắt" : "Chưa cấu hình"}</span>}</h3>
      <p className="muted small">Nguồn tải bổ sung từ AIOStreams (giao thức Stremio addon, vd. debrid TorBox) cho phim 5 nguồn cloud không có.
        Dán URL cài đặt kết thúc bằng <code>/manifest.json</code> (nút “Copy URL” trong trang cấu hình AIOStreams). URL chứa cấu hình + khoá dịch vụ nên chỉ được lưu ở máy chủ;
        máy chủ chỉ gọi đúng host của URL này.{data.from_env ? " URL hiện lấy từ biến môi trường HGVM_AIO_MANIFEST." : ""}</p>
      <label>URL manifest {data.configured && <span className="muted small">(đang dùng {data.url_masked} – để trống nếu không đổi)</span>}
        <input type="password" value={url} onChange={(e) => setUrl(e.target.value.trim())} placeholder="https://aiostreams.example.com/stremio/…/manifest.json" autoComplete="off" /></label>
      <label className="chk"><input type="checkbox" checked={data.enabled} disabled={!data.configured && !url} onChange={(e) => save({ enabled: e.target.checked })} /> Bật AIOStreams (tìm nguồn tải cho phim chưa có)</label>
      <label className="chk"><input type="checkbox" checked={data.auto} disabled={!data.enabled} onChange={(e) => save({ auto: e.target.checked })} /> Tự tải bản tốt nhất cho yêu cầu của thành viên khi 5 nguồn cloud không có</label>
      <p className="muted small">Theo nguyên tắc của web, nguồn AIOStreams <b>chỉ dùng để tải về thư viện</b> (Download-new → nhập phim → quét) rồi mới hiện trên web;
        không phát trực tiếp. Thành viên thấy nút “Tìm nguồn khác” ở trang phim chưa có (mục Khám phá) khi cloud không có nguồn – tối đa 3 phim đang tải mỗi người.
        Thứ tự chọn: thuyết minh → Vietsub (trong file, dính sẵn, hoặc phụ đề Việt rời từ addon – bản trong file được ưu tiên hơn); cùng loại thì bản hợp hệ thống hơn
        (H.264 8-bit chép thẳng, SDR, 1080p, dung lượng vừa). Bỏ ISO/3D/Dolby Vision thuần/bản quá nặng/chưa sẵn sàng trên debrid.
        Tự tải chỉ khi có bản tiếng Việt ≥ 720p.
        Thời gian chờ AIOStreams: {data.timeout} giây (HGVM_AIO_TIMEOUT).</p>
      <div className="row gap"><button className="btn primary" disabled={busy || !url} onClick={() => save({ url, enabled: true })}>Lưu</button>
        <button className="btn" disabled={busy || !(url || data.configured)} onClick={check}>Kiểm tra kết nối</button>
        {data.configured && !data.from_env && <button className="btn small danger" onClick={() => confirm("Xoá cấu hình AIOStreams?") && save({ clear: true, enabled: false })}>Xoá</button>}</div>
      {test && !test.ok && <div className="notice">❌ {test.error}</div>}
      {m && (
        <div className="notice">
          <div>✅ {m.name} {m.version && <span className="muted">v{m.version}</span>} · {test.ms} ms</div>
          <div className="small">Loại: {(m.types || []).join(", ") || "—"}</div>
          {m.resources.map((r) => <div key={r.name} className="small">• {r.name}: {(r.types || []).join(", ") || "mọi loại"} · mã {r.idPrefixes ? r.idPrefixes.join(", ") : "mọi mã"}</div>)}
          {m.catalogs.length > 0 && <div className="small muted">{m.catalogs.length} catalog (chưa dùng – thư viện vẫn là nguồn duyệt phim chính)</div>}
          {test.warnings.map((w, i) => <div key={i} className="small" style={{ color: "#ffb74d" }}>⚠ {w}</div>)}
        </div>
      )}
    </section>
  );
}

// Phụ đề Việt do người dịch: tìm trên SubDL / OpenSubtitles, tự căn thời gian (app/subfind.py)
function SubfindBox() {
  const { data, reload } = useApi("/api/admin/subfind");
  const [f, setF] = useState({ subdl_key: "", os_key: "", os_user: "", os_pass: "" });
  const [busy, setBusy] = useState(false);
  useEffect(() => { const t = setInterval(reload, 20000); return () => clearInterval(t); }, []);
  if (!data) return <section className="card-box"><h3>Phụ đề Việt cộng đồng</h3><Spinner /></section>;
  const save = async (body) => {
    setBusy(true);
    try { await api("/api/admin/subfind", { method: "POST", body }); await reload(); toast("Đã lưu"); setF({ subdl_key: "", os_key: "", os_user: "", os_pass: "" }); }
    catch (e) { toast(e.message, "error"); } finally { setBusy(false); }
  };
  const item = async (fid, action) => { try { await api(`/api/admin/subfind/item/${fid}`, { method: "POST", body: { action } }); reload(); toast("Đã đưa vào hàng chờ"); } catch (e) { toast(e.message, "error"); } };
  const c = data.counts || {};
  const has = data.subdl_key || data.os_key;
  const ep = (r) => r.season != null && r.episode != null ? ` · S${String(r.season).padStart(2, "0")}E${String(r.episode).padStart(2, "0")}` : "";
  const prov = { subdl: "SubDL", os: "OpenSubtitles" };
  const stName = { done: "Đã có", dup: "Phim có phụ đề Việt sẵn", notfound: "Chưa có", wait_ref: "Chờ dò tiếng", error: "Lỗi", queued: "Chờ tìm" };
  const changed = Object.fromEntries(Object.entries(f).filter(([, v]) => v.trim()));
  return (
    <section className="card-box form">
      <h3>Phụ đề Việt cộng đồng {has && data.enabled ? <span className="status available">Đang bật</span> : <span className="status rejected">{has ? "Đang tắt" : "Chưa có khoá"}</span>}</h3>
      <p className="muted small">Tìm phụ đề Việt <b>do người dịch</b> trên SubDL và OpenSubtitles cho phim chưa có tiếng Việt hoặc mới chỉ có bản dịch máy,
        tự căn thời gian cho khớp phim (bản lệch/sai phim tự bỏ). Hiện trong web/app với tên “Tiếng Việt · cộng đồng” (thay bản dịch máy). Lưu ở máy chủ, không ghi NAS.
        Gửi ra ngoài: mã phim TMDB/IMDb, mùa/tập và dấu vân tay file (OpenSubtitles) – không gửi tên file hay thông tin người dùng.<br />
        Khoá: <b>subdl.com</b> → đăng ký → Panel/API key; <b>opensubtitles.com</b> → đăng ký → Consumers (API) → tạo khoá; tên đăng nhập + mật khẩu OpenSubtitles để có 20 lượt tải/ngày.</p>
      <div className="grid2">
        <label>Khoá SubDL {data.subdl_key && <code>{data.subdl_key}</code>}<input value={f.subdl_key} onChange={(e) => setF({ ...f, subdl_key: e.target.value })} placeholder={data.subdl_key ? "đã có – nhập để thay" : ""} autoComplete="off" spellCheck={false} /></label>
        <label>Khoá API OpenSubtitles {data.os_key && <code>{data.os_key}</code>}<input value={f.os_key} onChange={(e) => setF({ ...f, os_key: e.target.value })} placeholder={data.os_key ? "đã có – nhập để thay" : ""} autoComplete="off" spellCheck={false} /></label>
        <label>Tên đăng nhập OpenSubtitles<input value={f.os_user} onChange={(e) => setF({ ...f, os_user: e.target.value })} placeholder={data.os_user || ""} autoComplete="off" /></label>
        <label>Mật khẩu OpenSubtitles<input type="password" value={f.os_pass} onChange={(e) => setF({ ...f, os_pass: e.target.value })} placeholder={data.os_pass ? "đã có – nhập để thay" : ""} autoComplete="new-password" /></label>
      </div>
      <div className="row gap"><button className="btn primary" disabled={busy || !Object.keys(changed).length} onClick={() => save(changed)}>Lưu</button>
        <label className="chk"><input type="checkbox" checked={data.enabled} onChange={(e) => save({ enabled: e.target.checked })} /> Bật tự tìm</label></div>
      {has && <div className="notice">
        {data.running ? "▶ Đang tìm" : c.queued ? "⏳ Còn phim chờ tìm" : "✅ Đã tìm hết lượt này"}
        {" · "}Đã có: <b>{c.done || 0}</b> · chưa có trên mạng: {c.notfound || 0} · chờ dò tiếng: {c.wait_ref || 0} · chờ tìm: {c.queued || 0}{c.error ? ` · lỗi: ${c.error}` : ""}
        {Object.entries(data.pause).map(([k, v]) => <div key={k} className="muted small">{prov[k] || k} hết lượt/tạm nghỉ tới {fmtClock(v)} – tự dùng lại.</div>)}
      </div>}
      {data.recent.length > 0 && <details><summary className="small">Gần đây ({data.recent.length})</summary>
        <table className="tbl small"><thead><tr><th>Phim</th><th>Kết quả</th><th /></tr></thead><tbody>
          {data.recent.map((r) => <tr key={r.file_id}><td>{r.title}{ep(r)}</td>
            <td>{stName[r.state] || r.state}{r.state === "done" && <> · {prov[r.provider] || r.provider} · khớp {Math.round((r.score || 0) * 100)}%<div className="muted small">{r.release}</div></>}
              {r.state !== "done" && r.error && <div className="muted small">{r.error}</div>}</td>
            <td className="row gap">{r.state === "done" ? <button className="btn small danger" onClick={() => confirm("Bỏ bản phụ đề này và tìm bản khác?") && item(r.file_id, "reject")}>Bản này sai</button>
              : <button className="btn small" onClick={() => item(r.file_id, "retry")}>Tìm lại</button>}</td></tr>)}
        </tbody></table></details>}
    </section>
  );
}

// Phụ đề Việt dịch máy bằng Gemini: nhiều khoá, xoay vòng, hết lượt thì tạm dừng rồi tự dịch tiếp
function SubtrBox() {
  const { data, reload } = useApi("/api/admin/subtr");
  const [keys, setKeys] = useState("");
  const [busy, setBusy] = useState(false);
  const [tests, setTests] = useState({});
  useEffect(() => { const t = setInterval(reload, 15000); return () => clearInterval(t); }, []);
  if (!data) return <section className="card-box"><h3>Dịch phụ đề (Gemini)</h3><Spinner /></section>;
  const save = async (body) => {
    setBusy(true);
    try { const r = await api("/api/admin/subtr", { method: "POST", body }); await reload(); if (r.added != null) toast(`Đã thêm ${r.added} khoá` + (r.tested ? ` · thử: ${r.working}/${r.tested} dùng được` : "") + (r.skipped ? ` · bỏ ${r.skipped} khoá trùng/sai dạng` : "") + (r.errors && r.errors.length ? ` · lỗi: ${r.errors[0]}` : ""), r.tested && !r.working ? "error" : undefined); else toast("Đã lưu"); setKeys(""); }
    catch (e) { toast(e.message, "error"); } finally { setBusy(false); }
  };
  const test = async (id) => {
    setTests({ ...tests, [id]: "…" });
    try { const r = await api("/api/admin/subtr/test", { method: "POST", body: { id } }); setTests((t) => ({ ...t, [id]: r.ok ? "✅ Dùng được" : "❌ " + r.error })); reload(); }
    catch (e) { setTests((t) => ({ ...t, [id]: "❌ " + e.message })); }
  };
  const job = async (id, action) => { try { await api(`/api/admin/subtr/job/${id}`, { method: "POST", body: { action } }); reload(); } catch (e) { toast(e.message, "error"); } };
  const c = data.counts || {};
  const stLabel = (k) => k.state === "ok" ? <span className="status available">Sẵn sàng</span>
    : k.state === "cooldown" ? <span className="status">Tạm nghỉ · dùng lại {fmtClock(k.until)}</span>
    : <span className="status rejected">Hỏng</span>;
  const ep = (r) => r.season != null && r.episode != null ? ` · S${String(r.season).padStart(2, "0")}E${String(r.episode).padStart(2, "0")}` : "";
  return (
    <section className="card-box form">
      <h3>Dịch phụ đề (Gemini) {data.enabled && data.keys.length ? <span className="status available">Đang bật</span> : <span className="status rejected">{data.keys.length ? "Đang tắt" : "Chưa có khoá"}</span>}</h3>
      <p className="muted small">Tự dịch phụ đề tiếng Anh sang tiếng Việt cho phim đã xác nhận <b>không có</b> thuyết minh/phụ đề Việt. Bản dịch lưu ở máy chủ (không ghi NAS),
        hiện trong web/app với tên “Tiếng Việt · dịch máy”. Lấy khoá miễn phí tại <b>aistudio.google.com</b> → Get API key (mỗi tài khoản Google một khoá; khoá cùng một dự án Google Cloud dùng chung lượt).
        Nhiều khoá thì dịch xoay vòng và song song (tối đa 4 phim cùng lúc). Hết lượt thì tạm dừng, có lượt lại tự dịch tiếp. Lời thoại phụ đề được gửi lên Google để dịch.</p>
      <label>Thêm khoá (mỗi dòng một khoá, dán nhiều khoá cùng lúc được)
        <textarea rows={3} value={keys} onChange={(e) => setKeys(e.target.value)} placeholder={"AIzaSy…\nAIzaSy…"} autoComplete="off" spellCheck={false} /></label>
      <div className="row gap"><button className="btn primary" disabled={busy || !keys.trim()} onClick={() => save({ add_keys: keys })}>Thêm khoá</button>
        <label className="chk"><input type="checkbox" checked={data.enabled} onChange={(e) => save({ enabled: e.target.checked })} /> Bật tự dịch</label></div>
      <label>Mô hình (theo thứ tự ưu tiên, cách nhau dấu phẩy – mô hình đầu quá tải/hết lượt thì dùng mô hình sau; để trống = mặc định đã chọn sẵn)<div className="row gap"><input defaultValue={data.model} id="subtr-model" placeholder="gemini-3-flash-preview, gemini-3.5-flash-lite, gemini-3.1-flash-lite" />
        <button className="btn small" onClick={() => save({ model: document.getElementById("subtr-model").value })}>Lưu</button></div></label>
      {data.keys.length > 0 && (() => {
        const ready = data.keys.filter((k) => k.state === "ok").length;
        const busy = (c.running || 0) > 0 || data.running.length > 0;
        return <div className="notice">{data.pause_until ? "⏸ Tạm dừng – mọi khoá đã hết lượt" : !data.enabled ? "⏹ Đang tắt tự dịch" : busy ? "▶ Đang dịch bình thường" : (c.queued ? "⏳ Chờ lượt dịch tiếp" : "✅ Không còn phim chờ dịch")}
          {" · "}1 giờ qua: <b>{data.last_hour.files}</b> file ({data.last_hour.cues.toLocaleString("vi-VN")} câu)
          {data.model_now && <> · đang dùng <b>{data.model_now.replace("gemini-", "")}</b></>}
          <div className="muted small">{ready}/{data.keys.length} khoá đang có lượt ngay. Khoá “tạm nghỉ” là bình thường: Google giới hạn số lần gọi mỗi phút/ngày cho từng mô hình, máy chủ tự chuyển sang khoá/mô hình khác và tự dùng lại khi có lượt.</div></div>;
      })()}
      {data.keys.length > 0 && (
        <details><summary className="small">Chi tiết từng khoá ({data.keys.length})</summary>
        <table className="tbl small"><thead><tr><th>Khoá</th><th>Trạng thái</th><th>Lượt hôm nay</th><th /></tr></thead><tbody>
          {data.keys.map((k) => <tr key={k.id}><td><code>{k.masked}</code></td><td>{stLabel(k)}
              {k.models && <div className="muted small">{k.models.map((m) => `${m.model.replace("gemini-", "")}: ${m.state === "ok" ? "sẵn sàng" : (m.error || (m.state === "cooldown" ? "tạm nghỉ" : "không dùng được")) + (m.state === "cooldown" ? " → " + fmtClock(m.until) : "")}`).join(" · ")}</div>}{tests[k.id] && <div className="small">{tests[k.id]}</div>}</td>
            <td>{k.ok_today}</td><td className="row gap"><button className="btn small" onClick={() => test(k.id)}>Thử</button>
              <button className="btn small danger" onClick={() => confirm("Xoá khoá này?") && save({ remove_key: k.id })}>Xoá</button></td></tr>)}
        </tbody></table></details>)}
      {data.pause_until && <div className="notice">⏸ Mọi khoá đã hết lượt – tạm dừng, tự dịch tiếp lúc {fmtClock(data.pause_until)}.</div>}
      {data.message && <div className="notice">{data.message}</div>}
      <p className="small">Đã dịch <b>{c.done || 0}</b> · đang chờ <b>{c.queued || 0}</b>{c.running ? <> · đang dịch <b>{c.running}</b></> : null}{c.error ? <> · lỗi <b>{c.error}</b></> : null}
        {data.waiting_detect ? <span className="muted"> · {data.waiting_detect} file có phụ đề Anh đang chờ bước nhận diện tiếng Việt</span> : null}</p>
      {data.running.map((r, i) => <div key={i} className="small">▶ {r.title}: {r.done}/{r.total} câu</div>)}
      {data.recent.length > 0 && (
        <details><summary className="small">Gần đây ({data.recent.length})</summary>
          <table className="tbl small"><tbody>{data.recent.map((r) => <tr key={r.id}><td>{r.title}{ep(r)}</td>
            <td>{r.state === "done" ? "✅ Xong" : r.state === "running" ? `▶ ${r.done_cues}/${r.total_cues}` : <span title={r.error}>❌ {r.error}</span>}</td>
            <td className="muted">{fmtClock(r.updated_at)}</td>
            <td className="row gap">{r.state !== "running" && <button className="btn small" onClick={() => job(r.id, "retry")}>Dịch lại</button>}
              {r.state === "done" && <button className="btn small danger" onClick={() => confirm("Xoá bản dịch này?") && job(r.id, "delete")}>Xoá bản dịch</button>}</td></tr>)}</tbody></table>
        </details>)}
    </section>
  );
}

export function Settings() {
  useTitle("Cài đặt");
  const { data, reload } = useApi("/api/admin/settings");
  const [tm, setTm] = useState({ tmdb_api_key: "", tmdb_token: "" });
  const [secret, setSecret] = useState(null);
  const [enc, setEnc] = useState(null);
  if (!data) return <Spinner />;
  const saveTmdb = async () => {
    const body = {};
    if (tm.tmdb_api_key) body.tmdb_api_key = tm.tmdb_api_key;
    if (tm.tmdb_token) body.tmdb_token = tm.tmdb_token;
    await api("/api/admin/settings", { method: "POST", body });
    try { await api("/api/admin/tmdb-test", { method: "POST" }); toast("TMDB hoạt động"); } catch (e) { toast("TMDB lỗi: " + e.message, "error"); }
    setTm({ tmdb_api_key: "", tmdb_token: "" }); reload();
  };
  const newSecret = async () => { const r = await api("/api/admin/settings", { method: "POST", body: { new_webhook_secret: true } }); setSecret(r.webhook_secret); reload(); };
  const detect = async () => { setEnc("…"); const r = await api("/api/admin/encoders/detect", { method: "POST" }); setEnc(r); };
  const e = data.env;
  const encInfo = enc && enc !== "…" ? enc : data.encoder;
  return (
    <div>
      <h1>Cài đặt</h1>
      <BackupBox />
      <TelegramBox />
      <AioBox />
      <SubtrBox />
      <SubfindBox />
      <YtCookies />
      <section className="card-box form">
        <h3>TMDB {data.tmdb_configured ? <span className="status available">Đã cấu hình</span> : <span className="status rejected">Chưa cấu hình</span>}</h3>
        <p className="muted small">Lấy key miễn phí tại themoviedb.org → Settings → API. Dùng “API Read Access Token” (khuyên dùng) hoặc “API Key”.{data.tmdb_from_env ? " Hiện đang lấy từ file .env." : ""}</p>
        <label>API Read Access Token<input type="password" value={tm.tmdb_token} onChange={(x) => setTm({ ...tm, tmdb_token: x.target.value })} placeholder="eyJhbGciOi…" /></label>
        <label>hoặc API Key (v3)<input type="password" value={tm.tmdb_api_key} onChange={(x) => setTm({ ...tm, tmdb_api_key: x.target.value })} /></label>
        <button className="btn primary" onClick={saveTmdb}>Lưu & kiểm tra</button>
      </section>
      <section className="card-box">
        <h3>Webhook cho script tải phim</h3>
        <p className="muted small">Sau khi chuyển xong một phim vào NAS, script gọi webhook này để phim lên web ngay, không phải chờ lượt quét định kỳ.</p>
        {secret && <><p>Secret mới (chỉ hiện một lần):</p><div className="row gap"><code className="secret">{secret}</code><button className="btn small" onClick={() => copyText(secret)}>Sao chép</button></div></>}
        <pre className="code">{`curl -s -X POST http://127.0.0.1:8090/api/hooks/scan \\
  -H "X-Hook-Secret: ${secret || "<SECRET>"}" -H "Content-Type: application/json" \\
  -d '{"path": "/mnt/xpen240/Movies/Chieu-Rap/part-01/Ten Phim (2024) {tmdb-123}"}'`}</pre>
        <button className="btn" onClick={newSecret}>{data.webhook_secret ? "Tạo secret mới" : "Tạo secret"}</button>
      </section>
      <section className="card-box">
        <h3>Chuyển mã video</h3>
        <p>Đang dùng: <b>{encInfo.encoder || "chưa dò"}</b> (yêu cầu: {e.hwaccel})</p>
        <table className="tbl small"><tbody>{Object.entries(encInfo.tested || {}).map(([k, v]) => <tr key={k}><td>{k}</td><td>{v.ok ? "✓ dùng được" : <span className="warn">{v.error}</span>}</td></tr>)}</tbody></table>
        <button className="btn" onClick={detect} disabled={enc === "…"}>{enc === "…" ? "Đang dò…" : "Dò lại"}</button>
      </section>
      <section className="card-box">
        <h3>Cấu hình máy chủ (.env)</h3>
        <table className="tbl small"><tbody>
          <tr><td>Thư viện</td><td>{Object.entries(e.roots).map(([k, v]) => `${k} → ${v}`).join(", ")}</td></tr>
          <tr><td>Thư mục phim lẻ / bộ</td><td>{e.movie_dirs.join(", ")} / {e.tv_dirs.join(", ")}</td></tr>
          <tr><td>Bitrate tối đa qua Internet</td><td>{e.remote_max_kbps} kbps</td></tr>
          <tr><td>Số phim chuyển mã cùng lúc</td><td>{e.max_transcodes}</td></tr>
          <tr><td>Tải trước tối đa</td><td>{e.max_ahead} giây · token hết hạn sau {e.seg_token_ttl} giây</td></tr>
          <tr><td>Quét định kỳ</td><td>mỗi {e.scan_interval_min} phút · quét đầy đủ lúc {e.full_scan_hour}h</td></tr>
          <tr><td>Mạng trong nhà</td><td>{e.lan_cidrs.join(", ")}</td></tr>
          <tr><td>Mạng được vào quản trị</td><td>{e.admin_cidrs.join(", ")}</td></tr>
        </tbody></table>
        <button className="btn small" onClick={async () => { await api("/api/admin/cache/clear", { method: "POST" }); toast("Đã xoá cache TMDB & phụ đề"); }}>Xoá cache TMDB & phụ đề</button>
      </section>
    </div>
  );
}

const ACTIONS = { login: "Đăng nhập", login_failed: "Đăng nhập sai", login_failed_totp: "Sai mã 2FA", play: "Xem phim", scan: "Quét thư viện", import_run: "Chạy nhập phim", import_stop: "Dừng nhập phim", register: "Đăng ký",
  title_update: "Sửa phim", title_match: "Khớp TMDB", user_update: "Sửa người dùng", user_create: "Tạo người dùng", user_delete: "Xoá người dùng",
  invite_create: "Tạo lời mời", settings_save: "Đổi cài đặt", kill_stream: "Dừng phiên xem", change_password: "Đổi mật khẩu", setup_admin: "Khởi tạo",
  totp_enable: "Bật 2FA", totp_disable: "Tắt 2FA", category_save: "Sửa danh mục",
  backup_create: "Sao lưu DB", backup_restore: "Khôi phục DB", backup_download: "Tải bản sao lưu" };

export function Audit() {
  useTitle("Nhật ký");
  const [action, setAction] = useState("");
  const [page, setPage] = useState(1);
  const url = `/api/admin/audit?page=${page}&action=${action}`;
  const { data } = useApi(url, [url]);
  return (
    <div>
      <h1>Nhật ký</h1>
      <div className="filters"><select value={action} onChange={(e) => { setAction(e.target.value); setPage(1); }}><option value="">Mọi hành động</option>{Object.entries(ACTIONS).map(([k, l]) => <option key={k} value={k}>{l}</option>)}</select></div>
      {!data ? <Spinner /> : (
        <table className="tbl small">
          <thead><tr><th>Thời gian</th><th>Người</th><th>Hành động</th><th>Chi tiết</th><th>IP</th></tr></thead>
          <tbody>{data.items.map((a) => <tr key={a.id} className={a.action.includes("failed") ? "warn-row" : ""}><td>{fmtDate(a.ts)}</td><td>{a.username || "—"}</td><td>{ACTIONS[a.action] || a.action}</td><td className="path">{a.detail}</td><td>{a.ip}</td></tr>)}</tbody>
        </table>
      )}
      <div className="row gap center"><button className="btn small" disabled={page <= 1} onClick={() => setPage(page - 1)}>‹</button><span>Trang {page}</span><button className="btn small" disabled={data && data.items.length < 100} onClick={() => setPage(page + 1)}>›</button></div>
    </div>
  );
}

const IMPORT_STATE = { idle: "Đang nghỉ", running: "Đang chạy", stopping: "Đang dừng (chờ xong phim hiện tại)", offline: "Dịch vụ đã tắt" };

export function Importer() {
  useTitle("Nhập phim");
  const [logName, setLogName] = useState("");
  const [pend, setPend] = useState(null);
  const [kind, setKind] = useState("");
  const [busy, setBusy] = useState(false);
  const url = `/api/admin/import?log=${encodeURIComponent(logName)}`;
  const { data, error, reload } = useApi(url, [url]);
  const st = (data && data.status) || {};
  const active = st.state === "running" || st.state === "stopping" || st.external;
  useInterval(reload, active || st.pending_request ? 2000 : 10000);
  const loadPending = (refresh) => api(`/api/admin/import?pending=${refresh ? "refresh" : "1"}`).then((d) => setPend(d.pending)).catch((e) => toast(e.message, "error"));
  useEffect(() => { loadPending(false); }, []);
  useEffect(() => { const el = document.getElementById("import-log"); if (el && !logName) el.scrollTop = el.scrollHeight; }, [data && data.log]);
  const run = async () => {
    if (!confirm("Chạy auto_import.py --auto-full (giống cron 18:35): chuyển phim trong Download-new vào thư viện và chuẩn hoá tên, phụ đề, poster. Tiếp tục?")) return;
    setBusy(true);
    try { await api("/api/admin/import/run", { method: "POST" }); toast("Đã gửi lệnh chạy"); setLogName(""); reload(); } catch (e) { toast(e.message, "error"); }
    setBusy(false);
  };
  const stop = async () => {
    if (!confirm("Dừng an toàn: script sẽ dừng sau khi xử lý xong phim hiện tại. Tiếp tục?")) return;
    try { await api("/api/admin/import/stop", { method: "POST" }); toast("Đã gửi lệnh dừng"); reload(); } catch (e) { toast(e.message, "error"); }
  };
  if (error) return <ErrorBox error={error} />;
  if (!data) return <Spinner />;
  const last = st.last;
  const items = pend ? pend.items.filter((i) => !kind || i.kind === kind) : [];
  const ready = items.filter((i) => !i.locked), locked = items.filter((i) => i.locked);
  return (
    <div>
      <h1>Nhập Phim</h1>
      <div className="two-col">
        <section className="card-box">
          <h3>Trạng thái</h3>
          {!st.online ? (
            <div className="warn">Dịch vụ nhập phim trên máy chủ chưa chạy. Cài đặt theo hướng dẫn trong <code>tools/hgvm-import-runner.service</code>.</div>
          ) : (
            <>
              <div><b>{st.external ? "Đang chạy (cron 18:35)" : IMPORT_STATE[st.state] || st.state}</b>
                {st.state !== "idle" && st.started_at && !st.external && <span className="muted"> · bắt đầu {ago(st.started_at)}{st.by ? ` bởi ${st.by}` : ""}</span>}</div>
              {st.last_refused && <div className="warn small">Không chạy được ({ago(st.last_refused.at)}): {st.last_refused.reason}</div>}
              <div className="row gap wrap" style={{ marginTop: 10 }}>
                {st.state === "running" && !st.external
                  ? <button className="btn danger" onClick={stop}>Dừng an toàn</button>
                  : <button className="btn primary" disabled={busy || active || st.pending_request} onClick={run}>{st.pending_request ? "Đang gửi lệnh…" : "Chạy nhập phim"}</button>}
              </div>
            </>
          )}
          {last && <div className="muted small" style={{ marginTop: 10 }}>Lượt gần nhất: {last.trigger === "cron" ? "cron" : `bấm bởi ${last.by || "?"}`} · xong {ago(last.finished_at)}
            {last.exit_code != null && (last.exit_code === 0 ? " · thành công" : last.stopped ? " · đã dừng theo yêu cầu" : ` · mã thoát ${last.exit_code}`)}</div>}
          <p className="muted small">Chạy <code>auto_import.py --auto-full</code> trên máy chủ (giống cron 18:35): chuyển phim từ Download-new vào đúng thư mục, tải bù từ Cloud, chuẩn hoá tên file/phụ đề/poster. Không tải được từ Cloud thì vẫn giữ và chuẩn hoá file hiện có. Xong lượt, website tự quét để phim mới lên ngay.</p>
        </section>
        <section className="card-box">
          <div className="row-head"><h3>Đang chờ trong Download-new</h3><button className="btn small" onClick={() => { setPend(null); loadPending(true); }}>Làm mới</button></div>
          {!pend ? <Spinner /> : !pend.ok ? <div className="warn">Không đọc được {pend.root}</div> : (
            <>
              <div className="row gap wrap small">
                <span>Phim lẻ: <b>{pend.items.filter((i) => i.kind === "movie" && !i.locked).length}</b></span>
                <span>Phim bộ: <b>{pend.items.filter((i) => i.kind === "tv" && !i.locked).length}</b></span>
                <span>Bị khoá (LOCKED): <b>{pend.items.filter((i) => i.locked).length}</b></span>
              </div>
              <div className="row gap" style={{ margin: "8px 0" }}>
                <select value={kind} onChange={(e) => setKind(e.target.value)}><option value="">Tất cả</option><option value="movie">Phim lẻ</option><option value="tv">Phim bộ</option></select>
              </div>
              <div className="import-list">
                {ready.map((i) => <div key={i.kind + i.source + i.name} className="small"><span className="muted">{i.source} › </span>{i.name}{i.videos === 0 && <span className="muted"> (chưa có video)</span>}</div>)}
                {locked.length > 0 && <div className="muted small" style={{ marginTop: 8 }}><b>LOCKED</b> – tải từ Cloud lỗi, cần xử lý tay:</div>}
                {locked.map((i) => <div key={"L" + i.kind + i.source + i.name} className="small dim"><span className="muted">{i.source} › </span>{i.name}</div>)}
                {!items.length && <p className="muted">Không có phim nào.</p>}
              </div>
            </>
          )}
        </section>
      </div>
      <section className="card-box">
        <div className="row-head"><h3>Log{data.log_name ? ` · ${data.log_name}` : ""}</h3>
          <select value={logName} onChange={(e) => setLogName(e.target.value)}>
            <option value="">Lượt hiện tại / gần nhất</option>
            {data.logs.map((l) => <option key={l} value={l}>{l.replace(/^run-(\d{4})(\d\d)(\d\d)-(\d\d)(\d\d)(\d\d)\.log$/, "$3/$2/$1 $4:$5")}</option>)}
            <option value="cron.log">Lượt cron gần nhất</option>
          </select></div>
        <pre id="import-log" className="code import-log">{data.log || "Chưa có log."}</pre>
      </section>
    </div>
  );
}

const ERR_ST = { new: "Mới", fixing: "Đang xử lý", fixed: "Đã sửa", ignored: "Bỏ qua" };
const ERR_CLS = { new: "rejected", fixing: "pending", fixed: "available", ignored: "" };
const SRC = { web: "Web/App", tv: "TV", server: "Máy chủ" };

export function ErrorsAdmin() {
  useTitle("Lỗi & báo lỗi");
  const { query } = useLocation();
  const [status, setStatus] = useState("open");
  const [kind, setKind] = useState("");
  const [open, setOpen] = useState(null);
  const [notes, setNotes] = useState({});
  const user = query.get("user") || "";
  const { data, error, reload } = useApi(`/api/admin/errors?status=${status}&kind=${kind}&user=${user}`, [status, kind, user]);
  useInterval(reload, 30000);
  if (error) return <ErrorBox error={error} retry={reload} />;
  if (!data) return <Spinner />;
  const set = async (id, st) => {
    try { await api(`/api/admin/errors/${id}`, { method: "PATCH", body: { status: st, admin_note: notes[id] } }); reload(); }
    catch (e) { toast(e.message, "error"); }
  };
  const bulk = async (st) => {
    const ids = data.errors.filter((e) => e.status === "new" || e.status === "fixing").map((e) => e.id);
    if (!ids.length || !confirm(`Đánh dấu ${ids.length} lỗi đang hiện là "${ERR_ST[st]}"?`)) return;
    await api("/api/admin/errors/bulk", { method: "POST", body: { ids, status: st } }); reload();
  };
  const c = data.counts;
  const det = (s) => { try { return JSON.stringify(JSON.parse(s), null, 2); } catch { return s; } };
  return (
    <div>
      <h1>Lỗi & báo lỗi</h1>
      <p className="muted small">Lỗi trình phát / ứng dụng gặp phải được tự gửi về đây, cùng lỗi thành viên tự bấm "Báo lỗi" khi xem phim.
        Lỗi giống nhau của cùng người được gộp (cột Lần). Xử lý xong thì bấm "Đã sửa".</p>
      <div className="tabs-row">
        {[["open", `Cần xử lý (${(c.new || 0) + (c.fixing || 0)})`], ["new", `Mới (${c.new || 0})`], ["fixing", `Đang xử lý (${c.fixing || 0})`],
          ["fixed", `Đã sửa (${c.fixed || 0})`], ["ignored", `Bỏ qua (${c.ignored || 0})`], ["all", "Tất cả"]].map(([k, l]) =>
          <button key={k} className={"btn small" + (status === k ? " primary" : "")} onClick={() => setStatus(k)}>{l}</button>)}
        <select value={kind} onChange={(e) => setKind(e.target.value)}><option value="">Mọi loại</option>
          {Object.entries(data.kinds).map(([k, l]) => <option key={k} value={k}>{l}</option>)}</select>
        {user && <Link to="/admin/errors" className="btn small">× bỏ lọc thành viên</Link>}
        {(status === "open" || status === "new") && data.errors.length > 0 && <>
          <button className="btn small" onClick={() => bulk("fixed")}>Tất cả: đã sửa</button>
          <button className="btn small" onClick={() => bulk("ignored")}>Tất cả: bỏ qua</button></>}
      </div>
      {!data.errors.length ? <Empty>Không có lỗi nào. 🎉</Empty> : (
        <div className="tbl-wrap"><table className="tbl small err-tbl">
          <thead><tr><th>Gần nhất</th><th>Lần</th><th>Thành viên</th><th>Loại</th><th>Nội dung</th><th>Phim</th><th>Thiết bị</th><th>Trạng thái</th></tr></thead>
          <tbody>{data.errors.map((e) => [
            <tr key={e.id} className="err-row" onClick={() => setOpen(open === e.id ? null : e.id)}>
              <td>{fmtClock(e.last_at)}</td><td className="err-n">{e.count > 1 ? <b>{e.count} lần</b> : "1 lần"}</td>
              <td>{e.user_id ? <Link to={`/admin/users/${e.user_id}`} onClick={(x) => x.stopPropagation()}>{e.user_name || e.username}</Link> : "—"}</td>
              <td>{data.kinds[e.kind] || e.kind}<div className="muted">{SRC[e.source] || e.source}</div></td>
              <td className="err-msg">{e.message}{e.note && e.note !== e.message && <div className="muted">“{e.note}”</div>}</td>
              <td>{e.title_id ? <Link to={`/title/${e.title_id}`} onClick={(x) => x.stopPropagation()}>{e.title_vi || e.title_id}</Link> : "—"}
                {e.season != null && <span className="muted"> S{String(e.season).padStart(2, "0")}E{String(e.episode).padStart(2, "0")}</span>}</td>
              <td>{e.device || "—"}<div className="muted">{e.ip}</div></td>
              <td><span className={"status " + ERR_CLS[e.status]}>{ERR_ST[e.status]}</span></td>
            </tr>,
            open === e.id && <tr key={e.id + "d"} className="err-detail"><td colSpan={8}>
              <div className="muted">Lần đầu {fmtClock(e.first_at)}{e.url ? ` · trang ${e.url}` : ""}{e.resolved_at ? ` · xử lý lúc ${fmtClock(e.resolved_at)}` : ""}</div>
              {e.detail && <pre>{det(e.detail)}</pre>}
              <div className="row gap wrap" style={{ alignItems: "center" }}>
                <input placeholder="Ghi chú xử lý (vd. đã đổi file, đã sửa phụ đề...)" style={{ flex: 1, minWidth: 220 }}
                  value={notes[e.id] ?? e.admin_note ?? ""} onChange={(x) => setNotes({ ...notes, [e.id]: x.target.value })} />
                {Object.entries(ERR_ST).filter(([k]) => k !== e.status).map(([k, l]) => <button key={k} className={"btn small" + (k === "fixed" ? " primary" : "")} onClick={() => set(e.id, k)}>{l}</button>)}
              </div>
            </td></tr>])}</tbody>
        </table></div>)}
    </div>
  );
}


/** Trang chủ: thứ tự + ẩn hàng, bộ sưu tập tự tạo, phim ghim banner. */
export function HomeAdmin() {
  useTitle("Trang chủ");
  const { data, reload } = useApi("/api/admin/home");
  const [rows, setRows] = useState(null);
  const [edit, setEdit] = useState(null);
  useEffect(() => { if (data) setRows(data.rows); }, [data]);
  if (!data || !rows) return <Spinner />;
  const move = (i, d) => { const r = [...rows]; const j = i + d; if (j < 0 || j >= r.length) return; [r[i], r[j]] = [r[j], r[i]]; setRows(r); };
  const saveLayout = async () => {
    try { await api("/api/admin/home/layout", { method: "POST", body: { order: rows.map((r) => r.key), hidden: rows.filter((r) => r.hidden).map((r) => r.key) } }); toast("Đã lưu thứ tự trang chủ"); reload(); }
    catch (e) { toast(e.message, "error"); }
  };
  const unpin = async (t) => { await api(`/api/admin/titles/${t.id}`, { method: "PATCH", body: { featured: 0 } }); reload(); };
  const delCol = async (c) => { if (!confirm(`Xoá bộ sưu tập “${c.title}”?`)) return; await api(`/api/admin/home/collections/${c.id}`, { method: "DELETE" }); reload(); };
  return (
    <div className="home-admin">
      <h1>Trang chủ</h1>
      <section className="card-box">
        <h3>Các hàng phim</h3>
        <p className="muted small">Sắp xếp thứ tự và ẩn/hiện các hàng trên trang chủ (web và app TV). Hàng chỉ hiện khi có phim; “Xem tiếp” và “Danh sách” riêng từng hồ sơ.
          Danh mục người xem không được phép thì luôn ẩn với họ.</p>
        <table className="tbl small"><tbody>{rows.map((r, i) => (
          <tr key={r.key} className={r.hidden ? "dim" : ""}>
            <td style={{ width: 70 }}><button className="btn small" disabled={i === 0} onClick={() => move(i, -1)}>▲</button> <button className="btn small" disabled={i === rows.length - 1} onClick={() => move(i, 1)}>▼</button></td>
            <td>{r.title}</td>
            <td><label className="chk"><input type="checkbox" checked={!r.hidden} onChange={(e) => setRows(rows.map((x) => x.key === r.key ? { ...x, hidden: !e.target.checked } : x))} /> Hiện</label></td>
          </tr>))}</tbody></table>
        <button className="btn primary" onClick={saveLayout}>Lưu thứ tự</button>
      </section>
      <section className="card-box">
        <h3>Bộ sưu tập</h3>
        <p className="muted small">Hàng phim tự chọn, ví dụ “Phim Tết”, “Cả nhà cùng xem”, “Marvel theo thứ tự”. Mặc định đứng sau hàng “Đang hot”; đổi vị trí ở bảng trên.</p>
        {data.collections.map((c) => (
          <div key={c.id} className="list-item">
            <div className="grow"><b>{c.title}</b> <span className="muted small">{c.items.length} phim{c.subtitle ? " · " + c.subtitle : ""}</span>
              <div className="muted small ellip">{c.items.slice(0, 8).map((t) => t.name).join(", ")}</div></div>
            <button className="btn small" onClick={() => setEdit(c)}>Sửa</button> <button className="btn small danger" onClick={() => delCol(c)}>Xoá</button>
          </div>))}
        <button className="btn" onClick={() => setEdit({ title: "", subtitle: "", items: [] })}>+ Tạo bộ sưu tập</button>
      </section>
      <section className="card-box">
        <h3>Phim ghim banner</h3>
        <p className="muted small">Phim ghim luôn được ưu tiên lên banner lớn đầu trang chủ. Ghim ở Thư viện → sửa phim → “Ghim lên banner trang chủ”.</p>
        {!data.featured.length ? <p className="muted">Chưa ghim phim nào – banner tự chọn phim hot, phim mới.</p> :
          data.featured.map((t) => <div key={t.id} className="list-item"><div className="grow"><b>{t.name}</b> <span className="muted">{t.year}</span></div>
            <Link to={`/admin/title/${t.id}`} className="btn small">Sửa</Link> <button className="btn small" onClick={() => unpin(t)}>Bỏ ghim</button></div>)}
      </section>
      {edit && <CollectionEdit c={edit} onClose={() => setEdit(null)} onSaved={() => { setEdit(null); reload(); }} />}
    </div>
  );
}

function CollectionEdit({ c, onClose, onSaved }) {
  const [title, setTitle] = useState(c.title || "");
  const [subtitle, setSubtitle] = useState(c.subtitle || "");
  const [items, setItems] = useState(c.items || []);
  const [q, setQ] = useState("");
  const dq = useDebounced(q, 300);
  const found = useApi(dq.trim().length >= 2 ? `/api/admin/titles?q=${encodeURIComponent(dq.trim())}` : null, [dq]);
  const move = (i, d) => { const r = [...items]; const j = i + d; if (j < 0 || j >= r.length) return; [r[i], r[j]] = [r[j], r[i]]; setItems(r); };
  const save = async () => {
    try { await api("/api/admin/home/collections", { method: "POST", body: { id: c.id, title, subtitle, title_ids: items.map((t) => t.id) } }); toast("Đã lưu bộ sưu tập"); onSaved(); }
    catch (e) { toast(e.message, "error"); }
  };
  return (
    <Modal onClose={onClose} wide>
      <h2>{c.id ? "Sửa bộ sưu tập" : "Tạo bộ sưu tập"}</h2>
      <div className="form">
        <label>Tên hàng<input value={title} onChange={(e) => setTitle(e.target.value)} placeholder="vd. Cả nhà cùng xem" autoFocus /></label>
        <label>Dòng mô tả (không bắt buộc)<input value={subtitle} onChange={(e) => setSubtitle(e.target.value)} /></label>
        <label>Thêm phim<input value={q} onChange={(e) => setQ(e.target.value)} placeholder="Gõ tên phim trong thư viện…" /></label>
        {found.data && dq.trim().length >= 2 && (
          <div className="row gap wrap">{found.data.items.slice(0, 12).map((t) => (
            <button key={t.id} className="btn small" disabled={items.some((x) => x.id === t.id)} onClick={() => setItems([...items, t])}>+ {t.name} {t.year ? `(${t.year})` : ""}</button>))}</div>
        )}
        <h4>{items.length} phim (theo thứ tự hiển thị)</h4>
        <table className="tbl small"><tbody>{items.map((t, i) => (
          <tr key={t.id}><td style={{ width: 70 }}><button className="btn small" disabled={i === 0} onClick={() => move(i, -1)}>▲</button> <button className="btn small" disabled={i === items.length - 1} onClick={() => move(i, 1)}>▼</button></td>
            <td>{t.name} <span className="muted">{t.year}</span></td><td><button className="btn small danger" onClick={() => setItems(items.filter((x) => x.id !== t.id))}>Bỏ</button></td></tr>))}</tbody></table>
        <div className="row gap"><button className="btn primary" disabled={!title.trim() || !items.length} onClick={save}>Lưu</button><button className="btn" onClick={onClose}>Huỷ</button></div>
      </div>
    </Modal>
  );
}
