const { test } = require("node:test");
const assert = require("node:assert/strict");
const vm = require("node:vm");
const fs = require("node:fs");
const code = fs.readFileSync(require.resolve("../skathi/src/arcade/controller.js"), "utf8").replace("export async function mount", "async function mount");

function setup(reply) {
  const calls = [], errors = [];
  const api = new Proxy({}, {get: (_, name) => async (...args) => {
    calls.push([name, ...args]);
    return reply();
  }});
  const context = vm.createContext({
    matchMedia: () => ({}), api, document:{getElementById: () => null},
    STATE: {daemonUp: true, settings: {}, nodes: [{id:"a", probe:{http204_ms:1}}]},
    notify: (msg, error) => {if (error) errors.push(msg)},
    changeConnection: id => calls.push(["connect", id])
  });
  vm.runInContext(code + "; host = api; STATE = globalThis.STATE; toast = notify; speak = () => {};", context);
  return {context, calls, errors};
}

test("double click with cached probes queues just one daemon decision", async () => {
  const {context, calls, errors} = setup(() => ({ok:true, settings:{mode:"rotate"}}));
  vm.runInContext("fighter = 2", context);
  await Promise.all([context.connectByProfile(), context.connectByProfile()]);
  assert.deepEqual(calls, [["set_balancer_mode", "rotate", true, true]]);
  assert.equal(errors.length, 0);
  assert.equal(vm.runInContext("pending", context), "");
});

test("rejection releases the button without a fallback connection", async () => {
  const {context, calls, errors} = setup(() => ({ok:false, error:"offline"}));
  await context.connectByProfile();
  assert.deepEqual(errors, ["offline"]);
  assert.equal(vm.runInContext("pending", context), "");
  assert.equal(calls.length, 1);
});

test("fighter change alone does not force a scan", () => {
  const {context, calls} = setup(() => ({ok:true}));
  vm.runInContext("fighter = 1; syncBalancerMode(false)", context);
  assert.deepEqual(calls, [["set_balancer_mode", "services", undefined, false]]);
});

test("saving RU Relay refreshes the header and keeps both hop metrics", async () => {
  const status = {routing_profile:"ru_relay", connected:true, node_id:"a",
    relay_probe:{http204_ms:12}, active_probe:{http204_ms:70, jitter_ms:3}};
  const {context, calls, errors} = setup(() => ({ok:true, settings:{}, status}));
  const fields = {};
  context.document.getElementById = id => fields[id] ??= {classList:{toggle(){}}};
  for (const [id, value] of Object.entries({routingProfile:"ru_relay", relayNodeSelect:"r",
    relayChainMtu:"1400", relaySplitMode:"full_tunnel"})) fields[id] = {value};
  const start = code.indexOf('if ($("saveRoutingBtn"))');
  const end = code.indexOf('if ($("saveDpiBtn"))', start);
  assert.ok(start > 0 && end > start);
  vm.runInContext("renderRoutingMode = renderServicesStrip = () => {}; withBusy = (_, fn) => fn();" +
    code.slice(start, end), context);
  await fields.saveRoutingBtn.onclick({});
  assert.equal(calls[0][1].ru_relay.relay_node_id, "r");
  assert.match(fields.currentPing.title, /Relay: 12.*Exit: 70.*jitter 3/);
  assert.deepEqual(errors, []);
});

test("Kill Switch does not show success when an older service ignores it", async () => {
  const {context, calls, errors} = setup(() => ({ok:true, settings:{}}));
  const input = {checked:true};
  context.document.getElementById = id => id === "killSwitch" ? input : null;
  const start = code.indexOf('if ($("killSwitch")) $("killSwitch").onchange');
  const end = code.indexOf('if ($("asRecovery")) $("asRecovery").onchange', start);
  vm.runInContext(code.slice(start, end), context);
  await input.onchange({target:input});
  assert.equal(calls[0][1].kill_switch, true);
  assert.equal(input.checked, false);
  assert.equal(input.disabled, false);
  assert.equal(errors.length, 1);
});

