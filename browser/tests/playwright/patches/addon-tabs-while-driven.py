r"""
A page is driven as usual while an add-on opens tabs (allow_addon_new_tab=True).

An add-on that opened a tab in a window the driver had just asked for made
new_page() fail: "Unexpected number of tabs in the new window". One that opened
its tab in front of a page between a click's tab switch and its dispatch took
the click.

A fixture add-on opens a tab in the front window every 500 ms and closes it
soon after, while the driver clicks one page and opens others:

  - every click reaches the page, and returns within 3 s;
  - every new_page() is a page of its own.

Firefox takes a while to bring a busy page back to the front, and the page gets
no mouse input until it has. A click that did not wait for it was lost after
5 s. The add-on opens tabs in bursts, every 40 ms, over a page that is busy:

  - every click reaches the page, and returns within 3 s.

runtime.openOptionsPage() has its own way to a tab: into a window that is still
starting, and into the selected tab when that is blank. The first left
new_page() waiting for good, the second replaced the page it had just returned.
A second add-on opens its options page over and over, as a tab of its own and
inside about:addons:

  - every new_page() returns within 10 s, stays blank, and then loads.

    python browser/tests/playwright/patches/addon-tabs-while-driven.py
"""

import asyncio
import contextlib
import http.server
import json
import sys
import tempfile
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from helpers import resolve_binary  # noqa: E402

CLICKS, BUSY_CLICKS, PAGES = 300, 15, 25
SLOWEST_S = 3
OPTIONS_PAGES = 40
NEW_PAGE_S = 10
START_S = 5  # the add-on's first tab, after the page to click is there
MANIFEST = {
    "manifest_version": 2,
    "name": "Tab opener",
    "version": "1",
    "browser_specific_settings": {"gecko": {"id": "tab-opener@camoucat.test"}},
    "permissions": ["tabs"],
    "background": {"scripts": ["background.js"]},
}
BACKGROUND = """setTimeout(() => setInterval(() => browser.tabs.create({url: 'tab.html', active: true})
  .then(tab => setTimeout(() => browser.tabs.remove(tab.id).catch(() => {}), 300), () => {}), 500), %d);""" % (START_S * 1000)
BURSTS = """let n = 0;
const open = () => browser.tabs.create({url: 'tab.html', active: !!(++n %% 2)})
  .then(tab => setTimeout(() => browser.tabs.remove(tab.id).catch(() => {}), n * 37 %% 300), () => {});
const burst = left => { open(); setTimeout(() => burst(left > 1 ? left - 1 : 20), left > 1 ? 40 : 1000); };
setTimeout(() => burst(20), %d);""" % (START_S * 1000)
OPTIONS_BACKGROUND = """const shut = async () => {
  const tabs = (await browser.tabs.query({})).filter(tab => /options.html|about:addons/.test(tab.url));
  if (tabs.length) fetch('%s' + 'opened').catch(() => {});
  setTimeout(() => browser.tabs.remove(tabs.map(tab => tab.id)).catch(() => {}), 100);
};
setTimeout(() => setInterval(() => browser.runtime.openOptionsPage().then(shut, () => {}), 60), 3000);"""
PAGE = b"""<!doctype html><title>page</title><body style="margin:0;height:900px"><script>
document.documentElement.dataset.clicks = 0;
addEventListener('click', () => document.documentElement.dataset.clicks++, true);
if (location.pathname === '/busy')
  setInterval(() => { const start = performance.now(); while (performance.now() - start < 120); }, 200);</script>"""


class Handler(http.server.BaseHTTPRequestHandler):
    opened = 0

    def do_GET(self):
        Handler.opened += self.path == "/opened"
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(PAGE)))
        self.end_headers()
        with contextlib.suppress(ConnectionError):  # a tab closed as it loads
            self.wfile.write(PAGE)

    def log_message(self, *args):
        pass


def add_on(root: Path, background: str, **manifest) -> None:
    root.joinpath("manifest.json").write_text(json.dumps({**MANIFEST, **manifest}))
    root.joinpath("background.js").write_text(background)
    for name in ("tab", "options"):
        root.joinpath(f"{name}.html").write_text(f"<!doctype html><title>{name}</title>")


