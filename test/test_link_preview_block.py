"""A link-preview card as a block in the chat: the manifest field and the frame's show.

* ``block: true`` and ``block: "desk"`` (with ``sessionKey: true``) are declared,
  validated and serialized; any other value and one without ``sessionKey`` are
  refused. It has no grant of its own: the dashboard honours it only with the
  approved session key.
* The frame's ``show`` hands the provider ``placement: 'block'`` and the ``width``
  Crew set only when both arrive; a block show without a usable width is a
  floating show to the card.
"""

from __future__ import annotations

import json
import shutil
import subprocess

import pytest

from kiro_crew.apps import app_frame as lpf
from kiro_crew.apps.manifest_contributes import LinkPreviewConfig
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS


def _provider(**over) -> dict:
    return {
        "id": "cards",
        "entry": "dist/cards.mjs",
        "textPatterns": [{"id": "q", "pattern": "\\[Q\\d+[a-z]\\]"}],
        "sessionKey": True,
        **over,
    }


def test_the_manifest_takes_a_block_with_the_session_key_and_writes_it_back():
    ok = LinkPreviewConfig.from_dict(_provider(block=True))
    assert ok.validate() == []
    assert ok.block is True
    assert ok.to_dict()["block"] is True


def test_a_provider_that_does_not_declare_it_has_none():
    plain = LinkPreviewConfig.from_dict(_provider())
    assert plain.validate() == []
    assert plain.block is False
    assert "block" not in plain.to_dict()
    off = LinkPreviewConfig.from_dict(_provider(block=False))
    assert off.validate() == []
    assert "block" not in off.to_dict()


def test_the_manifest_refuses_a_loose_or_chatless_block():
    for value in ("yes", "Desk", 1, None):
        loose = LinkPreviewConfig.from_dict(_provider(block=value))
        assert loose.block is False
        assert any("block must be true, false or 'desk'" in e for e in loose.validate()), value
    chatless = LinkPreviewConfig.from_dict(_provider(block=True, sessionKey=False))
    assert any("block needs sessionKey" in e for e in chatless.validate())


def test_the_manifest_takes_a_block_on_desk_screens_only_and_writes_it_back():
    desk = LinkPreviewConfig.from_dict(_provider(block="desk"))
    assert desk.validate() == []
    assert desk.block == "desk"
    assert desk.to_dict()["block"] == "desk"
    chatless = LinkPreviewConfig.from_dict(_provider(block="desk", sessionKey=False))
    assert any("block needs sessionKey" in e for e in chatless.validate())


_HARNESS = r"""
const posted = [];
const listeners = {};
const parent = { postMessage: (m) => posted.push(m) };
globalThis.window = { parent, addEventListener: (t, f) => { (listeners[t] ||= []).push(f); } };
globalThis.location = { pathname: '/app-frame/a/linkPreviews/c/f/t', href: 'http://gw/app-frame/a/linkPreviews/c/f/t' };
const provider = 'export function activate(ctx) { return { show(link) { globalThis.shows.push(link); } }; }';
globalThis.shows = [];
globalThis.document = {
  activeElement: null,
  body: {},
  getElementById: () => ({ textContent: JSON.stringify({
    app: 'a', entry: 'data:text/javascript,' + encodeURIComponent(provider),
    fetchBase: '/app-frame-fetch/a/', theme: 'light',
  }) }),
};
"""

_DRIVER = r"""
const deliver = (data) => (listeners.message || []).forEach((f) => f({ source: parent, data: { 'kirocrew-app-frame': 1, ...data } }));
deliver({ type: 'init', capability: 'c' });
for (let i = 0; i < 50 && !posted.some((m) => m.type === 'ready'); i++) await new Promise((r) => setTimeout(r, 10));
const rect = { left: 0, top: 0, width: 1, height: 1 };
const base = { type: 'show', text: '[Q4a]', rect, theme: 'dark', sessionKey: 'dashboard:s', message: { ts: 't' } };
deliver({ ...base, invocation: 1, placement: 'block', width: 742 });
deliver({ ...base, invocation: 2, placement: 'block' });
deliver({ ...base, invocation: 3, placement: 'block', width: 0 });
deliver({ ...base, invocation: 4, placement: 'block', width: 'wide' });
deliver({ ...base, invocation: 5, placement: 'below', width: 742 });
console.log(JSON.stringify(shows.map((l) => ({ placement: l.placement ?? null, width: l.width ?? null }))));
"""


def test_the_show_names_the_block_and_its_width_only_together():
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed")
    out = subprocess.run(
        [node, "--input-type=module", "-e", _HARNESS + lpf._BOOTSTRAP + _DRIVER],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=FALLBACK_TIMEOUT_SECS,
        check=True,
    )
    assert json.loads(out.stdout.strip().splitlines()[-1]) == [
        {"placement": "block", "width": 742},
        {"placement": None, "width": None},
        {"placement": None, "width": None},
        {"placement": None, "width": None},
        {"placement": "below", "width": None},
    ]


_PIN_DRIVER = r"""
const deliver = (data) => (listeners.message || []).forEach((f) => f({ source: parent, data: { 'kirocrew-app-frame': 1, ...data } }));
deliver({ type: 'init', capability: 'c' });
for (let i = 0; i < 50 && !posted.some((m) => m.type === 'ready'); i++) await new Promise((r) => setTimeout(r, 10));
deliver({ type: 'show', invocation: 4, text: '[Q4a]', rect: { left: 0, top: 0, width: 1, height: 1 }, theme: 'dark' });
const card = shows[0].card;
card.pin(true);
card.pin(false);
card.pin(false, { keepOpen: true });
card.pin(true, { keepOpen: true });
card.pin(false, { keepOpen: 'true' });
card.pin(false, { keepOpen: 1 });
card.pin(false, { keepOpen: true, close: false, extra: 1 });
card.pin(false, { extra: 1 });
console.log(JSON.stringify(posted.filter((m) => m.type === 'pin').map((m) => JSON.stringify(m))));
"""


def test_the_unpin_carries_keep_open_only_as_true_and_nothing_else():
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed")
    out = subprocess.run(
        [node, "--input-type=module", "-e", _HARNESS + lpf._BOOTSTRAP + _PIN_DRIVER],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=FALLBACK_TIMEOUT_SECS,
        check=True,
    )
    pin = '{"kirocrew-app-frame":1,"type":"pin","invocation":4,"pinned":%s}'
    keep = '{"kirocrew-app-frame":1,"type":"pin","invocation":4,"pinned":false,"keepOpen":true}'
    # The one-argument calls post exactly what they always did, byte for byte.
    assert json.loads(out.stdout.strip().splitlines()[-1]) == [
        pin % "true",
        pin % "false",
        keep,
        pin % "true",
        pin % "false",
        pin % "false",
        keep,
        pin % "false",
    ]
