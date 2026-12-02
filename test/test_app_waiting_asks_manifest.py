"""The manifest ``contributes.waitingAsks`` block: what an app may declare."""

from __future__ import annotations

import pytest

from kiro_crew.apps.manifest import AppManifest

#: The block as docs/app-kit/manifest-reference.md shows it.
DOCUMENTED = {
    "path": "~/.example-app/store.db",
    "format": "sqlite",
    "schema": 1,
    "chats": "door_chats_v1",
    "waiting": "door_waiting_v1",
    "quietRoute": "/quiet",
}


def _manifest(block: object, *, backend: bool = True) -> AppManifest:
    data = {
        "name": "asks-fixture",
        "version": "1.0.0",
        "displayName": "Fixture",
        "description": "d",
        "contributes": {"waitingAsks": block},
    }
    if backend:
        data["backend"] = {"entryPoint": "backend/server.py", "healthCheck": "/health"}
    return AppManifest.from_dict(data)


def _errors(manifest: AppManifest) -> list[str]:
    return [error for error in manifest.validate() if "waitingAsks" in error]


def test_the_documented_block_is_accepted_and_round_trips() -> None:
    manifest = _manifest(DOCUMENTED)
    assert _errors(manifest) == []
    decl = manifest.contributes.waitingAsks.usable()
    assert decl is not None
    assert (decl.path, decl.chats, decl.waiting) == (
        "~/.example-app/store.db",
        "door_chats_v1",
        "door_waiting_v1",
    )
    assert decl.quiet_route == "quiet"
    serialized = manifest.to_dict()["contributes"]["waitingAsks"]
    assert serialized == DOCUMENTED
    again = AppManifest.from_dict(manifest.to_dict())
    assert again.contributes.waitingAsks.usable() == decl


def test_an_app_without_the_block_declares_no_store() -> None:
    manifest = AppManifest.from_dict(
        {"name": "plain", "version": "1.0.0", "displayName": "P", "description": "d"}
    )
    assert manifest.contributes.waitingAsks.usable() is None
    assert _errors(manifest) == []
    assert "waitingAsks" not in manifest.to_dict().get("contributes", {})


@pytest.mark.parametrize(
    "change, needle",
    [
        ({"extra": 1}, "unknown keys: extra"),
        ({"path": "store.db"}, "must start with ~/ or /"),
        ({"path": "~/a/../b.db"}, "'..' part"),
        ({"path": "~/a.db?mode=rw"}, "none of ? # %"),
        ({"path": "~/a.db#frag"}, "none of ? # %"),
        ({"path": "~/a%2e.db"}, "none of ? # %"),
        ({"path": "~/a\x00.db"}, "none of ? # %"),
        ({"path": "~user/a.db"}, "must start with ~/ or /"),
        ({"chats": "door_chats_v1\n"}, ".chats must match"),
        ({"quietRoute": "/quiet\n"}, ".quietRoute must be a plain path"),
        ({"quietRoute": "/api/quiet"}, ".quietRoute is the part after /api/"),
        ({"quietRoute": "api"}, ".quietRoute is the part after /api/"),
        ({"path": "~/" + "a" * 600}, "1 to 512 characters"),
        ({"format": "json"}, ".format must be one of"),
        ({"schema": True}, ".schema must be a whole number"),
        ({"schema": 0}, ".schema must be a whole number"),
        ({"chats": 'v"; drop'}, ".chats must match"),
        ({"waiting": "Door_Waiting"}, ".waiting must match"),
        ({"waiting": "door_chats_v1"}, "must name two views"),
        ({"quietRoute": "https://example.com/quiet"}, ".quietRoute must be a plain path"),
        ({"quietRoute": "//host/quiet"}, ".quietRoute must be a plain path"),
    ],
)
def test_a_bad_block_refuses_the_install(change: dict, needle: str) -> None:
    manifest = _manifest({**DOCUMENTED, **change})
    errors = _errors(manifest)
    assert any(needle in error for error in errors), errors
    assert manifest.contributes.waitingAsks.usable() is None
    assert "waitingAsks" not in manifest.to_dict().get("contributes", {})


def test_a_block_that_is_not_an_object_or_misses_a_key_refuses_the_install() -> None:
    assert any("must be an object" in error for error in _errors(_manifest(["nope"])))
    missing = {key: value for key, value in DOCUMENTED.items() if key != "quietRoute"}
    assert any("needs: quietRoute" in error for error in _errors(_manifest(missing)))


def test_it_needs_a_process_backend() -> None:
    errors = _errors(_manifest(DOCUMENTED, backend=False))
    assert any("process backend" in error for error in errors), errors
