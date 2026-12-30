let audio: AudioContext | undefined;
let gainNode: GainNode | undefined;
let volume = 1;
let current: AudioBufferSourceNode | undefined;
let revision = 0;
const cache = new Map<string, AudioBuffer>();
const shared = new Set(["wrong_door", "five", "import", "shift", "sorry"]);

export function setVoiceVolume(pct: number): void {
  volume = Math.max(0, Math.min(100, Number.isFinite(pct) ? pct : 100)) / 100;
  if (gainNode) gainNode.gain.value = volume;
}

export async function playVoice(actor: string, cue: string): Promise<boolean> {
  const id = ++revision;
  try { current?.stop(); } catch {}
  current = undefined;
  if (cue === "stop") return true;
  if (!shared.has(cue) && (!["billy","van","ricardo","bogdan"].includes(actor) ||
      !["select","connect","disconnect","probe"].includes(cue))) return false;
  const name = shared.has(cue) ? cue : actor + "-" + cue;
  const ctx = audio ??= new AudioContext();
  if (ctx.state === "suspended") await ctx.resume();
  if (id !== revision || audio !== ctx) return true;
  let buffer = cache.get(name);
  if (!buffer) {
    const res = await fetch("web/voices/" + name + ".wav");
    if (!res.ok) return false;
    const raw = await res.arrayBuffer();
    if (id !== revision || audio !== ctx) return true;
    buffer = await ctx.decodeAudioData(raw);
    if (id !== revision || audio !== ctx) return true;
    cache.set(name, buffer);
  }
  if (id !== revision || audio !== ctx) return true;
  const source = ctx.createBufferSource();
  source.buffer = buffer;
  if (!gainNode) {
    gainNode = ctx.createGain();
    gainNode.gain.value = volume;
    gainNode.connect(ctx.destination);
  }
  source.connect(gainNode);
  source.onended = () => { if (current === source) current = undefined; };
  current = source;
  source.start();
  return true;
}

export function disposeVoice(): void {
  revision++;
  try { current?.stop(); } catch {}
  current = undefined;
  gainNode = undefined;
  void audio?.close();
  audio = undefined;
  cache.clear();
}
