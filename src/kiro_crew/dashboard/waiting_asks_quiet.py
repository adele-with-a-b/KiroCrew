"""The gateway's one call to an app's quiet route: the person's "Not now" for store questions.

An app that declares ``contributes.waitingAsks`` names a ``quietRoute`` below its own
API. When the person sets a chat's store questions aside (or brings them back), the
gateway posts there, on loopback, signed as the app proxy signs
(``apps/proxy_auth.sign_gateway_request``)::

    POST /api/<quietRoute>
    {"v": 1, "key": "<session key>", "quiet": true, "shown_through": 1800000000.0}

``shown_through`` is the newest asking time the page drew. The app keeps its one
mark for the chat (or clears it for ``quiet: false``) and answers
``{"ok": true, "shown_through": <the same number>}``. It refuses with
``{"ok": false, "error": {"code": "not_waiting"}}`` when it holds a waiting question
asked after ``shown_through``, so a question the person never saw is not set aside.
An ``ok`` answer that does not echo ``shown_through`` reads as an app that ignores
it (:class:`QuietNoEcho`): the press reports that nothing changed, and that app's
store is not counted from then on (``waiting_asks_store.distrust``).

Only ``needs_you_aside``'s route calls this, after its user-only fences, and never
on the event loop: the caller runs :func:`post_quiet` on a worker thread. The proxy
refuses the same route to everyone else (``routes_proxy._is_waiting_asks_route``).
"""

from __future__ import annotations

import http.client
import json
import socket
import threading
from typing import Any

#: The whole call's deadline. The person waits on it with a button pressed.
QUIET_TIMEOUT_SECS = 2.0
MAX_ANSWER_BYTES = 64 * 1024
REFUSED_CODE = "not_waiting"


class QuietRefused(Exception):
    """The app holds a waiting question newer than the page drew."""


class QuietUnavailable(Exception):
    """The app's backend did not take the press; nothing changed."""


class QuietNoEcho(QuietUnavailable):
    """The app answered ``ok`` without echoing ``shown_through``: it ignores it.

    Such a route may have set aside a question the person never saw, so the
    caller stops counting that app's store (``waiting_asks_store.distrust``).
    """


def _backend_port(app: str) -> int | None:
    from kiro_crew.apps.backend import get_app_backend_port

    return get_app_backend_port(app)


def _app_secret(app: str) -> str:
    from kiro_crew.apps.routes import _get_app_secret

    return _get_app_secret(app)


def _cut(connection: http.client.HTTPConnection) -> None:
    sock = connection.sock
    if sock is not None:
        try:
            sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass


def post_quiet(
    app: str,
    route: str,
    *,
    key: str,
    quiet: bool,
    shown_through: float,
    timeout: float = QUIET_TIMEOUT_SECS,
) -> None:
    """Tell *app* the person set chat *key*'s questions aside, or brought them back.

    Returns when the app took it. Raises :class:`QuietRefused` for its
    ``not_waiting`` and :class:`QuietUnavailable` for everything else: a backend
    that is not healthy, no answer inside *timeout*, or an answer that is not the
    contract's.
    """
    from kiro_crew.apps.proxy_auth import sign_gateway_request
    from kiro_crew.bounded_read import bounded_read

    port = _backend_port(app)
    secret = _app_secret(app) if port else ""
    if not port or not secret:
        raise QuietUnavailable("the app's backend is not healthy")
    body = json.dumps(
        {"v": 1, "key": key, "quiet": quiet, "shown_through": shown_through},
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")
    target = f"/api/{route.lstrip('/')}"
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    # The socket timeout bounds one read; the timer bounds the whole answer.
    timer = threading.Timer(timeout, _cut, [connection])
    timer.daemon = True
    timer.start()
    try:
        connection.request(
            "POST", target, body=body, headers=sign_gateway_request(secret, "POST", target, body)
        )
        raw = bounded_read(connection.getresponse(), MAX_ANSWER_BYTES + 1)
    except (OSError, http.client.HTTPException) as exc:
        raise QuietUnavailable(f"no answer ({type(exc).__name__})") from None
    finally:
        timer.cancel()
        connection.close()
    answer: Any = None
    if len(raw) <= MAX_ANSWER_BYTES:
        try:
            answer = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            answer = None
    if not isinstance(answer, dict) or not isinstance(answer.get("ok"), bool):
        raise QuietUnavailable("the answer is not the contract's")
    if not answer["ok"]:
        error = answer.get("error")
        if isinstance(error, dict) and error.get("code") == REFUSED_CODE:
            raise QuietRefused
        raise QuietUnavailable("the app refused")
    echoed = answer.get("shown_through")
    if (
        isinstance(echoed, bool)
        or not isinstance(echoed, (int, float))
        or float(echoed) != shown_through
    ):
        raise QuietNoEcho("the app did not echo shown_through")
