"""
An addon opens tabs in a browser nobody drives, and in a driven one only when asked.

disable-extension-newtab.patch refused tabs.create() and runtime.openOptionsPage()
in every launch without allowAddonNewtab, the browser opened by hand included.
There, buttons in an addon's popup did nothing (daijro/camoucat#1141), MetaMask's
popup closed itself (#188), and Containerise closed the tab whose replacement was
refused, which closed the browser when it was the last one (#1303).

A fixture addon makes both calls when it starts and reports what came of them:

    direct    no driver: both open, as in Firefox
    driven    a driver's launch: both refused
    allowed   a driver's launch with allow_addon_new_tab=True: both open

    python browser/tests/playwright/patches/addon-tabs.py
"""

import http.server
import json
import os
import queue
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from helpers import resolve_binary  # noqa: E402

REPORT_TIMEOUT = 60
MANIFEST = {
    "manifest_version": 2,
    "name": "Tab opener",
    "version": "1",
    "browser_specific_settings": {"gecko": {"id": "tab-opener@camoucat.test"}},
    "permissions": ["tabs", "http://127.0.0.1/*"],
    "background": {"scripts": ["background.js"]},
    "options_ui": {"page": "options.html", "open_in_tab": True},
}
# An opened tab's page announces itself: the calls resolve before it has loaded.
BACKGROUND = """(async () => {
  const pages = {};
  const loaded = page => new Promise(resolve => pages[page] = resolve);
  const created = loaded('/created.html'), options = loaded('/options.html');
  browser.runtime.onMessage.addListener(page => pages[page]());
  const outcome = (call, page) => call.then(() => page).then(() => 'opened', e => 'refused: ' + e.message);
  await fetch('%REPORT%', { method: 'POST', body: JSON.stringify({
    created: await outcome(browser.tabs.create({ url: 'created.html' }), created),
    options: await outcome(browser.runtime.openOptionsPage(), options),
  }) });
})();"""


class Reports(http.server.ThreadingHTTPServer):
    """Receives the fixture addon's report."""

    class _Handler(http.server.BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            body = self.rfile.read(int(self.headers["Content-Length"]))
            self.send_response(204)
            self.end_headers()
            self.server.received.put(json.loads(body))

        def log_message(self, *args) -> None:
            pass

    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), self._Handler)
        self.received: "queue.Queue[dict]" = queue.Queue()
        self.url = f"http://127.0.0.1:{self.server_address[1]}/"
        threading.Thread(target=self.serve_forever, daemon=True).start()


def write_addon(directory: str, report_url: str) -> None:
    root = Path(directory)
    root.joinpath("manifest.json").write_text(json.dumps(MANIFEST))
    root.joinpath("background.js").write_text(BACKGROUND.replace("%REPORT%", report_url))
    root.joinpath("announce.js").write_text("browser.runtime.sendMessage(location.pathname);")
    for page in ("created.html", "options.html"):
        root.joinpath(page).write_text("<!doctype html><script src=announce.js></script>")


def direct(binary: Path, addon: str, reports: Reports) -> dict:
    env = {**os.environ, "CAMOU_CONFIG_1": json.dumps({"addons": [addon]})}
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as profile:
        browser = subprocess.Popen(
            [str(binary), "--headless", "--no-remote", "--profile", profile],
            env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            return reports.received.get(timeout=REPORT_TIMEOUT)
        finally:
            browser.terminate()
            browser.wait(30)


def driven(binary: Path, addon: str, reports: Reports, allow: bool) -> dict:
    from camoucat.sync_api import Camoucat

    with Camoucat(headless=True, executable_path=str(binary), addons=[addon],
                  allow_addon_new_tab=allow, i_know_what_im_doing=True) as browser:
        browser.new_page()
        return reports.received.get(timeout=REPORT_TIMEOUT)


def main() -> int:
    binary = resolve_binary()
    reports = Reports()
    failures = []
    with tempfile.TemporaryDirectory() as addon:
        write_addon(addon, reports.url)
        for name, launch, opens in (
            ("direct", lambda: direct(binary, addon, reports), True),
            ("driven", lambda: driven(binary, addon, reports, allow=False), False),
            ("allowed", lambda: driven(binary, addon, reports, allow=True), True),
        ):
            got = launch()
            print(f"  {name}: {got}")
            if [outcome == "opened" for outcome in got.values()] != [opens, opens]:
                failures.append(f"{name}: the addon's tabs should {'open' if opens else 'be refused'}")

    print()
    for failure in failures:
        print(f"FAIL: {failure}")
    if failures:
        return 1
    print("PASS: addons open tabs in a browser nobody drives, and in a driven one only when allowed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
