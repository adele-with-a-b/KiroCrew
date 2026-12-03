"""Whether a start opens the dashboard in the person's browser: the one decision.

Every place that opens a browser because something started asks :func:`skip_reason`
and keeps no copy of its condition: the gateway's boot
(``slack.gateway_runtime.service_boot``) and the sign-in screen a signed-out LTS
start serves in its place (``cli._serve_sign_in_first``, which hands the answer to
``lts_signin_gateway``). An open a person asks for, by a click or a command, is not
a start and does not ask.

A start opens no browser when:

- it asked for none (:data:`ASKED`): ``--no-open``, which ``--test-mode`` forces, or
  ``dashboard.auto_open_browser`` off;
- it runs in a headless remote session (:data:`HEADLESS`): SSH or Session Manager
  with no display, not on macOS, where a console browser would take over the
  terminal;
- its data home is not the account's own default data home (:data:`THROWAWAY`): a
  pod, or a copy started for a test or a screenshot, whose tab would outlive it at
  a port where nothing listens any more.

The account's own data home is ``.kiro/crew`` under the home the account database
names (``platform_compat.account_home``), so neither a ``HOME`` nor a
``KIROCREW_HOME`` the caller set moves it. Where that home cannot be told (Windows,
or a uid with no row in the database), the process's ``Path.home()`` stands in, so
there only a data home that ``KIROCREW_HOME`` moved counts as a throwaway.
"""

from __future__ import annotations

import os
from pathlib import Path

from kiro_crew import platform_compat

#: The start asked for no browser. Nothing is printed.
ASKED = "asked"
#: A headless remote session.
HEADLESS = "headless"
#: The data home is not the account's own.
THROWAWAY = "throwaway"

#: The line the gateway prints for a reason the start did not ask for.
SKIP_LINES: dict[str, str] = {
    HEADLESS: "👻 Headless remote session — skipping browser auto-open",
    THROWAWAY: "👻 Not this account's own data home — skipping browser auto-open",
}


def skip_reason(*, no_open: bool, auto_open_browser: bool) -> str | None:
    """Why this start opens no browser, or ``None`` when it opens one."""
    if no_open or not auto_open_browser:
        return ASKED
    if _headless_remote_session():
        return HEADLESS
    if not on_accounts_own_data_home():
        return THROWAWAY
    return None


def _headless_skips_here() -> bool:
    """Whether a headless remote session skips the browser here (not on macOS)."""
    return not platform_compat.IS_MACOS


def _headless_remote_session() -> bool:
    from kiro_crew.dashboard.urls import is_ssm_session

    is_remote = bool(os.environ.get("SSH_CONNECTION") or os.environ.get("SSH_CLIENT"))
    is_remote = is_remote or is_ssm_session()
    has_display = bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))
    return is_remote and not has_display and _headless_skips_here()


def on_accounts_own_data_home() -> bool:
    """Whether this process runs on the account's own default data home."""
    from kiro_crew.config import paths

    # shortcut: with no account home to read, a substituted HOME or USERPROFILE
    # reads as the account's own; read the Windows profile folder of the process
    # token here if a throwaway copy there is ever started that way.
    root = platform_compat.account_home() or Path.home()
    own = root / paths.KIRO_BASE_DIR_NAME / paths.CONFIG_DIR_LEAF
    return _folded(paths.peek_data_home()) == _folded(own)


def _folded(path: Path) -> str:
    """*path* resolved and folded, so two spellings of one folder compare equal."""
    try:
        path = path.resolve()
    except OSError:
        pass
    return os.path.normcase(str(platform_compat.strip_extended_length_prefix(path)))
