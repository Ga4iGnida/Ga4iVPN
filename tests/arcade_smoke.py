"""Optional offline UI check. Uses the real Arcade template, CSS and controller with an in-page host."""

import argparse
import re
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
ARCADE = ROOT / "skathi" / "src" / "arcade"


def build_page() -> str:
    vue = (ARCADE / "Arcade.vue").read_text(encoding="utf-8")
    markup = vue.split("<template>", 1)[1].split("</template>", 1)[0]
    def component(match):
        source = (ARCADE / (match[1] + ".vue")).read_text(encoding="utf-8")
        return source.split("<template>", 1)[1].split("</template>", 1)[0]

    markup = re.sub(r"<([A-Z]\w+)\s*/>", component, markup)
    css = (ARCADE / "arcade.css").read_text(encoding="utf-8")
    css = css.replace("../../web/", "/web/")
    host_css = (ARCADE.parent / "App.vue").read_text(encoding="utf-8").split("<style>")[1].split("</style>")[0]
    code = """
    import { mount, pollStatus } from "./controller.js";
    import { STATE, setCompact } from "./state.js";
    import { $ } from "./controls.js";
    import { finishLine, applyCompact } from "./fighters.js";
    import { switchPanel } from "./navigation.js";
    import { renderNodes } from "./catalog.js";
    import { renderHero } from "./status.js";
    import { renderRoutingMode, mergeImportedRules } from "./routing.js";
    import { setLogsView, refreshLogs, applyConnRule } from "./journal.js";
    Object.assign(window, {pollStatus, setCompact, $, finishLine, applyCompact, switchPanel,
       renderNodes, renderHero, renderRoutingMode, mergeImportedRules, setLogsView, refreshLogs, applyConnRule});
    Object.defineProperty(window, "STATE", {get: () => STATE});
    """
    fixture = Path(__file__).with_name("arcade_fixture.js").read_text(encoding="utf-8")
    return f"""<!doctype html><html lang="ru"><meta charset="utf-8">
      <meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'unsafe-inline' 'self';
      style-src 'unsafe-inline'; font-src 'self'; img-src 'self'; connect-src 'none'">
      <style>{host_css}{css}</style><body>{markup}<script type="module">{code}\n{fixture}</script></body></html>"""


def capture_guide(page, folder):
    """Render the README views with a self-contained, fictional profile."""
    page.set_viewport_size(dict(width=1120, height=720))
    page.mouse.move(1, 1)
    page.evaluate("""() => {
        finishLine();
        switchPanel('nodes');
        STATE.nodes[0].role = 'exit';
        Object.assign(STATE.nodes[3], {name:'Москва',role:'relay',protocol:'VLESS',transport:'WS'});
        Object.assign(STATE.settings, {routing_profile:'ru_relay',
            ru_relay:{relay_node_id:'node3',split_mode:'full_tunnel',chain_mtu:1400}});
        Object.assign(STATE.status, {routing_profile:'ru_relay',relay_node_id:'node3',
            relay_node_name:'Москва',relay_probe:{http204_ms:16},relay_status:'ok',exit_status:'ok'});
        renderNodes();
        renderRoutingMode();
    }""")
    assert page.inner_text("#activeNodeName") == "Москва → Хельсинки"
    page.screenshot(path=folder / "arcade.png")
    page.evaluate("switchPanel('split')")
    assert page.input_value("#relayNodeSelect") == "node3"
    page.screenshot(path=folder / "relay.png")
    page.evaluate("switchPanel('nodes'); setCompact(true); applyCompact(); renderHero()")
    assert page.locator("#toast").is_hidden()
    page.screenshot(path=folder / "compact.png")
    page.reload()
    assert page.evaluate("window.ready")


