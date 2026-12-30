import { bindBalance, renderAuto } from "./automation.js";
import { renderNodes, renderSubs } from "./catalog.js";
import { connectByProfile } from "./connection.js";
import { $, _confirmResolve, closeConfirmModal, toast } from "./controls.js";
import { autoSaving, bindFighterGuide, connectionCue, initArcade, updateClocks } from "./fighters.js";
import { bindJournal, connsPaused, logsView, refreshConnections, refreshLogs, renderLogs } from "./journal.js";
import { bindSettingsNav, closeGroupMenu, settingsPage, switchPanel } from "./navigation.js";
import { bindSplit, renderGeo, renderSplitTun } from "./routing.js";
import { bindNodeList, bindRename, bindServerActions, closeRenameModal } from "./servers.js";
import { bindPreferences, bindUpdates } from "./settings.js";
import { STATE, connectionRevision, host, mergeBootstrap, openTab, pending, setHost } from "./state.js";
import { renderHero } from "./status.js";
import { bindImports, bindMigration } from "./subscriptions.js";
import { bindDownloads, checkUpdate, updateChecked } from "./updates.js";

let _pollTick = 0;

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
      mergeBootstrap(boot);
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

  bindServerActions();
  bindImports();
  bindSplit();
  bindPreferences();
  bindDownloads();
  bindMigration();
  bindBalance();
  bindUpdates();
  bindJournal();
  bindRename();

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
      if (!$("introModal").classList.contains("hidden")) return;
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

  const boot = await host.get_bootstrap();
  if (!boot.ok) {
    STATE.daemonUp = false;
    renderHero();
    toast(boot.error || "daemon не запущен! Запусти start.bat", true);
  } else {
    mergeBootstrap({...boot, initialized: true, daemonUp: true, probeUp: !!boot.probe_service_up});
    renderHero();
    renderNodes();
    renderSplitTun();
    renderSubs();
    renderAuto();
    renderLogs(boot.logs);
    void checkUpdate(true);
  }

  // The saved balancer mode can override the portrait during bootstrap.
  bindFighterGuide();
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

/**
 * @param {import("./controller").HostClient} client
 */
async function mount(client) {
  setHost(client);
  return init();
}

export { confirmAction, sessionSnapshot } from "./controls.js";

export { mount, pollStatus };
