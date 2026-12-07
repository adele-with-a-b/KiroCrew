"""A harness gateway's update check never offers a published release.

The browser suite boots its gateway through ``harness_environment``. That gateway
imports the checkout under test without being installed from it, so its update
check reads the release feed. Whatever the public feed offers must not reach a
spec: an offer opens "Update available" over the dashboard and every click behind
it times out.
"""

from __future__ import annotations

import asyncio
import json

import aiohttp
import pytest

from kiro_crew.dashboard.handlers import updates
from kiro_crew.platform import update_capability, update_layout
from kiro_crew.testing.harness import harness_environment

#: The feed every published install reads: the default ``update_layout.cdn_bases``.
_PUBLIC_FEED = "https://updates.crew.kiro.dev"

#: The variables that decide where the check looks: the install root and the feed.
_ROUTE_KEYS = ("KIROCREW_PROJECT_DIR", update_capability.NO_CHECKOUT_ROOT_ENV, "KIROCREW_CDN_BASE")


def _manifest(channel: str, version: str) -> bytes:
    """A manifest shaped like the public feed's ``latest-cli.json``."""
    return json.dumps(
        {
            "schema": "kirocrew-cli-artifact-manifest-v1",
            "channel": channel,
            "version": version,
            "pub_date": "2026-12-07T07:14:03Z",
            "python_requires": ">=3.10",
            "algorithm": "RSASSA_PKCS1_V1_5_SHA_256",
            "key_id": "sha256:d3a83f0c",
            "sha256": "ea681adb",
            "signature": "V9MGrlYt",
            "wheel_url": f"https://download.crew.kiro.dev/cli/{channel}/{version}/x.whl",
        }
    ).encode()


@pytest.mark.parametrize(
    ("channel", "running", "published"),
    [
        pytest.param("stable", "0.14.2", "0.14.3", id="full-release"),
        pytest.param("insider", "0.15.0rc5", "0.15.0rc6", id="prerelease"),
    ],
)
def test_a_release_on_the_public_feed_does_not_reach_a_harness_gateway(
    tmp_path, monkeypatch, channel: str, running: str, published: str
) -> None:
    env = harness_environment(tmp_path, tmp_path / "src")
    for key in _ROUTE_KEYS:
        if key in env:
            monkeypatch.setenv(key, env[key])
        else:
            monkeypatch.delenv(key, raising=False)
    (tmp_path / "channel").write_text(f"{channel}\n")
    monkeypatch.setattr(update_layout, "data_home", lambda: tmp_path)
    # A checkout carries no packaging stamp and reports ``source``.
    monkeypatch.setattr(update_capability, "distribution", lambda: "source")
    monkeypatch.setattr(updates, "_local_version", running)
    monkeypatch.setattr(updates, "_last_update_check", 0.0)

    asked: list[str] = []

    async def _feed(url: str) -> tuple[int, bytes]:
        # The public feed offers a newer build, as it does once a release is out.
        asked.append(url)
        if url == f"{_PUBLIC_FEED}/feed/{channel}/latest-cli.json":
            return 200, _manifest(channel, published)
        if url.startswith(f"{_PUBLIC_FEED}/"):
            return 404, b""
        raise aiohttp.ClientConnectionError(f"nothing serves {url}")

    monkeypatch.setattr(updates, "_fetch_feed_bytes", _feed)
    original = dict(updates._update_info)
    try:
        asyncio.run(updates._run_update_check())
        # What the page reads: the status frame's offer.
        assert updates.status_update_fields()["update_available"] is not True
        assert updates.get_update_info()["latest_version"] != published
        assert asked, "the check made no feed request"
        assert not [url for url in asked if url.startswith(_PUBLIC_FEED)]
    finally:
        updates._update_info.clear()
        updates._update_info.update(original)
