let host;
const voiceTimes = {
  billy: {select: 1040, connect: 1098, disconnect: 1650, probe: 1103},
  van: {select: 1740, connect: 3380, disconnect: 3240, probe: 534},
  ricardo: {select: 1091, connect: 1190, disconnect: 731, probe: 1486}
};
const sharedVoiceTimes = {wrong_door: 4122, five: 1036, import: 1685, shift: 1043, sorry: 1331};
const BALANCER_MODES = ["fastest", "services", "rotate", "manual"];
// Local arcade dialogue. Every line matches its original voice clip word-for-word.
const fighters = [
  {name:"BILLY", select:"My fellow brothers!", connect:"I'm very glad I came!",
   disconnect:"Thank you!", probe:"Boy next door.",
   label:"Самый быстрый", hint:"Минимальный пинг (смена при выигрыше >15% и ≥20 мс)"},
  {name:"VAN", select:"Fucking slaves!", connect:"Their deep dark fantasies.",
   disconnect:"Fisting is 300 bucks.", probe:"WOO!",
   label:"По сервисам", hint:"Проверяет отмеченные сервисы, затем лучший Performance Score"},
  {name:"RICARDO", select:"Aye papi!", connect:"Ass we can!",
   disconnect:"Take it, boy!", probe:"Mmm!",
   label:"По кругу", hint:"Ротация топ-3 здоровых серверов в порядке списка"},
  {name:"MARK", select:"I'll show you who's boss of this gym.", connect:"Manual control.",
   disconnect:"Resting.", probe:"Check.",
   label:"Вручную", hint:"Без балансера и автопереключения — выбираешь сервер сам"}
];

let fighter = 0, soundOn = true, linked = true, compactMode = false, volume = 100, lastVolume = 100, introSeen = false;
let selectedMode = "fastest";
let fullLine = "", voiceCue = "", typeTimer, talkTimer;
let preferenceQueue = Promise.resolve();
let voiceRevision = 0;
let _confirmResolve = null;
let _confirmFocus = null;
let _pollTick = 0;
const reduced = typeof matchMedia === "function" ? matchMedia("(prefers-reduced-motion: reduce)") : { matches: false };

export function confirmAction(message, okLabel = "Удалить") {
  const modal = $("confirmModal");
  if (!modal) return Promise.resolve(typeof confirm === "function" && confirm(message));
  if (_confirmResolve) _confirmResolve(false);
  else _confirmFocus = document.activeElement;
  $("confirmMessage").textContent = message;
  $("confirmOkBtn").textContent = okLabel;
  modal.classList.remove("hidden");
  $("confirmCancelBtn")?.focus();
  return new Promise(resolve => { _confirmResolve = resolve; });
}

function closeConfirmModal(result = false) {
  $("confirmModal")?.classList.add("hidden");
  const fn = _confirmResolve;
  _confirmResolve = null;
  _confirmFocus?.focus?.();
  _confirmFocus = null;
  if (fn) fn(result);
}

function activeMode() {
  return linked ? BALANCER_MODES[fighter] : (selectedMode || BALANCER_MODES[0]);
}

function modeIndex(mode) {
  const idx = BALANCER_MODES.indexOf(mode);
  return idx >= 0 ? idx : 0;
}

function cleanText(msg) {
  return compactMode ? String(msg || "").replace(/\s*♂/g, "") : String(msg || "");
}

function maskSubUrl(raw) {
  try {
    const u = new URL(raw);
    return /^https?:$/.test(u.protocol) ? u.origin + "/…" : "Ссылка скрыта";
  } catch {
    return "Ссылка скрыта";
  }
}

function formatDuration(sinceUnix) {
  if (!sinceUnix || sinceUnix <= 0) return "";
  const sec = Math.max(0, Math.floor(Date.now() / 1000) - sinceUnix);
  const h = Math.floor(sec / 3600);
  const m = Math.floor((sec % 3600) / 60);
  const s = sec % 60;
  const pad = n => String(n).padStart(2, "0");
  return h > 0 ? `${h}:${pad(m)}:${pad(s)}` : `${pad(m)}:${pad(s)}`;
}

async function copyText(text) {
  if (typeof navigator?.clipboard?.writeText === "function") {
    await navigator.clipboard.writeText(text);
    return true;
  }
  return false;
}

async function withBusy(btn, fn) {
  if (btn?.disabled) return;
  if (btn) btn.disabled = true;
  try {
    return await fn();
  } finally {
    if (btn) btn.disabled = false;
  }
}

function saveArcade() {
  const prefs = [fighter, soundOn, linked, compactMode, volume, introSeen];
  preferenceQueue = preferenceQueue.then(async () => {
    if (!await host.arcade_save(...prefs)) throw new Error("arcade_save");
  }).catch(() => toast("Не удалось сохранить настройки бойца", true));
  return preferenceQueue;
}
async function playCue(actor, cue) {
  // The audio host cancels pending decodes as soon as it gets a newer cue or stop.
  const current = ++voiceRevision;
  try {
    if (await host.arcade_voice(actor, cue)) return;
  } catch {}
  if (current === voiceRevision && cue !== "stop") {
    $("dialogue")?.classList.remove("speaking");
    toast("Не удалось воспроизвести реплику", true);
  }
}
function applyCompact() {
  $("hero")?.classList.toggle("compact", compactMode);
  const el = $("compactMode");
  if (el) el.checked = compactMode;
  const home = $("home");
  if (home) home.textContent = compactMode ? "GA4iVPN" : "♂ GA4iVPN";
  if (compactMode) stopSpeech();
}
let autoSaving = false;
let clockSample = null;
let clockStart = 0;

function clockText(seconds, elapsed) {
  if (!Number.isFinite(seconds)) return "—";
  const left = Math.ceil(seconds - elapsed);
  if (left <= 0) return "скоро";
  return String(Math.floor(left / 60)).padStart(2, "0") + ":" + String(left % 60).padStart(2, "0");
}

function updateClocks(now = Date.now()) {
  const bal = STATE.status?.balancer;
  if (bal !== clockSample) {
    clockSample = bal;
    clockStart = now;
  }
  const elapsed = Math.max(0, now - clockStart) / 1000;
  const active = STATE.daemonUp && STATE.status?.connected && bal?.enabled && bal.mode !== "manual";
  const checking = ["checking", "switching"].includes(bal?.state);
  const check = $("checkClock"), compare = $("compareClock");
  if (check) check.textContent = !active ? "—" : checking ? "идёт" : clockText(bal.check_in_sec, elapsed);
  if (compare) compare.textContent = !active ? "—" : bal.game_hold ? "пауза" :
    bal.mode !== "fastest" ? "—" : checking ? "…" : clockText(bal.compare_in_sec, elapsed);
  if (!$("watchTime")) return;
  const profile = $("watchProfile");
  const enabled = bal?.enabled && bal.mode !== "manual";
  const name = compactMode ? fighters[modeIndex(bal?.mode)].label : fighters[modeIndex(bal?.mode)].name;
  profile.textContent = !STATE.daemonUp ? "Нет связи" : enabled ? name + " · авто" : "Авто выкл";
  profile.classList.toggle("off", !enabled || !STATE.daemonUp);
  $("watchTime").textContent = !STATE.daemonUp ? "" : bal?.search ? searchProgress(bal.search) :
    !enabled ? "Настроить автовыбор" : !active ? "Ожидает подключения" :
    checking ? "Проверка соединения…" : "Проверка " + check.textContent +
    (bal.game_hold ? "  ·  Смена на паузе" : bal.mode === "fastest" ? "  ·  Поиск " + compare.textContent : "");
}

function showAutomation(auto) {
  if (!auto) return;
  const manual = auto.mode === "manual";
  const on = !!auto.enabled && !manual;
  const box = $("asEnabled");
  if (box) {
    if (!autoSaving) box.checked = on;
    box.disabled = autoSaving || manual || !STATE.daemonUp || !!modeChange;
  }
  const toggle = $("autoSwitch");
  if ($("runBalancerBtn")) {
    const connected = !!STATE.status?.connected;
    $("runBalancerBtn").textContent = connected ? "Проверить сейчас" : "Автоподбор";
    $("runBalancerBtn").title = connected ? "Проверить серверы и при необходимости переключиться" :
      "Найти сервер и подключиться к нему";
  }
  toggle?.classList?.toggle("on", on && !autoSaving);
  toggle?.classList?.toggle("busy", autoSaving);
  if ($("autoCaption")) $("autoCaption").textContent = autoSaving ? "…" : on ? "Вкл" : "Выкл";
  const notice = $("autoNotice");
  const failed = auto.state === "degraded";
  if (notice) {
    notice.classList?.toggle("error", !!failed || !STATE.daemonUp);
    notice.textContent = !STATE.daemonUp ? "Нет связи со службой" : autoSaving ? "Сохраняю…" :
      auto.search ? searchProgress(auto.search) : manual ? "Выберите автоматический режим" : !on ? "Автоподбор выключен" :
      auto.game_hold ? "Игра · смена на паузе" : auto.state === "switching" ? "Смена сервера" :
      auto.state === "checking" ? "Проверка серверов…" : failed ? "Сбой · см. решения" :
      STATE.status?.connected ? "Работает" : "Ожидает подключения";
  }
  $("balancerState")?.classList?.toggle("off", !on);
  $("balancerState")?.classList?.toggle("hold", !!auto.game_hold);
  $("balancerState")?.classList?.toggle("error", on && failed);
  $("balanceDeck")?.classList?.toggle("inactive", !on);
  if ($("autoProfile")) {
    const profile = fighters[modeIndex(auto.mode)];
    $("autoProfile").textContent = (linked ? profile.name + " · " : "") + profile.label;
  }
  updateClocks();
}

async function changeAutomation(input) {
  if (autoSaving || modeChange || !STATE.daemonUp) return;
  const want = input.checked;
  const prev = STATE.status?.balancer || STATE.settings.auto_switch;
  if (!prev || prev.mode === "manual") return showAutomation(prev);
  autoSaving = true;
  connectionRevision++;
  showAutomation(prev);
  try {
    const res = await host.save_settings({auto_switch:{enabled:want}});
    if (!res?.ok || res.settings?.auto_switch?.enabled !== want || res.status?.balancer?.enabled !== want) {
      return toast(res?.error || "Служба не подтвердила смену режима", true);
    }
    STATE.settings.auto_switch = res.settings.auto_switch;
    STATE.status = res.status;
    toast(want ? "Балансер включён" : "Балансер выключен");
  } catch {
    toast("Нет ответа службы. Проверьте состояние балансера.", true);
  } finally {
    connectionRevision++;
    autoSaving = false;
    showAutomation(STATE.status?.balancer || prev);
    if ($("hero")) renderHero();
  }
}

let modeChange = null;
function syncBalancerMode(trigger = false) {
  if (!STATE.daemonUp) return;
  const mode = activeMode();
  // Serialize rapid F2 presses so an older request cannot override the last choice.
  const send = () => host.set_balancer_mode(mode, undefined, trigger);
  const request = (modeChange ? modeChange.then(send) : send())
    .then(res => {
      if (!res?.ok) return toast(res?.error || "Не удалось сменить режим", true);
      if (res.status) STATE.status = res.status;
      if (res.settings) {
        STATE.settings.auto_switch = res.settings;
        selectedMode = mode;
        showAutomation(res.status?.balancer || res.settings);
      }
    })
    .catch(() => toast("Нет связи с ядром", true))
    .finally(() => {
      if (modeChange === request) {
        modeChange = null;
        showAutomation(STATE.status?.balancer || STATE.settings?.auto_switch);
      }
    });
  modeChange = request;
  if ($("asEnabled")) $("asEnabled").disabled = true;
  return request;
}

function searchProgress(search) {
  if (!search) return "";
  const name = search.mode === "fastest" ? "Билли" : search.mode === "services" ? "Ван" : "Рикардо";
  if (search.stage === "connecting") return "Подключение · " + search.target;
  if (search.stage === "final") return name + " · финальная проверка · " + search.count + " из " + search.total;
  return name + (search.total ? " · отбор из " + search.total : " · поиск серверов…");
}

async function cancelSearch(search) {
  if (search.stage === "connecting" || pending) return;
  if (!await confirmAction("Остановить текущий поиск серверов?", "Отменить поиск")) return;
  if (pending || STATE.status?.balancer?.search?.id !== search.id) return;
  pending = "Отмена поиска…";
  connectionRevision++;
  try {
    const res = await host.cancel_search(search.id);
    if (res.status) STATE.status = res.status;
    toast(res.ok ? "Поиск отменён" : res.error || "Поиск уже завершён", !res.ok);
  } catch {
    toast("Не удалось подтвердить отмену", true);
  } finally {
    pending = "";
    if ($("hero")) renderHero();
  }
}

async function toggleMainConnection() {
  const search = STATE.status?.balancer?.search;
  if (search && search.source !== "watchdog") return cancelSearch(search);
  if (!STATE.nodes.length && !STATE.status?.connected) return switchPanel("import");
  if (modeChange) await modeChange;
  const auto = STATE.status?.balancer || STATE.settings?.auto_switch;
  if (!STATE.status?.connected && auto?.enabled && activeMode() !== "manual") return connectByProfile();
  return changeConnection();
}

function stopSpeech() {
  clearTimeout(talkTimer);
  $("dialogue").classList.remove("speaking");
  void playCue("", "stop");
}
function finishLine() {
  clearTimeout(typeTimer);
  typeTimer = null;
  $("quote").textContent = fullLine;
  $("dialogue").classList.remove("typing");
}
function line(text, cue = "") {
  const box = $("dialogue");
  if (box.classList.contains("speaking")) stopSpeech();
  clearTimeout(typeTimer);
  fullLine = text;
  voiceCue = cue;
  box.setAttribute("aria-label", text);
  box.title = text + (cue ? " · Повторить" : "");
  const actor = fighters[fighter].name.toLowerCase();
  const dur = cue ? (sharedVoiceTimes[cue] || voiceTimes[actor]?.[cue] || 0) : 0;
  if (cue && soundOn && !compactMode && dur) {
    void playCue(actor, cue);
    box.classList.add("speaking");
    talkTimer = setTimeout(() => box.classList.remove("speaking"), dur);
  }
  if (reduced.matches) return finishLine();
  box.classList.add("typing");
  const chars = Array.from(text);
  let length = 0;
  const speed = cue ? Math.min(53, 1450 / chars.length) : 26;
  function tick() {
    if (++length >= chars.length) return finishLine();
    $("quote").textContent = chars.slice(0, length).join("");
    typeTimer = setTimeout(tick, /[.,!?]/.test(chars[length-1]) ? 115 : speed);
  }
  tick();
}
function speak(cue) {
  line(fighters[fighter][cue], cue);
}
function sharedCue(text, cue) {
  line(text, cue);
}
function connectionCue(previous, status) {
  if (status?.connected && previous) sharedCue("Thank you, sir!", "shift");
  else if (typeof status?.connected === "boolean" && previous !== status.connected)
    speak(status.connected ? "connect" : "disconnect");
}
function updateProfile() {
  const mode = activeMode();
  const idx = modeIndex(mode);
  const info = fighters[idx];
  if ($("profile")) $("profile").textContent = info.label;
  if ($("quick")) $("quick").title = info.hint;
  if ($("linkProfile")) $("linkProfile").checked = linked;
  if ($("asMode")) $("asMode").value = mode;
}
function chooseFighter(next, announce = true) {
  fighter = next % fighters.length;
  const actor = fighters[fighter];
  const pct = fighters.length > 1 ? (fighter * 100) / (fighters.length - 1) : 0;
  $("portrait").style.backgroundPosition = pct + "% center";
  $("fighterName").textContent = "◀ " + actor.name + " ▶";
  const tip = `${actor.name} · ${actor.label}: ${actor.hint} · F2`;
  if ($("fighter")) $("fighter").title = tip;
  if ($("selectFighter")) $("selectFighter").title = tip;
  updateProfile();
  if (announce) {
    speak("select");
    toast(`${actor.name} · ${actor.label}: ${actor.hint}`);
    saveArcade();
    if (linked) syncBalancerMode(false);
  } else line(actor.select, "");
}
function showSound() {
  const active = soundOn && volume > 0;
  $("sound").setAttribute("aria-pressed", String(active));
  $("sound").title = active ? `Отключить голос (${volume}%) · F3` : "Включить голос · F3";
  if ($("soundVolume")) $("soundVolume").value = String(active ? volume : 0);
  if ($("soundVolLabel")) $("soundVolLabel").textContent = (active ? volume : 0) + "%";
  host.arcade_volume?.(active ? volume : 0);
}
async function initArcade() {
  let prefs = {};
  try { prefs = await host.arcade_preferences(); } catch {}
  soundOn = prefs.sound !== false;
  linked = prefs.linked !== false;
  compactMode = prefs.compact === true;
  introSeen = prefs.intro_seen === true;
  volume = Number.isInteger(prefs.volume) && prefs.volume >= 0 && prefs.volume <= 100 ? prefs.volume : 100;
  if (volume > 0) lastVolume = volume;
  showSound();
  applyCompact();
  chooseFighter(Number.isInteger(prefs.fighter) && fighters[prefs.fighter] ? prefs.fighter : 0, false);
  $("fighter").onclick = $("selectFighter").onclick = () => chooseFighter(fighter + 1);
  if ($("compactMode")) $("compactMode").onchange = e => {
    compactMode = e.target.checked;
    applyCompact();
    saveArcade();
  };
  $("linkProfile").onchange = e => {
    linked = e.target.checked;
    updateProfile();
    saveArcade();
    if (linked) syncBalancerMode(false);
  };
  $("sound").onclick = () => {
    soundOn = !soundOn;
    if (soundOn && volume === 0) volume = lastVolume || 100;
    if (!soundOn) stopSpeech();
    showSound();
    saveArcade();
  };
  if ($("soundVolume")) {
    $("soundVolume").oninput = e => {
      volume = Math.max(0, Math.min(100, Number(e.target.value) || 0));
      if (volume > 0) {
        lastVolume = volume;
        soundOn = true;
      } else {
        soundOn = false;
        stopSpeech();
      }
      showSound();
    };
    $("soundVolume").onchange = () => saveArcade();
  }
  $("dialogue").onclick = () => {
    if (typeTimer) finishLine();
    else if (fullLine === fighters[fighter].select) speak("select");
    else line(fullLine, voiceCue);
  };
}