test("geo status shows retry, recovery and disconnected state", () => {
  const {context} = setup(() => ({}));
  const el = {textContent: ""};
  context.document.getElementById = id => id === "geoStatus" ? el : null;
  context.STATE.status = {connected: true, geo_status: ["geoip-ru — кеш · сбой обновления, автоповтор"]};
  context.renderGeo();
  assert.match(el.textContent, /автоповтор/);
  context.STATE.status.geo_status = ["geoip-ru — кеш"];
  context.renderGeo();
  assert.equal(el.textContent, "geoip-ru — кеш");
  context.STATE.status = {connected: false};
  context.renderGeo();
  assert.match(el.textContent, /при подключении/);
});

test("update badge points to the updater and reports automatic verification", async () => {
  const {context} = setup(() => ({ok:true,current:"2.9.3",latest:"2.9.4",available:true,
    url:"release",asset_url:"archive",sha256_url:"checksum"}));
  const badge = {classList:{add(){}}}, status = {};
  context.document.getElementById = id => ({updateBadge:badge,updateStatus:status})[id];
  await context.checkUpdate();
  assert.match(badge.title, /открыть обновление/);
  assert.match(status.textContent, /автоматически/);
});

test("connection rules preserve regex, paths, presets and both split modes", async () => {
  for (const mode of ["blacklist", "whitelist"]) {
    const {context, calls} = setup(() => ({ok:true, split_tun:calls.at(-1)[1]}));
    vm.runInContext("renderSplitTun = () => {}; setTimeout = () => {}", context);
    const original = {mode, process_name:["Game.exe"], process_path:["C:\\Game.exe"],
      process_path_regex:["(?i).*exe"], presets:["steam"], domain_suffix:["ru"]};
    context.STATE.split_tun = original;
    const row = {host:"music.yandex.ru", process:"Game.exe", outbound:"direct", matched_by:"process"};
    for (const action of ["proxy", "direct", "direct_proc", "proxy_proc"])
      await context.applyConnRule(row, action);
    await context.applyConnRule({host:"2001:db8::1"}, "proxy");
    assert.equal(calls.length, 5);
    assert.equal(calls[0][0], "save_split_tun");
    assert.deepEqual(JSON.parse(JSON.stringify(calls.at(-1)[1])), {...original, route_overrides:[
      {kind:"domain", value:row.host, target:"direct"},
      {kind:"process", value:row.process, target:"proxy"},
      {kind:"ip", value:"2001:db8::1", target:"proxy"}]});
  }
});

test("no misleading save under full tunnel, Kill Switch or disabled split", async () => {
  const {context, calls, errors} = setup(() => ({}));
  for (const status of [{kill_switch:true}, {kill_switch_active:true}, {routing_profile:"ru_exit"},
    {routing_profile:"ru_relay", split_mode:"full_tunnel"}, {}]) {
    context.STATE.status = status;
    context.STATE.split_tun = {enabled:!!Object.keys(status).length};
    await context.applyConnRule({host:"test.example"}, "direct");
  }
  assert.equal(errors.length, 5);
  assert.equal(calls.length, 0);
});

test("DEV does not request release updates", async () => {
  const {context, calls} = setup(() => ({}));
  context.STATE.status = {dev_mode:true};
  await context.checkUpdate(true);
  assert.equal(calls.length, 0);
});

test("toggle presets without rewriting manual inputs", () => {
  const {context} = setup(() => ({}));
  const wrap = {replaceChildren(btn) {this.btn = btn;}};
  context.document.getElementById = id => id === "splitPresetChips" ? wrap : null;
  context.STATE.split_presets = [{id:"steam", label:"Steam", domains:["steam.test"], procs:["game.exe"]}];
  vm.runInContext("element = () => ({})", context);
  context.renderSplitPresetChips();
  for (const selected of [true, false]) {
    wrap.btn.onclick();
    assert.equal(vm.runInContext("presetDraft.has('steam')", context), selected);
  }
});

