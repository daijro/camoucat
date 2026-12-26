"""
Verify a request never joins a connection that goes around its proxy, or through
another one.

Firefox sends a request over the HTTP/2 connection it already has to another
host, when both names have an address in common, or the server names the host in
an ORIGIN frame (RFC 8336), and the certificate covers both. What it compares
left out the proxy. With a bypass list, one context has direct connections
beside proxied ones, and a proxied host's request left over the direct
connection of a bypassed host on the same server, which then had this machine's
address and the proxied session's cookies together. By default only Firefox's
partition keys keep the two apart, which differ when one connection is proxied;
privacy.partition.network_state.connection_with_proxy makes them the same, and
the guard sets it.

The guard runs an HTTP/2 server for two hosts at one address, a DoH resolver
that gives both that address, and two SOCKS5 proxies. The server notes, for
every connection, the name it was opened for, which proxy it came from if any,
and how many requests it carried.

What PASS means, for a proxy given addresses and hosts that share one, and for a
proxy given names and a server that sends an ORIGIN frame:
    * the proxied host is reached through the proxy, over a connection opened
      for it, after the bypassed host has a direct connection;
    * the bypassed host is reached directly, over a connection opened for it,
      after the proxied host has one through the proxy;
    * a host that a PAC file gives a proxy of its own is reached through that
      one, after the other host has a connection through its proxy;
    * with no proxy the second host joins the first one's connection, so the
      server is one Firefox does this with (the guard's reference), and it
      still does between two proxied hosts of a proxy given addresses.

    python browser/tests/playwright/patches/proxy-bypass-coalescing.py
"""

import asyncio
import importlib.util
import shutil
import ssl
import struct
import subprocess
import sys
import tempfile
from pathlib import Path
from urllib.parse import quote

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from helpers import Marionette, free_port, marionette_args, marionette_env, resolve_binary  # noqa: E402

_spec = importlib.util.spec_from_file_location("https_record_socks5", HERE / "http3-https-record-socks5.py")
record = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(record)

ZONE, ADDRESS = record.ZONE, record.ADDRESS
AROUND, THROUGH = f"around.{ZONE}", f"through.{ZONE}"
# What the server sees a connection come from: each proxy's own address.
EXITS = {"127.0.0.9": "proxy 1", "127.0.0.10": "proxy 2"}
SERVED = b"<!doctype html><title>ok</title>"

# With credentials, as the navigation: Firefox keeps the connections of
# requests without them apart.
FETCH = """url => fetch(url, {mode: 'no-cors', credentials: 'include', cache: 'no-store'})
  .then(() => 'answered', e => String(e))"""


class Proxy(record.relayed.Socks5Proxy):
    """The Alt-Svc guard's proxy, going out from an address of its own."""

    def __init__(self, exit_address: str) -> None:
        super().__init__(ADDRESS)
        self.exit = exit_address

    async def handle(self, reader, writer) -> None:
        _, count = await reader.readexactly(2)
        await reader.readexactly(count)
        writer.write(b"\x05\x00")
        _, cmd, _, atyp = await reader.readexactly(4)
        host, port = await record.relayed.read_addr(reader, atyp)
        if cmd != 1:
            writer.write(b"\x05\x07\x00\x01" + bytes(6))
            return
        up_reader, up_writer = await asyncio.open_connection(
            self.names.get(host, host), port, local_addr=(self.exit, 0))
        writer.write(b"\x05\x00\x00\x01" + bytes(6))

        async def pipe(src, dst) -> None:
            try:
                while data := await src.read(65536):
                    dst.write(data)
                    await dst.drain()
            except (ConnectionError, OSError):
                pass
            finally:
                dst.close()

        await asyncio.gather(pipe(reader, up_writer), pipe(up_reader, writer))


