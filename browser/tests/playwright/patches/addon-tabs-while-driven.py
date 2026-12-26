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

    python browser/tests/playwright/patches/addon-tabs-while-driven.py
"""

import asyncio
import http.server
import json
import sys
import tempfile
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from helpers import resolve_binary  # noqa: E402

CLICKS, PAGES = 300, 25
SLOWEST_S = 3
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
PAGE = b"""<!doctype html><title>page</title><body style="margin:0;height:900px"><script>
document.documentElement.dataset.clicks = 0;
addEventListener('click', () => document.documentElement.dataset.clicks++, true);</script>"""


class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(PAGE)))
        self.end_headers()
        self.wfile.write(PAGE)

    def log_message(self, *args):
        pass


async def main() -> int:
    from camoucat.async_api import AsyncCamoucat

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_address[1]}/"
    checks = []
    with tempfile.TemporaryDirectory() as addon:
        root = Path(addon)
        root.joinpath("manifest.json").write_text(json.dumps(MANIFEST))
        root.joinpath("background.js").write_text(BACKGROUND)
        root.joinpath("tab.html").write_text("<!doctype html><title>tab</title>")
        async with AsyncCamoucat(headless=True, os="linux", executable_path=str(resolve_binary()), geoip=False,
                                 addons=[addon], allow_addon_new_tab=True, i_know_what_im_doing=True) as browser:
            page, lost = await browser.new_page(), []
            await page.goto(url)
            await asyncio.sleep(START_S + 1)
            for i in range(CLICKS):
                start = time.monotonic()
                try:
                    await page.mouse.click(100 + i, 100)
                except Exception as e:
                    lost.append(f"click {i}: {e}".split("\n")[0])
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
            checks.append((f"a click reaches the page, {i + 1 - len(lost)} of {i + 1}", lost))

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
    for what, wrong in checks:
        print(f"  {'FAIL' if wrong else 'PASS'}  {what}" + (f": {wrong[:3]}" if wrong else ""))
    failed = sum(bool(wrong) for _, wrong in checks)
    print(f"{len(checks) - failed}/{len(checks)} checks passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
