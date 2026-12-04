// Build giao diện: node web/build.mjs  (cần esbuild + react + react-dom; trên máy build dùng `npm ci` trong web/)
import { createRequire } from "module";
import fs from "fs";
import path from "path";
import { fileURLToPath } from "url";

const here = path.dirname(fileURLToPath(import.meta.url));
const extra = process.env.NODE_EXTRA_PATH ? [process.env.NODE_EXTRA_PATH] : [];
const require = createRequire(import.meta.url);
let esbuild;
try { esbuild = require("esbuild"); } catch { esbuild = require(path.join(extra[0] || "", "esbuild")); }

const out = path.join(here, "dist");
fs.rmSync(out, { recursive: true, force: true });
fs.mkdirSync(path.join(out, "assets"), { recursive: true });

const watch = process.argv.includes("--watch");
// Trang quản trị nằm ở chunk riêng (nạp động). Máy chủ chỉ trả các chunk trong protected.json cho
// admin/biên tập viên đang ở mạng nhà/Tailscale – người ngoài "view source" không thấy code quản trị.
const ctx = await esbuild.context({
  entryPoints: { app: path.join(here, "src", "main.jsx") },
  bundle: true, splitting: true, minify: !watch, sourcemap: watch ? "inline" : false, format: "esm",
  target: ["chrome90", "safari15", "firefox90"], metafile: true,
  outdir: path.join(out, "assets"), entryNames: "[name]", chunkNames: "c-[hash]", jsx: "automatic", loader: { ".js": "jsx" },
  nodePaths: [path.join(here, "node_modules"), ...extra], define: { "process.env.NODE_ENV": watch ? '"development"' : '"production"' },
  legalComments: "none", logLevel: "info",
});
const res = await ctx.rebuild();
const protectedFiles = Object.entries(res.metafile.outputs)
  .filter(([, o]) => o.entryPoint && o.entryPoint.replaceAll("\\", "/").endsWith("src/admin/admin.jsx"))
  .map(([f]) => path.relative(out, f).replaceAll("\\", "/"));
if (!protectedFiles.length) throw new Error("Không tách được chunk quản trị");
fs.writeFileSync(path.join(out, "protected.json"), JSON.stringify(protectedFiles));
for (const [f, o] of Object.entries(res.metafile.outputs)) {  // chunk công khai không được chứa code quản trị
  if (!protectedFiles.includes(path.relative(out, f).replaceAll("\\", "/")) && Object.keys(o.inputs).some((i) => i.includes("src/admin/")))
    throw new Error("Code quản trị lọt vào file công khai: " + f);
}
const v = Date.now().toString(36);
fs.writeFileSync(path.join(out, "index.html"), fs.readFileSync(path.join(here, "index.html"), "utf8").replaceAll("__V__", v));
for (const f of fs.readdirSync(path.join(here, "public"))) fs.copyFileSync(path.join(here, "public", f), path.join(out, f));
if (watch) await ctx.watch(); else await ctx.dispose();
