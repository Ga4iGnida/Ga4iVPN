import { renderNodes, renderSubs } from "./catalog.js";
import { connectByProfile } from "./connection.js";
import {
  $,
  box,
  confirmAction,
  confirmGameChange,
  element,
  sameSession,
  sessionSnapshot,
  toast,
  withBusy
} from "./controls.js";
import { activeMode, connectionCue, modeChange, sharedCue, speak } from "./fighters.js";
import { closeGroupMenu, switchPanel } from "./navigation.js";
import { renderRoutingMode } from "./routing.js";
import {
  STATE,
  connectionRevision,
  host,
  invalidateConnection,
  openTab,
  pending,
  setPending
} from "./state.js";
import { _probeTimer, hideProbeBar, renderHero, showProbeBar } from "./status.js";
import { refreshSubscriptions } from "./subscriptions.js";

async function cancelConnecting(searchId = null) {
  if (pending === "Отмена…" || pending === "Отмена поиска…") return;
  const wasPending = pending;
  setPending("Отмена…");
  if ($("hero")) renderHero();
  let keepCancelling = false;
  try {
    const res = await host.cancel_search(searchId);
    if (res?.status) STATE.status = res.status;
    if (res?.ok && wasPending === "Подключение…") keepCancelling = true;
    else if (!res?.ok) toast(res?.error || "Подключение уже завершено", true);
  } catch {
    toast("Не удалось подтвердить отмену", true);
  } finally {
    if (!keepCancelling && pending === "Отмена…") setPending(wasPending);
    if ($("hero")) renderHero();
  }
}

async function cancelSearch(search) {
  if (search.stage === "connecting") return cancelConnecting(search.id);
  if (pending) return;
  if (!await confirmAction("Остановить текущий поиск серверов?", "Отменить поиск")) return;
  if (pending || STATE.status?.balancer?.search?.id !== search.id) return;
  setPending("Отмена поиска…");
  invalidateConnection();
  try {
    const res = await host.cancel_search(search.id);
    if (res.status) STATE.status = res.status;
    toast(res.ok ? "Поиск отменён" : res.error || "Поиск уже завершён", !res.ok);
  } catch {
    toast("Не удалось подтвердить отмену", true);
  } finally {
    setPending("");
    if ($("hero")) renderHero();
  }
}

async function toggleMainConnection() {
  if (STATE.status?.connecting) return cancelConnecting(null);
  const search = STATE.status?.balancer?.search;
  if (search && (search.stage === "connecting" || search.source !== "watchdog")) return cancelSearch(search);
  if (!STATE.nodes.length && !STATE.status?.connected) return switchPanel("import");
  if (modeChange) await modeChange;
  const auto = STATE.status?.balancer || STATE.settings?.auto_switch;
  if (!STATE.status?.connected && auto?.enabled && activeMode() !== "manual") return connectByProfile();
  return changeConnection();
}

async function changeConnection(id) {
  if (pending || !STATE.daemonUp) return;
  const wasConnected = STATE.status?.connected;
  const expected = sessionSnapshot(STATE.status);
  if (wasConnected && !await confirmGameChange(id ? "Сменить сервер" : "Отключить VPN")) return;
  if (pending || !STATE.daemonUp) return;
  invalidateConnection();
  setPending(!id && STATE.status?.connected ? "Отключение…" : "Подключение…");
  renderHero();
  try {
    const res = await (id ? host.connect_node(id, expected) : host.toggle_connect(null, expected));
    if (!res.ok) {
      if (res.cancelled) return toast(res.error || "Подключение отменено");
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
    invalidateConnection();
    setPending("");
    renderHero();
  }
}

/**
 * @param {HTMLButtonElement} button
 * @param {string} id
 */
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

function bindServerActions() {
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
}

function bindRename() {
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
}

export { bindNodeList, bindRename, bindServerActions, closeRenameModal };
