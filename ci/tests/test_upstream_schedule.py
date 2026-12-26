"""When a prerelease becomes stable (ci/upstream_schedule.py)."""

from datetime import datetime, timedelta, timezone

import pytest

from ci import upstream_schedule
from ci.upstream_schedule import attacked_fixes, decide, parse_version, reports_attacks

NOW = datetime(2027, 1, 20, 12, tzinfo=timezone.utc)
OLD = timedelta(days=9)


def _decide(pending, current, stable="158.0", ages=None, attacked=()):
    """`pending` maps prerelease tags, newest first, to the Firefox they build."""
    firefox = {**pending, "v1.0.0": stable}
    ages = ages or {}

    def published(tag):
        age = ages.get(tag, OLD)
        return None if age is None else NOW - age

    return decide(list(pending), lambda tag: parse_version(firefox[tag]), "v1.0.0" if stable else None,
                  parse_version(current), published, lambda: [parse_version(v) for v in attacked], NOW).promote


def test_a_prerelease_waits_for_the_next_major_version():
    assert _decide({"v1.0.1b1": "159.0"}, "159.0") is None
    assert _decide({"v1.0.1b1": "159.0"}, "159.0.3") is None
    assert _decide({"v1.0.1b1": "159.0"}, "160.0") == "v1.0.1b1"
    assert _decide({"v1.0.1b1": "159.0"}, "162.0.2") == "v1.0.1b1"


def test_a_prerelease_of_the_new_version_does_not_go_with_the_old_one():
    pending = {"v1.0.1b3": "160.0", "v1.0.1b2": "159.0.1", "v1.0.1b1": "159.0"}
    assert _decide(pending, "160.0") == "v1.0.1b2"


def test_a_young_prerelease_is_waited_for_not_passed_over():
    """The one it replaced may have the bug it was cut to fix."""
    pending = {"v1.0.1b2": "159.0", "v1.0.1b1": "159.0"}
    assert _decide(pending, "160.0", ages={"v1.0.1b2": timedelta(hours=47)}) is None
    assert _decide(pending, "160.0", ages={"v1.0.1b2": None}) is None
    assert _decide(pending, "160.0", ages={"v1.0.1b2": timedelta(hours=48)}) == "v1.0.1b2"


def test_nothing_pending_promotes_nothing():
    assert _decide({}, "160.0") is None


def test_a_hole_used_in_attacks_makes_the_new_version_stable_early():
    pending = {"v1.0.1b2": "160.0.1", "v1.0.1b1": "159.0"}
    kw = {"current": "160.0.1", "stable": "158.0"}
    assert _decide(pending, attacked=["160.0.1"], **kw) == "v1.0.1b2"
    assert _decide(pending, attacked=["160.0.1"], ages={"v1.0.1b2": timedelta(hours=47)}, **kw) is None
    # the prerelease does not have the fix yet, stable has it already, or there is none
    assert _decide(pending, attacked=["160.0.2"], **kw) == "v1.0.1b1"
    assert _decide(pending, attacked=["157.0.1"], **kw) == "v1.0.1b1"
    assert _decide({"v1.0.1b2": "160.0.1"}, attacked=[], **kw) is None


def test_the_advisories_are_read_only_when_they_could_matter():
    def unreadable():
        raise OSError("no route")
    args = (lambda tag: parse_version("159.0" if "b" in tag else "158.0"), "v1.0.0")
    assert decide(["v1.0.1b1"], *args, parse_version("160.0"), lambda _: NOW - OLD, unreadable, NOW).promote
    with pytest.raises(OSError):
        decide(["v1.0.1b1"], *args, parse_version("159.0"), lambda _: NOW - OLD, unreadable, NOW)


@pytest.mark.parametrize("text, attacked", [
    ("We have had reports of this vulnerability being exploited in the wild.", True),
    ("We have had reports of attacks in the wild abusing this flaw.", True),
    ("We are aware of this issue being exploited in other products in the wild.", True),
    ("Nobody knows why. It was being exploited\n      in the wild.", True),
    ("We are aware that exploit code for this is public however we are not aware of any attacks in the wild "
     "abusing this flaw.", False),
    ("An exploitable use-after-free.", False),
])
def test_an_advisory_that_denies_attacks_does_not_report_them(text, attacked):
    assert reports_attacks(text) is attacked


def test_only_desktop_firefox_releases_count(tmp_path):
    year = tmp_path / "announce" / "2026"
    year.mkdir(parents=True)
    (year / "mfsa2026-01.yml").write_text(
        "fixed_in:\n- Firefox 160.0.1\n- Firefox ESR 153.3\n- Firefox for Android 161\n"
        "advisories:\n  X:\n    description: |\n      Exploited in the wild.\n")
    (year / "mfsa2026-02.yml").write_text("fixed_in:\n- Firefox 161\ndescription: A leak.\n")
    assert attacked_fixes(tmp_path) == [(160, 0, 1)]
    with pytest.raises(ValueError):
        attacked_fixes(tmp_path / "missing")


@pytest.mark.parametrize("answer", [{}, {"LATEST_FIREFOX_VERSION": ""}, {"LATEST_FIREFOX_VERSION": "163.0b7"}, [], None])
def test_a_malformed_firefox_version_is_refused(monkeypatch, answer):
    monkeypatch.setattr(upstream_schedule, "http_json", lambda url: answer)
    with pytest.raises(ValueError):
        upstream_schedule.current_firefox()
