"""Which browser and which Python the offline page check may run.

The page check in :mod:`kiro_crew.dashboard_verify` starts a browser outside the agent's
OS sandbox, on a save the agent triggers, so the program it runs must be one the agent
could not have written. This module owns that choice: the fixed install locations of a
system browser and of a system Python, and the provenance check each candidate passes
(:func:`kiro_crew.github_runner.validate_provider_executable` with
``require_protected=True``). It starts nothing: it names the two programs, or ``None``,
and the environment the browser starts with (:func:`_browser_environment`).

Which locations apply is decided by the system at each call (``platform_compat``'s
``IS_LINUX`` and ``IS_MACOS``). On Linux they are the package paths, each held to the
strict check alone. On macOS a browser bundle and the interpreter's framework run code
from beside the program, outside the folders the strict check walks, so each is also
held to a walk of the whole folder it runs from (:func:`_refuse_unless_protected_tree`).

``kiro_crew.dashboard_verify`` stays the import path: it binds the names its own code uses
and serves the rest through the mirror (:mod:`kiro_crew._facade_mirror`), so a patch
through it reaches this module too.
"""

from __future__ import annotations

import logging
import os
import stat
from collections.abc import Iterable
from typing import Final

from kiro_crew import github_runner, platform_compat

#: The page check's own logger: its log lines keep the name they are filtered and
#: captured by.
logger = logging.getLogger("kiro_crew.dashboard_verify")


# --------------------------------------------------------------------------- #
# which browser
# --------------------------------------------------------------------------- #

#: Install locations of a system browser: the real executable, never a wrapper script or a
#: link to one, because the provenance check below refuses a link. Fixed paths, never a
#: ``PATH`` lookup.
_SYSTEM_BROWSERS: Final[tuple[str, ...]] = (
    "/opt/google/chrome/chrome",
    "/usr/lib/chromium/chromium",
    "/usr/lib/chromium-browser/chromium-browser",
    "/usr/lib64/chromium-browser/chromium-browser",
    "/opt/microsoft/msedge/msedge",
)

#: Where an administrator-installed Python lives. The launcher that places the DevTools
#: pipe on descriptors 3 and 4 runs under one, and under no other: the gateway's own
#: interpreter often sits in a virtualenv the agent can write, and what the launcher
#: execs is only as trustworthy as the program that execs it.
_SYSTEM_PYTHONS: Final[tuple[str, ...]] = ("/usr/bin/python3",)

#: The one folder a browser runs from on macOS. ``/Library/Application Support`` is
#: root-owned and gives the admin group no write, so an administrator account needs
#: ``sudo`` to put anything under it: the same trust root the Linux package paths rest
#: on. ``/Applications`` is never a candidate: every administrator account can rename or
#: replace an app there without ``sudo``, and a browser's own updater rewrites it as the
#: user.
_MACOS_BROWSER_ROOT: Final[str] = "/Library/Application Support/KiroCrew/browser"

#: The browsers under that folder, at the paths Chrome for Testing's archives unpack to:
#: the flat ``chrome-headless-shell`` program in its folder, and the program inside the
#: ``.app`` bundle, each for Apple silicon and for Intel.
_MACOS_BROWSERS: Final[tuple[str, ...]] = (
    f"{_MACOS_BROWSER_ROOT}/chrome-headless-shell-mac-arm64/chrome-headless-shell",
    f"{_MACOS_BROWSER_ROOT}/chrome-headless-shell-mac-x64/chrome-headless-shell",
    f"{_MACOS_BROWSER_ROOT}/chrome-mac-arm64/Google Chrome for Testing.app"
    "/Contents/MacOS/Google Chrome for Testing",
    f"{_MACOS_BROWSER_ROOT}/chrome-mac-x64/Google Chrome for Testing.app"
    "/Contents/MacOS/Google Chrome for Testing",
)

#: The interpreter of Apple's Command Line Tools on macOS, by its full path. Its
#: framework version folder, two levels above it, is walked whole: the program
#: re-executes a second one inside that folder and loads its library from it.
#: ``/usr/bin/python3`` is never a candidate: it is a shim that picks the real program at
#: run time from the active developer folder, which can be an Xcode under
#: ``/Applications``. ``bin/python3`` and ``Versions/Current`` are not named either: both
#: are links, which the strict check refuses.
_MACOS_PYTHONS: Final[tuple[str, ...]] = (
    "/Library/Developer/CommandLineTools/Library/Frameworks/Python3.framework/Versions/3.9"
    "/bin/python3.9",
)

