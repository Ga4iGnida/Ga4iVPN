const { test } = require("node:test");
const assert = require("node:assert/strict");
const vm = require("node:vm");
const fs = require("node:fs");
// Legacy units replace individual bindings in a VM. The offline browser suite
// exercises the actual ES module graph and the native controller entry point.
const path = require("node:path");
const arcade = path.dirname(require.resolve("../skathi/src/arcade/controller.js"));
function loadArcade(entry) {
  const sources = new Map();
  function visit(file, stack) {
    if (sources.has(file)) return;
    if (stack.includes(file)) throw new Error("Circular Arcade import " + [...stack, file].join(" -> "));
    const source = fs.readFileSync(path.join(arcade, file), "utf8");
    const body = source.replace(/^(?:import|export) \{[^}]*\}(?: from "\.\/([^"]+)")?;$/gm, (_, dependency) => {
      if (dependency) visit(dependency, [...stack, file]);
      return "";
    });
    sources.set(file, body);
  }
  visit(entry, []);
  return [...sources.values()].join("\n");
}
const code = loadArcade("controller.js");

test("native Arcade modules load without a DOM and retain the desktop API", async () => {
  const controller = await import("../skathi/src/arcade/controller.js");
  for (const fn of ["mount", "sessionSnapshot", "confirmAction"]) assert.equal(typeof controller[fn], "function");
  assert.equal(controller.sessionSnapshot({session_id:"live"}).session_id, "live");
});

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
  assert.deepEqual(calls, [["set_balancer_mode", "rotate", true, true, context.sessionSnapshot({})]]);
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

test("mute cancels a late voice immediately while preference writes stay ordered", async () => {
  const {context, errors} = setup();
  const calls = [];
  let releaseSound, releaseSave;
  const sound = new Promise(resolve => { releaseSound = resolve; });
  const saving = new Promise(resolve => { releaseSave = resolve; });
  context.mock = {
    arcade_voice: (_, cue) => { calls.push(cue); return cue === "stop" ? true : sound; },
    arcade_save: (index, enabled) => { calls.push([index,enabled]); return enabled ? saving : true; },
  };
  vm.runInContext("host=mock; fighter=1; saveArcade()", context);
  const loading = context.playCue("van","select");
  await Promise.resolve();
  const muted = vm.runInContext("soundOn=false; saveArcade()", context);
  await context.playCue("","stop");
  assert.deepEqual(calls, ["select", [1,true], "stop"]);
  releaseSound(false);
  releaseSave(true);
  await Promise.all([muted,loading]);
  assert.deepEqual(errors, []);
  assert.deepEqual(calls.at(-1), [1,false]);
});

test("a missing active voice is reported and the next cue still works", async () => {
  const {context, errors, calls} = setup(() => calls.length > 1);
  await context.playCue("van","select");
  await context.playCue("billy","probe");
  assert.deepEqual(errors,["Не удалось воспроизвести реплику"]);
  assert.equal(calls.length,2);
});

test("saving RU Relay refreshes the header and keeps both hop metrics", async () => {
  const status = {routing_profile:"ru_relay", connected:true, node_id:"a",
    relay_probe:{http204_ms:12}, active_probe:{http204_ms:70, jitter_ms:3}};
  const {context, calls, errors} = setup(() => ({ok:true, settings:{}, status}));
  const fields = {};
  context.document.getElementById = id => fields[id] ??= {classList:{toggle(){}}};
  for (const [id, value] of Object.entries({routingProfile:"ru_relay", relayNodeSelect:"r",
    relayChainMtu:"1400", relaySplitMode:"full_tunnel"})) fields[id] = {value};
  vm.runInContext("renderRoutingMode = renderServicesStrip = () => {}; withBusy = (_, fn) => fn();", context);
  context.bindPreferences();
  await fields.saveRoutingBtn.onclick({});
  assert.equal(calls[0][1].ru_relay.relay_node_id, "r");
  assert.match(fields.currentPing.title, /Relay: 12.*Exit: 70.*jitter 3/);
  assert.deepEqual(errors, []);
});

