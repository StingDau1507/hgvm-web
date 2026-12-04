package main

import (
	"html"
	"net/http"
	"strings"
)

const pageHead = `<!doctype html><html lang="vi"><head><meta charset="utf-8"><title>HGVM Phim</title>
<meta name="viewport" content="width=device-width,initial-scale=1">
<style>
*{box-sizing:border-box}body{font-family:"Segoe UI",system-ui,sans-serif;background:#141414;color:#eee;margin:0;min-height:100vh;
display:flex;align-items:center;justify-content:center}
.box{width:380px;max-width:92vw;background:#1c1c1c;border-radius:12px;padding:32px 30px;box-shadow:0 10px 40px #000a}
.logo{color:#e50914;font-weight:800;font-size:30px;letter-spacing:1px;margin-bottom:6px}
h1{font-size:20px;margin:0 0 6px}p{color:#aaa;line-height:1.5;margin:6px 0}
label{display:block;font-size:13px;color:#bbb;margin:14px 0 6px}
input{width:100%;padding:12px;font-size:16px;border-radius:7px;border:1px solid #444;background:#262626;color:#fff;outline:none}
input:focus{border-color:#e50914}
button{width:100%;padding:12px;margin-top:18px;font-size:16px;border:0;border-radius:7px;background:#e50914;color:#fff;font-weight:600;cursor:pointer}
button:disabled{opacity:.6;cursor:default}button.ghost{background:#333}
.err{color:#ff6b6b;margin-top:12px;min-height:1.2em;white-space:pre-wrap}
.code{font-size:34px;letter-spacing:6px;font-weight:700;text-align:center;margin:14px 0;color:#fff}
.spin{width:38px;height:38px;border:4px solid #333;border-top-color:#e50914;border-radius:50%;animation:s 1s linear infinite;margin:18px auto}
@keyframes s{to{transform:rotate(360deg)}}
.row{display:flex;justify-content:space-between;gap:10px;padding:7px 0;border-bottom:1px solid #2a2a2a;font-size:14px}
.row span:first-child{color:#999}pre{font-size:11px;color:#888;white-space:pre-wrap;max-height:160px;overflow:auto}
a{color:#e5e5e5}
</style></head><body><div class="box"><div class="logo">HGVM</div>`

const loginBody = `<div id="f">
<h1>Đăng nhập</h1><p>Dùng tài khoản xem phim của gia đình. Đăng nhập một lần, lần sau mở là xem.</p>
<label>Tên đăng nhập</label><input id="u" autocomplete="username" autofocus>
<label>Mật khẩu</label><input id="p" type="password" autocomplete="current-password">
<div id="tw" style="display:none"><label>Mã xác thực 2 bước</label><input id="t" inputmode="numeric" maxlength="6"></div>
<button id="go">Đăng nhập</button><div class="err" id="err"></div></div>
<div id="w" style="display:none;text-align:center"><div class="spin"></div><p id="wm">Đang đăng nhập…</p>
<div id="pc" style="display:none"><p>Bạn đang ở ngoài mạng nhà: cần quản trị duyệt máy này (Telegram / trang Quản trị).<br>Mã thiết bị:</p>
<div class="code" id="code"></div><p>Giữ cửa sổ này mở, tối đa 15 phút.</p></div></div>
<script>
const $=id=>document.getElementById(id);
async function go(){$('err').textContent='';$('go').disabled=true;
 await fetch('/__hgvm/api/enroll',{method:'POST',headers:{'X-HGVM':'1','Content-Type':'application/json'},
  body:JSON.stringify({username:$('u').value,password:$('p').value,totp:$('t').value})});
 $('f').style.display='none';$('w').style.display='block';poll()}
async function poll(){const d=await (await fetch('/__hgvm/api/state')).json();
 if(d.done||d.configured&&!d.busy){location.href='/';return}
 if(!d.busy){$('w').style.display='none';$('f').style.display='block';$('go').disabled=false;$('err').textContent=d.error||'';
  if(d.need_totp){$('tw').style.display='block';$('t').focus()}return}
 if(d.pending){$('pc').style.display='block';$('code').textContent=d.pending;$('wm').textContent='Chờ quản trị duyệt…'}
 setTimeout(poll,1500)}
$('go').onclick=go;document.addEventListener('keydown',e=>{if(e.key==='Enter'&&$('f').style.display!=='none')go()});
fetch('/__hgvm/api/state').then(r=>r.json()).then(d=>{if(d.busy){$('f').style.display='none';$('w').style.display='block';poll()}});
</script>`

