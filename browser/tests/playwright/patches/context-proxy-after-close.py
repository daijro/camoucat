"""
Verify what a page leaves behind when its context closes still goes through the
context's proxy, and as that context.

A page can send after it is gone: a beacon or a keepalive fetch from pagehide,
a keepalive fetch whose redirect arrives late, a service worker at work.
Juggler looked a request's proxy up in the open contexts, so once
context.close() had returned these found none and went out direct: this
machine's address reached the site, and its resolver was asked for the site's
name. With a launch proxy they left through that one instead. They also lost
the context's own user agent, language and extra headers, which joins a closed
context to the launch behind it.

Each request goes to a name and to this host's own address. The proxies are
every site themselves; a listener on that address and nsHostResolver's log see
what goes around them. Every proxy wants credentials.

What PASS means, for SOCKS5 and HTTP proxies:
    * everything four kinds of page leave behind reaches their context's proxy
      with its credentials: with a proxy on the context alone, on the launch
      alone, and on both, where it is the context's;
    * the site is not reached and no name is resolved from this machine;
    * each such request has the headers the page's own had, extra ones included;
    * two contexts with different credentials at one proxy keep to their own,
      the closed one's leftovers and the open one's requests at once;
    * leftovers of page.close(), of a crashed page and of browser.close() too;
    * a context whose proxy was changed leaves through the last one;
    * a container no context owns does not go out direct;
    * an address on a proxy's bypass list is still reached direct;
    * a context without a proxy still connects by itself, open and closed, also
      beside a closed one that had a proxy, or in its container.

    python browser/tests/playwright/patches/context-proxy-after-close.py
"""

import asyncio
import base64
import json
import os
import re
import signal
import ssl
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from helpers import Marionette, free_port, marionette_args, marionette_env, own_address, resolve_binary  # noqa: E402

ZONE = "after-close.test"
ADDRESS = own_address()
ARRIVE_SECONDS = 20
CONTENDED = 40
# A closing page can be stopped between its two beacons, having sent one.
ATTEMPTS = 5
CONTEXT_UA = "Mozilla/5.0 (X11; Linux x86_64; rv:158.0) Gecko/20100101 Firefox/158.0"
IDENTITY = ("user-agent", "accept-language", "x-context")
RESOLVED = re.compile(r"Calling getaddrinfo for host \[([^\]]+)\]")

# A request of each kind from a page whose context stays open, for its headers.
LIVE = {
    "beacon": "u => { navigator.sendBeacon(u, 'x'); }",
    "keepalive": "u => { fetch(u, {keepalive: true, mode: 'no-cors', method: 'POST', body: 'x'}); }",
    "redirect": "u => { fetch('/moved?' + u, {keepalive: true, mode: 'no-cors'}); }",
}
# What a page leaves behind, given the urls to ask for.
LEAVE = {
    "beacon": "urls => addEventListener('pagehide', () => urls.forEach(u => navigator.sendBeacon(u, 'x')))",
    "keepalive": "urls => addEventListener('pagehide', () => urls.forEach(u =>"
                 " fetch(u, {keepalive: true, mode: 'no-cors', method: 'POST', body: 'x'})))",
    "redirect": "urls => urls.forEach(u => { fetch('/held?' + u, {keepalive: true, mode: 'no-cors'}); })",
    "worker": "async urls => { const r = await navigator.serviceWorker.register('/worker.js');"
              " await navigator.serviceWorker.ready; r.active.postMessage(urls); }",
}
WORKER = b"""
addEventListener('activate', e => e.waitUntil(clients.claim()));
addEventListener('message', e => e.waitUntil((async () => {
  const own = '?' + [navigator.userAgent, navigator.language, Intl.DateTimeFormat().resolvedOptions().timeZone]
      .map(encodeURIComponent);
  for (let i = 0; i < 40; i++) {
    for (const u of e.data) await fetch(u + own, {mode: 'no-cors', cache: 'no-store'}).catch(() => 0);
    await new Promise(r => setTimeout(r, 100));
  }
})()));"""


