r"""
Input sent the moment a new page is there reaches that page.

A mouse event goes to the page the compositor shows under the pointer. When a
page replaces one of another process, or comes back from the back/forward
cache, the compositor still shows the page before it until the new one is
composited. A click right after goto() of a page that was busy while it loaded
was lost in about 2 of 5 runs and took 10 s; one right after go_back() was lost
every time. A wheel turn over an iframe of another site never reached it: the
page around it scrolled.

Each way to a new page, then at once one click, wheel turn or key press:

  - the page gets it, whole;
  - the call returns within 3 s.

A drag that a page change cuts short, 0 to 230 ms after it began, waited 5 s
for the old page to confirm its last event in about 1 of 5 runs. Whatever
replaces the page, the calls end within 3 s, and the next page gets a click.

    python browser/tests/playwright/patches/juggler-input-new-page.py
"""

import asyncio
import http.server
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from helpers import resolve_binary  # noqa: E402

ROUNDS = 8
CUTS = 24
SLOWEST_S = 3
WANTED = {"click": "mousedown,mouseup,click,", "wheel": "wheel,", "key": "keydown,keyup,"}

LOG = """<script>const D = document.documentElement.dataset; D.seen = ''; D.back = '';
for (const type of ['mousedown', 'mouseup', 'click', 'wheel', 'keydown', 'keyup'])
  addEventListener(type, () => { D.seen += type + ','; }, true);
addEventListener('pageshow', e => { D.back = e.persisted; if (e.persisted) D.seen = ''; });
%s</script>"""
BUSY = "for (const t = performance.now(); performance.now() - t < 200;);"
PAGE = "<!doctype html><title>t</title><body style='margin:0;height:9000px'>"


class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        name, _, port = self.path.lstrip("/").partition("-")
        body = PAGE + LOG % (BUSY if name == "busy" else "")
        if name == "framed":
            body = PAGE + (f"<iframe src='http://localhost:{port}/busy' style='border:0;width:600px;height:400px'>"
                           "</iframe>")
        body = body.encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


async def one(browser, port, way, what) -> tuple:
    """(events the page got, seconds the call took, came back from the cache)"""
    here, there = f"http://127.0.0.1:{port}", f"http://localhost:{port}"
    context = await browser.new_context()
    try:
        page = await context.new_page()
        await page.goto(f"{here}/one")
        await page.mouse.move(310, 60)
        frame = page.main_frame
        if way == "goto, same site":
            await page.goto(f"{here}/busy")
        elif way == "goto, other site":
            await page.goto(f"{there}/busy")
        elif way == "goto, other site's frame":
            await page.goto(f"{here}/framed-{port}")
            frame = page.frames[1]
        else:
            await page.goto(f"{here if way == 'back, same site' else there}/two")
            await page.mouse.move(320, 60)
            await page.go_back()
        start = time.monotonic()
        if what == "click":
            await page.mouse.click(300, 60)
        elif what == "wheel":
            await page.mouse.wheel(0, 100)
        else:
            await page.keyboard.press("a")
        took = time.monotonic() - start
        deadline = time.monotonic() + 3
        while True:
            seen, back = await frame.evaluate("() => [document.documentElement.dataset.seen, document.documentElement.dataset.back]")
            if seen == WANTED[what] or time.monotonic() > deadline:
                return seen, took, back
            await asyncio.sleep(0.02)
    finally:
        await context.close()


async def cut_drag(browser, port, way, delay) -> tuple:
    """(seconds the drag took, what the next page got of a click)"""
    here, there = f"http://127.0.0.1:{port}", f"http://localhost:{port}"
    context = await browser.new_context()
    try:
        page = await context.new_page()
        await page.goto(f"{here}/one")

        async def drag() -> float:
            start = time.monotonic()
            await page.mouse.move(100, 60)
            await page.mouse.down()
            await page.mouse.move(400, 60, steps=5)
            await page.mouse.up()
            return time.monotonic() - start

        dragging = asyncio.ensure_future(drag())
        await asyncio.sleep(delay)
        await (page.reload() if way == "reload" else page.goto(f"{here if way == 'same site' else there}/two"))
        took = await dragging
        await page.evaluate("() => { document.documentElement.dataset.seen = ''; }")
        await page.mouse.click(300, 60)
        return took, await page.evaluate("() => document.documentElement.dataset.seen")
    finally:
        await context.close()


async def main() -> int:
    from camoucat.async_api import AsyncCamoucat

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    port, failed, total = server.server_address[1], 0, 0
    async with AsyncCamoucat(headless=True, os="linux", executable_path=str(resolve_binary()), geoip=False,
                             i_know_what_im_doing=True) as browser:
        for way in ("goto, same site", "goto, other site", "goto, other site's frame", "back, same site",
                    "back, other site"):
            # A key goes to the focused document, which is the page's, not its frame's.
            for what in ("click", "wheel") if "frame" in way else ("click", "wheel", "key"):
                wrong, slowest = [], 0.0
                for _ in range(ROUNDS):
                    seen, took, back = await one(browser, port, way, what)
                    slowest = max(slowest, took)
                    if seen != WANTED[what] or took > SLOWEST_S:
                        wrong.append(f"{seen or 'nothing'} in {took:.1f} s")
                    elif way.startswith("back") and back != "true":
                        wrong.append("the page did not come from the back/forward cache")
                total += 1
                failed += bool(wrong)
                print(f"  {'FAIL' if wrong else 'PASS'}  {way}: {what} reaches the page, "
                      f"{ROUNDS - len(wrong)} of {ROUNDS}, slowest call {slowest:.2f} s"
                      + (f": {wrong[:3]}" if wrong else ""), flush=True)
        for way in ("reload", "same site", "other site"):
            wrong, slowest = [], 0.0
            for i in range(CUTS):
                took, seen = await cut_drag(browser, port, way, i * 0.01)
                slowest = max(slowest, took)
                if took > SLOWEST_S or seen != WANTED["click"]:
                    wrong.append(f"cut after {i * 10} ms: {took:.1f} s, then the page got {seen or 'nothing'}")
            total += 1
            failed += bool(wrong)
            print(f"  {'FAIL' if wrong else 'PASS'}  a drag cut by a page change ({way}) ends, {CUTS - len(wrong)} of "
                  f"{CUTS}, slowest {slowest:.2f} s" + (f": {wrong[:3]}" if wrong else ""), flush=True)
    print(f"{total - failed}/{total} checks passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
