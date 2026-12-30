import { $, element, toast } from "./controls.js";
import { STATE, compactMode, host, setCompact } from "./state.js";

const voiceTimes = {
  billy: {select: 1040, connect: 1098, disconnect: 1650, probe: 1103},
  van: {select: 1740, connect: 3380, disconnect: 3240, probe: 534},
  ricardo: {select: 1091, connect: 1190, disconnect: 731, probe: 1486},
  bogdan: {select: 1260, connect: 1410, disconnect: 355, probe: 800}
};
const sharedVoiceTimes = {wrong_door: 4122, five: 1036, import: 1685, shift: 1043, sorry: 1331};
/** @type {import("./controller").BalanceMode[]} */
const BALANCER_MODES = ["fastest", "services", "rotate", "manual"];
// Local arcade dialogue. Every line matches its original voice clip word-for-word.
const fighters = [
  {name:"BILLY", select:"My fellow brothers!", connect:"I'm very glad I came!",
   disconnect:"Thank you!", probe:"Boy next door.",
   label:"Самый быстрый", hint:"Минимальный пинг (смена при выигрыше >15% и ≥20 мс)"},
  {name:"VAN", select:"Fucking slaves!", connect:"Their deep dark fantasies.",
   disconnect:"Fisting is 300 bucks.", probe:"WOO!",
   label:"По сервисам", hint:"Проверяет нужные сервисы и выбирает лучший сервер по оценке качества."},
  {name:"RICARDO", select:"Aye papi!", connect:"Ass we can!",
   disconnect:"Take it, boy!", probe:"Mmm!",
   label:"По кругу", hint:"Ротация топ-3 здоровых серверов в порядке списка"},
  {name:"ДЯДЯ БОГДАН", voice:"bogdan", select:"Attention!", connect:"Yeah, that fits.",
   disconnect:"Okay.", probe:"Hmm?",
   label:"Вручную", hint:"Без балансера и автопереключения — выбираешь сервер сам"}
];

let fighter = 0, soundOn = true, linked = true, volume = 100, lastVolume = 100, introSeen = false;
let selectedMode = "fastest";
let fullLine = "", voiceCue = "", typeTimer, talkTimer;
let preferenceQueue = Promise.resolve();
let voiceRevision = 0;

const reduced = typeof matchMedia === "function" ? matchMedia("(prefers-reduced-motion: reduce)") : { matches: false };

function activeMode() {
  return linked ? BALANCER_MODES[fighter] : (selectedMode || BALANCER_MODES[0]);
}

/** @param {import("./controller").BalanceMode} mode */
function modeIndex(mode) {
  const idx = BALANCER_MODES.indexOf(mode);
  return idx >= 0 ? idx : 0;
}

function saveArcade() {
  const prefs = [fighter, soundOn, linked, compactMode, volume, introSeen];
  preferenceQueue = preferenceQueue.then(async () => {
    if (!await host.arcade_save(...prefs)) throw new Error("arcade_save");
  }).catch(() => toast("Не удалось сохранить настройки бойца", true));
  return preferenceQueue;
}
async function playCue(actor, cue) {
  // The audio host cancels pending decodes as soon as it gets a newer cue or stop.
  const current = ++voiceRevision;
  try {
    if (await host.arcade_voice(actor, cue)) return;
  } catch {}
  if (current === voiceRevision && cue !== "stop") {
    $("dialogue")?.classList.remove("speaking");
    toast("Не удалось воспроизвести реплику", true);
  }
}
function applyCompact() {
  $("hero")?.classList.toggle("compact", compactMode);
  const el = $("compactMode");
  if (el) el.checked = compactMode;
  const home = $("home");
  if (home) home.textContent = compactMode ? "GA4iVPN" : "♂ GA4iVPN";
  if (compactMode) stopSpeech();
}

let autoSaving = false;
let clockSample = null;
let clockStart = 0;

function clockText(seconds, elapsed) {
  if (!Number.isFinite(seconds)) return "—";
  const left = Math.ceil(seconds - elapsed);
  if (left <= 0) return "скоро";
  return String(Math.floor(left / 60)).padStart(2, "0") + ":" + String(left % 60).padStart(2, "0");
}

