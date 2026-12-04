"""A stand-in ACP adapter for the chat keeper tests: newline-delimited JSON-RPC on stdio.

Requests are answered concurrently, as claude-agent-acp answers them, so a request
sent while a prompt runs is answered while the prompt is still running.

* ``session/new`` answers a session ``S1`` in mode ``default`` (with ``models``,
  on model ``m1`` too); ``session/set_mode`` and ``session/set_model`` answer ``{}``
  and send no update, as claude-agent-acp does. ``session/set_config_option``
  answers the written option (or ``answer_value``) as the session's ``configOptions``
  and sends no update.
* With ``model_select`` (a list of ids), the session takes claude-agent-acp's shape
  instead: no ``models`` block, and a whole ``configOptions`` list, a ``model``
  select of those ids on the first (its pseudo-model) and an ``effort`` select.
  Every option write is answered with the whole list. A ``model`` write puts the
  session on ``answer_value``, else ``model_answer`` (an adapter that resolved the
  value to its own default entry), else the value; with ``refuse_models`` it is
  refused as claude-agent-acp refuses a value. ``notify_options`` sends the list as
  the adapter's own ``config_option_update``, first on ``model`` when given, and with
  ``bare`` its ``model`` select offers no options. ``session/load`` answers the
  session back on its first entry. ``models_block`` adds a ``models`` block naming
  the same model to ``session/new`` and ``session/load``, as an adapter sending both.
* ``initialize`` answers protocol 1, and ``session/status`` answers ``open``, as for
  a session the adapter holds.
* ``echo`` answers its params; with ``gate`` (a FIFO the test made) it first waits
  until the test writes to it, then writes ``<gate>.done`` after the answer is out.
* ``session/prompt`` writes ``before`` chunks, then (with ``ask``) asks
  ``session/request_permission`` (id 900), after a ``tool_call`` it names when
  ``tool`` is set, and writes the answer it got as a chunk,
  then waits for ``gate`` (when given), writes ``after`` chunks and answers.
* ``exit`` exits with ``code``.
* ``ignore_term`` ignores SIGTERM from then on, so only a SIGKILL ends it.

A gate is a FIFO: opening it for reading blocks until the test opens it to write,
so the fake waits on the test's signal itself, never on a duration.
"""

import json
import os
import queue
import signal
import sys
import threading

_lock = threading.Lock()
_answers = {}
_session = {}


def _out(obj):
    with _lock:
        sys.stdout.write(json.dumps(obj) + "\n")
        sys.stdout.flush()


