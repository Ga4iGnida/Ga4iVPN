<script setup lang="ts">
import { onMounted, onUnmounted, ref } from "vue";
import { app, appTray, appWindow } from "skathi:app";
import { dirs, fs } from "skathi:fs";

const DAEMON_URL = "http://127.0.0.1:17777";
const clientDir = dirs.home + "/.ga4ivpn/";
const TOKEN_PATH = clientDir + "api_token.txt";
const PREFS_PATH = clientDir + "arcade.json";

const frame = ref<HTMLIFrameElement | null>(null);
const webViewAvailable = skFeatures.iframe;
const statusText = ref("Подключение к ядру…");
const isConnected = ref(false);
const daemonUp = ref(false);

let trayIcons: { on?: string; off?: string; down?: string } = {};
let lastTrayKey = "";
let pollTimer: ReturnType<typeof setInterval> | null = null;
let unsubClose: (() => void) | null = null;

async function readToken(): Promise<string> {
  try {
    return (await fs.readText(TOKEN_PATH)).trim();
  } catch {
    return "";
  }
}

function isRecord(v: unknown): v is Record<string, unknown> {
  return typeof v === "object" && v !== null && !Array.isArray(v);
}

async function daemonCall(
  method: string,
  path: string,
  body?: Record<string, unknown>,
  timeoutMs = 90000,
): Promise<Record<string, unknown>> {
  const token = await readToken();
  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), timeoutMs);
  try {
    const res = await fetch(`${DAEMON_URL}${path}`, {
      method,
      headers: {
        Authorization: `Bearer ${token}`,
        "Content-Type": "application/json",
      },
      body: body !== undefined ? JSON.stringify(body) : undefined,
      signal: ctrl.signal,
    });
    const parsed: unknown = await res.json();
    return isRecord(parsed) ? parsed : { ok: false, error: "Invalid daemon response" };
  } catch (err) {
    return {
      ok: false,
      error: `Ядро (daemon) не отвечает (${DAEMON_URL}): ${String(err)}`,
    };
  } finally {
    clearTimeout(timer);
  }
}

async function loadTrayIcons(): Promise<void> {
  const entries = [
    ["on", "assets/tray_on.png"],
    ["off", "assets/tray_off.png"],
    ["down", "assets/tray_down.png"],
  ] as const;
  for (const [key, path] of entries) {
    try {
      const res = await fetch(path);
      if (!res.ok) continue;
      const bytes = new Uint8Array(await res.arrayBuffer());
      let bin = "";
      for (let i = 0; i < bytes.length; i++) bin += String.fromCharCode(bytes[i]!);
      trayIcons[key] = `data:image/png;base64,${btoa(bin)}`;
    } catch {}
  }
}

function showMainWindow(): void {
  appWindow.show();
  appWindow.restore();
}

function hideToTray(): void {
  appWindow.hide();
}

function renderTray(conn: boolean, up: boolean, nodeName: string): void {
  if (!appTray.available) return;
  const key = `${up ? 1 : 0}:${conn ? 1 : 0}:${nodeName}`;
  if (key === lastTrayKey) return;
  lastTrayKey = key;
  const icon = !up ? trayIcons.down : conn ? trayIcons.on : trayIcons.off;
  appTray.set({
    ...(icon ? { icon } : {}),
    tooltip: `Ga4iVPN — ${conn ? "ON: " + nodeName : up ? "OFF" : "Ядро OFF"}`,
    onClick: () => showMainWindow(),
    menu: [
      { label: "Открыть GUI", default: true, onSelect: () => showMainWindow() },
      {
        label: conn ? "Отключить VPN" : "Включить VPN",
        disabled: !up,
        onSelect: () => {
          void daemonCall("POST", "/api/toggle", {}, 20000).then(() => pollDaemon());
        },
      },
      { type: "separator" },
      {
        label: "Выход (выключить VPN)",
        onSelect: () => {
          void daemonCall("POST", "/api/shutdown", {}, 4000).finally(() => app.quit());
        },
      },
    ],
  });
}

async function pollDaemon(): Promise<void> {
  const res = await daemonCall("GET", "/api/status", undefined, 3000);
  const up = Boolean(res.ok);
  const st = isRecord(res.status) ? res.status : {};
  const conn = Boolean(st.connected);
  const name = String(st.node_name ?? "");
  daemonUp.value = up;
  isConnected.value = up && conn;
  statusText.value = !up ? "Ядро OFF" : conn ? `ON · ${name}` : "OFF";
  renderTray(conn, up, name);
}

