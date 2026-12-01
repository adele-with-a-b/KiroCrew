"""A session's reasoning effort holds when the session is resumed, and the chat says so when it cannot.

claude-agent-acp names a resumed session's model from its transcript. Behind a model
server that answers with the model's name alone (Bedrock, a gateway), no picker entry
resolves to that name, so the adapter lists the name as an entry of its own with none
of a picker entry's options: the session offers no ``effort`` select and refuses a
write of one as an unknown option. Sent the pin as configured, the adapter resolves it
onto a picker entry and the select is back.

``_ResumedAdapter`` answers ``session/set_config_option`` that way. The client's and
the provider's own start steps run against it: the load's capture, the start-up model
application with its fold onto the advertised list, and the provider's level push.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from kiro_crew import model_registry
from kiro_crew.acp.client import DEFAULT_MODEL
from kiro_crew.acp.transport_errors import AcpError
from kiro_crew.agent_sdk.backends import ACP_BACKEND_CLAUDE
from kiro_crew.dashboard import chat_runner
from kiro_crew.effort import EFFORT_LEVELS, model_supports_effort
from kiro_crew.providers.acp import AcpProvider
from kiro_crew.providers.acp_model_effort import _EFFORT_NOT_OFFERED_NOTICE

_NAMESPACE = "claude_code"
_LEVEL = "high"


def _pin_and_transcript_name() -> tuple[str, str]:
    """A provider id the registry lists for the claude harness, and the name a
    transcript holds for that model: the id without its prefix and window marker."""
    for pin in model_registry.available_models(_NAMESPACE):
        name = model_registry.strip_provider_id_prefix(pin).replace("[1m]", "")
        if name != pin and model_supports_effort(name) and model_supports_effort(pin):
            return pin, name
    raise AssertionError("the registry lists no prefixed, effort-capable claude model")


class _ResumedAdapter:
    """The adapter's side of a resumed session whose transcript names *name*."""

    def __init__(self, pin: str, name: str) -> None:
        self.pin = pin
        self.name = name
        self.current = name
        self.effort = ""
        self.writes: list[tuple[str, str]] = []
        self._refusal: AcpError | None = None

    def config_options(self) -> list[dict]:
        on_transcript_entry = self.current == self.name
        models = ["default", self.name] if on_transcript_entry else ["default"]
        options = [
            {
                "id": "model",
                "type": "select",
                "currentValue": self.current,
                "options": [{"value": value, "name": value} for value in models],
            }
        ]
        if not on_transcript_entry:
            options.append(
                {
                    "id": "effort",
                    "type": "select",
                    "currentValue": self.effort or "default",
                    "options": [{"value": value, "name": value} for value in EFFORT_LEVELS],
                }
            )
        return options

    async def send_request(self, method: str, params: dict | None = None) -> int:
        assert method == "session/set_config_option"
        config_id, value = (params or {})["configId"], (params or {})["value"]
        self.writes.append((config_id, value))
        self._refusal = None
        if config_id == "model":
            if value == self.pin:
                # Resolved onto a picker entry: the transcript's entry is dropped.
                self.current = "default"
            elif value != self.current:
                self._refusal = AcpError(f"Invalid value for config option model: {value}")
        elif self.current == self.name:
            self._refusal = AcpError(f"Unknown config option: {config_id}")
        else:
            self.effort = value
        return len(self.writes)

    async def wait_for_response(self, req_id: int, timeout: float | None = None) -> dict:
        if self._refusal is not None:
            raise self._refusal
        return {"configOptions": self.config_options()}


def _resumed_session(monkeypatch, *, pinned: bool) -> tuple[AcpProvider, _ResumedAdapter]:
    """A provider whose claude client has just loaded a session, level set, not started."""
    pin, name = _pin_and_transcript_name()
    monkeypatch.setattr(model_registry, "_ADVERTISED_MODELS", {})
    if pinned:
        provider = AcpProvider(
            acp_backend=ACP_BACKEND_CLAUDE, model=pin, effort_per_model={pin: _LEVEL}
        )
    else:
        provider = AcpProvider(acp_backend=ACP_BACKEND_CLAUDE, unbound_effort=_LEVEL)
    adapter = _ResumedAdapter(pin, name)
    client = provider._client
    client._session_id = "resumed"
    client._resumed = True
    client._send_request = adapter.send_request
    client._wait_for_response = adapter.wait_for_response
    loaded = {"sessionId": "resumed", "configOptions": adapter.config_options()}
    client._capture_available_models(loaded)
    client._store_session_config(loaded)
    return provider, adapter


