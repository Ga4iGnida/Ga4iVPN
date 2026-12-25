import { cpSync, mkdirSync, rmSync } from "node:fs";
import { resolve } from "node:path";

const root = import.meta.dirname;
const src = resolve(root, "../web");
const dst = resolve(root, "web");
rmSync(dst, { recursive: true, force: true });
mkdirSync(dst, { recursive: true });
for (const name of ["voices", "fonts", "fighters.png"]) {
  cpSync(resolve(src, name), resolve(dst, name), { recursive: true });
}
cpSync(resolve(src, "icon.png"), resolve(root, "icon.png"));
