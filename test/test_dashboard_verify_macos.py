"""The page check on macOS: which browser and Python it may run there, the walk, the environment.

On macOS a browser bundle and the interpreter's framework run code from beside the
program, outside the folders ``validate_provider_executable(..., require_protected=True)``
holds, so every run also walks the whole folder each program runs from
(``dashboard_verify_browser._refuse_unless_protected_tree``). These tests set the
platform through ``platform_compat``'s flags, so they run on every system's CI.

A root-owned tree without root: the tree is planted as real files, folders and links
under the test's own folder, and ``os.lstat`` reports ``st_uid == 0`` for its entries,
except the ones a test leaves user-owned. Only the owner field is stood in for. Every
mode bit, every link and its target, and what ``os.access`` answers are the real ones
on disk, so a group-writable entry, a link that leaves the folder and an entry this
account can write are caught by the same reads that catch them on a Mac. One exception:
a system without ``lchmod`` (Linux) gives every link mode 0o777 and ignores it, so there
a link's own group and other write bits are reported clear, as a link an administrator
made on a Mac reads; the test of those bits runs where ``lchmod`` exists. The strict
check of the program and its parent folders, which needs a real root-owned chain, is
tested on its own; here it is a recording stand-in, so what is under test is the walk and
the lists.
"""

from __future__ import annotations

import contextlib
import os
import stat
import sys
import tempfile
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fake_devtools_browser import FakeBrowser

from kiro_crew import dashboard_frame, dashboard_verify, github_runner, platform_compat
from kiro_crew.dashboard_verify import STATUS_SKIPPED
from kiro_crew.testing.ids import UNALLOCATABLE_PID

#: The macOS folder a browser runs from, as the skip sentence names it.
BROWSER_ROOT = "/Library/Application Support/KiroCrew/browser"

#: Mode bits of an entry in a planted tree: no write bit for anyone.
READ_ONLY = 0o555

#: A link's own mode bits are fixed at 0o777 here, with no ``lchmod`` to change them.
_LINK_MODES_ARE_FIXED = not hasattr(os, "lchmod")


def _constant(name: str) -> Any:
    """A name the browser lookup defines, asserted to exist first."""
    assert hasattr(dashboard_verify, name), f"dashboard_verify defines no {name}"
    return getattr(dashboard_verify, name)


def _read() -> dict[str, Any]:
    return dashboard_frame.read_payload({"open_prs": 7}, agentic=[], seq=1)


def _set_platform(monkeypatch: pytest.MonkeyPatch, *, linux: bool, macos: bool) -> None:
    monkeypatch.setattr(platform_compat, "IS_LINUX", linux)
    monkeypatch.setattr(platform_compat, "IS_MACOS", macos)


@dataclass
class _StrictCheck:
    """A stand-in for ``validate_provider_executable`` that records what it was asked."""

    refuse: bool = False
    checked: list[tuple[str, bool]] = field(default_factory=list)

    def __call__(self, candidate: str, *, require_protected: bool = False) -> str:
        self.checked.append((candidate, require_protected))
        if self.refuse:
            raise ValueError(f"{candidate} refused by the strict check")
        return candidate


@pytest.fixture
def strict_check(monkeypatch: pytest.MonkeyPatch) -> _StrictCheck:
    check = _StrictCheck()
    monkeypatch.setattr(github_runner, "validate_provider_executable", check)
    return check


@pytest.fixture
def on_macos(monkeypatch: pytest.MonkeyPatch) -> None:
    _set_platform(monkeypatch, linux=False, macos=True)
    monkeypatch.setattr(platform_compat, "host_available_mib", lambda: 1 << 20)


# --------------------------------------------------------------------------- #
# A planted tree, root-owned by its lstat
# --------------------------------------------------------------------------- #


class _AsRoot:
    """An ``os.lstat`` result that reports root as the owner and is the real one otherwise
    (a link's fixed mode aside, see the module docstring)."""

    st_uid = 0

    def __init__(self, real: os.stat_result) -> None:
        self._real = real
        self.st_mode = real.st_mode
        if _LINK_MODES_ARE_FIXED and stat.S_ISLNK(real.st_mode):
            self.st_mode &= ~(stat.S_IWGRP | stat.S_IWOTH)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._real, name)


