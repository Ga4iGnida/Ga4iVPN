const voiceTimes = {
  billy: {select: 1040, connect: 1098, disconnect: 1650, probe: 1103},
  van: {select: 1740, connect: 3380, disconnect: 3240, probe: 534},
  ricardo: {select: 1091, connect: 1190, disconnect: 731, probe: 1486}
};
const sharedVoiceTimes = {wrong_door: 4122, boss: 2798, five: 1036, import: 1685, shift: 1043, sorry: 1331};
const BALANCER_MODES = ["fastest", "services", "rotate"];
// Local arcade dialogue. Every line matches its original voice clip word-for-word.
const fighters = [
  {name:"BILLY", select:"My fellow brothers!", connect:"I'm very glad I came!",
   disconnect:"Thank you!", probe:"Boy next door.",
   label:"Самый быстрый", hint:"Фоновый балансер: минимальный пинг + Health/Perf"},
  {name:"VAN", select:"Fucking slaves!", connect:"Their deep dark fantasies.",
   disconnect:"Fisting is 300 bucks.", probe:"WOO!",
   label:"По сервисам", hint:"Фоновый балансер: сервисы + лучший Performance Score"},
  {name:"RICARDO", select:"Aye papi!", connect:"Ass we can!",
   disconnect:"Take it, boy!", probe:"Mmm!",
   label:"По кругу", hint:"Фоновый балансер: ротация топ-3 здоровых серверов"}
];

let fighter = 0, soundOn = true, linked = true;
let fullLine = "", voiceCue = "", typeTimer, talkTimer;
let bridgeQueue = Promise.resolve();
const reduced = matchMedia("(prefers-reduced-motion: reduce)");

