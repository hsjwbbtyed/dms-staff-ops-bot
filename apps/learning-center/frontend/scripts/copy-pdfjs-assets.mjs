// 把 pdf.js 的 CMap 和标准字体拷到 public/pdfjs/，PDF 里没嵌入的中文字体才能正常显示。npm install 后自动执行。
import { cpSync, existsSync, mkdirSync } from "node:fs";
const src = "node_modules/pdfjs-dist", dst = "public/pdfjs";
if (existsSync(src)) {
  mkdirSync(dst, { recursive: true });
  for (const d of ["cmaps", "standard_fonts"]) cpSync(`${src}/${d}`, `${dst}/${d}`, { recursive: true });
  console.log("pdf.js assets ->", dst);
}