class _AsItsOwner(_AsRoot):
    """The real ``os.lstat`` result, owner included, for an entry a test leaves user-owned
    (a link's fixed mode aside, as for :class:`_AsRoot`)."""

    def __init__(self, real: os.stat_result) -> None:
        super().__init__(real)
        self.st_uid = real.st_uid


@dataclass
class _Tree:
    base: Path
    #: The browser folder, and in it the flat program, the bundle's program and a helper
    #: inside the bundle.
    root: Path
    flat: Path
    app: Path
    helper: Path
    #: The interpreter, its version folder and the program it re-executes inside it.
    python: Path
    python_folder: Path
    python_inner: Path
    check: _StrictCheck
    #: Entries ``os.lstat`` leaves owned by this account.
    user_owned: set[str] = field(default_factory=set)


def _make_file(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"\0")


def _link(path: Path, target: str | Path) -> None:
    """A link at *path* to *target*, its own mode read-only where the system can set it."""
    path.symlink_to(target)
    if not _LINK_MODES_ARE_FIXED:
        os.lchmod(path, READ_ONLY)


def _set_modes(top: Path, file_mode: int, folder_mode: int) -> None:
    """Every file and folder under *top*, *top* included, links left as they are.

    Top down, so a folder a test closed is opened before the walk lists it."""
    top.chmod(folder_mode)
    for folder, folders, files in os.walk(top):
        for name in folders:
            path = os.path.join(folder, name)
            if not os.path.islink(path):
                os.chmod(path, folder_mode)
        for name in files:
            path = os.path.join(folder, name)
            if not os.path.islink(path):
                os.chmod(path, file_mode)


@contextlib.contextmanager
def _open_for_writing(folder: Path) -> Iterator[None]:
    folder.chmod(0o755)
    try:
        yield
    finally:
        folder.chmod(READ_ONLY)


@pytest.fixture
def planted(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, on_macos: None, strict_check):
    """A browser folder in both of Chrome for Testing's shapes and an interpreter's version
    folder, read-only, root-owned by their lstat, named by the macOS lists."""
    geteuid = getattr(os, "geteuid", None)
    if geteuid is None or geteuid() == 0:
        pytest.skip("mode bits and os.access refuse a write only to a POSIX account, not root")
    base = tmp_path.resolve() / "fs"
    root = base / "browser"
    flat = root / "chrome-headless-shell-mac-arm64" / "chrome-headless-shell"
    _make_file(flat)
    _make_file(flat.parent / "libvk_swiftshader.dylib")
    contents = root / "chrome-mac-arm64" / "Google Chrome for Testing.app" / "Contents"
    app = contents / "MacOS" / "Google Chrome for Testing"
    _make_file(app)
    framework = contents / "Frameworks" / "Google Chrome for Testing Framework.framework"
    helper = framework / "Versions" / "1" / "Helpers" / "chrome_crashpad_handler"
    _make_file(helper)
    # The links a bundle holds: a version link, a link through it, and one that climbs.
    _link(framework / "Versions" / "Current", "1")
    _link(framework / "Helpers", "Versions/Current/Helpers")
    (contents / "Resources").mkdir()
    _link(contents / "Resources" / "up", "../MacOS")

    python_folder = base / "Python3.framework" / "Versions" / "3.9"
    python = python_folder / "bin" / "python3.9"
    _make_file(python)
    _make_file(python_folder / "Python3")
    python_inner = python_folder / "Resources" / "Python.app" / "Contents" / "MacOS" / "Python"
    _make_file(python_inner)
    (python_folder / "lib").mkdir()
    _link(python_folder / "lib" / "libpython3.9.dylib", "../Python3")
    (base / "outside").mkdir()
    _make_file(base / "outside" / "lib.dylib")

    for top in (root, python_folder):
        _set_modes(top, READ_ONLY, READ_ONLY)
    tree = _Tree(base, root, flat, app, helper, python, python_folder, python_inner, strict_check)
    real_lstat = os.lstat

    def lstat(path: Any, *args: Any, **kwargs: Any) -> Any:
        info = real_lstat(path, *args, **kwargs)
        if isinstance(path, int) or kwargs.get("dir_fd") is not None:
            return info
        spelled = os.fsdecode(os.fspath(path))
        if not (spelled == str(base) or spelled.startswith(f"{base}{os.sep}")):
            return info
        return _AsItsOwner(info) if spelled in tree.user_owned else _AsRoot(info)

    monkeypatch.setattr(os, "lstat", lstat)
    monkeypatch.setattr(dashboard_verify, "_MACOS_BROWSER_ROOT", str(root), raising=False)
    monkeypatch.setattr(dashboard_verify, "_MACOS_BROWSERS", (str(flat), str(app)), raising=False)
    monkeypatch.setattr(dashboard_verify, "_MACOS_PYTHONS", (str(python),), raising=False)
    yield tree
    # Writable again, whatever a test closed, so tmp_path can be removed.
    for top in (root, python_folder):
        _set_modes(top, 0o644, 0o755)


