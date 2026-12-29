<script setup lang="ts">
import { onMounted, onUnmounted } from "vue";
import { app, appFiles, appTray, appWindow } from "skathi:app";
import { dlopen } from "skathi:ffi";
import Arcade from "./arcade/Arcade.vue";
import { confirmAction, mount, sessionSnapshot } from "./arcade/controller.js";
import { disposeVoice, playVoice, setVoiceVolume } from "./voice";

const kernel = dlopen("kernel", {
  GetEnvironmentVariableW: { args: ["wstring", "buffer", "u32"], returns: "u32" },
  SetEnvironmentVariableW: { args: ["wstring", "wstring"], returns: "bool" },
});

function takeEnv(name: string): string {
  const buf = new Uint16Array(128);
  const size = kernel.symbols.GetEnvironmentVariableW(name, buf, buf.length);
  kernel.symbols.SetEnvironmentVariableW(name, null);
  return size > 0 && size < buf.length ? String.fromCharCode(...buf.subarray(0, size)) : "";
}

const token = takeEnv("GA4I_TOKEN");
const startMinimized = takeEnv("GA4I_MINIMIZED") === "1";
const devMode = takeEnv("GA4I_DEV") === "1";
const APP_NAME = devMode ? "Ga4iVPN DEV" : "Ga4iVPN";
const DAEMON_URL = devMode ? "http://127.0.0.1:18777" : "http://127.0.0.1:17777";
const PROBE_URL = devMode ? "http://127.0.0.1:18778" : "http://127.0.0.1:17778";
let trayIcons: { on?: string; off?: string; down?: string } = {};
let lastTrayKey = "";
let pollTimer: ReturnType<typeof setInterval> | null = null;
let unsubClose: (() => void) | null = null;
let unmounted = false;
let windowHidden = startMinimized;
let lastConnected = false;

function isRecord(v: unknown): v is Record<string, unknown> {
  return typeof v === "object" && v !== null && !Array.isArray(v);
}

async function daemonCall(
  method: string,
  path: string,
  body?: Record<string, unknown>,
  timeoutMs = 90000,
): Promise<Record<string, unknown>> {
  if (!token) return { ok: false, error: "Запустите клиент через start.bat" };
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
    if (isRecord(parsed) && isRecord(parsed.status)) {
      const st = parsed.status;
      lastConnected = Boolean(st.connected);
      renderTray(lastConnected, true, String(st.node_name ?? ""));
    }
    return isRecord(parsed) ? parsed : { ok: false, error: "Invalid daemon response" };
  } catch (err) {
    if (path === "/api/status" || path === "/api/bootstrap") renderTray(false, false, "");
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
  windowHidden = false;
  appWindow.show();
  appWindow.restore();
}

function hideToTray(notify = true): void {
  windowHidden = true;
  appWindow.hide();
  if (notify) {
    const message = lastConnected
      ? "Окно свёрнуто в трей — VPN продолжает работать. Полный выход: ПКМ по иконке в трее."
      : "Окно свёрнуто в трей. Полный выход: ПКМ по иконке в трее.";
    void daemonCall("POST", "/api/notify", { title: APP_NAME, message }, 3000);
  }
}

let trayActionBusy = false;
async function trayAction(quit: boolean, wasConnected: boolean): Promise<void> {
  if (trayActionBusy) {
    showMainWindow();
    return;
  }
  trayActionBusy = true;
  try {
    const snapshot = await daemonCall("GET", "/api/status", undefined, 3000);
    const status = isRecord(snapshot.status) ? snapshot.status : undefined;
    if (!quit && (!status || Boolean(status.connected) !== wasConnected)) {
      showMainWindow();
      return;
    }
    const game = (isRecord(snapshot.guardian) && snapshot.guardian.game) ||
      (isRecord(status?.balancer) && status.balancer.game_hold);
    if ((status?.connected && game) || (!status && (wasConnected || lastConnected))) {
      showMainWindow();
      const action = quit ? "Выйти и отключить VPN" : "Отключить VPN";
      const warning = game ? "Игра запущена. Можно потерять связь с игровым сервером." :
        "Не удалось проверить состояние подключения. При выходе VPN может отключиться.";
      if (!await confirmAction(warning + " " + action + "?", action)) return;
    }
    const expected = status ? sessionSnapshot(status) : undefined;
    const res = await daemonCall("POST", quit ? "/api/shutdown" : "/api/toggle",
      {source:"tray", expected}, quit ? 10000 : 45000);
    if (res.conflict || (!quit && !res.ok)) {
      showMainWindow();
      return;
    }
    if (!quit) return;
    if (!res.ok) {
      // Avoid leaving a probe process behind if the daemon has already exited.
      try {
        await fetch(PROBE_URL + "/shutdown", {
          method: "POST",
          headers: { Authorization: "Bearer " + token },
        });
      } catch {}
    }
    app.quit();
  } finally {
    trayActionBusy = false;
  }
}