class Server:
    """Both hosts over HTTP/2, every request answered with SERVED."""

    def __init__(self, cert: str, key: str, origin_frame: bool) -> None:
        self.origin_frame = origin_frame
        self.connections = []
        self._tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self._tls.load_cert_chain(cert, key)
        self._tls.set_alpn_protocols(["h2"])
        self._tls.sni_callback = lambda tls, name, _context: setattr(tls, "guard_name", name)

    async def start(self) -> None:
        self._server = await asyncio.start_server(self.serve, ADDRESS, 0, ssl=self._tls)
        self.port = self._server.sockets[0].getsockname()[1]

    async def serve(self, reader, writer) -> None:
        def frame(kind: int, flags: int, stream: int, payload: bytes = b"") -> None:
            writer.write(len(payload).to_bytes(3, "big") + bytes((kind, flags)) + struct.pack("!I", stream) + payload)

        seen = {"for": writer.get_extra_info("ssl_object").guard_name.split(".")[0],
                "from": EXITS.get(writer.get_extra_info("peername")[0], "this machine"), "requests": 0}
        try:
            await reader.readexactly(24)
            self.connections.append(seen)
            frame(4, 0, 0)
            if self.origin_frame:
                origins = [f"https://{host}:{self.port}".encode() for host in (AROUND, THROUGH)]
                frame(12, 0, 0, b"".join(struct.pack("!H", len(o)) + o for o in origins))
            while True:
                header = await reader.readexactly(9)
                kind, flags, stream = header[3], header[4], struct.unpack("!I", header[5:])[0]
                payload = await reader.readexactly(int.from_bytes(header[:3], "big"))
                if kind == 4 and not flags & 1:
                    frame(4, 1, 0)
                elif kind == 6 and not flags & 1:
                    frame(6, 1, 0, payload)
                elif kind == 1:
                    seen["requests"] += 1
                    # :status 200, and content-type as a literal.
                    frame(1, 4, stream, b"\x88\x0f\x10\x09text/html")
                    frame(0, 1, stream, SERVED)
        except (ConnectionError, ssl.SSLError, asyncio.IncompleteReadError):
            pass
        finally:
            writer.close()

    def close(self) -> None:
        self._server.close()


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
         "-subj", "/CN=proxy-bypass-coalescing guard", "-addext", "basicConstraints=critical,CA:TRUE"],
        ["req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", key, "-out", cert, "-days", "2",
         "-subj", "/CN=origin", "-CA", ca, "-CAkey", ca_key,
         "-addext", f"subjectAltName=IP:{ADDRESS},DNS:*.{ZONE}", "-addext", "basicConstraints=critical,CA:FALSE"],
    ):
        subprocess.run(["openssl", *command], check=True, capture_output=True)
    ca_der = "".join(Path(ca).read_text().splitlines()[1:-1])
    trust = ("Cc['@mozilla.org/security/x509certdb;1'].getService(Ci.nsIX509CertDB)"
             f".addCertFromBase64('{ca_der}', 'C,,'); return true;")

    async def visit(given: str, bypass: str, first: str, second: str, apart: bool = False) -> tuple:
        """The connections the server saw for a navigation to one host and a
        request to the other from its page. `given` is what the proxy is
        given, "" for no proxy. `apart` gives THROUGH a proxy of its own."""
        server, resolver = Server(cert, key, given == "names"), record.Resolver(cert, key)
        proxy, other = (Proxy(address) for address in EXITS)
        await server.start()
        resolver.http2, resolver.alpn = True, (b"h2",)
        resolver.ports = {AROUND: server.port, THROUGH: server.port}
        proxy.names = other.names = {AROUND: ADDRESS, THROUGH: ADDRESS}
        servers = [await proxy.start(), await other.start()]
        settings = {"server": servers[0], **({"bypass": bypass} if bypass else {})}
        # A context's own proxy is given names; the bypassed host's name is
        # then this browser's to resolve, which the resolver does.
        prefs = {"network.trr.mode": 3, "network.trr.uri": await resolver.start(),
                 "network.trr.confirmationNS": "skip", "network.trr.useGET": False,
                 "privacy.partition.network_state.connection_with_proxy": True}
        if apart:
            first_proxy, second_proxy = (at.split("//")[1] for at in servers)
            prefs |= {"network.proxy.type": 2, "network.proxy.socks5_remote_dns": given == "names",
                      "network.proxy.autoconfig_url": "data:application/x-ns-proxy-autoconfig,"
                      + quote(f"""function FindProxyForURL(url, host) {{
                          if (host == "{AROUND}") return "SOCKS5 {first_proxy}";
                          if (host == "{THROUGH}") return "SOCKS5 {second_proxy}";
                          return "DIRECT";
                      }}""")}
        port = free_port()
        browser = await AsyncCamoucat(
            headless=True, executable_path=str(resolve_binary()), geoip=False, i_know_what_im_doing=True,
            args=marionette_args(), env=marionette_env(), exclude_addons=[DefaultAddons.UBO],
            proxy=settings if given == "addresses" and not apart else None, firefox_user_prefs={**prefs, "marionette.port": port},
        ).__aenter__()

        def trust_authority() -> None:
            marionette = Marionette(port)
            try:
                marionette.js(trust)
            finally:
                marionette.close()

        try:
            window = await browser.new_page()
            await asyncio.to_thread(trust_authority)
            await window.close()
            page = await (await browser.new_context(**({"proxy": settings} if given == "names" and not apart else {}))).new_page()
            await page.goto(f"https://{first}:{server.port}/")
            answer = await page.evaluate(FETCH, f"https://{second}:{server.port}/")
        finally:
            await browser.close()
            for closing in (server, resolver, proxy, other):
                closing.close()
        return answer, [c for c in server.connections if c["requests"]]

    failed = total = 0
    address = record.PublicAddress()
    try:
        cases = [("no proxy: the second host joins the first one's connection (the guard's reference)",
                  ("", "", AROUND, THROUGH), [("around", "this machine")]),
                 ("a proxy given addresses, no bypass: the second host joins the first one's connection",
                  ("addresses", "", AROUND, THROUGH), [("around", "proxy 1")])]
        for given in ("addresses", "names"):
            how = "one address" if given == "addresses" else "an ORIGIN frame"
            cases += [
                (f"a proxy given {given}, two hosts with {how}: the proxied one does not join the bypassed one's "
                 "direct connection", (given, AROUND, AROUND, THROUGH), [("around", "this machine"), ("through", "proxy 1")]),
                (f"a proxy given {given}, two hosts with {how}: the bypassed one does not join the proxied one's "
                 "connection", (given, AROUND, THROUGH, AROUND), [("through", "proxy 1"), ("around", "this machine")]),
                (f"two proxies given {given}, two hosts with {how}: the second one's host does not join the first "
                 "one's connection", (given, "", AROUND, THROUGH, True),
                 [("around", "proxy 1"), ("through", "proxy 2")])]
        for what, arguments, expected in cases:
            answer, connections = await visit(*arguments)
            ok = answer == "answered" and [(c["for"], c["from"]) for c in connections] == expected
            total += 1
            failed += not ok
            print(f"  {'PASS' if ok else 'FAIL'}  {what}: {answer}, {connections}", flush=True)
    finally:
        address.close()
        tmp.cleanup()
    print(f"\n{total - failed}/{total} checks passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
