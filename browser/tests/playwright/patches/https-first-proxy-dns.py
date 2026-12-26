"""
Verify an http:// page opened through a proxy never has its name looked up by
this machine, however late the browser learns of the proxy.

HTTPS-First tries https:// before http:// and, beside that, looks up the
page's HTTPS record. Firefox skips the lookup when a proxy resolves names, but
asked the channel for its proxy at once: before the proxy was known the channel
answered that there is none, and the site's name went to this machine's
resolver, for about one page in thirty. The guard makes the proxy late every
time, with a proxy filter that answers after a while, and opens pages by a
link, a form, window.open, a meta refresh, a server's redirect and a navigation
the driver intercepts, through a context's and a launch's SOCKS5 and HTTP
proxy. The proxy is the site too, and refuses port 443, so a page is served
over http://. For one page it leaves port 443 unanswered: HTTPS-First then asks
for http:// itself, in a request of its own, which has to go the same way.

It checks, in nsHostResolver's log, that:

    * behind each proxy every page is served, and this machine resolves none of
      their names;
    * with no proxy the HTTPS record is still looked up for each page opened
      with GET, as Firefox does.

    python browser/tests/playwright/patches/https-first-proxy-dns.py
"""

import asyncio
import re
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from helpers import Marionette, free_port, marionette_args, marionette_env, resolve_binary  # noqa: E402

ZONE = "https-first.test"
LATE_MS = 150
PAGE_SECONDS = 15

# Answers for the site's names after LATE_MS. The timers are kept, as one that
# nothing holds may never fire.
LATE_FILTER = """
const service = Cc['@mozilla.org/network/protocol-proxy-service;1'].getService(Ci.nsIProtocolProxyService);
const timers = Services.lateFilterTimers = new Set();
service.registerFilter({
  applyFilter: (uri, proxy, callback) => {
    if (!uri.host.endsWith('%s')) return callback.onProxyFilterResult(proxy);
    const timer = Cc['@mozilla.org/timer;1'].createInstance(Ci.nsITimer);
    timers.add(timer);
    timer.initWithCallback(() => { timers.delete(timer); callback.onProxyFilterResult(proxy); }, %d, 0);
  },
}, 1000);
return true;""" % (ZONE, LATE_MS)

RESOLVED = re.compile(r"Calling getaddrinfo for host \[([^\]]+)\]")
RECORD = re.compile(r"Resolving host \[([^\]]+)\].* type 65")

# How a page is opened, from a page of the site. Each opens http://<name>/.
OPEN = {
    "link": "u => { const a = document.createElement('a'); a.href = u; document.body.append(a); a.click(); }",
    "form get": "u => { const f = document.createElement('form'); f.action = u; document.body.append(f); f.submit(); }",
    "form post": "u => { const f = document.createElement('form'); f.action = u; f.method = 'post';"
                 " document.body.append(f); f.submit(); }",
    "window.open": "u => { window.open(u); }",
    "meta refresh": "u => { const m = document.createElement('meta'); m.httpEquiv = 'refresh';"
                    " m.content = '0;url=' + u; document.head.append(m); }",
    "server redirect": "u => { location.href = u.replace('http://', 'http://from-').replace(/\\/$/, '/to?' + u); }",
    "intercepted": "u => { location.href = u; }",
    "https unanswered": "u => { location.href = u; }",
}