function renderTray(conn: boolean, up: boolean, nodeName: string): void {
  if (!appTray.available) return;
  const key = `${up ? 1 : 0}:${conn ? 1 : 0}:${nodeName}`;
  if (key === lastTrayKey) return;
  lastTrayKey = key;
  const icon = !up ? trayIcons.down : conn ? trayIcons.on : trayIcons.off;
  const rawTip = `${APP_NAME} — ${conn ? "ON: " + nodeName : up ? "OFF" : "Ядро OFF"}`;
  appTray.set({
    ...(icon ? { icon } : {}),
    tooltip: rawTip.length > 127 ? rawTip.slice(0, 126) + "…" : rawTip,
    onClick: () => showMainWindow(),
    menu: [
      { label: "Открыть Ga4iVPN", default: true, onSelect: () => showMainWindow() },
      {
        label: conn ? "Отключить VPN" : "Включить VPN",
        disabled: !up,
        onSelect: () => { void trayAction(false, conn); },
      },
      { type: "separator" },
      {
        label: "Выход (выключить VPN)",
        onSelect: () => { void trayAction(true, conn); },
      },
    ],
  });
}

const host = {
  arcade_voice: playVoice,
  arcade_volume: setVoiceVolume,
  arcade_preferences: async () => {
    const prefs = (await daemonCall("GET", "/api/prefs", undefined, 3000)).prefs;
    return isRecord(prefs) ? prefs : {};
  },
  arcade_save: async (fighter: number, sound: boolean, linked: boolean, compact = false, volume = 100, intro_seen = false) =>
    (await daemonCall("POST", "/api/prefs", { fighter, sound, linked, compact, volume, intro_seen }, 3000)).ok,
  window_action(action: string) {
    if (action === "tray") hideToTray(true);
    else if (action === "min") appWindow.minimize();
    else if (action === "resize") appWindow.startResizeDragging("SouthEast");
    else if (action === "zoom") appWindow.toggleMaximize();
  },
  get_bootstrap: () => daemonCall("GET", "/api/bootstrap", undefined, 5000),
  get_status: () => daemonCall("GET", "/api/status", undefined, 3000),
  get_nodes: () => daemonCall("GET", "/api/nodes", undefined, 3000),
  toggle_connect: (node_id: string | null, expected?: Record<string, unknown>) =>
    daemonCall("POST", "/api/toggle", { node_id, expected }, 45000),
  connect_node: (node_id: string, expected?: Record<string, unknown>) =>
    daemonCall("POST", "/api/connect", { node_id, expected, source:"ui.server" }, 45000),
  set_node_engine: (node_id: string, engine: string) => daemonCall("POST", "/api/node/engine", { node_id, engine }, 5000),
  set_node_role: (node_id: string, role: string) => daemonCall("POST", "/api/node/role", { node_id, role }, 5000),
  delete_node: (node_id: string, expected: Record<string, unknown>) => daemonCall("POST", "/api/node/delete", {node_id, expected}, 15000),
  probe_all: (full_services: boolean, perf_check: boolean) =>
    daemonCall("POST", "/api/probe", {node_ids:null, full_services, perf_check}, 120000),
  probe_node: (id: string) =>
    daemonCall("POST", "/api/probe", { node_ids:[id], full_services:true, perf_check:true }, 60000),
  probe_group: (node_ids: string[], full_services: boolean) =>
    daemonCall("POST", "/api/probe", { node_ids, full_services, perf_check:false }, 120000),
  set_balancer_mode: (mode: string, enabled?: boolean, trigger = false, expected?: Record<string, unknown>) =>
    daemonCall("POST", "/api/balancer/mode", {mode, enabled, trigger, expected}, 5000),
  cancel_search: (id: number) => daemonCall("POST", "/api/balancer/cancel", {id}, 5000),
  search_group: (group: string, expected: Record<string, unknown>) =>
    daemonCall("POST", "/api/balancer/group", {group, expected}, 5000),
  run_balancer: (connect_if_idle: boolean, expected: Record<string, unknown>) =>
    daemonCall("POST", "/api/balancer/run", {connect_if_idle, expected}, 5000),
  rename_group: (old_name: string, new_name: string) =>
    daemonCall("POST", "/api/group/rename", {old_name, new_name}, 10000),
  delete_group: (name: string, expected: Record<string, unknown>, expected_ids: string[]) => daemonCall("POST", "/api/group/delete", {name, expected, expected_ids}, 15000),
  refresh_group: (name: string, expected: Record<string, unknown>) =>
    daemonCall("POST", "/api/group/refresh", {name, expected}, 40000),
  import_input: (text: string, group: string, expected: Record<string, unknown>) =>
    daemonCall("POST", "/api/import", {text, group, expected}, 25000),
  refresh_subs: (expected: Record<string, unknown>) => daemonCall("POST", "/api/subs/refresh", {expected}, 40000),
  route_check: (host: string) => daemonCall("POST", "/api/route-check", {host}, 25000),
  save_split_tun: (data: Record<string,unknown>, expected?: Record<string,unknown>) =>
    daemonCall("POST", "/api/split-tun", {...data, expected}, 45000),
  save_settings: (data: Record<string,unknown>, expected?: Record<string,unknown>) =>
    daemonCall("POST", "/api/settings", {...data, expected}, 45000),
  export_profile: () => daemonCall("GET", "/api/config/export", undefined, 10000),
  import_profile: (data: Record<string,unknown>, expected?: Record<string,unknown>) =>
    daemonCall("POST", "/api/config/import", {...data, expected}, 45000),
  set_autostart: (enabled: boolean) => daemonCall("POST", "/api/autostart", { enabled }, 5000),
  open_path: (path: string) => daemonCall("POST", "/api/open-path", { path }, 5000),
  is_window_hidden: () => windowHidden,
  export_diagnostics: () => daemonCall("POST", "/api/diagnostics", {}, 15000),
  check_update: (force = false) => daemonCall("GET", force ? "/api/update?force=1" : "/api/update", undefined, 12000),
  download_update: (version?: string) => daemonCall("POST", "/api/update/download", { version }, 10000),
  get_update_progress: () => daemonCall("GET", "/api/update/progress", undefined, 4000),
  apply_update: (version: string, expected: Record<string, unknown>) =>
    daemonCall("POST", "/api/update/apply", {version, expected}, 110000),
  detect_clients: () => daemonCall("GET", "/api/import/clients", undefined, 5000),
  import_client: (payload: Record<string, unknown>) => daemonCall("POST", "/api/import/client", payload, 45000),
  quit_for_update: () => { app.quit(); },
  async get_logs() {
    const res = await daemonCall("GET", "/api/logs", undefined, 5000);
    return Array.isArray(res.logs) ? res.logs : [];
  },
  get_connections: () => daemonCall("GET", "/api/connections", undefined, 4000),
  async pick_json_file() {
    try {
      const [handle] = await showOpenFilePicker({
        multiple: false,
        types: [{description:"Config (*.json, *.yaml, *.yml)", accept:{"application/json":[".json"], "text/yaml":[".yaml", ".yml"]}}],
      });
      if (handle) {
        const text = await (await handle.getFile()).text();
        return { ok:true, text };
      }
    } catch { /* dismissed */ }
    return { ok:false, text:"" };
  },
  async pick_exe_file() {
    try {
      const [handle] = await showOpenFilePicker({
        multiple: false,
        types: [{description:"Executable (*.exe)", accept:{"application/octet-stream":[".exe"]}}],
      });
      const path = handle && appFiles.getPathForFile(handle);
      if (path) return { ok:true, path, name:handle.name };
    } catch { /* dismissed */ }
    return { ok:false, path:"" };
  },
};

function onCloseRequested(e: Event): void {
  e.preventDefault();
  hideToTray(true);
}

onMounted(async () => {
  appWindow.setWindowButtonsVisible(false);
  if (startMinimized) hideToTray(false);
  appWindow.addEventListener("close-requested", onCloseRequested);
  unsubClose = () => appWindow.removeEventListener("close-requested", onCloseRequested);
  await loadTrayIcons();
  if (unmounted) return;
  renderTray(false, false, "");
  const timer = await mount(host);
  if (unmounted) clearInterval(timer);
  else pollTimer = timer;
});

onUnmounted(() => {
  unmounted = true;
  unsubClose?.();
  if (pollTimer) clearInterval(pollTimer);
  disposeVoice();
});
</script>

<template>
  <Arcade />
</template>

<style>
html,body{margin:0;padding:0;height:100%;overflow:hidden;background:#373a40;color:#f5f0df;font-family:"Segoe UI";font-size:14px}
.drag{app-region:drag}
.windowControls,button,input,textarea,select{app-region:no-drag}
</style>
