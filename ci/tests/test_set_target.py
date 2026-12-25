"""browser/scripts/patch.py --mozconfig-only (make set-target) retargets a tree and leaves its sources alone."""

import importlib

import pytest

from ci._util import BROWSER_ROOT


@pytest.fixture
def patcher(tmp_path, monkeypatch, load_patch_py):
    """scripts/patch.py as `make set-target` runs it, in a browser/ that holds
    one addition and a tree where a patch has since changed that file."""
    for shared in ("scripts", "assets", "settings"):
        (tmp_path / shared).symlink_to(BROWSER_ROOT / shared)
    branding = tmp_path / "additions" / "browser" / "branding" / "camoucat"
    branding.mkdir(parents=True)
    (branding / "Assets.car").write_bytes(b"")
    (tmp_path / "additions" / "owned.cpp").write_text("as added\n")
    tree = tmp_path / "camoucat-1.0-r1"
    (tree / "browser" / "config").mkdir(parents=True)
    (tree / "owned.cpp").write_text("as patched\n")

    monkeypatch.chdir(tmp_path)
    return load_patch_py("--mozconfig-only").Patcher, tree


def test_set_target_leaves_the_patched_sources_alone(patcher):
    Patcher, tree = patcher
    Patcher("x86_64-pc-linux-gnu", "linux", "1.95.0", "/profile").camoucat_patches()
    assert (tree / "owned.cpp").read_text() == "as patched\n"
    assert not (tree / "lw").exists()


def test_set_target_replaces_the_previous_target(patcher):
    Patcher, tree = patcher
    Patcher("x86_64-pc-linux-gnu", "linux", "1.95.0", "/profile").camoucat_patches()
    Patcher("aarch64-apple-darwin", "macos", "1.95.0", "/profile").camoucat_patches()
    mozconfig = (tree / "mozconfig").read_text()
    assert mozconfig.startswith("CAMOUCAT_TARGET=aarch64-apple-darwin\n")
    assert mozconfig.count("CAMOUCAT_TARGET=") == 1
    assert (BROWSER_ROOT / "assets" / "base.mozconfig").read_text() in mozconfig
    assert mozconfig.endswith((BROWSER_ROOT / "assets" / "macos.mozconfig").read_text())


def test_a_build_without_lto_is_local_only(patcher, load_patch_py):
    """`make dir lto=off` is for a machine too small for the LTO link; its
    different speed is visible to pages, so it is never packaged."""
    _, tree = patcher
    Patcher = load_patch_py("--mozconfig-only", "--no-lto").Patcher
    Patcher("x86_64-pc-linux-gnu", "linux", "1.95.0", "/profile").camoucat_patches()
    # configure takes the last value given for an option.
    assert (tree / "mozconfig").read_text().splitlines()[-1] == "ac_add_options --disable-lto"
    mixin = importlib.import_module("_mixin")
    with pytest.raises(SystemExit, match="without LTO"):
        mixin.refuse_no_lto(tree)

    Patcher = load_patch_py("--mozconfig-only").Patcher
    Patcher("x86_64-pc-linux-gnu", "linux", "1.95.0", "/profile").camoucat_patches()
    assert "--disable-lto" not in (tree / "mozconfig").read_text()
    mixin.refuse_no_lto(tree)


def test_packaging_refuses_a_build_without_lto_before_it_starts():
    package = (BROWSER_ROOT / "scripts" / "package.py").read_text(encoding="utf-8")
    assert package.index("    refuse_no_lto(src_dir)\n") < package.index("run('./mach package')")


def test_no_automated_build_turns_lto_off():
    builders = [BROWSER_ROOT / "multibuild.py", BROWSER_ROOT / "Dockerfile",
                *(BROWSER_ROOT.parent / "ci").glob("*.py"),
                *(BROWSER_ROOT.parent / ".github").rglob("*.yml")]
    for path in builders:
        text = path.read_text(encoding="utf-8")
        assert "lto=off" not in text and "--no-lto" not in text, path.name
