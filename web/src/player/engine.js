// Engine phát: tải segment fMP4 đã mã hoá AES-GCM, giải mã bằng WebCrypto, đẩy vào MediaSource.
// Không có URL video nào gắn vào thẻ <video> ngoài blob: của MediaSource -> IDM/extension không có link để bắt.
import { api } from "../lib.jsx";

const MS = window.ManagedMediaSource || window.MediaSource;
const AHEAD = 50;      // giây đệm phía trước tối đa
const BEHIND = 45;     // giây giữ lại phía sau

function b64ToBytes(b64) {
  const s = atob(b64); const out = new Uint8Array(s.length);
  for (let i = 0; i < s.length; i++) out[i] = s.charCodeAt(i);
  return out;
}

export function detectCaps() {
  const t = (c) => !!(MS && MS.isTypeSupported && MS.isTypeSupported(`video/mp4; codecs="${c}"`));
  return {
    hevc: t("hvc1.1.6.L120.90") || t("hev1.1.6.L120.90"),
    hevc10: t("hvc1.2.4.L120.90") || t("hvc1.2.4.L63.B01"),
    maxh: Math.max(screen.height, screen.width) * (window.devicePixelRatio || 1) >= 2000 ? 2160 : 1080,
    secure: !!(window.isSecureContext && window.crypto && window.crypto.subtle),
    mse: !!MS,
  };
}

export class Engine {
  constructor(video, info, { onError, onStatus, onEnded } = {}) {
    this.video = video;
    this.info = info;
    this.sid = info.sid;
    this.epoch = info.epoch;
    this.start = info.start;
    this.token = info.token;
    this.next = 0;
    this.gen = 0;            // tăng khi tua -> huỷ vòng tải cũ
    this.done = false;
    this.destroyed = false;
    this.onError = onError || (() => {});
    this.onStatus = onStatus || (() => {});
    this.onEnded = onEnded || (() => {});
    this.aad = new TextEncoder().encode(this.sid);
    this.seekBusy = false;
  }

  async open() {
    if (!MS) throw new Error("Trình duyệt không hỗ trợ MediaSource");
    if (this.info.key) {
      this.key = await crypto.subtle.importKey("raw", b64ToBytes(this.info.key), "AES-GCM", false, ["decrypt"]);
    }
    this.mime = `video/mp4; codecs="${this.info.codecs}"`;
    if (!MS.isTypeSupported(this.mime)) throw new Error("Trình duyệt không phát được định dạng này: " + this.info.codecs);
    this.ms = new MS();
    if (window.ManagedMediaSource && this.ms instanceof window.ManagedMediaSource) this.video.disableRemotePlayback = true;
    const url = URL.createObjectURL(this.ms);
    this.url = url;
    this.video.src = url;
    await new Promise((res) => this.ms.addEventListener("sourceopen", res, { once: true }));
    if (this.info.duration) { try { this.ms.duration = this.info.duration; } catch { /* noop */ } }
    this.sb = this.ms.addSourceBuffer(this.mime);
    this.sb.mode = "segments";
    this._onSeeking = () => this.handleSeek();
    this.video.addEventListener("seeking", this._onSeeking);
    this.pingTimer = setInterval(() => this.ping(), 10000);
    await this.appendInit();
    this.loop(this.gen);
  }

  headers() {
    return { "X-Tok": this.token, "X-Pos": String(this.video.currentTime || this.start || 0) };
  }

  async decrypt(buf) {
    if (!this.key) return buf;
    const u = new Uint8Array(buf);
    return crypto.subtle.decrypt({ name: "AES-GCM", iv: u.subarray(0, 12), additionalData: this.aad }, this.key, u.subarray(12));
  }

