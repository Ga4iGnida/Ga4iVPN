import { STATE, compactMode, connectionRevision, pending } from "./state.js";

let _confirmResolve = null;
let _confirmFocus = null;

/**
 * @param {string} message
 * @param {string} [okLabel]
 * @returns {Promise<boolean>}
 */
function confirmAction(message, okLabel = "Удалить") {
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

let _toastTimer = null;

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

function sessionSnapshot(status) {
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

const $ = id => document.getElementById(id);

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

export {
  $,
  _confirmResolve,
  arrToLines,
  box,
  closeConfirmModal,
  confirmAction,
  confirmGameChange,
  copyText,
  element,
  formatDuration,
  linesToArr,
  maskSubUrl,
  pingClass,
  sameSession,
  sessionSnapshot,
  toast,
  withBusy
};
