import { $, sameSession, sessionSnapshot, toast } from "./controls.js";
import { STATE, host } from "./state.js";

let canDownload = false;
let latestVersion = "";
let checkingUpdate = false;
let updating = false;
let lastUpdateUrl = "";
let updateChecked = false;

function readyUpdate(guard) {
  if (!guard?.ready_version || (latestVersion && latestVersion !== guard.ready_version)) return "";
  return guard.ready_version;
}

function renderGuardian() {
  const guard = STATE.daemonUp && STATE.guardian;
  const game = guard?.game;
  const reason = guard?.reason;
  const bal = STATE.status?.balancer || {};
  const held = !!bal.game_hold;
  const gameLabel = game ? game.split(" (")[0] : "";
  const protection = held ? "Смена на паузе" : "Установка на паузе";
  const indicator = $("guardianStatus");
  if (indicator) {
    indicator.classList.toggle("hidden", !game && !reason);
    indicator.classList.toggle("warning", !!reason && !held);
    indicator.textContent = game ? gameLabel + " · " + protection : reason || "";
    indicator.title = game || reason || "";
  }
  const gameBtn = $("watchGame"), readyBtn = $("watchUpdate");
  if (gameBtn) {
    gameBtn.classList.toggle("hidden", !game);
    gameBtn.textContent = game ? "Игра · " + gameLabel : "";
    gameBtn.title = game ? game + " · " + protection + " · Настройки балансера" : "";
  }
  const ready = readyUpdate(guard);
  if (readyBtn) {
    readyBtn.classList.toggle("hidden", !ready || !!STATE.status?.dev_mode);
    readyBtn.textContent = ready ? ready + (reason ? " · отложено" : " · готово") : "";
  }
  const pkg = $("packageStatus");
  if (STATE.status?.dev_mode) return;
  if (pkg) {
    pkg.classList.toggle("hidden", !ready && !(canDownload && reason));
    pkg.classList.toggle("held", !!reason);
    pkg.textContent = ready ? "ZIP " + ready + " · SHA-256 проверен · " +
      (reason ? reason + ". Установку нужно запустить вручную." : "Готов к установке. При перезапуске VPN отключится.") : reason || "";
  }
  const btn = $("downloadUpdateBtn");
  if (!btn || updating) return;
  $("downloadOnlyBtn")?.classList.toggle("hidden", !canDownload || !!ready || !STATE.daemonUp);
  $("updateHint")?.classList.toggle("hidden", !canDownload || !!ready || !STATE.daemonUp);
  btn.classList.toggle("hidden", !STATE.daemonUp || !!reason || (!ready && !canDownload));
  btn.textContent = ready ? "Установить и перезапустить" : "Обновить и перезапустить";
  if (ready && !checkingUpdate) {
    $("updateProgress")?.classList.toggle("hidden", true);
    if ($("updateStatus")) $("updateStatus").textContent = "Скачана версия " + ready;
  }
}

/**
 * @param {boolean} [silent] Skip foreground feedback on startup.
 */
async function checkUpdate(silent = false) {
  if (STATE.status?.dev_mode || updating || checkingUpdate) return;
  checkingUpdate = true;
  const btn = $("checkUpdateBtn");
  const badge = $("updateBadge");
  const statusEl = $("updateStatus");
  const copyBtn = $("copyUpdateUrlBtn");
  const curLabel = STATE.version ? "v" + STATE.version : "v—";
  for (const id of ["downloadOnlyBtn", "downloadUpdateBtn"]) if ($(id)) $(id).disabled = true;
  if (btn) btn.disabled = true;
  if (badge) {
    badge.disabled = true;
    badge.textContent = curLabel + " …";
    badge.title = "Проверяю обновления на GitHub…";
  }
  if (!silent && statusEl) statusEl.textContent = "Проверяю GitHub Releases…";
  try {
    const res = await host.check_update(!silent);
    updateChecked = true;
    if (!res?.ok) {
      if (badge) {
        badge.classList.remove("available");
        badge.textContent = curLabel;
        badge.title = res?.error || "Не удалось проверить обновления · Нажмите, чтобы повторить";
      }
      if (!silent) {
        if (statusEl) statusEl.textContent = res?.error || "Ошибка проверки";
        toast(res?.error || "Не удалось проверить обновления", true);
      }
      return;
    }
    if (res.current) {
      STATE.version = res.current;
      if ($("appVersion")) $("appVersion").textContent = res.current;
    }
    if (res.available) {
      latestVersion = res.latest;
      canDownload = !!(res.asset_url && res.sha256_url);
      lastUpdateUrl = res.url || "";
      if (badge) {
        badge.classList.add("available");
        badge.textContent = `↑ v${res.latest}`;
        badge.title = `Доступно обновление ${res.latest} · Нажмите, чтобы открыть обновление`;
      }
      STATE.guardian = res.guardian || {reason: res.download_only ? "Установка временно отложена" : ""};
      if (statusEl) statusEl.textContent = "Доступна " + res.latest +
        (canDownload ? " · SHA-256 проверяется автоматически" : " · архив ещё не опубликован");
      if (copyBtn) copyBtn.classList.toggle("hidden", !lastUpdateUrl);
      toast(`Доступно обновление Ga4iVPN ${res.latest}`);
    } else {
      lastUpdateUrl = "";
      latestVersion = res.current;
      canDownload = false;
      if (badge) {
        badge.classList.remove("available");
        badge.textContent = `v${res.current}`;
        badge.title = (res.message || `Актуальная версия ${res.current}`) + " · Нажмите для проверки";
      }
      if (copyBtn) copyBtn.classList.add("hidden");
      if ($("downloadUpdateBtn")) $("downloadUpdateBtn").classList.add("hidden");
      if (statusEl) statusEl.textContent = res.message || `Актуальная (${res.current})`;
      if (!silent) toast(`Установлена актуальная версия ${res.current}`);
    }
  } catch {
    if (badge) {
      badge.classList.remove("available");
      badge.textContent = curLabel;
      badge.title = "Ошибка связи с ядром · Нажмите, чтобы повторить";
    }
    if (!silent) {
      if (statusEl) statusEl.textContent = "Ошибка связи с ядром";
      toast("Не удалось проверить обновления", true);
    }
  } finally {
    checkingUpdate = false;
    for (const id of ["downloadOnlyBtn", "downloadUpdateBtn"]) if ($(id)) $(id).disabled = false;
    if (btn) btn.disabled = false;
    if (badge) badge.disabled = false;
    renderGuardian();
  }
}

