import { confirmCatalogChange, renderNodes, renderSubs, subscriptionDiff } from "./catalog.js";
import { $, element, sessionSnapshot, toast, withBusy } from "./controls.js";
import { sharedCue } from "./fighters.js";
import { switchPanel } from "./navigation.js";
import { mergeImportedRules } from "./routing.js";
import { STATE, host, invalidateConnection } from "./state.js";

/**
 * @param {string} [group] Omit to refresh all subscriptions.
 */
async function refreshSubscriptions(group) {
  const expected = await confirmCatalogChange("Обновить подписки");
  if (!expected) return;
  const res = group ? await host.refresh_group(group, expected) : await host.refresh_subs(expected);
  if (res.nodes && res.subs) {
    invalidateConnection();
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

function bindImports() {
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
}

function bindMigration() {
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
}

export { bindImports, bindMigration, refreshSubscriptions };
