#!/usr/bin/env python3

"""
Which patches would need a hand on another Firefox, without fetching its source.

Downloads only the files the patches touch, from that release's tag, and applies
every patch to them in the order and with the command patch.py uses. A patch that
applies can still fail to compile, or no longer do its job.

    python3 scripts/upgrade_check.py            # the current stable release
    python3 scripts/upgrade_check.py 162.0.2
"""

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from _mixin import PATCH_COMMAND, list_patches
from pgo import release_tag, upstream_version

VERSIONS = 'https://product-details.mozilla.org/1.0/firefox_versions.json'
SOURCE = 'https://raw.githubusercontent.com/mozilla-firefox/firefox/refs/tags'
PATCHES = Path(__file__).resolve().parent.parent / 'patches'
ATTEMPTS = 4


def download(url):
    """The body of `url`, or None if there is no such file."""
    for attempt in range(1, ATTEMPTS + 1):
        try:
            with urllib.request.urlopen(url, timeout=60) as resp:
                return resp.read()
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            if attempt == ATTEMPTS or (e.code != 429 and e.code < 500):
                raise
        except OSError:
            if attempt == ATTEMPTS:
                raise
        time.sleep(2 ** attempt)


def fetch_touched(patches, version, tree):
    """Write the files the patches touch, as this Firefox has them, to `tree`."""
    base = f'{SOURCE}/{release_tag(version)}'
    # Every other missing file is an answer; this one means there is no such release.
    if download(f'{base}/browser/config/version.txt') is None:
        sys.exit(f'error: Mozilla has no release tag {release_tag(version)}')
    touched = set()
    for patch in patches:
        text = Path(patch).read_text(encoding='utf-8', errors='replace')
        touched.update(re.findall(r'^(?:---|\+\+\+) [ab]/(\S+)', text, re.M))

    def fetch(path):
        body = download(f'{base}/{path}')
        if body is not None:
            target = tree / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(body)

    with ThreadPoolExecutor(16) as pool:
        list(pool.map(fetch, sorted(touched)))


def problems(output):
    """What patch could not do, a line per file, from its output."""
    found = []
    path = skipped = None
    for line in output.splitlines():
        if m := re.match(r'patching file (.+)|\|\+\+\+ b/(\S+)', line):
            path, skipped = m[1] or m[2], skipped if m[2] else None
        elif line.startswith("can't find file to patch"):
            skipped = 'the file is gone'
        elif m := re.match(r'The next patch would (create|delete) the file (.+),$', line):
            path, skipped = m[2], 'the file already exists' if m[1] == 'create' else 'the file is gone'
        elif line.startswith('Reversed (or previously applied) patch detected'):
            skipped = 'looks already applied'
        elif m := re.match(r'(\d+) out of (\d+) hunks? (FAILED|ignored)', line):
            reason = f'{m[1]} of {m[2]} hunks rejected' if m[3] == 'FAILED' else skipped
            found.append(f'`{path}`: {reason}')
    return found


def replay(patches, tree):
    """Apply the patches to `tree` in order; the ones that did not apply cleanly."""
    failed = {}
    for patch in patches:
        result = subprocess.run([*PATCH_COMMAND, os.path.abspath(patch)], cwd=tree, text=True,
                                errors='replace', stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, env={**os.environ, 'LC_ALL': 'C'})
        if result.returncode:
            name = os.path.relpath(patch, PATCHES)
            failed[name] = problems(result.stdout) or [result.stdout.strip()]
    return failed


def report(pinned, version, total, failed):
    lines = [f'## Patches on Firefox {version}', '',
             f'`upstream.sh` pins Firefox {pinned}. {total - len(failed)} of {total} patches apply cleanly.', '']
    for name, reasons in failed.items():
        lines += [f'- `{name}`', *(f'  - {reason}' for reason in reasons)]
    if failed:
        lines += ['', 'A reject can come from an earlier patch of the same file that failed.']
    return '\n'.join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('version', nargs='?', help='a Firefox release (default: the current stable one)')
    version = parser.parse_args().version
    if not version:
        version = json.loads(download(VERSIONS))['LATEST_FIREFOX_VERSION']
    patches = list_patches(str(PATCHES))
    with tempfile.TemporaryDirectory() as tmp:
        fetch_touched(patches, version, Path(tmp))
        failed = replay(patches, tmp)
    print(report(upstream_version(), version, len(patches), failed))


if __name__ == '__main__':
    main()