async def _start_after_load(provider: AcpProvider) -> None:
    """What ``acp_lifecycle.start`` runs on the claude arm once the session is loaded."""
    client = provider._client
    await client._apply_startup_model()
    running = client._model
    if running != DEFAULT_MODEL and provider._configured_model in provider._effort_per_model:
        level = provider._effort_per_model.pop(provider._configured_model)
        provider._effort_per_model.setdefault(running, level)
    await provider._bind_unbound_effort()
    await provider._apply_initial_effort()


@pytest.mark.asyncio
async def test_a_resumed_session_runs_at_the_level_set_for_it(monkeypatch):
    provider, adapter = _resumed_session(monkeypatch, pinned=True)
    # The breaking property: the loaded list folds the pin onto the transcript's entry.
    assert model_registry.resolve_wire_model_id(adapter.pin, _NAMESPACE) == adapter.name

    await _start_after_load(provider)

    assert adapter.effort == _LEVEL
    assert adapter.writes[-1] == ("effort", _LEVEL)
    # The session is back on the pin as configured, and the level is keyed by it.
    assert provider._client._model == adapter.pin
    assert provider._resolve_effort() == _LEVEL
    assert provider.effort_unapplied_notice == ""


@pytest.mark.asyncio
async def test_a_session_that_cannot_take_the_level_says_so(monkeypatch, caplog):
    # No pin: the session inherits the transcript's entry and nothing can be re-sent.
    provider, adapter = _resumed_session(monkeypatch, pinned=False)
    provider._client._resolved_model_id = adapter.name

    with caplog.at_level("INFO", logger="kiro_crew.providers.acp"):
        await _start_after_load(provider)

    assert adapter.effort == ""
    assert [write for write in adapter.writes if write[0] == "effort"] == []
    notice = provider.effort_unapplied_notice
    assert _LEVEL in notice and "could not apply" in notice
    assert "pick a model for this chat" in notice and "start a new conversation" in notice
    assert "gateway log" not in notice
    messages = [r.getMessage() for r in caplog.records if r.name == "kiro_crew.providers.acp"]
    assert any("initial effort not applied" in m for m in messages), messages
    assert not any("initial effort applied" in m for m in messages), messages


@pytest.mark.asyncio
async def test_a_refused_pin_leaves_the_session_where_it_ran(monkeypatch):
    provider, adapter = _resumed_session(monkeypatch, pinned=True)
    # An adapter that takes only the spelling the session already runs.
    adapter.pin = ""

    await _start_after_load(provider)

    assert provider._client._model == adapter.name
    assert adapter.current == adapter.name
    assert _LEVEL in provider.effort_unapplied_notice


def test_the_notice_is_a_row_on_the_sessions_first_turn(monkeypatch):
    rows = []
    monkeypatch.setattr(chat_runner, "append_and_surface", lambda *args, **kw: rows.append(args))
    notice = _EFFORT_NOT_OFFERED_NOTICE.format(level=_LEVEL)

    chat_runner._notice_steer_upgrade(
        object(), object(), SimpleNamespace(effort_unapplied_notice=notice)
    )
    chat_runner._notice_steer_upgrade(object(), object(), SimpleNamespace())

    assert [(row[2], row[3]) for row in rows] == [("notice", notice)]


@pytest.mark.asyncio
async def test_a_resumed_chat_shows_the_notice_once(monkeypatch):
    rows: list[str] = []
    monkeypatch.setattr(chat_runner, "append_and_surface", lambda *args, **kw: rows.append(args[3]))
    slot = SimpleNamespace(_session_notice_marks=[])
    notices = []
    # Each session start of a resumed chat with a level and no pin is refused alike.
    for _ in range(3):
        provider, adapter = _resumed_session(monkeypatch, pinned=False)
        provider._client._resolved_model_id = adapter.name
        await _start_after_load(provider)
        notices.append(provider.effort_unapplied_notice)
        chat_runner._notice_steer_upgrade(object(), slot, provider)

    assert notices[0] and len(set(notices)) == 1
    assert rows == notices[:1]
    assert len(slot._session_notice_marks) == 1