# --------------------------------------------------------------------------- #
# 1. A helper beside the program that this account could change
# --------------------------------------------------------------------------- #


def test_a_helper_inside_the_bundle_left_user_owned_refuses_the_browser(planted):
    assert dashboard_verify.find_browser() == str(planted.flat)

    planted.user_owned.add(str(planted.helper))

    assert dashboard_verify.find_browser() is None


def test_a_group_writable_helper_inside_the_bundle_refuses_the_browser(planted):
    assert dashboard_verify.find_browser() == str(planted.flat)

    # The owner keeps no write bit, so only the group's bit says it can be changed.
    planted.helper.chmod(0o575)

    assert dashboard_verify.find_browser() is None


def test_a_helper_writable_by_every_account_but_its_owner_refuses_the_browser(planted):
    """This account owns the file on disk and its owner class has no write bit, so
    ``os.access`` says no and the group's bit is clear: only the other-write bit says
    another account could change it."""
    assert dashboard_verify.find_browser() == str(planted.flat)

    planted.helper.chmod(0o557)
    assert not os.access(planted.helper, os.W_OK)

    assert dashboard_verify.find_browser() is None


def test_a_helper_writable_by_this_account_alone_refuses_the_browser(planted):
    """No group or other bit is set, and lstat says root owns it: only ``os.access``,
    asked about the real file, says this account can write it."""
    assert dashboard_verify.find_browser() == str(planted.flat)

    planted.helper.chmod(0o755)

    assert dashboard_verify.find_browser() is None


# --------------------------------------------------------------------------- #
# 2. A folder on the program's chain
# --------------------------------------------------------------------------- #


def test_a_group_writable_folder_holding_the_program_refuses_the_browser(planted):
    assert dashboard_verify.find_browser() == str(planted.flat)

    planted.flat.parent.chmod(0o575)

    assert dashboard_verify.find_browser() is None


def test_the_strict_check_still_holds_each_program_on_macos(planted):
    assert dashboard_verify.find_browser() == str(planted.flat)
    assert dashboard_verify.find_launcher_python() == str(planted.python)
    assert planted.check.checked == [(str(planted.flat), True), (str(planted.python), True)]

    planted.check.refuse = True

    assert dashboard_verify.find_browser() is None
    assert dashboard_verify.find_launcher_python() is None


def test_a_folder_reached_through_a_link_refuses_the_browser(monkeypatch, planted):
    """Every entry under it passes the walk as spelled, but the link above it is no entry of
    the folder, so what the spelled path names could change after the walk."""
    assert dashboard_verify.find_browser() == str(planted.flat)

    via = planted.base / "via"
    via.symlink_to(".")
    root = via / planted.root.name
    flat = root / planted.flat.relative_to(planted.root)
    assert os.path.realpath(flat) == str(planted.flat)
    monkeypatch.setattr(dashboard_verify, "_MACOS_BROWSER_ROOT", str(root))
    monkeypatch.setattr(dashboard_verify, "_MACOS_BROWSERS", (str(flat),))

    assert dashboard_verify.find_browser() is None


def test_a_program_named_outside_its_folder_is_refused(monkeypatch, planted):
    """The strict check stand-in accepts it and its folder passes the walk; the program
    does not lie in the folder that was walked."""
    assert dashboard_verify.find_browser() == str(planted.flat)

    outside = planted.base / "outside" / "chrome-headless-shell"
    _make_file(outside)
    monkeypatch.setattr(dashboard_verify, "_MACOS_BROWSERS", (str(outside),))

    assert dashboard_verify.find_browser() is None