async function connectByProfile(group = null, expected = sessionSnapshot(STATE.status)) {
  if (pending || !STATE.daemonUp) return;
  const mode = group === null ? activeMode() : "fastest";
  const modeIdx = modeIndex(mode);
  if (mode === "manual") {
    toast("Ручной режим: выберите сервер в списке");
    return;
  }
  pending = "Подключение…";
  if ($("hero")) renderHero();
  try {
    connectionRevision++;
    // Only the daemon sees the fresh probe results.
    const res = group === null ? await host.set_balancer_mode(mode, true, true, expected) : await host.search_group(group, expected);
    if (!res?.ok) return toast(res?.error || "Ошибка балансера", true);
    if (res.settings && STATE.settings) STATE.settings.auto_switch = res.settings;
    if (res.status) STATE.status = res.status;
    showAutomation(res.status?.balancer || res.settings);
    if (res.duplicate) return toast("Поиск уже идёт");
    toast(group === null ? "Балансер «" + fighters[modeIdx].label + "» запущен в фоне" : "Билли ищет сервер в группе");
    speak("probe");
  } catch {
    toast("Ошибка связи с ядром", true);
  } finally {
    pending = "";
    if ($("hero")) renderHero();
  }
}

let STATE = {
  nodes: [],
  status: {},
  subs: [],
  split_tun: {},
  country_presets: [],
  settings: {},
  search: "",
  globalSort: "none", // "none" | "asc" | "desc"
  groupSort: Object.create(null),      // { [groupName]: "none" | "asc" | "desc" }
  collapsedGroups: new Set(),
  collapsedBeforeSearch: null,
  daemonUp: false,
  probeUp: false,
};

let _probeTimer = null;
let _probeStart = 0;
let _toastTimer = null;

function setProbeButtonsDisabled(disabled) {
  ["quick", "checkFiveBtn", "probeAllBtn"].forEach(id => {
    const el = $(id);
    if (el) el.disabled = disabled;
  });
  document.querySelectorAll?.('button[data-act="probe"]')?.forEach(b => { b.disabled = disabled; });
}

function showProbeBar(label) {
  const bar = document.getElementById("probeProgress");
  document.getElementById("probeProgressText").textContent = label;
  document.getElementById("probeProgressTime").textContent = "0.0 с";
  bar.classList.remove("hidden");
  _probeStart = Date.now();
  clearInterval(_probeTimer);
  setProbeButtonsDisabled(true);
  _probeTimer = setInterval(() => {
    const sec = ((Date.now() - _probeStart) / 1000).toFixed(1);
    document.getElementById("probeProgressTime").textContent = `${sec} с`;
  }, 150);
}

function hideProbeBar() {
  clearInterval(_probeTimer);
  _probeTimer = null;
  setProbeButtonsDisabled(false);
  renderHero();
  document.getElementById("probeProgress").classList.add("hidden");
}

function toast(msg, isErr = false, action = null) {
  const el = document.getElementById("toast");
  const txtEl = document.getElementById("toastText");
  const actEl = document.getElementById("toastAction");
  const clean = cleanText(msg);
  if (txtEl) txtEl.textContent = clean;
  else el.textContent = clean;
  if (actEl) {
    if (action && action.label && typeof action.onClick === "function") {
      actEl.textContent = action.label;
      actEl.onclick = () => {
        el.classList.add("hidden");
        action.onClick();
      };
      actEl.classList.remove("hidden");
    } else {
      actEl.classList.add("hidden");
      actEl.onclick = null;
    }
  }
  el.classList.toggle("err", isErr);
  el.classList.remove("hidden");
  clearTimeout(_toastTimer);
  _toastTimer = setTimeout(() => el.classList.add("hidden"), action ? 8000 : (isErr ? 6500 : 4000));
}

function linesToArr(txt) {
  return (txt || "").split(/\r?\n/).map(s => s.trim()).filter(Boolean);
}
function arrToLines(arr) {
  return (arr || []).join("\n");
}
function pingClass(ms) {
  if (typeof ms !== "number") return "ping-none";
  if (ms <= 250) return "ping-good";
  if (ms <= 600) return "ping-mid";
  return "ping-bad";
}

let pending = "";
export function sessionSnapshot(status) {
  return {connected: !!status?.connected, node_id: status?.node_id, connected_since: status?.connected_since,
    session_id: status?.session_id};
}

function sameSession(expected) {
  const current = sessionSnapshot(STATE.status);
  return STATE.daemonUp && !pending && current.connected === expected.connected && current.node_id === expected.node_id &&
    current.connected_since === expected.connected_since && current.session_id === expected.session_id;
}

async function confirmGameChange(action) {
  if (!STATE.status?.connected || !(STATE.guardian?.game || STATE.status.balancer?.game_hold)) return true;
  const expected = sessionSnapshot(STATE.status), revision = connectionRevision;
  if (!await confirmAction("Игра запущена. Соединение с игровым сервером может прерваться. " + action + "?", action)) return false;
  return revision === connectionRevision && sameSession(expected);
}

async function changeConnection(id) {
  if (pending || !STATE.daemonUp) return;
  const wasConnected = STATE.status?.connected;
  const expected = sessionSnapshot(STATE.status);
  if (wasConnected && !await confirmGameChange(id ? "Сменить сервер" : "Отключить VPN")) return;
  if (pending || !STATE.daemonUp) return;
  connectionRevision++;
  pending = !id && STATE.status?.connected ? "Отключение…" : "Подключение…";
  renderHero();
  try {
    const res = await (id ? host.connect_node(id, expected) : host.toggle_connect(null, expected));
    if (!res.ok) {
      sharedCue("Hey buddy, I think you got the wrong door. The leather club's two blocks down.", "wrong_door");
      return toast(res.error || "Ошибка подключения", true);
    }
    connectionCue(wasConnected, res.status);
    STATE.status = res.status;
    if (res.nodes) STATE.nodes = res.nodes;
    renderNodes();
    if (id && openTab === "nodes") {
      const current = document.querySelector(".happ-row.selected");
      current?.scrollIntoView({block:"nearest"});
    }
  } catch (e) {
    toast("Ошибка связи с ядром", true);
  } finally {
    connectionRevision++;
    pending = "";
    renderHero();
  }
}

const $ = id => document.getElementById(id);
let openTab = "nodes";
let logsView = "events";
let logLines = [], logRequest = 0, logPending = false;
let connsFilter = "all";
let connsSearch = "";
let connsPaused = false;
let lastConns = { available: false, reason: "", connections: [], count: 0, upload_total: 0, download_total: 0, memory: 0 };
let settingsPage = "balanceDeck";
function bindSettingsNav() {
  document.querySelectorAll("[data-settings]").forEach(b => {
    b.onclick = () => selectSettings(b.dataset.settings);
  });
  $("watchProfile").onclick = $("watchGame").onclick = () => switchPanel("auto", "balanceDeck");
  $("watchUpdate").onclick = () => switchPanel("auto", "updateCard");
}

function selectSettings(page) {
  settingsPage = page;
  document.querySelectorAll("[data-settings]").forEach(b => {
    const chosen = b.dataset.settings === page;
    b.setAttribute("aria-pressed", String(chosen));
    $(b.dataset.settings).classList.toggle("hidden", !chosen);
  });
  $("tab-auto").scrollTop = 0;
}

function switchPanel(tab, page = settingsPage) {
  closeGroupMenu();
  openTab = tab || "nodes";
  const list = openTab === "nodes";
  document.querySelector(".panel-top").hidden = list;
  $("panelTitle").textContent = {import:"Импорт серверов",split:"Split-TUN",auto:"Настройки",logs:"Журнал"}[openTab] || "";
  document.querySelectorAll(".tab").forEach(t => t.classList.toggle("active", t.id === "tab-" + openTab));
  document.querySelectorAll("[data-open]").forEach(b => b.setAttribute("aria-expanded", String(b.dataset.open === openTab)));
  $("settingsNav").classList.toggle("hidden", openTab !== "auto");
  if (openTab === "auto") {
    selectSettings(page);
    updateClocks();
  }
  if (openTab === "split") renderRelayOptions();
  if (openTab === "import") $("importText").focus();
  if (openTab === "logs") {
    if (logsView === "conns") void refreshConnections();
    else void refreshLogs();
  }
}

function setLogsView(view) {
  if (logsView === view) return;
  logsView = view;
  document.querySelectorAll("[data-journal]").forEach(b => {
    const active = b.dataset.journal === view;
    b.classList.toggle("active", active);
    b.setAttribute("aria-pressed", String(active));
  });
  $("eventsPane")?.classList.toggle("hidden", logsView === "conns");
  $("connsPane")?.classList.toggle("hidden", logsView !== "conns");
  $("eventsActions")?.classList.toggle("hidden", logsView === "conns");
  $("connsActions")?.classList.toggle("hidden", logsView !== "conns");
  if (logsView === "conns") void refreshConnections();
  else {
    $("logsSearch").value = "";
    logLines = [];
    $("logsBox").textContent = "Загрузка…";
    $("logsCount").textContent = "";
    void refreshLogs();
  }
}

function sourceLabel(source) {
  return ({
    "ui.server":"Вручную", "ui.main":"Кнопка подключения", tray:"Из трея",
    "balancer.fastest":"Авто · Билли", "balancer.services":"Авто · Ван",
    "balancer.rotate":"Авто · Рикардо", "ui.group":"Билли · по группе",
    startup:"Автозапуск", recovery:"Восстановление", reload:"Перезапуск", api:"API"
  })[source] || "";
}

function readyUpdate(guard) {
  if (!guard?.ready_version || (latestVersion && latestVersion !== guard.ready_version)) return "";
  return guard.ready_version;
}

function renderGuardian() {
  const guard = STATE.daemonUp && STATE.guardian;
  const game = guard?.game;
  const reason = guard?.reason;
  const bal = STATE.status?.balancer || {};
  const held = !!bal.game_hold;
  const gameLabel = game ? game.split(" (")[0] : "";
  const protection = held ? "Смена на паузе" : "Установка на паузе";
  const indicator = $("guardianStatus");
  if (indicator) {
    indicator.classList.toggle("hidden", !game && !reason);
    indicator.classList.toggle("warning", !!reason && !held);
    indicator.textContent = game ? gameLabel + " · " + protection : reason || "";
    indicator.title = game || reason || "";
  }
  const gameBtn = $("watchGame"), readyBtn = $("watchUpdate");
  if (gameBtn) {
    gameBtn.classList.toggle("hidden", !game);
    gameBtn.textContent = game ? "Игра · " + gameLabel : "";
    gameBtn.title = game ? game + " · " + protection + " · Настройки балансера" : "";
  }
  const ready = readyUpdate(guard);
  if (readyBtn) {
    readyBtn.classList.toggle("hidden", !ready || !!STATE.status?.dev_mode);
    readyBtn.textContent = ready ? ready + (reason ? " · отложено" : " · готово") : "";
  }
  const pkg = $("packageStatus");
  if (STATE.status?.dev_mode) return;
  if (pkg) {
    pkg.classList.toggle("hidden", !ready && !(canDownload && reason));
    pkg.classList.toggle("held", !!reason);
    pkg.textContent = ready ? "ZIP " + ready + " · SHA-256 проверен · " +
      (reason ? reason + ". Установку нужно запустить вручную." : "Готов к установке. При перезапуске VPN отключится.") : reason || "";
  }
  const btn = $("downloadUpdateBtn");
  if (!btn || updating) return;
  $("downloadOnlyBtn")?.classList.toggle("hidden", !canDownload || !!ready || !STATE.daemonUp);
  $("updateHint")?.classList.toggle("hidden", !canDownload || !!ready || !STATE.daemonUp);
  btn.classList.toggle("hidden", !STATE.daemonUp || !!reason || (!ready && !canDownload));
  btn.textContent = ready ? "Установить и перезапустить" : "Обновить и перезапустить";
  if (ready && !checkingUpdate) {
    $("updateProgress")?.classList.toggle("hidden", true);
    if ($("updateStatus")) $("updateStatus").textContent = "Скачана версия " + ready;
  }
}

