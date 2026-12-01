"""The effort notice says only what is true of its session, and goes once it is not.

A session that started without the reasoning effort set for it records one notice
(``AcpProvider.effort_unapplied_notice``), which the chat shows as a row on the
session's first turn. Crew wrote no level, so the session runs at the harness's own
level, which the harness's own settings can choose. Each text offers only the ways
out that work for its case: a new conversation only for a resumed session that
offers no effort option, since a new conversation's fresh session starts on a picker
entry that offers it. A level that lands, or a clear to the default, before the
first turn takes the notice away.

The provider's own start (``_apply_initial_effort``) and live paths run over a client
holding one ``configOptions`` array, with the adapter's answer to a write stubbed at
``set_config_option``, as ``test_acp_copilot_model_effort.py`` does.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from chat_test_helpers import _make_state

from kiro_crew import model_registry
from kiro_crew.acp.transport_errors import AcpError
from kiro_crew.acp.types import effort_config_option_id
from kiro_crew.agent_sdk.backends import (
    ACP_BACKEND_CLAUDE,
    ACP_BACKEND_CODEX,
    ACP_BACKEND_COPILOT,
    ACP_BACKEND_STRANDS,
)
from kiro_crew.dashboard import chat_runner
from kiro_crew.dashboard.slot_persistence import metadata_codec as codec
from kiro_crew.effort import EFFORT_LEVELS, model_supports_effort
from kiro_crew.providers import acp_model_effort
from kiro_crew.providers.acp import AcpProvider

_LEVEL = "high"

#: Each text word for word, as the chat shows it for ``_LEVEL``.
_NOT_OFFERED = (
    "ℹ Crew could not apply reasoning effort high: this session does not offer that "
    "setting for its model. The session runs at the harness's own level. To use "
    "high, pick a model for this chat."
)
_NOT_OFFERED_RESUMED = (
    "ℹ Crew could not apply reasoning effort high: this session does not offer that "
    "setting for its model. The session runs at the harness's own level. To use "
    "high, pick a model for this chat, or start a new conversation."
)
_REFUSED = (
    "ℹ Crew could not apply reasoning effort high: the session did not accept it. "
    "The session runs at the harness's own level. To use high, pick a model for "
    "this chat."
)

_COPILOT_CAPTURE = (
    Path(__file__).parent / "fixtures" / "acp_frames" / "copilot" / "model-effort.jsonl"
)


def _effort_model() -> str:
    """A model the registry lists for the claude harness that takes a level."""
    for model in model_registry.available_models("claude_code"):
        if "[" not in model and model_supports_effort(model):
            return model
    raise AssertionError("the registry lists no plain, effort-capable claude model")


def _select(option_id: str, current: str, values: list[str]) -> dict:
    return {
        "id": option_id,
        "type": "select",
        "currentValue": current,
        "options": [{"value": value, "name": value} for value in values],
    }


def _session(
    backend: str, *, model: str, options: list[dict], write: AsyncMock, resumed: bool = False
) -> AcpProvider:
    """A provider on *backend* with *model*'s level set and its session up, not started."""
    provider = AcpProvider(acp_backend=backend, model=model, effort_per_model={model: _LEVEL})
    client = provider._client
    client._model = model
    client._session_id = "one"
    client._resumed = resumed
    client._acp_config_options = options
    client.set_config_option = write
    return provider


def _claude(
    *, offers_effort: bool = True, write: AsyncMock | None = None, resumed: bool = False
) -> AcpProvider:
    model = _effort_model()
    options = [_select("model", model, [model])]
    if offers_effort:
        effort = effort_config_option_id(ACP_BACKEND_CLAUDE)
        options.append(_select(effort, "default", ["default", *EFFORT_LEVELS]))
    return _session(
        ACP_BACKEND_CLAUDE,
        model=model,
        options=options,
        write=write or AsyncMock(),
        resumed=resumed,
    )


def _failed() -> AcpError:
    """A write the adapter fails without naming the value."""
    return AcpError("Internal error", code=-32603)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("resumed", "expected"),
    [(True, _NOT_OFFERED_RESUMED), (False, _NOT_OFFERED)],
    ids=["resumed", "fresh"],
)
async def test_only_a_resumed_session_with_no_effort_option_is_told_of_a_new_conversation(
    resumed, expected
):
    provider = _claude(offers_effort=False, resumed=resumed)

    await provider._apply_initial_effort()

    assert provider._client.set_config_option.await_count == 0
    assert provider.effort_unapplied_notice == expected


