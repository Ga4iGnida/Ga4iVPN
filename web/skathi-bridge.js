/* Transparent shim so existing arcade.js/app.js run unchanged inside Skathi's WebView2 <iframe>.
 * Does nothing when running inside legacy Python pywebview (app.py).
 */
(() => {
  if (window.pywebview?.api || window.parent === window) return;

  document.documentElement.classList.add("in-skathi");

  const SHARED_CUES = new Set(["wrong_door", "boss", "five", "import", "shift", "sorry"]);
  const CAST = new Set(["billy", "van", "ricardo"]);
  let currentAudio = null;

  function playVoice(actor, cue) {
    if (currentAudio) {
      try {
        currentAudio.pause();
        currentAudio.currentTime = 0;
      } catch {}
      currentAudio = null;
    }
    if (cue === "stop") return Promise.resolve(true);
    let file = "";
    if (SHARED_CUES.has(cue)) file = `${cue}.wav`;
    else if (CAST.has(actor) && ["select", "connect", "disconnect", "probe"].includes(cue)) {
      file = `${actor}-${cue}.wav`;
    } else {
      return Promise.resolve(false);
    }
    try {
      const audio = new Audio(`voices/${file}`);
      currentAudio = audio;
      audio.play().catch(() => {});
      return Promise.resolve(true);
    } catch {
      return Promise.resolve(false);
    }
  }

  let seq = 0;
  const pending = new Map();

  window.addEventListener("message", (ev) => {
    const msg = ev.data;
    if (!msg || !msg.__ga4i_reply || !pending.has(msg.id)) return;
    const { resolve, reject } = pending.get(msg.id);
    pending.delete(msg.id);
    if (msg.error) reject(new Error(msg.error));
    else resolve(msg.result);
  });

  function callHost(method, args) {
    return new Promise((resolve, reject) => {
      const id = ++seq;
      pending.set(id, { resolve, reject });
      window.parent.postMessage({ __ga4i: true, id, method, args }, "*");
    });
  }

  const api = new Proxy(
    {},
    {
      get(_target, prop) {
        if (typeof prop !== "string") return undefined;
        if (prop === "arcade_voice") return (actor, cue) => playVoice(actor, cue);
        return (...args) => callHost(prop, args);
      },
    },
  );

  window.pywebview = { api };

  const fireReady = () => window.dispatchEvent(new Event("pywebviewready"));
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", () => setTimeout(fireReady, 0), { once: true });
  } else {
    setTimeout(fireReady, 0);
  }
})();
