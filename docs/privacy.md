# Privacy and background connections

Camoucat changes browser fingerprints for automation. It does not provide
anonymity, hide the network address used to reach a site, or prevent a site
from receiving information you submit. Browser settings and launcher telemetry
are separate controls.

## Media downloads and compatibility

Media-component downloads remain enabled. A fresh profile may contact Mozilla,
Cisco, and Google for Gecko Media Plugin metadata, OpenH264, and Widevine before
a page requests media. These components support H.264 and DRM; disabling their
downloads or provider changes functionality and page-visible capabilities.
Preserving those features requires allowing their necessary connections.

On v159.0-beta.54, a fresh macOS arm64 profile made requests to
`aus5.mozilla.org`, `ciscobinary.openh264.org`, `update.googleapis.com`,
`edgedl.me.gvt1.com`, and `www.google.com` in an isolated synthetic-data test.
Destinations and fallback behavior can change. No synthetic name, email, or
token was observed in those requests. Their privacy implication is the
connection and its network/software metadata, not a demonstrated disclosure
of form data. See [issue #1335](https://github.com/daijro/camoucat/issues/1335).

The test supplied a browser-wide HTTP proxy through Firefox preferences and
observed these requests there. It does not establish that every per-context
proxy or every protocol routes all background traffic the same way. A direct
connection exposes its source address to the destination; a browser fingerprint
setting does not hide it.

The default `media.gmp-manager.updateEnabled=true` is intentional. Changing it,
`media.gmp-provider.enabled`, or `media.eme.enabled` to `false` can suppress
media-related connections, but can also break streaming or OpenH264-dependent
features. This is not a functionality-preserving privacy fix. Disabled
components do not receive background updates.

## Launcher telemetry is separate

Firefox's telemetry controls do not control reports made by the Python
launcher. Launcher reporting is implemented in
[camoucore](https://github.com/CamouBrowser/camoucore). Installed launcher
versions can have different defaults.
[camoucore PR #165](https://github.com/CamouBrowser/camoucore/pull/165) proposes
making Camoucat Python reporting opt-in; an existing installation does not
acquire that change until its launcher is updated. To disable it explicitly:

```python
from camoucat.sync_api import Camoucat

with Camoucat(telemetry=False) as browser:
    page = browser.new_page()
    page.goto("about:blank")
```

`CAMOUCAT_TELEMETRY=0` also disables reporting. Turning off aggregate launcher
telemetry does not disable media playback, page rendering, fingerprint
configuration, or the automation API. Opening the app directly does not run
the Python launcher.

The aggregate-report payload and reporting transport are documented by
camoucore. The reviewed launcher reports anti-bot counts and launch dimensions;
no synthetic credentials were present in the locally intercepted test report.
A reporting server still receives connection metadata, and a browser proxy
setting should not be taken as a guarantee that launcher-side connections use
that proxy. Explicit telemetry opt-out prevents those reports entirely.

## What the checks establish

The synthetic-data audit used fresh profiles, a local HTTP/TLS proxy, and fake
form values, cookies, and storage. External requests were blocked. A deliberate
same-origin submission was detected as a positive control. Short tests found
no unexpected disclosure of the fake personal values. Blocking responses can
trigger fallback download destinations, so the sequence can differ online.

The existing `no-background-traffic` guard explicitly turns off media updates
to test the other background services and checks that Push connects only after
a page subscribes. It does not prove that normal defaults make no background
connections. Automation-driver preferences can also differ from direct app
launches.

These are finite HTTP-proxy tests, not complete audits of all protocols,
extensions, sites, or future tasks. They do not establish historical traffic,
server-side retention, or absence of every DNS/UDP connection. Safe Browsing
and the built-in app updater remain disabled in the current browser build;
telemetry controls do not restore them. Keep the browser current through
official releases.