def test_a_program_in_a_folder_whose_name_starts_with_its_folders_name_is_refused(
    monkeypatch, planted
):
    """``browser-copy`` begins with the text ``browser`` and is not inside it."""
    assert dashboard_verify.find_browser() == str(planted.flat)

    sibling = planted.base / f"{planted.root.name}-copy" / "chrome-headless-shell"
    _make_file(sibling)
    assert str(sibling).startswith(str(planted.root))
    monkeypatch.setattr(dashboard_verify, "_MACOS_BROWSERS", (str(sibling),))

    assert dashboard_verify.find_browser() is None


# --------------------------------------------------------------------------- #
# 3. The launcher on macOS is never /usr/bin/python3
# --------------------------------------------------------------------------- #


def test_the_launcher_on_macos_is_never_usr_bin_python3(monkeypatch, on_macos, strict_check):
    """``/usr/bin/python3`` is there and passes the strict check, and is still not run: on
    macOS it is a shim that picks the real program from the active developer folder."""
    monkeypatch.setattr(os.path, "isfile", lambda path: path == "/usr/bin/python3")

    assert dashboard_verify.find_launcher_python() is None
    assert strict_check.checked == []
    pythons = _constant("_MACOS_PYTHONS")
    assert pythons
    for python in pythons:
        assert python.startswith("/Library/Developer/CommandLineTools/"), python
        assert not python.startswith("/usr/"), python
        assert "/Versions/Current/" not in python, python


def test_a_mac_with_a_browser_and_no_launcher_is_told_to_install_the_command_line_tools(
    monkeypatch, on_macos
):
    """The browser is found and the launcher is not: the Mac is told what to install on a
    Mac, never the Linux sentence about a distribution's package."""
    browser = f"{BROWSER_ROOT}/chrome-headless-shell-mac-arm64/chrome-headless-shell"
    monkeypatch.setattr(dashboard_verify, "find_browser", lambda: browser)
    monkeypatch.setattr(dashboard_verify, "find_launcher_python", lambda: None)

    v = dashboard_verify.verify_page("<p>x</p>", _read())

    assert v.status == STATUS_SKIPPED
    assert v.reason == _constant("_MACOS_NO_LAUNCHER")
    assert "install the distribution's python3 package" not in v.reason


# --------------------------------------------------------------------------- #
# 4. A browser under /Applications
# --------------------------------------------------------------------------- #


def test_a_mac_whose_only_browser_is_under_applications_is_told_what_to_install(
    monkeypatch, on_macos, strict_check
):
    """Every path of the Linux list is there too, and none of them is looked at."""
    read = _read()
    chrome = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
    present = {chrome, *_constant("_SYSTEM_BROWSERS")}
    monkeypatch.setattr(os.path, "isfile", lambda path: path in present)

    v = dashboard_verify.verify_page("<p>x</p>", read)

    assert v.status == STATUS_SKIPPED
    assert BROWSER_ROOT in v.reason
    assert "chrome-headless-shell" in v.reason and "administrator" in v.reason
    assert "/Applications" not in v.reason
    assert strict_check.checked == []


def test_every_macos_browser_sits_under_the_one_root_folder():
    assert _constant("_MACOS_BROWSER_ROOT") == BROWSER_ROOT
    browsers = _constant("_MACOS_BROWSERS")
    assert any(path.endswith("/chrome-headless-shell") for path in browsers)
    assert any(".app/Contents/MacOS/" in path for path in browsers)
    for path in browsers:
        assert path.startswith(f"{BROWSER_ROOT}/"), path
        for refused in ("/Applications/", "/Users/", "/opt/homebrew/", "/usr/local/", "~"):
            assert refused not in path, path


# --------------------------------------------------------------------------- #
# 5. A link whose target leaves the folder
# --------------------------------------------------------------------------- #


def test_the_links_a_bundle_holds_inside_its_folder_are_accepted(planted):
    """A version link, a link through it and a link that climbs with ``..`` all stay
    inside: the walk does not refuse a bundle for having links."""
    framework = planted.helper.parents[3]
    for link in (
        framework / "Versions" / "Current",
        framework / "Helpers",
        planted.app.parents[1] / "Resources" / "up",
    ):
        assert link.is_symlink(), link

    assert dashboard_verify.find_browser() == str(planted.flat)


