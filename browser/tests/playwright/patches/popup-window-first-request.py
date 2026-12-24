r"""
A popup opened as a new window is driven from its first request: the
context's routes, request events, init scripts and offline state all reach it.

A page's

    window.open(url, '_blank', 'width=710,height=600')

opens a new browser window, not a tab. Juggler registered the window's page
only after polling every 50 ms for the window's tabbrowser, and the popup's
document request could go out before then. That request found no page, so no
route or request event saw it, and an offline context let it reach the
network. A popup opened as a tab was always seen.

Each popup here is opened by a click, as a page's would be. With a route that
serves a host that does not exist, every popup's document must reach the
route, raise a request event and run the context's init script. With the
context offline, a local server must never see a popup's request.

    python browser/tests/playwright/patches/popup-window-first-request.py
"""

import asyncio
import http.server
import sys
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from helpers import launch_kwargs  # noqa: E402

ROUNDS = 60
OFFLINE_ROUNDS = 20
FEATURES = "width=710,height=600"
OPENER = (
    "<!doctype html><title>opener</title>"
    "<button id=open style='width:200px;height:60px' "
    f"onclick=\"window.open('/popup?' + Date.now(), '_blank', '{FEATURES}')\">open</button>"
)
POPUP = "<!doctype html><title>popup</title>"


async def routed(context, page):
    """How many popups' documents reached the route, raised a request event
    and ran the init script, out of ROUNDS."""
    routed_docs, requested_docs = [], []
    context.on("request", lambda r: "/popup?" in r.url and requested_docs.append(r.url))

    async def serve(route):
        path = route.request.url.split("popup.invalid", 1)[1]
        routed_docs.append(path)
        await route.fulfill(content_type="text/html", body=POPUP if path.startswith("/popup") else OPENER)

    await context.route("http://popup.invalid/**", serve)
    await context.add_init_script("window.__initScript = 1")
    initialized = 0
    for _ in range(ROUNDS):
        await page.goto("http://popup.invalid/")
        async with context.expect_page() as popup_info:
            await page.click("#open")
        popup = await popup_info.value
        await popup.wait_for_load_state("domcontentloaded")
        initialized += await popup.evaluate("() => window.__initScript === 1")
        await popup.close()
    await context.unroute("http://popup.invalid/**")
    popups = sum(p.startswith("/popup") for p in routed_docs)
    return popups, len(requested_docs), initialized


async def offline_leaks(browser, origin):
    """How many popups' requests an offline context let reach the server."""
    context = await browser.new_context()
    page = await context.new_page()
    await page.goto(origin + "/")
    await context.set_offline(True)
    for _ in range(OFFLINE_ROUNDS):
        async with context.expect_page() as popup_info:
            await page.click("#open")
        popup = await popup_info.value
        await popup.wait_for_load_state("domcontentloaded")
        await popup.close()
    await context.close()


def start_server(seen):
    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append(self.path)
            body = (POPUP if self.path.startswith("/popup") else OPENER).encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


async def probe():
    from camoucat.async_api import AsyncCamoucat

    seen = []
    server = start_server(seen)
    try:
        async with AsyncCamoucat(**launch_kwargs()) as browser:
            context = await browser.new_context()
            page = await context.new_page()
            counts = await routed(context, page)
            await context.close()
            await offline_leaks(browser, f"http://127.0.0.1:{server.server_address[1]}")
    finally:
        server.shutdown()
    return counts, sum(p.startswith("/popup") for p in seen)


def main() -> int:
    (popups, requests, initialized), leaked = asyncio.run(probe())
    print(f"{ROUNDS} window popups: {popups} reached the route, {requests} raised a request event, "
          f"{initialized} ran the init script; offline, {leaked} of {OFFLINE_ROUNDS} reached the server")
    failures = []
    if popups != ROUNDS:
        failures.append(f"{ROUNDS - popups} popup documents bypassed the context's route")
    if requests != ROUNDS:
        failures.append(f"{ROUNDS - requests} popup documents raised no request event")
    if initialized != ROUNDS:
        failures.append(f"{ROUNDS - initialized} popups did not run the context's init script")
    if leaked:
        failures.append(f"{leaked} popups reached the network from an offline context")
    for failure in failures:
        print(f"FAIL: {failure}")
    if failures:
        return 1
    print("PASS: a window popup's first request is the context's")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
