"""An app names the App Kit level it needs with ``minAppSdkLevel``.

The version string can stay the same across several seam levels, so
``minKiroCrewVersion`` cannot refuse an app on a Crew that lacks a later seam. The
level floor is compared where the version floor is (``apps.version``), by every
door that asks it: the dashboard's install preflight, ``install_app`` and
``update_app``. A malformed value is a bad manifest. An app without the field gets
today's answer.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
from aiohttp.test_utils import TestClient, TestServer
from apps_routes_coverage_helpers import APP, _make_app, _make_app_source, _setup_env

from kiro_crew.apps.app_sdk_level import APP_SDK_LEVEL
from kiro_crew.apps.manager import (
    APP_MANIFEST_FILENAME,
    _read_installed,
    _validate_source_path,
    install_app,
    update_app,
)
from kiro_crew.apps.manifest import AppManifest
from kiro_crew.apps.startup_modules import eligibility_refusal
from kiro_crew.apps.version import MIN_VERSION_REFUSAL_CODE, check_min_version

_TS = Path(__file__).resolve().parents[1] / "website" / "src" / "app-sdk" / "sdkLevel.ts"
_EXPORT_RE = re.compile(r"^export const APP_SDK_LEVEL = (\d+)\s*$", re.MULTILINE)
_BAD = "minAppSdkLevel must be an integer of at least 1"


def _manifest(**extra: object) -> dict[str, object]:
    return {
        "name": APP,
        "version": "1.0.0",
        "displayName": "Floor App",
        "description": "An app that names its App Kit level",
        **extra,
    }


def _says_both_levels(error: str, need: int) -> None:
    assert f"App Kit level >= {need}" in error, error
    assert f"this Kiro Crew has level {APP_SDK_LEVEL}" in error, error


class TestAFloorAboveThisCrew:
    def test_install_app_refuses_it_with_both_levels(self, tmp_path, monkeypatch) -> None:
        home = _setup_env(tmp_path, monkeypatch)
        result = install_app(_make_app_source(tmp_path, minAppSdkLevel=APP_SDK_LEVEL + 1))
        assert not result.ok
        _says_both_levels(result.error, APP_SDK_LEVEL + 1)
        assert not (home / "apps" / APP).exists()

    @pytest.mark.asyncio
    async def test_the_install_route_refuses_it_before_copying(self, tmp_path, monkeypatch) -> None:
        home = _setup_env(tmp_path, monkeypatch)
        src = _make_app_source(tmp_path, minAppSdkLevel=APP_SDK_LEVEL + 1)
        async with TestClient(TestServer(_make_app(dashboard_user="owner"))) as client:
            resp = await client.post("/api/apps/install", json={"source": str(src)})
            assert resp.status == 400
            body = await resp.json()
        assert body["code"] == MIN_VERSION_REFUSAL_CODE
        _says_both_levels(body["error"], APP_SDK_LEVEL + 1)
        assert "restart its gateway" in body["error"]
        assert not (home / "apps" / APP).exists()

    def test_an_update_that_only_needs_a_higher_level_keeps_the_version_code(
        self, tmp_path, monkeypatch
    ) -> None:
        """Only an update of Crew clears it, so it is not coded as the maker's error."""
        _setup_env(tmp_path, monkeypatch)
        assert install_app(_make_app_source(tmp_path / "v1")).ok
        src = _make_app_source(tmp_path / "v2", version="1.1.0", minAppSdkLevel=APP_SDK_LEVEL + 1)
        result = update_app(src)
        assert not result.ok
        assert result.error_code == MIN_VERSION_REFUSAL_CODE
        _says_both_levels(result.error, APP_SDK_LEVEL + 1)
        assert _read_installed(APP).version == "1.0.0"

    def test_the_level_compared_is_the_one_the_mirror_test_pins(self, tmp_path) -> None:
        mirrored = _EXPORT_RE.findall(_TS.read_text(encoding="utf-8"))
        assert mirrored == [str(APP_SDK_LEVEL)]
        level = int(mirrored[0])
        assert _validate_source_path(_make_app_source(tmp_path / "at", minAppSdkLevel=level)) == []
        errors = _validate_source_path(
            _make_app_source(tmp_path / "above", minAppSdkLevel=level + 1)
        )
        assert len(errors) == 1, errors
        assert f"this Kiro Crew has level {level}" in errors[0]

    def test_with_a_version_floor_above_too_one_refusal_names_both(self) -> None:
        """A person updating for the version is not refused again for the level."""
        error = check_min_version("999.0.0", min_sdk_level=APP_SDK_LEVEL + 1)
        assert error is not None
        assert "App requires Kiro Crew >= 999.0.0" in error, error
        _says_both_levels(error, APP_SDK_LEVEL + 1)
        assert error.count("Update Kiro Crew, then restart its gateway.") == 1, error