class Wire:
    """Every request that reached a proxy, or this host's address direct."""

    def __init__(self, tls: ssl.SSLContext) -> None:
        self.tls, self.seen, self.waiting, self.release = tls, [], [], asyncio.Event()

    async def start(self) -> None:
        self.direct = await asyncio.start_server(
            lambda reader, writer: self.answer(reader, writer, "direct", None), ADDRESS, 0, ssl=self.tls)
        self.port = self.direct.sockets[0].getsockname()[1]

    def targets(self, key: str) -> list:
        return [f"https://{key}.{ZONE}/{key}", f"https://{ADDRESS}:{self.port}/{key}"]

    def of(self, key: str) -> list:
        return [request for request in self.seen if request["path"] == f"/{key}"]

    def held(self, key: str) -> int:
        return self.waiting.count(key)

    async def until(self, done) -> None:
        deadline = time.monotonic() + ARRIVE_SECONDS
        while not done() and time.monotonic() < deadline:
            await asyncio.sleep(0.05)

    async def answer(self, reader, writer, via: str, user: str) -> None:
        try:
            while True:
                lines = (await reader.readuntil(b"\r\n\r\n")).decode("latin1").split("\r\n")
                headers = {name.lower(): value.strip() for name, _, value in (line.partition(":") for line in lines[1:])}
                await reader.readexactly(int(headers.get("content-length") or 0))
                path, _, query = lines[0].split(" ")[1].partition("?")
                self.seen.append({"via": via, "user": user, "path": path, "host": headers["host"], "at": time.monotonic(),
                                  "identity": (*(headers.get(name) for name in IDENTITY), "" if path in ("/held", "/moved") else query)})
                status, kind, body = "200 OK", "text/html", b"<!doctype html><title>site</title>"
                if path == "/worker.js":
                    kind, body = "text/javascript", WORKER
                elif path in ("/held", "/moved"):
                    if path == "/held":
                        self.waiting.append(query.rsplit("/", 1)[1])
                        await self.release.wait()
                    status = "307 Temporary Redirect\r\nLocation: " + query
                writer.write(f"HTTP/1.1 {status}\r\nContent-Type: {kind}\r\nAccess-Control-Allow-Origin: *\r\n"
                             f"Content-Length: {len(body)}\r\n\r\n".encode() + body)
                await writer.drain()
        except (asyncio.IncompleteReadError, ConnectionError, ssl.SSLError):
            pass
        finally:
            writer.close()


