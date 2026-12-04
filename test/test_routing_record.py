"""A chat names the model that answered when its request was passed to another one.

``dashboard/routing_record.py`` reads the routing record a program between the
chat's backend and the model service writes (``dashboard.routing_record``), keeps
the hand-over rows of the last hour per conversation, and names the model that
last answered one of the chat's requests: on the slot for an hour
(``model_answered_by``) and in the footer of the turn the hand-over was made in.
These tests pin the rows it reads, the pairing of a hand-over with a later
refusal or error, the hour, the reads of only the new bytes (a partial line, a
rotation, the cap), the off switch, the projection and a real turn.
"""

from __future__ import annotations

import datetime
import json
import os
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from chat_test_helpers import _make_state
from dashboard_chat_helpers import _provider_mock

from kiro_crew.acp.types import TurnUsage
from kiro_crew.dashboard import routing_record
from kiro_crew.dashboard.routing_record import (
    READ_CAP_BYTES,
    ROUTING_RECORD_SHOWN_SECS,
    RoutingRecordReader,
    answered_by_projection,
    note_turn_answer,
)
from kiro_crew.dashboard.state import _ChatSlot
from kiro_crew.providers.base import EVENT_COMPLETE, EVENT_TEXT_CHUNK, LLMEvent

# A fixed reading of the clock, in whole seconds since the epoch.
_NOW = 1_796_328_000
_SID = "0a1b2c3d-4e5f-4a6b-8c7d-9e0f1a2b3c4d"
_OTHER_SID = "ffeeddcc-0000-4000-8000-000000000000"


def _ts(seconds: int) -> str:
    """*seconds* since the epoch as the record writes a time: whole seconds and an offset."""
    when = datetime.datetime.fromtimestamp(seconds, datetime.timezone.utc)
    return when.strftime("%Y-%m-%dT%H:%M:%S%z")


def _row(kind: str, to_model: str, at: int = _NOW, session: str = _SID, **extra) -> str:
    return json.dumps(
        {"kind": kind, "session": session[:8], "to_model": to_model, "ts": _ts(at), **extra}
    )


def _write(path, *rows: str, end: str = "\n") -> None:
    with open(path, "a", encoding="utf-8") as fh:
        fh.write("\n".join(rows) + end)


def _answer(path, now: int = _NOW, sid: str = _SID, reader: RoutingRecordReader | None = None):
    reader = reader or RoutingRecordReader()
    reader.read_new(str(path), now)
    return reader.answered_by(sid[:8], now)


def test_a_passed_on_request_names_the_model_that_answered(tmp_path) -> None:
    record = tmp_path / "routing.jsonl"
    _write(record, _row("reroute", "model-b", _NOW - 30))
    assert _answer(record) == ("model-b", _NOW - 30)


def test_a_later_request_of_that_turn_names_it_too(tmp_path) -> None:
    record = tmp_path / "routing.jsonl"
    _write(record, _row("reroute", "model-b", _NOW - 30), _row("sticky", "model-b", _NOW - 5))
    assert _answer(record) == ("model-b", _NOW - 5)


@pytest.mark.parametrize("ending", ["route_refused", "route_error"])
def test_a_model_that_could_not_answer_either_is_never_named(tmp_path, ending) -> None:
    record = tmp_path / "routing.jsonl"
    _write(record, _row("reroute", "model-b", _NOW - 30), _row(ending, "model-b", _NOW - 29))
    assert _answer(record) is None


def test_two_models_in_a_row_name_the_one_that_finally_answered(tmp_path) -> None:
    record = tmp_path / "routing.jsonl"
    _write(
        record,
        _row("reroute", "model-b", _NOW - 30),
        _row("route_refused", "model-b", _NOW - 29),
        _row("reroute", "model-c", _NOW - 29),
    )
    assert _answer(record) == ("model-c", _NOW - 29)


