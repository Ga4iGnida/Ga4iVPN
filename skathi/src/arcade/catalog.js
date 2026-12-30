import { connectByProfile } from "./connection.js";
import {
  $,
  box,
  confirmAction,
  element,
  maskSubUrl,
  pingClass,
  sameSession,
  sessionSnapshot,
  toast
} from "./controls.js";
import { switchPanel } from "./navigation.js";
import { renderRelayOptions } from "./routing.js";
import { STATE, host, openTab } from "./state.js";
import { renderHero } from "./status.js";

/**
 * @returns {void} Reconcile the list while preserving selection and scroll.
 */
function renderNodes() {
  if (openTab === "split") renderRelayOptions();
  const wrap = $("nodesList");
  const q = STATE.search.trim().toLowerCase();
  const filtered = STATE.nodes.filter(n =>
    !q ||
    n.name.toLowerCase().includes(q) ||
    (n.group || "").toLowerCase().includes(q) ||
    (n.server || "").toLowerCase().includes(q) ||
    (n.protocol || "").toLowerCase().includes(q)
  );

  document.getElementById("count").textContent = q ? filtered.length + " / " + STATE.nodes.length : filtered.length;
  $("expandAllBtn").textContent = STATE.collapsedGroups.size ? "Развернуть группы" : "Свернуть группы";
  renderHero();
  if (!filtered.length) {
    if (STATE.nodes.length) {
      wrap.replaceChildren(box("card", [element("span", "hint", "Совпадений нет. Измените запрос или очистите поиск.")]));
      return;
    }
    const pasteBtn = element("button", "btn btn-gold", "Вставить из буфера и подключиться");
    const openImpBtn = element("button", "btn", "Открыть вкладку «Импорт»");
    pasteBtn.onclick = async () => {
      const expected = sessionSnapshot(STATE.status);
      if (typeof navigator?.clipboard?.readText !== "function") {
        switchPanel("import");
        return toast("Вставьте ссылку вручную во вкладке «Импорт»");
      }
      let clip = "";
      try { clip = (await navigator.clipboard.readText() || "").trim(); } catch {}
      if (!clip) {
        switchPanel("import");
        return toast("Буфер обмена пуст — вставьте ссылку подписки или ключ", true);
      }
      pasteBtn.disabled = true;
      try {
        const res = await host.import_input(clip, "", expected);
        if (!res.ok) {
          switchPanel("import");
          $("importText").value = clip;
          return toast(res.error || "Не удалось распознать ссылку из буфера", true);
        }
        STATE.nodes = res.nodes;
        STATE.subs = res.subs;
        if (res.status) STATE.status = res.status;
        renderNodes();
        renderSubs();
        if (!res.added) return toast("Новых серверов нет");
        if (!sameSession(expected)) return toast("Серверы добавлены. Текущее подключение сохранено.");
        toast(`Добавлено ${res.added} серверов — подбираю лучший…`);
        await connectByProfile(null, expected);
      } finally {
        pasteBtn.disabled = false;
      }
    };
    openImpBtn.onclick = () => switchPanel("import");
    wrap.replaceChildren(box("card onboard", [
      element("h2", "", "Добро пожаловать в Ga4iVPN"),
      element("p", "hint", "Ga4iVPN — клиент для ваших VPN-подписок и ключей. Скопируйте ссылку подписки от провайдера и нажмите кнопку ниже: клиент сам добавит серверы и выберет самый быстрый рабочий."),
      box("row", [pasteBtn, openImpBtn]),
    ]));
    return;
  }

  const groups = new Map();
  for (const n of filtered) {
    const g = n.group || "Imported";
    if (!groups.has(g)) groups.set(g, []);
    groups.get(g).push(n);
  }

  const activeId = (STATE.status || {}).node_id;
  const connected = STATE.daemonUp && !!STATE.status?.connected;

  const sections = [];
  for (const [gname, items] of groups.entries()) {
    const isCollapsed = STATE.collapsedGroups.has(gname);
    const sorted = isCollapsed ? [] : items;
    const mode = STATE.groupSort[gname] || STATE.globalSort || "none";
    if (mode === "asc" || mode === "desc") {
      sorted.sort((a, b) => {
        const am = typeof a.probe?.http204_ms === "number" ? a.probe.http204_ms : (mode === "asc" ? 999999 : -1);
        const bm = typeof b.probe?.http204_ms === "number" ? b.probe.http204_ms : (mode === "asc" ? 999999 : -1);
        return mode === "asc" ? am - bm : bm - am;
      });
    }
    const sortHint = mode === "asc" ? " · ↑ ms" : (mode === "desc" ? " · ↓ ms" : "");
    const rows = sorted.map(n => {
      const p = n.probe || {};
      const ms = p.http204_ms;
      const isSelected = n.id === activeId;
      const dotCls = isSelected && connected ? "on" : (typeof ms === "number" ? "ok" : (p.checked_at ? "dead" : ""));
      const pingText = typeof ms === "number" ? `${ms} мс` : (p.checked_at ? "Сбой" : "—");
      const pingCls = typeof ms === "number" ? pingClass(ms) : (p.checked_at ? "ping-bad" : "ping-none");
      const bars = typeof ms === "number" ? Math.max(1, Math.min(9, Math.round(9 - ms/70))) : 0;
      const addr = n.server + ":" + (n.server_port || "");
      const meter = element("span", "meter");
      meter.style.setProperty("--bars", String(bars));
      const stab = p.stability || {};
      const uptime = typeof stab.success_rate_24h === "number" && (stab.samples_24h || 0) >= 2
        ? Math.round(stab.success_rate_24h) + "%" : "—";
      const speed = typeof p.speed_mbps === "number" ? p.speed_mbps.toFixed(2) : "—";
      const pingDetails = [
        "HTTP 204",
        ...(typeof stab.success_rate_24h === "number" ? [`пробы 24ч: ${stab.success_rate_24h}%` + (typeof stab.avg_ms_24h === "number" ? ` (${stab.avg_ms_24h} мс)` : "")] : []),
        ...(typeof stab.success_rate_7d === "number" ? [`пробы 7д: ${stab.success_rate_7d}%` + (typeof stab.avg_ms_7d === "number" ? ` (${stab.avg_ms_7d} мс)` : "")] : []),
      ];
      const roleTag = n.role === "relay" ? " [RELAY]" : (n.role === "exit" ? " [EXIT]" : "");
      const svcs = Array.isArray(p.services) ? p.services : [];
      const ok = svcs.filter(s => s?.ok).length;
      const serviceLabel = svcs.length ? ok + "/" + svcs.length : "—";
      const serviceStyle = !svcs.length ? "" : ok === svcs.length ? " good" : " partial";
      if (p.perf_score > 0) pingDetails.push("Оценка " + p.perf_score);
      if (speed !== "—") pingDetails.push(speed + " Мбит/с");
      const pingTip = pingDetails.join(" · ");
      return box("happ-row" + (isSelected ? " selected" : ""), [
        box("row-title", [
          element("span", "dot " + dotCls, isSelected ? "▶" : ""),
          element("span", "row-name", n.name + roleTag),
        ]),
        element("div", "row-addr", addr, {title:addr}),
        element("span", "engine", n.engine),
        element("span", "protocol", n.protocol + " ", {title:[n.protocol, n.transport].filter(Boolean).join(" ")}, [element("small", "", n.transport)]),
        element("span", "speedCell", speed, {title:pingTip}),
        element("span", "serviceCell" + serviceStyle, serviceLabel, {title:"Доступность сервисов"}),
        box("row-ping " + pingCls, [meter, element("span", "", pingText)], {title:pingTip}),
        element("span", "uptimeCell", uptime, {title:pingTip}),
        box("row-actions", [
          element("button", "", "↻", {"data-act":"probe","data-id":n.id,title:"Пинг и пять сервисов","aria-label":"Проверить " + n.name}),
          element("button", "", "•••", {"data-act":"options","data-id":n.id,title:"Действия с сервером","aria-label":"Действия с сервером " + n.name})
        ])
      ], {"data-id":n.id, tabindex:0, role:"button", title:n.name + roleTag + " · Подключиться вручную"});
    });
    const toggle = element("button", "toggle-group", (isCollapsed ? "▸ " : "▾ ") + gname,
      {"aria-expanded":!isCollapsed}, [element("span", "cnt", "(" + items.length + ")" + sortHint)]);
    sections.push(box("happ-group" + (isCollapsed ? " collapsed" : ""), [
      box("group-header", [toggle,
        element("button", "group-fast", "Подключить лучший", {title:"Сравнить всю группу и подключиться к самому быстрому серверу"}),
        element("button", "more", "•••", {title:"Меню группы"})]),
      box("group-rows", rows)
    ], {"data-group":gname}));
  }

  const focused = document.activeElement;
  const rowId = focused?.closest?.(".happ-row")?.dataset.id;
  const groupName = focused?.closest?.(".happ-group")?.dataset.group;
  wrap.replaceChildren(...sections);
  if (rowId) {
    const row = wrap.querySelector(`.happ-row[data-id="${CSS.escape(rowId)}"]`);
    const action = focused.dataset.act;
    (action ? row?.querySelector(`[data-act="${CSS.escape(action)}"]`) : row)?.focus({preventScroll:true});
  } else if (groupName) {
    const group = sections.find(section => section.dataset.group === groupName);
    const selector = focused.matches(".more") ? ".more" : focused.matches(".group-fast") ? ".group-fast" : ".toggle-group";
    group?.querySelector(selector)?.focus({preventScroll:true});
  }
}

