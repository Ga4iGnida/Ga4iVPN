let STATE = {
  nodes: [],
  status: {},
  subs: [],
  split_tun: {},
  country_presets: [],
  settings: {},
  search: "",
  globalSort: "none", // "none" | "asc" | "desc"
  groupSort: {},      // { [groupName]: "none" | "asc" | "desc" }
  collapsedGroups: new Set(),
  daemonUp: false,
  probeUp: false,
};

let _probeTimer = null;
let _probeStart = 0;

function showProbeBar(label) {
  const bar = document.getElementById("probeProgress");
  document.getElementById("probeProgressText").textContent = label;
  document.getElementById("probeProgressTime").textContent = "0.0 с";
  bar.classList.remove("hidden");
  _probeStart = Date.now();
  clearInterval(_probeTimer);
  $("quick").disabled = $("checkFiveBtn").disabled = true;
  _probeTimer = setInterval(() => {
    const sec = ((Date.now() - _probeStart) / 1000).toFixed(1);
    document.getElementById("probeProgressTime").textContent = `${sec} с`;
  }, 150);
}

function hideProbeBar() {
  clearInterval(_probeTimer);
  _probeTimer = null;
  renderHero();
  document.getElementById("probeProgress").classList.add("hidden");
}

function toast(msg, isErr = false) {
  const el = document.getElementById("toast");
  el.textContent = msg;
  el.classList.toggle("err", isErr);
  el.classList.remove("hidden");
  clearTimeout(window._toastTimer);
  window._toastTimer = setTimeout(() => el.classList.add("hidden"), 4000);
}