def test_another_level_gets_its_own_notice(monkeypatch):
    rows: list[str] = []
    monkeypatch.setattr(chat_runner, "append_and_surface", lambda *args, **kw: rows.append(args[3]))
    slot = SimpleNamespace(_session_notice_marks=[])
    for level in ("high", "high", "low"):
        notice = _EFFORT_NOT_OFFERED_NOTICE.format(level=level)
        chat_runner._notice_steer_upgrade(
            object(), slot, SimpleNamespace(effort_unapplied_notice=notice, session_id="one")
        )

    assert rows == [_EFFORT_NOT_OFFERED_NOTICE.format(level=level) for level in ("high", "low")]


@pytest.mark.asyncio
async def test_each_conversation_of_a_chat_shows_the_notice(monkeypatch):
    rows: list[str] = []
    monkeypatch.setattr(chat_runner, "append_and_surface", lambda *args, **kw: rows.append(args[3]))
    slot = SimpleNamespace(_session_notice_marks=[])
    # The resumed conversation, the new one the notice advised, then that one
    # resumed again: each start loses the level alike and gets the same text.
    for conversation in ("first", "second", "second"):
        provider, adapter = _resumed_session(monkeypatch, pinned=False)
        provider._client._session_id = conversation
        provider._client._resolved_model_id = adapter.name
        await _start_after_load(provider)
        chat_runner._notice_steer_upgrade(object(), slot, provider)
    notice = provider.effort_unapplied_notice

    assert notice and rows == [notice, notice]

    # A start that names no conversation cannot be told apart, so it is never hidden.
    for _ in range(2):
        chat_runner._notice_steer_upgrade(
            object(), slot, SimpleNamespace(effort_unapplied_notice=notice, session_id="")
        )

    assert rows == [notice] * 4


def _onto_a_picker_entry(provider: AcpProvider, adapter: _ResumedAdapter) -> None:
    """The adapter moves the session onto a picker entry, whose effort select is back."""
    adapter.current = "default"
    provider._client._store_session_config({"configOptions": adapter.config_options()})


@pytest.mark.asyncio
@pytest.mark.parametrize("live_write", ["change_effort", "set_model"])
async def test_a_level_written_live_before_the_first_turn_clears_the_notice(
    monkeypatch, live_write
):
    provider, adapter = _resumed_session(monkeypatch, pinned=False)
    provider._client._resolved_model_id = adapter.name
    await _start_after_load(provider)
    assert _LEVEL in provider.effort_unapplied_notice
    client = provider._client

    if live_write == "change_effort":
        _onto_a_picker_entry(provider, adapter)
        assert await provider.change_effort(_LEVEL)
    else:

        async def _switch(model: str) -> None:
            _onto_a_picker_entry(provider, adapter)
            client._model = model

        monkeypatch.setattr(client, "set_model", _switch)
        # No level stored for the target: the level of the model left is carried.
        await provider.set_model(adapter.pin)

    assert adapter.effort == _LEVEL
    assert provider.effort_unapplied_notice == ""


@pytest.mark.asyncio
async def test_a_live_write_that_lands_nothing_keeps_the_notice(monkeypatch):
    provider, adapter = _resumed_session(monkeypatch, pinned=False)
    provider._client._resolved_model_id = adapter.name
    await _start_after_load(provider)
    notice = provider.effort_unapplied_notice

    # Still on the transcript's entry: the session offers no effort select.
    await provider.change_effort(_LEVEL)

    assert adapter.effort == ""
    assert provider.effort_unapplied_notice == notice


@pytest.mark.asyncio
async def test_a_start_after_a_switch_sends_the_pick_not_the_old_pin(monkeypatch):
    provider, adapter = _resumed_session(monkeypatch, pinned=True)
    client = provider._client

    async def _switch(model: str) -> None:
        client._model = model

    monkeypatch.setattr(client, "set_model", _switch)
    # An in-place switch to the shorter spelling the push ladder derives from the pin,
    # with a level of its own.
    provider._effort_per_model[adapter.name] = _LEVEL
    await provider.set_model(adapter.name)
    adapter.writes.clear()

    # What ``new_conversation`` runs once the fresh session is ready.
    await provider._apply_initial_effort()

    assert ("model", adapter.pin) not in adapter.writes
    assert client._model == adapter.name
    assert provider._configured_model == adapter.name


@pytest.mark.asyncio
async def test_a_refused_switch_keeps_the_configured_pin(monkeypatch):
    provider, adapter = _resumed_session(monkeypatch, pinned=True)

    async def _refuse(model: str) -> None:
        raise AcpError(f"Invalid value for config option model: {model}")

    monkeypatch.setattr(provider._client, "set_model", _refuse)
    with pytest.raises(AcpError):
        await provider.set_model(adapter.name)

    assert provider._configured_model == adapter.pin
