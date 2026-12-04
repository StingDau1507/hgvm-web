import { useEffect, useRef, useState } from "react";
import { api, authStore, avatarColor, navigate, toast, useApi, useTitle, useUser } from "../lib.jsx";
import { Modal, Spinner } from "../ui.jsx";


export function ProfileAvatar({ p, size = 120 }) {
  return (
    <div className="pf-avatar" style={{ width: size, height: size, background: avatarColor(p.avatar), fontSize: size * 0.45 }}>
      {(p.name || p.display_name || "?").trim()[0]?.toUpperCase()}
      {p.is_kid && <span className="pf-kid">Trẻ em</span>}
    </div>
  );
}

/** Ô nhập PIN 4 số (tự gửi khi đủ 4 số). */
function PinPad({ title, onSubmit, onClose, error }) {
  const [pin, setPin] = useState("");
  const ref = useRef(null);
  useEffect(() => { ref.current && ref.current.focus(); }, []);
  useEffect(() => { if (error) setPin(""); }, [error]);
  const change = (v) => {
    const d = v.replace(/\D/g, "").slice(0, 4);
    setPin(d);
    if (d.length === 4) onSubmit(d);
  };
  return (
    <Modal onClose={onClose}>
      <h2>{title}</h2>
      <p className="muted">Nhập mã PIN 4 số của hồ sơ này.</p>
      <input ref={ref} className="pin-input" type="password" inputMode="numeric" autoComplete="off" value={pin}
        onChange={(e) => change(e.target.value)} placeholder="••••" />
      {error && <p className="warn">{error}</p>}
    </Modal>
  );
}

async function switchTo(p, pin) {
  await api("/api/profiles/switch", { method: "POST", body: { id: p.id, pin } });
  // tải lại toàn bộ trang: mọi dữ liệu (xem tiếp, danh sách, yêu cầu) đổi theo hồ sơ
  location.href = "/";
}

/** "Ai đang xem?" – sau khi đăng nhập (tài khoản có nhiều hồ sơ) hoặc khi bấm Đổi hồ sơ. */
export function ProfilePicker({ canCancel }) {
  useTitle("Ai đang xem?");
  const { data, error } = useApi("/api/profiles");
  const [pinFor, setPinFor] = useState(null);
  const [pinErr, setPinErr] = useState(null);
  if (error) return <div className="pf-page"><p className="warn">{error.message}</p></div>;
  if (!data) return <div className="pf-page"><Spinner /></div>;
  const pick = async (p) => {
    if (p.has_pin && !p.current) { setPinErr(null); setPinFor(p); return; }
    try { await switchTo(p); } catch (e) { toast(e.message, "error"); }
  };
  const submitPin = async (pin) => {
    try { await switchTo(pinFor, pin); } catch (e) { setPinErr(e.message); }
  };
  return (
    <div className="pf-page">
      <h1>Ai đang xem?</h1>
      <div className="pf-grid">
        {data.profiles.map((p) => (
          <button key={p.id} className={"pf-item" + (p.current ? " current" : "")} onClick={() => pick(p)}>
            <ProfileAvatar p={p} />
            <span className="pf-name">{p.name}{p.has_pin ? " 🔒" : ""}</span>
          </button>
        ))}
      </div>
      <div className="row gap center">
        {data.can_manage && <button className="btn" onClick={() => navigate("/profiles")}>Quản lý hồ sơ</button>}
        {canCancel && <button className="btn ghost" onClick={() => history.length > 1 ? history.back() : navigate("/")}>Quay lại</button>}
      </div>
      {pinFor && <PinPad title={`Hồ sơ ${pinFor.name}`} error={pinErr} onSubmit={submitPin} onClose={() => setPinFor(null)} />}
    </div>
  );
}