def check_fighter_guide(page, screenshots):
    page.set_viewport_size(dict(width=980, height=720))
    page.evaluate("""() => {
        qa.modes = [];
        qa.saves = [];
        qa.mockHost.arcade_save = async (...prefs) => qa.saves.push(prefs);
        qa.mockHost.set_balancer_mode = async (...args) => {
            qa.modes.push(args);
            return {ok:true, settings:{mode:args[0]}};
        };
    }""")
    dialog = page.locator("#introModal")
    cards = dialog.locator(".intro-card")
    assert dialog.is_hidden()
    page.click("#fighterHelp")
    assert cards.count() == 4 and cards.first.get_attribute("aria-checked") == "true"
    assert page.evaluate("document.activeElement === document.querySelector('.intro-card')")
    if screenshots:
        page.evaluate("finishLine()")
        page.screenshot(path=screenshots / "fighters.png")
    page.keyboard.press("Shift+Tab")
    assert page.evaluate("document.activeElement.id") == "introOkBtn"
    page.keyboard.press("Escape")
    assert dialog.is_hidden() and page.evaluate("document.activeElement.id") == "fighterHelp"
    page.click("#fighterHelp")
    cards.first.click()
    page.keyboard.press("F2")
    assert cards.nth(1).get_attribute("aria-checked") == "true"
    page.click("#introCancelBtn")
    assert page.evaluate("qa.modes.length + qa.saves.length") == 0
    page.click("#fighterHelp")
    page.uncheck("#introSkipCheck")
    cards.nth(1).locator("small").click()
    assert dialog.is_visible() and cards.nth(1).get_attribute("aria-checked") == "true"
    assert page.evaluate("qa.modes.length + qa.saves.length") == 0
    page.click("#introOkBtn")
    assert dialog.is_hidden() and "VAN" in page.inner_text("#fighterName")
    assert page.evaluate("qa.modes") == [["services", None, False]]
    assert page.evaluate("qa.saves.map(s => [s[0], s[5]])") == [[1, False]]
    page.keyboard.press("F2")
    assert "RICARDO" in page.inner_text("#fighterName")
    page.evaluate("document.getElementById('linkProfile').click()")
    page.click("#fighterHelp")
    assert "отключена" in page.inner_text("#fighterHint")
    assert cards.nth(2).get_attribute("aria-checked") == "true"
    page.keyboard.press("ArrowDown")
    page.click("#introOkBtn")
    assert "ДЯДЯ БОГДАН" in page.inner_text("#fighterName")
    assert page.evaluate("qa.modes.map(m => m[0])") == ["services", "rotate"]
    assert page.evaluate("qa.saves.at(-1)[0]") == 3
    page.evaluate("sessionStorage.showIntro = 'yes'")
    page.set_viewport_size(dict(width=760, height=560))
    page.reload()
    assert page.evaluate("window.ready")
    # The linked mode from bootstrap takes precedence over the saved portrait.
    assert dialog.is_visible() and cards.first.get_attribute("aria-checked") == "true"
    assert not page.is_checked("#introSkipCheck")
    assert page.evaluate("document.getElementById('introOkBtn').getBoundingClientRect().bottom <= innerHeight")
    page.click("#introOkBtn")
    assert dialog.is_hidden()
    page.evaluate("sessionStorage.removeItem('showIntro')")
    page.reload()
    assert page.evaluate("window.ready")


def check_layout(page, screenshots):
    for width, height in ((760, 560), (980, 720), (1200, 820), (2560, 1440)):
        page.set_viewport_size(dict(width=width, height=height))
        for tab in ("nodes", "auto", "split", "import", "logs"):
            page.locator(f'nav [data-open="{tab}"]').click()
            assert page.locator(f"#tab-{tab}").is_visible()
            overflow = page.evaluate("""() => [...document.querySelectorAll(
                '#hero, .keys, footer, .panel-top, .tab.active, .balanceHead, .balanceActions, .tuneGrid, .group-header'
            )].filter(e => e.clientWidth && e.scrollWidth > e.clientWidth + 1)
              .map(e => [e.id || e.className, e.scrollWidth - e.clientWidth])""")
            assert not overflow, (width, tab, overflow)
            assert page.evaluate("""() => [...document.querySelectorAll('footer button')].every(e => {
                const r = e.getBoundingClientRect();
                return r.left >= 0 && r.right <= innerWidth && r.bottom <= innerHeight - 1 &&
                    r.top >= document.querySelector('footer').getBoundingClientRect().top;
            })"""), (width, tab, "footer")
            if screenshots and width in (760, 980) and tab in ("nodes", "auto"):
                page.screenshot(path=screenshots / f"{tab}-{width}.png")
    page.set_viewport_size(dict(width=980, height=720))


