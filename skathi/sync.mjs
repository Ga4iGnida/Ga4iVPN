import { cpSync, existsSync, mkdirSync, rmSync } from "node:fs";
import { resolve } from "node:path";

const root = import.meta.dirname;
const srcWeb = resolve(root, "..", "web");
const dstWeb = resolve(root, "web");
const dstAssets = resolve(root, "assets");

if (existsSync(dstWeb)) rmSync(dstWeb, { recursive: true, force: true });
cpSync(srcWeb, dstWeb, { recursive: true });
mkdirSync(dstAssets, { recursive: true });
cpSync(resolve(srcWeb, "icon.png"), resolve(root, "icon.png"));
console.log("Synced web/ and icon.png -> skathi/");
