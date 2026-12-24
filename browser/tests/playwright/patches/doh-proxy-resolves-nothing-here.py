"""
Verify a browser that resolves names by DoH through its SOCKS5 proxy asks
this machine's resolver nothing, its DoH server's name included.

With proxy_dns='doh' every lookup is a DoH request through the launch proxy,
and the exit resolves the DoH request's own host (docs/proxy-dns.md). DNS
prefetch stays on, and Firefox prefetched the host of every DoH request unless
an HTTP proxy carried it. TRR never answers for its own server's name, so that
prefetch asked this machine's resolver: a resolver beside the user saw which
DoH server the browser uses, at every launch. uBlock Origin turns prefetch off
once it has started, so the guard launches without it, as the browser is
until then.

The guard serves the uBlock Origin guard's site and DoH resolver, the resolver
at a name only the proxy resolves, behind a SOCKS5 proxy on this machine, and
loads the site's page. The resolver announces HTTP/3 (Alt-Svc) and answers
over it, as public ones do. Firefox sends a proxied query over TCP whatever
the resolver announces; when the announcement still chose the connection, the
first query after it went over QUIC and the others waited for ever, so no new
name resolved. It checks that:

    * the page loads, so its names were resolved by DoH through the proxy;
    * names first asked for after the resolver has announced HTTP/3 are
      resolved too, all at once, and the resolver is sent no QUIC;
    * the proxy is given the resolver's name alone;
    * no name is resolved by this machine (nsHostResolver's log).

    python browser/tests/playwright/patches/doh-proxy-resolves-nothing-here.py
"""

import asyncio
import importlib.util
import re
import shutil
import sys
import tempfile
from pathlib import Path

from aioquic.h3.events import DataReceived

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from helpers import Marionette, free_port, marionette_args, marionette_env, resolve_binary  # noqa: E402

# The site, resolver, proxy and authority of the uBlock Origin guard.
_spec = importlib.util.spec_from_file_location("ublock_connections_socks5", HERE / "ublock-connections-socks5.py")
site = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(site)

relayed = site.record.relayed

# Names asked for together once the resolver has announced HTTP/3. A name that
# does not resolve leaves its fetch pending.
LATER = [f"later{n}.{site.ZONE}" for n in range(4)]
FETCH_ALL = """urls => Promise.all(urls.map(url => Promise.race([
  fetch(url, {mode: 'no-cors'}).then(() => 'ok', e => 'error: ' + e),
  new Promise(done => setTimeout(done, 10000, 'pending')),
])))"""

NATIVE = re.compile(r"Calling getaddrinfo for host \[([^\]]+)\]")


async def answer_over_http3(resolver, port: int, cert: str, key: str, connections: list):
    """The resolver over HTTP/3, at the port it answers TCP on. Notes the
    connections it is sent."""

    class Doh(relayed.QuicConnectionProtocol):
        def __init__(self, *args, **kwargs) -> None:
            super().__init__(*args, **kwargs)
            self.h3, self.bodies = None, {}
            connections.append(self)

        def quic_event_received(self, event) -> None:
            if isinstance(event, relayed.ProtocolNegotiated):
                self.h3 = relayed.H3Connection(self._quic)
            for ev in self.h3.handle_event(event) if self.h3 else ():
                if isinstance(ev, DataReceived):
                    self.bodies[ev.stream_id] = self.bodies.get(ev.stream_id, b"") + ev.data
                    if ev.stream_ended:
                        asyncio.ensure_future(self.reply(ev.stream_id))

        async def reply(self, stream: int) -> None:
            answer = await resolver.answer(self.bodies.pop(stream))
            self.h3.send_headers(stream, [(b":status", b"200"), (b"content-type", b"application/dns-message"),
                                          (b"content-length", str(len(answer)).encode())])
            self.h3.send_data(stream, answer, end_stream=True)
            self.transmit()

    quic = relayed.QuicConfiguration(is_client=False, alpn_protocols=relayed.H3_ALPN)
    quic.load_cert_chain(cert, key)
    return await relayed.serve(site.ADDRESS, port, configuration=quic, create_protocol=Doh)


async def main() -> int:
    from camoucat import DefaultAddons
    from camoucat.async_api import AsyncCamoucat

    if shutil.which("docker") is None:
        print("  FAIL docker is needed to give this host a public address")
        return 1
    tmp = tempfile.TemporaryDirectory()
    cert, key, trust = site.authority(tmp.name)
    log = tempfile.TemporaryDirectory()
    address = site.record.PublicAddress()
    network = site.Network(cert, key, site.NEAR)
    proxy = site.record.DistantProxy(local=True)
    quic = None
    try:
        await network.start()
        network.resolver.ports.update({name: network.site.port for name in LATER})
        doh_port = int(network.doh_by_name.split(":")[2].split("/")[0])
        over_quic = []
        quic = await answer_over_http3(network.resolver, doh_port, cert, key, over_quic)
        network.resolver.alt_svc = b'h3=":%d"; ma=3600' % doh_port
        proxy.names = {f"doh.{site.ZONE}": site.ADDRESS}
        port = free_port()
        browser = await AsyncCamoucat(
            headless=True, executable_path=str(resolve_binary()), geoip=False, i_know_what_im_doing=True,
            args=marionette_args(), exclude_addons=[DefaultAddons.UBO],
            env={**marionette_env(), "MOZ_LOG": "append,nsHostResolver:5", "MOZ_LOG_FILE": f"{log.name}/resolver"},
            proxy={"server": await proxy.start()}, proxy_dns="doh",
            firefox_user_prefs={
                # The launcher's proxy_dns='doh' is in force, at this
                # resolver's name. It answers over HTTP/2 and reads no
                # header, so the query has to be the request's body.
                "network.trr.uri": network.doh_by_name, "network.trr.useGET": False,
                "network.http.http3.disable_when_third_party_roots_found": False, "marionette.port": port},
        ).__aenter__()
        try:
            # Marionette's session needs a window to attach to.
            window = await browser.new_page()
            marionette = Marionette(port)
            try:
                await asyncio.to_thread(marionette.js, trust)
            finally:
                marionette.close()
            await window.close()
            page = await (await browser.new_context()).new_page()
            response = await page.goto(network.url)
            later = await page.evaluate(FETCH_ALL, [f"https://{name}:{network.site.url_port}/" for name in LATER])
        finally:
            await browser.close()
    finally:
        if quic:
            quic.close()
        network.close()
        proxy.close()
        address.close()
    resolved = sorted({name for path in Path(log.name).iterdir()
                       for name in NATIVE.findall(path.read_text(errors="replace"))})
    given = sorted({host for atyp, host, _ in proxy.connects if atyp == 3})
    checks = [
        ("the page loads through the proxy", bool(response and response.ok), response and response.status),
        ("names asked for after the resolver has announced HTTP/3 are resolved, over TCP",
         later == ["ok"] * len(LATER) and not over_quic, (later, len(over_quic))),
        ("the proxy is given the resolver's name alone", given == [f"doh.{site.ZONE}"], given),
        ("no name is resolved by this machine", not resolved, resolved),
    ]
    for name, ok, detail in checks:
        print(f"  {'PASS' if ok else 'FAIL'} {name}: {detail}")
    passed = sum(ok for _, ok, _ in checks)
    print(f"{passed}/{len(checks)} checks passed")
    return 0 if passed == len(checks) else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