async def click(browser, url: str, clicks: int) -> tuple:
    """How many times a page was clicked, and what went wrong."""
    page, lost = await browser.new_page(), []
    await page.goto(url)
    await asyncio.sleep(START_S + 1)
    for i in range(clicks):
        start = time.monotonic()
        try:
            await asyncio.wait_for(page.mouse.click(100 + i, 100), 40)
        except Exception as e:
            lost.append(f"click {i}: {type(e).__name__} {e}".split("\n")[0])
            break
        took = time.monotonic() - start
        deadline = time.monotonic() + 1
        while (got := int(await page.evaluate("() => document.documentElement.dataset.clicks"))) == 0:
            if time.monotonic() > deadline:
                break
            await asyncio.sleep(0.02)
        await page.evaluate("() => { document.documentElement.dataset.clicks = 0; }")
        if got != 1 or took > SLOWEST_S:
            lost.append(f"click {i}: {got} arrived, {took:.1f} s")
        await asyncio.sleep(0.03)
        if len(lost) == 3:  # a lost click can take 15 s
            break
    return i + 1, lost


async def beside_bursts(url: str) -> tuple:
    from camoucat.async_api import AsyncCamoucat

    with tempfile.TemporaryDirectory() as addon:
        add_on(Path(addon), BURSTS)
        async with AsyncCamoucat(headless=True, os="linux", executable_path=str(resolve_binary()), geoip=False,
                                 addons=[addon], allow_addon_new_tab=True, i_know_what_im_doing=True) as browser:
            return await click(browser, url + "busy", BUSY_CLICKS)


async def beside_options(url: str, in_tab: bool) -> list:
    """What went wrong with pages opened while an add-on opens its options page."""
    from camoucat.async_api import AsyncCamoucat

    wrong, Handler.opened = [], 0
    with tempfile.TemporaryDirectory() as addon:
        add_on(Path(addon), OPTIONS_BACKGROUND % url, permissions=["tabs", "<all_urls>"],
               options_ui={"page": "options.html", "open_in_tab": in_tab})
        async with AsyncCamoucat(headless=True, os="linux", executable_path=str(resolve_binary()), geoip=False,
                                 addons=[addon], allow_addon_new_tab=True, i_know_what_im_doing=True) as browser:
            await browser.new_page()
            deadline = time.monotonic() + 30
            while not Handler.opened and time.monotonic() < deadline:
                await asyncio.sleep(0.1)
            for i in range(OPTIONS_PAGES):
                context = await browser.new_context()
                try:
                    page = await asyncio.wait_for(context.new_page(), NEW_PAGE_S)
                    await asyncio.sleep(0.3)
                    if page.is_closed() or page.url != "about:blank":
                        wrong.append(f"page {i}: closed" if page.is_closed() else f"page {i}: became {page.url}")
                    else:
                        await page.goto(url)
                except asyncio.TimeoutError:
                    wrong.append(f"page {i}: not open after {NEW_PAGE_S} s")
                except Exception as e:
                    wrong.append(f"page {i}: {e}".split("\n")[0])
                await context.close()
                if len(wrong) == 3:
                    break
    if Handler.opened < 10:
        wrong.append(f"the options page opened only {Handler.opened} times")
    return wrong


async def main() -> int:
    from camoucat.async_api import AsyncCamoucat

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_address[1]}/"
    checks = []
    with tempfile.TemporaryDirectory() as addon:
        add_on(Path(addon), BACKGROUND)
        async with AsyncCamoucat(headless=True, os="linux", executable_path=str(resolve_binary()), geoip=False,
                                 addons=[addon], allow_addon_new_tab=True, i_know_what_im_doing=True) as browser:
            clicked, lost = await click(browser, url, CLICKS)
            checks.append((f"a click reaches the page, {clicked - len(lost)} of {clicked}", lost))

            refused = []
            for _ in range(PAGES):
                context = await browser.new_context()
                try:
                    page = await context.new_page()
                    await page.goto(url)
                    if await page.title() != "page":
                        refused.append(f"the page is {page.url}")
                except Exception as e:
                    refused.append(str(e).split("\n")[0])
                await context.close()
            checks.append((f"new_page() works, {PAGES - len(refused)} of {PAGES}", refused))
    clicked, lost = await beside_bursts(url)
    checks.append((f"a click reaches a busy page under bursts of tabs, {clicked - len(lost)} of {clicked}", lost))
    for in_tab in (True, False):
        wrong = await beside_options(url, in_tab)
        checks.append((f"new_page() works beside an options page {'in a tab' if in_tab else 'in about:addons'}", wrong))
    for what, wrong in checks:
        print(f"  {'FAIL' if wrong else 'PASS'}  {what}" + (f": {wrong[:3]}" if wrong else ""))
    failed = sum(bool(wrong) for _, wrong in checks)
    print(f"{len(checks) - failed}/{len(checks)} checks passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