test("Kill Switch does not show success when an older service ignores it", async () => {
  const {context, calls, errors} = setup(() => ({ok:true, settings:{}}));
  const input = {checked:true};
  context.document.getElementById = id => id === "killSwitch" ? input : null;
  context.bindPreferences();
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
  context.document.getElementById = () => ({style:{}, classList:{toggle(){}}});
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
  assert.deepEqual(calls, [["set_balancer_mode","fastest",true,true,context.sessionSnapshot({connected:false})],
    ["connect",undefined],["connect",undefined]]);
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
  const {context, calls, fields} = automationUI(() => ({ok:true,settings:{auto_switch:{enabled:true,mode:"fastest"}}}));
  context.renderAuto();
  fields.asGames.value = "Game.exe\r\n\n PathOfExile.exe ";
  fields.asGameMode.checked = true;
  await context.saveAutoOptions();
  assert.equal(calls.length, 1);
  assert.equal(calls[0][0], "save_settings");
  const auto = calls[0][1].auto_switch;
  assert.equal("enabled" in auto, false);
  assert.equal("mode" in auto, false);
  assert.equal(auto.game_mode,true);
  assert.deepEqual([...auto.game_processes],["Game.exe","PathOfExile.exe"]);
});

function automationUI(reply, enabled = false) {
  const ui = setup(reply);
  const fields = {reqSvcChips:{replaceChildren(){}, querySelectorAll:()=>[]}};
  const view = fs.readFileSync(require.resolve("../skathi/src/arcade/SettingsPanel.vue"),"utf8");
  ui.context.document.getElementById = id => {
    if (id === "hero") return null;
    if (!fields[id]) {
      const match = view.match(new RegExp('id="' + id + '"[^>]+min="([0-9.]+)" max="([0-9.]+)"'));
      fields[id] = {classList:{toggle(){}}, closest:()=>({firstChild:{textContent:id}}),
        setAttribute(name,val){this[name] = val;},focus(){fields.focused=id;},
        min:match?.[1], max:match?.[2]};
    }
    return fields[id];
  };
  ui.context.document.querySelector = () => ({classList:{toggle(){}}});
  const auto = {mode:"fastest", enabled};
  ui.context.STATE.settings.auto_switch = {...auto};
  ui.context.STATE.status = {connected:true, balancer:auto};
  ui.context.showAutomation(auto);
  return {...ui,fields};
}

test("numeric and game errors focus the exact field and never save silently", async () => {
  const {context,calls,fields} = automationUI();
  context.renderAuto();
  for (const [id,val] of [["asInterval",""],["asCooldown","-1"],["asInterval","14"],["asFailCount","1.5"],
                         ["asMinSpeed","1001"],["asGames","C:\\PoE.exe"],["asGames",""]]) {
    context.resetAutoOptions();
    fields.asGameMode.checked = true;
    fields.asGames.value = "PoE.exe";
    fields[id].value = val;
    fields.focused = "";
    assert.equal(await context.saveAutoOptions(),false);
    assert.equal(fields.focused,id);
    assert.equal(fields[id]["aria-invalid"],"true");
  }
  assert.equal(calls.length,0);
});

test("valid zero thresholds survive saves, reverting preserves enabled and mode", async () => {
  const {context,calls,fields} = automationUI(() => ({ok:true, settings:{
    auto_switch:{cooldown_sec:0,min_speed_mbps:0,enabled:false,mode:"rotate"}
  }}),true);
  context.renderAuto();
  fields.asCooldown.value = fields.asMinSpeed.value = "0";
  assert.equal(await context.saveAutoOptions(),true);
  assert.equal(calls[0][1].auto_switch.cooldown_sec,0);
  assert.equal(calls[0][1].auto_switch.min_speed_mbps,0);
  fields.asCooldown.value = "19";
  context.resetAutoOptions();
  assert.equal(fields.asCooldown.value,"0");
  assert.equal(fields.asEnabled.checked,true);
  assert.equal(fields.asMode.value,"fastest");
  assert.equal(fields.saveAutoBtn.disabled,true);
});

