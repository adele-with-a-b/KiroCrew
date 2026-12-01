"""A link-preview provider's authority is granted by what it can see, not by its id.

* Hosts are normalized (case, trailing dot, IDNA) and may not claim a public
  suffix or a bare TLD.
* The approved set stores the normalized hosts and each pattern; an update that
  adds one holds it back until the owner approves, one that drops one needs
  nothing, and a stored set from before these families approves what is declared.
* The dashboard mirrors the normalization and the suffix list.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest

from kiro_crew.apps import app_frame as lpf
from kiro_crew.apps import link_preview_grants as g
from kiro_crew.apps import point_grants as pg
from kiro_crew.apps.manager_records import (
    STAGED_GRANT_FAMILIES,
    _approved_grants_after_manifest_change,
    _declared_grant_entries,
    _held_back_entries,
    _parse_approved_grants,
)
from kiro_crew.apps.manifest_contributes import LinkPreviewConfig

ROOT = Path(__file__).resolve().parents[1]


def _manifest(hosts: list[str], patterns: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    preview: dict[str, Any] = {"id": "cards", "entry": "dist/lp.mjs", "hosts": hosts}
    if patterns is not None:
        preview["textPatterns"] = patterns
    return {
        "name": "cards-app",
        "permissions": {"api": ["/api/x"]},
        "contributes": {"linkPreviews": [preview]},
    }


@pytest.mark.parametrize(
    ("raw", "normal"),
    [
        ("Tickets.Example.COM.", "tickets.example.com"),
        (".Example.dev", ".example.dev"),
        ("bücher.example", "xn--bcher-kva.example"),
        # Transitional IDNA would turn this into fass.de, a different domain from
        # the browser's xn--fa-hia.de: refused, never claimed as the wrong one.
        ("faß.de", None),
        ("σίσυφος\u03c2.example", None),
        ("", None),
        (".", None),
    ],
)
def test_hosts_are_normalized(raw: str, normal: str | None) -> None:
    assert g.normalize_host(raw) == normal


@pytest.mark.parametrize(
    "host", [".co.uk", "co.uk", "com.au", ".github.io", "vercel.app", "com", ".dev"]
)
def test_a_public_suffix_or_bare_tld_is_refused(host: str) -> None:
    normal = g.normalize_host(host)
    assert normal is not None
    assert g.host_refusal(normal) is not None
    errors = LinkPreviewConfig.from_dict({"id": "c", "entry": "x.mjs", "hosts": [host]}).validate()
    assert any("hosts entry" in e for e in errors), errors


@pytest.mark.parametrize(
    "host", ["example.co.uk", ".example.com", "me.github.io", "xn--bcher-kva.example"]
)
def test_an_ordinary_host_is_accepted(host: str) -> None:
    assert g.host_refusal(host) is None


def test_the_manifest_keeps_the_normalized_form() -> None:
    cfg = LinkPreviewConfig.from_dict(
        {"id": "c", "entry": "x.mjs", "hosts": ["Tickets.Example.COM."]}
    )
    assert cfg.hosts == ["tickets.example.com"]
    assert cfg.validate() == []


#: Each opt-in flag of a provider: its grant family, the one entry, and the row keys.
_FLAGS = [
    ("fullUrl", "linkPreviewFullUrl", g.FULL_URL_ENTRY, "stagedFullUrl"),
    ("sessionKey", "linkPreviewSessionKey", g.SESSION_KEY_ENTRY, "stagedSessionKey"),
]


@pytest.mark.parametrize("flag", [f[0] for f in _FLAGS])
def test_an_opt_in_flag_is_an_explicit_boolean(flag: str) -> None:
    on = LinkPreviewConfig.from_dict(
        {"id": "c", "entry": "x.mjs", "hosts": ["a.example.com"], flag: True}
    )
    assert getattr(on, flag) and on.to_dict()[flag] is True
    off = LinkPreviewConfig.from_dict({"id": "c", "entry": "x.mjs", "hosts": ["a.example.com"]})
    assert flag not in off.to_dict()
    bad = LinkPreviewConfig.from_dict(
        {"id": "c", "entry": "x.mjs", "hosts": ["a.example.com"], flag: "yes"}
    )
    assert any(f"{flag} must be true or false" in e for e in bad.validate())


def test_the_descriptor_is_hosts_and_patterns() -> None:
    m = _manifest(
        ["A.Example.com.", ".b.example.com"], [{"id": "t", "pattern": "T-\\d+", "flags": "gi"}]
    )
    src = pg.grant_source(m)
    assert src is not None
    assert src["api"] == ["/api/x"]
    assert src["linkPreviewHosts"] == ["a.example.com", ".b.example.com"]
    assert src["linkPreviewTextPatterns"] == ["t:i:T-\\d+"]
    assert set(STAGED_GRANT_FAMILIES) >= set(g.LINK_PREVIEW_GRANT_FAMILIES)
    assert _declared_grant_entries(src)["linkPreviewHosts"] == ["a.example.com", ".b.example.com"]


def test_a_widening_update_holds_the_new_host_and_pattern_back() -> None:
    old = pg.grant_source(_manifest(["a.example.com"], [{"id": "t", "pattern": "T-\\d+"}]))
    new = pg.grant_source(
        _manifest(["a.example.com", "b.example.com"], [{"id": "t", "pattern": "T-\\d+|.*"}])
    )
    approved = _approved_grants_after_manifest_change(
        existing_approved=_declared_grant_entries(old), old_permissions=old, new_permissions=new
    )
    assert approved["linkPreviewHosts"] == ["a.example.com"]
    # Same id, another regex: a new entry, not approved.
    assert approved["linkPreviewTextPatterns"] == []
    held = _held_back_entries(approved, new)
    assert held["linkPreviewHosts"] == ["b.example.com"]
    assert held["linkPreviewTextPatterns"] == ["t::T-\\d+|.*"]


def _with_flag(m: dict[str, Any], flag: str, on: bool) -> dict[str, Any]:
    m["contributes"]["linkPreviews"][0][flag] = on
    return m


@pytest.mark.parametrize("flag,family,entry,staged_key", _FLAGS)
def test_turning_an_opt_in_flag_on_is_held_back(
    monkeypatch: pytest.MonkeyPatch, flag: str, family: str, entry: str, staged_key: str
) -> None:
    """Whole URLs can carry a signed link's credential, and which chat a person has
    open is theirs: asking for either widens."""
    old = pg.grant_source(_with_flag(_manifest(["a.example.com"]), flag, False))
    new = pg.grant_source(_with_flag(_manifest(["a.example.com"]), flag, True))
    assert old is not None and new is not None
    assert old[family] == []
    assert new[family] == [entry]
    approved = _approved_grants_after_manifest_change(
        existing_approved=_declared_grant_entries(old), old_permissions=old, new_permissions=new
    )
    assert approved[family] == []
    assert _held_back_entries(approved, new)[family] == [entry]

    def staged(name: str, fam: str, read: Any) -> list[str]:
        return list(approved[fam])

    monkeypatch.setattr("kiro_crew.apps.manager_records.staged_app_grants", staged)
    row = g.link_preview_grant_row(
        "cards-app", _with_flag(_manifest(["a.example.com"]), flag, True)
    )
    assert row["linkPreviewGrant"][flag] is False
    assert row["linkPreviewGrant"][staged_key] is True
    # Turning it off again needs nothing.
    back = _approved_grants_after_manifest_change(
        existing_approved={**approved, family: [entry]},
        old_permissions=new,
        new_permissions=old,
    )
    assert not any(_held_back_entries(back, old).values())


def test_a_session_key_approval_from_before_message_navigation_is_asked_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A stored bare ``sessionKey`` entry granted only the chat. ``sessionKey:nav``
    also grants the message, the tab and the jump, so it is held back until the
    owner approves it, on the page and on an update."""
    assert g.SESSION_KEY_ENTRY == "sessionKey:nav"
    manifest = _with_flag(_manifest(["a.example.com"]), "sessionKey", True)
    src = pg.grant_source(manifest)
    assert src is not None
    stored = {**_declared_grant_entries(src), "linkPreviewSessionKey": ["sessionKey"]}
    assert _held_back_entries(stored, src)["linkPreviewSessionKey"] == ["sessionKey:nav"]
    after_update = _approved_grants_after_manifest_change(
        existing_approved=stored, old_permissions=src, new_permissions=src
    )
    assert after_update["linkPreviewSessionKey"] == []

    def staged(name: str, fam: str, read: Any) -> list[str]:
        return [e for e in read() if e in stored[fam]]

    monkeypatch.setattr("kiro_crew.apps.manager_records.staged_app_grants", staged)
    row = g.link_preview_grant_row("cards-app", manifest)["linkPreviewGrant"]
    assert row["sessionKey"] is False
    assert row["stagedSessionKey"] is True