@pytest.mark.asyncio
async def test_an_adapter_with_no_effort_option_is_not_told_of_a_new_conversation():
    unknown = AcpError("Unknown config option: effort", code=-32603)
    provider = _claude(write=AsyncMock(side_effect=unknown), resumed=True)

    await provider._apply_initial_effort()

    assert provider.effort_unapplied_notice == _NOT_OFFERED


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "refusal",
    [_failed(), AcpError("Invalid value for config option effort: refused")],
    ids=["failed", "every-rung-refused"],
)
async def test_a_refused_push_says_the_session_did_not_accept_it(refusal):
    provider = _claude(write=AsyncMock(side_effect=refusal), resumed=True)

    await provider._apply_initial_effort()

    effort = effort_config_option_id(ACP_BACKEND_CLAUDE)
    assert provider._client.set_config_option.await_args_list[0].args == (effort, _LEVEL)
    assert provider.effort_unapplied_notice == _REFUSED


@pytest.mark.asyncio
async def test_a_model_without_the_setting_is_said_not_to_offer_it():
    # Copilot's starting model refuses any level by raising, on the captured session.
    lines = _COPILOT_CAPTURE.read_text(encoding="utf-8").splitlines()
    frames = [json.loads(line) for line in lines[1:] if line.strip()]
    options = copy.deepcopy(next(f for f in frames if f.get("id") == 2)["result"]["configOptions"])
    error = next(f for f in frames if f.get("id") == 4)["error"]
    model = next(o for o in options if o.get("id") == "model")["currentValue"]
    refusal = AcpError(error["message"], code=error["code"])
    provider = _session(
        ACP_BACKEND_COPILOT, model=model, options=options, write=AsyncMock(side_effect=refusal)
    )

    await provider._apply_initial_effort()

    assert provider._client.set_config_option.await_count == 1
    assert provider.effort_unapplied_notice == _NOT_OFFERED


@pytest.mark.asyncio
async def test_a_clear_to_the_default_before_the_first_turn_takes_the_notice_away(monkeypatch):
    rows: list[str] = []
    monkeypatch.setattr(chat_runner, "append_and_surface", lambda *args, **kw: rows.append(args[3]))
    provider = _claude(write=AsyncMock(side_effect=[_failed(), None]))
    await provider._apply_initial_effort()
    assert provider.effort_unapplied_notice == _REFUSED

    assert await provider.clear_effort(every_model=True) is True

    effort = effort_config_option_id(ACP_BACKEND_CLAUDE)
    assert provider._client.set_config_option.await_args.args == (effort, "default")
    assert provider.effort_unapplied_notice == ""
    chat_runner._notice_steer_upgrade(object(), SimpleNamespace(_session_notice_marks=[]), provider)
    assert rows == []


@pytest.mark.asyncio
@pytest.mark.parametrize("whole", [True, False], ids=["pair-recorded", "bare-recorded"])
async def test_a_pair_pick_recorded_whole_takes_the_notice_away(monkeypatch, whole):
    model = _effort_model()
    effort = effort_config_option_id(ACP_BACKEND_CODEX)
    options = [_select("model", model, [model]), _select(effort, "medium", list(EFFORT_LEVELS))]
    # Every write of the level alone fails, so only the pair can land one.
    provider = _session(
        ACP_BACKEND_CODEX, model=model, options=options, write=AsyncMock(side_effect=_failed())
    )
    await provider._apply_initial_effort()
    assert provider.effort_unapplied_notice == _REFUSED
    client = provider._client
    pair = f"{model}[{_LEVEL}]"

    async def _switch(pick: str) -> None:
        # The client records the pair when both halves landed, the bare model when
        # only the model did.
        client._model = pick if whole else model

    monkeypatch.setattr(client, "set_model", _switch)
    await provider.set_model(pair)

    assert provider.effort_unapplied_notice == ("" if whole else _REFUSED)