def test_a_link_inside_the_folder_whose_target_leaves_it_refuses_the_browser(planted):
    assert dashboard_verify.find_browser() == str(planted.flat)

    framework = planted.helper.parents[3]
    with _open_for_writing(framework):
        _link(framework / "libEGL.dylib", planted.base / "outside" / "lib.dylib")

    assert dashboard_verify.find_browser() is None


def test_an_absolute_link_is_refused_where_its_text_also_names_a_file_inside(planted):
    """The kernel follows the absolute target outside the folder. The same text, read
    under the link's own folder, names a read-only, root-owned file that is inside, so
    nothing but the target being absolute refuses it."""
    assert dashboard_verify.find_browser() == str(planted.flat)

    target = planted.base / "outside" / "lib.dylib"
    look_alike = planted.root.joinpath(*target.parts[1:])
    with _open_for_writing(planted.root):
        _make_file(look_alike)
        _link(planted.root / "libEGL.dylib", target)
    _set_modes(planted.root / target.parts[1], READ_ONLY, READ_ONLY)
    assert os.path.realpath(planted.root / "libEGL.dylib") == str(target)
    assert look_alike.is_file()

    assert dashboard_verify.find_browser() is None


def test_a_link_that_leaves_the_folder_and_comes_back_refuses_the_browser(planted):
    """The resolved path is inside, but one hop is a link outside, which could be pointed
    elsewhere after the walk."""
    assert dashboard_verify.find_browser() == str(planted.flat)

    _link(planted.base / "outside" / "back", planted.flat.parent)
    with _open_for_writing(planted.root):
        _link(planted.root / "hop", "../outside/back")
    assert os.path.realpath(planted.root / "hop") == str(planted.flat.parent)

    assert dashboard_verify.find_browser() is None


def test_a_link_that_climbs_above_the_folder_and_back_in_is_refused(planted):
    """Its target names a place inside, but by way of the folder above it."""
    assert dashboard_verify.find_browser() == str(planted.flat)

    with _open_for_writing(planted.root):
        _link(planted.root / "back_in", "../browser/chrome-headless-shell-mac-arm64")
    assert os.path.realpath(planted.root / "back_in") == str(planted.flat.parent)

    assert dashboard_verify.find_browser() is None


def test_a_link_with_a_group_write_bit_is_refused(planted):
    if _LINK_MODES_ARE_FIXED:
        pytest.skip("every link here has mode 0o777, and there is no lchmod to change it")
    assert dashboard_verify.find_browser() == str(planted.flat)

    os.lchmod(planted.helper.parents[2] / "Current", 0o575)

    assert dashboard_verify.find_browser() is None


def test_a_link_left_user_owned_is_refused(planted):
    """The version link points inside, its own mode has no group or other write bit, and
    its folder is root's and read-only: only its owner refuses it."""
    assert dashboard_verify.find_browser() == str(planted.flat)

    current = planted.helper.parents[2] / "Current"
    assert current.is_symlink()
    planted.user_owned.add(str(current))

    assert dashboard_verify.find_browser() is None


def test_a_link_in_a_folder_this_account_can_write_is_refused(planted):
    """The link itself is root's and points inside; its folder is this account's to
    change, so the link could be replaced."""
    assert dashboard_verify.find_browser() == str(planted.flat)

    # The version link's folder: no group or other bit, writable by its owner alone.
    planted.helper.parents[2].chmod(0o755)

    assert dashboard_verify.find_browser() is None


def test_the_target_a_link_resolves_to_is_checked_as_an_entry_of_its_own(planted):
    assert dashboard_verify.find_browser() == str(planted.flat)

    # ``Versions/Current`` resolves to ``Versions/1``.
    planted.user_owned.add(str(planted.helper.parents[1]))

    assert dashboard_verify.find_browser() is None


def test_a_dangling_link_is_refused(planted):
    assert dashboard_verify.find_browser() == str(planted.flat)

    framework = planted.helper.parents[3]
    with _open_for_writing(framework):
        _link(framework / "libGone.dylib", "Versions/1/libGone.dylib")
    assert not (framework / "libGone.dylib").exists()

    assert dashboard_verify.find_browser() is None