def check_journal(page, screenshots):
    page.click("[data-open=logs]")
    page.click("[data-journal=balancer]")
    assert "Хельсинки" in page.inner_text("#logsBox")
    assert "остаёмся" in page.inner_text("#logsBox")
    for width, height in ((760, 560), (980, 720)):
        page.set_viewport_size(dict(width=width, height=height))
        assert page.evaluate("""() => {
            const tab = document.querySelector('#tab-logs'), box = document.querySelector('#logsBox');
            return tab.scrollHeight <= tab.clientHeight + 1 && box.scrollWidth <= box.clientWidth + 1 &&
                box.clientHeight > 120 && box.getBoundingClientRect().bottom < innerHeight;
        }"""), width
        if screenshots:
            page.screenshot(path=screenshots / f"journal-{width}.png")
    page.keyboard.press("Control+f")
    assert page.evaluate("document.activeElement.id") == "logsSearch"
    page.fill("#logsSearch", "ФИНАЛ")
    assert page.inner_text("#logsCount") == "1 / 5"
    assert "Стокгольм" in page.inner_text("#logsBox")
    page.keyboard.press("Escape")
    assert page.input_value("#logsSearch") == ""
    assert page.is_visible("#tab-logs")
    assert page.inner_text("#logsCount") == "Строк 5"
    page.click("[data-journal=updates]")
    assert "SHA-256 OK" in page.inner_text("#logsBox")
    page.uncheck("#logsFollow")
    page.evaluate("qa.sample.updatesLogs.push('Новая запись'); pollStatus()")
    assert "Новая запись" not in page.inner_text("#logsBox")
    page.check("#logsFollow")
    assert "Новая запись" in page.inner_text("#logsBox")
    page.evaluate("""() => {
        qa.sample.updatesLogs.push(...Array.from({length:80}, (_,i) => 'Запись ' + i));
        return refreshLogs();
    }""")
    page.evaluate("document.querySelector('#logsBox').scrollTop=0; qa.sample.updatesLogs.push('Конец'); pollStatus()")
    assert "Конец" not in page.inner_text("#logsBox")
    assert page.evaluate("document.querySelector('#logsBox').scrollTop") == 0
    page.evaluate("document.querySelector('#logsBox').scrollTop=99999; pollStatus()")
    assert "Конец" in page.inner_text("#logsBox")
    page.click("[data-journal=conns]")
    page.keyboard.press("Control+f")
    assert page.evaluate("document.activeElement.id") == "connsSearch"
    page.click("[data-journal=events]")
    assert "Служба готова" in page.inner_text("#logsBox")
    page.evaluate("""() => {
        const get = qa.mockHost.get_logs;
        qa.mockHost.get_logs = view => view === 'updates'
            ? new Promise(resolve => window.finishLog = () => resolve({ok:true,logs:['late']})) : get(view);
        setLogsView('updates');
        setLogsView('balancer');
    }""")
    page.evaluate("window.finishLog()")
    assert "Хельсинки" in page.inner_text("#logsBox")
    page.reload()
    assert page.evaluate("window.ready")