function sendArcade(method, ...args) {
  // Preserve order even on rapid F2 / mute key presses across the Python bridge.
  bridgeQueue = bridgeQueue.then(async () => {
    const ok = await window.pywebview.api[method](...args);
    if (!ok) throw new Error(method);
  }).catch(() => toast(method === "arcade_voice" ? "Не удалось воспроизвести реплику" : "Не удалось сохранить настройки бойца", true));
  return bridgeQueue;
}
function saveArcade() {
  sendArcade("arcade_save", fighter, soundOn, linked);
}
function syncBalancerMode(trigger = false) {
  if (!STATE.daemonUp) return;
  const mode = BALANCER_MODES[linked ? fighter : 0];
  window.pywebview.api.set_balancer_mode(mode, undefined, trigger).catch(() => {});
}
function stopSpeech() {
  clearTimeout(talkTimer);
  $("dialogue").classList.remove("speaking");
  sendArcade("arcade_voice", "", "stop");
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
  const actor = fighters[fighter].name.toLowerCase();
  const dur = cue ? (sharedVoiceTimes[cue] || voiceTimes[actor]?.[cue] || 0) : 0;
  if (cue && soundOn && dur) {
    sendArcade("arcade_voice", actor, cue);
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
  const mode = fighters[linked ? fighter : 0];
  $("profile").textContent = mode.label;
  $("quick").title = mode.hint;
  $("linkProfile").checked = linked;
}
function chooseFighter(next, announce = true) {
  fighter = next % fighters.length;
  const actor = fighters[fighter];
  $("portrait").style.backgroundPosition = (fighter * 50) + "% center";
  $("fighterName").textContent = "◀ " + actor.name + " ▶";
  updateProfile();
  if (announce) {
    speak("select");
    saveArcade();
    syncBalancerMode(false);
  } else line(actor.select, "");
}
function showSound() {
  $("sound").setAttribute("aria-pressed", String(soundOn));
  $("sound").title = soundOn ? "Отключить голос · F3" : "Включить голос · F3";
}
async function initArcade() {
  let prefs = {};
  try { prefs = await window.pywebview.api.arcade_preferences(); } catch {}
  if (prefs.fighter == null) {
    try { prefs.fighter = Number(localStorage.getItem("fighter")); } catch {}
  }
  soundOn = prefs.sound !== false;
  linked = prefs.linked !== false;
  showSound();
  chooseFighter(Number.isInteger(prefs.fighter) && fighters[prefs.fighter] ? prefs.fighter : 0, false);
  $("fighter").onclick = $("selectFighter").onclick = () => chooseFighter(fighter + 1);
  $("linkProfile").onchange = e => {
    linked = e.target.checked;
    updateProfile();
    saveArcade();
    syncBalancerMode(false);
  };
  $("sound").onclick = () => {
    soundOn = !soundOn;
    if (!soundOn) stopSpeech();
    showSound();
    saveArcade();
  };
  $("dialogue").onclick = () => {
    if (typeTimer) finishLine();
    else if (fullLine === fighters[fighter].select) speak("select");
    else line(fullLine, voiceCue);
  };
}

function rankCandidates(nodes, mode, settings, currentId) {
  const auto = settings.auto_switch || {};
  const maxAge = 600;
  const nowSec = Math.floor(Date.now() / 1000);
  const measured = nodes.filter(n => Number.isFinite(n.probe?.http204_ms) &&
    n.probe.http204_ms >= 0 && n.probe.http204_ok !== false &&
    (!n.probe.checked_at || (nowSec - n.probe.checked_at) <= maxAge))
    .sort((a,b) => a.probe.http204_ms - b.probe.http204_ms);
  if (mode === 1) {
    const required = auto.require_services?.length ? auto.require_services :
      ["gpt", "gemini", "deepseek", "youtube", "steam"];
    const ok = measured.filter(n => required.every(id => n.probe.services?.some(s => s.id === id && s.ok)));
    ok.sort((a,b) => (b.probe.perf_score || 0) - (a.probe.perf_score || 0) || a.probe.http204_ms - b.probe.http204_ms);
    return ok[0];
  }
  if (mode === 2) {
    const pool = measured.filter(n => n.probe.http204_ms <= (auto.max_avg_ping_ms || 450))
      .sort((a,b) => (b.probe.perf_score || 0) - (a.probe.perf_score || 0) || a.probe.http204_ms - b.probe.http204_ms)
      .slice(0,3);
    if (!pool.length) return null;
    // Rotate in list order, so a minor change in ping doesn't reverse direction.
    pool.sort((a,b) => nodes.indexOf(a) - nodes.indexOf(b));
    return pool[(pool.findIndex(n => n.id === currentId) + 1) % pool.length];
  }
  return measured[0];
}

async function connectByProfile() {
  if (pending || !STATE.daemonUp) return;
  const modeIdx = linked ? fighter : 0;
  const mode = BALANCER_MODES[modeIdx];
  const online = !!STATE.status?.connected;
  const before = STATE.status?.node_id;

  // Enable background balancer in selected mode & let daemon scan quietly with NO blocking UI!
  try {
    await window.pywebview.api.set_balancer_mode(mode, true, true);
    if (STATE.settings?.auto_switch) {
      STATE.settings.auto_switch.enabled = true;
      STATE.settings.auto_switch.mode = mode;
    }
    const asEl = $("asEnabled");
    if (asEl) asEl.checked = true;
  } catch {}

  const best = rankCandidates(STATE.nodes, modeIdx, STATE.settings, online ? before : null);
  if (best && (!online || best.id !== before)) {
    toast(`Режим «${fighters[modeIdx].label}» · фоновый балансер включён`);
    await changeConnection(best.id);
    return;
  }
  if (online && best && best.id === before) {
    sharedCue("I'll show you who's boss of this gym!", "boss");
    toast("Фоновый балансер проверяет скорость и сервисы в фоне");
    return;
  }
  await window.pywebview.api.run_balancer(true).catch(() => {});
  toast(`Балансер «${fighters[modeIdx].label}» запущен в фоне`);
  speak("probe");
}