def test_an_ending_is_paired_with_one_hand_over_only(tmp_path) -> None:
    # Two hand-overs to one model and one ending: one of them still answered.
    record = tmp_path / "routing.jsonl"
    _write(
        record,
        _row("reroute", "model-b", _NOW - 40),
        _row("reroute", "model-b", _NOW - 30),
        _row("route_error", "model-b", _NOW - 29),
    )
    assert _answer(record) == ("model-b", _NOW - 40)


def test_a_row_written_after_the_answer_began_is_passed_over(tmp_path) -> None:
    record = tmp_path / "routing.jsonl"
    _write(record, _row("reroute", "model-b", _NOW - 30, phase="after_content"))
    assert _answer(record) is None


def test_other_kinds_other_conversations_and_bad_rows_are_passed_over(tmp_path) -> None:
    record = tmp_path / "routing.jsonl"
    _write(
        record,
        # A row of another kind carries a ``model`` of its own: never read as an answer.
        json.dumps(
            {"kind": "context_edit", "session": _SID[:8], "model": "model-x", "ts": _ts(_NOW)}
        ),
        _row("reroute", "model-y", _NOW, session=_OTHER_SID),
        '{"kind": "reroute", "session": "0a1b2c3d", "to_model": "model-z"',
        json.dumps({"kind": "reroute", "session": _SID[:8], "to_model": "model-z", "ts": "soon"}),
        json.dumps({"kind": "reroute", "session": "0a1b", "to_model": "model-z", "ts": _ts(_NOW)}),
        "not json at all",
    )
    assert _answer(record) is None
    assert _answer(record, sid=_OTHER_SID) == ("model-y", _NOW)


def _read_past(record, bad: str) -> None:
    """*bad* is passed over: the row after it is read, and later rows are read too."""
    reader = RoutingRecordReader()
    _write(record, bad, _row("reroute", "model-b", _NOW - 30))
    assert _answer(record, reader=reader) == ("model-b", _NOW - 30)
    assert reader._offset == os.path.getsize(record)
    _write(record, _row("reroute", "model-c", _NOW - 10))
    assert _answer(record, reader=reader) == ("model-c", _NOW - 10)
    assert [row.model for row in reader._rows[_SID[:8]]] == ["model-b", "model-c"]


def test_a_row_whose_kind_is_not_a_string_is_passed_over(tmp_path) -> None:
    bad = json.dumps(
        {"kind": ["reroute"], "session": _SID[:8], "to_model": "model-x", "ts": _ts(_NOW)}
    )
    _read_past(tmp_path / "routing.jsonl", bad)


def test_a_row_nested_too_deep_to_parse_is_passed_over(tmp_path) -> None:
    # Deep enough that parsing it raises, short enough that one read holds it whole.
    depth = 250_000
    bad = '{"kind": "reroute", "pad": ' + "[" * depth + "]" * depth + "}"
    assert len(bad) < READ_CAP_BYTES - 1024
    with pytest.raises(RecursionError):
        json.loads(bad)
    _read_past(tmp_path / "routing.jsonl", bad)


def test_a_hand_over_an_hour_old_is_no_longer_named(tmp_path) -> None:
    record = tmp_path / "routing.jsonl"
    _write(record, _row("reroute", "model-b", _NOW - ROUTING_RECORD_SHOWN_SECS))
    assert _answer(record) is None
    record.unlink()
    _write(record, _row("reroute", "model-b", _NOW - ROUTING_RECORD_SHOWN_SECS + 1))
    assert _answer(record) == ("model-b", _NOW - ROUTING_RECORD_SHOWN_SECS + 1)


@pytest.mark.parametrize("name", ["", "   ", "x" * 257, "model\nb", "model\x1bb", 7, None])
def test_a_name_unfit_to_show_names_nothing(record, name) -> None:
    row = {"kind": "reroute", "session": _SID[:8], "to_model": name, "ts": _ts(_NOW)}
    _write(record, json.dumps(row))
    slot = _ChatSlot("unfit")
    _note(record, slot)
    assert slot._answered_by_model == ""


