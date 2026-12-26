"""
Verify a SOCKS5 proxy that gives HTTP/3 no relay costs a page no more than a
network without UDP does, and never the browser.

Most SOCKS5 proxies carry no UDP. They refuse the UDP ASSOCIATE, or say nothing
to it, and Firefox's own timers then have to put the request on TCP. Behind a
proxy given names the TCP connection they started was refused inside Firefox,
which took the unknown address for a local one, so a request to an origin with
HTTP/3 waited 30 seconds and more; and while a proxy said nothing the timers
waited with it, without end. A relay that was granted and then lost took the
browser's main process down when one of those timers looked at it afterwards.

The guard runs an origin with HTTP/3 and one without, and a SOCKS5 proxy with
one fault at a time. A page fetches from twelve hosts of each at once, so the
time over TCP through the same proxy is measured beside it. Behind the proxy
given names HTTP/3 is known from Alt-Svc, and behind the one given addresses
from an HTTPS record, which are the two timers.

What PASS means:
    * a proxy that refuses the association: every request is answered within
      half a second of the slowest one that goes over TCP by itself;
    * a proxy that never answers for it: within two seconds of that;
    * a grant this machine has no route to: as if it were refused;
    * the proxy works again: new hosts are reached over HTTP/3;
    * relays that are granted after the page is gone, or after its requests went
      over TCP: every association is let go again;
    * relays that are granted once Firefox has closed the connections they are
      for: their associations are let go at once, and not kept for ever;
    * a relay that is granted and lost, with the timer of another request to
      the host due as the lost connection is let go: the browser lives;
    * with no proxy, a burst whose QUIC an origin refuses is paced as Firefox
      paces it.

    python browser/tests/playwright/patches/http3-socks5-no-relay.py
"""

import asyncio
import importlib.util
import os
import shutil
import signal
import socket
import ssl
import struct
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from helpers import Marionette, free_port, marionette_args, marionette_env, resolve_binary  # noqa: E402

_spec = importlib.util.spec_from_file_location("https_record_socks5", HERE / "http3-https-record-socks5.py")
record = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(record)
relayed = record.relayed

ZONE, ADDRESS = record.ZONE, record.ADDRESS
BURST = 12
REFUSED_SECONDS, SILENT_SECONDS = 0.5, 2.0
# A connection whose relay is lost during its handshake is let go when QUIC's
# closing period is over, 0.9 seconds later. A timer that runs between that and
# its removal, some microseconds, finds it. So the browser is stopped from
# before that until after it, with timers due all through the pause.
PAUSE = (0.84, 0.97)
LOST_ROUNDS, LOST_HOSTS, LOST_REQUESTS = 3, 5, 20
# How many requests go at once.
PACED = "network.http.pacing.requests.burst"
# How long one request may take before the page gives it up.
GIVE_UP_SECONDS = 10
# Firefox closes a QUIC connection that hears nothing for this long
# (network.http.http3.idle_timeout), and its association with it.
QUIC_IDLE_SECONDS = 30

FETCH = """([urls, limit]) => Promise.all(urls.map(async url => {
  const started = performance.now(), abort = new AbortController();
  setTimeout(() => abort.abort(), limit * 1000);
  try {
    await fetch(url + '?' + Math.random(), {mode: 'no-cors', cache: 'no-store', signal: abort.signal});
    return (performance.now() - started) / 1000;
  } catch (e) {
    return String(e);
  }
}))"""


# Two requests for each URL. The second waits for the browser's cache behind the
# first, and keeps the HTTP/3 route it was given when it was made; it starts
# when the first is aborted, which is after its host's relay was lost, and its
# timer is due 100 ms later.
LATE = """async ([urls, count, from, until]) => {
  const aborts = Array.from({length: count}, () => new AbortController());
  for (const url of urls)
    for (let i = 0; i < count; i++) {
      fetch(url + i, {mode: 'no-cors', signal: aborts[i].signal}).catch(() => 0);
      fetch(url + i, {mode: 'no-cors'}).catch(() => 0);
    }
  const started = performance.now();
  for (let i = 0; i < count; i++) {
    const due = started + from + i * (until - from) / count;
    await new Promise(r => setTimeout(r, Math.max(0, due - performance.now())));
    aborts[i].abort();
  }
}"""