def test_the_dashboard_approves_the_session_key_entry_the_backend_declares() -> None:
    ts = (ROOT / "website/src/pages/appDetailPageStagedGrants.ts").read_text(encoding="utf-8")
    mirrored = re.search(r"SESSION_KEY_GRANT = '([^']+)'", ts)
    assert mirrored is not None
    assert mirrored.group(1) == g.SESSION_KEY_ENTRY


def test_a_narrowing_update_needs_nothing() -> None:
    old = pg.grant_source(_manifest(["a.example.com", "b.example.com"]))
    new = pg.grant_source(_manifest(["a.example.com"]))
    approved = _approved_grants_after_manifest_change(
        existing_approved=_declared_grant_entries(old), old_permissions=old, new_permissions=new
    )
    assert approved["linkPreviewHosts"] == ["a.example.com"]
    assert not any(_held_back_entries(approved, new).values())


def test_a_stored_set_from_before_the_families_approves_what_the_replaced_manifest_declared() -> (
    None
):
    legacy = _parse_approved_grants({"api": ["/api/x"], "events": []})
    assert "linkPreviewHosts" not in legacy
    old = pg.grant_source(_manifest(["a.example.com"]))
    new = pg.grant_source(_manifest(["a.example.com", "c.example.com"]))
    approved = _approved_grants_after_manifest_change(
        existing_approved=legacy, old_permissions=old, new_permissions=new
    )
    assert approved["linkPreviewHosts"] == ["a.example.com"]
    # And nothing is held back for a family the stored set never recorded.
    assert not _held_back_entries(legacy, new)["linkPreviewHosts"]


