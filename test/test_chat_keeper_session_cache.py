"""What a chat keeper caches of a session's mode and model, for the gateway that adopts it.

claude-agent-acp answers a mode or model write without a ``session/update``, so the keeper
writes each change it accepted into what it caches: the session's ``session/new`` /
``load`` / ``resume`` answer and its latest ``config_option_update``. An adopting gateway
then shows the mode and model the old one last set. A ``model`` write the adapter answers
with its select's head (the pseudo-model ``default``) keeps the value written. These drive
the keeper's own trackers in process, line by line, as the relay feeds them: the keeper
started as its own process saves no coverage. Design: runtime-ownership.md, "Chats that
outlive the gateway: the chat keeper".
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from kiro_crew.chat_keeper import keeper as keeper_mod
from kiro_crew.chat_keeper.keeper import Keeper, KeeperArgs, _Attachment

SID = "S1"
HEAD = "default"
MODELS = [HEAD, "opus-x", "sonnet-y"]


def _keeper() -> Keeper:
    args = KeeperArgs(
        instance="cache1", directory=Path("/nonexistent"), adopt_secs=30.0, argv=["x"]
    )
    return Keeper(args, b"s" * 32, "dashboard:cache")


def _select(current: str, values: list[str] | None = MODELS) -> dict[str, Any]:
    select: dict[str, Any] = {"id": "model", "type": "select", "currentValue": current}
    if values is not None:
        select["options"] = [{"value": v, "name": v} for v in values]
    return select


def _effort(current: str = "medium") -> dict[str, Any]:
    return {"id": "effort", "type": "select", "currentValue": current, "options": []}


class _Relay:
    """One gateway attachment's lines into the keeper, and the adapter's lines out."""

    def __init__(self, keeper: Keeper) -> None:
        self.keeper = keeper
        self.att = _Attachment(writer=None, generation=1, held=False)  # type: ignore[arg-type]
        self.next_id = 0

    def request(self, method: str, params: dict[str, Any]) -> int:
        self.next_id += 1
        body = {"jsonrpc": "2.0", "id": self.next_id, "method": method, "params": params}
        self.keeper._track_stdin_line(self.att, json.dumps(body).encode("utf-8"))
        return self.next_id

    def answer(self, rid: int, result: Any = None, *, error: Any = None) -> None:
        body: dict[str, Any] = {"jsonrpc": "2.0", "id": rid}
        if error is not None:
            body["error"] = error
        else:
            body["result"] = result
        self.adapter_writes(body)

    def adapter_writes(self, body: dict[str, Any]) -> None:
        self.keeper._on_stdout_line(json.dumps(body).encode("utf-8") + b"\n")

    def notify_options(self, options: list[dict[str, Any]], sid: str = SID) -> None:
        update = {"sessionUpdate": "config_option_update", "configOptions": options}
        self.adapter_writes(
            {
                "jsonrpc": "2.0",
                "method": "session/update",
                "params": {"sessionId": sid, "update": update},
            }
        )

    def new_session(self, sid: str = SID, *, current: str = HEAD) -> None:
        result = {
            "sessionId": sid,
            "modes": {"currentModeId": "default"},
            "models": {"currentModelId": current, "availableModels": []},
            "configOptions": [_select(current), _effort()],
        }
        self.answer(self.request("session/new", {}), result)

    def write_model(self, value: str, answered: str, *, values: list[str] | None = MODELS) -> None:
        rid = self.request(
            "session/set_config_option", {"sessionId": SID, "configId": "model", "value": value}
        )
        self.answer(rid, {"configOptions": [_select(answered, values), _effort()]})


def _answer(keeper: Keeper, sid: str = SID) -> dict[str, Any]:
    return json.loads(keeper.state()["session_answers"][sid])["result"]


def _model_named_by(result: dict[str, Any]) -> tuple[str, str]:
    """The two places an adopting gateway reads the session's model from."""
    (select,) = [o for o in result["configOptions"] if o["id"] == "model"]
    return result["models"]["currentModelId"], select["currentValue"]


def _cached_options(keeper: Keeper, sid: str = SID) -> list[dict[str, Any]]:
    line = keeper.state()["session_updates"][sid]["config_option_update"]
    return json.loads(line)["params"]["update"]["configOptions"]


def _model_value(options: list[dict[str, Any]]) -> str:
    (select,) = [o for o in options if o["id"] == "model"]
    return select["currentValue"]


def test_a_mode_the_adapter_accepted_is_cached_and_a_refused_one_is_not() -> None:
    keeper = _keeper()
    relay = _Relay(keeper)
    relay.new_session()
    relay.answer(relay.request("session/set_mode", {"sessionId": SID, "modeId": "plan"}), {})
    refused = relay.request("session/set_mode", {"sessionId": SID, "modeId": "nope"})
    relay.answer(refused, error={"code": -32602, "message": "unknown mode"})
    line = keeper.state()["session_updates"][SID]["current_mode_update"]
    assert json.loads(line)["params"]["update"] == {
        "sessionUpdate": "current_mode_update",
        "currentModeId": "plan",
    }


