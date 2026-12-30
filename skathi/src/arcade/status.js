import { $, box, element, formatDuration } from "./controls.js";
import { activeMode, fighters, modeIndex, searchProgress, showAutomation } from "./fighters.js";
import { STATE, pending } from "./state.js";
import { lastUpdateUrl, renderGuardian, updateChecked } from "./updates.js";

let _probeTimer = null;
let _probeStart = 0;

function setProbeButtonsDisabled(disabled) {
  ["quick", "checkFiveBtn", "probeAllBtn"].forEach(id => {
    const el = $(id);
    if (el) el.disabled = disabled;
  });
  document.querySelectorAll?.('button[data-act="probe"]')?.forEach(b => { b.disabled = disabled; });
}

/**
 * @param {string} label
 */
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

function sourceLabel(source) {
  return ({
    "ui.server":"Вручную", "ui.main":"Кнопка подключения", tray:"Из трея",
    "balancer.fastest":"Авто · Билли", "balancer.services":"Авто · Ван",
    "balancer.rotate":"Авто · Рикардо", "ui.group":"Билли · по группе",
    startup:"Автозапуск", recovery:"Восстановление", reload:"Перезапуск", api:"API"
  })[source] || "";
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
  const directConnect = STATE.daemonUp && st.connecting;
  const progress = directConnect ? "Подключение · " + directConnect.target : searchProgress(search);
  const committing = search?.stage === "connecting" || !!directConnect;
  const activeSearch = search && search.source !== "watchdog";
  const cancelling = pending === "Отмена…" || pending === "Отмена поиска…";
  const canCancelConnect = committing && !cancelling;
  const cancellable = !!(activeSearch && !committing) || canCancelConnect;
  $("hero").classList.toggle("busy", !!pending || !!search || !!directConnect);
  const btn = $("connectBtn");
  btn.disabled = !STATE.daemonUp || (!!pending && !canCancelConnect);
  btn.classList.toggle("cancel-search", cancellable && !btn.disabled);
  btn.classList.toggle("working", STATE.daemonUp && !!pending && !canCancelConnect);
  const automatic = st.balancer?.enabled && activeMode() !== "manual";
  const action = canCancelConnect ? "Отменить" : cancellable ? "Отменить поиск" : online ? "Отключить" : empty ? "Добавить сервер" : automatic ? "Автоподбор" : "Подключить";
  $("statusLabel").textContent = (cancelling ? pending : progress || pending) || (!STATE.daemonUp ? "Нет связи с ядром" : dev ? (online ? "Прокси включён" : "Прокси выключен") : online ? "VPN подключён" : "VPN отключён");
  if (source && !pending && !progress) $("statusLabel").textContent += " · " + source;
  $("actionText").textContent = !STATE.daemonUp ? "Перезапустите start.bat" : canCancelConnect ? "Отменить" : pending || action;
  btn.title = btn.disabled ? $("actionText").textContent : action === "Автоподбор" ? "Найти сервер и подключиться · " + fighters[modeIndex(activeMode())].label : action;
  if ($("quick")) $("quick").disabled = !!pending || !!search || !!directConnect || !STATE.daemonUp || empty || !!_probeTimer;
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

export {
  _probeTimer,
  hideProbeBar,
  renderBalancerHistory,
  renderHero,
  renderSplitHint,
  showProbeBar
};