def check_settings(page, screenshots):
    page.click("[data-open=auto]")
    initial_y = page.locator("#asMaxPing").bounding_box()["y"]
    page.locator("#asInterval").fill("")
    assert "15" in page.inner_text("#autoDraftMessage")
    page.keyboard.press("Control+s")
    assert page.evaluate("qa.calls.length") == 0
    assert page.locator("#asInterval").get_attribute("aria-invalid") == "true"
    page.fill("#asInterval", "60")
    page.click("#reqSvcChips [data-sid=steam]")
    assert page.locator("#asMaxPing").bounding_box()["y"] == initial_y
    page.click("[data-settings=generalDeck]")
    page.click("[data-settings=balanceDeck]")
    page.evaluate("pollStatus()")
    assert page.input_value("#asInterval") == "60"
    if screenshots:
        page.mouse.move(1, 1)
        page.evaluate("document.activeElement?.blur(); finishLine()")
        page.screenshot(path=screenshots / "balance-draft.png")
    page.click("#runBalancerBtn")
    assert page.locator("#confirmCancelBtn").evaluate("btn => btn === document.activeElement")
    page.keyboard.press("Escape")
    assert page.evaluate("qa.calls.length") == 0
    page.keyboard.press("Control+s")
    assert page.evaluate("qa.calls.length") == 1
    assert page.evaluate("qa.calls[0].auto_switch.interval_sec") == 60
    assert "steam" in page.evaluate("qa.calls[0].auto_switch.require_services")
    assert page.locator("#autoDraft").is_hidden()
    page.fill("#asInterval", "42")
    page.click("#revertAutoBtn")
    assert page.input_value("#asInterval") == "60"
    page.fill("#asGames", "C:\\Games\\PathOfExile.exe")
    page.keyboard.press("Control+s")
    assert page.locator("#asGames").get_attribute("aria-invalid") == "true"
    page.click("#revertAutoBtn")
    assert page.input_value("#asGames").startswith("PathOfExile.exe")
    assert page.evaluate("qa.calls.length") == 1
    page.click("#runBalancerBtn")
    assert page.evaluate("qa.calls.at(-1).expected.session_id") == "fixture"


def check_warnings(page, screenshots):
    calls = page.evaluate("qa.calls.length")
    page.click("[data-open=nodes]")
    alert = page.locator("#connectionAlert")
    assert alert.is_hidden()
    page.evaluate("""async () => {
        qa.previous = structuredClone(qa.sample.status);
        Object.assign(qa.sample.status, {connected:false,kill_switch:true,kill_switch_active:true,
            routing_profile:'ru_relay',chain_error:'Не выбран Relay'});
        await pollStatus();
    }""")
    assert "Kill Switch" in alert.inner_text()
    assert "Последний замер" in page.inner_text("#currentPing")
    assert not page.locator("#liveState.ready").count()
    for width, height in ((980, 720), (760, 560)):
        page.set_viewport_size(dict(width=width, height=height))
        assert page.evaluate("""() => ['connectionAlert','connectionMessage','hero'].every(
            id => $(id).scrollWidth <= $(id).clientWidth + 1) &&
            $('resize').getBoundingClientRect().right <= innerWidth""")
    if screenshots:
        page.evaluate("finishLine(); $('toast').classList.add('hidden')")
        page.screenshot(path=screenshots / "blocked-760.png")
    alert.click()
    assert page.locator("#killSwitch").is_checked()
    assert page.evaluate("document.activeElement.id") == "killSwitch"
    assert page.text_content("#runBalancerBtn") == "Автоподбор"
    page.evaluate("qa.sample.ok = false; pollStatus()")
    assert alert.is_hidden()
    assert "Нет связи" in page.inner_text("#liveState")
    assert "48" not in page.inner_text("#currentPing")
    page.evaluate("""async () => {
        qa.sample.ok = true;
        Object.assign(qa.sample.status, {kill_switch:false,kill_switch_active:false,
            node_id:null,relay_node_id:'node0',chain_error:'<bad> ' + 'x'.repeat(500)});
        await pollStatus();
    }""")
    assert "RU Relay · <bad>" in alert.inner_text()
    assert page.inner_text("#activeNodeName") == "Хельсинки → выберите Exit"
    assert not alert.locator("bad").count()
    assert alert.bounding_box()["width"] <= 760
    alert.click()
    assert page.evaluate("document.activeElement.id") == "routingProfile"
    page.evaluate("qa.sample.status = qa.previous; pollStatus()")
    assert alert.is_hidden()
    assert page.locator("#liveState.ready").count() == 1
    assert page.evaluate("""async () => {
        const row = $('servicesStrip').firstElementChild;
        await pollStatus();
        return row === $('servicesStrip').firstElementChild;
    }""")
    assert page.evaluate("qa.calls.length") == calls
    page.set_viewport_size(dict(width=980, height=720))