function subscriptionDiff(diff) {
  if (!diff || !(diff.added || diff.removed || diff.updated)) return "Без изменений";
  return "+" + (diff.added || 0) + " добавлено · −" + (diff.removed || 0) + " удалено · " +
    (diff.updated || 0) + " изменено";
}

function renderSubs() {
  const wrap = $("subsList");
  $("refreshSubsBtn").classList.toggle("hidden", !STATE.subs.length);
  if (!STATE.subs.length) {
    wrap.replaceChildren(element("span","hint","Пока нет подписок."));
    return;
  }
  wrap.replaceChildren(...STATE.subs.map(s => {
    const title = element("b", "", s.name);
    const meta = box("sub-meta", [title, element("span", "hint", "Серверов " + (s.count || 0))]);
    const rows = [meta, element("div", "hint", maskSubUrl(s.origin || s.url))];
    if (s.updated_at) rows.push(element("div", "hint", "Обновлено " +
        new Date(s.updated_at * 1000).toLocaleString() + " · " + subscriptionDiff(s.last_diff)));
    if (s.last_error) rows.push(element("div", "sub-error", s.last_error + ". Сохранён прежний список."));
    if (s.history?.length) {
      const history = box("sub-history hidden", s.history.slice().reverse().map(item =>
        element("div", "hint", new Date(item.ts * 1000).toLocaleString() + " · " +
          (item.failed || item.error ? "Ошибка обновления" : subscriptionDiff(item)))));
      const toggle = element("button", "sub-history-toggle", "История", {"aria-expanded": "false"});
      toggle.onclick = () => {
        const hidden = history.classList.toggle("hidden");
        toggle.setAttribute("aria-expanded", String(!hidden));
        toggle.textContent = hidden ? "История" : "Скрыть историю";
      };
      meta.appendChild(toggle);
      rows.push(history);
    }
    return box("sub-entry", rows);
  }));
}

async function confirmCatalogChange(action) {
  const expected = sessionSnapshot(STATE.status);
  const game = STATE.guardian?.game || STATE.status?.balancer?.game_hold;
  if (!game || !expected.connected) return expected;
  if (!await confirmAction(
      "Игра запущена. Если провайдер удалил активный сервер или RU Relay, соединение прервётся.", action)) return null;
  if (!sameSession(expected)) {
    toast("Подключение изменилось. Повторите действие.", true);
    return null;
  }
  return {...expected, game};
}

export { confirmCatalogChange, renderNodes, renderSubs, subscriptionDiff };