def test_only_whole_new_lines_are_read(tmp_path) -> None:
    record = tmp_path / "routing.jsonl"
    reader = RoutingRecordReader()
    _write(record, _row("reroute", "model-b", _NOW - 30))
    assert _answer(record, reader=reader) == ("model-b", _NOW - 30)
    # Half a row: not read until its line is whole, and never read twice.
    whole = _row("reroute", "model-c", _NOW - 10)
    _write(record, whole[:20], end="")
    assert _answer(record, reader=reader) == ("model-b", _NOW - 30)
    _write(record, whole[20:])
    assert _answer(record, reader=reader) == ("model-c", _NOW - 10)
    assert _answer(record, reader=reader) == ("model-c", _NOW - 10)
    assert len(reader._rows[_SID[:8]]) == 2


def test_a_rotated_record_is_finished_before_the_new_one_is_read(tmp_path) -> None:
    record = tmp_path / "routing.jsonl"
    reader = RoutingRecordReader()
    _write(record, _row("reroute", "model-b", _NOW - 60))
    _answer(record, reader=reader)
    # Written after the last read, then the file is moved aside and a new one begun.
    _write(record, _row("reroute", "model-c", _NOW - 20))
    os.replace(record, tmp_path / "routing.jsonl.1")
    _write(record, _row("route_refused", "model-d", _NOW - 10))
    assert _answer(record, reader=reader) == ("model-c", _NOW - 20)


def test_a_record_cut_short_is_read_again_from_its_start(tmp_path) -> None:
    record = tmp_path / "routing.jsonl"
    reader = RoutingRecordReader()
    _write(record, _row("reroute", "model-b", _NOW - 60), _row("reroute", "model-b", _NOW - 50))
    _answer(record, reader=reader)
    with open(record, "w", encoding="utf-8") as fh:
        fh.write(_row("reroute", "model-c", _NOW - 5) + "\n")
    assert _answer(record, reader=reader) == ("model-c", _NOW - 5)


