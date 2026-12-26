"""
A page that goes away while it is typed into takes the keys with it.

page.keyboard.insert_text() is a paste of about 200 ms, Ctrl+V with a person's
pauses, and a capital leads with Shift the same way. When the page reloaded
meanwhile, the call failed with NS_ERROR_NOT_INITIALIZED, or "can't access dead
object"; the next page was typed a "v" with no Ctrl, or pasted what the page
before it was given; and Shift stayed down over its keys. The keys were sent on
from a script in the page's process, which outlives the page, and a command
without its answer was run again for the next page. A key for a frame that was
removed failed as well.

Here the page itself reloads, moves on, or takes its frame away, on one of the
very keys it is sent. What PASS means, for every key and every change:

    * the call returns, and without an error;
    * the next document is given no key press and no text: they went with the
      one before it;
    * what is typed next arrives there as typed, with no modifier held.

    python browser/tests/playwright/patches/driven-keys-page-change.py
"""

import asyncio
import http.server
import json
import sys
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from helpers import resolve_binary  # noqa: E402

ANSWER_SECONDS = 15
# Each document notes the keys it hears where the driver can read them. The
# first one, or the one in the frame, makes the change on the event it is told
# of; the next one is the page that must be left alone. A page that moves on goes
# into the bfcache, where its window lives on.
PAGE = """<!doctype html><title>%NAME%</title><input id="field" style="width:400px;height:40px">
<script>
  const heard = [], told = new URLSearchParams(location.search), first = told.has('on') && !sessionStorage.changed;
  document.documentElement.dataset.heard = '[]';
  if (location.pathname === '/next' || sessionStorage.changed)
    document.documentElement.dataset.next = 1;
  for (const type of ['keydown', 'keyup', 'input'])
    addEventListener(type, e => {
      heard.push([type, e.key || '', !!e.shiftKey, !!e.ctrlKey, !!e.metaKey]);
      document.documentElement.dataset.heard = JSON.stringify(heard);
      if (!first || sessionStorage.changed || told.get('on') !== type + (e.key || ''))
        return;
      const how = told.get('change');
      if (how !== 'remove')
        sessionStorage.changed = 1;
      if (how === 'reload') location.reload();
      if (how === 'same site') location.href = '/next';
      if (how === 'other site') location.href = told.get('other');
      if (how === 'remove') parent.postMessage('remove', '*');
    }, true);
  addEventListener('pagehide', e => { sessionStorage.kept = e.persisted; });
  document.getElementById('field').focus();
</script>"""
HOST = """<!doctype html><title>host</title><input id="field" style="width:400px;height:40px"><iframe id="frame"
 style="display:block;width:600px;height:200px"></iframe>
<script>
  const heard = [];
  document.documentElement.dataset.heard = '[]';
  for (const type of ['keydown', 'keyup', 'input'])
    addEventListener(type, e => {
      heard.push([type, e.key || '', !!e.shiftKey, !!e.ctrlKey, !!e.metaKey]);
      document.documentElement.dataset.heard = JSON.stringify(heard);
    }, true);
  onmessage = () => document.getElementById('frame').remove();
</script>"""


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args) -> None:
        pass

    def do_GET(self) -> None:
        path = self.path.split("?")[0]
        body = HOST if path == "/host" else PAGE.replace("%NAME%", path[1:])
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        if "change=reload" in self.path:  # or Firefox puts the field's text back
            self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body.encode())


PASTE = ("a paste", lambda page: page.keyboard.insert_text("secret"),
         ("keydownControl", "keydownv", "input", "keyupv", "keyupControl"))
CAPITAL = ("a capital", lambda page: page.keyboard.press("H"),
           ("keydownShift", "keydownH", "keyupH", "keyupShift"))


async def change_under(browser, port: int, action, event: str, change: str, framed: str) -> list:
    """What was wrong, with the keys of one action cut by one change."""
    site, other = f"http://127.0.0.1:{port}", f"http://localhost:{port}"
    context = await browser.new_context()
    page = await context.new_page()
    query = "?" + "&".join((f"on={event}", f"change={change.replace(' ', '%20')}", f"other={other}/next"))
    wrong = []
    try:
        if framed:
            await page.goto(site + "/host")
            src = {"same site": site, "other site": other}[framed] + "/first" + query
            await page.evaluate("src => { document.getElementById('frame').src = src; }", src)
            await page.frame_locator("#frame").locator("#field").click()
        else:
            await page.goto(site + "/first" + query)
        try:
            await asyncio.wait_for(action(page), ANSWER_SECONDS)
        except asyncio.TimeoutError:
            return [f"no answer in {ANSWER_SECONDS} s"]
        except Exception as error:
            wrong.append(str(error).splitlines()[0][:200])
        if framed:
            await page.wait_for_function("!document.getElementById('frame')")
        else:
            await page.wait_for_function("document.documentElement?.dataset.next")
        await page.wait_for_load_state()
        if change == "same site" and await page.evaluate("sessionStorage.kept") != "true":
            wrong.append("the page did not go into the bfcache, so this proves less than it should")
        read = "[document.documentElement.dataset.heard, document.getElementById('field').value]"
        heard, text = await page.evaluate(read)
        presses = [key for key in json.loads(heard) if key[0] != "keyup"]
        if presses or text:
            wrong.append(f"the next document heard {presses} and holds {text!r}")
        await page.locator("#field").click()
        await page.keyboard.press("x")
        heard, after = await page.evaluate(read)
        press = [key for key in json.loads(heard) if key[:2] in (["keydown", "x"], ["keydown", "X"])]
        if press != [["keydown", "x", False, False, False]] or after != text + "x":
            wrong.append(f"an x typed next arrived as {press}, and the field holds {after!r}")
    finally:
        await context.close()
    return wrong


async def main() -> int:
    from camoucat.async_api import AsyncCamoucat

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    port = server.server_address[1]
    failed = total = 0
    async with AsyncCamoucat(headless=True, os="linux", executable_path=str(resolve_binary()),
                             geoip=False, i_know_what_im_doing=True) as browser:
        for name, action, events in (PASTE, CAPITAL):
            for event in events:
                for change, framed in (("reload", ""), ("same site", ""), ("other site", ""),
                                       ("remove", "same site"), ("remove", "other site")):
                    wrong = await change_under(browser, port, action, event, change, framed)
                    what = f"the frame of the {framed} is removed" if framed else (
                        "the page reloads" if change == "reload" else f"the page moves to the {change}")
                    total += 1
                    failed += bool(wrong)
                    print(f"  {'FAIL' if wrong else 'PASS'}  {name}, {what} on {event}" + "".join(
                        f"\n          {w}" for w in wrong), flush=True)
    server.shutdown()
    print(f"\n{total - failed}/{total} changes passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