async function handleBridge(method: string, args: unknown[]): Promise<unknown> {
  switch (method) {
    case "arcade_preferences": {
      try {
        const parsed: unknown = JSON.parse(await fs.readText(PREFS_PATH));
        return isRecord(parsed) ? parsed : {};
      } catch {
        return {};
      }
    }
    case "arcade_save": {
      const [fighter, sound, linked] = args;
      if (typeof fighter !== "number" || fighter < 0 || fighter > 2) return false;
      try {
        await fs.write(PREFS_PATH, JSON.stringify({ fighter, sound: Boolean(sound), linked: Boolean(linked) }));
        return true;
      } catch {
        return false;
      }
    }
    case "window_action": {
      const action = String(args[0] ?? "");
      if (action === "tray") hideToTray();
      else if (action === "zoom") appWindow.toggleMaximize();
      return null;
    }
    case "get_bootstrap":
      return daemonCall("GET", "/api/bootstrap", undefined, 5000);
    case "get_status":
      return daemonCall("GET", "/api/status", undefined, 3000);
    case "get_nodes":
      return daemonCall("GET", "/api/nodes", undefined, 3000);
    case "toggle_connect":
      return daemonCall("POST", "/api/toggle", { node_id: args[0] ?? null }, 20000);
    case "connect_node":
      return daemonCall("POST", "/api/connect", { node_id: args[0] }, 20000);
    case "disconnect":
      return daemonCall("POST", "/api/disconnect", {}, 10000);
    case "set_node_engine":
      return daemonCall("POST", "/api/node/engine", { node_id: args[0], engine: args[1] }, 5000);
    case "delete_node":
      return daemonCall("POST", "/api/node/delete", { node_id: args[0] }, 5000);
    case "probe_all":
      return daemonCall(
        "POST",
        "/api/probe",
        { node_ids: null, full_services: Boolean(args[0]), perf_check: Boolean(args[1]) },
        120000,
      );
    case "probe_node":
      return daemonCall(
        "POST",
        "/api/probe",
        { node_ids: [args[0]], full_services: true, perf_check: true },
        60000,
      );
    case "probe_group":
      return daemonCall(
        "POST",
        "/api/probe",
        { node_ids: args[0], full_services: Boolean(args[1]), perf_check: false },
        120000,
      );
    case "set_balancer_mode": {
      const body: Record<string, unknown> = { mode: args[0], trigger: Boolean(args[2]) };
      if (args[1] !== undefined && args[1] !== null) body.enabled = Boolean(args[1]);
      return daemonCall("POST", "/api/balancer/mode", body, 5000);
    }
    case "run_balancer":
      return daemonCall("POST", "/api/balancer/run", { connect_if_idle: args[0] !== false }, 5000);
    case "rename_group":
      return daemonCall("POST", "/api/group/rename", { old_name: args[0], new_name: args[1] }, 10000);
    case "delete_group":
      return daemonCall("POST", "/api/group/delete", { name: args[0] }, 10000);
    case "refresh_group":
      return daemonCall("POST", "/api/group/refresh", { name: args[0] }, 40000);
    case "import_input":
      return daemonCall("POST", "/api/import", { text: args[0], group: args[1] ?? "" }, 25000);
    case "refresh_subs":
      return daemonCall("POST", "/api/subs/refresh", {}, 40000);
    case "save_split_tun":
      return daemonCall("POST", "/api/split-tun", isRecord(args[0]) ? args[0] : {}, 20000);
    case "save_settings":
      return daemonCall("POST", "/api/settings", isRecord(args[0]) ? args[0] : {}, 5000);
    case "get_logs": {
      const res = await daemonCall("GET", "/api/logs", undefined, 5000);
      return Array.isArray(res.logs) ? res.logs : [];
    }
    case "pick_exe_file": {
      try {
        const picks = await showOpenFilePicker({
          multiple: false,
          types: [{ description: "Executable (*.exe)", accept: { "application/octet-stream": [".exe"] } }],
        });
        const handle = picks[0];
        if (!handle) return { ok: false, path: "" };
        const fullPath = fs.pathOf(handle);
        const name = fullPath.split(/[\\/]/).pop() ?? handle.name;
        return { ok: true, path: fullPath, name };
      } catch {
        return { ok: false, path: "" };
      }
    }
    default:
      return { ok: false, error: `Unknown method: ${method}` };
  }
}