function renderHero() {
  const st = STATE.status || {};
  const dev = !!st.dev_mode;
  const online = STATE.daemonUp && st.connected;
  const empty = !STATE.nodes.length && !st.connected;
  const source = online ? sourceLabel(st.connection_source) : "";
  if ($("connectionSource")) $("connectionSource").textContent = source ? "Подключение · " + source : "";
  renderGuardian();
  if ($("killState")) $("killState").textContent = !STATE.daemonUp ? "· нет связи" :
    st.kill_switch_active ? (online ? "· защита активна" : "· интернет заблокирован") :
    st.kill_switch ? "· ожидает VPN" : "";
  if ($("killSwitch") && !$("killSwitch").disabled && typeof st.kill_switch === "boolean")
    $("killSwitch").checked = st.kill_switch;
  $("hero").classList.toggle("connected", !!online);
  const search = STATE.daemonUp && st.balancer?.search;
  const progress = searchProgress(search);
  const committing = search?.stage === "connecting";
  const cancellable = search && !committing && search.source !== "watchdog";
  $("hero").classList.toggle("busy", !!pending || !!search);
  const btn = $("connectBtn");
  btn.disabled = !STATE.daemonUp || !!pending || committing;
  const automatic = st.balancer?.enabled && activeMode() !== "manual";
  const action = committing ? "Подключение…" : cancellable ? "Отменить поиск" : online ? "Отключить" : empty ? "Добавить сервер" : automatic ? "Автоподбор" : "Подключить";
  $("statusLabel").textContent = pending || progress || (!STATE.daemonUp ? "Нет связи с ядром" : dev ? (online ? "Прокси включён" : "Прокси выключен") : online ? "VPN подключён" : "VPN отключён");
  if (source && !pending && !progress) $("statusLabel").textContent += " · " + source;
  $("actionText").textContent = !STATE.daemonUp ? "Перезапустите start.bat" : pending ? "Пожалуйста, подождите" : action;
  btn.title = action === "Автоподбор" ? "Найти сервер и подключиться · " + fighters[modeIndex(activeMode())].label : action;
  if ($("quick")) $("quick").disabled = !!pending || !!search || !STATE.daemonUp || empty || !!_probeTimer;
  const tunReady = !!(st.is_admin ?? STATE.is_admin);
  const blocked = STATE.daemonUp && !online && st.kill_switch_active;
  $("liveState").classList.toggle("ready", !!(STATE.daemonUp && !blocked && (dev || tunReady)));
  $("liveState").textContent = !STATE.daemonUp ? "Нет связи с ядром" : blocked ? "Сеть заблокирована" : dev ? "DEV Proxy" : tunReady ? "TUN доступен" : "Нет прав для TUN";
  const name = $("activeNodeName");
  const isRelayMode = st.routing_profile === "ru_relay";
  const selected = STATE.nodes.find(n => n.id === st.node_id) || (!online && !isRelayMode && STATE.nodes[0]);
  const displayNodeName = (n) => {
    if (!n) return "";
    const nm = n.name || n.id || "Без имени";
    if (!n.server) return nm;
    const dup = STATE.nodes.filter(x => (x.name || x.id || "Без имени") === nm).length > 1;
    return dup ? `${nm} (${n.server})` : nm;
  };
  if (empty) {
    name.textContent = "Добавить сервер";
  } else if (isRelayMode) {
    const rNode = STATE.nodes.find(n => n.id === st.relay_node_id);
    const rName = rNode ? displayNodeName(rNode) : (st.relay_node_name || "не выбран");
    const eName = selected ? displayNodeName(selected) : (st.node_id && st.node_name || "выберите Exit");
    name.textContent = `${rName} → ${eName}`;
  } else {
    name.textContent = selected ? displayNodeName(selected) : (st.node_name || "Выберите сервер");
  }
  name.title = isRelayMode && st.chain_error ? `${name.textContent} · ${st.chain_error}` : name.textContent;
  const warning = blocked ? "Kill Switch заблокировал интернет. Подключитесь к VPN снова."
    : STATE.daemonUp && !online && isRelayMode && st.chain_error ? "RU Relay · " + st.chain_error : "";
  const alert = $("connectionAlert");
  alert.classList.toggle("hidden", !warning);
  if (alert.title !== warning) {
    alert.title = warning;
    $("connectionMessage").textContent = warning;
    $("connectionAction").textContent = blocked ? "Настройки защиты" : "Проверить цепочку";
  }
  const modeLabel = dev ? "PROXY" : isRelayMode ? "RU RELAY" : (st.routing_profile === "ru_exit" ? "RU EXIT" : "TUN");
  $("mode").textContent = !empty && (dev || tunReady) ? modeLabel : "";
  $("activeEngineBadge").textContent = empty ? "Ссылка или подписка" : (online ? st.engine : selected?.engine) || st.engine || "";
  $("activeProtoBadge").textContent = empty ? "" : (selected?.protocol || st.node_protocol || "").toUpperCase();
  const probe = !STATE.daemonUp || empty ? null : selected && selected.id !== st.node_id ? selected.probe : st.active_probe;
  const ms = probe?.http204_ms ?? (STATE.daemonUp ? selected?.probe?.http204_ms : null);
  const rMs = isRelayMode ? st.relay_probe?.http204_ms : null;
  const stab24 = probe?.stability?.success_rate_24h;
  const stab24n = probe?.stability?.samples_24h || 0;
  $("currentPing").textContent = !online && typeof ms === "number" ? "Последний замер · " + ms + " мс" : typeof ms === "number"
    ? (typeof stab24 === "number" && stab24n >= 2 ? `${ms} мс · ${Math.round(stab24)}%` : `${ms} мс`)
    : "— мс";
  let chainTitle = "";
  if (isRelayMode) {
    const rState = st.relay_status === "error" ? "сбой" : (st.relay_status === "ok" ? "OK" : st.relay_status || "");
    const eState = st.exit_status === "error" ? "сбой" : (st.exit_status === "ok" ? "OK" : st.exit_status || "");
    chainTitle = `Relay: ${typeof rMs === "number" ? rMs + " мс" : "—"} (${rState}) → Exit: ${typeof ms === "number" ? ms + " мс" : "—"} (${eState})`;
  }
  const upEl = $("sessionUptime");
  if (upEl) upEl.textContent = online && st.connected_since ? formatDuration(st.connected_since) : "";
  const perfParts = [];
  const services = probe?.services || [];
  const samples = services.filter(x => x.ok && typeof x.ms === "number");
  const mean = samples.length ? Math.round(samples.reduce((sum, x) => sum + x.ms, 0) / samples.length) : null;
  const serviceAvg = probe?.service_avg_ms ?? mean;
  if (typeof serviceAvg === "number") perfParts.push("Ответ сервисов " + serviceAvg + " мс");
  if (services.length) perfParts.push("Доступность " + services.filter(x => x.ok).length + "/" + services.length);
  const stats = $("balancerMetrics");
  if (stats) stats.textContent = online ? [
    "HTTP 204 " + (ms == null ? "—" : ms + " мс"),
    "Джиттер " + (probe?.jitter_ms == null ? "—" : probe.jitter_ms + " мс"),
    "Скорость " + (probe?.speed_mbps == null ? "—" : probe.speed_mbps + " Мбит/с"),
    ...perfParts
  ].join(" · ") : "Нет активного подключения";
  if (typeof probe?.speed_mbps === "number") perfParts.push(probe.speed_mbps + " Mbps");
  if (typeof probe?.jitter_ms === "number") perfParts.push("jitter " + probe.jitter_ms + " мс");
  if (typeof probe?.perf_score === "number" && probe.perf_score > 0) perfParts.push("score " + probe.perf_score);
  if (probe?.stability?.samples >= 2) perfParts.push(`stab ${Math.round(probe.stability.success_rate * 100)}%`);
  if (typeof probe?.stability?.success_rate_24h === "number") perfParts.push(`пробы 24ч ${probe.stability.success_rate_24h}%`);
  if (typeof probe?.stability?.success_rate_7d === "number") perfParts.push(`пробы 7д ${probe.stability.success_rate_7d}%`);
  $("currentPing").title = [chainTitle, "HTTP 204 " + (ms == null ? "—" : ms + " мс"), ...perfParts].filter(Boolean).join(" · ");
  const bal = st.balancer || {};
  showAutomation(st.balancer || STATE.settings?.auto_switch);
  const balEl = $("balancerState");
  if (balEl) {
    const modeLabel = {fastest: "Быстрый", services: "Сервисы", rotate: "Ротация", manual: "Ручной"}[bal.mode] || "Авто";
    if (!STATE.daemonUp) balEl.textContent = "";
    else if (bal.mode === "manual") balEl.textContent = "Ручной · авто выкл";
    else if (!bal.enabled) balEl.textContent = modeLabel + " · авто выкл";
    else if (bal.game_hold) balEl.textContent = "Игра · смена на паузе";
    else if (bal.state === "checking") balEl.textContent = `Авто (${modeLabel}) · проверка…`;
    else if (bal.state === "switching") balEl.textContent = `Авто (${modeLabel}) · переключение…`;
    else balEl.textContent = "Авто · " + modeLabel + (bal.state === "degraded" ? " · сбой" : "");
    const histLines = formatBalHistory(bal.history).slice(0, 5);
    const baseTip = bal.mode === "manual"
      ? "Ручной режим: балансер и автопереключение выключены"
      : (bal.enabled ? `Фоновый балансер (${modeLabel}, perf=${bal.perf_check ? "ON" : "OFF"})` : "");
    balEl.title = [baseTip, ...histLines].filter(Boolean).join("\n");
  }
  if ($("gameStatus")) $("gameStatus").textContent = bal.game_hold
    ? (bal.compare_after_game ? "Билли сравнит серверы при следующей проверке после игры." :
      STATE.guardian?.game ? "Идут только лёгкие проверки связи." : "Плановая смена отложена · " + bal.game_hold)
    : STATE.guardian?.game && bal.game_mode === false && bal.enabled
      ? "Смена сервера разрешена. Включите игровой режим и сохраните параметры."
      : "Во время игры остаются лёгкие проверки и восстановление при потере связи.";
  renderSplitHint();
  renderBalancerHistory(bal.history);
  $("checkFiveBtn").disabled = !STATE.daemonUp || !st.node_id || !!_probeTimer || empty;
  if ($("updateBadge") && !updateChecked && !lastUpdateUrl) {
    $("updateBadge").textContent = STATE.version ? "v" + STATE.version : "v—";
  }
  $("daemonBadge").textContent = STATE.daemonUp ? "Ядро работает" : "Нет связи с ядром";
  $("probeBadge").textContent = STATE.probeUp ? "Служба замеров работает" : "Служба замеров не ответила вовремя";
  $("adminBadge").textContent = dev ? "DEV · только локальный прокси" : (st.is_admin ?? STATE.is_admin) ? "Есть права администратора" : "Для TUN нужны права администратора";
  renderServicesStrip(empty || !STATE.daemonUp ? [] : probe?.services || []);
  $("servicesStrip").title = online ? "Последняя проверка на выбранном сервере" : "Результаты последнего замера. VPN не подключён.";
}

function element(tag, cls, text, attrs = {}, children = []) {
  const item = document.createElement(tag);
  if (cls) item.className = cls;
  if (text != null) item.textContent = String(text);
  for (const [name, value] of Object.entries(attrs)) item.setAttribute(name, String(value));
  for (const child of children) item.appendChild(child);
  return item;
}

function box(cls, children, attrs) {
  return element("div", cls, null, attrs, children);
}

function formatBalHistory(history) {
  return (Array.isArray(history) ? history : []).slice().reverse().map(item => {
    const dt = item?.ts ? new Date(item.ts * 1000) : null;
    const hhmm = dt ? `${String(dt.getHours()).padStart(2, "0")}:${String(dt.getMinutes()).padStart(2, "0")}:${String(dt.getSeconds()).padStart(2, "0")}` : "--:--";
    return `${hhmm} · ${item?.text || ""}`;
  });
}

const historyViews = new WeakMap();
function renderBalancerHistory(history) {
  const el = $("balancerHistory");
  if (!el || typeof el.replaceChildren !== "function" || typeof document.createElement !== "function") return;
  const lines = formatBalHistory(history);
  const content = lines.join("\n");
  if (historyViews.get(el) === content) return;
  historyViews.set(el, content);
  if (!lines.length) {
    el.replaceChildren(element("div", "hint", "Пока пусто."));
    return;
  }
  const offset = el.scrollTop;
  const height = el.scrollHeight;
  el.replaceChildren(...lines.map(t => element("div", "bal-hist-row", t, {title: t})));
  if (offset > 0) el.scrollTop = offset + Math.max(0, el.scrollHeight - height);
}

const serviceViews = new WeakMap();
function renderServicesStrip(services) {
  const strip = $("servicesStrip");
  const snapshot = JSON.stringify(services);
  if (serviceViews.get(strip) === snapshot) return;
  const names = {gpt: "ChatGPT", gemini: "Gemini", deepseek: "DeepSeek", youtube: "YouTube", steam: "Steam"};
  strip.replaceChildren(...Object.entries(names).map(([id,name]) => {
    const s = services.find(item => item.id === id);
    const value = !s ? "Нет замера" : !s.ok ? "Недоступен" : typeof s.ms === "number" ? s.ms + " мс" : "Доступен";
    return box("service " + (s ? s.ok ? "ok" : "bad" : ""),
      [element("b", "", name), element("span", "", value)], {title:s?.reason || value});
  }));
  serviceViews.set(strip, snapshot);
}