class Site:
    """A SOCKS5 and HTTP proxy that is also every site reached through it."""

    async def start(self) -> int:
        self.served, self.held = [], asyncio.Event()
        self.server = await asyncio.start_server(self.handle, "127.0.0.1", 0)
        return self.server.sockets[0].getsockname()[1]

    async def handle(self, reader, writer) -> None:
        try:
            first = await reader.readexactly(1)
            if first == b"\x05":
                await reader.readexactly((await reader.readexactly(1))[0])
                writer.write(b"\x05\x00")
                _, command, _, kind = await reader.readexactly(4)
                size = {1: 4, 4: 16}.get(kind) or (await reader.readexactly(1))[0]
                host = await reader.readexactly(size)
                port = int.from_bytes(await reader.readexactly(2), "big")
                if port == 443 and host.startswith(b"https-unanswered"):
                    await self.held.wait()
                if command != 1 or port != 80:
                    writer.write(b"\x05\x05\x00\x01" + bytes(6))
                    return
                writer.write(b"\x05\x00\x00\x01" + bytes(6))
                first = b""
            await self.answer(first + await reader.readuntil(b"\r\n\r\n"), writer)
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        finally:
            writer.close()

    async def answer(self, request: bytes, writer) -> None:
        method, target, _ = request.split(b"\r\n", 1)[0].decode().split(" ")
        if method == "CONNECT":
            if target.startswith("https-unanswered"):
                await self.held.wait()
            writer.write(b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
            return
        self.served.append(re.search(r"\r\nhost: ([^\r:]+)", request.decode("latin1"), re.I).group(1))
        head, body = "200 OK\r\nContent-Type: text/html", b"<!doctype html><title>site</title><body>site"
        if "/to?" in target:
            head = "302 Found\r\nLocation: " + target.split("/to?", 1)[1]
        writer.write(f"HTTP/1.1 {head}\r\nContent-Length: {len(body)}\r\nConnection: close\r\n\r\n".encode() + body)
        await writer.drain()


def asked(log: Path) -> tuple[set, set]:
    """The names this machine was asked to resolve, and those whose HTTPS record was looked up."""
    text = "".join(path.read_text(errors="replace") for path in log.iterdir())
    return set(RESOLVED.findall(text)), set(RECORD.findall(text))


async def run(scheme: str, given: str) -> tuple[dict, list, set, set]:
    """Opens a page each way; returns {way: name}, the names served, and what asked() gives."""
    from camoucat import DefaultAddons
    from camoucat.async_api import AsyncCamoucat

    site, port = Site(), free_port()
    server = f"{scheme}://127.0.0.1:{await site.start()}"
    proxy = {"proxy": {"server": server}} if scheme else {}
    names = {way: f"{way.replace(' ', '-').replace('.', '-')}.{ZONE}" for way in OPEN}
    with tempfile.TemporaryDirectory() as log:
        browser = await AsyncCamoucat(
            headless=True, executable_path=str(resolve_binary()), geoip=False, i_know_what_im_doing=True,
            args=marionette_args(), exclude_addons=[DefaultAddons.UBO],
            env={**marionette_env(), "MOZ_LOG": "sync,nsHostResolver:5", "MOZ_LOG_FILE": f"{log}/resolver"},
            firefox_user_prefs={"marionette.port": port}, **(proxy if given == "launch" else {}),
        ).__aenter__()
        try:
            window = await browser.new_page()
            marionette = Marionette(port)
            try:
                await asyncio.to_thread(marionette.js, LATE_FILTER)
            finally:
                marionette.close()
            context = await browser.new_context(**(proxy if given == "context" else {}))
            await window.close()
            for way, name in names.items():
                page = await context.new_page()
                if proxy:
                    await page.goto(f"http://start.{ZONE}/")
                if way == "intercepted":
                    await page.route("**/*", lambda route: route.continue_())
                await page.evaluate(OPEN[way], f"http://{name}/")
                deadline = asyncio.get_running_loop().time() + (PAGE_SECONDS if proxy else 2)
                while name not in site.served and asyncio.get_running_loop().time() < deadline:
                    await asyncio.sleep(0.05)
            await asyncio.sleep(1)  # a lookup may follow the page
        finally:
            site.held.set()
            await browser.close()
            site.server.close()
        return names, site.served, *asked(Path(log))


async def main() -> int:
    failed = total = 0

    def check(name: str, ok: bool, detail: object) -> None:
        nonlocal failed, total
        failed, total = failed + (not ok), total + 1
        print(f"  {'PASS' if ok else 'FAIL'}  {name}: {detail}", flush=True)

    for scheme in ("socks5", "http"):
        for given in ("context", "launch"):
            names, served, resolved, _ = await run(scheme, given)
            missing = [way for way, name in names.items() if name not in served]
            check(f"a {given}'s {scheme} proxy: every page is served through it", not missing, f"missing: {missing}")
            here = sorted(name for name in resolved if name.endswith(ZONE))
            check(f"a {given}'s {scheme} proxy: this machine resolves no page's name", not here, f"resolved here: {here}")
    names, _, _, records = await run("", "")
    missing = [way for way, name in names.items() if way not in ("form post", "server redirect") and name not in records]
    check("no proxy: the HTTPS record of each page opened with GET is looked up", not missing, f"missing: {missing}")
    print(f"{total - failed}/{total} checks passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