class Proxy:
    """A SOCKS5 and HTTP proxy that takes any username, wants a password, and
    is every site reached through it."""

    def __init__(self, wire: Wire, label: str) -> None:
        self.wire, self.label = wire, label

    async def start(self) -> None:
        self.server = await asyncio.start_server(self.handle, "127.0.0.1", 0)
        self.port = self.server.sockets[0].getsockname()[1]

    def settings(self, scheme: str, user: str) -> dict:
        return {"proxy": {"server": f"{scheme}://127.0.0.1:{self.port}", "username": user, "password": "secret"}}

    async def handle(self, reader, writer) -> None:
        try:
            if (first := await reader.readexactly(1)) == b"\x05":
                user = await self.socks5(reader, writer)
            else:
                user = await self.http(first, reader, writer)
            await writer.start_tls(self.wire.tls)
        except (asyncio.IncompleteReadError, ConnectionError, ssl.SSLError):
            return writer.close()
        await self.wire.answer(reader, writer, self.label, user)

    async def socks5(self, reader, writer) -> str:
        methods = await reader.readexactly((await reader.readexactly(1))[0])
        if 2 not in methods:
            writer.write(b"\x05\xff")
            raise ConnectionError("no credentials offered")
        writer.write(b"\x05\x02")
        await reader.readexactly(1)
        user = (await reader.readexactly((await reader.readexactly(1))[0])).decode()
        await reader.readexactly((await reader.readexactly(1))[0])
        writer.write(b"\x01\x00")
        _, command, _, kind = await reader.readexactly(4)
        await reader.readexactly({1: 4, 4: 16}.get(kind) or (await reader.readexactly(1))[0])
        port = int.from_bytes(await reader.readexactly(2), "big")
        if command != 1 or port not in (443, self.wire.port):
            writer.write(b"\x05\x05\x00\x01" + bytes(6))
            raise ConnectionError("refused")
        writer.write(b"\x05\x00\x00\x01" + bytes(6))
        await writer.drain()
        return user

    async def http(self, first: bytes, reader, writer) -> str:
        while True:
            head = (first + await reader.readuntil(b"\r\n\r\n")).decode("latin1")
            first = b""
            if given := re.search(r"\r\nproxy-authorization: basic (\S+)", head, re.I):
                break
            writer.write(b"HTTP/1.1 407 Proxy Authentication Required\r\n"
                         b"Proxy-Authenticate: Basic realm=\"guard\"\r\nContent-Length: 0\r\n\r\n")
            await writer.drain()
        if not re.match(rf"CONNECT \S+:(443|{self.wire.port}) ", head):
            writer.write(b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
            raise ConnectionError("refused")
        writer.write(b"HTTP/1.1 200 OK\r\n\r\n")
        await writer.drain()
        return base64.b64decode(given.group(1)).decode().split(":")[0]



# Juggler's registry of contexts, from the browser's own scripts.
REGISTRY = ("const registry = ChromeUtils.importESModule('resource://gre/modules/juggler/NetworkObserver.js')"
            ".NetworkObserver.instance()._targetRegistry; ")
# A request of a site's, in a container no context ever had.
UNOWNED = """
const principal = Services.scriptSecurityManager.createContentPrincipal(Services.io.newURI(%r), {userContextId: 987654});
const channel = Services.io.newChannelFromURI(Services.io.newURI(%r), null, principal, principal,
    Ci.nsILoadInfo.SEC_ALLOW_CROSS_ORIGIN_SEC_CONTEXT_IS_NULL, Ci.nsIContentPolicy.TYPE_OTHER);
Cc['@mozilla.org/security/certoverride;1'].getService(Ci.nsICertOverrideService)
    .setDisableAllSecurityChecksAndLetAttackersInterceptMyDataForUserContext(987654, true);
channel.asyncOpen({onStartRequest() {}, onDataAvailable() {}, onStopRequest() {}});
return true;"""

# The next context gets the container of the last one closed.
REUSE = """
const {ContextualIdentityService} = ChromeUtils.importESModule('moz-src:///toolkit/components/contextualidentity/ContextualIdentityService.sys.mjs');
ContextualIdentityService._lastUserContextId--;
return true;"""


class Session:
    """One browser, and what it asked this machine's resolver."""

    def __init__(self, wire: Wire, launch_proxy: dict, prefs: dict = {}) -> None:
        self.wire, self.launch_proxy, self.prefs = wire, launch_proxy, prefs

    async def __aenter__(self) -> "Session":
        from camoucat import DefaultAddons
        from camoucat.async_api import AsyncCamoucat

        self.logs, self.marionette_port = tempfile.TemporaryDirectory(), free_port()
        self.browser = await AsyncCamoucat(
            headless=True, executable_path=str(resolve_binary()), geoip=False, i_know_what_im_doing=True,
            args=marionette_args(), exclude_addons=[DefaultAddons.UBO],
            env={**marionette_env(), "MOZ_LOG": "sync,nsHostResolver:5", "MOZ_LOG_FILE": f"{self.logs.name}/resolver"},
            firefox_user_prefs={"marionette.port": self.marionette_port, **self.prefs}, **self.launch_proxy,
        ).__aenter__()
        await self.browser.new_page()  # keeps the browser in use
        return self

    async def __aexit__(self, *_) -> None:
        if self.browser.is_connected():
            await self.browser.close()
        self.logs.cleanup()

    async def js(self, script: str):
        def run():
            marionette = Marionette(self.marionette_port)
            try:
                return marionette.js(script)
            finally:
                marionette.close()

        return await asyncio.to_thread(run)

    def resolved(self, key: str) -> list:
        text = "".join(path.read_text(errors="replace") for path in Path(self.logs.name).iterdir())
        return sorted({name for name in RESOLVED.findall(text) if name.endswith(f"{key}.{ZONE}")})

    async def open(self, key: str, proxy: dict, name: str = ""):
        context = await self.browser.new_context(
            ignore_https_errors=True, user_agent=CONTEXT_UA, locale="de-DE", timezone_id="Asia/Tokyo",
            extra_http_headers={"X-Context": "guard"}, **proxy)
        page = await context.new_page()
        proxied = proxy or self.launch_proxy
        await page.goto(f"https://page-{key}.{ZONE}/" if proxied else f"https://{ADDRESS}:{self.wire.port}/")
        return context, page

    async def left_behind(self, key: str, how: str, proxy: dict, change=None) -> tuple:
        """Closes a context whose page leaves requests behind. Returns the
        requests, and the headers of one of the kind from before."""
        self.wire.release.clear()
        context, page = await self.open(key, proxy)
        if change:
            await change()
        _, live = self.wire.targets("live-" + key)
        if how in LIVE:
            await page.evaluate(LIVE[how], live)
        await page.evaluate(LEAVE[how], self.wire.targets(key))
        before = "live-" + key if how in LIVE else key
        await self.wire.until(lambda: self.wire.of(before) and (how != "redirect" or self.wire.held(key)))
        identity = {request["identity"] for request in self.wire.of(before)}
        await context.close()
        closed = time.monotonic()
        self.wire.release.set()
        hosts = 2 if proxy or self.launch_proxy else 1
        await self.wire.until(lambda: len({r["host"] for r in self.after(key, how, closed)}) >= hosts)
        await asyncio.sleep(1)
        return self.after(key, how, closed), identity

    def after(self, key: str, how: str, closed: float) -> list:
        """A worker asks before the close as well."""
        return [request for request in self.wire.of(key) if how != "worker" or request["at"] > closed]


async def ended(session: Session, wire: Wire, key: str, proxy: dict, ending: str) -> None:
    """Ends a page that leaves requests behind, and then its context."""
    wire.release.clear()
    context, page = await session.open(key, proxy)
    for how in ("beacon", "keepalive", "redirect"):
        await page.evaluate(LEAVE[how], wire.targets(key))
    await wire.until(lambda: wire.held(key))
    if ending == "page.close()":
        await page.close()
    else:
        crashed = asyncio.ensure_future(page.wait_for_event("crash"))
        os.kill(await session.js(REGISTRY + "return [...registry._browserToTarget.keys()].at(-1)"
                                 ".frameLoader.remoteTab.osPid;"), signal.SIGKILL)
        await crashed
    wire.release.set()
    await asyncio.sleep(2)
    await context.close()
    await asyncio.sleep(1)


async def contended(session: Session, wire: Wire, proxy: Proxy, scheme: str) -> tuple:
    """The usernames a closed context's leftovers and an open context's
    requests gave the one proxy both use, while both were asking."""
    closing, page = await session.open(f"{scheme}-closing", proxy.settings(scheme, "closed"))
    _, busy = await session.open(f"{scheme}-open", proxy.settings(scheme, "open"))
    # Each to a host of its own, so that each connects to the proxy anew.
    names = {who: [f"{scheme}-{who}-{i}" for i in range(CONTENDED)] for who in ("closed", "open")}
    urls = {who: [wire.targets(name)[0] for name in names[who]] for who in names}
    await page.evaluate(LEAVE["worker"], urls["closed"])
    await wire.until(lambda: wire.of(names["closed"][0]))
    await closing.close()
    await busy.evaluate("""async urls => { for (const u of urls) await fetch(u, {mode: 'no-cors'}).catch(() => 0); }""",
                        urls["open"])
    await wire.until(lambda: all(wire.of(name) for who in names for name in names[who]))
    return tuple({request["user"] for name in names[who] for request in wire.of(name)} for who in ("closed", "open"))


def certificate(folder: str) -> ssl.SSLContext:
    cert, key = f"{folder}/cert.pem", f"{folder}/key.pem"
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", key, "-out", cert, "-days", "2",
                    "-subj", "/CN=site", "-addext", f"subjectAltName=DNS:*.{ZONE},IP:{ADDRESS}"],
                   check=True, capture_output=True)
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.load_cert_chain(cert, key)
    return tls