function renderNodes() {
  if (openTab === "split") renderRelayOptions();
  const wrap = $("nodesList");
  const q = STATE.search.trim().toLowerCase();
  const filtered = STATE.nodes.filter(n =>
    !q ||
    n.name.toLowerCase().includes(q) ||
    (n.group || "").toLowerCase().includes(q) ||
    (n.server || "").toLowerCase().includes(q) ||
    (n.protocol || "").toLowerCase().includes(q)
  );

  document.getElementById("count").textContent = q ? filtered.length + " / " + STATE.nodes.length : filtered.length;
  $("expandAllBtn").textContent = STATE.collapsedGroups.size ? "Развернуть группы" : "Свернуть группы";
  renderHero();
  if (!filtered.length) {
    if (STATE.nodes.length) {
      wrap.replaceChildren(box("card", [element("span", "hint", "Совпадений нет. Измените запрос или очистите поиск.")]));
      return;
    }
    const pasteBtn = element("button", "btn btn-gold", "Вставить из буфера и подключиться");
    const openImpBtn = element("button", "btn", "Открыть вкладку «Импорт»");
    pasteBtn.onclick = async () => {
      const expected = sessionSnapshot(STATE.status);
      if (typeof navigator?.clipboard?.readText !== "function") {
        switchPanel("import");
        return toast("Вставьте ссылку вручную во вкладке «Импорт»");
      }
      let clip = "";
      try { clip = (await navigator.clipboard.readText() || "").trim(); } catch {}
      if (!clip) {
        switchPanel("import");
        return toast("Буфер обмена пуст — вставьте ссылку подписки или ключ", true);
      }
      pasteBtn.disabled = true;
      try {
        const res = await host.import_input(clip, "", expected);
        if (!res.ok) {
          switchPanel("import");
          $("importText").value = clip;
          return toast(res.error || "Не удалось распознать ссылку из буфера", true);
        }
        STATE.nodes = res.nodes;
        STATE.subs = res.subs;
        if (res.status) STATE.status = res.status;
        renderNodes();
        renderSubs();
        if (!res.added) return toast("Новых серверов нет");
        if (!sameSession(expected)) return toast("Серверы добавлены. Текущее подключение сохранено.");
        toast(`Добавлено ${res.added} серверов — подбираю лучший…`);
        await connectByProfile(null, expected);
      } finally {
        pasteBtn.disabled = false;
      }
    };
    openImpBtn.onclick = () => switchPanel("import");
    wrap.replaceChildren(box("card onboard", [
      element("h2", "", "Добро пожаловать в Ga4iVPN"),
      element("p", "hint", "Ga4iVPN — клиент для ваших VPN-подписок и ключей. Скопируйте ссылку подписки от провайдера и нажмите кнопку ниже: клиент сам добавит серверы и выберет самый быстрый рабочий."),
      box("row", [pasteBtn, openImpBtn]),
    ]));
    return;
  }

  const groups = new Map();
  for (const n of filtered) {
    const g = n.group || "Imported";
    if (!groups.has(g)) groups.set(g, []);
    groups.get(g).push(n);
  }

  const activeId = (STATE.status || {}).node_id;
  const connected = STATE.daemonUp && !!STATE.status?.connected;

  const sections = [];
  for (const [gname, items] of groups.entries()) {
    const isCollapsed = STATE.collapsedGroups.has(gname);
    const sorted = isCollapsed ? [] : items;
    const mode = STATE.groupSort[gname] || STATE.globalSort || "none";
    if (mode === "asc" || mode === "desc") {
      sorted.sort((a, b) => {
        const am = typeof a.probe?.http204_ms === "number" ? a.probe.http204_ms : (mode === "asc" ? 999999 : -1);
        const bm = typeof b.probe?.http204_ms === "number" ? b.probe.http204_ms : (mode === "asc" ? 999999 : -1);
        return mode === "asc" ? am - bm : bm - am;
      });
    }
    const sortHint = mode === "asc" ? " · ↑ ms" : (mode === "desc" ? " · ↓ ms" : "");
    const rows = sorted.map(n => {
      const p = n.probe || {};
      const ms = p.http204_ms;
      const isSelected = n.id === activeId;
      const dotCls = isSelected && connected ? "on" : (typeof ms === "number" ? "ok" : (p.checked_at ? "dead" : ""));
      const pingText = typeof ms === "number" ? `${ms} мс` : (p.checked_at ? "Сбой" : "—");
      const pingCls = typeof ms === "number" ? pingClass(ms) : (p.checked_at ? "ping-bad" : "ping-none");
      const bars = typeof ms === "number" ? Math.max(1, Math.min(9, Math.round(9 - ms/70))) : 0;
      const addr = n.server + ":" + (n.server_port || "");
      const meter = element("span", "meter");
      meter.style.setProperty("--bars", String(bars));
      const stab = p.stability || {};
      const uptime = typeof stab.success_rate_24h === "number" && (stab.samples_24h || 0) >= 2
        ? Math.round(stab.success_rate_24h) + "%" : "—";
      const speed = typeof p.speed_mbps === "number" ? p.speed_mbps.toFixed(2) : "—";
      const pingDetails = [
        "HTTP 204",
        ...(typeof stab.success_rate_24h === "number" ? [`пробы 24ч: ${stab.success_rate_24h}%` + (typeof stab.avg_ms_24h === "number" ? ` (${stab.avg_ms_24h} мс)` : "")] : []),
        ...(typeof stab.success_rate_7d === "number" ? [`пробы 7д: ${stab.success_rate_7d}%` + (typeof stab.avg_ms_7d === "number" ? ` (${stab.avg_ms_7d} мс)` : "")] : []),
      ];
      const roleTag = n.role === "relay" ? " [RELAY]" : (n.role === "exit" ? " [EXIT]" : "");
      const svcs = Array.isArray(p.services) ? p.services : [];
      const ok = svcs.filter(s => s?.ok).length;
      const serviceLabel = svcs.length ? ok + "/" + svcs.length : "—";
      const serviceStyle = !svcs.length ? "" : ok === svcs.length ? " good" : " partial";
      if (p.perf_score > 0) pingDetails.push("Оценка " + p.perf_score);
      if (speed !== "—") pingDetails.push(speed + " Мбит/с");
      const pingTip = pingDetails.join(" · ");
      return box("happ-row" + (isSelected ? " selected" : ""), [
        box("row-title", [
          element("span", "dot " + dotCls, isSelected ? "▶" : ""),
          element("span", "row-name", n.name + roleTag),
        ]),
        element("div", "row-addr", addr, {title:addr}),
        element("span", "engine", n.engine),
        element("span", "protocol", n.protocol + " ", {title:[n.protocol, n.transport].filter(Boolean).join(" ")}, [element("small", "", n.transport)]),
        element("span", "speedCell", speed, {title:pingTip}),
        element("span", "serviceCell" + serviceStyle, serviceLabel, {title:"Доступность сервисов"}),
        box("row-ping " + pingCls, [meter, element("span", "", pingText)], {title:pingTip}),
        element("span", "uptimeCell", uptime, {title:pingTip}),
        box("row-actions", [
          element("button", "", "↻", {"data-act":"probe","data-id":n.id,title:"Пинг и пять сервисов","aria-label":"Проверить " + n.name}),
          element("button", "", "•••", {"data-act":"options","data-id":n.id,title:"Действия с сервером","aria-label":"Действия с сервером " + n.name})
        ])
      ], {"data-id":n.id, tabindex:0, role:"button", title:n.name + roleTag + " · Подключиться вручную"});
    });
    const toggle = element("button", "toggle-group", (isCollapsed ? "▸ " : "▾ ") + gname,
      {"aria-expanded":!isCollapsed}, [element("span", "cnt", "(" + items.length + ")" + sortHint)]);
    sections.push(box("happ-group" + (isCollapsed ? " collapsed" : ""), [
      box("group-header", [toggle,
        element("button", "group-fast", "Подключить лучший", {title:"Сравнить всю группу и подключиться к самому быстрому серверу"}),
        element("button", "more", "•••", {title:"Меню группы"})]),
      box("group-rows", rows)
    ], {"data-group":gname}));
  }

  const focused = document.activeElement;
  const rowId = focused?.closest?.(".happ-row")?.dataset.id;
  const groupName = focused?.closest?.(".happ-group")?.dataset.group;
  wrap.replaceChildren(...sections);
  if (rowId) {
    const row = wrap.querySelector(`.happ-row[data-id="${CSS.escape(rowId)}"]`);
    const action = focused.dataset.act;
    (action ? row?.querySelector(`[data-act="${CSS.escape(action)}"]`) : row)?.focus({preventScroll:true});
  } else if (groupName) {
    const group = sections.find(section => section.dataset.group === groupName);
    const selector = focused.matches(".more") ? ".more" : focused.matches(".group-fast") ? ".group-fast" : ".toggle-group";
    group?.querySelector(selector)?.focus({preventScroll:true});
  }
}

async function probeRow(button, id) {
  if (_probeTimer) return;
  button.disabled = true;
  showProbeBar("Проверяем пинг, скорость и сервисы…");
  try {
    const res = await host.probe_node(id);
    if (!res.ok) {
      sharedCue("Oh shit, I'm sorry!", "sorry");
      return toast(res.error || "Ошибка", true);
    }
    STATE.nodes = res.nodes;
    STATE.status = res.status;
    renderNodes();
    toast(res.results?.[id]?.summary || "Готово");
  } catch {
    sharedCue("Oh shit, I'm sorry!", "sorry");
    toast("Ошибка проверки сервера", true);
  } finally {
    hideProbeBar();
    button.disabled = false;
  }
}

// Bind once to the stable list. A probe refresh can replace thousands of rows.
function bindNodeList() {
  const list = $("nodesList");
  list.onkeydown = ev => {
    if (!ev.target.matches(".happ-row")) return;
    if (ev.key === "Enter" || ev.key === " ") {
      ev.preventDefault();
      if (!ev.repeat) ev.target.click();
    } else if (ev.key === "ArrowDown" || ev.key === "ArrowUp") {
      ev.preventDefault();
      const rows = [...list.querySelectorAll(".happ-row")];
      rows[rows.indexOf(ev.target) + (ev.key === "ArrowDown" ? 1 : -1)]?.focus();
    }
  };
  list.oncontextmenu = ev => {
    const target = ev.target.closest(".happ-row,.group-header");
    if (!target) return;
    ev.preventDefault();
    ev.stopPropagation();
    if (target.matches(".happ-row")) showNodeMenu(target.dataset.id, ev.clientX, ev.clientY);
    else openGroupMenu(ev.clientX, ev.clientY, target.parentElement.dataset.group);
  };
  list.onclick = ev => {
    const header = ev.target.closest(".group-header");
    if (header) {
      const group = header.parentElement.dataset.group;
      if (ev.target.closest(".group-fast")) return requestGroupConnection(group);
      const more = ev.target.closest(".more");
      if (more) {
        ev.stopPropagation();
        const rect = more.getBoundingClientRect();
        return openGroupMenu(rect.right, rect.bottom, group);
      }
      if (STATE.collapsedGroups.has(group)) STATE.collapsedGroups.delete(group);
      else STATE.collapsedGroups.add(group);
      renderNodes();
      return;
    }
    const row = ev.target.closest(".happ-row");
    if (!row) return;
    const id = row.dataset.id;
    const btn = ev.target.closest("button[data-act]");
    if (btn) {
      ev.stopPropagation();
      if (btn.dataset.act === "probe") return probeRow(btn, id);
      const rect = btn.getBoundingClientRect();
      return showNodeMenu(id, rect.left, rect.bottom);
    }
    if (STATE.status?.connected && STATE.status.node_id === id) return switchPanel("nodes");
    return changeConnection(id);
  };
}

async function confirmRemoval(question, ids) {
  const snapshot = sessionSnapshot(STATE.status);
  const disconnects = snapshot.connected && (ids.includes(snapshot.node_id) || ids.includes(STATE.status.relay_node_id));
  const warning = disconnects ? " VPN отключится." + (STATE.status.kill_switch_active ?
    " Kill Switch будет блокировать трафик до восстановления соединения." : "") : "";
  if (!await confirmAction(question + warning, disconnects ? "Удалить и отключить VPN" : "Удалить")) return null;
  return snapshot;
}

function showNodeMenu(id, x, y) {
  const node = STATE.nodes.find(n => n.id === id);
  if (!node) return;
  const engine = node.engine === "xray" ? "sing-box" : "xray";
  const curRole = node.role || "auto";
  const nextRole = curRole === "relay" ? "exit" : curRole === "exit" ? "auto" : "relay";
  const roleNames = { auto: "Авто", relay: "RU Relay", exit: "Exit" };
  const menu = $("groupCtxMenu");
  menu.replaceChildren(element("div","ctx-title",node.name),
    element("button","ctx-item","Сменить ядро на " + engine,{id:"changeEngine",role:"menuitem"}),
    element("button","ctx-item",`Роль: ${roleNames[curRole]} → ${roleNames[nextRole]}`,{id:"changeRole",role:"menuitem"}),
    element("button","ctx-item danger","Удалить сервер",{id:"removeNode",role:"menuitem"}));
  positionMenu(menu, x, y);
  $("changeEngine").onclick = async () => {
    closeGroupMenu();
    const res = await host.set_node_engine(id, engine);
    if (!res.ok) return toast(res.error || "Не удалось сменить ядро", true);
    STATE.nodes = res.nodes;
    renderNodes();
    toast("Выбрано ядро " + engine);
  };
  $("changeRole").onclick = async () => {
    closeGroupMenu();
    const res = await host.set_node_role(id, nextRole);
    if (!res.ok) return toast(res.error || "Не удалось сменить роль", true);
    STATE.nodes = res.nodes;
    renderRoutingMode();
    toast(`Роль «${node.name}»: ${roleNames[nextRole]}`);
  };
  $("removeNode").onclick = async () => {
    closeGroupMenu();
    const expected = await confirmRemoval("Удалить сервер «" + node.name + "»?", [id]);
    if (!expected) return;
    const res = await host.delete_node(id, expected);
    if (!res.ok) return toast(res.error || "Не удалось удалить", true);
    STATE.nodes = res.nodes;
    if (res.status) STATE.status = res.status;
    renderNodes();
    toast("Сервер удалён");
  };
}

function renderRelayOptions(selected) {
  const selRelay = $("relayNodeSelect");
  if (!selRelay) return;
  if (selected === undefined) selected = selRelay.value;
  const candidates = (STATE.nodes || []).filter(n => n.supports_singbox !== false || n.supports_xray === true);
  candidates.sort((a, b) => ((b.role === "relay") ? 1 : 0) - ((a.role === "relay") ? 1 : 0));
  selRelay.replaceChildren(
    element("option", "", "— выберите RU Relay —", { value: "" }),
    ...candidates.map(n => element(
      "option",
      "",
      `${n.role === "relay" ? "[Relay] " : ""}${n.supports_singbox === false ? "[Xray] " : ""}${n.name}${n.group ? " · " + n.group : ""}`,
      { value: n.id },
    )),
  );
  selRelay.value = selected || "";
  if (!selRelay.value) selRelay.selectedIndex = 0;
}

function renderRoutingMode() {
  const selProfile = $("routingProfile");
  const fields = $("ruRelayFields");
  const selSplit = $("relaySplitMode");
  const mtuEl = $("relayChainMtu");
  if (!selProfile || !fields) return;
  const s = STATE.settings || {};
  const profile = s.routing_profile || "ru_direct";
  const rr = s.ru_relay || {};
  selProfile.value = profile;
  fields.classList.toggle("hidden", profile !== "ru_relay");
  if (selSplit) selSplit.value = rr.split_mode || "full_tunnel";
  if (mtuEl) mtuEl.value = String(rr.chain_mtu || 1400);
  renderRelayOptions(rr.relay_node_id || "");
  const badge = $("routingBadge");
  if (badge) {
    badge.textContent = profile === "ru_relay"
      ? (STATE.status?.chain_error || "Fail-closed · без прямого отката")
      : (profile === "ru_exit" ? "Полный туннель (RU Exit)" : "RU Direct");
  }
}

function renderGeo() {
  const st = STATE.status;
  const text = st?.geo_status?.join("  ·  ") || (!st?.connected ? "Базы проверяются при подключении"
    : st.engine === "xray" ? "Xray · встроенные geoip.dat и geosite.dat" : "Геобазы не используются активным профилем");
  const el = document.getElementById("geoStatus");
  if (el && el.textContent !== text) el.textContent = text;
}

let presetDraft = new Set();
let routeDraft = [];

function renderSplitPresetChips() {
  $("splitPresetChips")?.replaceChildren(...(STATE.split_presets || []).map(p => {
    const active = presetDraft.has(p.id);
    const btn = element("button", active ? "chip active" : "chip", p.label, {type:"button",
      title: [...p.domains, ...p.procs].join(", ")});
    btn.onclick = () => {
      if (active) presetDraft.delete(p.id);
      else presetDraft.add(p.id);
      renderSplitPresetChips();
    };
    return btn;
  }));
  $("routeOverrides")?.replaceChildren(...routeDraft.map((rule, index) => {
    const btn = element("button", "chip active", rule.value + (rule.target === "proxy" ? " → VPN ×" : " → обход ×"),
      {type:"button", title:"Удалить правило и сохранить изменения кнопкой «Сохранить Split-TUN»"});
    btn.onclick = () => {
      routeDraft.splice(index, 1);
      renderSplitPresetChips();
    };
    return btn;
  }));
}

const splitLists = {
  geosites:"stGeosites", geoips:"stGeoips", domain_suffix:"stDomains", ip_cidr:"stIps",
  process_name:"stProcs", process_path:"stProcPaths", proxy_override_domains:"stOverride"
};
let splitSaving = false;

function renderSplitHint() {
  const hint = $("splitSaveHint");
  if (!hint) return;
  const st = STATE.status || {};
  const profile = st.routing_profile || STATE.settings?.routing_profile;
  const mode = st.split_mode || STATE.settings?.ru_relay?.split_mode;
  hint.textContent = st.kill_switch || st.kill_switch_active || STATE.settings?.kill_switch ?
    "Kill Switch приостановил исключения Split-TUN." :
    profile === "ru_exit" || (profile === "ru_relay" && mode === "full_tunnel") ?
    "Сейчас включён полный туннель. Правила сохранятся на будущее." :
    st.split_pending ? "Импортированы новые правила. Нажмите «Сохранить Split-TUN» для перезапуска или дождитесь следующего подключения." :
    profile === "ru_relay" && mode === "ru_direct_relay" ? "В этом режиме действуют только исключения для VPN и стандартные правила RU." :
    st.connected ? "Изменение действующих правил перезапустит подключение." : "Правила вступят в силу при подключении.";
}

function countryDraft() {
  return [...document.querySelectorAll("#countryChips .chip.active")].map(c => c.dataset.cc);
}

function showCountries(codes) {
  const selected = new Set(codes);
  const known = new Map((STATE.country_presets || []).map(c => [c.code, c.label]));
  for (const code of selected) if (!known.has(code)) known.set(code, code.toUpperCase());
  $("countryChips").replaceChildren(...Array.from(known, ([code, label]) => {
    const active = selected.has(code);
    const chip = element("button", active ? "chip active" : "chip", label, {"data-cc":code, "aria-pressed":active});
    chip.onclick = () => chip.setAttribute("aria-pressed", String(chip.classList.toggle("active")));
    return chip;
  }));
}

function renderSplitRules() {
  const st = STATE.split_tun || {};
  presetDraft = new Set(st.presets || []);
  routeDraft = [...(st.route_overrides || [])];
  $("stEnabled").checked = st.enabled !== false;
  $("stMode").value = st.mode || "blacklist";
  for (const [key, id] of Object.entries(splitLists)) $(id).value = arrToLines(st[key]);
  showCountries(st.countries);
  renderSplitPresetChips();
  renderSplitHint();
}