function linesToArr(txt) {
  return (txt || "").split(/\r?\n/).map(s => s.trim()).filter(Boolean);
}
function arrToLines(arr) {
  return (arr || []).join("\n");
}
function escapeHtml(s) {
  return String(s || "").replace(/[&<>"']/g, m => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[m]));
}

function pingClass(ms) {
  if (typeof ms !== "number") return "ping-none";
  if (ms <= 250) return "ping-good";
  if (ms <= 600) return "ping-mid";
  return "ping-bad";
}

let pending = "";
async function changeConnection(id) {
  if (pending || !STATE.daemonUp) return;
  const wasConnected = STATE.status?.connected;
  connectionRevision++;
  pending = !id && STATE.status?.connected ? "Отключение…" : "Подключение…";
  renderHero();
  try {
    const api = window.pywebview.api;
    const res = await (id ? api.connect_node(id) : api.toggle_connect(null));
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
function switchPanel(tab) {
  closeGroupMenu();
  openTab = tab || "nodes";
  const list = openTab === "nodes";
  document.querySelector(".panel-top").hidden = list;
  $("panelTitle").textContent = {import:"Импорт серверов",split:"Split-TUN",auto:"Автовыбор",logs:"Журнал"}[openTab] || "";
  document.querySelectorAll(".tab").forEach(t => t.classList.toggle("active", t.id === "tab-" + openTab));
  document.querySelectorAll("[data-open]").forEach(b => b.setAttribute("aria-expanded", String(b.dataset.open === openTab)));
  if (openTab === "import") $("importText").focus();
  if (openTab === "logs") refreshLogs();
}

function renderHero() {
  const st = STATE.status || {};
  const online = STATE.daemonUp && st.connected;
  const empty = !STATE.nodes.length && !st.connected;
  $("hero").classList.toggle("connected", !!online);
  $("hero").classList.toggle("busy", !!pending);
  const btn = $("connectBtn");
  btn.disabled = !STATE.daemonUp || !!pending;
  const action = online ? "Отключить" : empty ? "Добавить сервер" : "Подключить";
  $("statusLabel").textContent = pending || (!STATE.daemonUp ? "Нет связи с ядром" : online ? "VPN подключён" : "VPN отключён");
  $("actionText").textContent = !STATE.daemonUp ? "Перезапустите start.bat" : pending ? "Пожалуйста, подождите" : action;
  btn.title = action;
  $("quick").disabled = !!pending || !STATE.daemonUp || empty || !!_probeTimer;
  $("mode").textContent = !empty && (st.is_admin ?? STATE.is_admin) ? "TUN" : "";
  $("liveState").classList.toggle("ready", !!(STATE.daemonUp && (st.is_admin ?? STATE.is_admin)));
  $("liveState").textContent = !STATE.daemonUp ? "Нет связи с ядром" : (st.is_admin ?? STATE.is_admin) ? "TUN доступен" : "Нет прав для TUN";
  const selected = STATE.nodes.find(n => n.id === st.node_id) || (!online && STATE.nodes[0]);
  const name = $("activeNodeName");
  name.textContent = empty ? "Добавить сервер" : selected?.name || st.node_name || "Выберите сервер";
  name.title = name.textContent;
  $("tip").textContent = pending || (online ? "Подключено  /  ПКМ • Действия" : "Enter • Подключить  /  ПКМ • Действия");
  $("activeEngineBadge").textContent = empty ? "Ссылка или подписка" : (online ? st.engine : selected?.engine) || st.engine || "";
  $("activeProtoBadge").textContent = empty ? "" : (selected?.protocol || st.node_protocol || "").toUpperCase();
  const probe = selected && selected.id !== st.node_id ? selected.probe : st.active_probe;
  const ms = probe?.http204_ms ?? selected?.probe?.http204_ms;
  $("currentPing").textContent = typeof ms === "number" ? ms + " мс" : "— мс";
  const perfParts = [];
  if (typeof probe?.speed_mbps === "number") perfParts.push(probe.speed_mbps + " Mbps");
  if (typeof probe?.jitter_ms === "number") perfParts.push("jitter " + probe.jitter_ms + " мс");
  if (typeof probe?.perf_score === "number" && probe.perf_score > 0) perfParts.push("score " + probe.perf_score);
  $("currentPing").title = perfParts.length ? "HTTP 204 · " + perfParts.join(" · ") : "HTTP 204";
  const bal = st.balancer || {};
  const balEl = $("balancerState");
  if (balEl) {
    const modeLabel = {fastest: "Быстрый", services: "Сервисы", rotate: "Ротация"}[bal.mode] || "Авто";
    if (!STATE.daemonUp || !bal.enabled) balEl.textContent = "";
    else if (bal.state === "checking") balEl.textContent = `Авто (${modeLabel}) · проверка…`;
    else if (bal.state === "switching") balEl.textContent = `Авто (${modeLabel}) · переключение…`;
    else balEl.textContent = bal.last_action ? `Авто · ${bal.last_action}` : `Авто (${modeLabel})`;
    balEl.title = bal.enabled ? `Фоновый балансер (${modeLabel}, perf=${bal.perf_check ? "ON" : "OFF"})` : "";
  }
  $("checkFiveBtn").disabled = !STATE.daemonUp || !st.node_id || !!_probeTimer || empty;
  $("daemonBadge").textContent = STATE.daemonUp ? "Ядро работает" : "Нет связи с ядром";
  $("probeBadge").textContent = STATE.probeUp ? "Служба замеров работает" : "Служба замеров не ответила вовремя";
  $("adminBadge").textContent = (st.is_admin ?? STATE.is_admin) ? "Есть права администратора" : "Для TUN нужны права администратора";
  renderServicesStrip(empty || !STATE.daemonUp ? [] : probe?.services || []);
  $("servicesStrip").title = online ? "Последняя проверка на выбранном сервере" : "Результаты последнего замера. VPN не подключён.";
}

function renderServicesStrip(services) {
  const names = {gpt: "ChatGPT", gemini: "Gemini", deepseek: "DeepSeek", youtube: "YouTube", steam: "Steam"};
  $("servicesStrip").innerHTML = Object.entries(names).map(([id,name]) => {
    const s = services.find(item => item.id === id);
    const value = !s ? "Нет замера" : !s.ok ? "Недоступен" : typeof s.ms === "number" ? s.ms + " мс" : "Доступен";
    return '<div class="service ' + (s ? s.ok ? 'ok' : 'bad' : '') + '" title="' + escapeHtml(s?.reason || value) +
      '"><b>' + name + '</b><span>' + value + '</span></div>';
  }).join("");
}

function renderNodes() {
  const wrap = document.getElementById("nodesList");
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
    wrap.innerHTML = `<div class="card"><span class="hint">${STATE.nodes.length ? "Совпадений нет. Измените запрос или очистите поиск." : "Список пуст. Добавьте сервер во вкладке «Импорт»."}</span></div>`;
    return;
  }

  // Group nodes cleanly like Happ
  const groups = new Map();
  for (const n of filtered) {
    const g = n.group || "Imported";
    if (!groups.has(g)) groups.set(g, []);
    groups.get(g).push(n);
  }

  const activeId = (STATE.status || {}).node_id;
  const connected = STATE.daemonUp && !!STATE.status?.connected;

  let html = "";
  for (const [gname, items] of groups.entries()) {
    const sorted = [...items];
    const mode = STATE.groupSort[gname] || STATE.globalSort || "none";
    if (mode === "asc" || mode === "desc") {
      sorted.sort((a, b) => {
        const am = typeof a.probe?.http204_ms === "number" ? a.probe.http204_ms : (mode === "asc" ? 999999 : -1);
        const bm = typeof b.probe?.http204_ms === "number" ? b.probe.http204_ms : (mode === "asc" ? 999999 : -1);
        return mode === "asc" ? am - bm : bm - am;
      });
    }
    const sortHint = mode === "asc" ? " · ↑ ms" : (mode === "desc" ? " · ↓ ms" : "");
    const isCollapsed = STATE.collapsedGroups.has(gname);
    const rowsHtml = sorted.map(n => {
      const p = n.probe || {};
      const ms = p.http204_ms;
      const isSelected = n.id === activeId;
      const dotCls = isSelected && connected ? "on" : (typeof ms === "number" ? "ok" : (p.checked_at ? "dead" : ""));
      const pingText = typeof ms === "number" ? `${ms} мс` : (p.checked_at ? "Сбой" : "—");
      const pingCls = typeof ms === "number" ? pingClass(ms) : (p.checked_at ? "ping-bad" : "ping-none");
      const bars = typeof ms === "number" ? Math.max(1, Math.min(9, Math.round(9 - ms/70))) : 0;
      const addr = escapeHtml(n.server) + ":" + escapeHtml(String(n.server_port || ""));
      return `
        <div class="happ-row ${isSelected ? "selected" : ""}" data-id="${escapeHtml(n.id)}">
          <div class="row-title"><span class="dot ${dotCls}">${isSelected ? "▶" : ""}</span><span class="row-name">${escapeHtml(n.name)}</span></div>
          <div class="row-addr" title="${addr}">${addr}</div>
          <span class="engine">${escapeHtml(n.engine)}</span>
          <span class="protocol">${escapeHtml(n.protocol)} <small>${escapeHtml(n.transport)}</small></span>
          <div class="row-ping ${pingCls}" title="HTTP 204"><span class="meter" style="--bars:${bars}"></span>${pingText}</div>
          <div class="row-actions">
            <button data-act="probe" data-id="${escapeHtml(n.id)}" title="Пинг и пять сервисов">↻</button>
            <button data-act="options" data-id="${escapeHtml(n.id)}" title="Действия с сервером">•••</button>
          </div>
        </div>
      `;
    }).join("");

    html += `
      <div class="happ-group ${isCollapsed ? "collapsed" : ""}" data-group="${escapeHtml(gname)}">
        <div class="group-header">
          <button class="toggle-group" aria-expanded="${!isCollapsed}">${isCollapsed ? "▸" : "▾"} ${escapeHtml(gname)}<span class="cnt">(${items.length})${sortHint}</span></button>
          <button class="more" title="Меню группы">•••</button>
        </div>
        <div class="group-rows">${rowsHtml}</div>
      </div>
    `;
  }

  const focusedId = document.activeElement?.closest?.(".happ-row")?.dataset?.id || null;
  wrap.innerHTML = html;
  if (focusedId) {
    wrap.querySelector(`.happ-row[data-id="${CSS.escape(focusedId)}"]`)?.focus({preventScroll: true});
  }

  wrap.querySelectorAll(".group-header").forEach(hdr => {
    hdr.onclick = ev => {
      if (ev.target.closest(".more")) {
        ev.stopPropagation();
        return openGroupMenu(ev.clientX,ev.clientY,hdr.parentElement.dataset.group);
      }

      const g = hdr.parentElement.dataset.group;
      if (STATE.collapsedGroups.has(g)) STATE.collapsedGroups.delete(g);
      else STATE.collapsedGroups.add(g);
      renderNodes();
    };
    hdr.addEventListener("contextmenu", (ev) => {
      ev.preventDefault();
      ev.stopPropagation();
      const g = hdr.parentElement.dataset.group;
      openGroupMenu(ev.clientX, ev.clientY, g);
    });
  });

  wrap.querySelectorAll(".happ-row").forEach(row => {
    row.tabIndex = 0;
    row.title = row.querySelector(".row-name").textContent + " · Подключиться";
    row.onkeydown = ev => { if (ev.target === row && ev.key === "Enter") row.click(); };
    row.oncontextmenu = ev => {
      ev.preventDefault();
      ev.stopPropagation();
      showNodeMenu(row.dataset.id, ev.clientX, ev.clientY);
    };
    row.addEventListener("click", async (ev) => {
      if (ev.target.closest("button")) return;
      const id = row.dataset.id;
      if (STATE.status?.connected && STATE.status.node_id === id) return switchPanel("");
      await changeConnection(id);
    });
  });

  wrap.querySelectorAll("button[data-act]").forEach(btn => {
    btn.addEventListener("click", async (ev) => {
      ev.stopPropagation();
      const id = btn.dataset.id;
      const act = btn.dataset.act;
      if (act === "probe") {
        btn.disabled = true;
        showProbeBar(`Проверяем пинг, скорость и сервисы…`);
        try {
          const res = await window.pywebview.api.probe_node(id);
          if (!res.ok) {
            sharedCue("Oh shit, I'm sorry!", "sorry");
            return toast(res.error || "Ошибка", true);
          }
          STATE.nodes = res.nodes;
          STATE.status = res.status;
          renderHero();
          renderNodes();
          toast(res.results?.[id]?.summary || "Готово");
        } catch {
          sharedCue("Oh shit, I'm sorry!", "sorry");
          toast("Ошибка проверки сервера", true);
        } finally {
          hideProbeBar();
          btn.disabled = false;
        }
      } else {
        const rect = btn.getBoundingClientRect();
        showNodeMenu(id, rect.left, rect.bottom);
      }
    });
  });
}

function showNodeMenu(id, x, y) {
  const node = STATE.nodes.find(n => n.id === id);
  if (!node) return;
  const engine = node.engine === "xray" ? "sing-box" : "xray";
  const menu = $("groupCtxMenu");
  menu.innerHTML = `
    <div class="ctx-title">${escapeHtml(node.name)}</div>
    <button class="ctx-item" id="changeEngine">Сменить ядро на ${engine}</button>
    <button class="ctx-item danger" id="removeNode">Удалить сервер</button>`;
  positionMenu(menu, x, y);
  $("changeEngine").onclick = async () => {
    closeGroupMenu();
    const res = await window.pywebview.api.set_node_engine(id, engine);
    if (!res.ok) return toast(res.error || "Не удалось сменить ядро", true);
    STATE.nodes = res.nodes;
    renderNodes();
    toast("Выбрано ядро " + engine);
  };
  $("removeNode").onclick = async () => {
    closeGroupMenu();
    if (!confirm("Удалить сервер «" + node.name + "»?")) return;
    const res = await window.pywebview.api.delete_node(id);
    if (!res.ok) return toast(res.error || "Не удалось удалить", true);
    STATE.nodes = res.nodes;
    renderNodes();
    toast("Сервер удалён");
  };
}

function renderSplitTun() {
  const st = STATE.split_tun || {};
  document.getElementById("stEnabled").checked = st.enabled !== false;
  document.getElementById("stMode").value = st.mode || "blacklist";
  document.getElementById("stGeosites").value = arrToLines(st.geosites);
  document.getElementById("stGeoips").value = arrToLines(st.geoips);
  document.getElementById("stDomains").value = arrToLines(st.domain_suffix);
  document.getElementById("stIps").value = arrToLines(st.ip_cidr);
  document.getElementById("stProcs").value = arrToLines(st.process_name);
  document.getElementById("stProcPaths").value = arrToLines(st.process_path);
  document.getElementById("stOverride").value = arrToLines(st.proxy_override_domains);

  const selected = new Set(st.countries || []);
  const wrap = document.getElementById("countryChips");
  wrap.innerHTML = (STATE.country_presets || []).map(c =>
    `<button class="chip ${selected.has(c.code) ? "active" : ""}" data-cc="${c.code}">${c.label}</button>`
  ).join("");
  wrap.querySelectorAll(".chip").forEach(btn => { btn.onclick = () => btn.classList.toggle("active"); });
}

function renderSubs() {
  const wrap = document.getElementById("subsList");
  if (!STATE.subs.length) {
    wrap.innerHTML = `<span class="hint">Пока нет подписок.</span>`;
    return;
  }
  wrap.innerHTML = STATE.subs.map(s =>
    `<div class="sub-item"><div><b>${escapeHtml(s.name)}</b><div class="hint">${escapeHtml(s.url)}</div></div><span>${s.count || 0} нод</span></div>`
  ).join("");
}

function renderAuto() {
  const a = (STATE.settings || {}).auto_switch || {};
  document.getElementById("asEnabled").checked = !!a.enabled;
  document.getElementById("asInterval").value = a.interval_sec || 45;
  document.getElementById("asMaxPing").value = a.max_avg_ping_ms || 450;
  document.getElementById("asMinSpeed").value = a.min_speed_mbps ?? 0.5;
  document.getElementById("asMaxJitter").value = a.max_jitter_ms || 250;
  document.getElementById("asPerfCheck").checked = a.perf_check !== false;
  document.getElementById("asFailCount").value = a.fail_threshold || 2;
  document.getElementById("asCooldown").value = a.cooldown_sec || 150;
  document.getElementById("asCrossEngine").checked = a.allow_cross_engine !== false;

  const req = new Set(a.require_services || []);
  const wrap = document.getElementById("reqSvcChips");
  wrap.innerHTML = ((STATE.settings || {}).services || []).map(s =>
    `<button class="chip ${req.has(s.id) ? "active" : ""}" data-sid="${s.id}">${s.name}</button>`
  ).join("");
  wrap.querySelectorAll(".chip").forEach(btn => btn.onclick = () => btn.classList.toggle("active"));

  document.getElementById("pathSb").textContent = STATE.settings.sing_box_path || "";
  document.getElementById("pathXr").textContent = STATE.settings.xray_path || "";
  document.getElementById("pathTun").textContent = STATE.settings.tun_interface || "";
}

function renderLogs(lines) {
  const box = document.getElementById("logsBox");
  box.textContent = (lines || []).join("\n") || "(пока пусто)";
  box.scrollTop = box.scrollHeight;
}

let connectionRevision = 0;
async function pollStatus() {
  if (pending) return;
  const revision = connectionRevision;
  try {
    const res = await window.pywebview.api.get_status();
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
      const boot = await window.pywebview.api.get_bootstrap();
      if (!boot.ok || revision !== connectionRevision) return;
      STATE = {...STATE, ...boot};
      renderNodes();
      renderSubs();
      if (!STATE.initialized) {
        renderAuto();
        renderSplitTun();
        STATE.initialized = true;
      }
    }
    STATE.daemonUp = true;
    STATE.probeUp = !!res.probe_service_up;
    const changed = STATE.status?.node_id !== res.status?.node_id || STATE.status?.connected !== res.status?.connected;
    const prevChecked = STATE.status?.active_probe?.checked_at;
    const newChecked = res.status?.active_probe?.checked_at;
    if (revision !== connectionRevision) return;
    STATE.status = res.status;
    renderHero();
    if (changed) renderNodes();
    if (newChecked && newChecked !== prevChecked) {
      // Refresh node row pings when auto-probe completes
      const nr = await window.pywebview.api.get_nodes();
      if (nr.ok && revision === connectionRevision) {
        STATE.nodes = nr.nodes;
        renderNodes();
      }
    }
  } catch (e) {
    STATE.daemonUp = false;
    renderHero();
  }
}

async function refreshLogs() {
  const lines = await window.pywebview.api.get_logs();
  renderLogs(lines);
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

  menu.innerHTML = `
    <div class="ctx-title">${escapeHtml(groupName)} (${groupNodes.length})</div>
    <button class="ctx-item" data-gact="ping">Замерить пинг группы</button>
    <button class="ctx-item" data-gact="fastest">Подключить самый быстрый</button>
    <button class="ctx-item" data-gact="sort">${sortLabel}</button>
    <button class="ctx-item" data-gact="toggle">${isCollapsed ? "▸ Развернуть группу" : "▾ Свернуть группу"}</button>
    ${hasSub ? `<button class="ctx-item" data-gact="refresh">↻ Обновить подписку</button>` : ""}
    <div class="ctx-sep"></div>
    <button class="ctx-item" data-gact="rename">Переименовать группу</button>
    <button class="ctx-item danger" data-gact="delete">Удалить группу</button>
  `;

  positionMenu(menu, x, y);
  menu.querySelectorAll(".ctx-item").forEach(btn => {
    btn.onclick = async (ev) => {
      ev.stopPropagation();
      const act = btn.dataset.gact;
      closeGroupMenu();

      if (act === "ping") {
        showProbeBar(`HTTP 204 по группе «${groupName}» (${ids.length} нод)…`);
        try {
          const res = await window.pywebview.api.probe_group(ids, false);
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
        const alive = groupNodes
          .filter(n => typeof n.probe?.http204_ms === "number")
          .sort((a, b) => a.probe.http204_ms - b.probe.http204_ms);
        if (!alive.length) {
          toast("Нет замеров HTTP 204 — сначала пропингуй группу!", true);
          return;
        }
        const best = alive[0];
        await changeConnection(best.id);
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
        toast(`Обновляю подписку «${groupName}»…`);
        const res = await window.pywebview.api.refresh_group(groupName);
        if (!res.ok) return toast(res.error || "Ошибка обновления", true);
        STATE.nodes = res.nodes;
        STATE.subs = res.subs;
        renderNodes();
        renderSubs();
        toast(`Обновлено (+${res.added} нод) ♂`);
      } else if (act === "rename") {
        openRenameModal(groupName);
      } else if (act === "delete") {
        if (!confirm(`Удалить группу «${groupName}» и все ${groupNodes.length} сервер(ов) в ней?`)) return;
        const res = await window.pywebview.api.delete_group(groupName);
        if (!res.ok) return toast(res.error || "Ошибка удаления", true);
        STATE.nodes = res.nodes;
        STATE.subs = res.subs;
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
    b.onclick = () => window.pywebview.api.window_action(b.dataset.win);
  });
  document.querySelectorAll(".pywebview-drag-region").forEach(el => {
    el.ondblclick = () => window.pywebview.api.window_action("zoom");
  });
  $("resize").onmousedown = e => {
    if (e.button === 0) window.pywebview.api.window_action("resize");
  };
  await initArcade();
  switchPanel("nodes");
  document.querySelectorAll("[data-open]").forEach(button => {
    button.onclick = () => switchPanel(button.dataset.open);
  });
  $("home").onclick = $("close").onclick = () => switchPanel("nodes");
  $("quick").onclick = connectByProfile;
  document.addEventListener("keydown", e => {
    if (!$("renameModal").classList.contains("hidden")) return;
    if (e.key === "F2" || e.key === "F3") {
      e.preventDefault();
      if (!e.repeat) $(e.key === "F2" ? "fighter" : "sound").click();
      return;
    }
    if (e.ctrlKey && ["KeyF","KeyI"].includes(e.code)) {
      e.preventDefault();
      switchPanel(e.code === "KeyF" ? "nodes" : "import");
      if (e.code === "KeyF") $("searchInput").focus();
    }
  });

  document.getElementById("searchInput").oninput = (e) => {
    STATE.search = e.target.value;
    if (STATE.search) STATE.collapsedGroups.clear();
    renderNodes();
  };

  document.getElementById("sortPingBtn").onclick = (e) => {
    STATE.globalSort = STATE.globalSort === "none" ? "asc" : (STATE.globalSort === "asc" ? "desc" : "none");
    STATE.groupSort = {};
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

  document.getElementById("connectBtn").onclick = () => {
    if (!STATE.nodes.length && !STATE.status?.connected) return switchPanel("import");
    return changeConnection();
  };

  document.getElementById("probeAllBtn").onclick = async (e) => {
    const btn = e.currentTarget;
    btn.disabled = true;
    showProbeBar(`HTTP 204 по всем ${STATE.nodes.length} нодам (без двойного VPN)…`);
    try {
      const res = await window.pywebview.api.probe_all(false, false);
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
      const res = await window.pywebview.api.probe_node(id);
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

  document.getElementById("doImportBtn").onclick = async () => {
    const txt = document.getElementById("importText").value;
    const grp = document.getElementById("importGroup").value;
    const res = await window.pywebview.api.import_input(txt, grp);
    if (!res.ok) return toast(res.error, true);
    STATE.nodes = res.nodes;
    STATE.subs = res.subs;
    document.getElementById("importText").value = "";
    renderNodes();
    renderSubs();
    if (res.added) {
      sharedCue("Welcome to the club, buddy!", "import");
      $("searchInput").value = STATE.search = "";
      STATE.collapsedGroups.clear();
      renderNodes();
      switchPanel("nodes");
    }
    toast(`Добавлено ${res.added} из ${res.total_parsed} (${res.group}) ♂`);
  };

  document.getElementById("refreshSubsBtn").onclick = async () => {
    const res = await window.pywebview.api.refresh_subs();
    if (!res.ok) return toast(res.error, true);
    STATE.nodes = res.nodes;
    STATE.subs = res.subs;
    renderNodes();
    renderSubs();
    toast(`Подписки обновлены (+${res.added})`);
  };

  document.getElementById("pickExeBtn").onclick = async () => {
    const res = await window.pywebview.api.pick_exe_file();
    if (res.ok && res.path) {
      const box = document.getElementById("stProcPaths");
      box.value = (box.value.trim() ? box.value.trim() + "\n" : "") + res.path;
      const pbox = document.getElementById("stProcs");
      if (res.name && !pbox.value.includes(res.name)) {
        pbox.value = (pbox.value.trim() ? pbox.value.trim() + "\n" : "") + res.name;
      }
    }
  };

  document.getElementById("saveSplitBtn").onclick = async () => {
    const countries = [...document.querySelectorAll("#countryChips .chip.active")].map(c => c.dataset.cc);
    const payload = {
      enabled: document.getElementById("stEnabled").checked,
      mode: document.getElementById("stMode").value,
      countries,
      geosites: linesToArr(document.getElementById("stGeosites").value),
      geoips: linesToArr(document.getElementById("stGeoips").value),
      domain_suffix: linesToArr(document.getElementById("stDomains").value),
      ip_cidr: linesToArr(document.getElementById("stIps").value),
      process_name: linesToArr(document.getElementById("stProcs").value),
      process_path: linesToArr(document.getElementById("stProcPaths").value),
      process_path_regex: STATE.split_tun.process_path_regex || [],
      proxy_override_domains: linesToArr(document.getElementById("stOverride").value),
    };
    const res = await window.pywebview.api.save_split_tun(payload);
    if (!res.ok) return toast(res.error || "Не удалось сохранить правила", true);
    if (res.ok) {
      STATE.split_tun = res.split_tun;
      toast(res.reloaded ? "Split-TUN сохранён и применён ♂" : "Split-TUN сохранён");
    }
  };

  document.getElementById("saveAutoBtn").onclick = async () => {
    const req = [...document.querySelectorAll("#reqSvcChips .chip.active")].map(c => c.dataset.sid);
    const res = await window.pywebview.api.save_settings({
      auto_switch: {
        enabled: document.getElementById("asEnabled").checked,
        mode: BALANCER_MODES[linked ? fighter : 0],
        perf_check: document.getElementById("asPerfCheck").checked,
        min_speed_mbps: Math.max(0, Number(document.getElementById("asMinSpeed").value) || 0),
        max_jitter_ms: Number(document.getElementById("asMaxJitter").value) || 250,
        interval_sec: Number(document.getElementById("asInterval").value) || 45,
        max_avg_ping_ms: Number(document.getElementById("asMaxPing").value) || 450,
        fail_threshold: Number(document.getElementById("asFailCount").value) || 2,
        cooldown_sec: Number(document.getElementById("asCooldown").value) || 150,
        allow_cross_engine: document.getElementById("asCrossEngine").checked,
        require_services: req,
      },
    });
    if (!res.ok) return toast(res.error || "Не удалось сохранить настройки", true);
    STATE.settings = res.settings;
    toast("Фоновый балансер сохранён ♂");
  };

  document.getElementById("runBalancerBtn").onclick = async () => {
    const res = await window.pywebview.api.run_balancer(true);
    if (!res.ok) return toast(res.error || "Не удалось запустить балансер", true);
    toast("Балансер запущен в фоне — можно спокойно сворачивать");
  };

  document.getElementById("refreshLogsBtn").onclick = refreshLogs;

  document.addEventListener("click", (e) => {
    if (!e.target.closest("#groupCtxMenu")) closeGroupMenu();
  });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") {
      if (!$("renameModal").classList.contains("hidden")) closeRenameModal();
      else if (!$("groupCtxMenu").classList.contains("hidden")) closeGroupMenu();
      else if (openTab !== "nodes") switchPanel("nodes");
      else if (STATE.search) {
        $("searchInput").value = STATE.search = "";
        renderNodes();
      }
    }
  });
  document.getElementById("renameCancelBtn").onclick = closeRenameModal;
  document.getElementById("renameModal").onclick = (e) => {
    if (e.target.id === "renameModal") closeRenameModal();
  };
  document.getElementById("renameSaveBtn").onclick = async () => {
    const newName = document.getElementById("renameInput").value.trim();
    if (!newName || !_renameTarget || newName === _renameTarget) {
      closeRenameModal();
      return;
    }
    const oldName = _renameTarget;
    closeRenameModal();
    const res = await window.pywebview.api.rename_group(oldName, newName);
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
  };
  document.getElementById("renameInput").addEventListener("keydown", (e) => {
    if (e.key === "Enter") document.getElementById("renameSaveBtn").click();
  });

  const boot = await window.pywebview.api.get_bootstrap();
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
  }

  setInterval(pollStatus, 3000);
}

window.addEventListener("pywebviewready", init);