def test_a_damaged_set_approves_nothing() -> None:
    assert _parse_approved_grants("not a mapping")["linkPreviewHosts"] == []


def test_the_grant_row_reports_approved_and_waiting(monkeypatch: pytest.MonkeyPatch) -> None:
    def staged(name: str, family: str, read: Any) -> list[str]:
        declared = read()
        return declared[:1]

    monkeypatch.setattr("kiro_crew.apps.manager_records.staged_app_grants", staged)
    row = g.link_preview_grant_row("cards-app", _manifest(["a.example.com", "b.example.com"]))
    assert row["linkPreviewGrant"]["hosts"] == ["a.example.com"]
    assert row["linkPreviewGrant"]["stagedHosts"] == ["b.example.com"]
    assert g.link_preview_grant_row("x", {"contributes": {}}) == {}


def test_a_long_host_list_keeps_first_seen_order(monkeypatch: pytest.MonkeyPatch) -> None:
    """No host cap: de-duplication and the staged split stay exact over 20,000 hosts."""
    hosts = [f"h{i}.example.com" for i in range(20_000)]
    # Every host again, upper-cased and with a trailing dot: normalizes to a repeat.
    raw = hosts + [f"H{i}.Example.COM." for i in range(20_000)]
    assert g.normalized_hosts(raw) == hosts

    def staged(name: str, family: str, read: Any) -> list[str]:
        return read()[::2]

    monkeypatch.setattr("kiro_crew.apps.manager_records.staged_app_grants", staged)
    row = g.link_preview_grant_row("cards-app", _manifest(raw))["linkPreviewGrant"]
    assert row["hosts"] == hosts[::2]
    assert row["stagedHosts"] == hosts[1::2]


def test_an_update_over_a_long_host_list_keeps_exactly_the_still_declared_approvals() -> None:
    """No host cap: the approved set after an update stays exact over 20,000 hosts."""
    approved_hosts = [f"h{i}.example.com" for i in range(0, 20_000, 2)]
    old = pg.grant_source(_manifest(approved_hosts))
    # The update declares every third host: the even ones stay, the odd ones are new.
    new_hosts = [f"h{i}.example.com" for i in range(0, 20_000, 3)]
    new = pg.grant_source(_manifest(new_hosts))
    approved = _approved_grants_after_manifest_change(
        existing_approved=_declared_grant_entries(old), old_permissions=old, new_permissions=new
    )
    assert approved["linkPreviewHosts"] == [f"h{i}.example.com" for i in range(0, 20_000, 6)]
    held = _held_back_entries(approved, new)["linkPreviewHosts"]
    assert held == [f"h{i}.example.com" for i in range(0, 20_000, 3) if i % 2]


def test_revoking_the_grant_stops_the_frame_and_its_renewal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """With nothing approved the provider is gone: no mint, no frame, no fetch."""
    from types import SimpleNamespace

    manifest = SimpleNamespace(
        name="cards-app",
        contributes=SimpleNamespace(linkPreviews=[SimpleNamespace(entry="dist/lp.mjs")]),
        backend=SimpleNamespace(entryPoint=""),
        mcpServers={},
    )
    monkeypatch.setattr(lpf, "is_app_enabled", lambda name: True)
    monkeypatch.setattr(lpf, "get_app_manifest", lambda name: manifest)
    grant: dict[str, Any] = {"linkPreviewGrant": {"hosts": ["a.example.com"], "textPatterns": []}}
    monkeypatch.setattr(lpf, "link_preview_grant_row", lambda name, m: grant)
    assert lpf._provider_entry("cards-app") is not None
    grant["linkPreviewGrant"] = {"hosts": [], "textPatterns": []}
    assert lpf._provider_entry("cards-app") is None


def test_the_dashboard_mirrors_the_suffix_list() -> None:
    ts = (ROOT / "website/src/appFrame/hosts.ts").read_text(encoding="utf-8")
    block = ts[ts.index("export const PUBLIC_SUFFIXES") : ts.index("export const CC_SECOND_LEVELS")]
    assert set(re.findall(r"'([a-z0-9.-]+)'", block)) == set(g.PUBLIC_SUFFIXES)
    cc = ts[ts.index("export const CC_SECOND_LEVELS") : ts.index("/** Lowercase, no trailing dot")]
    assert set(re.findall(r"'([a-z]+)'", cc)) == set(g._CC_SECOND_LEVELS)