def check_routes(page):
    page.click("[data-open=split]")
    page.fill("#stDomains", "draft.example")
    page.select_option("#routingProfile", "ru_relay")
    page.fill("#relayChainMtu", "1280")
    page.evaluate("applyConnRule({host:'first.example'},'direct')")
    assert page.evaluate("qa.calls.at(-1).draft.domain_suffix") == ["example.org"]
    assert page.evaluate("qa.calls.at(-1).expected.session_id") == "fixture"
    assert page.input_value("#stDomains") == "draft.example"
    page.locator("#routeOverrides .chip").first.click()
    page.evaluate("applyConnRule({host:'second.example'},'proxy')")
    assert "first.example" not in page.inner_text("#routeOverrides")
    assert "second.example" in page.inner_text("#routeOverrides")
    assert page.input_value("#relayChainMtu") == "1280"
    page.evaluate("""() => mergeImportedRules({...STATE.split_tun,
        domain_suffix:['example.org', 'import.example'], countries:['de']})""")
    assert page.input_value("#stDomains") == "draft.example\nimport.example"
    page.click("#saveSplitBtn")
    assert page.evaluate("qa.calls.at(-1).draft.countries") == ["de"]
    assert len(page.evaluate("qa.calls.at(-1).draft.route_overrides")) == 1
    assert page.input_value("#routingProfile") == "ru_relay"


def check_update_flow(page, screenshots):
    page.reload()
    assert page.evaluate("window.ready")
    page.set_viewport_size(dict(width=760, height=560))
    page.evaluate("""async () => {
        const latest = "2.14.0";
        const game = "Path of Exile 2 (PathOfExile2.exe)";
        qa.sample.guardian = {game,reason:"Установка отложена до выхода из игры · " + game};
        qa.sample.status.balancer.game_hold = game;
        Object.assign(qa.mockHost, {
            check_update:async () => ({ok:true,current:qa.sample.version,latest,available:true,
                asset_url:'fixture',sha256_url:'checksum',guardian:qa.sample.guardian}),
            download_update:async version => {qa.calls.push({download:version}); return {ok:true}},
            get_update_progress:async () => {
                qa.sample.guardian.ready_version = latest;
                return {progress:{state:'ready',version:latest}};
            },
            apply_update:async (version, expected) => {
                qa.calls.push({apply:version,session:expected.session_id});
                return {ok:true};
            },
            quit_for_update:() => qa.calls.push("quit")
        });
        await pollStatus();
    }""")
    page.click("[data-open=auto]")
    page.click("[data-settings=updateCard]")
    page.click("#checkUpdateBtn")
    assert page.locator("#downloadUpdateBtn").is_hidden()
    page.click("#downloadOnlyBtn")
    page.wait_for_function("() => !document.querySelector('#downloadOnlyBtn').disabled && qa.sample.guardian.ready_version")
    assert page.evaluate("qa.calls") == [{"download":"2.14.0"}]
    assert "SHA-256" in page.inner_text("#packageStatus")
    assert page.locator("#downloadUpdateBtn").is_hidden()
    page.click("[data-open=nodes]")
    assert "отложено" in page.inner_text("#watchUpdate")
    page.click("#watchUpdate")
    assert page.locator("#updateCard").is_visible()
    if screenshots:
        page.set_viewport_size(dict(width=980, height=720))
        page.mouse.move(1, 1)
        page.evaluate("document.activeElement?.blur(); $('toast').classList.add('hidden')")
        page.screenshot(path=screenshots / "guardian.png")
    page.evaluate("""async () => {
        qa.sample.guardian = {ready_version:"2.14.0"};
        qa.sample.status.balancer.game_hold = "";
        await pollStatus();
    }""")
    assert page.evaluate("qa.calls") == [{"download":"2.14.0"}]
    assert page.inner_text("#downloadUpdateBtn") == "Установить и перезапустить"
    page.click("#downloadUpdateBtn")
    page.wait_for_function("() => qa.calls.includes('quit')")
    assert page.evaluate("qa.calls") == [
        {"download":"2.14.0"}, {"apply":"2.14.0", "session":"fixture"}, "quit"]


