import { $, element, toast, withBusy } from "./controls.js";
import { commitSplit } from "./routing.js";
import { STATE, host, openTab } from "./state.js";

let logsView = "events";
let logLines = [], logRequest = 0, logPending = false;
let connsFilter = "all";
let connsSearch = "";
let connsPaused = false;
let lastConns = { available: false, reason: "", connections: [], count: 0, upload_total: 0, download_total: 0, memory: 0 };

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

/**
 * @param {{host?: string, ip?: string, process?: string}} row
 * @param {"direct" | "proxy" | "direct_proc" | "proxy_proc"} action
 */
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

function bindJournal() {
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
}

export {
  setLogsView,
  applyConnRule,
  bindJournal,
  connsPaused,
  logsView,
  refreshConnections,
  refreshLogs,
  renderLogs
};
