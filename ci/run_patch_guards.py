#!/usr/bin/env python3
"""Patch-guard gates: browser/tests/playwright/patches/*.py, one standalone guard per shipped behaviour.

Whether the patches *apply* is the build's job (browser/scripts/patch.py fails it).
These check that what they do still works in the built browser -- the most
direct evidence that a Firefox bump did not quietly neuter a patch that still
applies cleanly, which is the failure mode a compile check cannot catch.

The guards fall into three groups, each its own suite and CI job:

  spoofing    a spoofed value still reaches the page and holds together
  automation  Playwright stays invisible to the page and never deadlocks it
  parity      what a page, or the OS, can observe matches stock Firefox

Each guard is a standalone script exiting 0 or 1. Policy allows zero failures.
Every guard belongs to exactly one group (ci/tests checks this), so a new one
cannot be left out of CI.

Run:
    python3 -m ci.run_patch_guards --binary /path/to/camoucat-bin
    python3 -m ci.run_patch_guards --binary /path/to/camoucat-bin --group automation
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from . import results as evidence
from ._util import EVIDENCE_DIR, REPO_ROOT, log, run

GUARD_DIR = REPO_ROOT / "browser" / "tests" / "playwright" / "patches"


GROUPS: Dict[str, Tuple[str, ...]] = {
    "spoofing": (
        "animation-timing",
        "audio-matches-stock",
        "baseline-protections",
        "config-round-trip",
        "context-app-version",
        "context-font-local-routes",
        "context-http-user-agent",
        "context-lists-across-processes",
        "context-os-system-font",
        "cpu-vendor-estimates",
        "detached-window-stock-values",
        "display-scale-resolution",
        "emoji-fallback-font-faces",
        "fingerprint-setter-seal",
        "font-alias-allowlist",
        "geolocation-next-launch",
        "headless-claimed-screen",
        "ipv4-only-network",
        "locale-explicit-names",
        "media-codec-decoding-info",
        "media-devices-coherence",
        "native-line-break",
        "navigation-preconnect-proxied",
        "offscreen-webgl2-follows-canvas",
        "spoofed-voice-speaks",
        "startup-prefs",
        "startup-size-frame-extents",
        "system-font-alias-stall",
        "system-ui-font-spoofing",
        "timezone-local-time",
        "timezone-stable",
        "touchscreen-digitizer",
        "video-frame-canvas-protection",
        "webgl-live-state",
        "webgl-renderer-pair",
        "webgl-spoofed-limit-cost",
        "webauthn-client-capabilities",
        "webrtc-context-ip",
        "webrtc-port-range",
        "webrtc-proxy-local-network",
        "webrtc-proxy-no-udp-around",
        "webrtc-socks5-udp",
        "worker-config-reads",
    ),
    "automation": (
        "about-pages-load",
        "addons-install-once",
        "closed-page-released",
        "response-bodies-bounded",
        "context-process-isolation",
        "debug-logging-off",
        "download-options-legacy-interceptor",
        "driver-stack-frames",
        "extension-startup-gc",
        "fonts-ready-driver",
        "force-scope-access",
        "force-scope-access-locators",
        "humanize",
        "idle-window-trim",
        "input-ack-backstop",
        "input-after-page-close",
        "intercepted-request-headers",
        "isolated-evaluate",
        "long-press-no-link-preview",
        "main-world-eval",
        "main-world-eval-globals",
        "main-world-init-script",
        "mouse-boundary-sweep",
        "near-edge-mouse-deadlock",
        "new-page-context-close",
        "new-tab-context",
        "noop-mousemove-deadlock",
        "occluded-window-active",
        "pointer-lock-offscreen",
        "popup-window-first-request",
        "route-web-socket-isolated",
        "screencast-follows-scroll",
        "screenshot-canvas-release",
        "socks5-proxy-auth",
        "tab-switch-budget",
        "tracing-frame-snapshots",
        "trusted-events",
        "ubo-lists-frozen",
        "ubo-seeded-start",
        "visible-automation-cues",
        "webdriver-bidi-tabs",
        "worker-promise-attach",
    ),
    "parity": (
        "addon-tabs",
        "addon-tabs-while-driven",
        "bare-launch-host-fonts",
        "browser-ui-branding",
        "certificate-revocations",
        "contentaccessible-parity",
        "context-proxy-after-close",
        "context-proxy-browser-traffic",
        "css-device-size-fractional",
        "doh-proxy-resolves-nothing-here",
        "driven-bfcache",
        "driven-click-count",
        "driven-cross-site-frames",
        "driven-drag-gtk",
        "driven-empty-error",
        "driven-evaluate-globals",
        "driven-fill-paste",
        "driven-global-order",
        "driven-input-timestamp-grid",
        "driven-key-repeat",
        "driven-keys-page-change",
        "driven-move-coalescing",
        "driven-move-device-pixels",
        "driven-page-real-focus",
        "driven-right-click-order",
        "driven-wheel-notches",
        "enterprise-policies",
        "firefox-version-pin",
        "getter-cost-parity",
        "gfx-probes-packaged",
        "gnome-window-frame-headless",
        "headless-gpu-webrender",
        "headless-software-webgl",
        "home-directory-hidden",
        "http3-https-record-socks5",
        "http3-socks5-no-relay",
        "http3-socks5-udp",
        "https-first-proxy-dns",
        "juggler-initial-blank-context",
        "juggler-input-gate",
        "juggler-input-new-page",
        "nimbus-without-normandy",
        "no-background-traffic",
        "pac-failure-keeps-proxy",
        "playwright-window-size",
        "pointer-lock-unadjusted",
        "popup-blocker-parity",
        "popup-covered-click",
        "popup-window-size",
        "proxy-bypass-coalescing",
        "release-rollouts",
        "screenshot-leaves-page",
        "search-service-init",
        "socks5-optimistic-data",
        "startup-size-hold-yields",
        "stock-gpu-parity",
        "stock-parity-probes",
        "system-font-size-windows",
        "tracking-protection-lists",
        "ublock-connections-socks5",
        "update-url-firefox-version",
        "viewport-no-rdm",
        "virtual-display-window-visible",
        "webauthn-uvpaa-macos",
        "windows-crt-math",
        "windows-exe-manifest",
        "windows-keyboard",
        "windows-service-gpu-process",
        "windows-window-frame-headless",
    ),
}


# CI runs a group in this many parallel jobs.
SHARDS: Dict[str, int] = {"spoofing": 2, "automation": 2, "parity": 4}

# Guards that take over half a minute on a hosted runner, in seconds (run
# 52013564522). Only used to spread them evenly; a missing or stale entry makes
# a shard slower, never skips a guard.
SLOW: Dict[str, int] = {
    "addon-tabs-while-driven": 375, "http3-https-record-socks5": 166,
    "juggler-input-new-page": 158, "getter-cost-parity": 130,
    "http3-socks5-no-relay": 123, "search-service-init": 121,
    "context-proxy-after-close": 99, "http3-socks5-udp": 89,
    "socks5-optimistic-data": 72, "no-background-traffic": 64,
    "https-first-proxy-dns": 56, "pac-failure-keeps-proxy": 43,
    "driven-keys-page-change": 40, "gnome-window-frame-headless": 38,
    "ublock-connections-socks5": 33,
}


def gate_name(group: Optional[str], shard: Optional[int] = None) -> str:
    """patch_guards for the whole set, patch_guards_<group>[_<shard>] for a part."""
    name = f"patch_guards_{group}" if group else "patch_guards"
    return f"{name}_{shard}" if shard else name


def shard_of(names: List[str], index: int, count: int) -> List[str]:
    """Part `index` (from 1) of `count`: longest first, each to the lightest part."""
    parts: List[List[str]] = [[] for _ in range(count)]
    loads = [0] * count
    for name in sorted(names, key=lambda n: (-SLOW.get(n, 8), n)):
        lightest = loads.index(min(loads))
        parts[lightest].append(name)
        loads[lightest] += SLOW.get(name, 8)
    return sorted(parts[index - 1])


def guards() -> List[Path]:
    """Every guard script. helpers.py is a library, not a guard."""
    return sorted(p for p in GUARD_DIR.glob("*.py") if p.name != "helpers.py")


def leftover_browsers(binary: Path) -> List[str]:
    """Processes of the browser still running after a guard, with CPU seconds.

    Guards share one runner. A browser a guard failed to close keeps its
    content processes -- and any spinning workers -- alive into every later
    guard, which then sees a slower machine than it was written for. On Linux
    those content processes run plugin-container, which sits beside the binary.
    """
    binary = binary.resolve()
    exes = {str(binary), str(binary.parent / "plugin-container")}
    ticks = os.sysconf("SC_CLK_TCK")
    found = []
    for proc in Path("/proc").glob("[0-9]*"):
        try:
            if os.readlink(proc / "exe") not in exes:
                continue
            fields = (proc / "stat").read_text().rsplit(")", 1)[1].split()
        except OSError:
            continue
        cpu = (int(fields[11]) + int(fields[12])) / ticks
        found.append(f"pid {proc.name} cpu {cpu:.1f}s")
    return found


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path)
    parser.add_argument("--evidence-dir", type=Path, default=EVIDENCE_DIR)
    parser.add_argument("--timeout", type=int, default=600, help="per guard")
    parser.add_argument("--only", nargs="*", help="run only these guard names")
    parser.add_argument("--group", choices=sorted(GROUPS), help="run one group (default: all)")
    parser.add_argument("--shard", help="I/N: run part I of N of the group")
    args = parser.parse_args(argv)

    from ._pytest import built_binary

    index, count = (int(n) for n in args.shard.split("/")) if args.shard else (None, 1)
    if index and not 1 <= index <= count:
        parser.error(f"--shard {args.shard}: want I/N with 1 <= I <= N")
    result = evidence.GateResult(gate=gate_name(args.group, index))
    binary = args.binary or built_binary()
    if not binary.exists():
        result.note(f"no built binary at {binary}")
        result.finish(evidence.ERROR).save(args.evidence_dir)
        return 1

    env = {
        # The guards drive the browser through the installed camoucat driver,
        # which resolves the binary from this variable rather than a packaged install.
        "CAMOUCAT_EXECUTABLE_PATH": str(binary),
    }

    selected = [
        g for g in guards()
        if (not args.only or g.stem in args.only)
        and (not args.group or g.stem in GROUPS[args.group])
    ]
    if index:
        mine = shard_of([g.stem for g in selected], index, count)
        selected = [g for g in selected if g.stem in mine]
    if not selected:
        result.note("no guards found -- browser/tests/playwright/patches/ is empty or the filter matched nothing")
        result.finish(evidence.ERROR).save(args.evidence_dir)
        return 1

    failed: List[str] = []
    for guard in selected:
        proc = run([sys.executable, str(guard)], cwd=REPO_ROOT, env=env, timeout=args.timeout)
        outcome = evidence.PASS if proc.ok else evidence.FAIL
        result.record(f"patches/{guard.name}", outcome)
        if not proc.ok:
            failed.append(guard.name)
            tail = proc.combined().strip().splitlines()[-6:]
            result.note(f"{guard.name} failed ({proc.code}): " + " | ".join(t.strip() for t in tail))
            # The note keeps six lines; the job log gets all of it.
            log(f"  ✗ {guard.name} output:\n{proc.combined().strip()}")
        else:
            log(f"  ✓ {guard.name}")
        leftovers = leftover_browsers(binary)
        if leftovers:
            log(f"  {guard.name} left {len(leftovers)} browser processes running: {', '.join(leftovers)}",
                level="WARN")

    passed = len(selected) - len(failed)
    result.note(f"{passed}/{len(selected)} guards passed")
    status = evidence.PASS if not failed else evidence.FAIL
    result.finish(status).save(args.evidence_dir)
    return 0 if status == evidence.PASS else 1


if __name__ == "__main__":
    sys.exit(main())
