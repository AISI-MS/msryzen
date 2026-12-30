// Copy static splash assets into dist/ because tsc only emits compiled TypeScript files.
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const srcDir = path.join(root, "src", "renderer");
const dstDir = path.join(root, "dist", "src", "renderer");

fs.mkdirSync(dstDir, { recursive: true });
for (const entry of fs.readdirSync(srcDir)) {
  const srcPath = path.join(srcDir, entry);
  const dstPath = path.join(dstDir, entry);
  if (fs.statSync(srcPath).isFile()) {
    fs.copyFileSync(srcPath, dstPath);
  }
}
