import { useEffect, useRef, useState } from "react";
import { api, Link, navigate, toast, useApi, useLocation, useTitle, useUser, useDebounced, fmtBytes, fmtDuration, fmtTime, countryName, ago, titleCase } from "../lib.jsx";
import { Card, Empty, EpisodeItem, ErrorBox, Grid, Hero, Icon, Modal, Poster, Row, Spinner } from "../ui.jsx";

export function Home() {
  useTitle(null);
  const { data, error, loading, reload } = useApi("/api/home");
  if (loading && !data) return <Spinner full />;
  if (error) return <ErrorBox error={error} retry={reload} />;
  return (
    <div className="home">
      <Hero items={data.hero} />
      <div className="rows">
        {data.rows.map((r) => <Row key={r.key} row={r} />)}
        {!data.rows.length && <Empty>Thư viện chưa có phim. Quản trị viên hãy vào <Link to="/admin">Quản trị</Link> để quét thư viện.</Empty>}
      </div>
    </div>
  );
}

const SORT_LABELS = { updated: "Mới cập nhật", added: "Mới thêm", rating: "Điểm cao", year: "Năm phát hành", title: "Tên A–Z" };

export function Browse() {
  const { query } = useLocation();
  const kind = query.get("kind") || "";
  const params = new URLSearchParams(query);
  params.delete("page");
  const [items, setItems] = useState([]);
  const [total, setTotal] = useState(0);
  const [page, setPage] = useState(1);
  const [loading, setLoading] = useState(true);
  const [facets, setFacets] = useState(null);
  const cats = useApi("/api/categories");
  const sentinel = useRef(null);
  const key = params.toString();
  useTitle(kind === "movie" ? "Phim lẻ" : kind === "tv" ? "Phim bộ" : "Duyệt phim");

  useEffect(() => { setItems([]); setPage(1); setTotal(0); load(1, true); }, [key]);

  async function load(p, withFacets) {
    setLoading(true);
    const qs = new URLSearchParams(params);
    qs.set("page", p);
    if (withFacets) qs.set("facets", "1");
    try {
      const r = await api("/api/titles?" + qs.toString());
      setItems((old) => (p === 1 ? r.items : [...old, ...r.items]));
      setTotal(r.total);
      if (withFacets) setFacets(r.facets);
    } catch (e) { toast(e.message, "error"); }
    setLoading(false);
  }

  useEffect(() => {
    if (!sentinel.current) return;
    const ob = new IntersectionObserver((es) => {
      if (es[0].isIntersecting && !loading && items.length < total) { const n = page + 1; setPage(n); load(n); }
    }, { rootMargin: "600px" });
    ob.observe(sentinel.current);
    return () => ob.disconnect();
  });

  const set = (k, v) => {
    const q = new URLSearchParams(query);
    if (v) q.set(k, v); else q.delete(k);
    if (k === "kind") q.delete("category");
    navigate("/browse?" + q.toString(), { replace: true });
  };
  const catList = ((cats.data && cats.data.categories) || []).filter((c) => !kind || c.kind === kind);
  const decades = facets ? [...new Set(facets.years.map((y) => Math.floor(y / 10) * 10))] : [];
  return (
    <div className="page">
      <div className="browse-head">
        <h1>{kind === "movie" ? "Phim Lẻ" : kind === "tv" ? "Phim Bộ" : "Tất Cả Phim"}</h1>
        <div className="tabs">
          {[["", "Tất cả"], ["movie", "Phim lẻ"], ["tv", "Phim bộ"]].map(([k, l]) => <button key={k} className={kind === k ? "on" : ""} onClick={() => set("kind", k)}>{l}</button>)}
        </div>
      </div>
      <div className="filters">
        <select value={query.get("category") || ""} onChange={(e) => {
          const c = catList.find((x) => x.slug === e.target.value);
          if (c && c.link) navigate(c.link); else set("category", e.target.value);
        }}>
          <option value="">Mọi danh mục</option>
          {catList.map((c) => <option key={c.slug} value={c.slug}>{titleCase(c.name)} ({c.n})</option>)}
        </select>
        <select value={query.get("genre") || ""} onChange={(e) => set("genre", e.target.value)}>
          <option value="">Mọi thể loại</option>
          {facets && facets.genres.map((g) => <option key={g} value={g}>{g}</option>)}
        </select>
        <select value={query.get("country") || ""} onChange={(e) => set("country", e.target.value)}>
          <option value="">Mọi quốc gia</option>
          {facets && facets.countries.map((c) => <option key={c} value={c}>{countryName(c)}</option>)}
        </select>
        <select value={query.get("year") || ""} onChange={(e) => set("year", e.target.value)}>
          <option value="">Mọi năm</option>
          {facets && facets.years.slice(0, 15).map((y) => <option key={y} value={y}>{y}</option>)}
          {decades.map((d) => <option key={d} value={`${d}s`}>Thập niên {d}</option>)}
        </select>
        <select value={query.get("sort") || "updated"} onChange={(e) => set("sort", e.target.value)}>
          {Object.entries(SORT_LABELS).map(([k, l]) => <option key={k} value={k}>{l}</option>)}
        </select>
        <label className="chk"><input type="checkbox" checked={query.get("quality") === "4k"} onChange={(e) => set("quality", e.target.checked ? "4k" : "")} /> Chỉ 4K</label>
        <span className="muted">{total} phim</span>
      </div>
      {items.length ? <Grid items={items} /> : !loading && <Empty>Không có phim phù hợp bộ lọc.</Empty>}
      {loading && <Spinner />}
      <div ref={sentinel} />
    </div>
  );
}

export function Search() {
  const { query } = useLocation();
  const [q, setQ] = useState(query.get("q") || "");
  const dq = useDebounced(q, 250);
  const [res, setRes] = useState(null);
  useTitle("Tìm kiếm");
  useEffect(() => { setQ(query.get("q") || ""); }, [query.get("q")]);
  useEffect(() => {
    if (!dq.trim()) { setRes(null); return; }
    const ctl = new AbortController();
    api("/api/search?q=" + encodeURIComponent(dq), { signal: ctl.signal }).then(setRes).catch(() => {});
    navigate("/search?q=" + encodeURIComponent(dq), { replace: true });
    return () => ctl.abort();
  }, [dq]);
  return (
    <div className="page">
      <input className="big-search" autoFocus placeholder="Gõ tên phim, có dấu hay không dấu đều được…" value={q} onChange={(e) => setQ(e.target.value)} />
      {!dq.trim() && (
        <Link to="/kham-pha" className="explore-link"><Icon name="search" size={28} />
          <span><b>Khám phá kho phim</b><span className="muted small">Hàng chục nghìn phim chưa có trong thư viện – bấm yêu cầu để tải về</span></span></Link>
      )}
      {res && (res.items.length ? <Grid items={res.items} /> : !(res.external || []).length &&
        <Empty>Không tìm thấy “{dq}”. <Link to={`/requests?q=${encodeURIComponent(dq)}`}>Yêu cầu thêm phim này?</Link></Empty>)}
      {res && (res.external || []).length > 0 && (
        <section className="search-sec">
          <h2>Chưa có trong thư viện <span className="muted">· bấm vào phim để yêu cầu tải về</span></h2>
          <Grid items={res.external} />
        </section>
      )}
    </div>
  );
}

// Tên tiếng Anh + tên gốc dưới tên tiếng Việt (bỏ dòng trùng)
function AltNames({ t }) {
  const same = (a, b) => (a || "").trim().toLowerCase() === (b || "").trim().toLowerCase();
  const rows = [];
  if (t.name_en && !same(t.name_en, t.name)) rows.push(["Tên tiếng Anh", t.name_en]);
  if (t.original_title && !same(t.original_title, t.name) && !same(t.original_title, t.name_en)) rows.push(["Tên gốc", t.original_title]);
  if (!rows.length) return null;
  return <div className="alt-names">{rows.map(([k, v]) => <div key={k}><span className="muted">{k}: </span>{v}</div>)}</div>;
}

