import {
  $,
  arrToLines,
  confirmAction,
  confirmGameChange,
  element,
  linesToArr,
  sameSession,
  sessionSnapshot,
  toast,
  withBusy
} from "./controls.js";
import {
  BALANCER_MODES,
  activeMode,
  autoSaving,
  chooseFighter,
  fighter,
  linked,
  modeChange,
  modeIndex,
  setAutoSaving,
  setSelectedMode,
  showAutomation,
  updateProfile
} from "./fighters.js";
import { STATE, host, invalidateConnection } from "./state.js";
import { renderBalancerHistory, renderHero } from "./status.js";

/**
 * @param {HTMLInputElement} input
 */
async function changeAutomation(input) {
  if (autoSaving || modeChange || !STATE.daemonUp) return;
  const want = input.checked;
  const prev = STATE.status?.balancer || STATE.settings.auto_switch;
  if (!prev || prev.mode === "manual") return showAutomation(prev);
  setAutoSaving(true);
  invalidateConnection();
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
    invalidateConnection();
    setAutoSaving(false);
    showAutomation(STATE.status?.balancer || prev);
    if ($("hero")) renderHero();
  }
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
    setSelectedMode(a.mode);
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

function bindBalance() {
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
    invalidateConnection();
    const res = await host.run_balancer(true, expected);
    if (!res.ok) return toast(res.error || "Не удалось запустить балансер", true);
    if (res.status) {
      invalidateConnection();
      STATE.status = res.status;
      renderHero();
    }
    toast(res.duplicate ? "Поиск уже идёт" : "Балансер запущен в фоне — можно спокойно сворачивать");
  });
}

export {
  bindBalance,
  changeAutomation,
  numberInRange,
  renderAuto,
  tuningDirty,
  tuningSaving
};
