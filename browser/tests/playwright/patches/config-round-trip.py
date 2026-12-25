"""
Every fingerprint setting reaches the page with the value it was given.

A setting the browser drops falls back to a default, and a default looks right to
a check that sets a usual value. So two identities set every key to unusual values
that differ from each other, and each has to be read back from a page: no default
can match both. (NewContext once dropped the display scale, and every guard passed.)

Every live key of browser/settings/properties.json is read here or listed in
ELSEWHERE with what covers it, so a new key without a read-back fails.

    python browser/tests/playwright/patches/config-round-trip.py
"""

import asyncio
import contextlib
import http.server
import json
import sys
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from helpers import AnsweringStun, launch_kwargs, resolve_binary  # noqa: E402

PROPERTIES = Path(__file__).resolve().parents[3] / "settings" / "properties.json"

VENDOR_INFO = "WEBGL_debug_renderer_info"


def devices(tag: str, micros: int, webcams: int, speakers: int) -> dict:
    """Every other device of a kind shares its card with the first microphone."""
    def groups(count: int, kind: str) -> list:
        return ["card" if i % 2 == 0 else f"{kind}{i}" for i in range(count)]
    return {
        "mediaDevices:enabled": True,
        "mediaDevices:micros": micros, "mediaDevices:webcams": webcams, "mediaDevices:speakers": speakers,
        "mediaDevices:microphoneLabels": [f"mic {tag}{i}" for i in range(micros)],
        "mediaDevices:webcamLabels": [f"cam {tag}{i}" for i in range(webcams)],
        "mediaDevices:speakerLabels": [f"speaker {tag}{i}" for i in range(speakers)],
        "mediaDevices:microphoneGroups": groups(micros, "mic"),
        "mediaDevices:webcamGroups": groups(webcams, "cam"),
        "mediaDevices:speakerGroups": groups(speakers, "speaker"),
    }


def webgl(prefix: str, size: int, precision: int, extensions: list) -> dict:
    return {
        f"{prefix}:parameters": {"3379": size, "3386": [size + 1, size + 2], "34921": size % 97 + 3},
        f"{prefix}:supportedExtensions": [VENDOR_INFO, *extensions],
        f"{prefix}:shaderPrecisionFormats": {
            "35633,36336": {"rangeMin": precision, "rangeMax": precision + 1, "precision": precision + 2}},
        f"{prefix}:shaderPrecisionFormats:blockIfNotDefined": True,
    }


def voices(tag: str, lang: str) -> list:
    return [{"name": f"Voice {tag}", "lang": lang, "voiceUri": f"urn:voice:{tag}", "isDefault": True,
             "isLocalService": True}]