test("slow saves retain newer edits and prevent duplicate requests", async () => {
  let reply;
  const {context,calls,fields} = automationUI(() => new Promise(resolve => {reply = resolve;}));
  context.renderAuto();
  fields.asInterval.value = "30";
  const request = context.saveAutoOptions();
  assert.equal(await context.saveAutoOptions(),false);
  fields.asInterval.value = "65";
  reply({ok:true,settings:{auto_switch:{interval_sec:30}}});
  assert.equal(await request,false);
  assert.equal(calls.length,1);
  assert.equal(fields.asInterval.value,"65");
  assert.equal(fields.saveAutoBtn.disabled,false);
  context.resetAutoOptions();
  assert.equal(fields.asInterval.value,"30");
});

test("offline settings save leaves the draft intact and retryable", async () => {
  const {context,fields,errors} = automationUI(() => { throw Error("offline"); });
  context.renderAuto();
  fields.asInterval.value = "59";
  assert.equal(await context.saveAutoOptions(),false);
  assert.equal(fields.asInterval.value,"59");
  assert.equal(fields.saveAutoBtn.disabled,false);
  assert.match(errors[0], /Нет ответа/);
});

test("initial settings render keeps live game hold and clock state", () => {
  const {context, fields} = automationUI(null, true);
  Object.assign(context.STATE.status.balancer, {game_hold:"Game.exe",check_in_sec:10});
  context.renderAuto();
  assert.match(fields.autoNotice.textContent, /Игра/);
  assert.equal(fields.compareClock.textContent, "пауза");
  vm.runInContext("updateClocks(clockStart + 2000)", context);
  assert.equal(fields.checkClock.textContent, "00:08");
});

test("quick connection immediately adopts daemon status", async () => {
  const settings = {enabled:true,mode:"fastest"};
  const status = {connected:true,balancer:{...settings,state:"checking"}};
  const {context,fields} = automationUI(() => ({ok:true,settings,status}));
  await context.connectByProfile();
  assert.equal(context.STATE.status,status);
  assert.equal(fields.asEnabled.checked,true);
  assert.match(fields.autoNotice.textContent,/Проверка/);
});

test("toggle saves only enabled once and waits for confirmation in both directions", async () => {
  for (const enabled of [true,false]) {
    const auto = {enabled,mode:"fastest"};
    const {context,fields,calls} = automationUI(() => ({
      ok:true,settings:{auto_switch:auto},status:{connected:true,balancer:auto}
    }), !enabled);
    fields.asEnabled.checked = enabled;
    const pending = context.changeAutomation(fields.asEnabled);
    assert.equal(fields.asEnabled.disabled,true);
    await Promise.all([pending,context.changeAutomation(fields.asEnabled)]);
    assert.deepEqual(JSON.parse(JSON.stringify(calls)),[["save_settings",{auto_switch:{enabled}}]]);
    assert.equal(fields.asEnabled.disabled,false);
    assert.equal(fields.asEnabled.checked,enabled);
    assert.equal(context.STATE.status.balancer.enabled,enabled);
  }
});

test("toggle reverts on rejected, inconsistent or missing confirmation", async () => {
  for (const reply of [()=>({ok:false}),()=>({ok:true,settings:{auto_switch:{enabled:true}},
    status:{balancer:{enabled:false}}}),()=>{throw Error("offline")}]) {
    const {context,fields,errors} = automationUI(reply);
    fields.asEnabled.checked = true;
    await context.changeAutomation(fields.asEnabled);
    assert.equal(fields.asEnabled.checked,false);
    assert.equal(fields.asEnabled.disabled,false);
    assert.equal(errors.length,1);
  }
});

test("main button cancels by search id only after confirmation, without toggling VPN", async () => {
  const {context,calls} = setup(() => ({ok:true,status:{connected:true,balancer:{enabled:true}}}));
  const search = {id:42,mode:"fastest",source:"ui.connect",stage:"final",count:4,total:10};
  context.STATE.status = {connected:true,balancer:{enabled:true,search}};
  context.confirmAction = async () => false;
  await context.toggleMainConnection();
  assert.equal(calls.length,0);
  context.confirmAction = async () => true;
  await context.toggleMainConnection();
  assert.deepEqual(calls,[["cancel_search",42]]);
  assert.equal(context.STATE.status.connected,true);
});