export function TitlePage({ id }) {
  const { data: t, error, loading, reload } = useApi(`/api/titles/${id}`, [id]);
  const [season, setSeason] = useState(null);
  const [trailer, setTrailer] = useState(false);
  const [inList, setInList] = useState(false);
  const [sources, setSources] = useState(false);
  const aio = useApi("/api/aio/status");
  useTitle(t && t.name);
  useEffect(() => {
    if (!t) return;
    setInList(t.in_watchlist);
    if (t.seasons && t.seasons.length) {
      const upNext = t.up_next && t.seasons.find((s) => s.episodes.some((e) => e.id === t.up_next.episode_id));
      setSeason((upNext || t.seasons[0]).number);
    }
  }, [t && t.id]);
  if (loading && !t) return <Spinner full />;
  if (error) return <ErrorBox error={error} retry={reload} />;
  const toggleList = async () => {
    const r = await api(`/api/watchlist/${id}`, { method: inList ? "DELETE" : "POST" });
    setInList(r.in_watchlist);
    toast(r.in_watchlist ? "Đã thêm vào danh sách" : "Đã xoá khỏi danh sách");
  };
  const playMovie = (fromStart) => {
    const pos = !fromStart && t.progress && !t.progress.finished ? Math.floor(t.progress.position) : 0;
    navigate(`/watch/${id}${pos ? "?t=" + pos : ""}`);
  };
  const playTv = (fromStart) => {
    if (!t.up_next) return;
    if (fromStart) { navigate(`/watch/${id}?e=${t.seasons[0].episodes[0].id}`); return; }
    navigate(`/watch/${id}?e=${t.up_next.episode_id}${t.up_next.position ? "&t=" + Math.floor(t.up_next.position) : ""}`);
  };
  const resumeMovie = t.kind === "movie" && t.progress && !t.progress.finished && t.progress.position > 30;
  const cur = t.seasons && t.seasons.find((s) => s.number === season);
  const markWatched = async (watched) => {
    await api("/api/watched", { method: "POST", body: { title_id: id, watched } });
    toast(watched ? "Đã đánh dấu đã xem" : "Đã bỏ đánh dấu"); reload();
  };
  return (
    <div className="title-page">
      <div className="t-hero" style={{ backgroundImage: t.backdrop_hd ? `url(${t.backdrop_hd})` : "none" }}>
        <div className="t-fade" />
        <div className="t-body">
          <Poster item={t} className="t-poster" />
          <div className="t-info">
            {t.logo ? <img className="hero-logo" src={t.logo} alt={t.name} /> : <h1>{t.name}</h1>}
            <AltNames t={t} />
            <div className="meta">
              {[t.year, t.rating && `★ ${t.rating}`, t.content_rating, t.runtime && t.kind === "movie" && fmtDuration(t.runtime * 60),
                t.kind === "tv" && `${t.episodes} tập`, t.quality, ...(t.countries || []).map(countryName)].filter(Boolean).join(" · ")}
            </div>
            <div className="chips">{(t.genres || []).map((g) => <Link key={g} to={`/browse?genre=${encodeURIComponent(g)}`} className="chip">{g}</Link>)}</div>
            {t.review && <div className="notice">Thông tin phim chưa được xác nhận.</div>}
            <div className="row gap wrap">
              {t.kind === "movie" ? (
                <>
                  <button className="btn primary big" onClick={() => playMovie(false)}><Icon name="play" /> {resumeMovie ? `Xem tiếp ${fmtTime(t.progress.position)}` : "Xem phim"}</button>
                  {resumeMovie && <button className="btn big" onClick={() => playMovie(true)}>Xem từ đầu</button>}
                </>
              ) : (
                t.up_next && <button className="btn primary big" onClick={() => playTv(false)}><Icon name="play" /> {t.up_next.position ? "Xem tiếp" : "Xem"} {t.up_next.label}</button>
              )}
              {aio.data && aio.data.enabled && aio.data.play && <button className="btn big ghost" onClick={() => setSources(true)} title="Tìm thêm nguồn phát qua AIOStreams"><Icon name="search" /> Nguồn khác</button>}
              {!t.source && t.aio && !dl && <button className="btn big" onClick={() => setAioOpen(true)} title="5 nguồn cloud chưa có phim này"><Icon name="search" /> Tìm nguồn khác</button>}
              {t.trailer_key && <button className="btn big ghost" onClick={() => setTrailer(true)}>Trailer</button>}
              <button className="btn big ghost" onClick={toggleList}><Icon name={inList ? "check" : "plus"} /> {inList ? "Trong danh sách" : "Danh sách"}</button>
              {t.kind === "movie" && <button className="btn big ghost" onClick={() => markWatched(!(t.progress && t.progress.finished))}>{t.progress && t.progress.finished ? "Bỏ đã xem" : "Đã xem"}</button>}
            </div>
            {t.tagline && <p className="tagline">“{t.tagline}”</p>}
            <p className="overview">{t.overview || "Chưa có nội dung tóm tắt."}</p>
            <div className="credits">
              {t.directors && t.directors.length > 0 && <div><span className="muted">{t.kind === "tv" ? "Sáng tạo: " : "Đạo diễn: "}</span>{t.directors.join(", ")}</div>}
              {t.collection && <div><span className="muted">Bộ sưu tập: </span>{t.collection}</div>}
              {t.files && t.files.length > 0 && <div><span className="muted">Bản phim: </span>{t.files.map((f) => f.label + (f.has_vi_audio ? " · Thuyết minh" : "") + (f.has_vi_sub ? " · Vietsub" : "")).join(" | ")}</div>}
            </div>
          </div>
        </div>
      </div>
      <div className="page">
        {t.seasons && t.seasons.length > 0 && (
          <section className="seasons">
            <div className="row-head">
              <h2>Danh sách tập</h2>
              {t.seasons.length > 1 && (
                <select value={season ?? ""} onChange={(e) => setSeason(parseInt(e.target.value))}>
                  {t.seasons.map((s) => <option key={s.number} value={s.number}>{s.name} ({s.episodes.length} tập)</option>)}
                </select>
              )}
            </div>
            <div className="eps">{cur && cur.episodes.map((e) => <EpisodeItem key={e.id} ep={e} titleId={id} />)}</div>
          </section>
        )}
        {t.cast && t.cast.length > 0 && (
          <section>
            <h2>Diễn viên</h2>
            <div className="cast">
              {t.cast.map((c, i) => (
                <Link key={i} to={`/search?q=${encodeURIComponent(c.name)}`} className="person">
                  {c.photo ? <img src={c.photo} alt="" loading="lazy" /> : <div className="ph"><Icon name="user" size={40} /></div>}
                  <div className="p-name">{c.name}</div>{c.character && <div className="muted small">{c.character}</div>}
                </Link>
              ))}
            </div>
          </section>
        )}
        {t.similar && t.similar.length > 0 && <Row row={{ key: "sim", title: "Có thể bạn thích", items: t.similar }} />}
      </div>
      {sources && <SourcesModal t={t} id={id} onClose={() => setSources(false)} />}
      {trailer && (
        <Modal onClose={() => setTrailer(false)} wide>
          <div className="video-frame"><iframe src={`https://www.youtube-nocookie.com/embed/${t.trailer_key}?autoplay=1`} title="Trailer" allow="autoplay; encrypted-media; fullscreen" allowFullScreen /></div>
        </Modal>
      )}
    </div>
  );
}

// ---- Nguồn AIOStreams (Stremio addon) cho phim / tập: chọn một nguồn rồi phát trong trình phát của web ----
const AIO_STATE = {
  no_id: "Không tìm được nguồn: phim chưa có mã IMDb/TMDB mà AIOStreams nhận.",
  none: "AIOStreams không có nguồn nào cho phim/tập này.",
  timeout: "AIOStreams không trả lời kịp. Thử lại sau ít phút.",
  upstream: "AIOStreams đang lỗi.",
};

function SourcesModal({ t, id, onClose }) {
  const eps = (t.seasons || []).flatMap((s) => s.episodes.map((e) => ({ ...e, season_name: s.name })));
  const [ep, setEp] = useState(() => (t.kind === "tv" ? (t.up_next && t.up_next.episode_id) || (eps[0] && eps[0].id) : null));
  const [res, setRes] = useState(null);
  const [err, setErr] = useState(null);
  const [n, setN] = useState(0);
  useEffect(() => {
    if (t.kind === "tv" && !ep) return;
    const ac = new AbortController();
    setRes(null); setErr(null);
    api(`/api/aio/streams?title_id=${id}${ep ? "&episode_id=" + ep : ""}`, { signal: ac.signal })
      .then(setRes).catch((e) => { if (e.name !== "AbortError") setErr(e.message); });
    return () => ac.abort();
  }, [ep, n]);
  const cur = eps.find((e) => e.id === ep);
  const prog = t.kind === "movie" ? t.progress : cur && cur.progress;
  const pos = prog && !prog.finished ? Math.floor(prog.position) : 0;
  const play = (s) => navigate(`/watch/${id}?${ep ? "e=" + ep + "&" : ""}aio=${encodeURIComponent(s.id)}${pos ? "&t=" + pos : ""}`);
  const how = (s) => (s.needs_headers ? "Qua máy chủ · nguồn cần header riêng" : s.direct && res.mode === "direct" ? "Phát thẳng" : "Qua máy chủ");
  return (
    <Modal onClose={onClose} wide>
      <div className="aio-src">
        <div className="row-head"><h2>Nguồn AIOStreams</h2>
          {t.kind === "tv" && eps.length > 0 && (
            <select value={ep || ""} onChange={(e) => setEp(e.target.value)}>
              {eps.map((e) => <option key={e.id} value={e.id}>{e.season > 0 ? `${e.season_name} · ` : ""}Tập {e.episode}{e.name ? ` – ${e.name}` : ""}</option>)}
            </select>
          )}
        </div>
        <p className="muted small">Nguồn lấy từ AIOStreams theo đúng {t.kind === "tv" ? "tập" : "phim"} này, giữ nguyên thứ tự AIOStreams sắp xếp.
          Bản phim trong thư viện vẫn xem bằng nút “Xem phim” như thường.{pos ? ` Sẽ xem tiếp từ ${fmtTime(pos)}.` : ""}</p>
        {!res && !err && <div className="p-status static"><div className="spinner" />Đang hỏi AIOStreams… (có thể mất tới 20 giây)</div>}
        {err && <div className="notice">{err} <button className="btn small" onClick={() => setN(n + 1)}>Thử lại</button></div>}
        {res && res.state !== "ok" && (
          <div className="notice">{res.message || AIO_STATE[res.state] || "Không lấy được nguồn."}
            {(res.state === "timeout" || res.state === "upstream") && <> <button className="btn small" onClick={() => setN(n + 1)}>Thử lại</button></>}</div>
        )}
        {res && res.state === "ok" && (
          <div className="aio-list">
            {res.streams.map((s) => (
              <button key={s.id} className={"aio-item" + (s.playable ? "" : " off")} disabled={!s.playable} onClick={() => play(s)}>
                <div className="aio-name">{s.name || "Nguồn"}</div>
                <div className="aio-desc">{s.description}</div>
                <div className="aio-tags">
                  {s.playable ? <span className={"badge" + (s.direct && !s.needs_headers && res.mode === "direct" ? " ok" : "")}>{how(s)}</span>
                    : <span className="badge warn">Không hỗ trợ: {s.reason}</span>}
                  {s.size ? <span className="badge">{fmtBytes(s.size)}</span> : null}
                  {s.subs > 0 && <span className="badge">{s.subs} phụ đề kèm</span>}
                </div>
              </button>
            ))}
          </div>
        )}
      </div>
    </Modal>
  );
}