  async get(path, gen) {
    for (let attempt = 0; ; attempt++) {
      if (gen !== this.gen || this.destroyed) return { cancelled: true };
      let r;
      try {
        r = await fetch(path, { headers: this.headers(), credentials: "same-origin", cache: "no-store" });
      } catch (e) {
        if (attempt > 20) throw new Error("Mất kết nối tới máy chủ");
        this.onStatus("Mất kết nối, đang thử lại…");
        await sleep(1500);
        continue;
      }
      if (r.status === 200) {
        let buf;
        try {
          buf = await r.arrayBuffer();
        } catch (e) {
          // kết nối đứt giữa lúc đang tải đoạn (Wi-Fi chập chờn, đổi mạng): "Failed to fetch" -> tải lại đoạn này
          if (attempt > 20) throw new Error("Mất kết nối tới máy chủ");
          this.onStatus("Mất kết nối, đang thử lại…");
          await sleep(1500);
          continue;
        }
        const td = performance.now();
        const data = await this.decrypt(buf);
        return { data, dec: performance.now() - td, last: r.headers.get("X-Last") === "1", start: parseFloat(r.headers.get("X-Start")) };
      }
      if (r.status === 204) {
        // Trạng thái bình thường của luồng (server không dùng mã lỗi để console sạch)
        const st = r.headers.get("X-State");
        if (st === "end") return { end: true };
        if (st === "epoch") return { cancelled: true };
        if (st === "wait") { await sleep(2500); continue; }
        if (attempt < 30) { await sleep(800); continue; }
        throw new Error("Máy chủ xử lý chậm, hãy thử lại");
      }
      let body = {};
      try { body = await r.json(); } catch { /* noop */ }
      if (r.status === 403 && attempt < 2) { await this.ping(); continue; }
      throw new Error(body.error || `Lỗi tải dữ liệu (${r.status})`);
    }
  }

  async append(data, gen) {
    if (gen !== this.gen || this.destroyed) return false;
    while (true) {
      await this.waitIdle();
      if (gen !== this.gen || this.destroyed) return false;
      try {
        this.sb.appendBuffer(data);
        await this.waitIdle();
        return true;
      } catch (e) {
        if (e.name === "QuotaExceededError") {
          await this.trim(true);
          await sleep(1000);
          continue;
        }
        throw e;
      }
    }
  }

  waitIdle() {
    if (!this.sb || !this.sb.updating) return Promise.resolve();
    return new Promise((res) => this.sb.addEventListener("updateend", res, { once: true }));
  }

  async appendInit() {
    const gen = this.gen;
    const r = await this.get(`/api/stream/${this.sid}/${this.epoch}/init`, gen);
    if (r.cancelled) return;
    await this.append(r.data, gen);
  }

  bufferedEnd() {
    const b = this.video.buffered, t = this.video.currentTime;
    for (let i = 0; i < b.length; i++) if (b.start(i) <= t + 0.5 && b.end(i) >= t) return b.end(i);
    return t;
  }

  async trim(force) {
    const t = this.video.currentTime;
    const keep = force ? 10 : BEHIND;
    if (t - keep > 1 && this.sb && this.video.buffered.length && this.video.buffered.start(0) < t - keep) {
      await this.waitIdle();
      try { this.sb.remove(0, t - keep); await this.waitIdle(); } catch { /* noop */ }
    }
  }

  async loop(gen) {
    let first = true;
    try {
      while (!this.destroyed && gen === this.gen && !this.done) {
        if (this.bufferedEnd() - this.video.currentTime > AHEAD) {
          await sleep(1000);
          await this.trim(false);
          continue;
        }
        const pf = this.prefetch;
        this.prefetch = null;
        const st = first ? this.seekStat : null;
        const r = pf && pf.epoch === this.epoch && pf.n === this.next ? await pf.p
          : await this.get(`/api/stream/${this.sid}/${this.epoch}/${this.next}`, gen);
        if (r.cancelled) return;
        if (r.end) { this.done = true; break; }
        if (st && st.seg === 0 && r.data) { st.seg = performance.now() - st.t0abs; st.mb = r.data.byteLength / 1e4 / 100; st.dec = r.dec || 0; }
        const ta = performance.now();
        const ok = await this.append(r.data, gen);
        if (!ok) return;
        if (st && st.app === 0) st.app = performance.now() - ta;
        this.next++;
        if (first) {
          first = false;
          const b = this.video.buffered;
          // copyts: mốc thời gian tuyệt đối; nếu vị trí hiện tại nằm ngoài đoạn vừa nạp thì nhảy vào đầu đoạn
          if (b.length) {
            const target = Math.max(this.start, b.start(0));
            if (Math.abs(this.video.currentTime - target) > 0.3 && !(this.video.currentTime >= b.start(0) && this.video.currentTime <= b.end(0))) {
              this.ignoreSeek = true;
              this.video.currentTime = target + 0.05;
            }
          }
          this.onStatus(null);
        }
        if (r.last) { this.done = true; break; }
      }
      if (this.done && gen === this.gen) {
        await this.waitIdle();
        if (this.ms.readyState === "open") { try { this.ms.endOfStream(); } catch { /* noop */ } }
      }
    } catch (e) {
      if (!this.destroyed && gen === this.gen) this.onError(e.message || String(e));
    }
  }

