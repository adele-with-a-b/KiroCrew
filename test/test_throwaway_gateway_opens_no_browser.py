"""A throwaway gateway opens no browser: a pod, a moved data home, a substituted ``HOME``.

Nothing here starts a gateway, a pod, a browser or a child: the one decision is asked
directly, a pod's boot runs with ``os.execve`` and its child probe replaced, and the
sign-in screen's start is a recorder. Every home is under ``tmp_path``, and the
account database is replaced, so no real account is read. The gateway boot's own site
is pinned in ``test_slack_gateway_run.py::TestBgSessionDashboardBranch`` (its
``throwaway_skips_auto_open`` case), where the boot harness lives.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from pod_helpers import (  # noqa: F401 -- the autouse fixtures register by import
    _fake_node_toolchain,
    _isolate_pod_host_state,
    _ready_worktree,
    _systemd_backend,
    requires_posix_pod_lifecycle,
)

from kiro_crew import platform_compat
from kiro_crew.config import paths
from kiro_crew.pod import runtime as rt
from kiro_crew.pod import runtime_boot
from kiro_crew.pod.config import PodConfig

_SESSION_ENV = ("SSH_CONNECTION", "SSH_CLIENT", "DISPLAY", "WAYLAND_DISPLAY")


def _place(
    monkeypatch: pytest.MonkeyPatch,
    *,
    account: Path | None,
    home: Path,
    kirocrew_home: str | None = None,
) -> None:
    """The account database names *account*; ``HOME`` is *home*; ``KIROCREW_HOME`` as given.

    A local, displayed session that is not remote, so only the data home decides.
    """
    monkeypatch.setattr(platform_compat, "account_home", lambda: account)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    monkeypatch.setenv("HOME", str(home))
    # The default home this process resolved before the test is not this test's.
    monkeypatch.setattr(paths, "_resolved_home", None)
    if kirocrew_home is None:
        monkeypatch.delenv("KIROCREW_HOME", raising=False)
    else:
        monkeypatch.setenv("KIROCREW_HOME", kirocrew_home)
    for name in _SESSION_ENV:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr("kiro_crew.dashboard.urls.is_ssm_session", lambda: False)


def _reason(**flags: bool) -> str | None:
    from kiro_crew.dashboard import auto_open

    kwargs = {"no_open": False, "auto_open_browser": True, **flags}
    return auto_open.skip_reason(**kwargs)


# --- The one decision ---------------------------------------------------------------


def test_a_data_home_moved_by_kirocrew_home_opens_nothing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from kiro_crew.dashboard import auto_open

    account = tmp_path / "account"
    _place(monkeypatch, account=account, home=account, kirocrew_home=str(tmp_path / "copy"))
    assert _reason() == auto_open.THROWAWAY


def test_a_substituted_home_opens_nothing(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from kiro_crew.dashboard import auto_open

    _place(monkeypatch, account=tmp_path / "account", home=tmp_path / "other")
    assert _reason() == auto_open.THROWAWAY


def test_the_accounts_own_default_home_opens_as_before(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from kiro_crew.dashboard import auto_open

    account = tmp_path / "account"
    _place(monkeypatch, account=account, home=account)
    assert _reason() is None
    # The base's three reasons to stay closed still hold there.
    assert _reason(no_open=True) == auto_open.ASKED
    assert _reason(auto_open_browser=False) == auto_open.ASKED
    monkeypatch.setattr(auto_open, "_headless_skips_here", lambda: True)
    monkeypatch.setenv("SSH_CONNECTION", "10.0.0.1 1 10.0.0.2 22")
    assert _reason() == auto_open.HEADLESS


@pytest.mark.parametrize("spelling", ["linked_account", "trailing_slash"])
def test_the_accounts_own_home_reached_another_way_is_still_its_own(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, spelling: str
) -> None:
    real = tmp_path / "real"
    real.mkdir()
    if spelling == "linked_account":
        if not platform_compat.IS_POSIX:
            pytest.skip("a symbolic link needs a privilege on Windows")
        link = tmp_path / "link"
        link.symlink_to(real, target_is_directory=True)
        _place(monkeypatch, account=link, home=real)
    else:
        own = real / paths.KIRO_BASE_DIR_NAME / paths.CONFIG_DIR_LEAF
        _place(monkeypatch, account=real, home=real, kirocrew_home=f"{own}{os.sep}")
    assert _reason() is None


def test_with_no_account_home_only_a_moved_data_home_is_a_throwaway(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from kiro_crew.dashboard import auto_open

    # Windows, or a uid with no row: a substituted home cannot be told from the
    # account's own, so it opens as before.
    _place(monkeypatch, account=None, home=tmp_path / "other")
    assert _reason() is None
    _place(monkeypatch, account=None, home=tmp_path / "other", kirocrew_home=str(tmp_path / "c"))
    assert _reason() == auto_open.THROWAWAY


# --- The account's home ---------------------------------------------------------------


@pytest.mark.skipif(not platform_compat.IS_POSIX, reason="the account database is POSIX")
def test_the_account_home_is_read_from_the_account_never_from_home(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import pwd

    rows = {os.geteuid(): SimpleNamespace(pw_dir=str(tmp_path / "account"))}

    def getpwuid(uid: int) -> SimpleNamespace:
        return rows[uid]

    monkeypatch.setattr(pwd, "getpwuid", getpwuid)
    for home in (tmp_path / "one", tmp_path / "two"):
        monkeypatch.setenv("HOME", str(home))
        monkeypatch.setenv("KIROCREW_HOME", str(home / "crew"))
        assert platform_compat.account_home() == tmp_path / "account"
    rows[os.geteuid()] = SimpleNamespace(pw_dir="")
    assert platform_compat.account_home() is None
    rows.clear()
    assert platform_compat.account_home() is None


# --- The sign-in screen's start site ------------------------------------------------


def _sign_in_no_open(monkeypatch: pytest.MonkeyPatch, *, setting: bool = True) -> bool:
    """The ``no_open`` a signed-out start hands the sign-in screen; nothing is served."""
    from kiro_crew import cli
    from kiro_crew import lts_signin_gateway as signin
    from kiro_crew.config.loader import KiroCrewConfig

    seen: dict[str, Any] = {}
    stub = SimpleNamespace(
        dashboard=SimpleNamespace(auto_open_browser=setting, url="http://127.0.0.1:5999"),
        load_credentials=lambda propagate: {},
    )

    class _Lock:
        def __init__(self, *_args: object, **_kwargs: object) -> None:
            pass

        def acquire(self) -> _Lock:
            return self

        def release(self) -> None:
            pass

    monkeypatch.setattr(KiroCrewConfig, "load", classmethod(lambda cls, *a, **k: stub))
    monkeypatch.setattr(cli, "GatewayLock", _Lock)
    monkeypatch.setattr(cli, "_start_gateway_log_after_lock", lambda: None)
    monkeypatch.setattr(signin, "applies", lambda _exc: True)
    monkeypatch.setattr(signin, "sign_in_then_exit", lambda _exc, **kwargs: seen.update(kwargs))
    cli._serve_sign_in_first(argparse.Namespace(command="gateway"), RuntimeError("signed out"))
    return bool(seen["no_open"])


def test_the_sign_in_screen_of_a_moved_data_home_opens_nothing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    account = tmp_path / "account"
    _place(monkeypatch, account=account, home=account, kirocrew_home=str(tmp_path / "copy"))
    assert _sign_in_no_open(monkeypatch) is True


def test_the_sign_in_screen_of_the_accounts_own_home_opens_as_before(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    account = tmp_path / "account"
    _place(monkeypatch, account=account, home=account)
    assert _sign_in_no_open(monkeypatch) is False
    assert _sign_in_no_open(monkeypatch, setting=False) is True


@pytest.mark.parametrize("reason", [None, "asked", "headless", "throwaway"])
def test_the_sign_in_screen_follows_the_one_decision(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, reason: str | None
) -> None:
    from kiro_crew.dashboard import auto_open

    _place(monkeypatch, account=tmp_path, home=tmp_path)
    monkeypatch.setattr(auto_open, "skip_reason", lambda **_flags: reason)
    assert _sign_in_no_open(monkeypatch) is (reason is not None)


# --- A pod ----------------------------------------------------------------------------


def _booted_argv(root: Path, monkeypatch: pytest.MonkeyPatch, *, flags: bool = True) -> list[str]:
    """Boot a ready pod; return the exec argv. No child, no gateway: both are replaced."""
    monkeypatch.setenv("KIROCREW_POD_ENV_DIR", str(root / "env"))
    monkeypatch.setenv("KIROCREW_POD_ROOT", str(root / "pods"))
    c = PodConfig.load()
    rt.pin_checkout(c, "x", _ready_worktree(root, "x", flags=flags))
    seen: list[list[str]] = []
    monkeypatch.setattr(rt, "derive_port", lambda cfg, n: 7811)
    monkeypatch.setattr(runtime_boot, "_probe_pod_child_bootstrap", lambda *_a, **_k: None)
    monkeypatch.setattr(os, "execve", lambda path, argv, e: seen.append(argv))
    rt.boot(c, "x")
    assert len(seen) == 1, "boot did not exec exactly once"
    return seen[0][1:]


@requires_posix_pod_lifecycle
def test_a_pod_start_carries_no_open_for_a_checkout_that_knows_it(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    assert "--no-open" in _booted_argv(tmp_path, monkeypatch)


@requires_posix_pod_lifecycle
def test_a_pod_start_drops_no_open_for_a_checkout_that_does_not_know_it(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    argv = _booted_argv(tmp_path, monkeypatch, flags=False)
    assert argv[0] == "gateway" and "--no-open" not in argv
    assert "--no-open not found in this checkout's cli.py" in capsys.readouterr().out
    # The seeded config carries the guarantee for that checkout.
    home = PodConfig.load().home_dir("x")
    seeded = json.loads((home / "config.json").read_text(encoding="utf-8"))
    assert seeded["dashboard"]["auto_open_browser"] is False


@requires_posix_pod_lifecycle
def test_a_blank_pod_config_has_the_browser_off(tmp_path: Path) -> None:
    home = tmp_path / "pod-home"
    rt.write_pod_config(home, "")
    seeded = json.loads((home / "config.json").read_text(encoding="utf-8"))
    assert seeded["dashboard"]["auto_open_browser"] is False
    assert seeded["tunnel"]["enabled"] is False


@requires_posix_pod_lifecycle
def test_a_seeded_pod_config_has_the_browser_off(tmp_path: Path) -> None:
    seed = tmp_path / "seed"
    seed.mkdir()
    (seed / "config.json").write_text(
        json.dumps({"dashboard": {"auto_open_browser": True, "theme_color": "emerald"}}),
        encoding="utf-8",
    )
    home = tmp_path / "pod-home"
    rt.write_pod_config(home, str(seed))
    seeded = json.loads((home / "config.json").read_text(encoding="utf-8"))
    assert seeded["dashboard"] == {"auto_open_browser": False, "theme_color": "emerald"}
    # A scenario pod re-runs the same floor on every boot.
    data: dict[str, Any] = {"dashboard": "not a section"}
    rt._apply_seed_config_floor(data)
    assert data["dashboard"] == {"auto_open_browser": False}