// Khám phá: phim chưa có, cloud không có nguồn -> tìm bản tải được trên AIOStreams. Chỉ TẢI VỀ thư viện, không phát thẳng.
function AioFetchModal({ t, onClose, onDone }) {
  const [season, setSeason] = useState(null);
  const [res, setRes] = useState(null);
  const [err, setErr] = useState(null);
  const [busy, setBusy] = useState(false);
  const [n, setN] = useState(0);
  useEffect(() => {
    const ac = new AbortController();
    setRes(null); setErr(null);
    api(`/api/aio/lookup?kind=${t.kind}&tmdb_id=${t.tmdb_id}${season ? "&season=" + season : ""}`, { signal: ac.signal })
      .then(setRes).catch((e) => { if (e.name !== "AbortError") setErr(e.message); });
    return () => ac.abort();
  }, [season, n]);
  const take = async (s) => {
    setBusy(true);
    try {
      await api("/api/aio/fetch", { method: "POST", body: { kind: t.kind, tmdb_id: t.tmdb_id, id: s.id, season: res && res.season, title: t.name, poster_url: t.poster } });
      toast(t.kind === "tv" ? "Đã xếp hàng tải – hệ thống đang chọn nguồn từng tập" : "Đã xếp hàng tải về thư viện");
      onDone();
    } catch (e) { toast(e.message, "error"); } finally { setBusy(false); }
  };
  return (
    <Modal onClose={onClose} wide>
      <div className="aio-src">
        <div className="row-head"><h2>Nguồn khác (AIOStreams)</h2>
          {res && res.seasons && res.seasons.length > 1 && (
            <select value={res.season} onChange={(e) => setSeason(e.target.value)}>
              {res.seasons.map((x) => <option key={x.season} value={x.season}>Phần {x.season} · {x.episodes} tập</option>)}
            </select>)}
        </div>
        <p className="muted small">5 nguồn cloud chưa có phim này. Chọn một bản để <b>tải về thư viện</b> – phim được xử lý (tên, phụ đề, poster)
          rồi mới hiện trên web, có thông báo khi xong; không phát trực tiếp từ nguồn ngoài. Bản đề xuất ưu tiên thuyết minh / phụ đề Việt, 1080p,
          dung lượng vừa phải.{t.kind === "tv" ? " Phim bộ: danh sách dưới là nguồn của tập 1 – hệ thống tự chọn cùng loại bản cho các tập còn lại." : ""}</p>
        {!res && !err && <div className="p-status static"><div className="spinner" />Đang hỏi AIOStreams… (có thể mất tới 20 giây)</div>}
        {err && <div className="notice">{err} <button className="btn small" onClick={() => setN(n + 1)}>Thử lại</button></div>}
        {res && !res.streams.length && <div className="notice">{res.message || AIO_STATE[res.state] || "Không có bản nào tải được."}
          {(res.state === "timeout" || res.state === "upstream") && <> <button className="btn small" onClick={() => setN(n + 1)}>Thử lại</button></>}</div>}
        {res && res.streams.length > 0 && (
          <div className="aio-list">
            {res.streams.map((s, i) => (
              <div key={s.id} className="aio-item">
                <div className="row gap"><div className="grow">
                  <div className="aio-name">{s.label}</div>
                  <div className="aio-desc">{s.description}</div>
                </div><button className={"btn small" + (i === 0 ? " primary" : "")} disabled={busy} onClick={() => take(s)}>Tải về thư viện</button></div>
                <div className="aio-tags">
                  {i === 0 && <span className="badge ok">Đề xuất</span>}
                  {s.vi_audio && <span className="badge ok">Thuyết minh</span>}
                  {!s.vi_audio && s.vi_sub && <span className="badge ok">Vietsub</span>}
                  {s.vi_side && <span className="badge ok">Kèm phụ đề Việt rời</span>}
                  {!s.vi_audio && !s.vi_sub && !s.vi_side && <span className="badge">Không có tiếng Việt</span>}
                  {s.ready && <span className="badge">Sẵn sàng trên debrid</span>}
                  {s.hls && <span className="badge">Luồng HLS – ghép thành MKV</span>}
                </div>
              </div>
            ))}
            {res.rejected > 0 && <p className="muted small">Đã ẩn {res.rejected} bản không hợp (ISO/3D, Dolby Vision thuần, quá nặng, chưa sẵn sàng, torrent…). Thứ tự: thuyết minh → Vietsub (trong file hoặc phụ đề rời), cùng loại thì bản hợp hệ thống hơn (H.264, SDR, 1080p, nhẹ) lên trước.</p>}
          </div>
        )}
      </div>
    </Modal>
  );
}

export function MyList() {
  useTitle("Danh sách của tôi");
  const { data, loading } = useApi("/api/watchlist");
  if (loading && !data) return <Spinner full />;
  return (
    <div className="page">
      <h1>Danh sách của tôi</h1>
      {data.items.length ? <Grid items={data.items} /> : <Empty>Chưa có phim nào. Bấm “+ Danh sách” ở trang phim để lưu lại xem sau.</Empty>}
    </div>
  );
}

export function History() {
  useTitle("Lịch sử xem");
  const { data, loading, reload } = useApi("/api/history");
  if (loading && !data) return <Spinner full />;
  const del = async (id) => { await api(`/api/history/${id}`, { method: "DELETE" }); reload(); };
  return (
    <div className="page narrow">
      <h1>Lịch sử xem</h1>
      {!data.items.length && <Empty>Bạn chưa xem phim nào.</Empty>}
      <div className="list">
        {data.items.map((it, i) => (
          <div className="list-item" key={i}>
            <Link to={`/title/${it.id}`}><Poster item={it} className="mini" /></Link>
            <div className="grow">
              <Link to={`/title/${it.id}`} className="strong">{it.name}</Link>
              <div className="muted small">{it.episode ? `Tập ${it.episode}${it.season > 1 ? ` · Phần ${it.season}` : ""} · ` : ""}{it.finished ? "Đã xem xong" : `Đến ${fmtTime(it.position)} / ${fmtTime(it.duration)}`} · {ago(it.updated_at)}</div>
              <div className="pbar inline"><div style={{ width: `${it.finished ? 100 : it.duration ? (it.position / it.duration) * 100 : 0}%` }} /></div>
            </div>
            {!it.finished && <Link className="btn small" to={`/watch/${it.id}?${it.episode_id ? "e=" + it.episode_id + "&" : ""}t=${Math.floor(it.position)}`}>Xem tiếp</Link>}
            <button className="icon-btn" onClick={() => del(it.id)} title="Xoá khỏi lịch sử"><Icon name="close" size={20} /></button>
          </div>
        ))}
      </div>
    </div>
  );
}

const REQ_STATUS = { pending: "Chờ duyệt", approved: "Đã duyệt, đang tìm", rejected: "Từ chối", available: "Đã có trên web", cleaned: "Đã dọn sau khi xem" };