#: What a Mac without such a browser, or without such a Python, is told.
_MACOS_NO_BROWSER: Final[str] = (
    "no browser that an administrator installed was found on this Mac; to fix it, an "
    "administrator unzips Chrome for Testing's chrome-headless-shell for this Mac into "
    f"{_MACOS_BROWSER_ROOT}, owned by root and writable by no other account"
)
_MACOS_NO_LAUNCHER: Final[str] = (
    "no Python that an administrator installed was found to start the browser on this "
    "Mac; to fix it, an administrator installs Apple's Command Line Tools, which put one "
    f"at {', '.join(_MACOS_PYTHONS)}"
)

#: Most entries one walk reads before it refuses. A Chrome for Testing build holds a few
#: thousand entries, and the interpreter's version folder about as many with its whole
#: standard library; this leaves room for both browser shapes side by side and for a
#: later release, and keeps the walk short next to the run's time limit.
_WALK_MAX_ENTRIES: Final[int] = 20_000

#: Most links one resolution follows: the kernel's own bound on macOS (``MAXSYMLINKS``).
_MAX_LINK_HOPS: Final[int] = 32


def find_browser() -> str | None:
    """A browser this gateway may run, or ``None``.

    Only one that the agent could not have put there: root-owned, not a link, and not
    writable by this account through any parent
    (``validate_provider_executable(..., require_protected=True)``). The browser runs
    OUTSIDE the agent's OS sandbox, and a save is the agent's to trigger, so a user-owned
    build such as one in a Playwright cache the agent can write would let it run a program
    of its own choosing with the gateway's reach.
    That leaves browsers an administrator installed, which is why this is the whole list.
    On macOS the list is :data:`_MACOS_BROWSERS`, and the whole of
    :data:`_MACOS_BROWSER_ROOT` is walked too; on any other system there is none.
    """
    if platform_compat.IS_MACOS:
        return _first_on_macos(
            ((candidate, _MACOS_BROWSER_ROOT) for candidate in _MACOS_BROWSERS),
            "browser candidate",
        )
    if not platform_compat.IS_LINUX:
        return None
    for candidate in _SYSTEM_BROWSERS:
        if not os.path.isfile(candidate):
            continue
        try:
            return github_runner.validate_provider_executable(candidate, require_protected=True)
        except Exception:
            logger.debug("browser candidate refused: %s", candidate, exc_info=True)
    return None


def find_launcher_python() -> str | None:
    """A Python this gateway may run to start the browser, or ``None``.

    Held to the same bar as the browser (:func:`find_browser`): root-owned, not a link,
    not writable by this account. A link such as ``/usr/bin/python3`` is resolved first,
    and it is the resolved file that is checked and run. On macOS the list is
    :data:`_MACOS_PYTHONS`, named by the file itself and never resolved, and each one's
    version folder is walked whole.
    """
    if platform_compat.IS_MACOS:
        return _first_on_macos(
            ((p, os.path.dirname(os.path.dirname(p))) for p in _MACOS_PYTHONS),
            "launcher interpreter",
        )
    if not platform_compat.IS_LINUX:
        return None
    for candidate in _SYSTEM_PYTHONS:
        if not os.path.isfile(candidate):
            continue
        try:
            return github_runner.validate_provider_executable(
                os.path.realpath(candidate), require_protected=True
            )
        except Exception:
            logger.debug("launcher interpreter refused: %s", candidate, exc_info=True)
    return None


def _browser_environment(profile: str) -> dict[str, str]:
    """The whole environment the launcher and the browser start with.

    Nothing of the gateway's own environment is in it. ``HOME``, ``TMPDIR`` and, on macOS,
    ``CFFIXED_USER_HOME`` name the run's throwaway *profile*; ``PATH`` names ``/usr/bin``
    and ``/bin``.
    """
    env = {"PATH": "/usr/bin:/bin", "HOME": profile, "TMPDIR": profile, "LANG": "C.UTF-8"}
    if platform_compat.IS_MACOS:
        # macOS takes ~/Library from the account database, not HOME, so this is set to the profile.
        env["CFFIXED_USER_HOME"] = profile
    return env