async def main() -> int:
    failed = total = 0

    def check(name: str, ok: bool, detail: object = "") -> None:
        nonlocal failed, total
        failed, total = failed + (not ok), total + 1
        print(f"  {'PASS' if ok else 'FAIL'}  {name}: {detail}", flush=True)

    def routes(requests: list) -> set:
        return {(request["via"], request["user"]) for request in requests}

    folder = tempfile.TemporaryDirectory()
    wire = Wire(certificate(folder.name))
    await wire.start()
    own, launch = Proxy(wire, "context's"), Proxy(wire, "launch's")
    await own.start()
    await launch.start()

    async def leftovers(session: Session, title: str, key: str, how: str, proxy: dict, via: tuple, change=None) -> None:
        requests, before, resolved, names = [], set(), [], 1 if via[0] == "direct" else 2
        for attempt in range(ATTEMPTS):
            name = f"{key}-{attempt}"
            left, headers = await session.left_behind(name, how, proxy, change)
            requests, before, resolved = requests + left, before | headers, resolved + session.resolved(name)
            by_name = {request["host"].endswith(ZONE) for request in requests}
            if len(by_name) == names or routes(left) - {via}:
                break
        if via[0] == "direct":
            check(f"{title}: they connect by themselves", routes(requests) == {via} and bool(resolved), routes(requests))
        else:
            check(f"{title}: all go through the {via[0]} proxy", routes(requests) == {via} and len(by_name) == 2,
                  f"{len(by_name)} of 2 targets, {routes(requests)}")
            check(f"{title}: this machine resolves no name", not resolved, resolved)
        after = {request["identity"] for request in requests}
        check(f"{title}: with the headers the page's had", bool(before) and after == before, after ^ before)

    for scheme in ("socks5", "http"):
        contexts, launches = own.settings(scheme, "context"), launch.settings(scheme, "launch")
        for given, via in (("context", ("context's", "context")), ("launch", ("launch's", "launch")),
                           ("both", ("context's", "context"))):
            async with Session(wire, {} if given == "context" else launches) as session:
                for how in LEAVE:
                    await leftovers(session, f"{scheme}, proxy on {given}, {how}", f"{scheme}-{given}-{how}", how,
                                    {} if given == "launch" else contexts, via)
                if given != "context":
                    continue

                settings = {"type": {"socks5": "socks"}.get(scheme, scheme), "host": "127.0.0.1", "port": launch.port,
                            "bypass": [], "username": "changed", "password": "secret"}
                change = REGISTRY + (
                    "const context = [...registry._userContextIdToBrowserContext.values()].at(-1); "
                    f"context.setProxy({json.dumps(settings)}); return true;")
                await leftovers(session, f"{scheme}, a proxy that was changed", f"{scheme}-changed", "redirect", contexts,
                                ("launch's", "changed"), lambda: session.js(change))

                for ending in ("page.close()", "a crash"):
                    key = f"{scheme}-{'page' if ending == 'page.close()' else 'crash'}"
                    await ended(session, wire, key, contexts, ending)
                    requests = wire.of(key)
                    around = [request for request in requests if request["via"] == "direct"]
                    arrives = ending == "a crash" or routes(requests) == {via}
                    check(f"{scheme}, after {ending}: nothing goes around the proxy",
                          arrives and not around and not session.resolved(key), (routes(requests), session.resolved(key)))

                closed, opened = await contended(session, wire, own, scheme)
                check(f"{scheme}, two usernames at one proxy: each context keeps its own",
                      closed == {"closed"} and opened == {"open"}, f"closed one's {closed}, open one's {opened}")

                key = f"{scheme}-unowned"
                _, target = wire.targets(key)
                await session.js(UNOWNED % (target, target))
                await wire.until(lambda: wire.of(key))
                check(f"{scheme}, a container no context had: not direct", routes(wire.of(key)) == {via},
                      routes(wire.of(key)))

                bypassed = {"proxy": {**contexts["proxy"], "bypass": ADDRESS}}
                requests, _ = await session.left_behind(f"{scheme}-bypass", "redirect", bypassed)
                ways = {(request["via"], request["host"].endswith(ZONE)) for request in requests}
                check(f"{scheme}, an address on the proxy's bypass list: direct, and the name not",
                      ways == {("direct", False), (via[0], True)} and not session.resolved(f"{scheme}-bypass"), ways)

                await session.js(REUSE)
                await leftovers(session, f"{scheme}, a container a proxied context had", f"{scheme}-reused", "redirect", {},
                                ("direct", None))
                await leftovers(session, f"{scheme}, a context without a proxy beside it", f"{scheme}-beside", "redirect", {},
                                ("direct", None))

        for given in ("context", "launch"):
            key = f"{scheme}-quit-{given}"
            async with Session(wire, launches if given == "launch" else {}) as session:
                wire.release.clear()
                context, page = await session.open(key, contexts if given == "context" else {})
                for how in ("beacon", "keepalive", "redirect"):
                    await page.evaluate(LEAVE[how], wire.targets(key))
                await wire.until(lambda: wire.held(key))
                await session.browser.close()
                wire.release.set()
                await asyncio.sleep(2)
                check(f"{scheme}, proxy on {given}, after browser.close(): nothing goes around the proxy",
                      "direct" not in {via for via, _ in routes(wire.of(key))} and not session.resolved(key),
                      (routes(wire.of(key)), session.resolved(key)))

    async with Session(wire, {}) as session:
        for how in LEAVE:
            await leftovers(session, f"no proxy, {how}", f"none-{how}", how, {}, ("direct", None))
    print(f"{total - failed}/{total} checks passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