test("cancel dialog for old search cannot cancel its replacement", async () => {
  const {context,calls} = setup(() => ({}));
  const balancer = {enabled:true,search:{id:3,stage:"search",source:"ui.group"}};
  context.STATE.status = {connected:false,balancer};
  context.confirmAction = async () => {
    balancer.search = {...balancer.search,id:4};
    return true;
  };
  await context.toggleMainConnection();
  assert.deepEqual(calls,[]);
});

test("group uses the daemon without cached probes or changing fighter preferences", async () => {
  const {context,calls} = setup(() => ({ok:true,status:{connected:false,balancer:{
    mode:"manual",enabled:false,search:{id:5,mode:"fastest",source:"ui.group",stage:"queued"}}}}));
  context.STATE.settings.auto_switch = {mode:"manual",enabled:false};
  await context.connectByProfile("My group");
  assert.deepEqual(calls,[["search_group","My group",context.sessionSnapshot({})]]);
  assert.equal(context.STATE.settings.auto_switch.mode,"manual");
  assert.equal(context.STATE.status.balancer.search.id,5);
});

test("hero shows live stages and locks cancel once connection starts", () => {
  const {context} = setup(() => ({}));
  const fields = {};
  context.document.getElementById = id => fields[id] ??= {classList:{toggle(){}}};
  const search = {id:7,stage:"search",total:10,mode:"fastest",source:"ui.connect"};
  context.STATE.status = {connected:false,balancer:{mode:"fastest",enabled:true,search}};
  vm.runInContext("renderServicesStrip=()=>{}; renderHero()",context);
  assert.match(fields.statusLabel.textContent,/отбор из 10/);
  assert.equal(fields.actionText.textContent,"Отменить поиск");
  Object.assign(search,{stage:"final",count:4});
  context.renderHero();
  assert.match(fields.statusLabel.textContent,/финальная проверка · 4 из 10/);
  Object.assign(search,{stage:"connecting",target:"Test server"});
  context.renderHero();
  assert.equal(fields.connectBtn.disabled,false);
  assert.equal(fields.actionText.textContent,"Отменить");
  assert.match(fields.statusLabel.textContent,/Подключение · Test server/);
});

function updateClient(guardian = {}) {
  const {context, calls, errors} = setup(() => ({}));
  const fields = {};
  context.document.getElementById = id => fields[id] ??= {
    style:{}, setAttribute(){},
    classList:{
      add(name){ if (name === "hidden") fields[id].hidden = true; },
      remove(name){ if (name === "hidden") fields[id].hidden = false; },
      toggle(name, flag){ if (name === "hidden") fields[id].hidden = flag; }
    }
  };
  context.setTimeout = fn => fn();
  context.api = {
    check_update:async () => ({ok:true,available:true,latest:"2.13.9",guardian,
      asset_url:"archive",sha256_url:"checksum",download_only:!!guardian.reason}),
    download_update:async version => { calls.push(["download", version]); return {ok:true}; },
    get_update_progress:async () => ({progress:{state:"ready",version:"2.13.9"}}),
    apply_update:async version => { calls.push(["apply", version]); return {ok:true}; },
    quit_for_update:()=>calls.push(["quit"])
  };
  vm.runInContext("host = api",context);
  return {context, fields, calls, errors};
}

test("game before first balancer tick hides install and still permits download", async () => {
  const {context,fields,calls} = updateClient({game:"PoE",reason:"Установка отложена"});
  await context.checkUpdate();
  assert.equal(fields.downloadOnlyBtn.hidden,false);
  assert.equal(fields.downloadUpdateBtn.hidden,true);
  await context.runUpdate(false);
  assert.deepEqual(calls,[]);
});

test("download-only remains safe when the game closes mid-download or is absent", async () => {
  for (const reason of ["Game running",""]) {
    const {context,fields,calls} = updateClient({reason});
    await context.checkUpdate();
    const task = context.runUpdate(true);
    context.STATE.guardian.reason = "";
    await Promise.all([task, context.runUpdate(false)]);
    assert.deepEqual(calls,[["download","2.13.9"]]);
    assert.equal(fields.downloadOnlyBtn.hidden,true);
    assert.equal(fields.downloadUpdateBtn.textContent,"Установить и перезапустить");
    assert.equal(fields.downloadUpdateBtn.disabled,false);
    await context.runUpdate(false);
    assert.deepEqual(calls,[["download","2.13.9"],["apply","2.13.9"],["quit"]]);
  }
});

