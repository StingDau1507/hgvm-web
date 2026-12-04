import { useEffect, useRef, useState, useCallback } from "react";
import { api, ApiError, fmtTime, isApp, navigate, reportError, toast, useLocation, useTitle } from "../lib.jsx";
import { Engine, detectCaps } from "./engine.js";
import { Icon } from "../ui.jsx";

const SUB_SIZES = { s: "1.6vw", m: "2.2vw", l: "3vw" };
const REPORT_REASONS = ["Không phát được / đứng hình", "Hình giật, lag, mờ", "Không có tiếng / tiếng lệch hình", "Phụ đề sai, lệch hoặc thiếu",
  "Sai phim / sai tập", "Thuyết minh, lồng tiếng có vấn đề", "Khác"];

const epShort = (x) => x.season != null ? ` · S${String(x.season).padStart(2, "0")}E${String(x.episode).padStart(2, "0")}` : "";

// Vượt số thiết bị xem cùng lúc: chọn thiết bị cần thoát rồi phát tiếp ở đây
function LimitBox({ data, onStopped, onBack }) {
  const [busy, setBusy] = useState(null);
  const stop = async (x) => {
    setBusy(x.id);
    try { await api(`/api/streams/${x.id}/stop`, { method: "POST" }); onStopped(); }
    catch (e) { toast(e.message, "error"); if (e.status === 404) onStopped(); else setBusy(null); }
  };
  return (
    <div className="p-error"><div className="p-limit">
      <h3>Đang xem trên {data.streams.length}/{data.limit} thiết bị</h3>
      <p>Tài khoản chỉ được xem cùng lúc trên {data.limit} thiết bị. Chọn thiết bị cần thoát để xem trên máy này:</p>
      <div className="p-limit-list">{data.streams.map((x) => (
        <div key={x.id} className="p-limit-it">
          <div className="p-limit-dev"><Icon name={x.client === "tv" ? "tv" : "film"} size={22} /></div>
          <div className="p-limit-info">
            <b>{x.device || "Thiết bị khác"}</b>{x.here && <span className="status available"> máy này</span>}
            <div className="small">{x.title_vi || "—"}{epShort(x)}{x.pos_end ? ` · phút ${Math.floor(x.pos_end / 60)}` : ""}</div>
            <div className="muted small">{x.remote ? "Qua Internet" : "Trong nhà"} · {x.ip}</div>
          </div>
          <button className="btn primary small" disabled={!!busy} onClick={() => stop(x)}>{busy === x.id ? "Đang dừng…" : "Thoát thiết bị này"}</button>
        </div>))}
      </div>
      <div className="row gap"><button className="btn" onClick={onBack}>Quay lại</button></div>
    </div></div>
  );
}

function ReportBox({ ctx, onClose }) {
  const [reason, setReason] = useState(ctx.error ? REPORT_REASONS[0] : "");
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);
  const send = async () => {
    if (!reason && !note.trim()) { toast("Chọn vấn đề hoặc ghi mô tả", "error"); return; }
    setBusy(true);
    try {
      await api("/api/errors", { method: "POST", body: { kind: "report", message: reason || note.slice(0, 120), note: note.trim() || reason,
        title_id: ctx.titleId, episode_id: ctx.episodeId, url: location.pathname + location.search, caps: { app: isApp() },
        detail: { pos: Math.round(ctx.pos || 0), error: ctx.error || null, mode: ctx.mode, height: ctx.height, sub: ctx.sub, quality: ctx.quality } } });
      toast("Đã gửi báo lỗi cho quản trị. Cảm ơn bạn!"); onClose();
    } catch (e) { toast(e.message, "error"); setBusy(false); }
  };
  return (
    <div className="p-report" onClick={(e) => e.stopPropagation()}>
      <h4>Báo lỗi phim này</h4>
      <div className="p-report-reasons">{REPORT_REASONS.map((r) => <button key={r} className={reason === r ? "on" : ""} onClick={() => setReason(r)}>{r}</button>)}</div>
      <textarea placeholder="Mô tả thêm (không bắt buộc): phút thứ mấy, hiện tượng..." value={note} maxLength={1000} onChange={(e) => setNote(e.target.value)} />
      <p className="muted small">Gửi kèm vị trí đang xem ({fmtTime(ctx.pos || 0)}) và thông tin thiết bị.</p>
      <div className="row gap"><button className="btn primary" disabled={busy} onClick={send}>Gửi</button><button className="btn" onClick={onClose}>Huỷ</button></div>
    </div>
  );
}
const TOUCH = typeof window !== "undefined" && window.matchMedia && window.matchMedia("(pointer: coarse)").matches;

