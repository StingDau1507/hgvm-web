import { Resvg } from "@resvg/resvg-js";
import fs from "fs";
const fonts = ["/fonts/NotoSansDisplay-Black.ttf", "/fonts/NotoSans-Bold.ttf"];
const jobs = JSON.parse(process.argv[2]);
for (const [src, out, w] of jobs) {
  const r = new Resvg(fs.readFileSync(src, "utf8"), { fitTo: { mode: "width", value: w },
    font: { fontFiles: fonts, loadSystemFonts: false, defaultFontFamily: "Noto Sans" } });
  fs.writeFileSync(out, r.render().asPng());
}