def test_a_link_loop_is_refused(planted):
    assert dashboard_verify.find_browser() == str(planted.flat)

    resources = planted.app.parents[1] / "Resources"
    with _open_for_writing(resources):
        _link(resources / "loop_a", "loop_b")
        _link(resources / "loop_b", "loop_a")

    assert dashboard_verify.find_browser() is None


def test_a_chain_of_more_links_than_the_bound_is_refused(planted):
    """Every link in it points inside and the chain ends at a folder inside; only its
    length, one past the bound, refuses it."""
    assert dashboard_verify.find_browser() == str(planted.flat)

    hops = _constant("_MAX_LINK_HOPS")
    resources = planted.app.parents[1] / "Resources"
    with _open_for_writing(resources):
        for index in range(hops):
            _link(resources / f"chain_{index}", f"chain_{index + 1}")
        _link(resources / f"chain_{hops}", "../MacOS")

    assert dashboard_verify.find_browser() is None


def test_a_link_to_a_file_spelled_as_a_folder_is_refused(planted):
    """A trailing slash after a file names nothing the kernel can open."""
    assert dashboard_verify.find_browser() == str(planted.flat)

    with _open_for_writing(planted.root):
        _link(planted.root / "as_folder", f"{planted.flat.relative_to(planted.root)}/")
    assert not os.path.exists(planted.root / "as_folder")

    assert dashboard_verify.find_browser() is None


def test_a_link_that_resolves_to_the_folder_holding_it_is_not_inside_itself(planted):
    """Asked about the link as its own root: its one step is the link itself, inside, and
    the path it ends at is the folder above it, outside."""
    link = planted.base / "here"
    link.symlink_to(".")
    assert os.path.realpath(link) == str(planted.base)

    assert dashboard_verify._resolves_inside(str(link), str(link)) is False


# --------------------------------------------------------------------------- #
# 6. preflight on macOS and elsewhere
# --------------------------------------------------------------------------- #


def test_preflight_lets_a_mac_through_and_names_both_systems_elsewhere(monkeypatch, on_macos):
    assert dashboard_verify.preflight() == ""

    _set_platform(monkeypatch, linux=False, macos=False)

    assert dashboard_verify.preflight() == "this check runs on Linux and macOS only"


# --------------------------------------------------------------------------- #
# 7. The launcher's folder is walked as the browser's is
# --------------------------------------------------------------------------- #


def test_a_user_owned_program_inside_the_interpreters_folder_refuses_the_launcher(planted):
    assert dashboard_verify.find_launcher_python() == str(planted.python)

    planted.user_owned.add(str(planted.python_inner))

    assert dashboard_verify.find_launcher_python() is None


# --------------------------------------------------------------------------- #
# A walk that cannot finish refuses
# --------------------------------------------------------------------------- #


def test_a_folder_with_more_entries_than_the_bound_refuses_the_browser(monkeypatch, planted):
    assert dashboard_verify.find_browser() == str(planted.flat)

    monkeypatch.setattr(dashboard_verify, "_WALK_MAX_ENTRIES", 3, raising=False)

    assert dashboard_verify.find_browser() is None


def test_a_folder_the_walk_cannot_list_refuses_the_browser(planted):
    assert dashboard_verify.find_browser() == str(planted.flat)

    (planted.app.parents[1] / "Resources").chmod(0o000)

    assert dashboard_verify.find_browser() is None


def test_a_walk_that_cannot_list_a_folder_raises_its_own_refusal(planted):
    """The walk says why it refused, as the ``ValueError`` its callers expect, not as the
    error it read."""
    (planted.app.parents[1] / "Resources").chmod(0o000)

    with pytest.raises(ValueError, match="could not be read whole"):
        dashboard_verify._refuse_unless_protected_tree(str(planted.root))


# --------------------------------------------------------------------------- #
# Linux keeps its lists and its one check
# --------------------------------------------------------------------------- #


def test_on_linux_a_listed_program_is_held_to_the_strict_check_alone(
    monkeypatch, tmp_path, strict_check
):
    """No walk on Linux: a user-owned program the strict check accepts is the answer."""
    _set_platform(monkeypatch, linux=True, macos=False)
    browser = tmp_path / "chrome"
    python = tmp_path / "python3"
    _make_file(browser)
    _make_file(python)
    monkeypatch.setattr(dashboard_verify, "_SYSTEM_BROWSERS", (str(browser),))
    monkeypatch.setattr(dashboard_verify, "_SYSTEM_PYTHONS", (str(python),))

    assert dashboard_verify.find_browser() == str(browser)
    assert dashboard_verify.find_launcher_python() == os.path.realpath(python)
    assert strict_check.checked == [(str(browser), True), (os.path.realpath(python), True)]


