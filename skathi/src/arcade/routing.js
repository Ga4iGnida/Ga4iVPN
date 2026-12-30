import {
  $,
  arrToLines,
  confirmGameChange,
  element,
  linesToArr,
  sessionSnapshot,
  toast,
  withBusy
} from "./controls.js";
import { STATE, host, invalidateConnection } from "./state.js";
import { renderHero, renderSplitHint } from "./status.js";

function renderRelayOptions(selected) {
  const selRelay = $("relayNodeSelect");
  if (!selRelay) return;
  if (selected === undefined) selected = selRelay.value;
  const candidates = (STATE.nodes || []).filter(n => n.supports_singbox !== false || n.supports_xray === true);
  candidates.sort((a, b) => ((b.role === "relay") ? 1 : 0) - ((a.role === "relay") ? 1 : 0));
  selRelay.replaceChildren(
    element("option", "", "— выберите RU Relay —", { value: "" }),
    ...candidates.map(n => element(
      "option",
      "",
      `${n.role === "relay" ? "[Relay] " : ""}${n.supports_singbox === false ? "[Xray] " : ""}${n.name}${n.group ? " · " + n.group : ""}`,
      { value: n.id },
    )),
  );
  selRelay.value = selected || "";
  if (!selRelay.value) selRelay.selectedIndex = 0;
}

function renderRoutingMode() {
  const selProfile = $("routingProfile");
  const fields = $("ruRelayFields");
  const selSplit = $("relaySplitMode");
  const mtuEl = $("relayChainMtu");
  if (!selProfile || !fields) return;
  const s = STATE.settings || {};
  const profile = s.routing_profile || "ru_direct";
  const rr = s.ru_relay || {};
  selProfile.value = profile;
  fields.classList.toggle("hidden", profile !== "ru_relay");
  if (selSplit) selSplit.value = rr.split_mode || "full_tunnel";
  if (mtuEl) mtuEl.value = String(rr.chain_mtu || 1400);
  renderRelayOptions(rr.relay_node_id || "");
  const badge = $("routingBadge");
  if (badge) {
    badge.textContent = profile === "ru_relay"
      ? (STATE.status?.chain_error || "Fail-closed · без прямого отката")
      : (profile === "ru_exit" ? "Полный туннель (RU Exit)" : "RU Direct");
  }
}

function renderGeo() {
  const st = STATE.status;
  const text = st?.geo_status?.join("  ·  ") || (!st?.connected ? "Базы проверяются при подключении"
    : st.engine === "xray" ? "Xray · встроенные geoip.dat и geosite.dat" : "Геобазы не используются активным профилем");
  const el = document.getElementById("geoStatus");
  if (el && el.textContent !== text) el.textContent = text;
}

let presetDraft = new Set();
let routeDraft = [];

function renderSplitPresetChips() {
  $("splitPresetChips")?.replaceChildren(...(STATE.split_presets || []).map(p => {
    const active = presetDraft.has(p.id);
    const btn = element("button", active ? "chip active" : "chip", p.label, {type:"button",
      title: [...p.domains, ...p.procs].join(", ")});
    btn.onclick = () => {
      if (active) presetDraft.delete(p.id);
      else presetDraft.add(p.id);
      renderSplitPresetChips();
    };
    return btn;
  }));
  $("routeOverrides")?.replaceChildren(...routeDraft.map((rule, index) => {
    const btn = element("button", "chip active", rule.value + (rule.target === "proxy" ? " → VPN ×" : " → обход ×"),
      {type:"button", title:"Удалить правило и сохранить изменения кнопкой «Сохранить Split-TUN»"});
    btn.onclick = () => {
      routeDraft.splice(index, 1);
      renderSplitPresetChips();
    };
    return btn;
  }));
}

const splitLists = {
  geosites:"stGeosites", geoips:"stGeoips", domain_suffix:"stDomains", ip_cidr:"stIps",
  process_name:"stProcs", process_path:"stProcPaths", proxy_override_domains:"stOverride"
};
let splitSaving = false;

function countryDraft() {
  return [...document.querySelectorAll("#countryChips .chip.active")].map(c => c.dataset.cc);
}

function showCountries(codes) {
  const selected = new Set(codes);
  const known = new Map((STATE.country_presets || []).map(c => [c.code, c.label]));
  for (const code of selected) if (!known.has(code)) known.set(code, code.toUpperCase());
  $("countryChips").replaceChildren(...Array.from(known, ([code, label]) => {
    const active = selected.has(code);
    const chip = element("button", active ? "chip active" : "chip", label, {"data-cc":code, "aria-pressed":active});
    chip.onclick = () => chip.setAttribute("aria-pressed", String(chip.classList.toggle("active")));
    return chip;
  }));
}

