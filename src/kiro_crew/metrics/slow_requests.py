"""One warning line in the gateway log for each slow HTTP request.

The per-route latency middleware (:mod:`kiro_crew.metrics.http_metrics`) times
every request. When one took :data:`SLOW_REQUEST_MS` or longer it hands the
reading here, and :class:`SlowRequestLog` writes one WARNING line::

    Slow request GET /api/sessions/{key}/messages 200 812ms 10432 bytes

The fields are the clamped method, the matched route's PATTERN (never the
concrete path; :data:`UNMATCHED_ROUTE` when no route matched), the status, the
whole milliseconds and, when the answer carries its length, its size. Nothing
else: no query string, header, cookie, token, body, title, message text or name.

Streams are skipped before they reach this module (the middleware's
``stream_lifetime`` rule). A route that holds the request open while it waits
for something outside the gateway is skipped here (:data:`LONG_WAIT_ROUTES`),
because its time is how long it waited, not how slow the gateway was.

At most :data:`LINES_PER_MINUTE` lines are written in a minute; the rest are
counted. The first slow request after that minute ends writes one line before its
own: how many went unlogged, and how many seconds ago their minute began, since
that request may come long after the minute.
"""

from __future__ import annotations

import logging

from aiohttp import web

logger = logging.getLogger(__name__)

#: A request that takes this long or longer leaves a line.
SLOW_REQUEST_MS = 500.0

#: The most slow-request lines written in one minute. A dashboard page load sends a
#: few dozen requests, and when the gateway stalls every one of them is slow: 120
#: lets a whole load and a refresh show in full, and caps the log at about 15 KB a
#: minute when a stall makes every poll slow.
LINES_PER_MINUTE = 120

_WINDOW_SECS = 60.0

#: What the line says for a request no route matched.
UNMATCHED_ROUTE = "unmatched"

#: Routes whose handler waits, on purpose, for something outside the gateway: a
#: person's answer, a browser's release, a run's slot or answer, a new event. Their
#: time is the wait. Each is skipped whole, also when called without its wait.
LONG_WAIT_ROUTES = frozenset(
    {
        "/api/ask-question",
        "/api/agent-ask/{ask_id}/wait",
        "/api/browser/ask/poll",
        "/api/browser/handback",
        "/api/hooks/agent",
        "/api/spawn/{agent_id}/resume",
        "/v1/crew/events",
    }
)


def _size(response: web.StreamResponse | None) -> int | None:
    """The answer's length in bytes when it is already known, else ``None``."""
    if not isinstance(response, web.Response):
        return None
    size = response.content_length
    return size if isinstance(size, int) else None


class SlowRequestLog:
    """One gateway listener's slow-request lines, at most LINES_PER_MINUTE a minute.

    Runs only on the event loop thread that serves the requests, so it holds no
    lock. ``now`` is the middleware's own after-reading of its clock.
    """

    __slots__ = ("_window_start", "_written", "_suppressed")

    def __init__(self) -> None:
        self._window_start: float | None = None
        self._written = 0
        self._suppressed = 0

    def note(
        self,
        *,
        method: str,
        route: str,
        status: object,
        took_ms: float,
        response: web.StreamResponse | None,
        now: float,
    ) -> None:
        """Write the line for one slow request, or count it past the minute's cap."""
        try:
            if route in LONG_WAIT_ROUTES:
                return
            start = self._window_start
            if start is None or now - start >= _WINDOW_SECS:
                if self._suppressed and start is not None:
                    # shortcut: this count waits for the next slow request; a timer
                    # would show it at once, if a stall's tail is ever needed sooner.
                    logger.warning(
                        "Slow requests: %d more over %.0fms not logged, past the %d-line"
                        " cap of the minute that began %.0fs ago",
                        self._suppressed,
                        SLOW_REQUEST_MS,
                        LINES_PER_MINUTE,
                        now - start,
                    )
                self._window_start = now
                self._written = 0
                self._suppressed = 0
            if self._written >= LINES_PER_MINUTE:
                self._suppressed += 1
                return
            self._written += 1
            size = _size(response)
            logger.warning(
                "Slow request %s %s %s %.0fms%s",
                method,
                route,
                status,
                took_ms,
                "" if size is None else f" {size} bytes",
            )
        except Exception:  # the line never changes the answer
            logger.debug("slow request line failed", exc_info=True)
