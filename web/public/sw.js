// Service worker tối giản: chỉ để trình duyệt cho "Cài ứng dụng" và hiện trang báo mất mạng.
// KHÔNG lưu đệm API, video hay ảnh (mọi thứ vẫn đi thẳng tới máy chủ, đúng quyền đăng nhập).
const OFFLINE = `<!doctype html><html lang="vi"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>HGVM</title><style>body{margin:0;min-height:100vh;display:flex;align-items:center;justify-content:center;background:#0b0b0f;color:#e5e5ea;
font-family:system-ui,sans-serif;text-align:center;padding:24px}button{margin-top:16px;padding:10px 22px;border:0;border-radius:8px;background:#e11d48;color:#fff;font-size:16px}</style></head>
<body><div><h2>Không kết nối được máy chủ phim</h2><p>Kiểm tra Wi-Fi hoặc mạng di động rồi thử lại.</p><button onclick="location.reload()">Thử lại</button></div></body></html>`;

self.addEventListener("install", () => self.skipWaiting());
self.addEventListener("activate", (e) => e.waitUntil(self.clients.claim()));
self.addEventListener("fetch", (e) => {
  if (e.request.mode !== "navigate") return; // chỉ trang HTML; còn lại trình duyệt tự xử lý
  e.respondWith(fetch(e.request).catch(() => new Response(OFFLINE, { headers: { "Content-Type": "text/html; charset=utf-8" } })));
});