# Whole device pixels at the scale, so stock would report the same sizes. The GPUs are
# recorded ones: the launcher refuses any other.
IDENTITIES = {
    "A": {
        "navigator.appVersion": "5.0 (Odd A)", "navigator.oscpu": "Odd oscpu A",
        "navigator.language": "cy-GB", "navigator.hardwareConcurrency": 7, "navigator.globalPrivacyControl": True,
        "navigator.doNotTrack": "1",
        "screen.width": 1792, "screen.height": 1088, "screen.colorDepth": 30, "screen.pixelDepth": 30,
        "window.outerWidth": 1399, "window.outerHeight": 977, "window.screenX": 41, "window.screenY": 53,
        "window.devicePixelRatio": 1.25,
        "headers.Accept-Language": "cy-GB,cy;q=0.7", "headers.Accept-Encoding": "gzip, odd-a",
        "webrtc:ipv4": "203.0.113.77", "webrtc:ipv6": "2001:db8::77", "fonts": ["Arial", "Impact"], "timezone": "Asia/Kathmandu",
        "geolocation:latitude": 12.3456, "geolocation:longitude": -65.4321, "geolocation:accuracy": 77.5,
        "locale:language": "cy", "locale:region": "GB", "locale:all": "cy-GB, cy",
        "AudioContext:sampleRate": 37000, "AudioContext:outputLatency": 0.077, "AudioContext:maxChannelCount": 5,
        "voices": voices("A", "cy-GB"), "voices:blockIfNotDefined": True,
        "media:spoof_codecs": True,
        "webGl:vendor": "Google Inc. (AMD)",
        "webGl:renderer": "ANGLE (AMD, Radeon R9 200 Series Direct3D11 vs_5_0 ps_5_0), or similar",
        **webgl("webGl", 4099, 41, ["OES_element_index_uint", "OES_texture_float"]),
        **webgl("webGl2", 4111, 51, ["EXT_float_blend"]),
        **devices("A", 3, 2, 4),
    },
    "B": {
        "navigator.appVersion": "5.0 (Odd B)", "navigator.oscpu": "Odd oscpu B",
        "navigator.language": "is-IS", "navigator.hardwareConcurrency": 11, "navigator.globalPrivacyControl": False,
        "navigator.doNotTrack": "unspecified",
        "screen.width": 2099, "screen.height": 1303, "screen.colorDepth": 24, "screen.pixelDepth": 24,
        "window.outerWidth": 1501, "window.outerHeight": 1003, "window.screenX": 67, "window.screenY": 71,
        "window.devicePixelRatio": 2,
        "headers.Accept-Language": "is-IS,is;q=0.3", "headers.Accept-Encoding": "gzip, odd-b",
        "webrtc:ipv4": "203.0.113.91", "webrtc:ipv6": "2001:db8::91", "fonts": ["Arial", "Georgia", "Verdana"], "timezone": "Pacific/Chatham",
        "geolocation:latitude": -33.1234, "geolocation:longitude": 101.9876, "geolocation:accuracy": 13.25,
        "locale:language": "is", "locale:region": "IS", "locale:all": "is-IS, is",
        "AudioContext:sampleRate": 29000, "AudioContext:outputLatency": 0.033, "AudioContext:maxChannelCount": 7,
        "voices": voices("B", "is-IS"), "voices:blockIfNotDefined": True,
        "media:spoof_codecs": False,
        "webGl:vendor": "Google Inc. (NVIDIA)",
        "webGl:renderer": "ANGLE (NVIDIA, NVIDIA GeForce GTX 980 Direct3D11 vs_5_0 ps_5_0), or similar",
        **webgl("webGl", 5003, 61, ["WEBGL_lose_context"]),
        **webgl("webGl2", 5021, 71, ["EXT_color_buffer_float", "OES_draw_buffers_indexed"]),
        **devices("B", 2, 1, 3),
    },
}

# Live keys not read back here: the guard that covers each, or why no page sees it.
ELSEWHERE = {
    "navigator.userAgent": "context-http-user-agent.py",
    "navigator.platform": "fingerprint-setter-seal.py",
    "navigator.maxTouchPoints": "touchscreen-digitizer.py",
    "headers.User-Agent": "context-http-user-agent.py",
    "network:ipv4Only": "ipv4-only-network.py",
    "cpu:arch": "cpu-vendor-estimates.py",
    "cpu:manufacturer": "cpu-vendor-estimates.py",
    "input:windowsKeyboard": "windows-keyboard.py",
    "voices:speechd": "spoofed-voice-speaks.py",
    "window.innerWidth": "playwright-window-size.py",
    "window.innerHeight": "playwright-window-size.py",
    "screen.availWidth": "Firefox derives it from the screen and the OS",
    "screen.availHeight": "Firefox derives it from the screen and the OS",
    "screen.availLeft": "Firefox derives it from the screen and the OS",
    "screen.availTop": "Firefox derives it from the screen and the OS",
    "instantAnimations": "animation-timing.py",
    "showcursor": "visible-automation-cues.py",
    "forceScopeAccess": "force-scope-access.py",
    "allowMainWorld": "main-world-eval.py",
    "disableWorldIsolation": "driven-cross-site-frames.py",
    "addons": "addons-install-once.py",
    "debug": "debug-logging-off.py",
    "locale:script": "not a claim of its own: navigator.language carries the script",
    "allowAddonNewtab": "not a claim: whether an add-on may open tabs",
    "certificatePaths": "not a claim: certificates the caller trusts",
    "certificates": "not a claim: certificates the caller trusts",
}

