import { spawnSync } from "node:child_process";
import { mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { resolve } from "node:path";

const root = import.meta.dirname;
const cfg = JSON.parse(readFileSync(resolve(root, "sk.config.json"), "utf8"));
const devCfg = {
  ...cfg,
  name: "ga4ivpn-dev",
  productName: "Ga4iVPN DEV",
  id: "ga4ivpn.dev.desktop",
  window: { ...cfg.window, title: "Ga4iVPN DEV · Proxy" },
  windows: { ...cfg.windows, exeName: "Ga4iVPN-Dev" },
};
const distDir = resolve(root, "dist");
mkdirSync(distDir, { recursive: true });
const cfgPath = resolve(distDir, "dev-sk.config.json");
const outDir = resolve(distDir, "dev");
writeFileSync(cfgPath, JSON.stringify(devCfg, null, 2) + "\n", "utf8");
const res = spawnSync("bun", ["x", "sk", "publish", "--config", cfgPath, "--out", outDir, "--no-sign"], {
  cwd: root,
  stdio: "inherit",
});
if (res.status !== 0) process.exit(res.status ?? 1);
