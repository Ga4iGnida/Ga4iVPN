"""Optional offline UI check. Uses the real Arcade template, CSS and controller with an in-page host."""

import argparse
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
ARCADE = ROOT / "skathi" / "src" / "arcade"


def build_page() -> str:
    vue = (ARCADE / "Arcade.vue").read_text(encoding="utf-8")
    markup = vue.split("<template>", 1)[1].split("</template>", 1)[0]
    css = vue.split("<style>", 1)[1].split("</style>", 1)[0]
    css = css.replace("../../web/", (ROOT / "web").as_uri() + "/")
    host_css = (ARCADE.parent / "App.vue").read_text(encoding="utf-8").split("<style>")[1].split("</style>")[0]
    code = (ARCADE / "controller.js").read_text(encoding="utf-8").replace("export ", "")
    fixture = Path(__file__).with_name("arcade_fixture.js").read_text(encoding="utf-8")
    return f"""<!doctype html><html lang="ru"><meta charset="utf-8">
      <meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'unsafe-inline';
      style-src 'unsafe-inline'; font-src file:; img-src file:; connect-src 'none'">
      <style>{host_css}{css}</style><body>{markup}<script>{code}\n{fixture}</script></body></html>"""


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
            if screenshots and width in (760, 980) and tab in ("nodes", "auto"):
                page.screenshot(path=screenshots / f"{tab}-{width}.png")
    page.set_viewport_size(dict(width=980, height=720))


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
            page = browser.new_page(reduced_motion="reduce", offline=True)
            errors = []
            page.set_default_timeout(4000)
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.on("request", lambda r: None if r.url.startswith("file:") else errors.append(r.url))
            page.goto(html.as_uri())
            assert page.evaluate("window.ready"), errors
            assert page.evaluate("document.fonts.check('16px Russo') && document.fonts.check('10px Arcade')")
            check_layout(page, args.screenshots)
            check_catalog(page)
            assert not errors, errors
            print("Offline Arcade checks passed at 760, 980, 1200 and 2560 px")
        finally:
            browser.close()


if __name__ == "__main__":
    main()