test("reconnecting to the same server mid-download requires a new install click", async () => {
  const {context, fields, calls} = updateClient();
  context.STATE.status = {connected:true,node_id:"same",connected_since:42,session_id:"first"};
  await context.checkUpdate();
  const task = context.runUpdate(false);
  context.STATE.status.session_id = "second";
  await task;
  assert.deepEqual(calls, [["download","2.13.9"]]);
  assert.equal(fields.downloadUpdateBtn.textContent, "Установить и перезапустить");
  context.api.apply_update = async (_, expected) => {
    calls.push(["install",expected.session_id]);
    return {ok:true};
  };
  await context.runUpdate(false);
  assert.deepEqual(calls, [["download","2.13.9"],["install","second"],["quit"]]);
});

test("daemon hold during staging never quits the client", async () => {
  const {context,fields,calls} = updateClient({ready_version:"2.13.9"});
  context.api.apply_update = async () => ({ok:false,deferred:true,reason:"Game running"});
  await context.checkUpdate();
  await context.runUpdate(false);
  assert.deepEqual(calls,[]);
  assert.match(fields.packageStatus.textContent,/Game running/);
  assert.equal(fields.downloadUpdateBtn.hidden,true);
  assert.equal(fields.downloadUpdateBtn.disabled,false);
});

test("a stale ZIP cannot substitute another version at install time", async () => {
  const {context,calls,errors,fields} = updateClient({ready_version:"2.13.8"});
  context.api.get_update_progress = async () => ({progress:{state:"ready",version:"2.13.8"}});
  await context.checkUpdate();
  assert.equal(fields.watchUpdate.hidden,true);
  await context.runUpdate(false);
  assert.deepEqual(calls,[["download","2.13.9"]]);
  assert.match(errors[0],/Версия изменилась/);
  assert.equal(fields.updateProgress.hidden,true);
});

test("missing status releases both update actions without installing", async () => {
  const {context,calls,fields,errors} = updateClient();
  context.api.get_update_progress = async () => ({ok:false});
  await context.checkUpdate();
  await context.runUpdate(false);
  assert.deepEqual(calls,[["download","2.13.9"]]);
  assert.equal(fields.downloadOnlyBtn.disabled,false);
  assert.equal(fields.downloadUpdateBtn.disabled,false);
  assert.match(errors[0],/Нет данных/);
});

test("verified archive waits for game exit and still needs an explicit click", () => {
  const {context,calls} = setup(() => ({}));
  const fields = {};
  context.document.getElementById = id => fields[id] ??= {
    classList:{toggle(name,hidden){if(name==="hidden") fields[id].hidden=hidden;}}};
  context.STATE.status = {balancer:{enabled:false}};
  context.STATE.guardian = {game:"Path of Exile 2 (PathOfExileSteam.exe)",ready_version:"2.13.9",
    reason:"Установка отложена до выхода из игры · PathOfExileSteam.exe"};
  context.renderGuardian();
  assert.match(fields.guardianStatus.textContent,/Path of Exile 2.*Установка на паузе/);
  assert.match(fields.packageStatus.textContent,/2.13.9.*SHA-256.*отложена/);
  assert.equal(fields.downloadUpdateBtn.hidden,true);
  assert.equal(fields.updateProgress.hidden,true);
  assert.match(fields.watchUpdate.textContent,/отложено/);
  assert.equal(fields.watchGame.hidden,false);
  context.STATE.guardian = {game:"",reason:"",ready_version:"2.13.9"};
  context.renderGuardian();
  assert.equal(fields.guardianStatus.hidden,true);
  assert.match(fields.packageStatus.textContent,/Готов к установке/);
  assert.equal(fields.downloadUpdateBtn.hidden,false);
  assert.equal(fields.downloadUpdateBtn.textContent,"Установить и перезапустить");
  assert.deepEqual(calls,[]);
});