  inBuffered(t) {
    const b = this.video.buffered;
    for (let i = 0; i < b.length; i++) if (t >= b.start(i) && t <= b.end(i) - 0.2) return true;
    return false;
  }

  async handleSeek() {
    if (this.ignoreSeek) { this.ignoreSeek = false; return; }
    const t = this.video.currentTime;
    if (this.inBuffered(t)) return;
    const end = this.bufferedEnd();
    const lastEnd = this.video.buffered.length ? this.video.buffered.end(this.video.buffered.length - 1) : this.start;
    // tua tới gần phía trước đoạn đang tải: chỉ cần chờ
    if (t > this.start && t >= end && t < lastEnd + 15 && !this.done) return;
    clearTimeout(this.seekTimer);
    this.seekTimer = setTimeout(() => this.serverSeek(this.video.currentTime), 150);
  }

  async serverSeek(t) {
    const gen = ++this.gen;
    this.onStatus("Đang tải…");
    const t0 = performance.now();
    const st = (this.seekStat = { api: 0, init: 0, seg: 0, mb: 0, dec: 0, app: 0, play: 0 });
    Object.defineProperty(st, "t0abs", { value: t0, enumerable: false });
    try {
      const r = await api(`/api/stream/${this.sid}/seek`, { method: "POST", body: { pos: t } });
      if (gen !== this.gen || this.destroyed) return;
      st.api = performance.now() - t0;
      this.epoch = r.epoch; this.start = r.start; this.next = 0; this.done = false;
      // tải đoạn đầu song song với init (đoạn đầu đã sẵn trên máy chủ khi API tua trả về)
      this.prefetch = { epoch: r.epoch, n: 0, p: this.get(`/api/stream/${this.sid}/${r.epoch}/0`, gen) };
      const onPlaying = () => {
        st.play = performance.now() - t0;
        this.video.removeEventListener("playing", onPlaying);
        if (this.seekStat === st) this.reportSeek(st);
      };
      if (this._onPlay) this.video.removeEventListener("playing", this._onPlay);
      this._onPlay = onPlaying;
      this.video.addEventListener("playing", onPlaying);
      if (this.ms.readyState === "ended") { /* mở lại để nạp tiếp */ }
      await this.waitIdle();
      try {
        if (this.sb.updating) this.sb.abort();
        const d = this.ms.duration;
        this.sb.remove(0, isFinite(d) ? d : 1e9);
        await this.waitIdle();
      } catch { /* noop */ }
      const ri = await this.get(`/api/stream/${this.sid}/${this.epoch}/init`, gen);
      if (ri.cancelled) return;
      st.init = performance.now() - t0;
      await this.append(ri.data, gen);
      this.loop(gen);
    } catch (e) {
      if (gen === this.gen && !this.destroyed) this.onError(e.message);
    }
  }

  reportSeek(st) {
    // gửi kèm lượt ping kế tiếp: máy chủ ghi log để biết bước nào chậm trên từng thiết bị (mb10 = MB × 10)
    const { mb, ...rest } = st;
    this.pendingStat = { ...rest, mb10: Math.round(mb * 10) };
    this.ping();
  }

  async ping() {
    try {
      const body = { pos: this.video.currentTime, paused: this.video.paused };
      if (this.pendingStat) { body.seek_stat = this.pendingStat; this.pendingStat = null; }
      const r = await api(`/api/stream/${this.sid}/ping`, { method: "POST", body });
      if (r && r.token) this.token = r.token;
    } catch (e) {
      if (e.status === 404 && !this.destroyed) this.onError("Phiên xem đã hết hạn, hãy mở lại phim");
      if (e.status === 410 && !this.destroyed) { this.onError(e.message); clearInterval(this.pingTimer); this.video.pause(); }
    }
  }

  destroy() {
    if (this.destroyed) return;
    this.destroyed = true;
    this.gen++;
    clearInterval(this.pingTimer);
    clearTimeout(this.seekTimer);
    if (this._onSeeking) this.video.removeEventListener("seeking", this._onSeeking);
    try {
      fetch(`/api/stream/${this.sid}/stop`, { method: "POST", keepalive: true, credentials: "same-origin",
        headers: { "X-HGVM": "1", "Content-Type": "application/json" }, body: JSON.stringify({ pos: this.video.currentTime }) });
    } catch { /* noop */ }
    try { this.video.removeAttribute("src"); this.video.load(); } catch { /* noop */ }
    if (this.url) URL.revokeObjectURL(this.url);
  }
}

function sleep(ms) { return new Promise((r) => setTimeout(r, ms)); }