# --------------------------------------------------------------------------- #
# Inside a run on macOS
# --------------------------------------------------------------------------- #


def test_a_sandbox_that_cannot_start_on_macos_is_named_without_linuxs_cause(monkeypatch, tmp_path):
    (tmp_path / "stderr.log").write_text("[1:2:FATAL:sandbox.cc:1] No usable sandbox!\n")
    monkeypatch.setattr(dashboard_verify, "_exited", lambda _proc, _seconds: True)
    proc = SimpleNamespace(pid=UNALLOCATABLE_PID)

    _set_platform(monkeypatch, linux=False, macos=True)
    on_a_mac = dashboard_verify._exit_reason(proc, str(tmp_path))
    _set_platform(monkeypatch, linux=True, macos=False)
    on_linux = dashboard_verify._exit_reason(proc, str(tmp_path))

    assert "does not turn the sandbox off" in on_a_mac
    assert "namespaces" not in on_a_mac
    assert "(it needs unprivileged user namespaces)" in on_linux


def _environment_a_run_starts_with(
    monkeypatch: pytest.MonkeyPatch, profile: Path
) -> list[tuple[str, str]]:
    """The environment ``_spawn`` hands the launcher, in order, taken before anything starts."""
    seen: list[dict[str, str]] = []

    def popen(_argv: list[str], **kwargs: Any) -> None:
        seen.append(kwargs["env"])
        raise OSError("stop here")

    monkeypatch.setattr(dashboard_verify.subprocess, "Popen", popen)
    with pytest.raises(OSError, match="stop here"):
        dashboard_verify._spawn("/opt/system-python", "/opt/chrome", str(profile), 7, 8)
    (env,) = seen
    return list(env.items())


def _four_fixed_variables(profile: Path) -> list[tuple[str, str]]:
    return [
        ("PATH", "/usr/bin:/bin"),
        ("HOME", str(profile)),
        ("TMPDIR", str(profile)),
        ("LANG", "C.UTF-8"),
    ]


def test_on_macos_the_run_also_sets_cffixed_user_home_to_the_profile(monkeypatch, tmp_path):
    _set_platform(monkeypatch, linux=False, macos=True)

    env = _environment_a_run_starts_with(monkeypatch, tmp_path)

    assert env == [*_four_fixed_variables(tmp_path), ("CFFIXED_USER_HOME", str(tmp_path))]


def test_on_linux_the_run_starts_with_the_four_fixed_variables_alone(monkeypatch, tmp_path):
    _set_platform(monkeypatch, linux=True, macos=False)

    env = _environment_a_run_starts_with(monkeypatch, tmp_path)

    assert env == _four_fixed_variables(tmp_path)


@pytest.mark.skipif(
    not (platform_compat.IS_LINUX or platform_compat.IS_MACOS),
    reason="the fake browser is a POSIX shell script",
)
def test_a_browser_that_exits_is_seen_to_exit_by_a_python_without_waitid(monkeypatch, tmp_path):
    """macOS builds of Python before 3.13 have no ``os.waitid``; the check still sees the
    browser exit, without reaping it, and says why it stopped."""
    temp_root = tmp_path / "tmp"
    temp_root.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(temp_root))
    monkeypatch.setattr(dashboard_verify, "_UNUSABLE", {})
    monkeypatch.setattr(platform_compat, "host_available_mib", lambda: 1 << 20)
    monkeypatch.setattr(dashboard_verify, "find_launcher_python", lambda: sys.executable)
    fake = FakeBrowser(
        tmp_path, mode="exit_at_start", exit_message="[1:2:FATAL:x.cc:1] the profile is locked"
    )
    monkeypatch.setattr(dashboard_verify, "find_browser", lambda: str(fake.executable))
    monkeypatch.delattr(os, "waitid", raising=False)

    v = dashboard_verify.verify_page("<p>x</p>", _read())

    assert v.status == STATUS_SKIPPED
    assert "the profile is locked" in v.reason