# --------------------------------------------------------------------------- #
# the walk of the folder a program runs from, on macOS
# --------------------------------------------------------------------------- #


def _first_on_macos(candidates: Iterable[tuple[str, str]], what: str) -> str | None:
    """The first ``(program, folder)`` that passes the strict check and the walk, or ``None``."""
    for candidate, folder in candidates:
        if not os.path.isfile(candidate):
            continue
        try:
            if not _within(candidate, folder):
                raise ValueError(f"{candidate} is not inside {folder}")
            found = github_runner.validate_provider_executable(candidate, require_protected=True)
            _refuse_unless_protected_tree(folder)
            return found
        except Exception:
            logger.debug("%s refused: %s", what, candidate, exc_info=True)
    return None


def _within(path: str, folder: str) -> bool:
    """Whether *path* is *folder* or lies under it, compared as spelled."""
    return path == folder or path.startswith(folder.rstrip("/") + "/")


def _refuse_unless_protected_tree(root: str) -> None:
    """Raise ``ValueError`` unless nothing under *root*, *root* included, is this
    account's to change. Called before every run; its verdict is never kept.

    Every entry is read by ``lstat``, so a link is judged as itself: owned by root, no
    group or other write bit, and, for anything but a link, the system's own answer to a
    write probe for this account is no (``os.access(path, os.W_OK)``). A link must also
    resolve inside *root* at every step (:func:`_resolves_inside`). A walk that cannot
    finish -- an unreadable folder, any error, more than :data:`_WALK_MAX_ENTRIES`
    entries -- refuses.
    """
    if os.path.realpath(root) != root:
        raise ValueError(f"{root} is not a canonical path")
    pending = [root]
    found = 1
    try:
        while pending:
            path = pending.pop()
            info = os.lstat(path)
            if info.st_uid != 0:
                raise ValueError(f"{path} is not root-owned")
            if info.st_mode & (stat.S_IWGRP | stat.S_IWOTH):
                raise ValueError(f"{path} is writable by its group or by every account")
            if stat.S_ISLNK(info.st_mode):
                if not _resolves_inside(path, root):
                    raise ValueError(f"{path} does not resolve inside {root}")
                # No write probe for a link: its content cannot be rewritten in place,
                # replacing it needs write on its folder, whose own entry is probed, and
                # a write through it lands on its target, probed where it lies.
                continue
            if os.access(path, os.W_OK):
                raise ValueError(f"{path} is writable by the gateway user")
            if stat.S_ISDIR(info.st_mode):
                names = os.listdir(path)
                found += len(names)
                if found > _WALK_MAX_ENTRIES:
                    raise ValueError(f"{root} holds more than {_WALK_MAX_ENTRIES} entries")
                pending.extend(os.path.join(path, name) for name in names)
    except OSError as exc:
        raise ValueError(f"{root} could not be read whole") from exc


def _resolves_inside(link: str, root: str) -> bool:
    """Whether *link* resolves inside *root* with every step of the way inside it.

    Resolved by hand, one component at a time as the kernel does, because a step through
    a place outside *root* could be changed after this check even when the path comes
    back in. False for a step outside *root* (an absolute target, a climb above *root*),
    for a component that is neither a folder nor the last one, and past
    :data:`_MAX_LINK_HOPS` links, which is where a loop ends. A component that does not
    exist (a dangling link) raises ``OSError``. The path it ends at holds no link, so it
    is an entry the walk checks like any other.
    """
    folder, parts, hops = os.path.dirname(link), [os.path.basename(link)], 0
    while parts:
        part = parts.pop(0)
        if part in ("", "."):
            continue
        folder = os.path.dirname(folder) if part == ".." else os.path.join(folder, part)
        if not _within(folder, root):
            return False
        mode = os.lstat(folder).st_mode
        if not stat.S_ISLNK(mode):
            if parts and not stat.S_ISDIR(mode):
                return False
            continue
        hops += 1
        if hops > _MAX_LINK_HOPS:
            return False
        content = os.readlink(folder)
        if content.startswith("/"):
            return False
        parts = content.split("/") + parts
        folder = os.path.dirname(folder)
    return _within(folder, root)
