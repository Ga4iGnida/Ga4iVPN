import { $ } from "./controls.js";
import { updateClocks } from "./fighters.js";
import { logsView, refreshConnections, refreshLogs } from "./journal.js";
import { renderRelayOptions } from "./routing.js";
import { openTab, setOpenTab } from "./state.js";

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

/**
 * @param {string} tab
 * @param {string} [page] Settings subsection to restore.
 */
function switchPanel(tab, page = settingsPage) {
  closeGroupMenu();
  setOpenTab(tab || "nodes");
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

function closeGroupMenu() {
  document.getElementById("groupCtxMenu").classList.add("hidden");
}

export { bindSettingsNav, closeGroupMenu, settingsPage, switchPanel };