def check_catalog(page):
    page.keyboard.press("Control+f")
    page.locator(".toggle-group").first.click()
    assert page.locator(".happ-row").count() == 4
    page.locator("#searchInput").fill("хельсинки")
    assert page.locator(".happ-row").count() == 1
    page.keyboard.press("Escape")
    assert page.locator(".happ-row").count() == 4
    page.locator("#expandAllBtn").click()
    rows = page.locator(".happ-row")
    rows.first.focus()
    page.keyboard.press("ArrowDown")
    page.locator("#sortPingBtn").evaluate("btn => btn.click()")
    assert page.evaluate("document.activeElement.dataset.id") == "node1"
    rows.first.locator("[data-act=probe]").click()
    assert page.evaluate("qa.calls.at(-1).probe") == "node0"
    page.locator("[data-open=split]").click()
    page.select_option("#routingProfile", "ru_relay")
    page.select_option("#relayNodeSelect", "node3")
    page.fill("#relayChainMtu", "1420")
    page.keyboard.press("Control+i")
    page.fill("#importText", "synthetic input")
    page.click("#doImportBtn")
    page.locator("[data-open=split]").click()
    assert page.input_value("#relayNodeSelect") == "node3"
    assert page.input_value("#routingProfile") == "ru_relay"
    assert page.input_value("#relayChainMtu") == "1420"
    assert "Импорт" in page.locator("#relayNodeSelect option[value=new]").inner_text()
    page.evaluate("""async () => {
        qa.sample.nodes = qa.sample.nodes.filter(n => n.id !== "node3");
        qa.sample.catalog_revision++;
        await pollStatus();
    }""")
    assert page.input_value("#relayNodeSelect") == ""
    assert page.input_value("#relayChainMtu") == "1420"
    page.evaluate("""() => {
        STATE.nodes = Array.from({length:2000}, (_,i) => ({...STATE.nodes[0],id:String(i)}));
        STATE.collapsedGroups.add("Основные");
        renderNodes();
    }""")
    assert rows.count() == 0
    assert "2000" in page.locator(".toggle-group").text_content()


def main():
    from playwright.sync_api import sync_playwright

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--channel", help="e.g. msedge for a local Windows browser")
    parser.add_argument("--screenshots", type=Path)
    args = parser.parse_args()
    if args.screenshots:
        args.screenshots.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix="ga4i-ui-") as directory, sync_playwright() as pw:
        html = Path(directory) / "index.html"
        html.write_text(build_page(), encoding="utf-8")
        browser = pw.chromium.launch(channel=args.channel, headless=True)
        try:
            page = browser.new_page(reduced_motion="reduce", offline=True, timezone_id="UTC")
            page.clock.set_fixed_time(1735734600000)
            errors = []
            page.set_default_timeout(4000)
            page.on("pageerror", lambda error: errors.append(str(error)))
            origin = "https://arcade.invalid/"
            assets = {origin + path.name: path for path in ARCADE.glob("*.js")}
            assets[origin] = html
            for path in [ROOT / "web/fighters.png", *(ROOT / "web/fonts").glob("*.ttf")]:
                assets[origin + path.relative_to(ROOT).as_posix()] = path

            def serve(route):
                path = assets.get(route.request.url)
                if path is None:
                    errors.append(route.request.url)
                    route.abort()
                elif path.suffix == ".js":
                    route.fulfill(path=path, content_type="text/javascript")
                else:
                    route.fulfill(path=path)

            page.route("**/*", serve)
            page.goto(origin)
            assert page.evaluate("window.ready"), errors
            assert page.evaluate("document.fonts.check('16px Russo') && document.fonts.check('10px Arcade')")
            if args.screenshots:
                capture_guide(page, args.screenshots)
            check_fighter_guide(page, args.screenshots)
            check_layout(page, args.screenshots)
            check_journal(page, args.screenshots)
            check_settings(page, args.screenshots)
            check_warnings(page, args.screenshots)
            check_routes(page)
            check_catalog(page)
            check_update_flow(page, args.screenshots)
            assert not errors, errors
            print("Offline Arcade checks passed at 760, 980, 1200 and 2560 px")
        finally:
            browser.close()


if __name__ == "__main__":
    main()