def test_a_model_set_with_set_model_is_named_in_both_places_of_the_cached_answer() -> None:
    keeper = _keeper()
    relay = _Relay(keeper)
    relay.new_session()
    relay.answer(relay.request("session/set_model", {"sessionId": SID, "modelId": "sonnet-y"}), {})
    assert _model_named_by(_answer(keeper)) == ("sonnet-y", "sonnet-y")


def test_a_model_write_answered_with_another_spelling_caches_the_adapters_spelling() -> None:
    keeper = _keeper()
    relay = _Relay(keeper)
    relay.new_session()
    relay.write_model("opus", answered="opus-x")
    assert _model_named_by(_answer(keeper)) == ("opus-x", "opus-x")
    assert _model_value(_cached_options(keeper)) == "opus-x"
    assert {o["id"] for o in _cached_options(keeper)} == {"model", "effort"}


def test_a_model_write_answered_with_the_head_keeps_the_value_written_through_later_lists() -> None:
    keeper = _keeper()
    relay = _Relay(keeper)
    relay.new_session()
    relay.write_model("opus-x", answered=HEAD)
    assert _model_named_by(_answer(keeper)) == ("opus-x", "opus-x")
    assert _model_value(_cached_options(keeper)) == "opus-x"

    # The adapter's own list names its head again: the same model, so the cache keeps
    # naming the value written, while the line delivered stays as the adapter wrote it.
    relay.notify_options([_select(HEAD), _effort("high")])
    assert _model_value(_cached_options(keeper)) == "opus-x"
    assert [o["currentValue"] for o in _cached_options(keeper)] == ["opus-x", "high"]
    delivered = json.loads(keeper.journal[-1].line)
    assert _model_value(delivered["params"]["update"]["configOptions"]) == HEAD
    assert _model_named_by(_answer(keeper)) == ("opus-x", "opus-x")


def test_a_move_the_adapter_makes_on_its_own_is_what_the_cache_names_next() -> None:
    keeper = _keeper()
    relay = _Relay(keeper)
    relay.new_session()
    relay.write_model("opus", answered="opus-x")
    relay.notify_options([_select("sonnet-y"), _effort()])
    assert _model_named_by(_answer(keeper)) == ("sonnet-y", "sonnet-y")
    assert _model_value(_cached_options(keeper)) == "sonnet-y"


def test_a_select_offering_no_options_takes_its_head_from_the_session_answer() -> None:
    keeper = _keeper()
    relay = _Relay(keeper)
    relay.new_session()
    # A bare select has no head of its own; the session answer's list supplies it, so
    # an answer naming ``default`` is still read as the head, and the value written kept.
    relay.write_model("sonnet-y", answered=HEAD, values=None)
    assert _model_named_by(_answer(keeper)) == ("sonnet-y", "sonnet-y")


def test_the_head_is_found_inside_an_option_group() -> None:
    grouped = [
        {
            "id": "model",
            "currentValue": HEAD,
            "options": [{"group": "g", "name": "G", "options": [{"value": HEAD}, {"value": "x"}]}],
        }
    ]
    assert keeper_mod._model_option_head(grouped) == HEAD
    assert keeper_mod._model_option_head([{"id": "model", "options": []}]) == ""
    assert keeper_mod._model_option_head("not a list") == ""


def test_a_new_session_answer_drops_the_noted_model_and_the_option_list_before_it() -> None:
    keeper = _keeper()
    relay = _Relay(keeper)
    relay.new_session()
    relay.write_model("opus-x", answered=HEAD)
    assert keeper.session_models[SID] == "opus-x" and SID in keeper.answered_with_head
    result = {
        "sessionId": SID,
        "models": {"currentModelId": HEAD},
        "configOptions": [_select(HEAD)],
    }
    relay.answer(relay.request("session/load", {"sessionId": SID}), result)
    assert SID not in keeper.session_models and SID not in keeper.answered_with_head
    assert "config_option_update" not in keeper.state()["session_updates"].get(SID, {})
    assert _model_named_by(_answer(keeper)) == (HEAD, HEAD)


def test_the_oldest_cached_session_is_evicted_with_its_noted_model(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(keeper_mod, "_MAX_CACHED_SESSIONS", 2)
    keeper = _keeper()
    relay = _Relay(keeper)
    relay.new_session("A")
    rid = relay.request("session/set_model", {"sessionId": "A", "modelId": "opus-x"})
    relay.answer(rid, {})
    assert keeper.session_models["A"] == "opus-x"
    relay.new_session("B")
    relay.new_session("C")
    assert list(keeper.state()["session_answers"]) == ["B", "C"]
    assert "A" not in keeper.session_models