function updateClocks(now = Date.now()) {
  const bal = STATE.status?.balancer;
  if (bal !== clockSample) {
    clockSample = bal;
    clockStart = now;
  }
  const elapsed = Math.max(0, now - clockStart) / 1000;
  const active = STATE.daemonUp && STATE.status?.connected && bal?.enabled && bal.mode !== "manual";
  const checking = ["checking", "switching"].includes(bal?.state);
  const check = $("checkClock"), compare = $("compareClock");
  if (check) check.textContent = !active ? "—" : checking ? "идёт" : clockText(bal.check_in_sec, elapsed);
  if (compare) compare.textContent = !active ? "—" : bal.game_hold ? "пауза" :
    bal.mode !== "fastest" ? "—" : checking ? "…" : clockText(bal.compare_in_sec, elapsed);
  if (!$("watchTime")) return;
  const profile = $("watchProfile");
  const enabled = bal?.enabled && bal.mode !== "manual";
  const name = compactMode ? fighters[modeIndex(bal?.mode)].label : fighters[modeIndex(bal?.mode)].name;
  profile.textContent = !STATE.daemonUp ? "Нет связи" : enabled ? name + " · авто" : "Авто выкл";
  profile.classList.toggle("off", !enabled || !STATE.daemonUp);
  const failure = !STATE.status?.connected && bal?.state === "degraded" && bal.last_action;
  $("watchTime").title = failure || "";
  $("watchTime").textContent = !STATE.daemonUp ? "" : bal?.search ? searchProgress(bal.search) :
    failure ? failure.replace(/^#\d+ · /, "") :
    !enabled ? "Настроить автовыбор" : !active ? "Ожидает подключения" :
    checking ? "Проверка соединения…" : "Проверка " + check.textContent +
    (bal.game_hold ? "  ·  Смена на паузе" : bal.mode === "fastest" ? "  ·  Поиск " + compare.textContent : "");
}

/** @param {import("./controller").Balancer} auto */
function showAutomation(auto) {
  if (!auto) return;
  const manual = auto.mode === "manual";
  const on = !!auto.enabled && !manual;
  const box = $("asEnabled");
  if (box) {
    if (!autoSaving) box.checked = on;
    box.disabled = autoSaving || manual || !STATE.daemonUp || !!modeChange;
  }
  const toggle = $("autoSwitch");
  if ($("runBalancerBtn")) {
    const connected = !!STATE.status?.connected;
    $("runBalancerBtn").textContent = connected ? "Проверить сейчас" : "Автоподбор";
    $("runBalancerBtn").title = connected ? "Проверить серверы и при необходимости переключиться" :
      "Найти сервер и подключиться к нему";
  }
  toggle?.classList?.toggle("on", on && !autoSaving);
  toggle?.classList?.toggle("busy", autoSaving);
  if ($("autoCaption")) $("autoCaption").textContent = autoSaving ? "…" : on ? "Вкл" : "Выкл";
  const notice = $("autoNotice");
  const failed = auto.state === "degraded";
  if (notice) {
    notice.classList?.toggle("error", !!failed || !STATE.daemonUp);
    notice.textContent = !STATE.daemonUp ? "Нет связи со службой" : autoSaving ? "Сохраняю…" :
      auto.search ? searchProgress(auto.search) : manual ? "Выберите автоматический режим" : !on ? "Автоподбор выключен" :
      auto.game_hold ? "Игра · смена на паузе" : auto.state === "switching" ? "Смена сервера" :
      auto.state === "checking" ? "Проверка серверов…" : failed ? "Сбой · см. решения" :
      STATE.status?.connected ? "Работает" : "Ожидает подключения";
  }
  $("balancerState")?.classList?.toggle("off", !on);
  $("balancerState")?.classList?.toggle("hold", !!auto.game_hold);
  $("balancerState")?.classList?.toggle("error", on && failed);
  $("balanceDeck")?.classList?.toggle("inactive", !on);
  if ($("autoProfile")) {
    const profile = fighters[modeIndex(auto.mode)];
    $("autoProfile").textContent = (linked ? profile.name + " · " : "") + profile.label;
  }
  updateClocks();
}

function searchProgress(search) {
  if (!search) return "";
  const name = search.mode === "fastest" ? "Билли" : search.mode === "services" ? "Ван" : "Рикардо";
  if (search.stage === "connecting") {
    const attempt = search.attempts > 1 ? ` · попытка ${search.attempt}/${search.attempts}` : "";
    return "Подключение · " + search.target + attempt;
  }
  if (search.stage === "final") return name + " · финальная проверка · " + search.count + " из " + search.total;
  return name + (search.total ? " · отбор из " + search.total : " · поиск серверов…");
}

let modeChange = null;
function syncBalancerMode(trigger = false) {
  if (!STATE.daemonUp) return;
  const mode = activeMode();
  // Serialize rapid F2 presses so an older request cannot override the last choice.
  const send = () => host.set_balancer_mode(mode, undefined, trigger);
  const request = (modeChange ? modeChange.then(send) : send())
    .then(res => {
      if (!res?.ok) return toast(res?.error || "Не удалось сменить режим", true);
      if (res.status) STATE.status = res.status;
      if (res.settings) {
        STATE.settings.auto_switch = res.settings;
        selectedMode = mode;
        showAutomation(res.status?.balancer || res.settings);
      }
    })
    .catch(() => toast("Нет связи с ядром", true))
    .finally(() => {
      if (modeChange === request) {
        modeChange = null;
        showAutomation(STATE.status?.balancer || STATE.settings?.auto_switch);
      }
    });
  modeChange = request;
  if ($("asEnabled")) $("asEnabled").disabled = true;
  return request;
}

/** @param {import("./controller").BalanceMode} mode */
function setSelectedMode(mode) { selectedMode = mode; }
/** @param {boolean} value */
function setAutoSaving(value) { autoSaving = value; }
function stopSpeech() {
  clearTimeout(talkTimer);
  $("dialogue").classList.remove("speaking");
  void playCue("", "stop");
}
function finishLine() {
  clearTimeout(typeTimer);
  typeTimer = null;
  $("quote").textContent = fullLine;
  $("dialogue").classList.remove("typing");
}
function line(text, cue = "") {
  const box = $("dialogue");
  if (box.classList.contains("speaking")) stopSpeech();
  clearTimeout(typeTimer);
  fullLine = text;
  voiceCue = cue;
  box.setAttribute("aria-label", text);
  box.title = text + (cue ? " · Повторить" : "");
  const actor = fighters[fighter].voice || fighters[fighter].name.toLowerCase();
  const dur = cue ? (sharedVoiceTimes[cue] || voiceTimes[actor]?.[cue] || 0) : 0;
  if (cue && soundOn && !compactMode && dur) {
    void playCue(actor, cue);
    box.classList.add("speaking");
    talkTimer = setTimeout(() => box.classList.remove("speaking"), dur);
  }
  if (reduced.matches) return finishLine();
  box.classList.add("typing");
  const chars = Array.from(text);
  let length = 0;
  const speed = cue ? Math.min(53, 1450 / chars.length) : 26;
  function tick() {
    if (++length >= chars.length) return finishLine();
    $("quote").textContent = chars.slice(0, length).join("");
    typeTimer = setTimeout(tick, /[.,!?]/.test(chars[length-1]) ? 115 : speed);
  }
  tick();
}
function speak(cue) {
  line(fighters[fighter][cue], cue);
}
function sharedCue(text, cue) {
  line(text, cue);
}
function connectionCue(previous, status) {
  if (status?.connected && previous) sharedCue("Thank you, sir!", "shift");
  else if (typeof status?.connected === "boolean" && previous !== status.connected)
    speak(status.connected ? "connect" : "disconnect");
}
function updateProfile() {
  const mode = activeMode();
  const idx = modeIndex(mode);
  const info = fighters[idx];
  if ($("profile")) $("profile").textContent = info.label;
  if ($("quick")) $("quick").title = info.hint;
  if ($("linkProfile")) $("linkProfile").checked = linked;
  if ($("asMode")) $("asMode").value = mode;
}
/**
 * @param {number} next Zero-based fighter index, wrapping on F2.
 * @param {boolean} [announce] Also save and sync a user-initiated choice.
 */
function chooseFighter(next, announce = true) {
  fighter = next % fighters.length;
  const actor = fighters[fighter];
  const pct = fighters.length > 1 ? (fighter * 100) / (fighters.length - 1) : 0;
  $("portrait").style.backgroundPosition = pct + "% center";
  $("fighterName").classList.toggle("long-name", actor.name.length > 8);
  $("fighterName").textContent = "◀ " + actor.name + " ▶";
  const tip = `${actor.name} · ${actor.label}: ${actor.hint} · F2`;
  if ($("fighter")) $("fighter").title = tip;
  if ($("selectFighter")) $("selectFighter").title = tip;
  updateProfile();
  if (announce) {
    speak("select");
    toast(`${actor.name} · ${actor.label}: ${actor.hint}`);
    saveArcade();
    if (linked) syncBalancerMode(false);
  } else line(actor.select, "");
}
function showSound() {
  const active = soundOn && volume > 0;
  $("sound").setAttribute("aria-pressed", String(active));
  $("sound").title = active ? `Отключить голос (${volume}%) · F3` : "Включить голос · F3";
  if ($("soundVolume")) $("soundVolume").value = String(active ? volume : 0);
  if ($("soundVolLabel")) $("soundVolLabel").textContent = (active ? volume : 0) + "%";
  host.arcade_volume?.(active ? volume : 0);
}
async function initArcade() {
  let prefs = {};
  try { prefs = await host.arcade_preferences(); } catch {}
  soundOn = prefs.sound !== false;
  linked = prefs.linked !== false;
  setCompact(prefs.compact === true);
  introSeen = prefs.intro_seen === true;
  volume = Number.isInteger(prefs.volume) && prefs.volume >= 0 && prefs.volume <= 100 ? prefs.volume : 100;
  if (volume > 0) lastVolume = volume;
  showSound();
  applyCompact();
  chooseFighter(Number.isInteger(prefs.fighter) && fighters[prefs.fighter] ? prefs.fighter : 0, false);
  $("fighter").onclick = $("selectFighter").onclick = () => chooseFighter(fighter + 1);
  if ($("compactMode")) $("compactMode").onchange = e => {
    setCompact(e.target.checked);
    applyCompact();
    saveArcade();
  };
  $("linkProfile").onchange = e => {
    linked = e.target.checked;
    updateProfile();
    saveArcade();
    if (linked) syncBalancerMode(false);
  };
  $("sound").onclick = () => {
    soundOn = !soundOn;
    if (soundOn && volume === 0) volume = lastVolume || 100;
    if (!soundOn) stopSpeech();
    showSound();
    saveArcade();
  };
  if ($("soundVolume")) {
    $("soundVolume").oninput = e => {
      volume = Math.max(0, Math.min(100, Number(e.target.value) || 0));
      if (volume > 0) {
        lastVolume = volume;
        soundOn = true;
      } else {
        soundOn = false;
        stopSpeech();
      }
      showSound();
    };
    $("soundVolume").onchange = () => saveArcade();
  }
  $("dialogue").onclick = () => {
    if (typeTimer) finishLine();
    else if (fullLine === fighters[fighter].select) speak("select");
    else line(fullLine, voiceCue);
  };
}

function bindFighterGuide() {
  const dialog = $("introModal");
  const opener = $("fighterHelp");
  const skip = $("introSkipCheck");
  let previousFocus, draft;
  const cards = fighters.map((actor, index) => {
    const portrait = element("span", "intro-pic", null, {"aria-hidden":"true"});
    portrait.style.backgroundPosition = (index * 100 / (fighters.length - 1)) + "% center";
    const title = element("b", "", actor.name + " · " + actor.label);
    const description = element("small", "", actor.hint);
    const card = element("button", "intro-card", null, {type:"button", role:"radio"}, [
      portrait, element("span", "intro-text", null, {}, [title, description]),
      element("span", "intro-check", "✓", {"aria-hidden":"true"})
    ]);
    card.onclick = () => select(index);
    return card;
  });
  $("fighterChoices").replaceChildren(...cards);

  function select(index) {
    draft = index;
    cards.forEach((card, i) => {
      card.setAttribute("aria-checked", String(i === draft));
      card.tabIndex = i === draft ? 0 : -1;
    });
    cards[draft].focus();
  }

  function open() {
    previousFocus = document.activeElement;
    skip.checked = introSeen;
    $("fighterHint").textContent = linked
      ? "Выбери бойца и режим балансера. F2 переключает бойцов по очереди."
      : "Привязка отключена в настройках. Сменится только боец, режим останется прежним.";
    dialog.classList.remove("hidden");
    select(fighter);
  }

  function close() {
    dialog.classList.add("hidden");
    (previousFocus && previousFocus !== document.body ? previousFocus : opener).focus();
  }

  function apply() {
    const changed = introSeen !== skip.checked;
    introSeen = skip.checked;
    if (draft !== fighter) chooseFighter(draft);
    else if (changed) saveArcade();
    close();
  }

  dialog.onkeydown = event => {
    const onCard = cards.includes(document.activeElement);
    const step = {ArrowUp: -1, ArrowLeft: -1, ArrowDown: 1, ArrowRight: 1};
    if (event.key === "F2" || (onCard && step[event.key])) {
      event.preventDefault();
      select((draft + (step[event.key] || 1) + cards.length) % cards.length);
    } else if (event.key === "Escape") {
      event.preventDefault();
      event.stopPropagation();
      close();
    } else if (event.key === "Tab") {
      const first = cards[draft], last = $("introOkBtn");
      if (event.shiftKey && document.activeElement === first) {
        event.preventDefault();
        last.focus();
      } else if (!event.shiftKey && document.activeElement === last) {
        event.preventDefault();
        first.focus();
      }
    }
  };
  opener.onclick = open;
  $("introCancelBtn").onclick = close;
  $("introOkBtn").onclick = apply;
  dialog.onclick = event => { if (event.target === dialog) close(); };
  if (!introSeen && !compactMode) open();
}

export {
  BALANCER_MODES,
  activeMode,
  applyCompact,
  autoSaving,
  bindFighterGuide,
  chooseFighter,
  connectionCue,
  fighter,
  fighters,
  finishLine,
  initArcade,
  linked,
  modeChange,
  modeIndex,
  saveArcade,
  searchProgress,
  setAutoSaving,
  setSelectedMode,
  sharedCue,
  showAutomation,
  speak,
  syncBalancerMode,
  updateClocks,
  updateProfile
};