test("connection source is independent of the current fighter and disappears offline", () => {
  const {context} = setup(() => ({}));
  const fields = {};
  context.document.getElementById = id => fields[id] ??= {classList:{toggle(){}}};
  context.STATE.status = {connected:true,node_id:"a",connection_source:"ui.server",
    balancer:{enabled:true,mode:"rotate"}};
  vm.runInContext("renderServicesStrip=()=>{}; renderHero()",context);
  assert.match(fields.statusLabel.textContent,/Вручную/);
  context.STATE.status.connection_source = "balancer.fastest";
  context.renderHero();
  assert.match(fields.statusLabel.textContent,/Авто · Билли/);
  assert.match(fields.connectionSource.textContent,/Билли/);
  context.STATE.status.connected = false;
  context.renderHero();
  assert.equal(fields.connectionSource.textContent,"");
  assert.doesNotMatch(fields.statusLabel.textContent,/Билли/);
});

test("game protection allows cancelling both manual actions without touching the daemon", async () => {
  const {context,calls} = setup(() => ({}));
  context.STATE.status = {connected:true,node_id:"a"};
  context.STATE.guardian = {game:"Path of Exile 2"};
  const labels = [];
  context.confirmAction = async (_,label) => { labels.push(label); return false; };
  await context.changeConnection("b");
  await context.toggleMainConnection();
  assert.deepEqual(labels,["Сменить сервер","Отключить VPN"]);
  assert.deepEqual(calls,[]);
});

test("a stale game prompt cannot toggle a disconnected tunnel back on", async () => {
  const {context,calls} = setup(() => ({}));
  context.STATE.status = {connected:true,node_id:"a",balancer:{game_hold:"PoE"}};
  context.confirmAction = async () => { context.STATE.status.connected = false; return true; };
  await context.toggleMainConnection();
  assert.deepEqual(calls,[]);
});

test("group action confirms, respects a competing search and only sends the chosen group", async () => {
  const {context,calls} = setup(() => ({ok:true}));
  context.STATE.status = {connected:true,balancer:{}};
  context.confirmAction = async () => false;
  await context.requestGroupConnection("EU");
  context.confirmAction = async () => { context.STATE.status.balancer.search = {}; return true; };
  await context.requestGroupConnection("EU");
  assert.deepEqual(calls,[]);
  context.STATE.status.balancer.search = null;
  context.confirmAction = async () => { context.STATE.status.node_id = "other"; return true; };
  await context.requestGroupConnection("EU");
  assert.deepEqual(calls,[]);
  context.confirmAction = async () => { context.STATE.status.session_id = "new"; return true; };
  await context.requestGroupConnection("EU");
  assert.deepEqual(calls,[]);
  context.confirmAction = async () => true;
  await context.requestGroupConnection("DE");
  assert.deepEqual(calls,[["search_group","DE",context.sessionSnapshot({connected:true,node_id:"other",session_id:"new"})]]);
});

test("server strip counts down locally and distinguishes game hold from disabled auto", () => {
  const {context,calls} = setup(() => ({}));
  const fields = {};
  context.document.getElementById = id => fields[id] ??= {classList:{toggle(){}}};
  const balancer = {enabled:true,mode:"fastest",check_in_sec:37,compare_in_sec:272};
  context.STATE.status = {connected:true,balancer};
  context.updateClocks(1000);
  context.updateClocks(3000);
  assert.match(fields.watchTime.textContent,/00:35.*04:30/);
  balancer.game_hold = "PoE";
  context.updateClocks(4000);
  assert.match(fields.watchTime.textContent,/на паузе/);
  balancer.enabled = false;
  context.updateClocks(5000);
  assert.equal(fields.watchProfile.textContent,"Авто выкл");
  assert.deepEqual(calls,[]);
});