FONTS = ["Impact", "Georgia", "Verdana", "Comic Sans MS"]

# Runs as a page script, so it sees what a page sees; the result returns in a node.
PROBE = """async ({ stun, stun6, fonts }, seen) => {
  const wait = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
  for (const name of ['appVersion', 'oscpu', 'language', 'hardwareConcurrency', 'globalPrivacyControl', 'doNotTrack'])
    seen['navigator.' + name] = navigator[name];
  for (const name of ['width', 'height', 'colorDepth', 'pixelDepth']) seen['screen.' + name] = screen[name];
  for (const name of ['outerWidth', 'outerHeight', 'screenX', 'screenY', 'devicePixelRatio'])
    seen['window.' + name] = window[name];
  const intl = Intl.DateTimeFormat().resolvedOptions();
  seen.timezone = intl.timeZone;
  [seen['locale:language'], seen['locale:region']] = intl.locale.split('-');
  seen['locale:all'] = navigator.languages.join(', ');

  const context = document.createElement('canvas').getContext('2d');
  const width = (family) => { context.font = `40px ${family}`; return context.measureText('mmmWWWiillQ&@').width; };
  seen.fonts = fonts.filter((name) => width(`"${name}", Arial`) !== width('Arial'));

  for (const [prefix, type] of [['webGl', 'webgl'], ['webGl2', 'webgl2']]) {
    const gl = document.createElement('canvas').getContext(type);
    const format = gl.getShaderPrecisionFormat(gl.VERTEX_SHADER, gl.LOW_FLOAT);
    seen[prefix + ':parameters'] = {
      3379: gl.getParameter(3379), 3386: [...gl.getParameter(3386)], 34921: gl.getParameter(34921) };
    seen[prefix + ':supportedExtensions'] = gl.getSupportedExtensions();
    if (type === 'webgl') {
      const info = gl.getExtension('WEBGL_debug_renderer_info');
      seen['webGl:vendor'] = gl.getParameter(info.UNMASKED_VENDOR_WEBGL);
      seen['webGl:renderer'] = gl.getParameter(info.UNMASKED_RENDERER_WEBGL);
    }
    seen[prefix + ':shaderPrecisionFormats'] = { '35633,36336': {
      rangeMin: format.rangeMin, rangeMax: format.rangeMax, precision: format.precision } };
    seen[prefix + ':shaderPrecisionFormats:blockIfNotDefined'] =
      gl.getShaderPrecisionFormat(gl.FRAGMENT_SHADER, gl.HIGH_FLOAT) === null;
  }

  // Not resumed: that waits for a sound device, which a CI runner has none of.
  const audio = new AudioContext();
  seen['AudioContext:sampleRate'] = audio.sampleRate;
  seen['AudioContext:outputLatency'] = audio.outputLatency;
  seen['AudioContext:maxChannelCount'] = audio.destination.maxChannelCount;

  seen['media:spoof_codecs'] = document.createElement('video').canPlayType('video/mp4; codecs="hvc1.1.6.L93.B0"') !== '';

  for (let i = 0; i < 100 && !speechSynthesis.getVoices().length; i++) await wait(100);
  seen.voices = speechSynthesis.getVoices().map((v) => ({
    name: v.name, lang: v.lang, voiceUri: v.voiceURI, isDefault: v.default, isLocalService: v.localService }));
  seen['voices:blockIfNotDefined'] = seen.voices.length === 1;

  const { coords } = await new Promise((resolve, reject) =>
    navigator.geolocation.getCurrentPosition(resolve, (e) => reject(new Error(e.message)), { timeout: 20000 }));
  for (const name of ['latitude', 'longitude', 'accuracy']) seen['geolocation:' + name] = coords[name];

  const stream = await navigator.mediaDevices.getUserMedia({ audio: true, video: true });
  const listed = await navigator.mediaDevices.enumerateDevices();
  stream.getTracks().forEach((track) => track.stop());
  const card = listed.find((d) => d.kind === 'audioinput').groupId;
  for (const [kind, count, name] of [['audioinput', 'micros', 'microphone'], ['videoinput', 'webcams', 'webcam'],
                                     ['audiooutput', 'speakers', 'speaker']]) {
    const found = listed.filter((d) => d.kind === kind);
    seen['mediaDevices:' + count] = found.length;
    seen[`mediaDevices:${name}Labels`] = found.map((d) => d.label);
    seen[`mediaDevices:${name}Groups`] = found.map((d) => d.groupId === card);
  }
  seen['mediaDevices:enabled'] = true;

  const exposed = [];
  const fields = (line) => line.split(' ').filter((_, i, all) => i === 4 || all[i - 1] === 'raddr');
  const reflexive = (urls) => new Promise((resolve) => {
    const peer = new RTCPeerConnection({ iceServers: [{ urls }] });
    let address = null;
    peer.onicecandidate = async ({ candidate }) => {
      if (candidate) {
        exposed.push(candidate.address, candidate.relatedAddress, ...fields(candidate.candidate));
        if (candidate.type === 'srflx') address = candidate.address;
        return;
      }
      for (const line of peer.localDescription.sdp.split('\\r\\n')) {
        if (line.startsWith('c=') || line.startsWith('a=rtcp:')) exposed.push(line.split(' ').pop());
        if (line.startsWith('a=candidate:')) exposed.push(...fields(line));
      }
      (await peer.getStats()).forEach((stat) => {
        if (stat.type === 'local-candidate') exposed.push(stat.address);
      });
      resolve(address);
    };
    peer.createDataChannel('probe');
    peer.setLocalDescription().catch((error) => resolve(String(error)));
  });
  seen['webrtc:ipv4'] = await reflexive(stun);
  seen['webrtc:ipv6'] = await reflexive(stun6);
  seen.exposed = [...new Set(exposed)].filter((address) => address && !address.endsWith('.local'));

  seen.worker = await new Promise((resolve, reject) => {
    const source = `const intl = Intl.DateTimeFormat().resolvedOptions();
      const gl = new OffscreenCanvas(8, 8).getContext('webgl');
      postMessage({ 'navigator.appVersion': navigator.appVersion, 'navigator.language': navigator.language,
        'navigator.hardwareConcurrency': navigator.hardwareConcurrency,
        'navigator.globalPrivacyControl': navigator.globalPrivacyControl, timezone: intl.timeZone,
        'locale:all': navigator.languages.join(', '), 'webGl:supportedExtensions': gl.getSupportedExtensions() });`;
    const worker = new Worker(URL.createObjectURL(new Blob([source])));
    worker.onmessage = ({ data }) => resolve(data);
    worker.onerror = (e) => reject(new Error(e.message));
  });
}"""