def test_a_read_takes_at_most_the_cap_and_keeps_the_newest_rows(tmp_path) -> None:
    record = tmp_path / "routing.jsonl"
    filler = json.dumps({"kind": "context_edit", "session": _SID[:8], "pad": "p" * 1000})
    old = _row("reroute", "model-old", _NOW - 50)
    fillers = [filler] * (READ_CAP_BYTES // 1000 + 10)
    _write(record, old, *fillers, _row("reroute", "model-b", _NOW - 5))
    assert os.path.getsize(record) > READ_CAP_BYTES
    reader = RoutingRecordReader()
    assert _answer(record, reader=reader) == ("model-b", _NOW - 5)
    assert [row.model for row in reader._rows[_SID[:8]]] == ["model-b"]


def test_a_missing_record_or_a_folder_names_nothing(tmp_path) -> None:
    assert _answer(tmp_path / "absent.jsonl") is None
    assert _answer(tmp_path) is None


def _note(record, slot, *, started: int = _NOW - 60, state=None, client=None) -> str:
    return note_turn_answer(
        state if state is not None else SimpleNamespace(push_slots_update=MagicMock()),
        slot,
        client if client is not None else SimpleNamespace(session_id=_SID),
        turn_started_at=started,
    )


@pytest.fixture
def record(monkeypatch: pytest.MonkeyPatch, tmp_path):
    """The record a test's turns read: its own reader, the fixed clock, set in config."""
    monkeypatch.setattr(routing_record, "_READER", RoutingRecordReader())
    monkeypatch.setattr(routing_record, "_wall", lambda: float(_NOW))
    path = tmp_path / "routing.jsonl"
    _set_record(monkeypatch, str(path))
    return path


def _set_record(monkeypatch: pytest.MonkeyPatch, path: str) -> None:
    cfg = SimpleNamespace(dashboard=SimpleNamespace(routing_record=path, turn_cache_estimate=False))
    monkeypatch.setattr("kiro_crew.config.live.snapshot", lambda: cfg)


def test_the_slot_keeps_it_and_the_turn_that_handed_it_over_names_it(record) -> None:
    _write(record, _row("reroute", "model-b", _NOW - 30))
    state = SimpleNamespace(push_slots_update=MagicMock())
    slot = _ChatSlot("stamped")
    assert _note(record, slot, started=_NOW - 30, state=state) == "model-b"
    assert (slot._answered_by_model, slot._answered_by_at) == ("model-b", float(_NOW - 30))
    state.push_slots_update.assert_called_once_with()
    # Nothing new: the stamp stands and nothing is pushed again.
    assert _note(record, slot, started=_NOW - 30, state=state) == "model-b"
    state.push_slots_update.assert_called_once_with()


def test_a_later_turn_keeps_the_chip_but_its_footer_names_its_own_model(record) -> None:
    _write(record, _row("reroute", "model-b", _NOW - 300))
    slot = _ChatSlot("later")
    assert _note(record, slot, started=_NOW - 20) == ""
    assert slot._answered_by_model == "model-b"


def test_a_hand_over_in_the_turns_first_second_is_the_turns(record) -> None:
    _write(record, _row("reroute", "model-b", _NOW - 30))
    slot = _ChatSlot("first-second")
    # The turn began 0.6 s into the second the row names; whole seconds compare.
    assert _note(record, slot, started=_NOW - 30 + 0.6) == "model-b"


def test_the_stamp_is_cleared_once_nothing_stands(record) -> None:
    _write(record, _row("reroute", "model-b", _NOW - 30))
    slot = _ChatSlot("cleared")
    _note(record, slot)
    _write(record, _row("route_refused", "model-b", _NOW - 1))
    state = SimpleNamespace(push_slots_update=MagicMock())
    assert _note(record, slot, state=state) == ""
    assert (slot._answered_by_model, slot._answered_by_at) == ("", 0.0)
    state.push_slots_update.assert_called_once_with()


def test_off_without_a_record_reads_nothing(record, monkeypatch) -> None:
    _set_record(monkeypatch, "")
    reader = MagicMock()
    monkeypatch.setattr(routing_record, "_READER", reader)
    slot = _ChatSlot("off")
    assert _note(record, slot) == ""
    reader.read_new.assert_not_called()
    assert slot._answered_by_model == ""


def test_a_relative_record_path_is_off(record, monkeypatch) -> None:
    _set_record(monkeypatch, "routing.jsonl")
    reader = MagicMock()
    monkeypatch.setattr(routing_record, "_READER", reader)
    assert _note(record, _ChatSlot("relative")) == ""
    reader.read_new.assert_not_called()


def test_a_session_with_no_id_reads_nothing(record, monkeypatch) -> None:
    reader = MagicMock()
    monkeypatch.setattr(routing_record, "_READER", reader)
    assert _note(record, _ChatSlot("no-id"), client=SimpleNamespace()) == ""
    reader.read_new.assert_not_called()


def test_a_failing_read_never_raises_into_the_turn(record, monkeypatch) -> None:
    reader = MagicMock()
    reader.read_new.side_effect = RuntimeError("boom")
    monkeypatch.setattr(routing_record, "_READER", reader)
    assert _note(record, _ChatSlot("boom")) == ""


def test_the_setting_is_off_by_default_and_read_from_config() -> None:
    from kiro_crew.config.loader_builders import _build_dashboard_config

    assert _build_dashboard_config(set(), {}).routing_record == ""
    built = _build_dashboard_config(set(), {"routing_record": "  /var/log/routing.jsonl "})
    assert built.routing_record == "/var/log/routing.jsonl"
    assert _build_dashboard_config(set(), {"routing_record": 7}).routing_record == ""


def test_the_projection_shows_it_for_an_hour_then_by_itself_not(record) -> None:
    slot = _ChatSlot("projected")
    assert answered_by_projection(slot, now=_NOW) is None
    assert slot.to_dict()["model_answered_by"] is None
    slot._answered_by_model, slot._answered_by_at = "model-b", float(_NOW - 60)
    assert answered_by_projection(slot, now=_NOW) == {"model": "model-b", "at": float(_NOW - 60)}
    assert slot.to_dict()["model_answered_by"] == {"model": "model-b", "at": float(_NOW - 60)}
    later = _NOW - 60 + ROUTING_RECORD_SHOWN_SECS
    assert answered_by_projection(slot, now=later - 1) is not None
    assert answered_by_projection(slot, now=later) is None


def test_a_conversation_that_is_torn_down_forgets_it() -> None:
    slot = _ChatSlot("torn-down")
    slot._answered_by_model, slot._answered_by_at = "model-b", float(_NOW - 60)
    slot.forget_session_model_state()
    assert (slot._answered_by_model, slot._answered_by_at) == ("", 0.0)


def test_a_reset_armed_on_the_slot_hides_it(record) -> None:
    slot = _ChatSlot("reset-armed")
    slot._answered_by_model, slot._answered_by_at = "model-b", float(_NOW - 60)
    slot._pending_reset_history_key = "history-1"
    assert slot.to_dict()["model_answered_by"] is None


async def _run_turn(tmp_path, monkeypatch, during_turn) -> _ChatSlot:
    """Run one real chat turn on a Claude-shaped session; *during_turn()* runs mid-stream."""
    from kiro_crew.dashboard.chat import _run_chat

    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    state = _make_state(tmp_path)
    state.broadcast_ws = MagicMock()
    state.push_slots_update = MagicMock()
    state.context_builder = None
    state.consolidator = None
    state._hook_store = None
    state._yolo = False
    monkeypatch.setattr(
        "kiro_crew.dashboard.chat_runner.generate_session_summary", AsyncMock(return_value=None)
    )
    monkeypatch.setattr("kiro_crew.dashboard.chat_runner.read_turn_model", lambda c: "model-a")
    slot = state.get_or_create_slot("routing-record")
    client = _provider_mock()
    client.session_id = _SID
    state.sessions.get_or_create = AsyncMock(return_value=(client, True, False))
    usage = TurnUsage(input_tokens=3, output_tokens=40, duration_ms=5000)

    async def _stream(msg):
        yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="an answer")
        during_turn()
        yield LLMEvent(kind=EVENT_COMPLETE, stop_reason="end_turn", usage=usage)

    client.stream = _stream
    client.stream_command = _stream
    await _run_chat(state, slot, "go on")
    return slot