export default function Player({ titleId }) {
  const { query } = useLocation();
  const episodeId = query.get("e") || null;
  const startAt = parseFloat(query.get("t") || "0") || 0;
  const aioTok = query.get("aio") || null; // nguồn AIOStreams đã chọn ở trang phim
  const ytId = titleId === "yt" ? query.get("v") : null; // phát tạm từ YouTube (chưa lưu): /watch/yt?v=<mã>
  const videoRef = useRef(null);
  const wrapRef = useRef(null);
  const engineRef = useRef(null);
  const [info, setInfo] = useState(null);
  const [error, setError] = useState(null);
  const [status, setStatus] = useState("Đang chuẩn bị phim…");
  const [playing, setPlaying] = useState(false);
  const [time, setTime] = useState(0);
  const [buffered, setBuffered] = useState(0);
  const [volume, setVolume] = useState(() => parseFloat(localStorage.getItem("hgvm_vol") || "1"));
  const [muted, setMuted] = useState(false);
  const [showUI, setShowUI] = useState(true);
  const [menu, setMenu] = useState(null);
  const [subIdx, setSubIdx] = useState(-1);
  const [subSize, setSubSize] = useState(() => localStorage.getItem("hgvm_subsize") || "m");
  const [opts, setOpts] = useState({ audio: null, quality: null, file: null, server: false });
  const directRef = useRef(null); // phát thẳng URL nguồn AIOStreams: { play_id, fellBack }
  const [countdown, setCountdown] = useState(null);
  const [waiting, setWaiting] = useState(false);
  const [fs, setFs] = useState(false);
  const [reporting, setReporting] = useState(false);
  const [limit, setLimit] = useState(null);
  const hideTimer = useRef(null);
  const trackUrl = useRef(null);
  useTitle(info ? info.title.name : "Đang xem");

  // ---- khởi tạo / khởi tạo lại khi đổi tập, âm thanh, chất lượng ----
  const startPlayback = useCallback(async (pos, override = {}) => {
    const video = videoRef.current;
    if (engineRef.current) { engineRef.current.destroy(); engineRef.current = null; }
    endDirect(video);
    setError(null); setLimit(null); setStatus("Đang chuẩn bị phim…"); setCountdown(null);
    const caps = { ...detectCaps(), app: isApp() };
    if (!caps.mse) { setError("Trình duyệt này không hỗ trợ phát video (MediaSource). Hãy dùng Chrome, Edge, Safari hoặc Firefox mới."); return; }
    try {
      const body = { title_id: titleId, episode_id: episodeId, start: pos, caps,
        audio: override.audio ?? opts.audio ?? undefined, quality: override.quality ?? opts.quality ?? undefined,
        file_id: override.file ?? opts.file ?? undefined,
        aio: aioTok || undefined, server: (override.server ?? opts.server) || undefined };
      if (ytId) Object.assign(body, { yt: ytId, title: query.get("title") || undefined, channel: query.get("ch") || undefined,
        duration: query.get("d") || undefined });
      let r = await api("/api/play", { method: "POST", body });
      // YouTube: máy chủ đang lấy bản tạm -> hỏi lại tới khi xong; đã lưu trong thư viện -> phát bản thư viện
      while (r && r.preparing) {
        setStatus(`Đang lấy từ YouTube… ${Math.round(r.progress || 0)}%`);
        await new Promise((ok) => setTimeout(ok, 1500));
        if (!videoRef.current) return;
        r = await api("/api/play", { method: "POST", body });
      }
      if (r && r.library) { navigate(`/watch/${r.library}`, { replace: true }); return; }
      setInfo(r);
      if (r.direct) { // Direct Play: trình duyệt phát thẳng URL nguồn (giữ nguyên query string), không qua máy chủ
        directRef.current = { play_id: r.play_id, fellBack: false };
        video.src = r.url;
        if (r.start > 0) video.addEventListener("loadedmetadata", () => { video.currentTime = r.start; }, { once: true });
        video.volume = volume;
        setStatus("Đang mở nguồn…");
        try { await video.play(); } catch { setPlaying(false); }
        return;
      }
      const eng = new Engine(video, r, {
        onError: (m) => { setError(m); reportError("play", m, { title_id: titleId, episode_id: episodeId,
          detail: { pos: Math.round(video.currentTime || 0), mode: r.mode, height: r.height, caps } }); },
        onStatus: (s) => setStatus(s),
      });
      engineRef.current = eng;
      await eng.open();
      if (r.start > 0) { eng.ignoreSeek = true; video.currentTime = r.start; }
      video.volume = volume;
      try { await video.play(); } catch { setPlaying(false); }
    } catch (e) {
      if (e instanceof ApiError && e.data && e.data.code === "stream_limit" && e.data.streams && e.data.streams.length) {
        setStatus(null); setLimit({ ...e.data, pos }); return;
      }
      setError(e.message || String(e));
      // lỗi từ /api/play đã được máy chủ ghi; chỉ gửi lỗi phía trình duyệt (MediaSource, giải mã, mạng...)
      if (!(e instanceof ApiError)) reportError("play", e.message || String(e), { title_id: titleId, episode_id: episodeId,
        detail: { pos: Math.round(pos || 0), stack: e.stack ? String(e.stack).slice(0, 1200) : null, caps } });
    }
  }, [titleId, episodeId, aioTok, ytId, opts, volume]);

  // ---- phát thẳng: báo tiến độ (xem tiếp), giữ chỗ trong giới hạn thiết bị, tự chuyển sang phát qua máy chủ khi trình duyệt không phát được ----
  function endDirect(video) {
    const d = directRef.current;
    if (!d) return;
    directRef.current = null;
    const pos = video ? video.currentTime || 0 : 0;
    fetch("/api/aio/progress", { method: "POST", keepalive: true, credentials: "same-origin",
      headers: { "Content-Type": "application/json", "X-HGVM": "1" },
      body: JSON.stringify({ play_id: d.play_id, pos, duration: video && isFinite(video.duration) ? video.duration : null, ended: true }) }).catch(() => {});
    if (video) { video.removeAttribute("src"); try { video.load(); } catch { /* bỏ qua */ } }
  }
  useEffect(() => {
    if (!info || !info.direct) return;
    const video = videoRef.current;
    const onErr = () => {
      if (!directRef.current || directRef.current.fellBack) return;
      directRef.current.fellBack = true;
      const pos = video.currentTime || startAt;
      setStatus("Trình duyệt không phát thẳng được nguồn này – chuyển sang phát qua máy chủ…");
      endDirect(video);
      setOpts((o) => ({ ...o, server: true }));
      startPlayback(pos, { server: true });
    };
    video.addEventListener("error", onErr);
    const tick = setInterval(async () => {
      const d = directRef.current;
      if (!d) return;
      try {
        const r = await api("/api/aio/progress", { method: "POST", body: { play_id: d.play_id, pos: video.currentTime || 0,
          duration: isFinite(video.duration) ? video.duration : null, paused: video.paused } });
        if (r && r.stop) { video.pause(); endDirect(null); setError(r.stop); }
      } catch { /* mạng chập chờn: lần sau báo tiếp */ }
    }, 10000);
    return () => { video.removeEventListener("error", onErr); clearInterval(tick); };
  }, [info && info.play_id]);
  useEffect(() => () => endDirect(videoRef.current), []);

  // điện thoại: bấm "Xem phim" là vào thẳng toàn màn hình + xoay ngang (dùng lượt chạm vừa bấm, còn hiệu lực vài giây);
  // rời trình phát thì trả màn hình về như cũ
  useEffect(() => {
    if (!TOUCH) return;
    const el = wrapRef.current;
    if (!document.fullscreenElement && el && el.requestFullscreen) {
      el.requestFullscreen({ navigationUI: "hide" }).then(() => {
        if (screen.orientation && screen.orientation.lock) screen.orientation.lock("landscape").catch(() => {});
      }).catch(() => { /* không có lượt chạm (mở bằng link) – người xem tự bấm nút toàn màn hình */ });
    }
    return () => {
      try { screen.orientation.unlock(); } catch { /* không hỗ trợ */ }
      if (document.fullscreenElement) document.exitFullscreen().catch(() => {});
    };
  }, []);

  useEffect(() => {
    startPlayback(startAt);
    return () => { if (engineRef.current) engineRef.current.destroy(); engineRef.current = null; };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [titleId, episodeId, ytId]);

  // ---- phụ đề ----
  useEffect(() => {
    if (!info) return;
    const def = info.subs.findIndex((s) => s.default);
    const saved = localStorage.getItem("hgvm_sub_on");
    setSubIdx(saved === "0" ? -1 : def >= 0 ? info.subs[def].idx : (info.subs[0] && saved === "1" ? info.subs[0].idx : -1));
  }, [info && (info.sid || info.play_id)]);

  useEffect(() => {
    const video = videoRef.current;
    if (!video || !info) return;
    [...video.querySelectorAll("track")].forEach((t) => t.remove());
    if (trackUrl.current) { URL.revokeObjectURL(trackUrl.current); trackUrl.current = null; }
    if (subIdx < 0) return;
    let cancelled = false;
    (async () => {
      for (let i = 0; i < 120 && !cancelled; i++) {
        const r = info.direct
          ? await fetch(`/api/aio/${info.aio}/subs/${subIdx}`)
          : await fetch(`/api/stream/${info.sid}/subs/${subIdx}`, { headers: { "X-Tok": engineRef.current ? engineRef.current.token : info.token } });
        if (r.status === 202) { setStatus(i === 0 ? "Đang tải phụ đề…" : status); await new Promise((x) => setTimeout(x, 1000)); continue; }
        if (!r.ok) { setStatus(null); return; }
        const text = await r.text();
        if (cancelled) return;
        const url = URL.createObjectURL(new Blob([text], { type: "text/vtt" }));
        trackUrl.current = url;
        const tr = document.createElement("track");
        tr.kind = "subtitles"; tr.srclang = "vi"; tr.label = "Phụ đề"; tr.src = url; tr.default = true;
        video.appendChild(tr);
        tr.track.mode = "showing";
        setStatus((s) => (s === "Đang tải phụ đề…" ? null : s));
        return;
      }
    })();
    return () => { cancelled = true; };
  }, [subIdx, info && (info.sid || info.play_id)]);

  // ---- ảnh xem trước khi tua (server tạo nền lần đầu, các lần sau có ngay) ----
  const [trick, setTrick] = useState(null);
  useEffect(() => {
    if (!info || info.direct) return;
    let cancelled = false, url = null;
    const tok = () => (engineRef.current ? engineRef.current.token : info.token);
    (async () => {
      await new Promise((x) => setTimeout(x, 6000)); // để phim khởi động trước
      for (let i = 0; i < 60 && !cancelled; i++) {
        let r;
        try { r = await fetch(`/api/stream/${info.sid}/trick`, { headers: { "X-Tok": tok() } }); } catch { return; }
        if (r.status === 202) { await new Promise((x) => setTimeout(x, 10000)); continue; }
        if (!r.ok) return;
        const m = await r.json();
        if (m.none || cancelled) return;
        const img = await fetch(`/api/stream/${info.sid}/trick.jpg`, { headers: { "X-Tok": tok() } });
        if (!img.ok || cancelled) return;
        url = URL.createObjectURL(await img.blob());
        setTrick({ ...m, url });
        return;
      }
    })();
    return () => { cancelled = true; setTrick(null); if (url) URL.revokeObjectURL(url); };
  }, [info && info.sid]);

  // ---- sự kiện video ----
  useEffect(() => {
    const v = videoRef.current;
    const on = (ev, fn) => { v.addEventListener(ev, fn); return () => v.removeEventListener(ev, fn); };
    const offs = [
      on("play", () => setPlaying(true)),
      on("pause", () => setPlaying(false)),
      on("timeupdate", () => {
        setTime(v.currentTime);
        const b = v.buffered;
        for (let i = 0; i < b.length; i++) if (b.start(i) <= v.currentTime + 0.5 && b.end(i) >= v.currentTime) setBuffered(b.end(i));
      }),
      on("waiting", () => setWaiting(true)),
      on("playing", () => { setWaiting(false); setStatus(null); }),
      on("canplay", () => setWaiting(false)),
      on("ended", () => onEnded()),
      on("volumechange", () => { setMuted(v.muted); setVolume(v.volume); localStorage.setItem("hgvm_vol", String(v.volume)); }),
    ];
    const onFs = () => setFs(!!document.fullscreenElement);
    document.addEventListener("fullscreenchange", onFs);
    return () => { offs.forEach((f) => f()); document.removeEventListener("fullscreenchange", onFs); };
  });

  // ---- tập tiếp theo ----
  const vdur = videoRef.current && isFinite(videoRef.current.duration) ? videoRef.current.duration : 0;
  const duration = (info && info.duration) || vdur || 0;
  useEffect(() => {
    if (!info || !info.next || !duration) return;
    if (duration - time < 25 && duration - time > 0 && countdown === null && playing) setCountdown(Math.ceil(duration - time > 10 ? 10 : duration - time));
  }, [time]);
  useEffect(() => {
    if (countdown === null) return;
    if (countdown <= 0) { goNext(); return; }
    const t = setTimeout(() => setCountdown((c) => (c === null ? null : c - 1)), 1000);
    return () => clearTimeout(t);
  }, [countdown]);
  function onEnded() {
    if (info && info.next) goNext();
    else setShowUI(true);
  }
  function goNext() {
    if (!info || !info.next) return;
    setCountdown(null);
    navigate(`/watch/${titleId}?e=${info.next.id}`, { replace: true });
  }

  // ---- điều khiển ----
  const v = () => videoRef.current;
  const togglePlay = () => { const x = v(); if (x.paused) x.play().catch(() => {}); else x.pause(); };
  const skip = (d) => { const x = v(); x.currentTime = Math.max(0, Math.min(duration || x.duration || 0, x.currentTime + d)); poke(); };
  const toggleFs = () => {
    if (document.fullscreenElement) {
      try { screen.orientation.unlock(); } catch { /* không hỗ trợ */ }
      document.exitFullscreen().catch(() => {});
      return;
    }
    const el = wrapRef.current;
    if (el.requestFullscreen) {
      // điện thoại: toàn màn hình + xoay ngang
      el.requestFullscreen({ navigationUI: "hide" }).then(() => {
        if (TOUCH && screen.orientation && screen.orientation.lock) screen.orientation.lock("landscape").catch(() => {});
      }).catch(() => {});
    } else if (v().webkitEnterFullscreen) v().webkitEnterFullscreen(); // iPhone: toàn màn hình của hệ thống
  };
  const poke = () => {
    setShowUI(true);
    clearTimeout(hideTimer.current);
    hideTimer.current = setTimeout(() => { if (!menu && !(TOUCH && v() && v().paused)) setShowUI(false); }, 3200);
  };
  useEffect(() => { poke(); return () => clearTimeout(hideTimer.current); }, [menu]);

  useEffect(() => {
    const key = (e) => {
      if (e.target.tagName === "INPUT") return;
      const x = v();
      switch (e.key) {
        case " ": case "k": e.preventDefault(); togglePlay(); break;
        case "ArrowLeft": case "j": skip(-10); break;
        case "ArrowRight": case "l": skip(10); break;
        case "ArrowUp": e.preventDefault(); x.volume = Math.min(1, x.volume + 0.1); break;
        case "ArrowDown": e.preventDefault(); x.volume = Math.max(0, x.volume - 0.1); break;
        case "f": toggleFs(); break;
        case "m": x.muted = !x.muted; break;
        case "c": setSubIdx((s) => (s >= 0 ? -1 : (info && info.subs[0] ? info.subs[0].idx : -1))); break;
        case "n": if (info && info.next) goNext(); break;
        case "Escape": if (menu) setMenu(null); break;
        default: return;
      }
      poke();
    };
    window.addEventListener("keydown", key);
    return () => window.removeEventListener("keydown", key);
  });

  // ---- điều khiển trên màn hình khoá / thanh thông báo (Media Session) ----
  useEffect(() => {
    if (!info || !("mediaSession" in navigator)) return;
    const ms = navigator.mediaSession;
    const ep = info.episode ? (info.episode.season > 1 ? `Phần ${info.episode.season} · ` : "") + `Tập ${info.episode.episode}` + (info.episode.name ? ` · ${info.episode.name}` : "") : "";
    try {
      ms.metadata = new MediaMetadata({ title: info.title.name, artist: ep || (window.__SITE__ || "HGVM"), album: window.__SITE__ || "HGVM",
        artwork: info.title.id ? [{ src: `/img/${info.title.id}/poster/342`, sizes: "342x513", type: "image/webp" }]
          : ytId ? [{ src: `https://i.ytimg.com/vi/${ytId}/hqdefault.jpg`, sizes: "480x360", type: "image/jpeg" }] : [] });
    } catch { /* trình duyệt cũ */ }
    const set = (a, fn) => { try { ms.setActionHandler(a, fn); } catch { /* không hỗ trợ */ } };
    set("play", () => v().play().catch(() => {}));
    set("pause", () => v().pause());
    set("seekbackward", (d) => skip(-(d.seekOffset || 10)));
    set("seekforward", (d) => skip(d.seekOffset || 10));
    set("seekto", (d) => { if (d.seekTime != null) v().currentTime = d.seekTime; });
    set("nexttrack", info.next ? () => goNext() : null);
    return () => ["play", "pause", "seekbackward", "seekforward", "seekto", "nexttrack"].forEach((a) => set(a, null));
  }, [info && info.sid]);
  useEffect(() => {
    if (!duration || !("mediaSession" in navigator) || !navigator.mediaSession.setPositionState) return;
    try { navigator.mediaSession.setPositionState({ duration, position: Math.min(time, duration), playbackRate: v().playbackRate || 1 }); } catch { /* bỏ qua */ }
    navigator.mediaSession.playbackState = playing ? "playing" : "paused";
  }, [Math.floor(time / 5), playing, duration]);

  // ---- cảm ứng: chạm hiện/ẩn điều khiển, chạm 2 lần bên trái/phải để lùi/tới 10 giây ----
  const tapRef = useRef({ t: 0, timer: null });
  const [ripple, setRipple] = useState(null);
  const onVideoPointerUp = (e) => {
    if (e.pointerType === "mouse") return; // chuột dùng onClick / onDoubleClick
    e.preventDefault();
    if (menu) { setMenu(null); return; }
    const r = e.currentTarget.getBoundingClientRect();
    const zone = (e.clientX - r.left) / r.width;
    const now = Date.now(), tp = tapRef.current;
    if (now - tp.t < 300 && zone !== 0.5) {
      clearTimeout(tp.timer); tp.t = 0;
      if (zone < 0.4 || zone > 0.6) {
        const d = zone < 0.4 ? -10 : 10;
        skip(d);
        setRipple({ side: d < 0 ? "left" : "right", k: now });
        setTimeout(() => setRipple((x) => (x && x.k === now ? null : x)), 650);
      } else toggleFs();
      return;
    }
    tp.t = now;
    clearTimeout(tp.timer);
    tp.timer = setTimeout(() => {
      tp.t = 0;
      if (showUI) { clearTimeout(hideTimer.current); setShowUI(false); } else poke();
    }, 300);
  };

  // ---- kéo thanh tua bằng ngón tay ----
  const seekAt = (e, el) => {
    const r = el.getBoundingClientRect();
    return Math.min(1, Math.max(0, (e.clientX - r.left) / r.width)) * duration;
  };

  const back = () => { if (history.length > 1) history.back(); else navigate(ytId ? "/youtube" : `/title/${titleId}`); };
  const restartWith = (o) => {
    const pos = v().currentTime;
    const next = { ...opts, ...o };
    setOpts(next); setMenu(null);
    startPlayback(pos, next);
  };
  const [hoverT, setHoverT] = useState(null);
  const [dragT, setDragT] = useState(null); // vị trí đang kéo trên thanh tua (chưa tua thật tới khi thả tay)

  const epLabel = info && info.episode ? (info.episode.season > 1 ? `S${info.episode.season} · ` : "") + `Tập ${info.episode.episode}` : "";
  return (
    <div className={"player" + (showUI ? " ui" : "") + (TOUCH ? " touch" : "")} ref={wrapRef} onMouseMove={poke}
      style={{ "--sub-size": SUB_SIZES[subSize] }}>
      <video ref={videoRef} playsInline onClick={(e) => { if (TOUCH) return; if (menu) setMenu(null); else togglePlay(); }}
        onDoubleClick={() => { if (!TOUCH) toggleFs(); }} onPointerUp={onVideoPointerUp}
        onContextMenu={(e) => e.preventDefault()} />
      {ripple && <div className={"p-ripple " + ripple.side}><Icon name={ripple.side === "left" ? "rewind" : "forward"} /><span>10 giây</span></div>}
      {TOUCH && showUI && !error && !(status || waiting) && (
        <div className="p-center">
          <button className="icon-btn" onClick={() => skip(-10)} aria-label="Lùi 10 giây"><Icon name="rewind" /></button>
          <button className="icon-btn big" onClick={() => { togglePlay(); poke(); }} aria-label={playing ? "Tạm dừng" : "Phát"}><Icon name={playing ? "pause" : "play"} /></button>
          <button className="icon-btn" onClick={() => skip(10)} aria-label="Tới 10 giây"><Icon name="forward" /></button>
        </div>
      )}
      {limit && !error && <LimitBox data={limit} onBack={back} onStopped={() => setTimeout(() => startPlayback(limit.pos), 600)} />}
      {(status || waiting) && !error && !limit && <div className="p-status"><div className="spinner" />{status || "Đang tải…"}</div>}
      {error && (
        <div className="p-error">
          <h3>Không phát được phim</h3><p>{error}</p>
          <div className="row gap"><button className="btn primary" onClick={() => startPlayback(v().currentTime || startAt)}>Thử lại</button>
            <button className="btn" onClick={() => setReporting(true)}>Báo lỗi</button>
            <button className="btn" onClick={back}>Quay lại</button></div>
        </div>
      )}
      <div className="p-top">
        <button className="icon-btn" onClick={back} aria-label="Quay lại"><Icon name="back" /></button>
        <div className="p-title">{info && info.title.name}{epLabel && <span> · {epLabel}{info.episode && info.episode.name ? ` · ${info.episode.name}` : ""}</span>}</div>
        {info && info.mode === "transcode" && <span className="p-badge" title={info.reason}>Chuyển mã {info.height}p</span>}
        {info && info.yt && <span className="p-badge" title={info.reason || ""}>YouTube · phát tạm{info.title.channel ? ` · ${info.title.channel}` : ""}</span>}
        {info && info.aio && <span className="p-badge" title={(info.source || "") + "\n" + (info.reason || "")}>AIOStreams · {info.direct ? "phát thẳng" : "qua máy chủ"}</span>}
        <button className="btn small p-report-btn" onClick={(e) => { e.stopPropagation(); setReporting(true); }} title="Báo lỗi phim này cho quản trị">Báo lỗi</button>
      </div>
      {reporting && <ReportBox onClose={() => setReporting(false)} ctx={{ titleId, episodeId, error, pos: v() ? v().currentTime : 0,
        mode: info && info.mode, height: info && info.height, quality: opts.quality, sub: subIdx }} />}
      {countdown !== null && info && info.next && (
        <div className="p-next">
          <div>Tập tiếp theo: <b>Tập {info.next.episode}</b>{info.next.name ? ` · ${info.next.name}` : ""}</div>
          <div className="row gap"><button className="btn primary" onClick={goNext}>Xem ngay ({countdown})</button>
            <button className="btn" onClick={() => setCountdown(null)}>Huỷ</button></div>
        </div>
      )}
      <div className="p-bottom" onClick={(e) => e.stopPropagation()} onPointerDown={poke}>
        <div className={"p-seek" + (dragT !== null ? " dragging" : "")}
          onMouseMove={(e) => { if (dragT === null) setHoverT(seekAt(e, e.currentTarget)); }}
          onMouseLeave={() => setHoverT(null)}
          onPointerDown={(e) => {
            if (e.button !== 0 || !duration) return;
            e.preventDefault();
            e.currentTarget.setPointerCapture(e.pointerId);
            setDragT(seekAt(e, e.currentTarget)); poke();
          }}
          onPointerMove={(e) => { if (dragT !== null) { setDragT(seekAt(e, e.currentTarget)); poke(); } }}
          onPointerUp={(e) => {
            if (dragT === null) return;
            v().currentTime = seekAt(e, e.currentTarget);
            setDragT(null); setHoverT(null); poke();
          }}
          onPointerCancel={() => setDragT(null)}>
          <div className="p-buf" style={{ width: `${duration ? (buffered / duration) * 100 : 0}%` }} />
          <div className="p-prog" style={{ width: `${duration ? ((dragT ?? time) / duration) * 100 : 0}%` }} />
          {(dragT ?? hoverT) !== null && (() => {
            const t = dragT ?? hoverT;
            const half = trick ? trick.w / 2 + 6 : 36;
            const i = trick ? Math.max(0, Math.min(trick.count - 1, Math.floor((t - (trick.offset || 0) + trick.interval / 2) / trick.interval))) : 0;
            return (
              <div className={"p-hover" + (trick ? " thumb" : "")} style={{ left: `clamp(${half}px, ${(t / duration) * 100}%, calc(100% - ${half}px))` }}>
                {trick && <div className="p-thumb" style={{ width: trick.w, height: trick.h, backgroundImage: `url(${trick.url})`,
                  backgroundPosition: `-${(i % trick.cols) * trick.w}px -${Math.floor(i / trick.cols) * trick.h}px` }} />}
                {fmtTime(t)}
              </div>);
          })()}
        </div>
        <div className="p-ctrls">
          <button className="icon-btn" onClick={togglePlay} aria-label={playing ? "Tạm dừng" : "Phát"}><Icon name={playing ? "pause" : "play"} /></button>
          <button className="icon-btn" onClick={() => skip(-10)} aria-label="Lùi 10 giây"><Icon name="rewind" /></button>
          <button className="icon-btn" onClick={() => skip(10)} aria-label="Tới 10 giây"><Icon name="forward" /></button>
          <div className="p-vol">
            <button className="icon-btn" onClick={() => { v().muted = !v().muted; }} aria-label="Tắt tiếng"><Icon name={muted || volume === 0 ? "mute" : "volume"} /></button>
            <input type="range" min="0" max="1" step="0.05" value={muted ? 0 : volume} onChange={(e) => { v().muted = false; v().volume = parseFloat(e.target.value); }} />
          </div>
          <div className="p-time">{fmtTime(time)} / {fmtTime(duration)}</div>
          <div className="spacer" />
          {info && info.next && <button className="icon-btn" onClick={goNext} title="Tập tiếp (N)"><Icon name="next" /></button>}
          <button className="icon-btn" onClick={() => setMenu(menu === "subs" ? null : "subs")} title="Phụ đề & âm thanh"><Icon name="subs" /></button>
          <button className="icon-btn" onClick={() => setMenu(menu === "q" ? null : "q")} title="Chất lượng"><Icon name="gear" /></button>
          {document.pictureInPictureEnabled && <button className="icon-btn" onClick={() => (document.pictureInPictureElement ? document.exitPictureInPicture() : v().requestPictureInPicture()).catch(() => {})} title="Thu nhỏ"><Icon name="pip" /></button>}
          <button className="icon-btn" onClick={toggleFs} title="Toàn màn hình (F)"><Icon name={fs ? "fs-exit" : "fs"} /></button>
        </div>
        {menu === "subs" && info && (
          <div className="p-menu">
            <div className="p-col">
              <h4>Phụ đề</h4>
              <button className={subIdx < 0 ? "on" : ""} onClick={() => { setSubIdx(-1); localStorage.setItem("hgvm_sub_on", "0"); }}>Tắt</button>
              {info.subs.map((s) => <button key={s.idx} className={subIdx === s.idx ? "on" : ""} onClick={() => { setSubIdx(s.idx); localStorage.setItem("hgvm_sub_on", "1"); }}>{s.label}</button>)}
              <h4>Cỡ chữ</h4>
              <div className="row gap">{["s", "m", "l"].map((k) => <button key={k} className={subSize === k ? "on" : ""} onClick={() => { setSubSize(k); localStorage.setItem("hgvm_subsize", k); }}>{{ s: "Nhỏ", m: "Vừa", l: "Lớn" }[k]}</button>)}</div>
            </div>
            <div className="p-col">
              <h4>Âm thanh</h4>
              {info.audio.map((a) => <button key={a.idx} className={info.audio_idx === a.idx ? "on" : ""} onClick={() => restartWith({ audio: a.idx })}>{a.label}</button>)}
            </div>
          </div>
        )}
        {menu === "q" && info && (
          <div className="p-menu">
            <div className="p-col">
              <h4>Chất lượng</h4>
              {info.qualities.map((q) => <button key={q} className={(info.quality || "auto") === q ? "on" : ""} onClick={() => restartWith({ quality: q })}>{q === "auto" ? "Tự động" : q === "2160" ? "4K" : q + "p"}</button>)}
              <p className="muted small">{info.mode === "remux" ? "Đang phát bản gốc" : info.reason}</p>
              {info.aio && info.direct && <button onClick={() => restartWith({ server: true })}>Phát qua máy chủ (khi bị giật/lỗi)</button>}
            </div>
            {info.files.length > 1 && (
              <div className="p-col">
                <h4>Phiên bản</h4>
                {info.files.map((f) => <button key={f.id} className={f.current ? "on" : ""} onClick={() => restartWith({ file: f.id })}>{f.label}</button>)}
              </div>
            )}
            <div className="p-col">
              <h4>Tốc độ</h4>
              {[0.5, 0.75, 1, 1.25, 1.5, 2].map((r) => <button key={r} className={v() && v().playbackRate === r ? "on" : ""} onClick={() => { v().playbackRate = r; setMenu(null); }}>{r === 1 ? "Bình thường" : r + "x"}</button>)}
            </div>
          </div>
        )}
      </div>
    </div>
  );
}