function onFrameMessage(ev: Event): void {
  if (!("data" in ev)) return;
  const src = "source" in ev ? ev.source : undefined;
  if (src !== frame.value?.contentWindow) return;
  const msg = ev.data;
  if (!isRecord(msg) || !msg.__ga4i || typeof msg.id !== "number" || typeof msg.method !== "string") return;
  const id = msg.id;
  void handleBridge(msg.method, Array.isArray(msg.args) ? msg.args : [])
    .then((result) => {
      frame.value?.contentWindow?.postMessage({ __ga4i_reply: true, id, result }, "/");
    })
    .catch((err) => {
      frame.value?.contentWindow?.postMessage({ __ga4i_reply: true, id, error: String(err) }, "/");
    });
}

function onCloseRequested(e: Event): void {
  e.preventDefault();
  hideToTray();
}

onMounted(async () => {
  appWindow.setWindowButtonsVisible(false);
  window.addEventListener("message", onFrameMessage);
  appWindow.addEventListener("close-requested", onCloseRequested);
  unsubClose = () => appWindow.removeEventListener("close-requested", onCloseRequested);
  await loadTrayIcons();
  await pollDaemon();
  pollTimer = setInterval(() => void pollDaemon(), 2500);
});

onUnmounted(() => {
  window.removeEventListener("message", onFrameMessage);
  unsubClose?.();
  if (pollTimer) clearInterval(pollTimer);
});
</script>

<template>
  <div class="shell">
    <header class="titlebar" @dblclick="appWindow.toggleMaximize()">
      <div class="brand">
        <span class="glyph">♂</span>
        <span class="name">GA4iVPN</span>
        <span class="tag">SKATHI</span>
      </div>
      <div class="pill" :class="{ on: isConnected, down: !daemonUp }">
        <span class="led"></span>
        <span class="label">{{ statusText }}</span>
      </div>
      <div class="controls">
        <button class="ctl" title="Свернуть в трей" @click="hideToTray">−</button>
        <button class="ctl" title="Развернуть / восстановить" @click="appWindow.toggleMaximize()">□</button>
        <button class="ctl close" title="Закрыть в трей" @click="hideToTray">×</button>
      </div>
    </header>
    <iframe v-if="webViewAvailable" ref="frame" class="view" src="web/index.html" />
    <div v-else class="fallback">WebView2 runtime не найден на этой системе.</div>
  </div>
</template>

<style>
html,
body {
  margin: 0;
  padding: 0;
  height: 100%;
  background: #141719;
  color: #f5f0df;
  font-family: "Segoe UI", system-ui, sans-serif;
  line-metrics: snapped;
  font-dilation: luminance;
  overflow: hidden;
}
.shell {
  display: flex;
  flex-direction: column;
  width: 100%;
  height: 100%;
  background: #141719;
}
.titlebar {
  height: 28px;
  flex-shrink: 0;
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding-left: 10px;
  background: #141719;
  border-bottom: 1px solid #2b2e33;
  app-region: drag;
  user-select: none;
}
.brand {
  display: flex;
  align-items: center;
  gap: 7px;
  font-size: 12px;
  font-weight: 700;
  letter-spacing: 0.4px;
}
.glyph {
  color: #ffbf59;
  font-size: 14px;
}
.name {
  color: #f5f0df;
}
.tag {
  font-size: 10px;
  padding: 1px 5px;
  background: #23262b;
  color: #a8acb1;
  border-radius: 2px;
}
.pill {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 11px;
  color: #a8acb1;
  max-width: 45%;
}
.pill .label {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.led {
  width: 7px;
  height: 7px;
  background: #ffbf59;
  flex-shrink: 0;
}
.pill.on .led {
  background: #99dca1;
}
.pill.on {
  color: #99dca1;
}
.pill.down .led {
  background: #777b80;
}
.controls {
  display: flex;
  height: 100%;
  app-region: no-drag;
}
.ctl {
  width: 38px;
  height: 100%;
  border: 0;
  background: transparent;
  color: #d3d5d9;
  font-size: 15px;
  line-height: 1;
  cursor: pointer;
}
.ctl:hover {
  background: #2e3238;
}
.ctl.close:hover {
  background: #ad4035;
  color: #ffffff;
}
.view {
  flex: 1;
  width: 100%;
  min-height: 0;
  border: 0;
}
.fallback {
  flex: 1;
  display: flex;
  align-items: center;
  justify-content: center;
  color: #ff7967;
  font-size: 14px;
}
</style>
