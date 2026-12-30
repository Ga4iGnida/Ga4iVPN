// All data and API calls live in this page. Never read a profile, token or clipboard.
const services = ["gpt", "gemini", "deepseek", "youtube", "steam"].map((id, i) => ({
  id, name:["GPT","Gemini","DeepSeek","YouTube","Steam"][i], ms: [98, 79, 120, 74, 67][i], ok:true,
}));
const nodes = ["Хельсинки", "Стокгольм", "Мюнхен", "Прага", "Варшава", "Амстердам", "Париж",
  "Таллин", "Осло", "Милан"].map((name, i) => ({
  id:"node" + i, name, server:"edge-" + (i + 1) + ".example.org", server_port:443,
  group:i < 6 ? "Основные" : "Резерв", engine:i % 3 === 1 ? "xray" : "sing-box",
  protocol:["Hysteria2", "VLESS", "Trojan"][i % 3], transport:["UDP", "WS", "TCP"][i % 3],
  supports_singbox:true, supports_xray:i % 3 !== 0,
  probe:{checked_at:1,http204_ok:true,http204_ms:48 + i * 7,jitter_ms:3,
    speed_mbps:18.9 - i,services,stability:{samples_24h:10,success_rate_24h:100 - i}},
}));
const auto = {enabled:true,mode:"fastest",game_mode:true,game_processes:["PathOfExile.exe", "PathOfExileSteam.exe"],
  require_services:["gpt", "gemini"],interval_sec:45,compare_interval_sec:300};
const now = Math.floor(Date.now()/1000);
const sample = {
  ok:true, version:"2.13.9", nodes, subs:[], logs:["Служба готова", "Проверка соединения пройдена"],
  balancerLogs:[
    "[2025-01-01 19:58:02] Balancer · #7 · Начат поиск · fastest · source=watchdog",
    "[2025-01-01 19:58:03] Balancer · #7 · Билли · плановый поиск · из 10 серверов прошли отбор 9",
    "[2025-01-01 19:58:03] Balancer · #7 · Билли · отбор · Стокгольм 55 мс (±2), Мюнхен 62 мс (±3), Прага 69 мс (±4)",
    "[2025-01-01 19:58:07] Balancer · #7 · Билли · финал · текущий 48 мс · 18.9 Mbps, Стокгольм 55 мс · 17.9 Mbps, Мюнхен 62 мс · 16.9 Mbps, Прага 69 мс · 15.9 Mbps",
    "[2025-01-01 19:58:08] Balancer · #7 · fastest · плановый поиск · серверов 10 · текущий Хельсинки (48 мс · 18.9 Mbps) · альтернатива Стокгольм (55 мс · 17.9 Mbps) · остаёмся",
  ],
  updatesLogs:["2025-01-01 19:51:50 2.13.9 · ZIP скачан · SHA-256 OK",
    "2025-01-01 19:52:30 INFO Готово. Ga4iVPN 2.13.9 запущен."],
  split_tun:{enabled:true,mode:"blacklist",domain_suffix:["example.org"]}, catalog_revision:0,
  settings:{services, auto_switch:auto, routing_profile:"ru_direct",ru_relay:{relay_node_id:"node1",chain_mtu:1400},
    sing_box_path:"C:\\Demo\\Ga4iVPN\\deps\\sing-box.exe",xray_path:"C:\\Demo\\Ga4iVPN\\deps\\xray.exe",
    tun_interface:"ga4ivpn-tun"},
  guardian:{}, probe_service_up:true,
  status:{
    node_id:nodes[0].id, node_name:nodes[0].name, connected:true, engine:"sing-box", is_admin:true,
    connected_since:now - 1739, session_id:"fixture", connection_source:"balancer.fastest", active_probe:nodes[0].probe,
    balancer:{...auto,state:"healthy",check_in_sec:39,compare_in_sec:187,history:[
      {ts:now-113, text:"Билли сравнил 10 серверов"},
      {ts:now-112, text:"Оставлен Хельсинки · 48 мс"},
      {ts:now-6, text:"Проверка связи · HTTP 204 за 48 мс"},
    ]},
  },
};
const calls = [];
const mockHost = {
  arcade_preferences:async () => ({intro_seen:!sessionStorage.showIntro,sound:false,linked:true, fighter:2}),
  arcade_save:async () => true,
  arcade_voice:async (_, cue) => cue === "stop",
  arcade_volume:() => {},
  get_bootstrap:async () => structuredClone(sample),
  get_status:async () => structuredClone(sample),
  get_nodes:async () => structuredClone(sample),
  get_logs:async view => ({ok:true,logs:[...(sample[view + "Logs"] || sample.logs)]}),
  get_connections:async () => ({available:true, connections:[]}),
  is_window_hidden:() => false,
  check_update:async () => ({ok:true,current:sample.version,available:false}),
  run_balancer:async (connect, expected) => {
    calls.push({connect, expected});
    return structuredClone(sample);
  },
  save_settings:async patch => {
    calls.push(structuredClone(patch));
    if (patch.auto_switch) {
      Object.assign(sample.status.balancer,patch.auto_switch);
      Object.assign(sample.settings.auto_switch,patch.auto_switch);
    }
    return structuredClone(sample);
  },
  save_split_tun:async (draft, expected) => {
    calls.push({draft, expected});
    sample.split_tun = structuredClone(draft);
    return structuredClone(sample);
  },
  import_input:async () => {
    nodes.push({...nodes[0],id:"new",name:"Хельсинки",group:"Импорт",role:"relay"});
    sample.catalog_revision++;
    return structuredClone({...sample,group:"Импорт",added:1,total_parsed:1});
  },
  probe_node:async id => {
    calls.push({probe:id});
    return structuredClone(sample);
  },
};
window.qa = {sample,calls,mockHost};
window.ready = mount(mockHost).then(timer => {
  clearInterval(timer); // tests advance status explicitly
  return document.fonts.ready;
}).then(() => true);
