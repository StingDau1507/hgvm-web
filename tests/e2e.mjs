// Test end-to-end bằng Chrome thật: node tests/e2e.mjs
import { spawn } from "child_process";
import fs from "fs";
import path from "path";
import { createRequire } from "module";
import { fileURLToPath } from "url";

const require = createRequire(import.meta.url);
const { chromium } = require(process.env.PLAYWRIGHT_PATH || "/opt/npm-tools/node_modules/playwright");
const ROOT = path.dirname(path.dirname(fileURLToPath(import.meta.url)));
const SHOTS = process.env.SHOTS || "/tmp/hgvm-shots";
const DATA = "/tmp/hgvm-e2e-data";
const MEDIA = process.env.HGVM_TEST_MEDIA || "/tmp/hgvm-media";
const PORT = 8799;
const BASE = `http://127.0.0.1:${PORT}`;
fs.rmSync(DATA, { recursive: true, force: true });
fs.mkdirSync(SHOTS, { recursive: true });

const server = spawn(process.env.PYTHON || "python3", ["-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", String(PORT)], {
  cwd: ROOT, env: { ...process.env, HGVM_DATA_DIR: DATA, HGVM_ROOTS: `xpen240=${MEDIA}/xpen240,xpen250=${MEDIA}/xpen250`,
    HGVM_SCHEDULER: "0", HGVM_COOKIE_SECURE: "0", HGVM_HWACCEL: "none", HGVM_SITE_NAME: "HGVM" },
  stdio: ["ignore", fs.openSync("/tmp/hgvm-e2e-server.log", "w"), fs.openSync("/tmp/hgvm-e2e-server.log", "a")],
});
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
for (let i = 0; i < 100; i++) { try { if ((await fetch(BASE + "/healthz")).ok) break; } catch { /* */ } await sleep(150); }

const results = [];
const check = (name, ok, detail = "") => { results.push({ name, ok, detail }); console.log(`${ok ? "✔" : "✘"} ${name}${detail ? " — " + detail : ""}`); };
const browser = await chromium.launch({ executablePath: process.env.CHROME_PATH || "/usr/bin/google-chrome", headless: true,
  args: ["--autoplay-policy=no-user-gesture-required", "--no-sandbox"] });
const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 }, locale: "vi-VN" });
const page = await ctx.newPage();
const consoleErrors = [];
page.on("console", (m) => { if (m.type() === "error") consoleErrors.push(m.text()); });
page.on("pageerror", (e) => consoleErrors.push("pageerror: " + e.message));
const urls = [];
page.on("request", (r) => urls.push(r.url()));
const shot = (name) => page.screenshot({ path: path.join(SHOTS, name + ".png") });

