import { $, sessionSnapshot, toast } from "./controls.js";
import { activeMode, fighters, modeIndex, showAutomation, speak } from "./fighters.js";
import { STATE, host, invalidateConnection, pending, setPending } from "./state.js";
import { renderHero } from "./status.js";

/**
 * @param {string|null} [group] A group search always uses fastest mode.
 * @param {ReturnType<typeof sessionSnapshot>} [expected]
 */
async function connectByProfile(group = null, expected = sessionSnapshot(STATE.status)) {
  if (pending || !STATE.daemonUp) return;
  const mode = group === null ? activeMode() : "fastest";
  const modeIdx = modeIndex(mode);
  if (mode === "manual") {
    toast("Ручной режим: выберите сервер в списке");
    return;
  }
  setPending("Подключение…");
  if ($("hero")) renderHero();
  try {
    invalidateConnection();
    // Only the daemon sees the fresh probe results.
    const res = group === null ? await host.set_balancer_mode(mode, true, true, expected) : await host.search_group(group, expected);
    if (!res?.ok) return toast(res?.error || "Ошибка балансера", true);
    if (res.settings && STATE.settings) STATE.settings.auto_switch = res.settings;
    if (res.status) STATE.status = res.status;
    showAutomation(res.status?.balancer || res.settings);
    if (res.duplicate) return toast("Поиск уже идёт");
    toast(group === null ? "Балансер «" + fighters[modeIdx].label + "» запущен в фоне" : "Билли ищет сервер в группе");
    speak("probe");
  } catch {
    toast("Ошибка связи с ядром", true);
  } finally {
    setPending("");
    if ($("hero")) renderHero();
  }
}

export { connectByProfile };
