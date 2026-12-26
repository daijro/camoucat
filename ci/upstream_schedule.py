"""When a Camoucat prerelease becomes stable: on Firefox's schedule, one version behind.

The newest prerelease follows the newest Firefox; stable follows the version
before it. release.yml asks a few times a day (`ci.release target`), and
`decide` answers from the library tags, the Firefox version each was built from,
and Mozilla's current release:

  * Firefox has moved to a newer major version than a prerelease's: that
    prerelease becomes stable.
  * The newest prerelease already has the current major version, and Firefox
    fixed a hole that is used in attacks between the stable release and it: it
    becomes stable early.

Either way a prerelease has to have been out for MIN_AGE. A newer prerelease that
is still too young is waited for, never passed over for an older one it
replaced. Nothing here publishes: the promotion itself still checks the tests
and open regressions (`ci.release check-promotable`, `open_regressions`).
"""

from __future__ import annotations

import re
import tempfile
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable, Dict, Iterable, List, Optional, Tuple

from ._util import http_json, run

FIREFOX_VERSIONS = "https://product-details.mozilla.org/1.0/firefox_versions.json"
ADVISORIES = "https://github.com/mozilla/foundation-security-advisories"

MIN_AGE = timedelta(hours=48)

Version = Tuple[int, ...]

_VERSION = re.compile(r"\d+(?:\.\d+)+")
# "- Firefox 162.0.1" in an advisory's fixed_in; not "Firefox ESR", "Firefox for Android".
_FIXED_IN = re.compile(r"^\s*-\s*['\"]?Firefox (\d+(?:\.\d+)*)['\"]?\s*$", re.M)
_ATTACKED = re.compile(r"in[ -]the[ -]wild|(?:actively|being) exploited", re.I)
# "we are not aware of any attacks in the wild" (mfsa2026-67)
_DENIED = re.compile(r"\b(?:not|no|none|never|unaware)\b|n't\b", re.I)


def parse_version(text: object) -> Version:
    if not isinstance(text, str) or not _VERSION.fullmatch(text):
        raise ValueError(f"not a Firefox release version: {text!r}")
    parts = [int(p) for p in text.split(".")]
    while len(parts) > 1 and parts[-1] == 0:  # 162.0 == 162
        parts.pop()
    return tuple(parts)


def current_firefox() -> Version:
    """Mozilla's current release. Raises when the answer is missing or malformed."""
    answer = http_json(FIREFOX_VERSIONS)
    return parse_version(answer.get("LATEST_FIREFOX_VERSION") if isinstance(answer, dict) else None)


def reports_attacks(advisory: str) -> bool:
    """Whether an advisory says a hole is used in attacks (and does not deny it)."""
    # Joined first: YAML folds a sentence over lines.
    sentences = re.split(r"(?<=[.!?])\s|<br>|\n\s*\n", re.sub(r"\n[ \t]+", " ", advisory))
    return any(_ATTACKED.search(s) and not _DENIED.search(s) for s in sentences)


def attacked_fixes(root: Path) -> List[Version]:
    """The desktop Firefox releases that fixed a hole used in attacks."""
    files = sorted(root.glob("announce/2*/mfsa*.yml"))
    if not files:
        raise ValueError("no Mozilla advisories found")
    found = set()
    for path in files:
        text = path.read_text(encoding="utf-8", errors="replace")
        if reports_attacks(text):
            for version in _FIXED_IN.findall(text):
                found.add(parse_version(version if "." in version else f"{version}.0"))
    return sorted(found)


def fetch_attacked_fixes() -> List[Version]:
    with tempfile.TemporaryDirectory() as tmp:
        dest = Path(tmp) / "advisories"
        run(["git", "clone", "-q", "--depth", "1", ADVISORIES, str(dest)], check=True)
        return attacked_fixes(dest)


@dataclass(frozen=True)
class Decision:
    promote: Optional[str]  # the prerelease tag
    why: str


def _dotted(version: Version) -> str:
    return ".".join(map(str, version))


def decide(prereleases: Iterable[str], firefox: Callable[[str], Version], stable: Optional[str],
           current: Version, published: Callable[[str], Optional[datetime]],
           attacked: Callable[[], List[Version]], now: datetime) -> Decision:
    """`prereleases` are the library prerelease tags newer than `stable`, newest first."""
    versions: Dict[str, Version] = {tag: firefox(tag) for tag in prereleases}
    if not versions:
        return Decision(None, "no prerelease was cut since the last stable release")

    def when_old_enough(tag: str, why: str) -> Decision:
        since = published(tag)
        if since is None:
            return Decision(None, f"{tag} is not on PyPI or npm, so its age is unknown; waiting")
        if now - since < MIN_AGE:
            return Decision(None, f"{tag} is due ({why}) but has been out for less than "
                                  f"{MIN_AGE.total_seconds() / 3600:.0f} hours; waiting")
        return Decision(tag, why)

    newest = next(iter(versions))
    if versions[newest][0] >= current[0] and stable is not None:
        base = firefox(stable)
        fixes = [v for v in attacked() if base < v <= versions[newest]] if base < versions[newest] else []
        if fixes:
            return when_old_enough(newest, f"Firefox {_dotted(fixes[-1])} fixed a hole used in attacks, "
                                           f"and {stable} is on {_dotted(base)}")

    behind = [tag for tag, version in versions.items() if version[0] < current[0]]
    if not behind:
        return Decision(None, f"{newest} is on Firefox {_dotted(versions[newest])}, the current major "
                              f"version; it becomes stable when the next one ships")
    return when_old_enough(behind[0], f"Firefox is at {_dotted(current)}, {behind[0]} on "
                                      f"{_dotted(versions[behind[0]])}")