try {
  // 1. khởi tạo
  await page.goto(BASE + "/");
  await page.waitForURL(/\/setup/);
  check("Lần đầu chuyển tới trang khởi tạo", true);
  await shot("01-setup");
  const inputs = page.locator(".form input");
  await inputs.nth(0).fill("vuminh");
  await inputs.nth(1).fill("Minh");
  await inputs.nth(2).fill("matkhau-rat-manh");
  await inputs.nth(3).fill("matkhau-rat-manh");
  await page.click("button.btn.primary");
  await page.waitForURL(/\/admin/);
  check("Tạo admin và vào trang quản trị", true);
  for (let i = 0; i < 100; i++) {
    const st = await page.evaluate(() => fetch("/api/admin/scan").then((r) => r.json()));
    if (st.last_scans.length && !st.scan.running) break;
    await sleep(300);
  }
  await page.reload();
  await page.waitForSelector(".stat");
  await sleep(500);
  await shot("02-admin-dashboard");
  const movies = await page.locator(".stat").first().locator(".stat-v").innerText();
  check("Dashboard đếm đúng số phim lẻ", movies === "5", movies);

  // 2. trang chủ
  await page.click("header .logo");
  await page.waitForSelector(".hero");
  await sleep(1200);
  await shot("03-home");
  const rowTitles = await page.locator(".row-head h2").allInnerTexts();
  check("Trang chủ có các hàng phim", rowTitles.length >= 5, rowTitles.join(" | "));
  // nội dung banner không bị hàng phim đầu tiên đè lên (nhiều cỡ màn hình)
  const overlaps = [];
  for (const [w, h] of [[1280, 720], [1366, 768], [1440, 900], [1920, 1080], [844, 390], [390, 844]]) {
    await page.setViewportSize({ width: w, height: h });
    await sleep(250);
    const gap = await page.evaluate(() => {
      const b = document.querySelector(".hero-body").getBoundingClientRect();
      const r = document.querySelector(".rows .row-sec").getBoundingClientRect();
      return Math.round(r.top - b.bottom);
    });
    if (gap < 16) overlaps.push(`${w}x${h}: ${gap}px`);
  }
  await page.setViewportSize({ width: 1440, height: 900 });
  check("Banner không bị hàng phim đè lên", overlaps.length === 0, overlaps.join(", "));
  await page.mouse.wheel(0, 700);
  await sleep(600);
  await shot("04-home-rows");

  // 3. trang phim + phát
  await page.goto(BASE + "/search?q=dune");
  await page.waitForSelector(".grid .card");
  await shot("05-search");
  await page.click(".grid .card");
  await page.waitForSelector(".t-info");
  await sleep(800);
  await shot("06-title-movie");
  await page.click(".t-info .btn.primary");
  await page.waitForURL(/\/watch\//);
  await page.waitForFunction(() => { const v = document.querySelector("video"); return v && v.currentTime > 3; }, null, { timeout: 30000 });
  const src = await page.evaluate(() => document.querySelector("video").src);
  check("Video phát được (remux H.264)", true, `src=${src.slice(0, 30)}…`);
  check("Thẻ video chỉ có blob:, không có link file", src.startsWith("blob:"));
  const cues = await page.evaluate(async () => {
    for (let i = 0; i < 40; i++) { const t = document.querySelector("video").textTracks[0]; if (t && t.cues && t.cues.length) return t.cues.length; await new Promise((r) => setTimeout(r, 200)); }
    return 0;
  });
  check("Phụ đề tiếng Việt tự bật", cues > 0, `${cues} dòng`);
  await page.mouse.move(700, 500);
  await sleep(300);
  await shot("07-player");
  // tua xa ra ngoài vùng đã tải
  await page.evaluate(() => { document.querySelector("video").currentTime = 55; });
  await page.waitForFunction(() => { const v = document.querySelector("video"); return v.currentTime > 56 && !v.paused; }, null, { timeout: 30000 });
  check("Tua tới 55s và phát tiếp", true, String(await page.evaluate(() => document.querySelector("video").currentTime.toFixed(1))));
  // đổi âm thanh qua menu
  await page.mouse.move(700, 600);
  await page.click('button[title="Phụ đề & âm thanh"]');
  await sleep(300);
  await shot("08-player-menu");
  await page.locator(".p-col").nth(1).locator("button").nth(1).click();
  await page.waitForFunction(() => { const v = document.querySelector("video"); return v.currentTime > 56 && !v.paused; }, null, { timeout: 30000 });
  check("Đổi track âm thanh, giữ vị trí", true);
  await page.goBack();
  await page.waitForSelector(".t-info");
  await sleep(1500);
  const resumeText = await page.locator(".t-info .btn.primary").innerText();
  check("Trang phim hiện nút Xem tiếp", resumeText.includes("Xem tiếp"), resumeText);

  // 4. HEVC 10-bit -> chuyển mã
  await page.goto(BASE + "/search?q=nhung manh ghep");
  await page.waitForSelector(".grid .card");
  await page.click(".grid .card");
  await page.waitForSelector(".t-info .btn.primary");
  await page.click(".t-info .btn.primary");
  await page.waitForFunction(() => { const v = document.querySelector("video"); return v && v.currentTime > 3; }, null, { timeout: 40000 });
  const badge = await page.locator(".p-badge").innerText().catch(() => "");
  check("HEVC 10-bit phát được (chuyển mã khi trình duyệt không hỗ trợ)", true, badge || "phát gốc");

  // 5. phim bộ: chọn tập 2, có nút tập tiếp
  await page.goto(BASE + "/browse?kind=tv");
  await page.waitForSelector(".grid .card");
  await shot("09-browse-tv");
  await page.locator(".grid .card", { hasText: "Bản Tin Mật" }).click();
  await page.waitForSelector(".eps .ep");
  await sleep(600);
  await shot("10-title-tv");
  await page.locator(".eps .ep").nth(1).click();
  await page.waitForFunction(() => { const v = document.querySelector("video"); return v && v.currentTime > 2; }, null, { timeout: 30000 });
  const hasNext = await page.locator('button[title="Tập tiếp (N)"]').count();
  check("Phim bộ: phát tập 2, có nút tập tiếp", hasNext === 1);
  await page.evaluate(() => { const v = document.querySelector("video"); v.currentTime = v.duration - 3; });
  await page.waitForURL(/e=e_/, { timeout: 30000 });
  await page.waitForFunction(() => document.querySelector(".p-title") && document.querySelector(".p-title").innerText.includes("Tập 3"), null, { timeout: 30000 });
  check("Hết tập tự chuyển sang tập 3", true);

  // 6. không có link media lộ ra
  const leaked = urls.filter((u) => /\.(mp4|mkv|m3u8|m4s|ts)(\?|$)/i.test(u) || u.includes("/media/") || u.includes("xpen"));
  check("Không request nào lộ đường dẫn/đuôi video", leaked.length === 0, leaked.slice(0, 3).join(", "));

  // 7. trang quản trị
  for (const [p, name] of [["/admin/library", "11-admin-library"], ["/admin/users", "12-admin-users"], ["/admin/settings", "13-admin-settings"], ["/admin/categories", "14-admin-categories"]]) {
    await page.goto(BASE + p);
    await page.waitForSelector(".admin main h1");
    await sleep(500);
    await shot(name);
  }
  await page.goto(BASE + "/admin/library?status=review");
  await page.waitForSelector(".tbl tbody tr");
  await page.click(".tbl tbody tr");
  await page.waitForSelector(".form input");
  await page.locator(".form input").first().fill("Phim Ngẫu Nhiên Đã Sửa");
  await page.click("text=Lưu");
  await sleep(600);
  await shot("15-admin-title-edit");
  const edited = await page.evaluate(() => fetch("/api/search?q=ngau nhien da sua").then((r) => r.json()).then((d) => d.items.length));
  check("Sửa tên phim trong admin và tìm được", edited === 1);
  await page.goto(BASE + "/admin/users");
  await page.fill('input[placeholder^="Ghi chú"]', "Bà ngoại");
  await page.click("text=Tạo link mời");
  await page.waitForSelector(".invite-link code");
  const link = await page.locator(".invite-link code").innerText();
  check("Tạo link mời", link.includes("/invite/"), link);

  // 8. người dùng mới qua link mời
  const ctx2 = await browser.newContext({ viewport: { width: 390, height: 844 }, deviceScaleFactor: 2, isMobile: true, hasTouch: true });
  const m = await ctx2.newPage();
  m.on("pageerror", (e) => consoleErrors.push("mobile pageerror: " + e.message));
  await m.goto(link);
  await m.waitForSelector(".form input");
  const mi = m.locator(".form input");
  await mi.nth(0).fill("bangoai"); await mi.nth(1).fill("Bà ngoại"); await mi.nth(2).fill("matkhau-ba-ngoai"); await mi.nth(3).fill("matkhau-ba-ngoai");
  await m.click("button.btn.primary");
  await m.waitForSelector(".hero");
  await sleep(1000);
  await m.screenshot({ path: path.join(SHOTS, "16-mobile-home.png") });
  check("Đăng ký qua link mời (mobile)", true);
  const adminLink = await m.locator('a[href="/admin"]').count();
  check("Người xem thường không thấy menu Quản trị", adminLink === 0);
  await m.goto(BASE + "/search?q=ha canh");
  await m.waitForSelector(".grid .card");
  await m.click(".grid .card");
  await m.waitForSelector(".eps .ep");
  await sleep(500);
  await m.screenshot({ path: path.join(SHOTS, "17-mobile-title.png"), fullPage: false });
  await ctx2.close();

  check("Không có lỗi JavaScript", consoleErrors.filter((e) => !e.includes("favicon")).length === 0, consoleErrors.slice(0, 5).join(" | "));
} catch (e) {
  check("Lỗi kịch bản", false, e.message.split("\n")[0]);
  await shot("99-failure").catch(() => {});
} finally {
  await browser.close();
  server.kill();
}
const failed = results.filter((r) => !r.ok);
console.log(`\n${results.length - failed.length}/${results.length} đạt`);
process.exit(failed.length ? 1 : 0);
