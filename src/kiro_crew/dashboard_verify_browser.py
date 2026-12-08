"""Which browser and which Python the offline page check may run.

The page check in :mod:`kiro_crew.dashboard_verify` starts a browser outside the agent's
OS sandbox, on a save the agent triggers, so the program it runs must be one the agent
could not have written. This module owns that choice: the fixed install locations of a
system browser and of a system Python, and the provenance check each candidate passes
(:func:`kiro_crew.github_runner.validate_provider_executable` with
``require_protected=True``). It starts nothing; it only names the two programs, or
``None``.

``kiro_crew.dashboard_verify`` stays the import path: it binds every name here, and a
patch through it reaches this module too (:mod:`kiro_crew._facade_mirror`).
"""

from __future__ import annotations

import logging
import os
from typing import Final

from kiro_crew import github_runner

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


def find_browser() -> str | None:
    """A browser this gateway may run, or ``None``.

    Only one that the agent could not have put there: root-owned, not a link, and not
    writable by this account through any parent
    (``validate_provider_executable(..., require_protected=True)``). The browser runs
    OUTSIDE the agent's OS sandbox, and a save is the agent's to trigger, so a user-owned
    build such as one in a Playwright cache the agent can write would let it run a program
    of its own choosing with the gateway's reach.
    That leaves browsers an administrator installed, which is why this is the whole list.
    """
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
    and it is the resolved file that is checked and run.
    """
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