test("queued fighter changes restore the last mode without connecting", async () => {
  const box = {};
  const {context, calls} = setup(() => {
    const mode = calls.at(-1)[1];
    return {ok:true, settings:{mode, enabled:mode !== "manual"}};
  });
  context.document.getElementById = id => id === "asEnabled" ? box : null;
  const manual = vm.runInContext("fighter = 3; syncBalancerMode()", context);
  const fastest = vm.runInContext("fighter = 0; syncBalancerMode()", context);
  await Promise.all([manual, fastest]);
  assert.deepEqual(calls, [["set_balancer_mode","manual",undefined,false],
                           ["set_balancer_mode","fastest",undefined,false]]);
  assert.equal(box.checked, true);
  assert.equal(box.disabled, false);
  assert.equal(context.STATE.settings.auto_switch.mode, "fastest");
});

test("unlinked fighter does not change automation", () => {
  const {context, calls} = setup(() => ({}));
  context.document.getElementById = () => ({style:{}});
  vm.runInContext("linked=false; saveArcade=()=>{}; chooseFighter(3)", context);
  assert.deepEqual(calls, []);
});

test("main button routes automatic selection, manual selection and disconnect separately", async () => {
  const {context, calls} = setup(() => ({ok:true,settings:{mode:"fastest", enabled:true}}));
  context.changeConnection = id => calls.push(["connect", id]);
  context.STATE.status = {connected:false, balancer:{enabled:true}};
  await context.toggleMainConnection();
  context.STATE.status.connected = true;
  await context.toggleMainConnection();
  context.STATE.status = {connected:false, balancer:{enabled:false}};
  await context.toggleMainConnection();
  assert.deepEqual(calls, [["set_balancer_mode","fastest",true,true],["connect",undefined],["connect",undefined]]);
});

test("hero distinguishes 204 latency, jitter and service timings when automation is off", () => {
  const {context} = setup(() => ({}));
  const fields = {};
  context.document.getElementById = id => fields[id] ??= {classList:{toggle(){}}};
  context.STATE.status = {connected:true,node_id:"a",balancer:{mode:"fastest",enabled:false},
    active_probe:{http204_ms:100, jitter_ms:1, speed_mbps:5.91,
      services:[716,454,233,314,594].map(ms => ({ok:true,ms}))}};
  vm.runInContext("renderServicesStrip=()=>{}; renderHero()", context);
  assert.match(fields.balancerState.textContent, /авто выкл/);
  assert.match(fields.balancerMetrics.textContent, /100 мс.*1 мс.*5.91.*462 мс.*5\/5/);
  assert.equal(fields.currentPing.textContent, "100 мс");
});

test("game hold shows the matched process and leaves VPN connected", () => {
  const {context, calls} = setup(() => ({}));
  const fields = {};
  context.document.getElementById = id => fields[id] ??= {classList:{toggle(){}}};
  context.STATE.status = {connected:true,node_id:"a",balancer:{mode:"fastest",enabled:true,game_hold:"PathOfExile.exe"}};
  vm.runInContext("renderServicesStrip=()=>{}; renderHero()", context);
  assert.match(fields.balancerState.textContent, /Игра/);
  assert.match(fields.gameStatus.textContent, /PathOfExile.exe/);
  context.STATE.status.balancer.game_hold = "";
  context.renderHero();
  assert.doesNotMatch(fields.gameStatus.textContent, /PathOfExile.exe/);
  assert.equal(calls.length, 0);
});

test("game preferences save names without triggering a network scan", async () => {
  const {context, calls} = setup(() => ({ok:true,settings:{auto_switch:{enabled:true,mode:"fastest"}}}));
  const fields = {asGames:{value:"Game.exe\r\n\n PathOfExile.exe "},asGameMode:{checked:true}};
  context.document.getElementById = id => fields[id] ??= {classList:{toggle(){}}};
  context.document.querySelectorAll = () => [];
  const start = code.indexOf('document.getElementById("saveAutoBtn").onclick');
  const end = code.indexOf('document.getElementById("runBalancerBtn").onclick',start);
  vm.runInContext("withBusy = (_, fn) => fn();" + code.slice(start,end),context);
  await fields.saveAutoBtn.onclick({});
  assert.equal(calls.length, 1);
  assert.equal(calls[0][0], "save_settings");
  const auto = calls[0][1].auto_switch;
  assert.equal(auto.game_mode,true);
  assert.deepEqual([...auto.game_processes],["Game.exe","PathOfExile.exe"]);
});