test("settings subpages expose one pressed button and preserve input values", () => {
  const {context} = setup(() => ({}));
  const fields = {"tab-auto":{scrollTop:35}};
  const buttons = ["balanceDeck","generalDeck","updateCard"].map(settings => {
    fields[settings] = {value:123,classList:{toggle(_,hidden){fields[settings].hidden = hidden;}}};
    return {dataset:{settings},setAttribute(_,v){this.pressed=v;}};
  });
  context.document.getElementById = id => fields[id] ??= {};
  context.document.querySelectorAll = () => buttons;
  context.bindSettingsNav();
  buttons[2].onclick();
  assert.deepEqual(buttons.map(b=>b.pressed),["false","false","true"]);
  assert.equal(fields["tab-auto"].scrollTop,0);
  assert.equal(fields.updateCard.hidden,false);
  buttons[0].onclick();
  assert.equal(fields.balanceDeck.value,123);
  assert.equal(fields.updateCard.hidden,true);
});

test("subscription links never show provider credentials, paths or query strings", () => {
  const {context} = setup(() => ({}));
  context.URL = URL;
  assert.equal(context.maskSubUrl("https://user:secret@example.test/token-in-path?key=private"),"https://example.test/…");
  assert.equal(context.maskSubUrl("invalid-private-link"),"Ссылка скрыта");
  assert.equal(context.subscriptionDiff({added:0,removed:0,updated:0}),"Без изменений");
});

test("scheduled subscription changes refresh the list once even when disconnected", async () => {
  const {context,calls} = setup(() => ({}));
  const status = {connected:false};
  context.STATE.status = status;
  context.STATE.catalog_revision = 0;
  context.STATE.initialized = true;
  context.api = {
    get_status:async () => ({ok:true,status,catalog_revision:1}),
    get_nodes:async () => {
      calls.push("nodes");
      return {ok:true,nodes:[{id:"b"}],subs:[{name:"New"}],catalog_revision:1};
    }
  };
  vm.runInContext("host=api;renderHero=renderGeo=renderNodes=renderSubs=()=>{}",context);
  await context.pollStatus();
  await context.pollStatus();
  assert.equal(context.STATE.nodes[0].id,"b");
  assert.equal(context.STATE.subs[0].name,"New");
  assert.deepEqual(calls,["nodes"]);
});

test("cancelling a refresh during the game leaves all subscriptions alone", async () => {
  const {context,calls} = setup(() => ({}));
  context.STATE.status = {connected:true};
  context.STATE.guardian = {game:"PoE"};
  context.confirmAction = async () => false;
  await context.refreshSubscriptions("EU");
  await context.refreshSubscriptions();
  assert.deepEqual(calls,[]);
});

test("manual refresh confirms the exact game and connection before sending the request", async () => {
  const {context,calls,errors} = setup(() => ({ok:true}));
  context.STATE.status = {connected:true,node_id:"a",session_id:"before",connected_since:10};
  context.STATE.guardian = {game:"PoE"};
  context.confirmAction = async () => {
    context.STATE.status.session_id = "after";
    return true;
  };
  await context.refreshSubscriptions("EU");
  assert.deepEqual(calls,[]);
  assert.match(errors[0], /изменилось/);
  context.confirmAction = async () => true;
  await context.refreshSubscriptions("EU");
  const expected = context.sessionSnapshot(context.STATE.status);
  expected.game = "PoE";
  assert.deepEqual(calls,[["refresh_group","EU",expected]]);
});

test("game protection distinguishes a held update from an actual balancer pause", () => {
  const {context} = setup(() => ({}));
  const fields = {};
  context.document.getElementById = id => fields[id] ??= {classList:{toggle(){}}};
  context.STATE.guardian = {game:"PoE",reason:"Установка отложена"};
  const balancer = {enabled:true,mode:"fastest",game_mode:false};
  context.STATE.status = {connected:true,node_id:"a",balancer};
  vm.runInContext("renderServicesStrip=()=>{};renderHero()",context);
  assert.match(fields.guardianStatus.textContent,/Установка на паузе/);
  assert.match(fields.gameStatus.textContent,/Смена сервера разрешена/);
  Object.assign(balancer,{game_mode:true,game_hold:"PoE",compare_after_game:true});
  context.renderHero();
  assert.match(fields.guardianStatus.textContent,/Смена на паузе/);
  assert.match(fields.gameStatus.textContent,/Билли сравнит/);
});