function ProfileForm({ init, avatars, isMain, onSave, onClose, onDelete }) {
  const [f, setF] = useState({ name: init.name || "", avatar: init.avatar || avatars[0], is_kid: !!init.is_kid, pin: "", clearPin: false, old_pin: "" });
  const [busy, setBusy] = useState(false);
  const save = async (e) => {
    e.preventDefault();
    if (f.pin && !/^\d{4}$/.test(f.pin)) { toast("Mã PIN gồm 4 chữ số", "error"); return; }
    const b = { name: f.name, avatar: f.avatar };
    if (!isMain) b.is_kid = f.is_kid;
    if (f.pin) b.pin = f.pin; else if (f.clearPin) b.pin = "";
    if (f.old_pin) b.old_pin = f.old_pin;
    setBusy(true);
    try { await onSave(b); } catch (e2) { toast(e2.message, "error"); }
    setBusy(false);
  };
  return (
    <Modal onClose={onClose}>
      <h2>{init.id ? `Sửa hồ sơ ${init.name}` : "Thêm hồ sơ"}</h2>
      <form className="form" onSubmit={save}>
        <div className="row gap center"><ProfileAvatar p={{ ...f, is_kid: f.is_kid && !isMain }} size={90} /></div>
        <label>Tên<input value={f.name} maxLength={30} onChange={(e) => setF({ ...f, name: e.target.value })} autoFocus placeholder="vd. Ba, Mẹ, Bé Na" /></label>
        <div className="pf-colors">{avatars.map((a) => (
          <button type="button" key={a} className={"pf-color" + (f.avatar === a ? " on" : "")} style={{ background: avatarColor(a) }}
            onClick={() => setF({ ...f, avatar: a })} aria-label={a} />))}</div>
        {!isMain && <label className="chk"><input type="checkbox" checked={f.is_kid} onChange={(e) => setF({ ...f, is_kid: e.target.checked })} />
          Hồ sơ trẻ em – chỉ thấy phim trong danh mục an toàn cho trẻ (Hoạt hình, Tài liệu…), không sửa được hồ sơ</label>}
        <label>Mã PIN 4 số {init.has_pin ? "(đang có – để trống nếu không đổi)" : "(không bắt buộc)"}
          <input type="password" inputMode="numeric" maxLength={4} autoComplete="new-password" value={f.pin}
            onChange={(e) => setF({ ...f, pin: e.target.value.replace(/\D/g, ""), clearPin: false })} placeholder="••••" /></label>
        {init.has_pin && !init.current && <label>PIN hiện tại của hồ sơ này (cần khi đổi/xoá PIN)
          <input type="password" inputMode="numeric" maxLength={4} value={f.old_pin} onChange={(e) => setF({ ...f, old_pin: e.target.value.replace(/\D/g, "") })} /></label>}
        {init.has_pin && <label className="chk"><input type="checkbox" checked={f.clearPin} onChange={(e) => setF({ ...f, clearPin: e.target.checked, pin: "" })} /> Bỏ mã PIN</label>}
        <p className="muted small">Mã PIN chặn người khác (vd. các bé) mở hồ sơ này. Hồ sơ không có PIN thì ai cũng chọn được.</p>
        <div className="row gap">
          <button className="btn primary" disabled={busy || !f.name.trim()}>{init.id ? "Lưu" : "Thêm"}</button>
          <button type="button" className="btn" onClick={onClose}>Huỷ</button>
          {onDelete && <button type="button" className="btn danger" onClick={onDelete}>Xoá hồ sơ</button>}
        </div>
      </form>
    </Modal>
  );
}

/** Quản lý hồ sơ (/profiles). */
export function ManageProfiles() {
  useTitle("Quản lý hồ sơ");
  const user = useUser();
  const { data, reload } = useApi("/api/profiles");
  const [edit, setEdit] = useState(null);
  if (!data) return <div className="page narrow"><Spinner /></div>;
  if (!data.can_manage) return <div className="page narrow"><h1>Quản lý hồ sơ</h1><p className="muted">Hồ sơ trẻ em không sửa được hồ sơ. Hãy chuyển sang hồ sơ của người lớn.</p>
    <button className="btn" onClick={() => navigate("/profiles/switch")}>Đổi hồ sơ</button></div>;
  const refreshMe = async () => { const r = await api("/api/auth/me"); authStore.set(r.user); };
  const save = async (b) => {
    if (edit.id) await api(`/api/profiles/${edit.id}`, { method: "PATCH", body: b });
    else await api("/api/profiles", { method: "POST", body: b });
    toast("Đã lưu"); setEdit(null); reload(); refreshMe();
  };
  const del = async () => {
    if (!confirm(`Xoá hồ sơ ${edit.name}? Xem tiếp, danh sách và lịch sử của hồ sơ này sẽ mất.`)) return;
    try { await api(`/api/profiles/${edit.id}`, { method: "DELETE" }); toast("Đã xoá"); setEdit(null); reload(); refreshMe(); }
    catch (e) { toast(e.message, "error"); }
  };
  const editable = (p) => user.is_main_profile || p.current;
  return (
    <div className="page narrow">
      <h1>Quản lý hồ sơ</h1>
      <p className="muted">Mỗi người trong nhà một hồ sơ: xem tiếp, danh sách và yêu cầu phim riêng. Tất cả hồ sơ dùng chung giới hạn thiết bị của tài khoản.
        {!user.is_main_profile && " Bạn đang ở hồ sơ phụ nên chỉ sửa được hồ sơ của mình."}</p>
      <div className="pf-grid">
        {data.profiles.map((p) => (
          <button key={p.id} className="pf-item" disabled={!editable(p)} onClick={() => setEdit(p)}>
            <ProfileAvatar p={p} size={100} />
            <span className="pf-name">{p.name}{p.has_pin ? " 🔒" : ""}</span>
            <span className="muted small">{p.is_main ? "Hồ sơ chính" : p.is_kid ? "Trẻ em" : "Hồ sơ phụ"}{p.current ? " · đang dùng" : ""}</span>
          </button>
        ))}
        {user.is_main_profile && data.profiles.length < data.max && (
          <button className="pf-item" onClick={() => setEdit({})}>
            <div className="pf-avatar pf-add" style={{ width: 100, height: 100 }}>+</div>
            <span className="pf-name">Thêm hồ sơ</span>
          </button>
        )}
      </div>
      <div className="row gap center"><button className="btn primary" onClick={() => navigate("/profiles/switch")}>Xong – chọn hồ sơ</button></div>
      {edit && <ProfileForm init={edit} avatars={data.avatars} isMain={!!edit.is_main} onSave={save} onClose={() => setEdit(null)}
        onDelete={edit.id && !edit.is_main && user.is_main_profile ? del : null} />}
    </div>
  );
}