const connectingBody = `<div style="text-align:center"><h1>Đang kết nối máy chủ…</h1><div class="spin"></div>
<p id="m">Ở ngoài mạng nhà, lần đầu nối đường hầm có thể mất 10–30 giây.</p><p class="err" id="e">__ERR__</p>
<p><a href="/__hgvm/settings">Cài đặt kết nối</a></p></div>
<script>
async function t(){try{const d=await (await fetch('/__hgvm/api/state')).json();
 if(!d.configured){location.href='/__hgvm/login';return}
 if(d.route==='home'||d.route==='tunnel'){location.href='/';return}
 document.getElementById('e').textContent=d.route_error||''}catch(e){}setTimeout(t,1500)}
setTimeout(t,1000);
</script>`

const settingsBody = `<h1>Cài đặt app</h1>
<div class="row"><span>Phiên bản</span><span id="v"></span></div>
<div class="row"><span>Tài khoản</span><span id="us"></span></div>
<div class="row"><span>Tên máy</span><span id="dv"></span></div>
<div class="row"><span>Kết nối</span><span id="rt"></span></div>
<div id="up" style="display:none"><p>Có bản mới <b id="nv"></b>: <span id="nn"></span></p><button id="ub">Cập nhật ngay</button></div>
<label><input type="checkbox" id="ft" style="width:auto"> Luôn đi đường hầm (kể cả khi ở nhà – để thử)</label>
<button class="ghost" onclick="location.href='/'">← Về trang phim</button>
<button id="lo">Đăng xuất máy này</button>
<div class="err" id="err"></div><pre id="tu"></pre>
<script>
const $=id=>document.getElementById(id),H={method:'POST',headers:{'X-HGVM':'1'}};
const RT={home:'🏠 Mạng nhà',tunnel:'🔒 Đường hầm riêng',connecting:'Đang kết nối…'};
async function load(){const d=await (await fetch('/__hgvm/api/state')).json();
 $('v').textContent=d.version;$('us').textContent=d.user||'(chưa đăng nhập)';$('dv').textContent=d.device;
 $('rt').textContent=RT[d.route]||d.route;$('ft').checked=d.force_tunnel;$('tu').textContent=d.tunnel||'';
 $('err').textContent=d.route_error||'';
 if(d.update){$('up').style.display='block';$('nv').textContent=d.update.version;$('nn').textContent=d.update.notes||''}}
$('ft').onchange=async()=>{await fetch('/__hgvm/api/force?on='+($('ft').checked?1:0),H);setTimeout(load,1500)};
$('lo').onclick=async()=>{if(!confirm('Đăng xuất máy này? Lần sau phải đăng nhập lại (ngoài mạng nhà cần quản trị duyệt).'))return;
 await fetch('/__hgvm/api/logout',H);location.href='/__hgvm/login'};
$('ub').onclick=async()=>{$('ub').disabled=true;$('ub').textContent='Đang tải bản mới…';
 const r=await fetch('/__hgvm/api/update',H);if(!r.ok){$('err').textContent=await r.text();$('ub').disabled=false;$('ub').textContent='Cập nhật ngay'}
 else $('ub').textContent='Đang khởi động lại…'};
load();setInterval(load,4000);
</script>`

func servePage(w http.ResponseWriter, kind, errMsg string) {
	body := map[string]string{"login": loginBody, "connecting": connectingBody, "settings": settingsBody}[kind]
	body = strings.Replace(body, "__ERR__", html.EscapeString(errMsg), 1)
	w.Header().Set("Content-Type", "text/html; charset=utf-8")
	w.Header().Set("Cache-Control", "no-store")
	w.Write([]byte(pageHead + body + "</div></body></html>"))
}