test("game prompt is bound to the exact session, even on the same server", async () => {
  const {context} = setup(() => ({}));
  context.STATE.status = {connected:true,node_id:"a",connected_since:10};
  context.STATE.guardian = {game:"PoE"};
  context.confirmAction = async () => { context.STATE.status.connected_since = 20; return true; };
  assert.equal(await context.confirmGameChange("Применить правило"),false);
});

test("confirmation focuses cancel and restores focus when dismissed", async () => {
  const {context} = setup(() => ({}));
  const fields = {};
  context.document.activeElement = {focus(){fields.focused="owner";}};
  context.document.getElementById = id => fields[id] ??= {
    classList:{add(){},remove(){}},focus(){fields.focused=id;}
  };
  const choice = context.confirmAction("Confirm");
  assert.equal(fields.focused,"confirmCancelBtn");
  context.closeConfirmModal();
  assert.equal(await choice,false);
  assert.equal(fields.focused,"owner");
});

function trayHarness(reply) {
  const {context,calls} = setup(() => ({}));
  const app = fs.readFileSync(require.resolve("../skathi/src/App.vue"),"utf8");
  const tray = app.slice(app.indexOf("let trayActionBusy"),app.indexOf("function renderTray("));
  const {stripTypeScriptTypes} = require("node:module");
  Object.assign(context,{
    isRecord:v => v && typeof v === "object", lastConnected:true,
    showMainWindow:()=>calls.push("show"), app:{quit:()=>calls.push("quit")},
    daemonCall:async (method,path,body)=>{
      if (method === "POST") calls.push([path,body.expected?.node_id]);
      return reply(method);
    }
  });
  vm.runInContext(stripTypeScriptTypes(tray),context);
  return {context,calls};
}

test("deleting an active relay explicitly warns about VPN and Kill Switch", async () => {
  const {context} = setup(() => ({}));
  context.STATE.status = {connected:true, session_id:"abc", node_id:"a", relay_node_id:"r", kill_switch_active:true};
  let prompt;
  context.confirmAction = async (text,label) => { prompt = [text,label]; return false; };
  assert.equal(await context.confirmRemoval("Удалить?", ["b", "r"]), null);
  assert.match(prompt[0], /Kill Switch/);
  assert.match(prompt[1], /отключить VPN/);
  await context.confirmRemoval("Удалить?", ["b"]);
  assert.deepEqual(prompt, ["Удалить?", "Удалить"]);
});

test("a delayed status refresh cannot replace a newer catalog", async () => {
  const {context} = setup(() => ({}));
  context.STATE.status = {connected:false};
  context.STATE.initialized = true;
  vm.runInContext("renderHero=renderGeo=renderNodes=renderSubs=()=>{}",context);
  vm.runInContext("host={get_status: mockStatus, get_nodes: mockNodes}", Object.assign(context,{
    mockStatus:async () => ({ok:true,status:{connected:false},catalog_revision:1}),
    mockNodes:async () => {
      context.STATE.nodes = [{id:"new"}];
      return {ok:true,nodes:[{id:"stale"}]};
    },
  }));
  await context.pollStatus();
  assert.equal(context.STATE.nodes[0].id, "new");
});

test("tray exit and disconnect ask before dropping an active game", async () => {
  const {context,calls} = trayHarness(()=>({ok:true,status:{connected:true,node_id:"a"},guardian:{game:"PoE"}}));
  context.confirmAction = async () => false;
  await context.trayAction(true,true);
  await context.trayAction(false,true);
  assert.deepEqual(calls,["show","show"]);
  context.confirmAction = async () => true;
  await context.trayAction(true,true);
  assert.deepEqual(calls.slice(-2),[["/api/shutdown","a"],"quit"]);
});

test("tray aborts on a changed session and never quits after a conflict", async () => {
  const {context,calls} = trayHarness(method=>method === "GET"
    ? {ok:true,status:{connected:true,node_id:"b"}} : {ok:false,conflict:true});
  await context.trayAction(false,false);
  await context.trayAction(true,true);
  assert.deepEqual(calls,["show",["/api/shutdown","b"],"show"]);
});