PAGE = """<!doctype html><script>
const seen = {}, probe = %s;
const deadline = new Promise((resolve, reject) => setTimeout(
  () => reject(new Error('no answer after reading ' + Object.keys(seen).pop())), 45000));
const run = (options) => Promise.race([probe(options, seen), deadline])
  .then(() => ({ seen }), (error) => ({ error: String(error) }))
  .then((result) => { const node = document.createElement('pre'); node.id = 'result';
    node.textContent = JSON.stringify(result); document.body.append(node); });
addEventListener('load', () => run(%s));
</script><body>"""


@contextlib.contextmanager
def serve(body: str):
    """The URL of a page on localhost, a secure context, and the headers of its request."""
    headers = {}

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            if self.path == "/":
                headers.update(self.headers.items())
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(body.encode())

        def log_message(self, *args) -> None:
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}/", headers
    finally:
        server.shutdown()


def packaged() -> bool:
    """Whether the browser is a packaged one, with the language packs scripts/package.py adds."""
    return (resolve_binary().parent / "omni.ja").exists()


def expected(key: str, value):
    """`value` in the form the page reports it."""
    if key in ("locale:language", "locale:region") and not packaged():
        return {"locale:language": "en", "locale:region": "US"}[key]
    if key.endswith("Groups"):
        return [group == "card" for group in value]
    if key == "fonts":
        return [name for name in FONTS if name in value]
    if key.endswith(":supportedExtensions"):
        return sorted(value)
    return value