function renderSplitTun() {
  renderGeo();
  renderRoutingMode();
  renderSplitRules();
}

function splitPayload() {
  const data = {...STATE.split_tun, enabled:$("stEnabled").checked, mode:$("stMode").value,
    countries:countryDraft(), presets:[...presetDraft], route_overrides:[...routeDraft]};
  for (const [key, id] of Object.entries(splitLists)) data[key] = linesToArr($(id).value);
  return data;
}

function mergeImportedRules(next) {
  // A client import only adds rules. Keep any unrelated edits in the open form.
  const before = STATE.split_tun || {};
  const added = key => (next[key] || []).filter(v => !(before[key] || []).includes(v));
  for (const [key, id] of Object.entries(splitLists)) {
    const additions = added(key);
    if (additions.length) $(id).value = arrToLines([...new Set([...linesToArr($(id).value), ...additions])]);
  }
  if (added("countries").length) showCountries([...countryDraft(), ...added("countries")]);
  STATE.split_tun = next;
  renderSplitHint();
}

function acceptConfigStatus(res) {
  if (!res.status) return;
  connectionRevision++;
  STATE.status = res.status;
  renderHero();
}

async function commitSplit(payload, quick = false) {
  if (splitSaving) return toast("Дождитесь сохранения предыдущего правила");
  splitSaving = true;
  const before = STATE.split_tun;
  const expected = sessionSnapshot(STATE.status);
  try {
    if (!await confirmGameChange(quick ? "Применить правило" : "Применить Split-TUN")) return;
    if (STATE.split_tun !== before) return toast("Правила изменились. Проверьте их перед сохранением.", true);
    const res = await host.save_split_tun(payload, expected);
    if (!res?.ok) return toast(res?.error || "Не удалось сохранить правила", true);
    const formUnchanged = !quick && JSON.stringify(splitPayload()) === JSON.stringify(payload);
    STATE.split_tun = res.split_tun;
    acceptConfigStatus(res);
    if (quick) {
      // Only a single override was applied. Do not lose edits to other fields
      // or re-insert overrides that the user removed in the Split-TUN form.
      const removed = (before.route_overrides || []).filter(r => !routeDraft.includes(r));
      routeDraft = (res.split_tun.route_overrides || []).filter(rule => !removed.some(previous =>
        previous.kind === rule.kind && previous.value === rule.value && previous.target === rule.target));
      renderSplitPresetChips();
    } else if (formUnchanged) {
      renderSplitRules();
    }
    return res;
  } catch {
    toast("Не удалось подтвердить сохранение правил. Проверьте журнал.", true);
  } finally {
    splitSaving = false;
  }
}

function subscriptionDiff(diff) {
  if (!diff || !(diff.added || diff.removed || diff.updated)) return "Без изменений";
  return "+" + (diff.added || 0) + " добавлено · −" + (diff.removed || 0) + " удалено · " +
    (diff.updated || 0) + " изменено";
}

function renderSubs() {
  const wrap = $("subsList");
  $("refreshSubsBtn").classList.toggle("hidden", !STATE.subs.length);
  if (!STATE.subs.length) {
    wrap.replaceChildren(element("span","hint","Пока нет подписок."));
    return;
  }
  wrap.replaceChildren(...STATE.subs.map(s => {
    const title = element("b", "", s.name);
    const meta = box("sub-meta", [title, element("span", "hint", "Серверов " + (s.count || 0))]);
    const rows = [meta, element("div", "hint", maskSubUrl(s.origin || s.url))];
    if (s.updated_at) rows.push(element("div", "hint", "Обновлено " +
        new Date(s.updated_at * 1000).toLocaleString() + " · " + subscriptionDiff(s.last_diff)));
    if (s.last_error) rows.push(element("div", "sub-error", s.last_error + ". Сохранён прежний список."));
    if (s.history?.length) {
      const history = box("sub-history hidden", s.history.slice().reverse().map(item =>
        element("div", "hint", new Date(item.ts * 1000).toLocaleString() + " · " +
          (item.failed || item.error ? "Ошибка обновления" : subscriptionDiff(item)))));
      const toggle = element("button", "sub-history-toggle", "История", {"aria-expanded": "false"});
      toggle.onclick = () => {
        const hidden = history.classList.toggle("hidden");
        toggle.setAttribute("aria-expanded", String(!hidden));
        toggle.textContent = hidden ? "История" : "Скрыть историю";
      };
      meta.appendChild(toggle);
      rows.push(history);
    }
    return box("sub-entry", rows);
  }));
}

async function confirmCatalogChange(action) {
  const expected = sessionSnapshot(STATE.status);
  const game = STATE.guardian?.game || STATE.status?.balancer?.game_hold;
  if (!game || !expected.connected) return expected;
  if (!await confirmAction(
      "Игра запущена. Если провайдер удалил активный сервер или RU Relay, соединение прервётся.", action)) return null;
  if (!sameSession(expected)) {
    toast("Подключение изменилось. Повторите действие.", true);
    return null;
  }
  return {...expected, game};
}

async function refreshSubscriptions(group) {
  const expected = await confirmCatalogChange("Обновить подписки");
  if (!expected) return;
  const res = group ? await host.refresh_group(group, expected) : await host.refresh_subs(expected);
  if (res.nodes && res.subs) {
    connectionRevision++;
    STATE.nodes = res.nodes;
    STATE.subs = res.subs;
    if (res.status) STATE.status = res.status;
    if (res.catalog_revision != null) STATE.catalog_revision = res.catalog_revision;
    renderNodes();
    renderSubs();
  }
  if (!res.ok) return toast(res.error || "Ошибка обновления подписок", true);
  const summary = subscriptionDiff(res);
  if (res.errors?.length) toast(summary + " · Ошибок " + res.errors.length, true);
  else toast("Подписки обновлены · " + summary);
}

// The enable switch and fighter mode apply immediately. Only these options
// participate in the save/revert cycle, including during background refreshes.
const tuningNumbers = {
  asInterval:["interval_sec", 45], asCompareInterval:["compare_interval_sec", 300],
  asMaxPing:["max_avg_ping_ms", 450], asMaxJitter:["max_jitter_ms", 250],
  asFailCount:["fail_threshold", 2], asCooldown:["cooldown_sec", 150],
  asMinSpeed:["min_speed_mbps", 0.5]
};
let tuningDirty = false;
let tuningSaving = false;

function savedAutoOptions() {
  const a = STATE.settings?.auto_switch || {};
  const req = new Set(a.require_services || []);
  const options = {
    game_mode:!!a.game_mode, game_processes:a.game_processes || [],
    perf_check:a.perf_check !== false, allow_cross_engine:a.allow_cross_engine !== false,
    require_services:(STATE.settings.services || []).map(s => s.id).filter(id => req.has(id))
  };
  for (const [key, fallback] of Object.values(tuningNumbers)) options[key] = a[key] ?? fallback;
  return options;
}

function resetAutoOptions() {
  const options = savedAutoOptions();
  $("asGameMode").checked = options.game_mode;
  $("asGames").value = arrToLines(options.game_processes);
  $("asPerfCheck").checked = options.perf_check;
  $("asCrossEngine").checked = options.allow_cross_engine;
  for (const [id, [key]] of Object.entries(tuningNumbers)) $(id).value = String(options[key]);
  const wrap = $("reqSvcChips");
  wrap.replaceChildren(...(STATE.settings.services || []).map(s => {
    const active = options.require_services.includes(s.id);
    const chip = element("button", active ? "chip active" : "chip", s.name,
      {"data-sid":s.id, "aria-pressed":active});
    chip.onclick = () => {
      chip.setAttribute("aria-pressed", String(chip.classList.toggle("active")));
      updateAutoDraft();
    };
    return chip;
  }));
  updateAutoDraft();
}

function numberInRange(field, integer = true) {
  const n = Number(field.value);
  if (!String(field.value).trim() || !Number.isFinite(n) || (integer && !Number.isInteger(n)) ||
      n < Number(field.min) || n > Number(field.max)) return null;
  return n;
}

