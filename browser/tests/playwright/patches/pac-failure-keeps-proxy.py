"""
Verify a proxy auto-config script that fails does not take a page around its
proxy.

Juggler sets the proxy of a context or of the launch in a proxy filter.
Firefox asks its filters once it has an answer from the user's or the system's
PAC script. When the script threw, or returned nothing for a url, it went
direct without asking them: the site saw this machine's address, and its name
was resolved here, whatever proxy the context had. A script that cannot be
loaded was handled already, and is now what these count as.

What PASS means, for a script that answers, throws, returns nothing and cannot
be loaded:
    * behind a context's and a launch's SOCKS5 and HTTP proxy, every page is
      reached through the proxy, by name and by address;
    * this machine resolves none of the names, an http:// page's included,
      whose HTTPS record HTTPS-First looks up by itself;
    * with no proxy the page is still reached directly.

    python browser/tests/playwright/patches/pac-failure-keeps-proxy.py
"""

import asyncio
import importlib.util
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

# The proxies and the listener on this host's address of the closed context's guard.
_spec = importlib.util.spec_from_file_location("context_proxy_after_close", HERE / "context-proxy-after-close.py")
closed = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(closed)

SCRIPT = "data:application/x-ns-proxy-autoconfig,function FindProxyForURL(url, host) { %s }"
SCRIPTS = {
    "answers": SCRIPT % "return 'DIRECT';",
    "throws": SCRIPT % "throw 1;",
    "returns nothing": SCRIPT % "return '';",
    "cannot be loaded": "http://127.0.0.1:9/proxy.pac",
}


async def main() -> int:
    failed = total = 0
    folder = tempfile.TemporaryDirectory()
    wire = closed.Wire(closed.certificate(folder.name))
    await wire.start()
    proxy = closed.Proxy(wire, "the proxy")
    await proxy.start()
    for script, url in SCRIPTS.items():
        for scheme, given in (("socks5", "context"), ("http", "context"), ("socks5", "launch"), ("http", "launch"),
                              ("no", "")):
            settings = proxy.settings(scheme, "guard") if given else {}
            key = f"{script.replace(' ', '-')}-{scheme}-{given or 'proxy'}"
            prefs = {"network.proxy.type": 2, "network.proxy.autoconfig_url": url}
            async with closed.Session(wire, settings if given == "launch" else {}, prefs) as session:
                context = await session.browser.new_context(
                    ignore_https_errors=True, **(settings if given == "context" else {}))
                page = await context.new_page()
                # The last one is not served: the proxy refuses port 80.
                targets = wire.targets(key)[0 if given else 1:] + [f"http://plain-{key}.{closed.ZONE}/"] * bool(given)
                for target in targets:
                    try:
                        await page.goto(target)
                    except Exception:
                        pass
                resolved = session.resolved(key)
            routes = [request["via"] for request in wire.of(key)]
            ok = routes == ["the proxy"] * 2 and not resolved if given else routes == ["direct"]
            failed, total = failed + (not ok), total + 1
            print(f"  {'PASS' if ok else 'FAIL'}  a script that {script}, {f'{scheme} proxy on {given}' if given else 'no proxy'}:"
                  f" {routes}, resolved here: {resolved}", flush=True)
    print(f"{total - failed}/{total} checks passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