@pytest.mark.asyncio
@pytest.mark.parametrize("lands", [False, True], ids=["slot-level-fails", "slot-level-lands"])
async def test_a_pair_pick_of_another_level_keeps_the_notice_until_the_slots_level_lands(
    monkeypatch, lands
):
    model = _effort_model()
    effort = effort_config_option_id(ACP_BACKEND_CODEX)
    options = [_select("model", model, [model]), _select(effort, "medium", list(EFFORT_LEVELS))]
    # The start's write fails; the slot's level pushed after the switch fails or lands.
    write = AsyncMock(side_effect=[_failed(), None if lands else _failed()])
    provider = _session(ACP_BACKEND_CODEX, model=model, options=options, write=write)
    await provider._apply_initial_effort()
    assert provider.effort_unapplied_notice == _REFUSED
    client = provider._client

    async def _switch(pick: str) -> None:
        client._model = pick  # recorded whole: the model and the pair's own level landed

    monkeypatch.setattr(client, "set_model", _switch)
    await provider.set_model(f"{model}[low]")

    # The slot's level wins over the pair's, so it is the one pushed after the switch.
    assert [call.args for call in write.await_args_list[1:]] == [(effort, _LEVEL)]
    assert provider.effort_unapplied_notice == ("" if lands else _REFUSED)


@pytest.mark.asyncio
async def test_a_conversation_resumed_without_the_option_shows_no_second_row(monkeypatch):
    rows: list[str] = []
    monkeypatch.setattr(chat_runner, "append_and_surface", lambda *args, **kw: rows.append(args[3]))
    slot = SimpleNamespace(_session_notice_marks=[])
    provider = _claude(offers_effort=False)
    notices = []
    for resumed in (False, True):
        # The conversation's fresh start, then the same conversation resumed by a restart.
        provider._client._resumed = resumed
        await provider._apply_initial_effort()
        notices.append(provider.effort_unapplied_notice)
        chat_runner._notice_steer_upgrade(object(), slot, provider)

    assert notices == [_NOT_OFFERED, _NOT_OFFERED_RESUMED]
    assert rows == [_NOT_OFFERED]


@pytest.mark.asyncio
async def test_a_switch_on_a_launch_time_harness_becomes_the_configured_pin(monkeypatch):
    launches: list[tuple[str, str | None]] = []

    async def _relaunch(client, model_id: str, *, effort: str | None = None) -> None:
        launches.append((model_id, effort))

    monkeypatch.setattr(acp_model_effort, "switch_launch_model", _relaunch)
    provider = AcpProvider(
        acp_backend=ACP_BACKEND_STRANDS, model="model-a", effort_per_model={"model-a": _LEVEL}
    )

    await provider.set_model("model-b")

    # One relaunch carries the level of the model left, and the pick is the pin.
    assert launches == [("model-b", _LEVEL)]
    assert provider._configured_model == "model-b"


def test_a_shown_notice_stays_shown_across_a_restart(tmp_path, monkeypatch):
    rows: list[str] = []
    monkeypatch.setattr(chat_runner, "append_and_surface", lambda *args, **kw: rows.append(args[3]))
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    state = _make_state(tmp_path)
    before = state.get_or_create_slot("before")
    session = SimpleNamespace(effort_unapplied_notice=_NOT_OFFERED_RESUMED, session_id="one")
    chat_runner._notice_steer_upgrade(state, before, session)

    # The metadata line a save writes, read back by a restore after a restart.
    folds = codec.SaveFolds(memory_mode=before.memory_mode)
    meta = json.loads(json.dumps(codec.encode(before, folds=folds)))
    restore = codec.Restore(name="after", member=None)
    after = state.get_or_create_slot("after", **codec.slot_args(meta, restore))
    codec.apply(state, after, meta, restore)
    chat_runner._notice_steer_upgrade(state, after, session)
    other = SimpleNamespace(effort_unapplied_notice=_NOT_OFFERED_RESUMED, session_id="two")
    chat_runner._notice_steer_upgrade(state, after, other)

    assert after._session_notice_marks[:1] == before._session_notice_marks
    # Shown once before the restart, not again after it, and once for a new conversation.
    assert rows == [_NOT_OFFERED_RESUMED, _NOT_OFFERED_RESUMED]