def _footer_models(slot) -> list[str]:
    return [
        m["meta"]["turn_stats"].get("model", "")
        for m in slot.messages
        if m.get("role") == "assistant" and "turn_stats" in (m.get("meta") or {})
    ]


@pytest.mark.asyncio
async def test_a_real_turn_handed_to_another_model_names_it_on_the_chip_and_in_the_footer(
    record, tmp_path, monkeypatch
) -> None:
    # The clock reads a time after the turn's start, so the row the turn writes is
    # this turn's whatever second the turn ran in.
    later = 4_102_444_800
    monkeypatch.setattr(routing_record, "_wall", lambda: float(later))
    record.write_text("", encoding="utf-8")
    slot = await _run_turn(
        tmp_path, monkeypatch, lambda: _write(record, _row("reroute", "model-b", later))
    )
    assert _footer_models(slot) == ["model-b"]
    assert slot.to_dict()["model_answered_by"] == {"model": "model-b", "at": float(later)}


@pytest.mark.asyncio
async def test_a_real_turn_with_the_setting_off_is_unchanged(record, tmp_path, monkeypatch) -> None:
    _set_record(monkeypatch, "")
    slot = await _run_turn(
        tmp_path, monkeypatch, lambda: _write(record, _row("reroute", "model-b", _NOW))
    )
    assert _footer_models(slot) == ["model-a"]
    assert slot.to_dict()["model_answered_by"] is None