const fmtLen = (s) => !s ? "" : s >= 3600 ? `${Math.floor(s / 3600)}:${String(Math.floor(s / 60) % 60).padStart(2, "0")}:${String(s % 60).padStart(2, "0")}` : `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
const YT_ACTIVE = ["pending", "approved", "downloading", "importing"];

/** Loại khi lưu video YouTube -> mục (thư mục) trên máy chủ. Chọn Âm nhạc mà tên là karaoke thì máy chủ tự xếp vào Karaoke. */
const KIND_VI = { music: "Âm nhạc", karaoke: "Karaoke", video: "Video" };
const EP_STATE = { queued: "Chờ gom", moved: "Đã gom", download: "Đang tải", done: "Đã tải", error: "Lỗi" };

// Thẻ "Phim bộ" ở trang YouTube: mọi người thấy các bộ (mở như phim bộ thường); quản trị thêm tập từ link (nguồn chính +
// nguồn thay thế YouTube/Facebook – nguồn này bị xoá thì runner tự tải nguồn kia), sửa tên tập, thêm nguồn cho tập tải lỗi.
function YtSeriesTab({ isAdmin, list }) {
  const shows = useApi("/api/titles?category=phim-bo-online&size=96");
  const [open, setOpen] = useState(null);
  const [f, setF] = useState({ url: "", alt_url: "", episode: "", name: "" });
  const [busy, setBusy] = useState(false);
  const add = async (s) => {
    setBusy(true);
    try {
      const r = await api(`/api/admin/yt/series/${s.id}/episode`, { method: "POST", body: { url: f.url, alt_url: f.alt_url || undefined, episode: f.episode || undefined, name: f.name || undefined } });
      toast(`Đang tải tập ${r.episode}: ${r.name}`); setF({ url: "", alt_url: "", episode: "", name: "" }); list.reload();
    } catch (e) { toast(e.message, "error"); }
    setBusy(false);
  };
  const edit = async (e, body) => {
    try { await api(`/api/admin/yt/series/eps/${e.id}`, { method: "POST", body }); toast("Đã lưu"); list.reload(); } catch (x) { toast(x.message, "error"); }
  };
  // sắp lại thứ tự tập (runner đổi số tập trong tên file trên Xpen) / đổi tên bộ
  const [ord, setOrd] = useState(null);   // {sid, ids}
  const order = async (s, body) => {
    try {
      const r = await api(`/api/admin/yt/series/${s.id}/order`, { method: "POST", body });
      toast(r.queued ? "Đang cập nhật trên Xpen – xong sau khoảng 1 phút" : "Không có gì thay đổi");
      setOrd(null); list.reload(); setTimeout(() => { list.reload(); shows.reload(); }, 70000);
    } catch (x) { toast(x.message, "error"); }
  };
  const move = (i, d) => { const ids = [...ord.ids]; const j = i + d; if (j < 0 || j >= ids.length) return; [ids[i], ids[j]] = [ids[j], ids[i]]; setOrd({ ...ord, ids }); };
  const items = shows.data?.items || [];
  return <div style={{ marginTop: 14 }}>
    {shows.loading && !shows.data ? <Spinner /> : items.length ? <Grid items={items} />
      : <Empty>Chưa có phim bộ nào. Quản trị: bấm “✎ Chọn video…” ở thẻ Video, chọn các tập rồi “📺 Gom thành phim bộ”.</Empty>}
    {isAdmin && list.data && list.data.items.length > 0 && <section className="search-sec">
      <h3>Quản lý phim bộ</h3>
      <div className="list">{list.data.items.map((s) => (
        <div key={s.id} className="list-item" style={{ display: "block" }}>
          <div className="row gap" style={{ alignItems: "center" }}>
            <b className="grow">{s.name}{s.year ? ` (${s.year})` : ""} · {s.episodes.length} tập</b>
            {s.title_id && <Link className="btn small" to={`/title/${s.title_id}`}>Mở</Link>}
            <button className="btn small" onClick={() => setOpen(open === s.id ? null : s.id)}>{open === s.id ? "Thu gọn" : "Tập / thêm tập"}</button>
          </div>
          {s.op && s.op.state === "queued" && <p className="muted small">⏳ Đang sắp xếp lại / đổi tên trên Xpen…</p>}
          {s.op && s.op.state === "error" && <p className="small" style={{ color: "var(--danger, #ef4444)" }}>Sắp xếp lại lỗi: {s.op.error}</p>}
          {open === s.id && ord && ord.sid === s.id && <div style={{ marginTop: 8 }}>
            <p className="muted small">Dùng ▲ ▼ đưa tập về đúng thứ tự (trên xuống = tập 1, 2, 3…) rồi bấm Lưu thứ tự. File trên Xpen được đổi số tập, lịch sử xem giữ nguyên.</p>
            {ord.ids.map((id, i) => { const e = s.episodes.find((x) => x.id === id); return <div key={id} className="row gap small" style={{ alignItems: "center", padding: "3px 0" }}>
              <span style={{ minWidth: 64 }}>Tập {i + 1}</span><span className="grow clamp2">{e.name}</span>
              <button className="btn small" disabled={!i} onClick={() => move(i, -1)}>▲</button>
              <button className="btn small" disabled={i === ord.ids.length - 1} onClick={() => move(i, 1)}>▼</button></div>; })}
            <div className="row gap" style={{ marginTop: 8 }}>
              <button className="btn small primary" onClick={() => order(s, { ids: ord.ids })}>Lưu thứ tự</button>
              <button className="btn small" onClick={() => setOrd(null)}>Huỷ</button></div>
          </div>}
          {open === s.id && !(ord && ord.sid === s.id) && <div style={{ marginTop: 8 }}>
            <div className="row gap" style={{ marginBottom: 6 }}>
              <button className="btn small" disabled={s.op?.state === "queued"} onClick={() => setOrd({ sid: s.id, ids: s.episodes.filter((e) => ["moved", "done"].includes(e.state) && e.season === (s.episodes[0] || {}).season).map((e) => e.id) })}>↕ Sắp lại thứ tự tập</button>
              <button className="btn small" disabled={s.op?.state === "queued"} onClick={() => { const n = prompt("Tên phim bộ", s.name); if (n && n.trim()) order(s, { name: n.trim() }); }}>Đổi tên bộ</button>
            </div>
            {s.episodes.map((e) => <div key={e.id} className="row gap small" style={{ alignItems: "center", padding: "3px 0" }}>
              <span style={{ minWidth: 64 }}>S{String(e.season).padStart(2, "0")}E{String(e.episode).padStart(2, "0")}</span>
              <span className="grow clamp2">{e.name}</span>
              <span className="muted">{e.src_site === "fb" ? "Facebook" : "YouTube"}{e.alt_vid ? ` + ${e.alt_site === "fb" ? "Facebook" : "YouTube"}` : ""}</span>
              <span className={"status " + (e.state === "error" ? "rejected" : ["moved", "done"].includes(e.state) ? "available" : "pending")} title={e.error || ""}>
                {EP_STATE[e.state] || e.state}{e.state === "download" && e.progress ? ` ${Math.round(e.progress)}%` : ""}</span>
              <button className="btn small" onClick={() => { const n = prompt("Tên tập", e.name || ""); if (n && n.trim()) edit(e, { name: n.trim() }); }}>Sửa tên</button>
              {e.state === "error" && <button className="btn small" title={e.error || ""} onClick={() => { const u = prompt("Link nguồn thay thế (YouTube hoặc Facebook) cho tập này:"); if (u && u.trim()) edit(e, { alt_url: u.trim() }); }}>+ Nguồn thay thế</button>}
            </div>)}
            <div className="row gap" style={{ flexWrap: "wrap", marginTop: 10 }}>
              <input className="grow" placeholder="Link tập (YouTube hoặc Facebook)" value={f.url} onChange={(e) => setF({ ...f, url: e.target.value })} />
              <input className="grow" placeholder="Link nguồn thay thế (không bắt buộc)" value={f.alt_url} onChange={(e) => setF({ ...f, alt_url: e.target.value })} />
              <input style={{ width: 80 }} placeholder="Tập số" inputMode="numeric" value={f.episode} onChange={(e) => setF({ ...f, episode: e.target.value.replace(/\D/g, "") })} />
              <input className="grow" placeholder="Tên tập (không bắt buộc)" value={f.name} onChange={(e) => setF({ ...f, name: e.target.value })} />
              <button className="btn small primary" disabled={busy || !f.url.trim()} onClick={() => add(s)}>{busy ? "Đang đọc link…" : "➕ Thêm tập"}</button>
            </div>
            <p className="muted small">Tập bị xoá ở nền tảng này: dán link ở nền tảng kia vào “nguồn thay thế” – nguồn chính lỗi thì máy chủ tự tải nguồn thay thế. Chỉ giữ 1 bản.</p>
          </div>}
        </div>))}</div>
    </section>}
  </div>;
}

/** YouTube & Âm nhạc: tìm trong thư viện trước, chưa có thì tìm YouTube -> ▶ Phát (tạm, không lưu) hoặc 💾 Lưu lại (tải về).
 *  Phát = phát thẳng từ YouTube (không tải về). Lưu lại = tải về máy chủ, chỉ khi quản trị duyệt. */
// mục Video nhận video tới 24 giờ (phim tổng hợp nhiều mùa), Âm nhạc/Karaoke dưới 4 giờ
const tooLong = (it, kind) => it.too_long || (it.long && kind !== "video");

export function YouTube() {
  useTitle("YouTube");
  const { query } = useLocation();
  const [q, setQ] = useState(query.get("q") || "");
  const [kind, setKind] = useState(KIND_VI[query.get("kind")] ? query.get("kind") : "music");
  const dq = useDebounced(q, 600);
  const [lib, setLib] = useState(null);
  const [res, setRes] = useState(null);
  const [err, setErr] = useState(null);
  const [busy, setBusy] = useState(false);
  const mine = useApi("/api/yt/requests");
  const [cat, setCat] = useState("");
  const [chan, setChan] = useState("");
  const [lim, setLim] = useState(120);   // số video đang hiện; "Xem thêm" tăng dần
  useEffect(() => setLim(120), [cat, chan]);
  const all = useApi(`/api/search?yt=1&cat=${cat === "phim-bo" ? "" : cat}&channel=${encodeURIComponent(chan)}&limit=${lim}`);   // video đã tải về (mới nhất trước)
  const total = all.data?.total ?? all.data?.items.length ?? 0;
  const chans = all.data?.channels || [];
  const me = useUser();
  const staff = me && ["admin", "editor"].includes(me.role);
  const isAdmin = me && me.role === "admin";
  const [sel, setSel] = useState(null);   // chế độ chọn video để xoá (chỉ admin): Set mã title
  const delSel = async () => {
    const list = (all.data?.items || []).filter((it) => sel.has(it.id));
    if (!list.length) return;
    const names = list.slice(0, 5).map((it) => "• " + (it.title || it.name)).join("\n") + (list.length > 5 ? `\n… và ${list.length - 5} video khác` : "");
    if (!confirm(`Xoá ${list.length} video đã tải về?\n\n${names}\n\nVideo ẩn ngay khỏi web/app, thư mục chuyển vào thùng rác trên Xpen – khôi phục được trong 7 ngày (Quản trị → Yêu cầu → Thùng rác YouTube).`)) return;
    try {
      const r = await api("/api/admin/yt/delete", { method: "POST", body: { ids: list.map((it) => it.id) } });
      toast(`Đã xoá ${r.n} video`); setSel(null); all.reload();
    } catch (e) { toast(e.message, "error"); }
  };
  // gom video đã chọn thành các tập của một phim bộ (mới hoặc có sẵn)
  const [gat, setGat] = useState(null);
  const seriesList = useApi(isAdmin ? "/api/admin/yt/series" : null);
  const gatherSel = async () => {
    const ids = [...sel];
    try {
      const r = await api("/api/admin/yt/series", { method: "POST", body: { ids, series_id: gat.series_id || undefined, name: gat.name.trim() || undefined } });
      toast(`Đang gom ${r.episodes.length} tập (${r.episodes.map((e) => e.episode).join(", ")}) – xong sau khoảng 1 phút, xem ở thẻ Phim bộ`);
      setGat(null); setSel(null); seriesList.reload(); setTimeout(() => all.reload(), 60000);
    } catch (e) { toast(e.message, "error"); }
  };
  // chuyển video đã chọn sang mục khác (tải nhầm mục): runner đổi tên thư mục trên Xpen, giữ lịch sử xem
  const moveSel = async (to) => {
    const list = (all.data?.items || []).filter((it) => sel.has(it.id));
    if (!list.length || !to) return;
    if (!confirm(`Chuyển ${list.length} video sang mục ${KIND_VI[to]}?\nThư mục video trên Xpen được đổi sang Media/${{ music: "Am-Nhac", karaoke: "Karaoke", video: "Video" }[to]}/ (không chép, không xoá). Video đã ở đúng mục sẽ bỏ qua.`)) return;
    try {
      const r = await api("/api/admin/yt/move", { method: "POST", body: { ids: list.map((it) => it.id), kind: to } });
      toast(`Đang chuyển ${r.n} video sang ${KIND_VI[to]} – xong sau khoảng 1 phút` + (r.same ? ` · ${r.same} video đã ở mục này` : ""));
      setSel(null); setTimeout(() => all.reload(), 60000);
    } catch (e) { toast(e.message, "error"); }
  };
  useEffect(() => {
    const t = dq.trim();
    if (!t) { setRes(null); setLib(null); setErr(null); return; }
    let live = true;
    setBusy(true); setErr(null);
    navigate(`/youtube?q=${encodeURIComponent(t)}&kind=${kind}`, { replace: true });
    const isLink = /youtu\.?be|^[\w-]{11}$/.test(t);
    if (!isLink) api("/api/search?yt=1&q=" + encodeURIComponent(t)).then((d) => live && setLib(d.items || [])).catch(() => live && setLib([]));
    else setLib([]);
    api(`/api/yt/search?q=${encodeURIComponent(t)}`).then((d) => live && setRes(d)).catch((e) => live && setErr(e.message)).finally(() => live && setBusy(false));
    return () => { live = false; };
  }, [dq]);
  const items = mine.data?.items || [];
  const asked = new Map(items.filter((r) => YT_ACTIVE.includes(r.status)).map((r) => [r.yt_id, r]));
  const play = (it) => navigate(`/watch/yt?v=${it.yt_id}&title=${encodeURIComponent(it.title || "")}&ch=${encodeURIComponent(it.channel || "")}&d=${it.duration || ""}`);
  const save = async (it) => {
    try {
      const r = await api("/api/yt/requests", { method: "POST", body: { kind, yt_id: it.yt_id, title: it.title, channel: it.channel, duration: it.duration, live: it.live, ai: it.ai || undefined, thumb: it.site === "fb" ? it.thumb : undefined, self_approve: staff || undefined } });
      toast(r.auto ? "Đang tải về – lát nữa có trong thư viện" : "Đã gửi – chờ quản trị duyệt"); mine.reload();
    } catch (e) { toast(e.message, "error"); }
  };
  const ytItem = (it) => {
              const a = asked.get(it.yt_id);
              return (
                <div className="list-item yt-item" key={it.yt_id}>
                  <img className="yt-thumb" src={it.thumb} alt="" loading="lazy" onClick={() => !it.live && !tooLong(it, kind) && (it.available ? navigate(it.series ? `/title/${it.available}` : `/watch/${it.available}`) : it.site !== "fb" && play(it))} />
                  <div className="grow"><div className="strong clamp2">{it.title}</div>
                    <div className="muted small">{it.channel}{it.official && <span className="tag-real" title="Kênh chính thức / đã xác minh"> ✓</span>}{it.duration ? ` · ${fmtLen(it.duration)}` : ""}{it.live ? " · Đang phát trực tiếp" : ""}</div>
                    {(it.ai || it.ai_channel) && <span className="tag-ai" title={it.ai ? `Có chữ “${it.ai}” trong tên/mô tả` : "Kênh này có đăng nhạc AI"}>{it.ai ? "Có thể là nhạc AI" : "Kênh có nhạc AI"}</span>}</div>
                  <div className="row gap yt-acts">
                    {it.available ? <Link className="btn small primary" to={it.series ? `/title/${it.available}` : `/watch/${it.available}`}>▶ Phát</Link>
                      : it.live ? <span className="status rejected">Trực tiếp</span>
                      : tooLong(it, kind) ? <span className="status rejected" title={kind === "video" ? "Chỉ nhận video dưới 24 giờ" : "Âm nhạc/Karaoke chỉ nhận video dưới 4 giờ – chọn mục Video để lưu video dài"}>Quá dài</span>
                      : it.site === "fb" ? <span className="status" title="Video Facebook: lưu về máy chủ rồi xem (chưa phát tạm được)">Facebook</span>
                      : <button className="btn small primary" onClick={() => play(it)}>▶ Phát</button>}
                    {it.available ? <span className="status available">{it.series ? "Trong phim bộ" : "Đã lưu"}</span>
                      : a || it.requested ? <span className="status pending">{a ? a.status_vi : "Đã có người lưu"}</span>
                      : it.skip === "blocked" ? <span className="status rejected" title="YouTube chặn video này ở Việt Nam (khiếu nại bản quyền) – không tải được">Bị chặn</span>
                      : it.skip === "deleted" && !staff ? <span className="status rejected" title="Quản trị đã xoá video này (tải nhầm)">Đã xoá</span>
                      : !it.live && !tooLong(it, kind) && <button className="btn small" onClick={() => save(it)} title={"Lưu vào " + KIND_VI[kind]}>💾 Lưu lại</button>}
                  </div>
                </div>
              );
  };
  const chanVids = useApi(chan && !dq.trim() ? `/api/yt/channel?channel=${encodeURIComponent(chan)}` : null);
  const [pl, setPl] = useState(null);          // danh sách phát đang mở trong trang kênh
  const [vsort, setVsort] = useState("new");   // video của kênh: mới nhất | phổ biến
  useEffect(() => { setPl(null); }, [chan]);
  const plVids = useApi(pl && chan ? `/api/yt/playlist?id=${pl.id}&channel=${encodeURIComponent(chan)}` : null);
  const cInfo = chanVids.data?.info || {};
  const cVids = (chanVids.data?.items || []).slice().sort((a, b) => vsort === "popular" ? (b.views || 0) - (a.views || 0) : 0);
  const fmtN = (v) => v >= 1e6 ? `${(v / 1e6).toLocaleString("vi", { maximumFractionDigits: 1 })} Tr` : v >= 1e3 ? `${(v / 1e3).toLocaleString("vi", { maximumFractionDigits: 1 })} N` : `${v}`;
  // lưu cả danh sách phát: p = {id, title}; ch = kênh ("" = link dán vào, máy chủ tự lấy kênh); done = tải lại danh sách
  const savePl = async (p, ch, n, gb, done) => {
    if (!confirm(`Lưu ${n} video chưa có của danh sách "${p.title}" vào ${KIND_VI[kind]}?\nƯớc tính ~${gb.toFixed(1)} GB. ${staff ? "Bạn là quản trị: tải luôn." : "Quản trị duyệt 1 lần cho cả danh sách."}`)) return;
    try {
      const r = await api("/api/yt/playlist/save", { method: "POST", body: { id: p.id, channel: ch, kind, title: p.title, self_approve: staff || undefined } });
      toast((r.auto ? `Đang tải ${r.n} video` : `Đã gửi – chờ quản trị duyệt ${r.n} video`) + (r.remaining ? ` · còn ${r.remaining} video, bấm "Lưu tiếp" sau` : "")
        + (r.series ? " · mục Video: lưu thành phim bộ (1 thư mục) – tập bị chặn/xoá xem ở thẻ Phim bộ để dán link Facebook thay thế" : ""));
      mine.reload(); done && done();
    } catch (e) { toast(e.message, "error"); }
  };
  // lưu MỌI danh sách phát của kênh: máy chủ gom video (bỏ trùng / đã có) thành 1 lô, duyệt 1 lần
  const [allPlBusy, setAllPlBusy] = useState(false);
  const saveAllPl = async () => {
    const n = chanVids.data?.playlists?.length || 0;
    if (!confirm(`Lưu toàn bộ video trong ${n} danh sách phát của kênh "${chan}" vào ${KIND_VI[kind]}?\nVideo đã có / đang chờ sẽ bỏ qua. ${staff ? "Bạn là quản trị: tải luôn." : "Quản trị duyệt 1 lần cho cả lô."}`)) return;
    setAllPlBusy(true);
    try {
      const r = await api("/api/yt/channel/save-playlists", { method: "POST", body: { channel: chan, kind, self_approve: staff || undefined } });
      toast((r.auto ? `Đang tải ${r.n} video` : `Đã gửi – chờ quản trị duyệt ${r.n} video`) + ` (~${r.gb} GB)`
        + (r.skipped ? ` · bỏ qua ${r.skipped} video đã có/đang chờ` : "") + (r.remaining ? ` · còn ${r.remaining} video, bấm lại sau để lưu tiếp` : "")
        + (r.unread ? ` · ${r.unread} danh sách đọc chưa xong, bấm lại sau ít phút` : ""));
      mine.reload();
    } catch (e) { toast(e.message, "error"); }
    setAllPlBusy(false);
  };
  // lưu MỌI video (tab Video) của kênh thành 1 lô; > MAX_BATCH video thì bấm lại "Lưu tiếp"
  const [allVidBusy, setAllVidBusy] = useState(false);
  const saveAllVids = async (n, gb) => {
    if (!confirm(`Lưu ${n} video của kênh "${chan}" vào ${KIND_VI[kind]} (~${gb.toFixed(1)} GB)?\nVideo đã có / đang chờ sẽ bỏ qua. ${staff ? "Bạn là quản trị: tải luôn." : "Quản trị duyệt 1 lần cho cả lô."}`)) return;
    setAllVidBusy(true);
    try {
      const r = await api("/api/yt/channel/save-videos", { method: "POST", body: { channel: chan, kind, self_approve: staff || undefined } });
      toast((r.auto ? `Đang tải ${r.n} video` : `Đã gửi – chờ quản trị duyệt ${r.n} video`) + ` (~${r.gb} GB)`
        + (r.skipped ? ` · bỏ qua ${r.skipped} video đã có/đang chờ` : "") + (r.remaining ? ` · còn ${r.remaining} video, bấm "Lưu tiếp" sau` : ""));
      mine.reload(); chanVids.reload();
    } catch (e) { toast(e.message, "error"); }
    setAllVidBusy(false);
  };
  const MAX_BATCH = 1000;   // khớp máy chủ: mỗi lần lưu tối đa ngần này video, phần còn lại "Lưu tiếp"
  // khối "Lưu cả danh sách": tiến độ (đã có / đang chờ) + nút lưu (lần sau thành "Lưu tiếp" phần còn lại)
  const plSave = (list, p, ch, done) => {
    const have = list.filter((it) => it.available).length;
    const queued = list.filter((it) => !it.available && (it.requested || asked.get(it.yt_id))).length;
    const todo = list.filter((it) => !it.available && !it.requested && !asked.get(it.yt_id) && !it.live && !tooLong(it, kind) && !it.skip);
    const batch = todo.slice(0, MAX_BATCH);
    const gb = batch.reduce((a, it) => a + (it.duration || 0), 0) / 60 * 12 / 1000;
    const started = have + queued > 0;
    return <>
      {started && <span className="muted small">Đã có {have}/{list.length}{queued ? ` · đang chờ tải ${queued}` : ""}</span>}
      {batch.length > 0 && <button className="btn small primary" onClick={() => savePl(p, ch, batch.length, gb, done)}>
        💾 {started ? `Lưu tiếp ${batch.length} video` : `Lưu cả danh sách (${batch.length} video)`}
        {todo.length > batch.length ? ` · ${todo.length - batch.length} video để đợt sau` : started ? " còn lại" : ""}</button>}
    </>;
  };
  const cancel = async (r) => {
    try { await api(`/api/yt/requests/${r.id}`, { method: "DELETE" }); mine.reload(); } catch (e) { toast(e.message, "error"); }
  };
  return (
    <div className="page narrow">
      <h1 className="nav-yt"><svg viewBox="0 0 28 20" width="34" height="24" aria-hidden="true"><rect width="28" height="20" rx="5" fill="#ff0033"/><path d="M11 5.5v9l8-4.5z" fill="#fff"/></svg>YouTube</h1>
      <p className="muted">Tìm bài hát hoặc video: có sẵn trên web thì phát luôn, chưa có thì tìm trên YouTube – bấm <b>Phát</b> để nghe ngay,
        hoặc <b>Lưu lại</b> để xin tải về máy chủ (quản trị duyệt xong mới tải) – nghe lại nhanh hơn, cả trên TV, điện thoại.</p>
      <div className="row gap">
        <div className="tabs">{Object.entries(KIND_VI).map(([k, l]) => <button key={k} className={kind === k ? "on" : ""} onClick={() => setKind(k)} title="Lưu vào mục này">{l}</button>)}</div>
        <input className="grow" autoFocus placeholder={kind === "video" ? "Tìm video… hoặc dán link YouTube / Facebook" : kind === "karaoke" ? "Tên bài karaoke, tone nam/nữ… hoặc dán link YouTube" : "Tên bài hát, ca sĩ… hoặc dán link YouTube"} value={q} onChange={(e) => setQ(e.target.value)} />
      </div>
      {lib && lib.length > 0 && (
        <section className="search-sec"><h2>Đã lưu trên web</h2><Grid items={lib.slice(0, 12)} /></section>
      )}
      {busy && <Spinner />}
      {err && <div className="card-box"><p>{err}</p></div>}
      {res && !busy && (
        <section className="search-sec">
          {res.playlist ? <div className="row gap" style={{ flexWrap: "wrap" }}>
            <h2 style={{ margin: 0 }}>☰ {res.playlist.title}</h2>
            <span className="muted small">{res.playlist.channel} · {res.playlist.count} video</span>
            {plSave(res.items, res.playlist, "", () => api(`/api/yt/search?q=${encodeURIComponent(dq.trim())}`).then(setRes).catch(() => {}))}
          </div> : <h2>{res.site === "fb" ? "Trên Facebook" : "Trên YouTube"}</h2>}
          <div className="list">
            {res.items.map(ytItem)}
            {!res.items.length && <Empty>Không tìm thấy trên YouTube.</Empty>}
            {res.items.some((x) => x.ai) && <p className="muted small">Ưu tiên ca sĩ thể hiện thật: bài có dấu hiệu nhạc AI (Suno, “ca sĩ AI”…) được xếp cuối danh sách.</p>}
          </div>
        </section>
      )}
      {!dq.trim() && <>
        <div className="yt-head">
          <h2>Đã tải về{all.data ? ` (${total})` : ""}</h2>
          <div className="tabs">{[["", "Tất cả"], ["am-nhac", "Âm nhạc"], ["karaoke", "Karaoke"], ["youtube-video", "Video"], ["phim-bo", "Phim bộ"]].map(([k, l]) =>
            <button key={k} className={cat === k ? "on" : ""} onClick={() => { setCat(k); setChan(""); }}>{l}</button>)}</div>
          {chans.length > 0 && <select value={chan} onChange={(e) => setChan(e.target.value)} title="Lọc theo kênh YouTube">
            <option value="">Mọi kênh ({chans.length})</option>
            {chans.map((c) => <option key={c.name} value={c.name}>{c.name} ({c.n})</option>)}
          </select>}
          {cat !== "phim-bo" && isAdmin && all.data && all.data.items.length > 0 && (sel
            ? <div className="row gap sel-bar">
                <span className="small">Đã chọn {sel.size}</span>
                <button className="btn small" onClick={() => setSel(sel.size === all.data.items.length ? new Set() : new Set(all.data.items.map((it) => it.id)))}>
                  {sel.size === all.data.items.length ? "Bỏ chọn hết" : `Chọn hết ${all.data.items.length} video đang hiện`}</button>
                <select value="" disabled={!sel.size} onChange={(e) => moveSel(e.target.value)} title="Chuyển video đã chọn sang mục khác (tải nhầm mục)">
                  <option value="">↪ Chuyển {sel.size || ""} video sang…</option>
                  {Object.entries(KIND_VI).map(([k, l]) => <option key={k} value={k}>{l}</option>)}
                </select>
                <button className="btn small" disabled={!sel.size} onClick={() => setGat({ series_id: "", name: "" })} title="Gom các video đã chọn thành các tập của một phim bộ">📺 Gom thành phim bộ…</button>
                <button className="btn small danger" disabled={!sel.size} onClick={delSel}>🗑 Xoá {sel.size || ""} video</button>
                <button className="btn small" onClick={() => setSel(null)}>Xong</button>
              </div>
            : <button className="btn small" title="Chọn video tải nhầm để xoá hoặc chuyển sang mục khác" onClick={() => setSel(new Set())}>✎ Chọn video (xoá / chuyển mục)…</button>)}
        </div>
        {sel && gat && <div className="card-box row gap" style={{ flexWrap: "wrap", alignItems: "center" }}>
          <b>Gom {sel.size} video thành tập của</b>
          <select value={gat.series_id} onChange={(e) => setGat({ ...gat, series_id: e.target.value })}>
            <option value="">➕ Phim bộ mới…</option>
            {(seriesList.data?.items || []).map((x) => <option key={x.id} value={x.id}>{x.name} ({x.episodes.length} tập)</option>)}
          </select>
          {!gat.series_id && <input placeholder="Tên phim bộ" value={gat.name} onChange={(e) => setGat({ ...gat, name: e.target.value })} maxLength={120} />}
          <button className="btn small primary" disabled={!sel.size || (!gat.series_id && !gat.name.trim())} onClick={gatherSel}>Gom</button>
          <button className="btn small" onClick={() => setGat(null)}>Huỷ</button>
          <span className="muted small grow">Số tập lấy theo “Tập N” trong tên video, không có thì xếp nối tiếp. File video được đổi tên vào thư mục
            Media/Phim-Bo/&lt;tên bộ&gt;/ trên Xpen (không chép, không xoá) – xem dạng phim bộ trên web, điện thoại, TV.</span>
        </div>}
        {sel && <p className="muted small">Bấm vào video để chọn / bỏ chọn, rồi bấm <b>Xoá</b>, <b>Chuyển sang</b> mục khác hoặc <b>Gom thành phim bộ</b>.</p>}
        {cat === "phim-bo" ? <YtSeriesTab isAdmin={isAdmin} list={seriesList} />
          : all.loading && !all.data ? <Spinner /> : all.data && !all.data.items.length ? <Empty>Chưa có video nào được tải về.</Empty>
          : all.data && <div style={{ marginTop: 14 }}>{sel ? <SelGrid items={all.data.items} sel={sel} setSel={setSel} /> : <Grid items={all.data.items} />}
            <p className="muted small" style={{ marginTop: 14, textAlign: "center" }}>Đang hiện {all.data.items.length}/{total} video
              {total > all.data.items.length && <> · <button className="btn small" disabled={all.loading} onClick={() => setLim(lim + 240)}>
                {all.loading ? "Đang tải…" : `Xem thêm ${Math.min(240, total - all.data.items.length)} video`}</button></>}</p></div>}
      </>}
      {chan && !dq.trim() && <section className="search-sec yt-channel">
        {cInfo.banner && <img className="yt-banner" src={cInfo.banner} alt="" />}
        <div className="row gap yt-chead">
          {cInfo.avatar && <img className="yt-avatar" src={cInfo.avatar} alt="" />}
          <div><h2 style={{ margin: 0 }}>{cInfo.name || chan}</h2>
            <div className="muted small">{[cInfo.handle, cInfo.followers != null && `${fmtN(cInfo.followers)} người đăng ký`, chanVids.data && `${chanVids.data.items.length} video`].filter(Boolean).join(" · ")}</div></div>
        </div>
        {chanVids.loading && !chanVids.data ? <><Spinner /><p className="muted small">Đang lấy video và danh sách phát của kênh từ YouTube…</p></>
          : chanVids.error ? <div className="card-box"><p>{chanVids.error.message}</p></div>
          : chanVids.data && <>
            {chanVids.data.playlists.length > 0 && <>
              <div className="row gap" style={{ alignItems: "center" }}><h3 style={{ margin: 0 }}>Danh sách phát ({chanVids.data.playlists.length})</h3>
                <button className="btn small primary" disabled={allPlBusy} onClick={saveAllPl}>{allPlBusy ? "Đang đọc các danh sách…" : "💾 Lưu tất cả danh sách phát"}</button></div>
              <div className="yt-pls">{chanVids.data.playlists.map((p) => (
                <button key={p.id} className={"yt-pl" + (pl && pl.id === p.id ? " on" : "")} onClick={() => setPl(pl && pl.id === p.id ? null : p)}>
                  <span className="yt-pl-img"><img src={p.thumb} alt="" loading="lazy" /><span>{p.type === "course" ? "🎓" : "☰"} {p.count != null ? `${p.count} video` : ""}</span></span>
                  <span className="clamp2">{p.title}</span>
                </button>))}</div>
            </>}
            {pl ? <>
              <div className="row gap" style={{ marginTop: 18 }}><h3 style={{ margin: 0 }}>{pl.type === "course" ? "Khoá học" : "Danh sách phát"}: {pl.title}</h3>
                <button className="btn small" onClick={() => setPl(null)}>← Video của kênh</button>
                {plVids.data && plSave(plVids.data.items, pl, chan, plVids.reload)}</div>
              {plVids.loading && !plVids.data ? <Spinner /> : plVids.error ? <div className="card-box"><p>{plVids.error.message}</p></div>
                : plVids.data && <div className="list">{plVids.data.items.map(ytItem)}</div>}
            </> : <>
              <div className="row gap" style={{ marginTop: 18 }}><h3 style={{ margin: 0 }}>Video ({chanVids.data.items.length})</h3>
                <div className="tabs">{[["new", "Mới nhất"], ["popular", "Phổ biến"]].map(([k, l]) => <button key={k} className={vsort === k ? "on" : ""} onClick={() => setVsort(k)}>{l}</button>)}</div>
                {(() => {
                  const list = chanVids.data.items;
                  const have = list.filter((it) => it.available).length;
                  const queued = list.filter((it) => !it.available && (it.requested || asked.get(it.yt_id))).length;
                  const todo = list.filter((it) => !it.available && !it.requested && !asked.get(it.yt_id) && !it.live && !tooLong(it, kind) && !it.skip);
                  const batch = todo.slice(0, MAX_BATCH);
                  const gb = batch.reduce((a, it) => a + (it.duration || 0), 0) / 60 * 12 / 1000;
                  const started = have + queued > 0;
                  return <>
                    {started && <span className="muted small">Đã có {have}/{list.length}{queued ? ` · đang chờ tải ${queued}` : ""}</span>}
                    {batch.length > 0 && <button className="btn small primary" disabled={allVidBusy} onClick={() => saveAllVids(batch.length, gb)}>
                      {allVidBusy ? "Đang lưu…" : `💾 ${started ? "Lưu tiếp" : "Lưu tất cả"} ${batch.length} video của kênh`}
                      {todo.length > batch.length ? ` · ${todo.length - batch.length} video để đợt sau` : ""}</button>}
                  </>;
                })()}</div>
              <div className="list">{cVids.map(ytItem)}{!cVids.length && <Empty>Kênh chưa có video nào.</Empty>}</div>
            </>}
          </>}
      </section>}
      {(items.some((r) => r.status !== "ready") || (mine.data?.batches || []).length > 0) && <h2>Yêu cầu lưu của bạn</h2>}
      <div className="list">
        {(mine.data?.batches || []).map((b) => {
          const c = b.counts || {}, ok = c.ready || 0, wait = (c.pending || 0) + (c.approved || 0) + (c.downloading || 0) + (c.importing || 0);
          return (
            <div className="list-item" key={"b" + b.id}>
              <div className="grow"><div className="strong clamp2">☰ {b.title}</div>
                <div className="muted small">{KIND_VI[b.kind] || b.kind} · {b.channel} · {ago(b.created_at)} ·
                  {c.pending ? ` chờ duyệt ${c.pending} video` : ` đã tải ${ok}/${b.n}`}{wait && !c.pending ? ` · còn ${wait}` : ""}{c.error ? ` · lỗi ${c.error}` : ""}
                  {b.stopped_by ? ` · đã dừng (${b.stopped_by})` : ""}</div>
                {!c.pending && wait > 0 && <div className="pbar" style={{ position: "relative", marginTop: 6 }}><div style={{ width: `${100 * ok / b.n}%` }} /></div>}</div>
              <span className={"status " + (c.pending ? "pending" : wait ? "approved" : "available")}>{c.pending ? "Chờ duyệt" : wait ? "Đang tải" : "Xong"}</span>
            </div>);
        })}
        {items.filter((r) => r.status !== "ready").map((r) => (
          <div className="list-item yt-item" key={r.id}>
            <img className="yt-thumb" src={r.thumb} alt="" loading="lazy" />
            <div className="grow"><div className="strong clamp2">{r.title}</div>
              <div className="muted small">{KIND_VI[r.kind] || r.kind}{r.channel ? " · " + r.channel : ""} · {ago(r.created_at)}{r.status === "error" && r.error ? ` · ${r.error}` : ""}</div></div>
            {r.status === "ready" && r.title_id ? <Link className="btn small primary" to={`/watch/${r.title_id}`}>▶ Phát</Link>
              : <span className={"status " + ({ ready: "available", downloading: "approved", importing: "approved", error: "rejected" }[r.status] || r.status)}>
                  {r.status_vi}{r.status === "downloading" && r.progress ? ` ${Math.round(r.progress)}%` : ""}</span>}
            {r.status === "pending" && <button className="btn small" onClick={() => cancel(r)}>Huỷ</button>}
          </div>
        ))}
      </div>
    </div>
  );
}

/** Lưới video có chọn (xoá video tải nhầm): bấm thẻ = chọn/bỏ chọn, không mở video. */
function SelGrid({ items, sel, setSel }) {
  return <div className="grid yt-grid sel-grid">{items.map((it) => {
    const on = sel.has(it.id);
    const flip = (e) => { e.preventDefault(); e.stopPropagation(); const n = new Set(sel); on ? n.delete(it.id) : n.add(it.id); setSel(n); };
    return <div key={it.id} className={"sel-card" + (on ? " on" : "")} onClickCapture={flip}>
      <Card item={it} /><span className="sel-tick">{on ? "✓" : ""}</span></div>;
  })}</div>;
}

export function Requests() {
  useTitle("Yêu cầu phim");
  const { query } = useLocation();
  const [q, setQ] = useState(query.get("q") || "");
  const [kind, setKind] = useState("movie");
  const dq = useDebounced(q, 400);
  const [res, setRes] = useState(null);
  const [err, setErr] = useState(null);
  const mine = useApi("/api/requests");
  const [manual, setManual] = useState("");
  const yt = false;
  useEffect(() => {
    if (yt || !dq.trim()) { setRes(null); return; }
    setErr(null);
    api(`/api/requests/search?kind=${kind}&q=${encodeURIComponent(dq)}`).then(setRes).catch((e) => setErr(e.message));
  }, [dq, kind]);
  const ask = async (body) => {
    try { await api("/api/requests", { method: "POST", body }); toast("Đã gửi yêu cầu"); mine.reload(); } catch (e) { toast(e.message, "error"); }
  };
  // phim đã yêu cầu (chờ duyệt/đang tìm) -> không hiện nút "Yêu cầu" nữa
  const asked = new Set((mine.data?.items || []).filter((r) => ["pending", "approved"].includes(r.status) && r.tmdb_id).map((r) => r.tmdb_id));
  const askedName = new Set((mine.data?.items || []).filter((r) => ["pending", "approved"].includes(r.status)).map((r) => r.title.toLowerCase()));
  return (
    <div className="page narrow">
      <h1>Yêu cầu phim</h1>
      <p className="muted">{yt ? "Tìm trên YouTube, chọn video và gửi yêu cầu – quản trị duyệt xong máy chủ sẽ tải về để xem trên web và các app."
        : "Tìm phim chưa có trên web và gửi yêu cầu cho quản trị viên."}</p>
      <div className="row gap">
        <div className="tabs">{[["movie", "Phim lẻ"], ["tv", "Phim bộ"]].map(([k, l]) => <button key={k} className={kind === k ? "on" : ""} onClick={() => setKind(k)}>{l}</button>)}</div>
        {!yt && <input className="grow" placeholder="Tên phim…" value={q} onChange={(e) => setQ(e.target.value)} />}
      </div>
      <p className="muted small">Muốn nghe nhạc / xem video YouTube? <Link to="/youtube">Vào mục YouTube</Link>.</p>
      {!yt && err && (
        <div className="card-box">
          <p>{err}. Bạn vẫn có thể gửi tên phim:</p>
          <div className="row gap"><input className="grow" value={manual || q} onChange={(e) => setManual(e.target.value)} />
            <button className="btn primary" onClick={() => ask({ title: manual || q, kind })}>Gửi</button></div>
        </div>
      )}
      {!yt && res && (
        <div className="list">
          {res.items.map((it) => (
            <div className="list-item" key={it.tmdb_id}>
              {it.poster_url ? <img className="poster mini" src={it.poster_url} alt="" /> : <div className="poster mini ph" />}
              <div className="grow"><div className="strong">{it.title} {it.year && <span className="muted">({it.year})</span>}</div><div className="muted small clamp2">{it.overview}</div></div>
              {it.available ? <Link className="btn small" to={`/title/${it.available}`}>Đã có – Xem</Link>
                : asked.has(it.tmdb_id) ? <span className="status pending">Đã yêu cầu</span>
                : <button className="btn small primary" title={it.cleaned ? "Phim đã được dọn khỏi máy chủ sau khi xem xong để tiết kiệm chỗ – yêu cầu để tải lại" : undefined}
                    onClick={() => ask({ kind, tmdb_id: it.tmdb_id, title: it.title, year: it.year, poster_url: it.poster_url })}>{it.cleaned ? "Yêu cầu lại" : "Yêu cầu"}</button>}
            </div>
          ))}
          {!res.items.length && <Empty>Không tìm thấy trên TMDB.</Empty>}
          {dq.trim() && (
            <div className="list-item">
              <div className="poster mini ph" />
              <div className="grow"><div className="strong">Gửi yêu cầu theo tên "{dq.trim()}"</div>
                <div className="muted small">{res.items.length ? "Không thấy đúng phim ở trên? Gửi tên để quản trị tìm." : "Không có trên TMDB – quản trị sẽ tự tìm theo tên này."}</div></div>
              {askedName.has(dq.trim().toLowerCase()) ? <span className="status pending">Đã yêu cầu</span>
                : <button className="btn small primary" onClick={() => ask({ kind, title: dq.trim() })}>Gửi</button>}
            </div>
          )}
        </div>
      )}
      {!yt && <><h2>Yêu cầu của tôi</h2>
      {mine.data && !mine.data.items.length && <Empty>Chưa có yêu cầu nào.</Empty>}
      <div className="list">
        {mine.data && mine.data.items.map((r) => (
          <div className="list-item" key={r.id}>
            {r.poster_url ? <img className="poster mini" src={r.poster_url} alt="" /> : <div className="poster mini ph" />}
            <div className="grow"><div className="strong">{r.title} {r.year && <span className="muted">({r.year})</span>}</div><div className="muted small">{ago(r.created_at)}</div></div>
            {r.status === "available" && r.title_id
              ? <Link className="btn small primary" to={`/title/${r.title_id}`}>Xem ngay</Link>
              : r.status === "cleaned" && r.tmdb_id && !asked.has(r.tmdb_id)
              ? <><span className="status rejected" title="Phim đã được dọn khỏi máy chủ sau khi mọi người xem xong, để tiết kiệm chỗ">{REQ_STATUS.cleaned}</span>
                  <button className="btn small" onClick={() => ask({ kind: r.kind, tmdb_id: r.tmdb_id, title: r.title, year: r.year, poster_url: r.poster_url })}>Yêu cầu lại</button></>
              : <span className={"status " + r.status}>{REQ_STATUS[r.status]}</span>}
          </div>
        ))}
      </div></>}
    </div>
  );
}

export { Card };

// "Đang hot trên các nền tảng" – xem tất cả, lọc theo nền tảng
export function Hot() {
  useTitle("Đang hot trên các nền tảng");
  const { query } = useLocation();
  const pf = query.get("p") || "";
  const [onlyHave, setOnlyHave] = useState(false);
  const { data, loading, error, reload } = useApi("/api/hot");
  if (loading && !data) return <Spinner full />;
  if (error) return <ErrorBox error={error} retry={reload} />;
  const secs = data.sections
    .filter((s) => !pf || s.platform === pf)
    .map((s) => ({ ...s, items: onlyHave ? s.items.filter((i) => !i.external) : s.items }))
    .filter((s) => s.items.length);
  const go = (p) => navigate(p ? `/hot?p=${encodeURIComponent(p)}` : "/hot");
  return (
    <div className="page">
      <h1>Đang hot trên các nền tảng</h1>
      <p className="muted small">Netflix: Top 10 chính thức tại Việt Nam theo tuần. Các nền tảng khác: phim phổ biến nhất trên TMDB (thị trường Mỹ).
        Phim mờ là phim chưa có – bấm vào để gửi yêu cầu.{data.updated ? ` Cập nhật ${ago(data.updated)}.` : ""}</p>
      <div className="row gap wrap hot-filters">
        <div className="tabs">
          <button className={!pf ? "on" : ""} onClick={() => go("")}>Tất cả</button>
          {data.platforms.filter((p) => data.sections.some((s) => s.platform === p)).map((p) =>
            <button key={p} className={pf === p ? "on" : ""} onClick={() => go(p)}>{p}</button>)}
        </div>
        <label className="check"><input type="checkbox" checked={onlyHave} onChange={(e) => setOnlyHave(e.target.checked)} /> Chỉ phim đã có</label>
      </div>
      {!secs.length && <Empty>{data.sections.length ? "Không có phim phù hợp." : "Chưa có dữ liệu bảng xếp hạng – hệ thống sẽ tự tải trong vài phút."}</Empty>}
      {secs.map((s) => (
        <section key={s.key} className="hot-sec">
          <div className="row-head"><h2>{s.title}</h2><span className="row-sub">{s.subtitle}</span></div>
          <Grid items={s.items} />
        </section>
      ))}
    </div>
  );
}

export function Theatrical() {
  useTitle("Phim chiếu rạp");
  const [show, setShow] = useState("");
  const { data, loading, error, reload } = useApi("/api/theatrical");
  if (loading && !data) return <Spinner full />;
  if (error) return <ErrorBox error={error} retry={reload} />;
  const have = data.items.filter((i) => !i.external).length;
  const items = data.items.filter((i) => (show === "have" ? !i.external : show === "missing" ? i.external : true));
  return (
    <div className="page">
      <h1>Phim Chiếu Rạp</h1>
      <p className="muted small">Phim chiếu rạp tại Việt Nam trong 12 tháng gần nhất, mới nhất trước (phim không có lịch chiếu ở Việt Nam
        theo ngày chiếu rạp ở nước sản xuất). Phim mờ là phim chưa có – bấm để yêu cầu, phim sẽ tự được tải về khi có nguồn.
        {data.updated ? ` Cập nhật ${ago(data.updated)}.` : ""}</p>
      <div className="row gap wrap hot-filters">
        <div className="tabs">{[["", `Tất cả (${data.items.length})`], ["have", `Đã có (${have})`], ["missing", `Chưa có (${data.items.length - have})`]].map(([k, l]) =>
          <button key={k} className={show === k ? "on" : ""} onClick={() => setShow(k)}>{l}</button>)}</div>
      </div>
      {items.length ? <Grid items={items} /> : <Empty>{data.items.length ? "Không có phim phù hợp." : "Chưa có dữ liệu – hệ thống sẽ tự tải trong vài phút."}</Empty>}
    </div>
  );
}

// ---------- Khám phá: phim TMDB chưa có trong thư viện ----------
const EX_SORTS = { popular: "Phổ biến", rating: "Điểm cao", new: "Mới ra mắt", votes: "Nhiều lượt đánh giá" };

export function Explore() {
  const { query } = useLocation();
  const kind = query.get("kind") || "";
  const params = new URLSearchParams(query);
  params.delete("page");
  const [items, setItems] = useState([]);
  const [total, setTotal] = useState(0);
  const [page, setPage] = useState(1);
  const [loading, setLoading] = useState(true);
  const [facets, setFacets] = useState(null);
  const [state, setState] = useState(null);
  const [restricted, setRestricted] = useState(false);
  const sentinel = useRef(null);
  const key = params.toString();
  useTitle("Khám phá");

  useEffect(() => { setItems([]); setPage(1); setTotal(0); load(1, true); }, [key]);

  async function load(p, withFacets) {
    setLoading(true);
    const qs = new URLSearchParams(params);
    qs.set("page", p);
    if (withFacets) qs.set("facets", "1");
    try {
      const r = await api("/api/explore?" + qs.toString());
      setItems((old) => (p === 1 ? r.items : [...old, ...r.items]));
      setTotal(r.total);
      setRestricted(!!r.restricted);
      if (withFacets && r.facets) { setFacets(r.facets); setState(r.state); }
    } catch (e) { toast(e.message, "error"); }
    setLoading(false);
  }

  useEffect(() => {
    if (!sentinel.current) return;
    const ob = new IntersectionObserver((es) => {
      if (es[0].isIntersecting && !loading && items.length < total) { const n = page + 1; setPage(n); load(n); }
    }, { rootMargin: "600px" });
    ob.observe(sentinel.current);
    return () => ob.disconnect();
  });

  const set = (k, v) => {
    const q = new URLSearchParams(query);
    if (v) q.set(k, v); else q.delete(k);
    navigate("/kham-pha?" + q.toString(), { replace: true });
  };
  const year = new Date().getFullYear();
  const decades = [];
  for (let d = Math.floor(year / 10) * 10; d >= 1950; d -= 10) decades.push(d);
  if (restricted) return <div className="page"><Empty>Tài khoản này chỉ xem được phim đã có trong thư viện.</Empty></div>;
  return (
    <div className="page">
      <div className="browse-head">
        <h1>Khám Phá</h1>
        <div className="tabs">
          {[["", "Tất cả"], ["movie", "Phim lẻ"], ["tv", "Phim bộ"]].map(([k, l]) => <button key={k} className={kind === k ? "on" : ""} onClick={() => set("kind", k)}>{l}</button>)}
        </div>
      </div>
      <p className="explore-intro">Phim chưa có trong thư viện. Bấm vào phim rồi chọn <b>Yêu cầu</b> – phim có nguồn sẽ được tự tải về.
        {state && state.count ? ` Kho có ${state.count.toLocaleString("vi-VN")} phim, ${state.with_source.toLocaleString("vi-VN")} phim có nguồn.` : ""}</p>
      <div className="filters">
        <select value={query.get("genre") || ""} onChange={(e) => set("genre", e.target.value)}>
          <option value="">Mọi thể loại</option>
          {facets && facets.genres.map((g) => <option key={g} value={g}>{g}</option>)}
        </select>
        <select value={query.get("lang") || ""} onChange={(e) => set("lang", e.target.value)}>
          <option value="">Mọi quốc gia</option>
          {facets && facets.langs.map((l) => <option key={l.key} value={l.key}>{l.name}</option>)}
        </select>
        <select value={query.get("year") || ""} onChange={(e) => set("year", e.target.value)}>
          <option value="">Mọi năm</option>
          {[year, year - 1, year - 2, year - 3, year - 4].map((y) => <option key={y} value={y}>{y}</option>)}
          {decades.map((d) => <option key={d} value={`${d}s`}>Thập niên {d}</option>)}
        </select>
        <select value={query.get("sort") || "popular"} onChange={(e) => set("sort", e.target.value)}>
          {Object.entries(EX_SORTS).map(([k, l]) => <option key={k} value={k}>{l}</option>)}
        </select>
        <label className="chk"><input type="checkbox" checked={query.get("source") === "1"} onChange={(e) => set("source", e.target.checked ? "1" : "")} /> Chỉ phim có nguồn</label>
        <span className="muted">{total.toLocaleString("vi-VN")} phim</span>
      </div>
      {items.length ? <Grid items={items} /> : !loading && (
        <Empty>{state && !state.count ? "Kho phim đang được tải từ TMDB lần đầu (khoảng 20–30 phút). Quay lại sau nhé." : "Không có phim phù hợp bộ lọc."}</Empty>)}
      {loading && <Spinner />}
      <div ref={sentinel} />
    </div>
  );
}

export function ExternalTitle({ kind, tmdbId }) {
  const { data: t, error, loading, reload } = useApi(`/api/explore/${kind}/${tmdbId}`, [kind, tmdbId]);
  const [trailer, setTrailer] = useState(false);
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);
  const [aioOpen, setAioOpen] = useState(false);
  useTitle(t && t.name);
  useEffect(() => { if (t && t.title_id) navigate(`/title/${t.title_id}`, { replace: true }); }, [t && t.title_id]);
  if (loading && !t) return <Spinner full />;
  if (error) return <ErrorBox error={error} retry={reload} />;
  if (t.title_id) return <Spinner full />;
  const ask = async () => {
    setBusy(true);
    try {
      await api("/api/requests", { method: "POST", body: { kind: t.kind, tmdb_id: t.tmdb_id, title: t.name, year: t.year, poster_url: t.poster, note } });
      toast("Đã gửi yêu cầu: " + t.name);
      reload();
    } catch (e) { toast(e.message, "error"); if (/đã yêu cầu/i.test(e.message)) reload(); }
    setBusy(false);
  };
  const rq = t.request || {};
  const dl = t.download;
  let status;
  if (dl) {
    status = <div className="x-status ok"><b>{dl.status === "preparing" ? "Đang chọn nguồn từng tập…" : dl.status === "importing" ? "Đang nhập vào thư viện…" : dl.status === "queued" ? "Đang chờ tải" : "Đang tải về"}
      {dl.source === "AIO" ? " (AIOStreams)" : ""}</b>
      {dl.files_total > 1 ? `${dl.files_done}/${dl.files_total} tập · ` : ""}{dl.pct}%
      <div className="pbar"><div style={{ width: `${dl.pct}%` }} /></div></div>;
  } else if (rq.mine) {
    status = <div className="x-status ok"><b>Bạn đã yêu cầu phim này</b>
      {t.source ? (t.quota_paused ? "Nguồn tạm hết lượt tải của Google, hệ thống sẽ tự tải lại khi có lượt." : "Có nguồn – hệ thống đang xếp hàng tải về.")
        : t.aio ? "5 nguồn cloud chưa có – bấm “Tìm nguồn khác” để chọn bản tải từ AIOStreams." : "Chưa tìm thấy nguồn tự động, quản trị viên sẽ tìm giúp."} Phim về sẽ có thông báo ở trang chủ.</div>;
  } else {
    status = <div className="x-status"><b>{t.source ? "Có nguồn tải" : "Chưa có trong thư viện"}</b>
      {t.source ? "Bấm Yêu cầu, phim sẽ được tải về (thường vài chục phút tới vài giờ)."
        : t.aio ? "5 nguồn cloud chưa có – bấm “Tìm nguồn khác” để chọn bản tải từ AIOStreams, hoặc gửi yêu cầu để hệ thống tự tìm."
        : "Gửi yêu cầu để quản trị viên tìm nguồn phim."}
      {rq.others > 0 && ` Đã có ${rq.others} người khác yêu cầu.`}</div>;
  }
  return (
    <div className="title-page">
      <div className="t-hero" style={{ backgroundImage: t.backdrop_hd ? `url(${t.backdrop_hd})` : "none" }}>
        <div className="t-fade" />
        <div className="t-body">
          <Poster item={t} className="t-poster" />
          <div className="t-info">
            {t.logo ? <img className="hero-logo" src={t.logo} alt={t.name} /> : <h1>{t.name}</h1>}
            <AltNames t={t} />
            <div className="meta">
              {[t.year, t.rating && `★ ${t.rating}`, t.content_rating, t.runtime && t.kind === "movie" && fmtDuration(t.runtime * 60),
                t.kind === "tv" && t.seasons_count && `${t.seasons_count} phần`, ...(t.countries || []).map(countryName)].filter(Boolean).join(" · ")}
            </div>
            <div className="chips">{(t.genres || []).map((g) => <Link key={g} to={`/kham-pha?genre=${encodeURIComponent(g)}${t.kind ? "&kind=" + t.kind : ""}`} className="chip">{g}</Link>)}</div>
            {status}
            {!rq.mine && !dl && <input className="x-note" placeholder="Ghi chú cho quản trị (không bắt buộc), vd. cần thuyết minh" value={note} onChange={(e) => setNote(e.target.value)} maxLength={500} />}
            <div className="row gap wrap">
              {!rq.mine && !dl && <button className="btn primary big" disabled={busy} onClick={ask}><Icon name="plus" /> Yêu cầu phim này</button>}
              {t.trailer_key && <button className="btn big ghost" onClick={() => setTrailer(true)}>Trailer</button>}
              <Link to="/requests" className="btn big ghost">Yêu cầu của tôi</Link>
            </div>
            {t.tagline && <p className="tagline">“{t.tagline}”</p>}
            <p className="overview">{t.overview || "Chưa có nội dung tóm tắt."}</p>
            <div className="credits">
              {t.directors && t.directors.length > 0 && <div><span className="muted">{t.kind === "tv" ? "Sáng tạo: " : "Đạo diễn: "}</span>{t.directors.join(", ")}</div>}
              {t.collection && <div><span className="muted">Bộ sưu tập: </span>{t.collection}</div>}
            </div>
          </div>
        </div>
      </div>
      {aioOpen && <AioFetchModal t={t} onClose={() => setAioOpen(false)} onDone={() => { setAioOpen(false); reload(); }} />}
      <div className="page">
        {t.cast && t.cast.length > 0 && (
          <section>
            <h2>Diễn viên</h2>
            <div className="cast">
              {t.cast.map((c, i) => (
                <Link key={i} to={`/search?q=${encodeURIComponent(c.name)}`} className="person">
                  {c.photo ? <img src={c.photo} alt="" loading="lazy" /> : <div className="ph"><Icon name="user" size={40} /></div>}
                  <div className="p-name">{c.name}</div>{c.character && <div className="muted small">{c.character}</div>}
                </Link>
              ))}
            </div>
          </section>
        )}
        {t.similar && t.similar.length > 0 && <Row row={{ key: "xsim", title: "Phim tương tự chưa có", items: t.similar, link: `/kham-pha?kind=${t.kind}&genre=${encodeURIComponent(t.genres[0] || "")}` }} />}
      </div>
      {trailer && (
        <Modal onClose={() => setTrailer(false)} wide>
          <div className="video-frame"><iframe src={`https://www.youtube-nocookie.com/embed/${t.trailer_key}?autoplay=1`} title="Trailer" allow="autoplay; encrypted-media; fullscreen" allowFullScreen /></div>
        </Modal>
      )}
    </div>
  );
}