async function runUpdate(deferInstall) {
  if (updating || checkingUpdate || !STATE.daemonUp || STATE.status?.dev_mode) return;
  const ready = readyUpdate(STATE.guardian);
  const target = ready || latestVersion;
  if (!target || (!ready && !canDownload)) return;
  if (!deferInstall && STATE.guardian?.reason) return toast(STATE.guardian.reason);
  const expected = sessionSnapshot(STATE.status);
  const controls = ["checkUpdateBtn", "downloadOnlyBtn", "downloadUpdateBtn", "updateBadge"].map($).filter(Boolean);
  const bar = $("updateProgress");
  const status = $("updateStatus");
  function show(label, pct) {
    bar.classList.remove("hidden");
    bar.setAttribute("aria-valuenow", String(pct));
    $("updateProgressText").textContent = label;
    $("updateProgressPct").textContent = pct + "%";
    $("updateProgressBar").style.width = pct + "%";
  }
  updating = true;
  for (const btn of controls) btn.disabled = true;
  try {
    status.textContent = "Версия " + target;
    if (!ready) {
      show("Подготовка…", 0);
      const start = await host.download_update(target);
      if (!start?.ok) throw new Error(start?.error || "Не удалось начать загрузку");
      let missing = 0;
      const mb = bytes => (bytes / 1048576).toFixed(1);
      while (true) {
        await new Promise(resolve => setTimeout(resolve, 300));
        const p = (await host.get_update_progress())?.progress;
        if (!p?.state || p.state === "idle") {
          if (++missing < 5) continue;
          throw new Error("Нет данных о загрузке. Проверьте связь со службой.");
        }
        missing = 0;
        if (p.state === "checking") {
          show("Проверка релиза…", 0);
        } else if (p.state === "downloading") {
          const pct = p.total > 0 ? Math.min(99, Math.round(p.downloaded / p.total * 100)) : 0;
          show("Скачивание " + mb(p.downloaded) + (p.total ? " / " + mb(p.total) : "") + " МБ", pct);
        } else if (p.state === "verifying") {
          show("Проверка SHA-256…", 100);
        } else if (p.state === "ready") {
          if (p.version !== target) throw new Error("Версия изменилась. Проверьте обновления ещё раз.");
          STATE.guardian = {...STATE.guardian, ready_version: target};
          break;
        } else {
          throw new Error(p.error || "Загрузка прервана. Проверьте обновления ещё раз.");
        }
      }
    }
    // The intent belongs to this click, even when the game closes during download.
    if (deferInstall || STATE.guardian?.reason) {
      return toast("Пакет " + target + " проверен. Для установки потребуется отдельное нажатие.");
    }
    if (!sameSession(expected)) {
      return toast("Пакет готов. Подключение изменилось, подтвердите установку ещё раз.");
    }
    show("Распаковка и проверка установщика…", 100);
    const applied = await host.apply_update(target, expected);
    if (applied?.deferred) {
      STATE.guardian = {...STATE.guardian, ready_version: target, reason: applied.reason};
      return toast(applied.reason);
    }
    if (!applied?.ok) throw new Error(applied?.error || "Ошибка установки");
    toast("Устанавливаю обновление и перезапускаюсь…");
    setTimeout(() => host.quit_for_update?.(), 250);
  } catch (error) {
    STATE.guardian = {...STATE.guardian, ready_version: ""};
    status.textContent = error.message || "Ошибка обновления";
    toast(status.textContent, true);
  } finally {
    bar.classList.add("hidden");
    updating = false;
    for (const btn of controls) btn.disabled = false;
    renderGuardian();
  }
}

function bindDownloads() {
  $("downloadOnlyBtn").onclick = () => runUpdate(true);
  $("downloadUpdateBtn").onclick = () => runUpdate(false);
}

export { bindDownloads, checkUpdate, lastUpdateUrl, renderGuardian, updateChecked };