class TestAFloorThisCrewMeets:
    @pytest.mark.parametrize("level", [1, APP_SDK_LEVEL])
    def test_it_installs(self, tmp_path, monkeypatch, level: int) -> None:
        _setup_env(tmp_path, monkeypatch)
        result = install_app(_make_app_source(tmp_path, minAppSdkLevel=level))
        assert result.ok, result.error

    def test_the_parsed_manifest_keeps_it(self) -> None:
        manifest = AppManifest.from_dict(_manifest(minAppSdkLevel=APP_SDK_LEVEL))
        assert manifest.minAppSdkLevel == APP_SDK_LEVEL
        assert manifest.to_dict()["minAppSdkLevel"] == APP_SDK_LEVEL
        assert "minAppSdkLevel" not in manifest.extra


class TestAMalformedFloor:
    @pytest.mark.parametrize("raw", ["42", 0, -1, 1.5, True, None, [APP_SDK_LEVEL]])
    def test_it_is_a_bad_manifest(self, raw: object) -> None:
        errors = AppManifest.from_dict(_manifest(minAppSdkLevel=raw)).validate()
        assert _BAD in errors, errors

    def test_install_refuses_it_and_does_not_read_it_as_a_floor(self, tmp_path) -> None:
        errors = _validate_source_path(_make_app_source(tmp_path, minAppSdkLevel="999"))
        assert errors == [_BAD]

    def test_an_update_with_it_is_the_makers_error(self, tmp_path, monkeypatch) -> None:
        _setup_env(tmp_path, monkeypatch)
        assert install_app(_make_app_source(tmp_path / "v1")).ok
        result = update_app(_make_app_source(tmp_path / "v2", version="1.1.0", minAppSdkLevel="42"))
        assert not result.ok
        assert result.error_code == "app_update_invalid"
        assert _BAD in result.error
        assert _read_installed(APP).version == "1.0.0"

    @pytest.mark.parametrize("raw", ["999", 10**6 + 0.5, True, None])
    def test_the_floor_check_never_reads_it_as_a_level(self, raw: object) -> None:
        assert check_min_version("", min_sdk_level=raw) is None


class TestNoFloor:
    def test_a_manifest_without_the_field_reads_as_before(self, tmp_path) -> None:
        manifest = AppManifest.from_dict(_manifest())
        assert manifest.validate() == []
        assert "minAppSdkLevel" not in manifest.to_dict()
        assert _validate_source_path(_make_app_source(tmp_path)) == []

    def test_the_signed_bytes_do_not_carry_it(self) -> None:
        plain = AppManifest.from_dict(_manifest())
        floored = AppManifest.from_dict(_manifest(minAppSdkLevel=APP_SDK_LEVEL))
        assert floored.signing_payload() == plain.signing_payload()

    def test_a_startup_app_that_names_its_floor_stays_browser_only(self, tmp_path) -> None:
        src = _make_app_source(tmp_path, minAppSdkLevel=APP_SDK_LEVEL)
        raw = json.loads((src / APP_MANIFEST_FILENAME).read_text(encoding="utf-8"))
        assert eligibility_refusal(raw, "gateway") is None
