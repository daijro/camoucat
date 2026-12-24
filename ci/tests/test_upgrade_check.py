"""browser/scripts/upgrade_check.py: which patches a Firefox upgrade would break."""

import sys
import urllib.error

import pytest

from ci._util import BROWSER_ROOT

sys.path.insert(0, str(BROWSER_ROOT / "scripts"))
import upgrade_check  # noqa: E402

BASE = f"{upgrade_check.SOURCE}/FIREFOX_2_0_1_RELEASE"
CHANGE = "--- a/{0}\n+++ b/{0}\n@@ -1 +1 @@\n-old\n+new\n"
CREATE = "--- /dev/null\n+++ b/{0}\n@@ -0,0 +1 @@\n+new\n"
DELETE = "--- a/{0}\n+++ /dev/null\n@@ -1 +0,0 @@\n-old\n"


@pytest.fixture
def check(tmp_path, monkeypatch):
    """Runs patches ({name: text}) against a Firefox 2.0.1 made of `upstream` ({path: text})."""
    monkeypatch.setattr(upgrade_check, "PATCHES", tmp_path / "patches")

    def run(patches, upstream):
        files = {f"{BASE}/{path}": body.encode() for path, body in upstream.items()}
        files[f"{BASE}/browser/config/version.txt"] = b"2.0.1"
        monkeypatch.setattr(upgrade_check, "download", files.get)
        for name, text in patches.items():
            path = tmp_path / "patches" / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
        ordered = upgrade_check.list_patches(str(tmp_path / "patches"))
        tree = tmp_path / "tree"
        tree.mkdir()
        upgrade_check.fetch_touched(ordered, "2.0.1", tree)
        return upgrade_check.replay(ordered, tree)

    return run


def test_patches_apply_in_build_order_whatever_their_directory(check):
    # 0-first sorts before second by file name, though its path sorts after.
    second = CHANGE.format("a.cpp").replace("-old", "-new").replace("+new", "+newer")
    assert check({"playwright/0-first.patch": CHANGE.format("a.cpp"), "1-second.patch": second},
                 {"a.cpp": "old\n"}) == {}


def test_each_way_to_fail_names_its_file_and_reason(check):
    text = "".join([CHANGE.format("ok.cpp"), CHANGE.format("moved.cpp"), CHANGE.format("gone.cpp"),
                    CHANGE.format("landed.cpp"), CREATE.format("added.cpp"), DELETE.format("dropped.cpp")])
    upstream = {"ok.cpp": "old\n", "moved.cpp": "other\n", "landed.cpp": "new\n", "added.cpp": "theirs\n"}
    assert check({"x.patch": text}, upstream) == {"x.patch": [
        "`moved.cpp`: 1 of 1 hunks rejected",
        "`gone.cpp`: the file is gone",
        "`landed.cpp`: looks already applied",
        "`added.cpp`: the file already exists",
        "`dropped.cpp`: the file is gone",
    ]}


def test_the_build_applies_patches_with_the_same_command(load_patch_py, tmp_path, monkeypatch):
    (tmp_path / "a.cpp").write_text("old\n")
    (tmp_path / "x.patch").write_text(CHANGE.format("a.cpp"))
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "stdin", None)  # pytest's has no file descriptor to hand to patch
    assert load_patch_py().Patcher._apply_and_check(None, "x.patch") == []
    assert (tmp_path / "a.cpp").read_text() == "new\n"


def test_an_unknown_release_is_an_error_not_a_list_of_missing_files(tmp_path, monkeypatch):
    monkeypatch.setattr(upgrade_check, "download", lambda url: None)
    with pytest.raises(SystemExit, match="FIREFOX_9_9_RELEASE"):
        upgrade_check.fetch_touched([], "9.9", tmp_path)


@pytest.mark.parametrize("code, calls", [(503, upgrade_check.ATTEMPTS), (403, 1)])
def test_a_refused_download_is_never_a_missing_file(monkeypatch, code, calls):
    seen = []

    def refuse(url, timeout):
        seen.append(url)
        raise urllib.error.HTTPError(url, code, "refused", {}, None)

    monkeypatch.setattr(upgrade_check.urllib.request, "urlopen", refuse)
    monkeypatch.setattr(upgrade_check.time, "sleep", lambda seconds: None)
    with pytest.raises(urllib.error.HTTPError):
        upgrade_check.download("https://example.org/a.cpp")
    assert len(seen) == calls
