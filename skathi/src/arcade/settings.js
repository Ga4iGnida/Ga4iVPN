import { changeAutomation, numberInRange, renderAuto, tuningDirty, tuningSaving } from "./automation.js";
import { renderNodes } from "./catalog.js";
import { $, confirmAction, confirmGameChange, copyText, sessionSnapshot, toast, withBusy } from "./controls.js";
import {
  BALANCER_MODES,
  chooseFighter,
  linked,
  modeIndex,
  saveArcade,
  setSelectedMode,
  syncBalancerMode,
  updateProfile
} from "./fighters.js";
import { switchPanel } from "./navigation.js";
import { acceptConfigStatus, renderRoutingMode, renderSplitRules } from "./routing.js";
import { STATE, compactMode, host, invalidateConnection } from "./state.js";
import { renderHero } from "./status.js";
import { checkUpdate, lastUpdateUrl } from "./updates.js";

/**
 * @returns {void} Bind immediate toggles separately from explicit save actions.
 */
function bindPreferences() {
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
    setSelectedMode(mode);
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
      invalidateConnection();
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
}

function bindUpdates() {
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
}

export { bindPreferences, bindUpdates };