function updateAutoDraft() {
  const games = linesToArr($("asGames").value);
  const options = {
    game_mode:$("asGameMode").checked, game_processes:games,
    perf_check:$("asPerfCheck").checked, allow_cross_engine:$("asCrossEngine").checked,
    require_services:[...$("reqSvcChips").querySelectorAll(".chip.active")].map(c => c.dataset.sid)
  };
  let error;
  function validate(field, message) {
    field.setAttribute("aria-invalid", String(!!message));
    if (message && !error) error = {field, message};
  }
  for (const [id, [key]] of Object.entries(tuningNumbers)) {
    const field = $(id);
    const integer = id !== "asMinSpeed";
    options[key] = numberInRange(field, integer);
    const label = field.closest("label").firstChild.textContent.trim();
    validate(field, options[key] === null ?
      label + " — " + (integer ? "целое число " : "") + "от " + field.min + " до " + field.max : "");
  }
  const badGame = games.find(name => !/^[^\\/:*?"<>|\x00-\x1f]{1,251}\.exe$/i.test(name));
  validate($("asGames"), games.length > 128 ? "Можно указать до 128 игр" :
    badGame ? "Укажите только имена файлов .exe, по одному в строке" :
    options.game_mode && !games.length ? "Добавьте хотя бы одну игру или выключите игровой режим" : "");
  tuningDirty = !!error || JSON.stringify(options) !== JSON.stringify(savedAutoOptions());
  const editing = tuningDirty || tuningSaving;
  document.querySelector(".balanceBar").classList.toggle("editing", editing);
  $("autoDraft").classList.toggle("hidden", !editing);
  $("autoDraft").textContent = tuningSaving ? "Сохраняю…" : "Не сохранено";
  $("autoDraftMessage").textContent = error?.message || "";
  $("revertAutoBtn").classList.toggle("hidden", !editing);
  document.querySelector('[data-settings="balanceDeck"]').classList.toggle("changed", tuningDirty);
  $("revertAutoBtn").disabled = tuningSaving;
  $("saveAutoBtn").disabled = tuningSaving || !tuningDirty;
  $("saveAutoBtn").title = tuningDirty ? "Сохранить параметры · Ctrl+S" : "Включение и выбор режима применяются сразу";
  return {options, error};
}

async function saveAutoOptions() {
  if (tuningSaving) return false;
  const {options, error} = updateAutoDraft();
  if (error) {
    error.field.focus();
    return false;
  }
  if (!tuningDirty) return true;
  tuningSaving = true;
  updateAutoDraft();
  try {
    const res = await host.save_settings({auto_switch:options});
    const accepted = res?.settings?.auto_switch;
    if (!res?.ok || !accepted) {
      toast(res?.error || "Не удалось сохранить параметры", true);
      return false;
    }
    const edited = JSON.stringify(options) !== JSON.stringify(updateAutoDraft().options);
    const auto = STATE.settings.auto_switch ||= {};
    for (const key of Object.keys(options)) auto[key] = accepted[key] ?? options[key];
    if (STATE.status?.balancer) STATE.status.balancer.game_mode = auto.game_mode;
    if (!edited) resetAutoOptions();
    toast(edited ? "Предыдущие правки сохранены. Новые ещё не применены." : "Параметры балансера сохранены ♂");
    return !edited;
  } catch {
    toast("Нет ответа службы. Изменения остались в форме.", true);
    return false;
  } finally {
    tuningSaving = false;
    updateAutoDraft();
  }
}

function renderAuto() {
  if ($("subRefreshHours")) $("subRefreshHours").value = String(STATE.settings?.sub_refresh_hours ?? 0);
  const a = (STATE.settings || {}).auto_switch || {};
  if (a.mode && BALANCER_MODES.includes(a.mode)) {
    selectedMode = a.mode;
    if (linked) {
      const idx = modeIndex(a.mode);
      if (idx !== fighter) chooseFighter(idx, false);
    } else {
      updateProfile();
    }
  }
  showAutomation(STATE.status?.balancer || a);
  resetAutoOptions();
  if ($("killSwitch")) $("killSwitch").checked = STATE.settings?.kill_switch === true;
  if ($("asRecovery")) $("asRecovery").checked = STATE.settings?.auto_recovery !== false;
  if ($("asAutoConnect")) $("asAutoConnect").checked = !!STATE.settings?.auto_connect;
  if ($("asAutostart")) $("asAutostart").checked = !!STATE.autostart;
  if ($("asMode")) $("asMode").value = a.mode || activeMode();
  if ($("ipv6Mode")) $("ipv6Mode").value = STATE.settings?.ipv6_mode || "auto";
  const dpi = (STATE.settings || {}).dpi || {};
  if ($("dpiEnabled")) $("dpiEnabled").checked = !!dpi.enabled;
  if ($("dpiPackets")) $("dpiPackets").value = dpi.packets || "tlshello";
  if ($("dpiLength")) $("dpiLength").value = dpi.length || "100-200";
  if ($("dpiInterval")) $("dpiInterval").value = dpi.interval || "10-20";

  document.getElementById("pathSb").textContent = STATE.settings.sing_box_path || "";
  document.getElementById("pathXr").textContent = STATE.settings.xray_path || "";
  document.getElementById("pathTun").textContent = STATE.settings.tun_interface || "";
  const dev = !!STATE.status?.dev_mode;
  if (dev) {
    for (const id of ["asAutostart", "asAutoConnect", "killSwitch", "ipv6Mode", "routeCheck", "updateBadge", "checkUpdateBtn"]) {
      const control = $(id);
      if (control) {
        control.disabled = true;
        control.title = "Недоступно в DEV · локальный прокси";
      }
    }
    $("updateStatus").textContent = "DEV · обновление через Git";
  }
  if ($("daemonApiUrl")) $("daemonApiUrl").textContent = dev ? "http://127.0.0.1:18777" : "http://127.0.0.1:17777";
  if ($("probeApiUrl")) $("probeApiUrl").textContent = dev ? "http://127.0.0.1:18778" : "http://127.0.0.1:17778";
  if ($("appVersion")) $("appVersion").textContent = STATE.version || "—";
  renderBalancerHistory(STATE.status?.balancer?.history);
}

let canDownload = false;
let latestVersion = "";
let checkingUpdate = false;
let updating = false;
let lastUpdateUrl = "";
let updateChecked = false;
async function checkUpdate(silent = false) {
  if (STATE.status?.dev_mode || updating || checkingUpdate) return;
  checkingUpdate = true;
  const btn = $("checkUpdateBtn");
  const badge = $("updateBadge");
  const statusEl = $("updateStatus");
  const copyBtn = $("copyUpdateUrlBtn");
  const curLabel = STATE.version ? "v" + STATE.version : "v—";
  for (const id of ["downloadOnlyBtn", "downloadUpdateBtn"]) if ($(id)) $(id).disabled = true;
  if (btn) btn.disabled = true;
  if (badge) {
    badge.disabled = true;
    badge.textContent = curLabel + " …";
    badge.title = "Проверяю обновления на GitHub…";
  }
  if (!silent && statusEl) statusEl.textContent = "Проверяю GitHub Releases…";
  try {
    const res = await host.check_update(!silent);
    updateChecked = true;
    if (!res?.ok) {
      if (badge) {
        badge.classList.remove("available");
        badge.textContent = curLabel;
        badge.title = res?.error || "Не удалось проверить обновления · Нажмите, чтобы повторить";
      }
      if (!silent) {
        if (statusEl) statusEl.textContent = res?.error || "Ошибка проверки";
        toast(res?.error || "Не удалось проверить обновления", true);
      }
      return;
    }
    if (res.current) {
      STATE.version = res.current;
      if ($("appVersion")) $("appVersion").textContent = res.current;
    }
    if (res.available) {
      latestVersion = res.latest;
      canDownload = !!(res.asset_url && res.sha256_url);
      lastUpdateUrl = res.url || "";
      if (badge) {
        badge.classList.add("available");
        badge.textContent = `↑ v${res.latest}`;
        badge.title = `Доступно обновление ${res.latest} · Нажмите, чтобы открыть обновление`;
      }
      STATE.guardian = res.guardian || {reason: res.download_only ? "Установка временно отложена" : ""};
      if (statusEl) statusEl.textContent = "Доступна " + res.latest +
        (canDownload ? " · SHA-256 проверяется автоматически" : " · архив ещё не опубликован");
      if (copyBtn) copyBtn.classList.toggle("hidden", !lastUpdateUrl);
      toast(`Доступно обновление Ga4iVPN ${res.latest}`);
    } else {
      lastUpdateUrl = "";
      latestVersion = res.current;
      canDownload = false;
      if (badge) {
        badge.classList.remove("available");
        badge.textContent = `v${res.current}`;
        badge.title = (res.message || `Актуальная версия ${res.current}`) + " · Нажмите для проверки";
      }
      if (copyBtn) copyBtn.classList.add("hidden");
      if ($("downloadUpdateBtn")) $("downloadUpdateBtn").classList.add("hidden");
      if (statusEl) statusEl.textContent = res.message || `Актуальная (${res.current})`;
      if (!silent) toast(`Установлена актуальная версия ${res.current}`);
    }
  } catch {
    if (badge) {
      badge.classList.remove("available");
      badge.textContent = curLabel;
      badge.title = "Ошибка связи с ядром · Нажмите, чтобы повторить";
    }
    if (!silent) {
      if (statusEl) statusEl.textContent = "Ошибка связи с ядром";
      toast("Не удалось проверить обновления", true);
    }
  } finally {
    checkingUpdate = false;
    for (const id of ["downloadOnlyBtn", "downloadUpdateBtn"]) if ($(id)) $(id).disabled = false;
    if (btn) btn.disabled = false;
    if (badge) badge.disabled = false;
    renderGuardian();
  }
}

async function runUpdate(deferInstall) {
  if (updating || checkingUpdate || !STATE.daemonUp || STATE.status?.dev_mode) return;
  const ready = readyUpdate(STATE.guardian);
  const target = ready || latestVersion;
  if (!target || (!ready && !canDownload)) return;
  if (!deferInstall && STATE.guardian?.reason) return toast(STATE.guardian.reason);
  const expected = sessionSnapshot(STATE.status);
  const controls = ["checkUpdateBtn", "downloadOnlyBtn", "downloadUpdateBtn", "updateBadge"].map($).filter(Boolean);
  const bar = $("updateProgress");
  const status = $("updateStatus");
  function show(label, pct) {
    bar.classList.remove("hidden");
    bar.setAttribute("aria-valuenow", String(pct));
    $("updateProgressText").textContent = label;
    $("updateProgressPct").textContent = pct + "%";
    $("updateProgressBar").style.width = pct + "%";
  }
  updating = true;
  for (const btn of controls) btn.disabled = true;
  try {
    status.textContent = "Версия " + target;
    if (!ready) {
      show("Подготовка…", 0);
      const start = await host.download_update(target);
      if (!start?.ok) throw new Error(start?.error || "Не удалось начать загрузку");
      let missing = 0;
      const mb = bytes => (bytes / 1048576).toFixed(1);
      while (true) {
        await new Promise(resolve => setTimeout(resolve, 300));
        const p = (await host.get_update_progress())?.progress;
        if (!p?.state || p.state === "idle") {
          if (++missing < 5) continue;
          throw new Error("Нет данных о загрузке. Проверьте связь со службой.");
        }
        missing = 0;
        if (p.state === "checking") {
          show("Проверка релиза…", 0);
        } else if (p.state === "downloading") {
          const pct = p.total > 0 ? Math.min(99, Math.round(p.downloaded / p.total * 100)) : 0;
          show("Скачивание " + mb(p.downloaded) + (p.total ? " / " + mb(p.total) : "") + " МБ", pct);
        } else if (p.state === "verifying") {
          show("Проверка SHA-256…", 100);
        } else if (p.state === "ready") {
          if (p.version !== target) throw new Error("Версия изменилась. Проверьте обновления ещё раз.");
          STATE.guardian = {...STATE.guardian, ready_version: target};
          break;
        } else {
          throw new Error(p.error || "Загрузка прервана. Проверьте обновления ещё раз.");
        }
      }
    }
    // The intent belongs to this click, even when the game closes during download.
    if (deferInstall || STATE.guardian?.reason) {
      return toast("Пакет " + target + " проверен. Для установки потребуется отдельное нажатие.");
    }
    if (!sameSession(expected)) {
      return toast("Пакет готов. Подключение изменилось, подтвердите установку ещё раз.");
    }
    show("Распаковка и проверка установщика…", 100);
    const applied = await host.apply_update(target, expected);
    if (applied?.deferred) {
      STATE.guardian = {...STATE.guardian, ready_version: target, reason: applied.reason};
      return toast(applied.reason);
    }
    if (!applied?.ok) throw new Error(applied?.error || "Ошибка установки");
    toast("Устанавливаю обновление и перезапускаюсь…");
    setTimeout(() => host.quit_for_update?.(), 250);
  } catch (error) {
    STATE.guardian = {...STATE.guardian, ready_version: ""};
    status.textContent = error.message || "Ошибка обновления";
    toast(status.textContent, true);
  } finally {
    bar.classList.add("hidden");
    updating = false;
    for (const btn of controls) btn.disabled = false;
    renderGuardian();
  }
}

function renderLogs(lines) {
  logLines = Array.isArray(lines) ? lines : [];
  const box = $("logsBox");
  const query = $("logsSearch").value.trim().toLowerCase();
  const matches = query ? logLines.filter(s => s.toLowerCase().includes(query)) : logLines;
  $("logsCount").textContent = query ? matches.length + " / " + logLines.length : "Строк " + logLines.length;
  const empty = {events:"Пока нет событий.", balancer:"Пока нет решений балансера.",
    updates:"Здесь появятся результаты скачивания и установки обновлений."};
  const text = matches.join("\n") || (query ? "Совпадений нет." : empty[logsView]);
  if (box.textContent !== text) {
    box.textContent = text;
    box.scrollTop = box.scrollHeight;
  }
}

let connectionRevision = 0;
async function pollStatus() {
  if (pending || autoSaving) return;
  _pollTick++;
  // Slow down polling to every ~15s when hidden in system tray to save CPU/disk/battery.
  if (host.is_window_hidden?.() && _pollTick % 5 !== 0) return;
  const revision = connectionRevision;
  try {
    const res = await host.get_status();
    if (revision !== connectionRevision) return;
    const switched = STATE.status?.connected && res.status?.connected &&
      STATE.status.node_id !== res.status.node_id;
    if (res.ok && STATE.daemonUp && STATE.initialized && (switched || STATE.status?.connected !== res.status?.connected)) {
      connectionCue(STATE.status?.connected, res.status);
    }
    if (!res.ok) {
      STATE.daemonUp = false;
      STATE.probeUp = false;
      renderHero();
      return;
    }
    if (!STATE.daemonUp) {
      const boot = await host.get_bootstrap();
      if (!boot.ok || revision !== connectionRevision) return;
      STATE = {...STATE, ...boot};
      renderNodes();
      renderSubs();
      if (!STATE.initialized) {
        renderAuto();
        renderSplitTun();
        STATE.initialized = true;
      }
      if (!updateChecked) void checkUpdate(true);
    }
    STATE.daemonUp = true;
    STATE.probeUp = !!res.probe_service_up;
    const changed = STATE.status?.node_id !== res.status?.node_id ||
      STATE.status?.connected !== res.status?.connected ||
      STATE.status?.engine !== res.status?.engine;
    const prevChecked = STATE.status?.active_probe?.checked_at;
    const finishedScan = res.status?.balancer?.last_run &&
      res.status.balancer.last_run !== STATE.status?.balancer?.last_run &&
      res.status.balancer.state !== "checking";
    const newChecked = res.status?.active_probe?.checked_at;
    if (revision !== connectionRevision) return;
    STATE.status = res.status;
    STATE.guardian = res.guardian;
    renderGeo();
    renderHero();
    if (changed) renderNodes();
    const catalogChanged = res.catalog_revision != null && res.catalog_revision !== STATE.catalog_revision;
    if (catalogChanged || finishedScan || (newChecked && newChecked !== prevChecked)) {
      // Refresh node row pings when auto-probe completes
      const before = STATE.nodes;
      const nr = await host.get_nodes();
      if (nr.ok && revision === connectionRevision && before === STATE.nodes) {
        STATE.nodes = nr.nodes;
        if (nr.subs && nr.catalog_revision !== STATE.catalog_revision) {
          STATE.subs = nr.subs;
          STATE.catalog_revision = nr.catalog_revision;
          renderSubs();
        }
        renderNodes();
      }
    }
    if (openTab === "logs" && !host.is_window_hidden?.()) {
      if (logsView !== "conns") void refreshLogs(true);
      else if (!connsPaused) void refreshConnections();
    }
  } catch (e) {
    STATE.daemonUp = false;
    renderHero();
  }
}

function fmtBytes(n) {
  const b = Number(n) || 0;
  if (b < 1024) return `${b} B`;
  if (b < 1024 * 1024) return `${(b / 1024).toFixed(1)} KB`;
  if (b < 1024 * 1024 * 1024) return `${(b / (1024 * 1024)).toFixed(1)} MB`;
  return `${(b / (1024 * 1024 * 1024)).toFixed(2)} GB`;
}

function isIpTarget(val) {
  if (!val) return false;
  return val.includes(":") || /^\d{1,3}(\.\d{1,3}){3}$/.test(val);
}

async function applyConnRule(row, action) {
  const cur = STATE.split_tun || {};
  const st = STATE.status || {};
  const profile = st.routing_profile || STATE.settings?.routing_profile;
  if (cur.enabled === false || st.kill_switch || st.kill_switch_active || STATE.settings?.kill_switch ||
      profile === "ru_exit" || (profile === "ru_relay" && (st.split_mode || STATE.settings?.ru_relay?.split_mode) !== "custom_split"))
    return toast("Для быстрых правил нужен активный пользовательский Split-TUN без Kill Switch", true);
  const target = action.startsWith("proxy") ? "proxy" : "direct";
  const kind = action.endsWith("_proc") ? "process" : row.host && !isIpTarget(row.host) ? "domain" : "ip";
  const value = kind === "process" ? row.process : kind === "domain" ? row.host : row.ip || row.host;
  if (!value) return toast("Нет домена, IP или процесса для правила", true);
  const rules = (cur.route_overrides || []).filter(r => r.kind !== kind || r.value.toLowerCase() !== value.toLowerCase());
  const next = {...cur, route_overrides: [...rules, {kind, value, target}]};
  const label = value + (target === "proxy" ? " → VPN" : " → в обход");
  const res = await commitSplit(next, true);
  if (!res) return;
  toast(res.reloaded ? `${label} (применено)` : label);
  setTimeout(() => void refreshConnections(), 800);
}

function renderConnections() {
  const listEl = $("connsList");
  const statsEl = $("connsStats");
  if (!listEl || !statsEl) return;
  if (!lastConns.available) {
    statsEl.textContent = "—";
    listEl.replaceChildren(element("div", "hint", lastConns.reason || "Нет данных"));
    return;
  }
  const q = connsSearch.trim().toLowerCase();
  const rows = (lastConns.connections || []).filter(r => {
    if (connsFilter !== "all" && r.outbound !== connsFilter) return false;
    if (!q) return true;
    return [r.process, r.host, r.ip, r.chain, r.rule].some(v => String(v || "").toLowerCase().includes(q));
  });
  statsEl.textContent = `${lastConns.count} сокетов · ↑ ${fmtBytes(lastConns.upload_total)} · ↓ ${fmtBytes(lastConns.download_total)}${lastConns.memory ? " · " + fmtBytes(lastConns.memory) : ""}`;
  if (!rows.length) {
    listEl.replaceChildren(element("div", "hint", "Соединений по фильтру нет."));
    return;
  }
  listEl.replaceChildren(...rows.map(r => {
    const target = `${r.host || r.ip}${r.port ? ":" + r.port : ""}`;
    const metaParts = [
      r.process || "—",
      r.network.toUpperCase(),
      r.count > 1 ? `×${r.count}` : "",
      `↑${fmtBytes(r.upload)} ↓${fmtBytes(r.download)}`,
      r.chain && r.chain !== r.outbound ? r.chain : "",
      r.rule || "",
    ].filter(Boolean);
    const actions = [];
    if (r.outbound !== "direct") {
      const bDirect = element("button", "btn sm", "В обход", {title: "Добавить домен/IP в обход VPN"});
      bDirect.onclick = () => withBusy(bDirect, () => applyConnRule(r, "direct"));
      actions.push(bDirect);
      if (r.process) {
        const bProc = element("button", "btn sm", ".exe", {title: `Добавить ${r.process} в обход VPN`});
        bProc.onclick = () => withBusy(bProc, () => applyConnRule(r, "direct_proc"));
        actions.push(bProc);
      }
    } else {
      const bProxy = element("button", "btn sm", "Через VPN", {title: "Отправить домен/IP через VPN"});
      bProxy.onclick = () => withBusy(bProxy, () => applyConnRule(r, "proxy"));
      actions.push(bProxy);
      if (r.process) {
        const proc = element("button", "btn sm", ".exe", {title:"Через VPN для " + r.process});
        proc.onclick = () => withBusy(proc, () => applyConnRule(r, "proxy_proc"));
        actions.push(proc);
      }
    }
    return element("div", "conn-row", null, {}, [
      element("div", "conn-main", null, {}, [
        element("div", "conn-title", null, {}, [
          element("span", `conn-badge ${r.outbound}`, r.outbound === "direct" ? "DIRECT" : r.outbound === "block" ? "BLOCK" : "VPN"),
          element("span", "conn-host", target, {title: r.process_path || target}),
        ]),
        element("div", "conn-meta", metaParts.join(" · ")),
      ]),
      element("div", "conn-actions", null, {}, actions),
    ]);
  }));
}

async function refreshConnections() {
  try {
    const res = await host.get_connections();
    if (res && typeof res === "object") {
      lastConns = {
        available: !!res.available,
        reason: res.reason || res.error || "",
        connections: Array.isArray(res.connections) ? res.connections : [],
        count: Number(res.count) || 0,
        upload_total: Number(res.upload_total) || 0,
        download_total: Number(res.download_total) || 0,
        memory: Number(res.memory) || 0,
      };
    }
  } catch {
    lastConns = { available: false, reason: "Нет связи с ядром", connections: [], count: 0, upload_total: 0, download_total: 0, memory: 0 };
  }
  renderConnections();
}

function canFollowLogs() {
  const box = $("logsBox");
  return openTab === "logs" && $("logsFollow").checked && !host.is_window_hidden?.() &&
    box.scrollTop + box.clientHeight >= box.scrollHeight - 3 && !globalThis.getSelection?.()?.toString();
}

async function refreshLogs(automatic = false) {
  if (logsView === "conns" || (automatic && (logPending || !canFollowLogs()))) return;
  const view = logsView, request = ++logRequest;
  logPending = true;
  try {
    const res = await host.get_logs(view);
    if (view !== logsView || request !== logRequest || (automatic && !canFollowLogs())) return;
    if (res?.ok && Array.isArray(res.logs)) renderLogs(res.logs);
    else {
      $("logsCount").textContent = "Нет связи";
      if (!logLines.length) $("logsBox").textContent = "Не удалось получить журнал. Повторите обновление.";
      if (!automatic) toast(res?.error || "Не удалось получить журнал", true);
    }
  } finally {
    if (request === logRequest) logPending = false;
  }
}

function closeGroupMenu() {
  document.getElementById("groupCtxMenu").classList.add("hidden");
}

let _renameTarget = "";

function openRenameModal(groupName) {
  _renameTarget = groupName;
  const inp = document.getElementById("renameInput");
  inp.value = groupName;
  document.getElementById("renameModal").classList.remove("hidden");
  setTimeout(() => { inp.focus(); inp.select(); }, 20);
}

function closeRenameModal() {
  document.getElementById("renameModal").classList.add("hidden");
  _renameTarget = "";
}

function positionMenu(menu, x, y) {
  menu.classList.remove("hidden");
  const rect = menu.getBoundingClientRect();
  const px = Math.min(x, window.innerWidth - rect.width - 8);
  const py = Math.min(y, window.innerHeight - rect.height - 8);
  menu.style.left = `${Math.max(8, px)}px`;
  menu.style.top = `${Math.max(8, py)}px`;
}

async function requestGroupConnection(group) {
  if (!STATE.daemonUp) return toast("Нет связи со службой VPN", true);
  if (pending) return toast(pending);
  if (STATE.status?.balancer?.search) return toast("Поиск уже идёт");
  const revision = connectionRevision, expected = sessionSnapshot(STATE.status);
  if (STATE.status?.connected && !await confirmAction(
    "Сравнить серверы группы «" + group + "» и подключиться к лучшему? При смене сервера связь может прерваться.",
    "Сравнить и подключиться")) return;
  if (revision !== connectionRevision || !sameSession(expected) || STATE.status?.balancer?.search) return;
  await connectByProfile(group, expected);
}

function openGroupMenu(x, y, groupName) {
  const menu = document.getElementById("groupCtxMenu");
  const groupNodes = STATE.nodes.filter(n => (n.group || "Imported") === groupName);
  const ids = groupNodes.map(n => n.id);
  const hasSub = (STATE.subs || []).some(s => s.name === groupName);
  const isCollapsed = STATE.collapsedGroups.has(groupName);

  const curSort = STATE.groupSort[groupName] || "none";
  const sortLabel = curSort === "asc"
    ? "↓ Сортировать (убывание)"
    : (curSort === "desc" ? "✕ Сбросить сортировку" : "↑ Сортировать по пингу");

  const item = (action, text) => element("button", "ctx-item" + (action === "delete" ? " danger" : ""),
    text, {"data-gact":action,role:"menuitem"});
  menu.replaceChildren(element("div","ctx-title",groupName + " (" + groupNodes.length + ")"),
    item("ping","Замерить пинг группы"), item("fastest","Подключить самый быстрый"),
    item("sort",sortLabel), item("toggle",isCollapsed ? "▸ Развернуть группу" : "▾ Свернуть группу"),
    ...(hasSub ? [item("refresh","↻ Обновить подписку")] : []), box("ctx-sep",[]),
    item("rename","Переименовать группу"), item("delete","Удалить группу"));

  positionMenu(menu, x, y);
  menu.querySelectorAll(".ctx-item").forEach(btn => {
    btn.onclick = async (ev) => {
      ev.stopPropagation();
      const act = btn.dataset.gact;
      closeGroupMenu();

      if (act === "ping") {
        if (_probeTimer) return toast("Проверка уже выполняется", true);
        showProbeBar(`HTTP 204 по группе «${groupName}» (${ids.length} нод)…`);
        try {
          const res = await host.probe_group(ids, false);
          if (!res.ok) return toast(res.error || "Ошибка пинга", true);
          STATE.nodes = res.nodes;
          STATE.status = res.status;
          renderHero();
          renderNodes();
          toast(`Группа «${groupName}» пропингована ♂`);
        } catch {
          toast("Ошибка пинга группы", true);
        } finally {
          hideProbeBar();
        }
      } else if (act === "fastest") {
        await requestGroupConnection(groupName);
      } else if (act === "sort") {
        const next = curSort === "none" ? "asc" : (curSort === "asc" ? "desc" : "none");
        if (next === "none") delete STATE.groupSort[groupName];
        else STATE.groupSort[groupName] = next;
        renderNodes();
        toast(next === "asc" ? `«${groupName}»: ↑ по возрастанию` : (next === "desc" ? `«${groupName}»: ↓ по убыванию` : `«${groupName}»: порядок сброшен`));
      } else if (act === "toggle") {
        if (STATE.collapsedGroups.has(groupName)) STATE.collapsedGroups.delete(groupName);
        else STATE.collapsedGroups.add(groupName);
        renderNodes();
      } else if (act === "refresh") {
        await refreshSubscriptions(groupName);
      } else if (act === "rename") {
        openRenameModal(groupName);
      } else if (act === "delete") {
        const expected = await confirmRemoval("Удалить группу «" + groupName + "»? Серверов в группе — " + ids.length + ".", ids);
        if (!expected) return;
        const res = await host.delete_group(groupName, expected, ids);
        if (!res.ok) return toast(res.error || "Ошибка удаления", true);
        STATE.nodes = res.nodes;
        STATE.subs = res.subs;
        if (res.status) STATE.status = res.status;
        STATE.collapsedGroups.delete(groupName);
        renderNodes();
        renderSubs();
        toast(`Группа «${groupName}» удалена (-${res.removed})`);
      }
    };
  });
}

async function init() {
  document.querySelectorAll("[data-win]").forEach(b => {
    b.onclick = () => host.window_action(b.dataset.win);
  });
  $("resize").onmousedown = e => {
    if (e.button === 0) host.window_action("resize");
  };
  await initArcade();
  switchPanel("nodes");
  bindSettingsNav();
  bindNodeList();
  document.querySelectorAll("[data-open]").forEach(button => {
    button.onclick = () => switchPanel(button.dataset.open);
  });
  $("home").onclick = $("close").onclick = () => switchPanel("nodes");
  $("connectionAlert").onclick = () => {
    if (!STATE.daemonUp || STATE.status?.connected) return;
    if (STATE.status?.kill_switch_active) {
      switchPanel("auto", "generalDeck");
      $("killSwitch").focus();
    } else {
      switchPanel("split");
      $("routingProfile").focus();
    }
  };
  if ($("quick")) $("quick").onclick = () => connectByProfile();
  const closeIntro = () => {
    $("introModal")?.classList.add("hidden");
    if ($("introSkipCheck")?.checked && !introSeen) {
      introSeen = true;
      saveArcade();
    }
  };
  if ($("introOkBtn")) $("introOkBtn").onclick = closeIntro;
  if ($("introModal")) $("introModal").onclick = (e) => { if (e.target.id === "introModal") closeIntro(); };
  if (!introSeen && !compactMode) $("introModal")?.classList.remove("hidden");
  document.addEventListener("keydown", e => {
    if (!$("renameModal").classList.contains("hidden")) return;
    if ($("confirmModal") && !$("confirmModal").classList.contains("hidden")) return;
    if ($("introModal") && !$("introModal").classList.contains("hidden")) return;
    const tag = document.activeElement?.tagName;
    const inField = tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT";
    if (!inField && (e.key === "F2" || e.key === "F3")) {
      e.preventDefault();
      if (!e.repeat) $(e.key === "F2" ? "fighter" : "sound").click();
      return;
    }
    if (e.ctrlKey && e.code === "KeyS" && openTab === "auto" && settingsPage === "balanceDeck") {
      e.preventDefault();
      if (!e.repeat) $("saveAutoBtn").click();
      return;
    }
    if (e.ctrlKey && ["KeyF","KeyI"].includes(e.code)) {
      e.preventDefault();
      if (e.code === "KeyF" && openTab === "logs") {
        const search = $(logsView === "conns" ? "connsSearch" : "logsSearch");
        search.focus();
        search.select?.();
        return;
      }
      switchPanel(e.code === "KeyF" ? "nodes" : "import");
      if (e.code === "KeyF") $("searchInput").focus();
    }
  });

  document.getElementById("searchInput").oninput = (e) => {
    const val = e.target.value;
    if (val && !STATE.search) {
      STATE.collapsedBeforeSearch = new Set(STATE.collapsedGroups);
      STATE.collapsedGroups.clear();
    } else if (!val && STATE.collapsedBeforeSearch) {
      STATE.collapsedGroups = STATE.collapsedBeforeSearch;
      STATE.collapsedBeforeSearch = null;
    }
    STATE.search = val;
    renderNodes();
  };

  document.getElementById("sortPingBtn").onclick = (e) => {
    STATE.globalSort = STATE.globalSort === "none" ? "asc" : (STATE.globalSort === "asc" ? "desc" : "none");
    STATE.groupSort = Object.create(null);
    e.target.classList.toggle("active", STATE.globalSort !== "none");
    e.target.textContent = STATE.globalSort === "asc" ? "↑ По пингу" : (STATE.globalSort === "desc" ? "↓ По пингу" : "↕ По пингу");
    renderNodes();
  };

  document.getElementById("expandAllBtn").onclick = () => {
    const allGroups = [...new Set(STATE.nodes.map(n => n.group || "Imported"))];
    if (STATE.collapsedGroups.size) STATE.collapsedGroups.clear();
    else STATE.collapsedGroups = new Set(allGroups);
    renderNodes();
  };

  document.getElementById("connectBtn").onclick = toggleMainConnection;

  document.getElementById("probeAllBtn").onclick = async (e) => {
    const btn = e.currentTarget;
    btn.disabled = true;
    showProbeBar(`HTTP 204 по всем ${STATE.nodes.length} нодам (без двойного VPN)…`);
    try {
      const res = await host.probe_all(false, false);
      if (!res.ok) {
        sharedCue("Oh shit, I'm sorry!", "sorry");
        return toast(res.error || "Ошибка", true);
      }
      STATE.nodes = res.nodes;
      STATE.status = res.status;
      renderHero();
      renderNodes();
      speak("probe");
      toast("Пинг обновлён");
    } catch {
      sharedCue("Oh shit, I'm sorry!", "sorry");
      toast("Ошибка проверки серверов", true);
    } finally {
      hideProbeBar();
      btn.disabled = false;
    }
  };

  document.getElementById("checkFiveBtn").onclick = async (e) => {
    const id = STATE.status?.node_id;
    if (!id) return toast("Сначала выбери ноду", true);
    const btn = e.currentTarget;
    btn.disabled = true;
    showProbeBar("Проверяю сервисы и скорость (GPT, Gemini, DeepSeek, YouTube, Steam)…");
    try {
      const res = await host.probe_node(id);
      if (!res.ok) {
        sharedCue("Oh shit, I'm sorry!", "sorry");
        return toast(res.error || "Ошибка", true);
      }
      STATE.nodes = res.nodes;
      STATE.status = res.status;
      renderHero();
      renderNodes();
      const services = STATE.status?.active_probe?.services || [];
      if (services.length === 5 && services.every(s => s.ok)) sharedCue("Dungeon master.", "five");
      toast(res.results?.[id]?.summary || "Готово");
    } catch {
      sharedCue("Oh shit, I'm sorry!", "sorry");
      toast("Ошибка проверки сервисов", true);
    } finally {
      hideProbeBar();
      btn.disabled = false;
    }
  };

  document.getElementById("doImportBtn").onclick = (e) => withBusy(e.currentTarget, async () => {
    const txt = document.getElementById("importText").value;
    const grp = document.getElementById("importGroup").value;
    const expected = STATE.subs?.length && /^https?:\/\/\S+$/i.test(txt.trim())
      ? await confirmCatalogChange("Импортировать подписку") : sessionSnapshot(STATE.status);
    if (!expected) return;
    const res = await host.import_input(txt, grp, expected);
    if (!res.ok) return toast(res.error, true);
    STATE.nodes = res.nodes;
    STATE.subs = res.subs;
    if (res.status) STATE.status = res.status;
    document.getElementById("importText").value = "";
    renderNodes();
    renderSubs();
    if (res.added) {
      sharedCue("Welcome to the club, buddy!", "import");
      $("searchInput").value = STATE.search = "";
      STATE.collapsedBeforeSearch = null;
      STATE.collapsedGroups.clear();
      renderNodes();
      switchPanel("nodes");
    }
    toast(`Добавлено ${res.added} из ${res.total_parsed} (${res.group}) ♂`);
  });

  $("refreshSubsBtn").onclick = e => withBusy(e.currentTarget, () => refreshSubscriptions());

  document.getElementById("pickExeBtn").onclick = async () => {
    const res = await host.pick_exe_file();
    if (res.ok && res.path) {
      const box = document.getElementById("stProcPaths");
      const paths = linesToArr(box.value);
      if (!paths.some(p => p.toLowerCase() === res.path.toLowerCase())) {
        box.value = [...paths, res.path].join("\n");
      }
    }
  };

  const routeHost = document.getElementById("routeHost");
  const result = document.getElementById("routeResult");
  const check = document.getElementById("routeCheck");
  routeHost.oninput = () => { result.textContent = ""; };
  routeHost.onkeydown = e => { if (e.key === "Enter") check.click(); };
  check.onclick = () => withBusy(check, async () => {
    const value = routeHost.value;
    result.textContent = "Проверяю…";
    const res = await host.route_check(value.trim());
    if (value === routeHost.value) result.textContent = res.ok ? res.lines.join("\n") : res.error || "Ошибка проверки";
  });

  $("saveSplitBtn").onclick = e => withBusy(e.currentTarget, async () => {
    const res = await commitSplit(splitPayload());
    if (res) toast(res.reloaded ? "Split-TUN сохранён и применён ♂" : "Split-TUN сохранён");
  });

  if ($("saveSubScheduleBtn")) $("saveSubScheduleBtn").onclick = (e) => withBusy(e.currentTarget, async () => {
    const hrs = numberInRange($("subRefreshHours"));
    if (hrs === null) {
      $("subRefreshHours").focus();
      return toast("Укажите целое число часов от 0 до 168. Ноль выключает обновление.", true);
    }
    const res = await host.save_settings({ sub_refresh_hours: hrs });
    if (!res.ok) return toast(res.error || "Ошибка сохранения расписания", true);
    STATE.settings = res.settings;
    $("subRefreshHours").value = String(res.settings.sub_refresh_hours);
    toast(hrs > 0 ? `Автообновление подписок: каждые ${hrs} ч` : "Автообновление подписок выключено");
  });

  if ($("asAutostart")) $("asAutostart").onchange = async (e) => {
    const want = e.target.checked;
    const res = await host.set_autostart(want);
    if (!res.ok) {
      e.target.checked = !want;
      return toast(res.error || "Не удалось обновить автозапуск", true);
    }
    STATE.autostart = !!res.autostart;
    toast(STATE.autostart ? "Автозапуск с Windows включён" : "Автозапуск выключен");
  };

  if ($("killSwitch")) $("killSwitch").onchange = async (e) => {
    const input = e.target;
    const want = input.checked;
    input.disabled = true;
    try {
      const res = await host.save_settings({kill_switch: want});
      if (!res.ok || res.settings?.kill_switch !== want) {
        input.checked = !want;
        return toast(res.error || "Обновите и перезапустите службу VPN", true);
      }
      STATE.settings = res.settings;
      if (res.status) STATE.status = res.status;
      renderHero();
      toast(want ? "Kill Switch включится при подключении. Исключения Split-TUN приостановлены." : "Kill Switch выключен");
    } catch {
      input.checked = !want;
      toast("Нет ответа службы. Проверьте состояние Kill Switch.", true);
    } finally {
      input.disabled = false;
    }
  };

  if ($("asEnabled")) $("asEnabled").onchange = e => changeAutomation(e.target);

  if ($("asRecovery")) $("asRecovery").onchange = async (e) => {
    const want = e.target.checked;
    const res = await host.save_settings({ auto_recovery: want });
    if (!res.ok) {
      e.target.checked = !want;
      return toast(res.error || "Не удалось сохранить настройку", true);
    }
    STATE.settings = res.settings;
    toast(want ? "Автовосстановление включено" : "Автовосстановление выключено");
  };

  if ($("asAutoConnect")) $("asAutoConnect").onchange = async (e) => {
    const want = e.target.checked;
    const res = await host.save_settings({ auto_connect: want });
    if (!res.ok) {
      e.target.checked = !want;
      return toast(res.error || "Не удалось сохранить настройку", true);
    }
    STATE.settings = res.settings;
    toast(want ? "Автоподключение при запуске включено" : "Автоподключение при запуске выключено");
  };

  if ($("ipv6Mode")) $("ipv6Mode").onchange = async (e) => {
    const want = e.target.value;
    const prev = STATE.settings?.ipv6_mode || "auto";
    e.target.disabled = true;
    try {
      if (!await confirmGameChange("Изменить режим IPv6")) {
        e.target.value = prev;
        return;
      }
      const res = await host.save_settings({ipv6_mode: want}, sessionSnapshot(STATE.status));
      if (!res.ok || res.settings?.ipv6_mode !== want) {
        e.target.value = prev;
        return toast(res.error || "Не удалось сохранить режим IPv6", true);
      }
      STATE.settings = res.settings;
      acceptConfigStatus(res);
      toast(res.reloaded ? "Режим IPv6 сохранён и применён" : "Режим IPv6 сохранён");
    } finally {
      e.target.disabled = false;
    }
  };

  if ($("asMode")) $("asMode").onchange = (e) => {
    const mode = e.target.value;
    if (!BALANCER_MODES.includes(mode)) return;
    selectedMode = mode;
    if (linked) {
      chooseFighter(modeIndex(mode), !compactMode);
      if (compactMode) {
        saveArcade();
        syncBalancerMode(false);
      }
    } else {
      updateProfile();
      syncBalancerMode(false);
    }
  };

  if ($("routingProfile")) $("routingProfile").onchange = () => {
    $("ruRelayFields")?.classList.toggle("hidden", $("routingProfile").value !== "ru_relay");
  };

  if ($("saveRoutingBtn")) $("saveRoutingBtn").onclick = (e) => withBusy(e.currentTarget, async () => {
    const profile = $("routingProfile").value;
    const relayId = $("relayNodeSelect").value || null;
    if (profile === "ru_relay" && !relayId) {
      return toast("В режиме RU Relay выберите промежуточный сервер", true);
    }
    const mtu = numberInRange($("relayChainMtu"));
    if (profile === "ru_relay" && mtu === null) {
      $("relayChainMtu").focus();
      return toast("MTU цепочки должен быть целым числом от 1280 до 9000", true);
    }
    if (!await confirmGameChange("Применить маршрутизацию")) return;
    const res = await host.save_settings({
      routing_profile: profile,
      ...(profile === "ru_relay" && {ru_relay: {
        relay_node_id: relayId,
        split_mode: $("relaySplitMode").value || "full_tunnel",
        chain_mtu: mtu,
      }}),
    }, sessionSnapshot(STATE.status));
    if (res.settings) {
      connectionRevision++;
      STATE.settings = res.settings;
      if (res.status) STATE.status = res.status;
      renderRoutingMode();
      if (res.nodes) {
        STATE.nodes = res.nodes;
        renderNodes();
      } else renderHero();
    }
    if (!res.ok) return toast(res.error || "Не удалось сохранить режим маршрутизации", true);
    toast(res.reloaded ? "Режим маршрутизации сохранён и применён" : "Режим маршрутизации сохранён");
  });

  if ($("saveDpiBtn")) $("saveDpiBtn").onclick = (e) => withBusy(e.currentTarget, async () => {
    if (!await confirmGameChange("Применить параметры DPI")) return;
    const res = await host.save_settings({
      dpi: {
        enabled: $("dpiEnabled").checked,
        packets: $("dpiPackets").value.trim() || "tlshello",
        length: $("dpiLength").value.trim() || "100-200",
        interval: $("dpiInterval").value.trim() || "10-20",
      },
    }, sessionSnapshot(STATE.status));
    if (!res.ok) return toast(res.error || "Ошибка сохранения DPI-профиля", true);
    STATE.settings = res.settings;
    acceptConfigStatus(res);
    toast(res.reloaded ? "DPI-профиль сохранён и применён" : "DPI-профиль сохранён");
  });

  if ($("exportProfileBtn")) $("exportProfileBtn").onclick = (e) => withBusy(e.currentTarget, async () => {
    const res = await host.export_profile();
    if (!res.ok) return toast(res.error || "Ошибка экспорта профиля", true);
    try { await copyText(res.path); } catch {}
    toast(`Профиль сохранён без ключей серверов. ${res.path}`, false, {
      label: "Открыть папку",
      onClick: () => void host.open_path?.(res.path),
    });
  });

  if ($("importProfileBtn")) $("importProfileBtn").onclick = (e) => withBusy(e.currentTarget, async () => {
    const picked = await host.pick_json_file();
    if (!picked.ok || !picked.text) return;
    let parsed;
    try { parsed = JSON.parse(picked.text); } catch { return toast("Некорректный JSON профиля", true); }
    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed) || parsed.schema !== "ga4ivpn-profile-v1") {
      return toast("Неподдерживаемая схема профиля (ожидалась ga4ivpn-profile-v1)", true);
    }
    if (!("settings" in parsed) && !("split_tun" in parsed)) {
      return toast("Профиль пуст: нет settings или split_tun", true);
    }
    if (tuningSaving) return toast("Дождитесь сохранения параметров балансера");
    if (tuningDirty && !await confirmAction("Импорт заменит несохранённые правки балансера. Продолжить?", "Импортировать")) return;
    if (!await confirmGameChange("Применить профиль")) return;
    const res = await host.import_profile(parsed, sessionSnapshot(STATE.status));
    if (!res.ok) return toast(res.error || "Ошибка импорта профиля", true);
    if (res.settings) STATE.settings = res.settings;
    if (res.split_tun) STATE.split_tun = res.split_tun;
    acceptConfigStatus(res);
    renderAuto();
    if (parsed.split_tun) renderSplitRules();
    toast(res.reloaded ? "Профиль импортирован и применён" : "Профиль импортирован");
  });

  if ($("exportDiagBtn")) $("exportDiagBtn").onclick = (e) => withBusy(e.currentTarget, async () => {
    const res = await host.export_diagnostics();
    if (!res.ok) return toast(res.error || "Ошибка экспорта диагностики", true);
    const copied = await copyText(res.path).catch(() => false);
    toast((copied ? "Путь к ZIP скопирован. " : "Диагностика сохранена. ") +
      "Проверьте архив перед отправкой. " + res.path, false, {
      label: "Открыть папку",
      onClick: () => void host.open_path?.(res.path),
    });
  });

  $("downloadOnlyBtn").onclick = () => runUpdate(true);
  $("downloadUpdateBtn").onclick = () => runUpdate(false);

  const importClient = async payload => {
    const expected = STATE.subs?.length ? await confirmCatalogChange("Импортировать") : sessionSnapshot(STATE.status);
    if (!expected) return;
    const res = await host.import_client({...payload, expected});
    if (!res?.ok) return toast(res?.error || "Ошибка импорта", true);
    STATE.nodes = res.nodes;
    STATE.subs = res.subs;
    if (res.split_tun && res.rules_added) mergeImportedRules(res.split_tun);
    if (res.status) STATE.status = res.status;
    renderNodes();
    renderSubs();
    const parts = [];
    if (res.subs_added) parts.push(`подписок +${res.subs_added}`);
    if (res.nodes_added) parts.push(`серверов +${res.nodes_added}`);
    if (res.rules_added) parts.push(`правил Split-TUN +${res.rules_added}`);
    const errNote = res.errors?.length ? ` (ошибок: ${res.errors.length})` : "";
    toast(`${res.group}: ${parts.length ? parts.join(", ") : "новых данных нет"}${errNote}`, !!res.errors?.length && !parts.length);
  };
  const refreshDetectedClients = async () => {
    const box = $("detectedClients");
    if (!box) return;
    try {
      const res = await host.detect_clients();
      const list = res?.clients || [];
      if (!list.length) {
        box.replaceChildren(element("span", "hint", "Локальные конфиги не найдены — выберите файл ниже."));
        return;
      }
      box.replaceChildren(...list.map(c => {
        const b = element("button", "btn btn-gold", `Импорт из ${c.name}`, {title: c.path});
        b.onclick = () => withBusy(b, () => importClient({client: c.id}));
        return b;
      }));
    } catch {}
  };
  if ($("detectClientsBtn")) $("detectClientsBtn").onclick = refreshDetectedClients;
  if ($("importClientFileBtn")) $("importClientFileBtn").onclick = (e) => withBusy(e.currentTarget, async () => {
    const picked = await host.pick_json_file();
    if (!picked.ok || !picked.text) return;
    await importClient({text: picked.text});
  });
  void refreshDetectedClients();

  $("balanceDeck").addEventListener("input", e => {
    if (e.target.closest(".balanceOptions")) updateAutoDraft();
  });
  $("saveAutoBtn").onclick = saveAutoOptions;
  $("revertAutoBtn").onclick = resetAutoOptions;

  $("runBalancerBtn").onclick = (e) => withBusy(e.currentTarget, async () => {
    if (tuningSaving) return;
    if (activeMode() === "manual") return toast("Выберите автоматический режим для проверки");
    const expected = sessionSnapshot(STATE.status);
    if (tuningDirty) {
      if (!await confirmAction("Проверить серверы с новыми параметрами балансера?", "Сохранить и проверить")) return;
      if (!await saveAutoOptions()) return;
    }
    if (!sameSession(expected)) return toast("Подключение изменилось. Повторите проверку.", true);
    if (STATE.guardian?.game && !STATE.status?.balancer?.game_mode &&
        !await confirmGameChange("Запустить подбор сервера")) return;
    connectionRevision++;
    const res = await host.run_balancer(true, expected);
    if (!res.ok) return toast(res.error || "Не удалось запустить балансер", true);
    if (res.status) {
      connectionRevision++;
      STATE.status = res.status;
      renderHero();
    }
    toast(res.duplicate ? "Поиск уже идёт" : "Балансер запущен в фоне — можно спокойно сворачивать");
  });

  if ($("checkUpdateBtn")) $("checkUpdateBtn").onclick = () => checkUpdate(false);
  if ($("updateBadge")) $("updateBadge").onclick = async () => {
    if (lastUpdateUrl || STATE.guardian?.ready_version) {
      switchPanel("auto", "updateCard");
      return;
    }
    await checkUpdate(false);
  };
  if ($("copyUpdateUrlBtn")) $("copyUpdateUrlBtn").onclick = async () => {
    if (!lastUpdateUrl) return;
    try {
      if (await copyText(lastUpdateUrl)) toast("Ссылка на релиз скопирована");
      else toast(lastUpdateUrl);
    } catch {
      toast(lastUpdateUrl);
    }
  };

  $("refreshLogsBtn").onclick = (e) => withBusy(e.currentTarget, () => refreshLogs());
  document.querySelectorAll("[data-journal]").forEach(b => b.onclick = () => setLogsView(b.dataset.journal));
  $("logsSearch").oninput = () => renderLogs(logLines);
  $("logsFollow").onchange = e => { if (e.target.checked) void refreshLogs(); };
  if ($("refreshConnsBtn")) $("refreshConnsBtn").onclick = (e) => withBusy(e.currentTarget, refreshConnections);
  if ($("connsPauseBtn")) $("connsPauseBtn").onclick = () => {
    connsPaused = !connsPaused;
    $("connsPauseBtn").textContent = connsPaused ? "Продолжить" : "Пауза";
    if (!connsPaused) void refreshConnections();
  };
  if ($("connsSearch")) $("connsSearch").oninput = (e) => {
    connsSearch = e.target.value || "";
    renderConnections();
  };
  document.querySelectorAll("[data-conn-filter]").forEach(btn => {
    btn.onclick = () => {
      connsFilter = btn.dataset.connFilter || "all";
      document.querySelectorAll("[data-conn-filter]").forEach(b => b.classList.toggle("active", b === btn));
      renderConnections();
    };
  });

  document.addEventListener("click", (e) => {
    if (!e.target.closest("#groupCtxMenu")) closeGroupMenu();
  });
  document.addEventListener("keydown", (e) => {
    if (_confirmResolve) {
      if (e.key === "Escape") {
        e.preventDefault();
        closeConfirmModal(false);
      } else if (e.key === "Tab") {
        e.preventDefault();
        (document.activeElement === $("confirmCancelBtn") ? $("confirmOkBtn") : $("confirmCancelBtn")).focus();
      }
      return;
    }
    const menu = $("groupCtxMenu");
    if (!menu.classList.contains("hidden") && (e.key === "ArrowDown" || e.key === "ArrowUp")) {
      const items = [...menu.querySelectorAll(".ctx-item")];
      if (items.length) {
        e.preventDefault();
        const idx = items.indexOf(document.activeElement);
        const next = e.key === "ArrowDown" ? (idx + 1) % items.length : (idx - 1 + items.length) % items.length;
        items[next].focus();
        return;
      }
    }
    if (e.key === "Escape") {
      if (openTab === "logs" && [ $("logsSearch"), $("connsSearch") ].includes(document.activeElement) &&
          document.activeElement.value) {
        e.preventDefault();
        document.activeElement.value = "";
        document.activeElement.oninput(e);
        return;
      }
      if ($("introModal") && !$("introModal").classList.contains("hidden")) closeIntro();
      else if ($("confirmModal") && !$("confirmModal").classList.contains("hidden")) closeConfirmModal(false);
      else if (!$("renameModal").classList.contains("hidden")) closeRenameModal();
      else if (!menu.classList.contains("hidden")) closeGroupMenu();
      else if (openTab !== "nodes") switchPanel("nodes");
      else if (STATE.search) {
        $("searchInput").value = STATE.search = "";
        if (STATE.collapsedBeforeSearch) {
          STATE.collapsedGroups = STATE.collapsedBeforeSearch;
          STATE.collapsedBeforeSearch = null;
        }
        renderNodes();
      }
    }
  });
  if ($("confirmCancelBtn")) $("confirmCancelBtn").onclick = () => closeConfirmModal(false);
  if ($("confirmOkBtn")) $("confirmOkBtn").onclick = () => closeConfirmModal(true);
  if ($("confirmModal")) $("confirmModal").onclick = (e) => {
    if (e.target.id === "confirmModal") closeConfirmModal(false);
  };
  document.getElementById("renameCancelBtn").onclick = closeRenameModal;
  document.getElementById("renameModal").onclick = (e) => {
    if (e.target.id === "renameModal") closeRenameModal();
  };
  document.getElementById("renameSaveBtn").onclick = (e) => withBusy(e.currentTarget, async () => {
    const newName = document.getElementById("renameInput").value.trim();
    if (!newName || !_renameTarget || newName === _renameTarget) {
      closeRenameModal();
      return;
    }
    const oldName = _renameTarget;
    closeRenameModal();
    const res = await host.rename_group(oldName, newName);
    if (!res.ok) return toast(res.error || "Ошибка переименования", true);
    STATE.nodes = res.nodes;
    STATE.subs = res.subs;
    if (STATE.collapsedGroups.has(oldName)) {
      STATE.collapsedGroups.delete(oldName);
      STATE.collapsedGroups.add(newName);
    }
    renderNodes();
    renderSubs();
    toast(`Группа «${oldName}» → «${newName}» ♂`);
  });
  document.getElementById("renameInput").addEventListener("keydown", (e) => {
    if (e.key === "Enter") document.getElementById("renameSaveBtn").click();
  });

  const boot = await host.get_bootstrap();
  if (!boot.ok) {
    STATE.daemonUp = false;
    renderHero();
    toast(boot.error || "daemon не запущен! Запусти start.bat", true);
  } else {
    STATE = { ...STATE, ...boot, initialized: true, daemonUp: true, probeUp: !!boot.probe_service_up };
    renderHero();
    renderNodes();
    renderSplitTun();
    renderSubs();
    renderAuto();
    renderLogs(boot.logs);
    void checkUpdate(true);
  }

  let ticks = 0, polling = false;
  return setInterval(() => {
    const activeSearch = STATE.status?.balancer?.search && !host.is_window_hidden?.();
    if ((++ticks % 3 === 0 || activeSearch) && !polling) {
      polling = true;
      void pollStatus().finally(() => { polling = false; });
    }
    if ((openTab === "auto" || openTab === "nodes") && !host.is_window_hidden?.()) updateClocks();
  }, 1000);
}


export async function mount(client) {
  host = client;
  return init();
}