class PlainOrigin(relayed.Origin):
    """The Alt-Svc guard's origin without the Alt-Svc: every request is TCP."""

    async def _serve_tcp(self, reader, writer) -> None:
        try:
            while (await reader.readline()) not in (b"\r\n", b""):
                pass
            writer.write(b"HTTP/1.1 200 OK\r\nConnection: close\r\nContent-Length: 2\r\n\r\nok")
            await writer.drain()
        except (ConnectionError, ssl.SSLError):
            pass
        finally:
            writer.close()


class FaultyProxy(relayed.Socks5Proxy):
    """The Alt-Svc guard's proxy with a fault, `now`, that can change:
    "refuse"; "silent", which never answers a UDP ASSOCIATE; "unroutable",
    which grants a relay at an IPv6 address no one has; "slow", which grants it
    after two and a half seconds; "held", which grants one that relays nothing
    once `release` is set; and "lost", which grants it, relays nothing
    and hangs up when lose() is called."""

    def __init__(self) -> None:
        super().__init__(ADDRESS)
        self.now = None
        self.open = set()  # the control connection of every association
        self.asked = 0
        self.release = asyncio.Event()
        self.held = []  # the control connections of the relays to lose

    async def handle(self, reader, writer) -> None:
        # The greeting and the request are read here, and put back for the
        # working proxy.
        greeting = await reader.readexactly(2)
        await reader.readexactly(greeting[1])
        writer.write(b"\x05\x00")
        request = await reader.readexactly(4)
        if request[1] != 3:
            return await super().handle(Replayed(b"\x05\x01\x00" + request, reader), Quiet(writer))
        await relayed.read_addr(reader, request[3])
        self.asked += 1
        self.open.add(writer)
        try:
            await self.associate(reader, writer)
        finally:
            self.open.discard(writer)

    async def associate(self, reader, writer) -> None:
        fault = self.now
        if fault == "refuse":
            writer.write(b"\x05\x07\x00\x01" + bytes(6))
            return
        if fault == "silent":
            await reader.read()
            return
        if fault == "unroutable":
            writer.write(b"\x05\x00\x00\x04" + socket.inet_pton(socket.AF_INET6, "2001:db8::1") + struct.pack("!H", 9))
            await reader.read()
            return
        if fault == "slow":
            await asyncio.sleep(2.5)
        if fault == "held":
            await self.release.wait()
        if fault == "lost":
            self.held.append(writer)
        if fault in ("held", "lost"):
            writer.write(b"\x05\x00\x00\x01" + socket.inet_aton("127.0.0.1") + struct.pack("!H", 9))
            await reader.read()
            return
        loop = asyncio.get_running_loop()
        _, relay = await loop.create_datagram_endpoint(
            lambda: relayed.Relay(self, writer), local_addr=("127.0.0.1", 0))
        relay.exit, _ = await loop.create_datagram_endpoint(lambda: relayed.Exit(relay), local_addr=(ADDRESS, 0))
        self.relays.append(relay)
        writer.write(b"\x05\x00\x00\x01" + socket.inet_aton("127.0.0.1")
                     + struct.pack("!H", relay.transport.get_extra_info("sockname")[1]))
        await writer.drain()
        await reader.read()
        relay.close()

    async def lose(self, count: int, browser: int) -> None:
        """Hangs up on `count` relays once they are granted, and stops the
        browser's main process while it lets go of their connections."""
        while len(self.held) < count:
            await asyncio.sleep(0.002)
        await asyncio.sleep(0.05)  # the first datagram is on its way
        lost = time.monotonic()
        for control in self.held:
            control.close()
        self.held, self.now = [], "refuse"
        await asyncio.sleep(lost + PAUSE[0] - time.monotonic())
        os.kill(browser, signal.SIGSTOP)
        try:
            await asyncio.sleep(PAUSE[1] - PAUSE[0])
        finally:
            os.kill(browser, signal.SIGCONT)