async def read(name: str, config: dict, stun: str, stun6: str) -> list:
    from camoucat.async_api import AsyncCamoucat

    body = PAGE % (PROBE, json.dumps({"stun": stun, "stun6": stun6, "fonts": FONTS}))
    with serve(body) as (url, headers):
        async with AsyncCamoucat(**launch_kwargs(
            os="windows", config=config, i_know_what_im_doing=True,
            # Without the system's decoders only media:spoof_codecs can claim HEVC.
            firefox_user_prefs={"media.ffmpeg.enabled": False, "media.navigator.permission.disabled": True, "media.autoplay.blocking_policy": 0,
                                "media.autoplay.default": 0, "permissions.default.geo": 1},
        )) as browser:
            page = await browser.new_page()
            await page.goto(url)
            result = json.loads(await page.locator("#result").text_content(timeout=60000))
    if "error" in result:
        return [f"{name}: the probe failed: {result['error']}"]
    seen = result["seen"]
    seen["headers.Accept-Language"] = headers.get("Accept-Language")
    seen["headers.Accept-Encoding"] = headers.get("Accept-Encoding")
    worker = seen.pop("worker")
    # Every address in a candidate, the description or getStats() is a claimed one or none.
    allowed = {config["webrtc:ipv4"], config["webrtc:ipv6"], "0.0.0.0", "::"}
    exposed = seen.pop("exposed")
    problems = [f"{name}: the page reads the address {address!r}, which was never claimed"
                for address in exposed if address not in allowed]
    if not {config["webrtc:ipv4"], config["webrtc:ipv6"]} <= set(exposed):
        problems.append(f"{name}: the addresses read are {exposed}, without both claimed ones")
    for where, values in (("page", seen), ("worker", worker)):
        for key, value in values.items():
            if key.endswith(":supportedExtensions"):
                value = sorted(value)
            if value != expected(key, config[key]):
                problems.append(f"{name}: {key} is {config[key]!r}, and the {where} reads {value!r}")
    problems += [f"{name}: {key} is set and never read back" for key in config if key not in seen]
    print(f"  {name}: {len(seen)} settings read in the page, {len(worker)} in a worker, {len(problems)} wrong")
    return problems


def uncovered() -> list:
    live = {entry["property"] for entry in json.loads(PROPERTIES.read_text()) if not entry.get("removed")}
    covered = set(IDENTITIES["A"]) | set(ELSEWHERE)
    problems = [f"{key} has no read-back: add it to both identities, or to ELSEWHERE" for key in sorted(live - covered)]
    problems += [f"{key} is not a live key of properties.json" for key in sorted(covered - live)]
    problems += [f"{key} is in ELSEWHERE and read here" for key in sorted(set(IDENTITIES["A"]) & set(ELSEWHERE))]
    if set(IDENTITIES["A"]) != set(IDENTITIES["B"]):
        problems.append("the two identities do not set the same keys")
    here = Path(__file__).parent
    problems += [f"{key}: {guard} does not exist" for key, guard in ELSEWHERE.items()
                 if guard.endswith(".py") and not (here / guard).exists()]
    return problems


async def main() -> int:
    problems = uncovered()
    if not packaged():
        print("  NOT CHECKED: Intl's locale. An unpackaged build has only en-US, so that is what it has to read.")
    stun, stun6 = AnsweringStun(), AnsweringStun("2001:db8:5::20")
    try:
        # Both browsers close before either failure is reported: a close that is
        # cancelled halfway never returns.
        for name, found in zip(IDENTITIES, await asyncio.gather(
                *(read(name, config, stun.url, stun6.url) for name, config in IDENTITIES.items()),
                return_exceptions=True)):
            problems += [f"{name}: {found!r}"] if isinstance(found, BaseException) else found
    finally:
        stun.close()
        stun6.close()
    for problem in problems:
        print(f"FAIL: {problem}")
    if problems:
        return 1
    print("PASS: every setting reaches the page as it was set.")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