def _chunk(text):
    update = {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": text}}
    _out(
        {
            "jsonrpc": "2.0",
            "method": "session/update",
            "params": {"sessionId": "S1", "update": update},
        }
    )


def _wait_for(path):
    with open(path, "rb") as gate:
        gate.read()


def _prompt(req_id, params):
    for n in range(int(params.get("before", 0))):
        _chunk(f"b{n}")
    if params.get("ask"):
        answer = queue.Queue()
        _answers[900] = answer
        ask = {"sessionId": "S1"}
        if params.get("tool"):
            update = {"sessionUpdate": "tool_call", "toolCallId": "T1", "rawInput": {"p": 1}}
            _out(
                {
                    "jsonrpc": "2.0",
                    "method": "session/update",
                    "params": {"sessionId": "S1", "update": update},
                }
            )
            ask["toolCall"] = {"toolCallId": "T1"}
        _out({"jsonrpc": "2.0", "id": 900, "method": "session/request_permission", "params": ask})
        _chunk("answered:" + json.dumps(answer.get(), sort_keys=True))
    if params.get("gate"):
        _wait_for(params["gate"])
    for n in range(int(params.get("after", 0))):
        _chunk(f"a{n}")
    _out({"jsonrpc": "2.0", "id": req_id, "result": {"stopReason": "end_turn"}})


def _options():
    """The claude-shaped session's whole ``configOptions`` list."""
    models = [{"value": v, "name": v} for v in _session["model_select"]]
    efforts = [{"value": v, "name": v} for v in ("low", "medium", "high")]
    return [
        {"id": "model", "type": "select", "currentValue": _session["model"], "options": models},
        {"id": "effort", "type": "select", "currentValue": _session["effort"], "options": efforts},
    ]


def _session_result():
    """A claude-shaped ``session/new`` or ``session/load`` answer for ``S1``."""
    result = {"sessionId": "S1", "modes": {"currentModeId": "default"}}
    result["configOptions"] = _options()
    if _session.get("models_block"):
        listed = [{"modelId": v, "name": v} for v in _session["model_select"]]
        result["models"] = {"currentModelId": _session["model"], "availableModels": listed}
    return result


def _echo(req_id, params):
    gate = params.get("gate")
    if gate:
        _wait_for(gate)
    _out({"jsonrpc": "2.0", "id": req_id, "result": params})
    if gate:
        with open(gate + ".done", "w") as handle:
            handle.write("done")


def main():
    for raw in sys.stdin:
        try:
            msg = json.loads(raw)
        except ValueError:
            continue
        method, req_id = msg.get("method"), msg.get("id")
        params = msg.get("params") or {}
        if method is None and req_id in _answers:
            _answers.pop(req_id).put(msg.get("result"))
        elif method == "session/new":
            result = {"sessionId": "S1", "modes": {"currentModeId": "default"}}
            if params.get("models"):
                result["models"] = {"currentModelId": "m1", "availableModels": []}
            if params.get("model_select"):
                _session.update(params, model=params["model_select"][0], effort="medium")
                result = _session_result()
            _out({"jsonrpc": "2.0", "id": req_id, "result": result})
        elif method == "session/load" and _session.get("model_select"):
            _session["model"] = _session["model_select"][0]
            _out({"jsonrpc": "2.0", "id": req_id, "result": _session_result()})
        elif method == "initialize":
            _out({"jsonrpc": "2.0", "id": req_id, "result": {"protocolVersion": 1}})
        elif method == "session/status":
            _out({"jsonrpc": "2.0", "id": req_id, "result": {"status": "open"}})
        elif method in ("session/set_mode", "session/set_model"):
            _out({"jsonrpc": "2.0", "id": req_id, "result": {}})
        elif method == "session/set_config_option":
            # ``answer_value`` stands in for an adapter that resolves the written
            # value to another spelling of the model it runs.
            value = params.get("answer_value", params.get("value"))
            options = [{"id": params.get("configId"), "currentValue": value}]
            if _session.get("model_select"):
                if params.get("configId") == "model" and _session.get("refuse_models"):
                    text = f"Invalid value for config option model: {value}"
                    error = {"code": -32603, "message": text}
                    _out({"jsonrpc": "2.0", "id": req_id, "error": error})
                    continue
                if params.get("configId") == "model":
                    value = params.get("answer_value") or _session.get("model_answer") or value
                _session[params.get("configId")] = value
                options = _options()
            _out({"jsonrpc": "2.0", "id": req_id, "result": {"configOptions": options}})
        elif method == "notify_options":
            if params.get("model"):
                _session["model"] = params["model"]
            options = _options()
            if params.get("bare"):
                del options[0]["options"]
            update = {"sessionUpdate": "config_option_update", "configOptions": options}
            _out(
                {
                    "jsonrpc": "2.0",
                    "method": "session/update",
                    "params": {"sessionId": "S1", "update": update},
                }
            )
            _out({"jsonrpc": "2.0", "id": req_id, "result": {}})
        elif method == "umask":
            mask = os.umask(0)
            os.umask(mask)
            _out({"jsonrpc": "2.0", "id": req_id, "result": {"umask": mask}})
        elif method == "ignore_term":
            signal.signal(signal.SIGTERM, signal.SIG_IGN)
            _out({"jsonrpc": "2.0", "id": req_id, "result": {}})
        elif method == "echo":
            threading.Thread(target=_echo, args=(req_id, params), daemon=True).start()
        elif method == "session/prompt":
            threading.Thread(target=_prompt, args=(req_id, params), daemon=True).start()
        elif method == "exit":
            sys.stdout.flush()
            os._exit(int(params.get("code", 0)))


if __name__ == "__main__":
    main()