class Replayed:
    """A stream whose first bytes were read already."""

    def __init__(self, first: bytes, reader) -> None:
        self.first, self.reader = first, reader

    async def readexactly(self, count: int) -> bytes:
        taken, self.first = self.first[:count], self.first[count:]
        return taken + (await self.reader.readexactly(count - len(taken)) if len(taken) < count else b"")

    async def read(self, count: int = -1) -> bytes:
        return await self.reader.read(count)


class Quiet:
    """A writer that keeps back the answer to a greeting already answered."""

    def __init__(self, writer) -> None:
        self.writer, self.greeted = writer, False

    def write(self, data: bytes) -> None:
        if self.greeted:
            self.writer.write(data)
        self.greeted = True

    async def drain(self) -> None:
        await self.writer.drain()

    def close(self) -> None:
        self.writer.close()


async def main() -> int:
    from camoucat import DefaultAddons
    from camoucat.async_api import AsyncCamoucat

    if shutil.which("docker") is None:
        print("  FAIL docker is needed to give this host a public address")
        return 1
    tmp = tempfile.TemporaryDirectory()
    ca, ca_key, cert, key = (f"{tmp.name}/{name}.pem" for name in ("ca", "ca-key", "cert", "key"))
    for command in (
        ["req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", ca_key, "-out", ca, "-days", "2",
         "-subj", "/CN=http3-socks5-no-relay guard", "-addext", "basicConstraints=critical,CA:TRUE"],
        ["req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", key, "-out", cert, "-days", "2",
         "-subj", "/CN=origin", "-CA", ca, "-CAkey", ca_key,
         "-addext", f"subjectAltName=IP:{ADDRESS},DNS:*.{ZONE}", "-addext", "basicConstraints=critical,CA:FALSE"],
    ):
        subprocess.run(["openssl", *command], check=True, capture_output=True)
    ca_der = "".join(Path(ca).read_text().splitlines()[1:-1])
    trust = ("Cc['@mozilla.org/security/x509certdb;1'].getService(Ci.nsIX509CertDB)"
             f".addCertFromBase64('{ca_der}', 'C,,'); return true;")

    async def origin(kind=relayed.Origin) -> relayed.Origin:
        while True:
            o = kind(ADDRESS, cert, key)
            try:
                await o.start()
                return o
            except OSError:  # the port is free for TCP and taken for UDP
                continue

    checks = []

    async def run(given: str) -> None:
        """Every fault with one browser, behind a proxy given names or
        addresses, or with none and an origin that refuses QUIC."""
        h3, tcp, resolver, proxy = await origin(), await origin(PlainOrigin), record.Resolver(cert, key), FaultyProxy()
        resolver.http2 = True
        serial = iter(range(100000))
        hosts = [f"m{next(serial)}.{ZONE}" for _ in range(BURST * 9 + LOST_ROUNDS * LOST_HOSTS)]
        plain = [f"t{i}.{ZONE}" for i in range(BURST)]
        fresh = iter(hosts)
        prefs = {"network.http.http3.disable_when_third_party_roots_found": False}
        server = {"server": await proxy.start()}
        proxy.names = dict.fromkeys(hosts + plain, ADDRESS)
        if given != "names":
            resolver.ports = dict.fromkeys(hosts, h3.port)
            resolver.ports.update(dict.fromkeys(plain, 1))  # names no port of the origin's
            prefs |= {"network.trr.mode": 3, "network.trr.uri": await resolver.start(),
                      "network.trr.confirmationNS": "skip", "network.trr.useGET": False}
        else:
            prefs["network.http.http3.alt-svc-mapping-for-testing"] = ",".join(
                f"{host};h3=:{h3.port}" for host in hosts)
        port = free_port()
        browser = await AsyncCamoucat(
            headless=True, executable_path=str(resolve_binary()), geoip=False, i_know_what_im_doing=True,
            args=marionette_args(), env=marionette_env(), exclude_addons=[DefaultAddons.UBO],
            proxy=server if given == "addresses" else None, firefox_user_prefs={**prefs, "marionette.port": port},
        ).__aenter__()

        def chrome(*scripts) -> object:
            """What the last of the scripts returns."""
            marionette = Marionette(port)
            try:
                return [marionette.js(script) for script in scripts][-1]
            finally:
                marionette.close()

        window = await browser.new_page()
        main_process = await asyncio.to_thread(chrome, trust, "return Services.appinfo.processID;")
        await window.close()
        options = {"proxy": server} if given == "names" else {}

        def check(what: str, ok: bool, seen) -> None:
            checks.append(ok)
            behind = f"a proxy given {given}" if given != "nothing" else "no proxy"
            print(f"  {'PASS' if ok else 'FAIL'}  {behind}, {what}: {seen}", flush=True)

        def urls(names, target) -> list:
            return [f"https://{name}:{target.port}/" for name in names]

        async def burst() -> tuple:
            """The slowest of BURST requests to new hosts with HTTP/3, that of
            as many without it, and the errors."""
            page = await (await browser.new_context(**options)).new_page()
            await page.goto(urls(plain[:1], tcp)[0])
            names = [next(fresh) for _ in range(BURST)]
            both = await asyncio.gather(page.evaluate(FETCH, [urls(names, h3), GIVE_UP_SECONDS]),
                                        page.evaluate(FETCH, [urls(plain, tcp), GIVE_UP_SECONDS]))
            await page.context.close()
            errors = [took for took in both[0] + both[1] if isinstance(took, str)]
            slowest = [round(max((t for t in took if not isinstance(t, str)), default=GIVE_UP_SECONDS), 2)
                       for took in both]
            return *slowest, errors

        try:
            if given != "names":
                # Firefox lets a few requests of a burst go at once and paces the
                # rest. One sent to QUIC while it waited its turn lost it, and
                # started over TCP when the refused connections were gone. The
                # first burst shows it, as Firefox paces no other after that.
                # With no proxy Firefox's pacing is left as it is.
                page = await (await browser.new_context()).new_page()
                await page.goto(urls(plain[:1], tcp)[0])
                await asyncio.to_thread(chrome, f"Services.prefs.setIntPref('{PACED}', 1); return 1;")
                proxy.now = "refuse"
                if given == "nothing":
                    h3._quic.close()
                took = await page.evaluate(FETCH, [urls([next(fresh) for _ in range(BURST)], h3), GIVE_UP_SECONDS])
                await asyncio.to_thread(chrome, f"Services.prefs.clearUserPref('{PACED}'); return 1;")
                await page.context.close()
                proxy.now = None
                slowest = max((t for t in took if not isinstance(t, str)), default=GIVE_UP_SECONDS)
                if given == "nothing":
                    # Until the connections the refused ones left behind are gone,
                    # which takes 0.9 s.
                    check("QUIC refused, paced: held back as in Firefox, and served",
                          all(not isinstance(t, str) for t in took) and slowest > REFUSED_SECONDS, f"{slowest:.2f} s")
                    return
                check(f"refuse, paced: requests take at most {REFUSED_SECONDS} s",
                      all(not isinstance(t, str) and t <= REFUSED_SECONDS for t in took), f"{slowest:.2f} s")
            await burst()  # the connections a browser makes once
            for fault, limit in (("refuse", REFUSED_SECONDS), ("silent", SILENT_SECONDS),
                                 ("unroutable", REFUSED_SECONDS)):
                proxy.now, asked, before = fault, proxy.asked, len(h3.h3_peers)
                slowest, beside, errors = await burst()
                check(f"{fault}: requests are at most {limit} s behind plain TCP",
                      not errors and slowest <= beside + limit and proxy.asked > asked and len(h3.h3_peers) == before,
                      f"{slowest} s, TCP {beside} s, {proxy.asked - asked} associations asked for, {errors[:2]}")
            proxy.now, before = None, len(h3.h3_peers)
            slowest, beside, errors = await burst()
            check("working again: new hosts are reached over HTTP/3",
                  not errors and len(h3.h3_peers) - before >= BURST,
                  f"{len(h3.h3_peers) - before} of {BURST}, slowest {slowest} s, {errors[:2]}")

            # Relays granted after the page has gone, and after its requests
            # have been answered over TCP.
            page = await (await browser.new_context(**options)).new_page()
            await page.goto(urls(plain[:1], tcp)[0])
            proxy.now, before = "slow", set(proxy.open)
            names = [next(fresh) for _ in range(BURST)]
            await page.evaluate("urls => { for (const url of urls) fetch(url, {mode: 'no-cors'}).catch(() => 0); }",
                                urls(names, h3))
            await asyncio.sleep(1)
            waiting = proxy.open - before
            await page.context.close()
            await burst()
            waiting, asked_at = proxy.open - before | waiting, time.monotonic()
            while waiting & proxy.open and time.monotonic() < asked_at + QUIC_IDLE_SECONDS + 10:
                await asyncio.sleep(0.1)
            check("slow: every association is let go", len(waiting) >= 2 * BURST and not waiting & proxy.open,
                  f"{len(waiting)} associations, {len(waiting & proxy.open)} open {time.monotonic() - asked_at:.0f} s later")

            if given == "addresses":
                # Relays granted after their connections are closed. Firefox closes
                # one that carries no request when it stops using the connections
                # it has, as a reload past the cache makes it do. The page gives its
                # requests up first, before TCP is due to start. Behind a proxy
                # given names a placeholder keeps the connection until its
                # handshake is over. A connection that was still kept is let go
                # when it has been idle for long enough; one that was closed,
                # and granted its relay after that, held it for ever.
                page = await (await browser.new_context(**options)).new_page()
                await page.goto(urls(plain[:1], tcp)[0])
                proxy.now, before = "held", set(proxy.open)
                await page.evaluate(FETCH, [urls([next(fresh) for _ in range(BURST)], h3), 1])
                closed = proxy.open - before
                await asyncio.to_thread(chrome, "Services.obs.notifyObservers(null, 'net:prune-all-connections'); return 1;")
                await asyncio.sleep(0.2)
                granted, waiting = time.monotonic(), closed & proxy.open
                proxy.now = "refuse"
                proxy.release.set()
                while waiting & proxy.open and time.monotonic() < granted + QUIC_IDLE_SECONDS + 10:
                    await asyncio.sleep(0.05)
                took = time.monotonic() - granted
                check("held until the connections are closed: every association is let go",
                      len(waiting) >= BURST and not waiting & proxy.open,
                      f"{len(waiting)} associations, {len(waiting & proxy.open)} open {took:.1f} s after the grant")
                await page.context.close()
                return  # a lost relay is met by the same code, and tried with names
            page = await (await browser.new_context(**options)).new_page()
            await page.goto(urls(plain[:1], tcp)[0])
            lost, alive, detail = 0, True, ""
            try:
                for _ in range(LOST_ROUNDS):
                    names, proxy.now = [next(fresh) for _ in range(LOST_HOSTS)], "lost"
                    losing = asyncio.ensure_future(proxy.lose(LOST_HOSTS, main_process))
                    await page.evaluate(LATE, [urls(names, h3), LOST_REQUESTS, 800, 900])
                    await asyncio.wait_for(losing, 10)
                    lost += LOST_HOSTS
                    alive = await asyncio.wait_for(page.evaluate("() => 7"), 10) == 7
            except Exception as error:
                alive, detail = False, (str(error) or repr(error)).splitlines()[0][:120]
            check("lost: the browser lives", alive, f"{lost} relays lost, {detail}")
        finally:
            try:
                await browser.close()
            except Exception:  # it is gone, which the last check says
                pass
            for closing in (h3, tcp, proxy, *([resolver] if given != "names" else [])):
                closing.close()

    address = record.PublicAddress()
    try:
        for given in ("names", "addresses", "nothing"):
            await run(given)
    finally:
        address.close()
        tmp.cleanup()
    print(f"\n{sum(checks)}/{len(checks)} checks passed")
    return 0 if all(checks) else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
