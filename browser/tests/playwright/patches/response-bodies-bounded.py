r"""
A page left open does not grow the parent process by every request it makes (#245).

Juggler keeps response bodies for response.body(), up to 100 MB per page. The
cap counted only the bodies and emptied the oldest without removing them, so
each request left about 240 bytes behind until the page closed: a page polling
an endpoint that answers 204 never reached the cap, and one that did reach it
walked every evicted entry again on each further response.

The guard gives a page's storage a small cap, lets the page make many empty
requests and some with a body, and checks that the entries stay under the cap,
that the newest body is still readable and that the oldest reports eviction.

Run:
    python browser/tests/playwright/patches/response-bodies-bounded.py
"""

import http.server
import sys
import threading

from helpers import Marionette, free_port, launch_kwargs, marionette_args, marionette_env

CAP = 50_000
REQUESTS = 1000
STORAGE = """
const {TargetRegistry} = ChromeUtils.importESModule("resource://gre/modules/juggler/TargetRegistry.js");
const network = TargetRegistry.instance().targets()
    .filter(t => t.linkedBrowser().currentURI.spec.startsWith("http://127.0.0.1"))
    .flatMap(t => Object.getOwnPropertySymbols(t).map(s => t[s])).find(v => v?._responseStorage);
"""
SHRINK = STORAGE + "network._responseStorage = new network._responseStorage.constructor(%d, %d); return 0;" % (CAP, CAP)
STATE = STORAGE + "const s = network._responseStorage; return {entries: s._responses.size, size: s._totalSize};"


class Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def do_GET(self):
        body = b"" if self.path.startswith("/ping") else b"<!doctype html>" + self.path.encode()
        self.send_response(200 if body else 204)
        if body:
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def main() -> int:
    from camoucat.sync_api import Camoucat

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    port = free_port()
    failures = []
    with Camoucat(**launch_kwargs(args=marionette_args(), env=marionette_env(), i_know_what_im_doing=True,
                                  firefox_user_prefs={"marionette.port": port})) as browser:
        page = browser.new_page()
        page.goto(f"http://127.0.0.1:{server.server_port}/")
        m = Marionette(port)
        try:
            m.js(SHRINK)
            # Not read here: the driver keeps a body once it was asked for.
            with page.expect_response("**/first") as first:
                page.evaluate("fetch('/first').then(r => r.text())")
            page.evaluate("""async n => {
                for (let i = 0; i < n; i += 20)
                    await Promise.all(Array.from({length: 20}, (_, k) => fetch('/ping?' + (i + k))));
            }""", REQUESTS)
            with page.expect_response("**/last") as last:
                page.evaluate("fetch('/last').then(r => r.text())")
            if last.value.body() != b"<!doctype html>/last":
                failures.append("the newest body is not readable")
            state = m.js(STATE)
            print(f"  {REQUESTS} empty responses under a cap of {CAP} bytes: "
                  f"{state['entries']} entries kept, counted as {state['size']} bytes")
            if state["entries"] > REQUESTS / 2 or not 0 < state["size"] <= CAP:
                failures.append("entries for empty responses are kept without limit")
            try:
                first.value.body()
                failures.append("the oldest body was never evicted")
            except Exception as error:
                if "evicted" not in str(error):
                    failures.append(f"an evicted body reports: {error}")
        finally:
            m.close()
    server.shutdown()
    for failure in failures:
        print(f"FAIL: {failure}")
    if not failures:
        print("PASS: response bodies and their entries stay under the cap.")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