function renderSplitRules() {
  const st = STATE.split_tun || {};
  presetDraft = new Set(st.presets || []);
  routeDraft = [...(st.route_overrides || [])];
  $("stEnabled").checked = st.enabled !== false;
  $("stMode").value = st.mode || "blacklist";
  for (const [key, id] of Object.entries(splitLists)) $(id).value = arrToLines(st[key]);
  showCountries(st.countries);
  renderSplitPresetChips();
  renderSplitHint();
}

function renderSplitTun() {
  renderGeo();
  renderRoutingMode();
  renderSplitRules();
}

function splitPayload() {
  const data = {...STATE.split_tun, enabled:$("stEnabled").checked, mode:$("stMode").value,
    countries:countryDraft(), presets:[...presetDraft], route_overrides:[...routeDraft]};
  for (const [key, id] of Object.entries(splitLists)) data[key] = linesToArr($(id).value);
  return data;
}

function mergeImportedRules(next) {
  // A client import only adds rules. Keep any unrelated edits in the open form.
  const before = STATE.split_tun || {};
  const added = key => (next[key] || []).filter(v => !(before[key] || []).includes(v));
  for (const [key, id] of Object.entries(splitLists)) {
    const additions = added(key);
    if (additions.length) $(id).value = arrToLines([...new Set([...linesToArr($(id).value), ...additions])]);
  }
  if (added("countries").length) showCountries([...countryDraft(), ...added("countries")]);
  STATE.split_tun = next;
  renderSplitHint();
}

function acceptConfigStatus(res) {
  if (!res.status) return;
  invalidateConnection();
  STATE.status = res.status;
  renderHero();
}

/**
 * @param {Record<string, unknown>} payload
 * @param {boolean} [quick]
 */
async function commitSplit(payload, quick = false) {
  if (splitSaving) return toast("Дождитесь сохранения предыдущего правила");
  splitSaving = true;
  const before = STATE.split_tun;
  const expected = sessionSnapshot(STATE.status);
  try {
    if (!await confirmGameChange(quick ? "Применить правило" : "Применить Split-TUN")) return;
    if (STATE.split_tun !== before) return toast("Правила изменились. Проверьте их перед сохранением.", true);
    const res = await host.save_split_tun(payload, expected);
    if (!res?.ok) return toast(res?.error || "Не удалось сохранить правила", true);
    const formUnchanged = !quick && JSON.stringify(splitPayload()) === JSON.stringify(payload);
    STATE.split_tun = res.split_tun;
    acceptConfigStatus(res);
    if (quick) {
      // Only a single override was applied. Do not lose edits to other fields
      // or re-insert overrides that the user removed in the Split-TUN form.
      const removed = (before.route_overrides || []).filter(r => !routeDraft.includes(r));
      routeDraft = (res.split_tun.route_overrides || []).filter(rule => !removed.some(previous =>
        previous.kind === rule.kind && previous.value === rule.value && previous.target === rule.target));
      renderSplitPresetChips();
    } else if (formUnchanged) {
      renderSplitRules();
    }
    return res;
  } catch {
    toast("Не удалось подтвердить сохранение правил. Проверьте журнал.", true);
  } finally {
    splitSaving = false;
  }
}

function bindSplit() {
  document.getElementById("pickExeBtn").onclick = async () => {
    const res = await host.pick_exe_file();
    if (res.ok && res.path) {
      const box = document.getElementById("stProcPaths");
      const paths = linesToArr(box.value);
      if (!paths.some(p => p.toLowerCase() === res.path.toLowerCase())) {
        box.value = [...paths, res.path].join("\n");
      }
    }
  };

  const routeHost = document.getElementById("routeHost");
  const result = document.getElementById("routeResult");
  const check = document.getElementById("routeCheck");
  routeHost.oninput = () => { result.textContent = ""; };
  routeHost.onkeydown = e => { if (e.key === "Enter") check.click(); };
  check.onclick = () => withBusy(check, async () => {
    const value = routeHost.value;
    result.textContent = "Проверяю…";
    const res = await host.route_check(value.trim());
    if (value === routeHost.value) result.textContent = res.ok ? res.lines.join("\n") : res.error || "Ошибка проверки";
  });

  $("saveSplitBtn").onclick = e => withBusy(e.currentTarget, async () => {
    const res = await commitSplit(splitPayload());
    if (res) toast(res.reloaded ? "Split-TUN сохранён и применён ♂" : "Split-TUN сохранён");
  });
}

export {
  acceptConfigStatus,
  bindSplit,
  commitSplit,
  mergeImportedRules,
  renderGeo,
  renderRelayOptions,
  renderRoutingMode,
  renderSplitRules,
  renderSplitTun
};
