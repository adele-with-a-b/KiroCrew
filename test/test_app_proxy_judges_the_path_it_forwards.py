"""The app proxy must forward the path its own fences judged, under every encoding.

``handle_app_api_proxy`` reads ``request.match_info["path"]``: aiohttp's router
builds this from the request's own decoded path (one full percent-decode,
whatever its exact internal route there -- the effect a caller sees is the
same either way), so a ``?``, ``#``, a control character or a ``%`` the
caller sent percent-encoded is, by the time it reaches here, one ordinary
character of plain Python text -- the same text ``_is_waiting_asks_route``
and ``_is_memory_provider_route`` judge. Without care, a forwarded target
built by string-formatting that SAME decoded value into ``f"/api/{path}"``
and handing it to ``yarl.URL(..., encoded=True)`` means "every structural
character in this string is already exactly what the wire should carry." A
decoded ``?`` or ``#`` then reads as a fresh query or fragment separator,
not as data, so a caller can spell a fenced route in a way the fence
correctly reads as a different path, while the backend's own single decode
of the forwarded bytes lands back on the bare fenced route anyway.

This is NOT "the request never reaches the backend again" -- a reverse proxy
forwards every path its fences do not name, by design, and a real backend's
own exact-match route for ``/api/quiet`` was never going to answer a request
whose decoded path is ``quiet?x``. The risk is that the backend's SINGLE
decode of what the gateway sends can collapse that different, unfenced path
onto the fenced one anyway. These tests pin every spelling in four groups: a
spelling that IS the declared route under no decoding (refused, 403); a
spelling the fence already refuses on its own, for an
unrelated reason, and which must keep being refused; a spelling whose
decoded value differs from the declared route, where the pin is that a real
backend's own single decode of what it received (``request.path``)
reproduces that exact value, never the bare declared route; and a spelling
that is not the fenced route under any decoding and must keep reaching the
backend with its logical path and query unchanged, so the escape narrows
nothing a legitimate call needs.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import yarl
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from apps_routes_coverage_helpers import APP, _install, _make_app, _setup_env

import kiro_crew.apps.routes as routes_mod
from kiro_crew.apps.manager import enable_app
from kiro_crew.apps.proxy_auth import raw_request_target
from kiro_crew.apps.routes import invalidate_app_secret_cache
from kiro_crew.dashboard.token_auth import write_app_secret

_WAITING_ASKS_BLOCK = {
    "path": "~/.example-app/store.db",
    "format": "sqlite",
    "schema": 1,
    "chats": "door_chats_v1",
    "waiting": "door_waiting_v1",
    "quietRoute": "/quiet",
}
_MEMORY_PROVIDER_BLOCK = [
    {
        "id": "bridge",
        "displayName": "Example bridge",
        "route": "/memory-provider",
        "description": "d",
    }
]


async def _call_through_real_proxy(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    manifest_extra: dict[str, Any],
    encoded_target: str,
) -> tuple[int, dict[str, Any], list[dict[str, Any]]]:
    """POST *encoded_target* through the real ``handle_app_api_proxy`` and report
    the status the caller got, the request line a stub backend recorded (empty
    when it was never called), and every audit record ``sel().log_api_access``
    wrote, as a page, an app token or an agent would see them: no caller
    identity on the request, so the dashboard-user branch of the cross-app
    guard is taken."""
    home = _setup_env(tmp_path, monkeypatch)
    audits: list[dict[str, Any]] = []
    monkeypatch.setattr(
        routes_mod,
        "sel",
        lambda: SimpleNamespace(log_api_access=lambda **k: audits.append(k)),
    )
    _install(
        tmp_path,
        backend={"entryPoint": "backend/server.py", "healthCheck": "/health"},
        **manifest_extra,
    )
    enable_app(APP)
    del home
    write_app_secret(APP, "proxy-key")
    invalidate_app_secret_cache(APP)

    seen: dict[str, Any] = {}

    async def _backend_handler(request: web.Request) -> web.Response:
        seen["target"] = raw_request_target(request)
        # ``request.path``: this backend's OWN single percent-decode of the
        # wire bytes it received, excluding any query a literal (unescaped)
        # ``?`` on the wire split off -- exactly the value a real route
        # registered as an exact path (``POST /api/quiet``) matches against.
        seen["path"] = request.path
        seen["method"] = request.method
        return web.json_response({"ok": True})

    backend = web.Application()
    backend.router.add_route("*", "/{tail:.*}", _backend_handler)
    async with TestServer(backend) as backend_server:
        monkeypatch.setattr(
            routes_mod,
            "_resolve_app_backend_url",
            lambda n: f"http://127.0.0.1:{backend_server.port}",
        )
        async with TestClient(TestServer(_make_app())) as client:
            resp = await client.post(yarl.URL(encoded_target, encoded=True))
            status = resp.status
    return status, seen, audits


# ── group 1: the declared route under no encoding -- always refused ──


@pytest.mark.asyncio
async def test_the_exact_quiet_route_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    status, seen, _audits = await _call_through_real_proxy(
        tmp_path,
        monkeypatch,
        {"contributes": {"waitingAsks": _WAITING_ASKS_BLOCK}},
        f"/apps/{APP}/api/quiet",
    )
    assert status == 403
    assert seen == {}


@pytest.mark.asyncio
async def test_the_exact_memory_provider_route_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    status, seen, _audits = await _call_through_real_proxy(
        tmp_path,
        monkeypatch,
        {"contributes": {"memoryProviders": _MEMORY_PROVIDER_BLOCK}},
        f"/apps/{APP}/api/memory-provider/v1/put",
    )
    assert status == 403
    assert seen == {}


# ── group 2: a spelling the fence refuses on its own, for a reason this fix
#    does not touch (the ``..`` guard, or ``PurePosixPath`` normalizing ``/``
#    and a re-spelled exact match) -- never reaches the backend. ──

_QUIET_ALREADY_REFUSED = [
    "quiet%2F",  # decodes to "quiet/": already refused (PurePosixPath drops the trailing slash)
    "quiet%2Fextra",  # decodes to "quiet/extra": already refused (a path under the route)
    "%71uiet",  # decodes to "quiet" (q = %71): already refused (an exact match, re-spelled)
    "qu%69et",  # decodes to "quiet" (i = %69): already refused, same reason
    "quiet/",  # a literal trailing slash: already refused, same normalization as quiet%2F
    "quiet%2E%2E",  # decodes to "quiet..": refused by the existing ".." guard, before either fence
]


@pytest.mark.asyncio
@pytest.mark.parametrize("spelling", _QUIET_ALREADY_REFUSED)
async def test_a_spelling_the_fence_already_refuses_still_never_reaches_the_backend(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, spelling: str
) -> None:
    status, seen, _audits = await _call_through_real_proxy(
        tmp_path,
        monkeypatch,
        {"contributes": {"waitingAsks": _WAITING_ASKS_BLOCK}},
        f"/apps/{APP}/api/{spelling}",
    )
    assert seen == {}, f"{spelling!r} reached the backend as {seen!r}"
    assert status in (400, 403), f"{spelling!r} got {status}, not a refusal"


_MEMORY_PROVIDER_ALREADY_REFUSED = [
    "memory-provider%2Fv1%2Fput",  # decodes to "memory-provider/v1/put": already refused
    "memory-provider//v1/put",  # an empty segment: already refused (PurePosixPath drops it)
    "memory-provider%2E%2E/v1/put",  # decodes to "memory-provider../v1/put": the ".." guard
    "memory-provider/v1/put?token=abc",  # a genuine query on the exact route: the query is
    # split off before match_info["path"] is built, so it never reaches the fence's own
    # comparison, and the route is refused exactly as its query-free spelling is.
]


@pytest.mark.asyncio
@pytest.mark.parametrize("spelling", _MEMORY_PROVIDER_ALREADY_REFUSED)
async def test_a_spelling_the_memory_provider_fence_already_refuses_still_never_reaches(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, spelling: str
) -> None:
    status, seen, _audits = await _call_through_real_proxy(
        tmp_path,
        monkeypatch,
        {"contributes": {"memoryProviders": _MEMORY_PROVIDER_BLOCK}},
        f"/apps/{APP}/api/{spelling}",
    )
    assert seen == {}, f"{spelling!r} reached the backend as {seen!r}"
    assert status in (400, 403), f"{spelling!r} got {status}, not a refusal"


# ── group 2b: a spelling whose decoded value differs from the declared route,
#    so the fence correctly does not refuse it (refusing it would be a false
#    positive on a genuinely different path). The risk sits entirely in the
#    backend's OWN router: reading the forwarded request line, it can land on
#    the bare fenced route anyway. ``request.path`` is a real backend's
#    single decode of what it received, with any literal (unescaped) ``?``
#    already split off as a query by its own HTTP parser -- exactly what an
#    exact-match route (``POST /api/quiet``) compares against. Each case
#    pins that this value is the one the fence judged, in full, never the
#    bare declared route. ──

_QUIET_BYPASS_SPELLINGS = [
    ("quiet%3Fx", "quiet?x"),  # a real backend's own router can see path "/api/quiet" alone
    ("quiet%23", "quiet#"),  # yarl can read the "#" as a fragment and drop it before the wire
    ("quiet%3fx", "quiet?x"),  # the same bypass, lower-case hex: decoding is case-insensitive
    ("quiet%09", "quiet\t"),  # yarl strips a tab from a URL even with encoded=True
    ("quiet%0D", "quiet\r"),  # the same, for a carriage return
]


@pytest.mark.asyncio
@pytest.mark.parametrize(("spelling", "fenced_value"), _QUIET_BYPASS_SPELLINGS)
async def test_a_spelling_that_bypassed_the_quiet_fence_now_reaches_as_the_fenced_value(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, spelling: str, fenced_value: str
) -> None:
    status, seen, _audits = await _call_through_real_proxy(
        tmp_path,
        monkeypatch,
        {"contributes": {"waitingAsks": _WAITING_ASKS_BLOCK}},
        f"/apps/{APP}/api/{spelling}",
    )
    assert status == 200
    assert (
        seen["path"] == f"/api/{fenced_value}"
    ), f"{spelling!r} reached the backend's own router as {seen['path']!r}"
    assert seen["path"] != "/api/quiet"


_MEMORY_PROVIDER_BYPASS_SPELLINGS = [
    ("memory-provider%3Fx/v1/put", "memory-provider?x/v1/put"),
    ("memory-provider%23/v1/put", "memory-provider#/v1/put"),
    ("memory-provider%09/v1/put", "memory-provider\t/v1/put"),
    ("memory-provider%0D/v1/put", "memory-provider\r/v1/put"),
]


@pytest.mark.asyncio
@pytest.mark.parametrize(("spelling", "fenced_value"), _MEMORY_PROVIDER_BYPASS_SPELLINGS)
async def test_a_spelling_that_bypassed_the_memory_provider_fence_now_reaches_as_judged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, spelling: str, fenced_value: str
) -> None:
    status, seen, _audits = await _call_through_real_proxy(
        tmp_path,
        monkeypatch,
        {"contributes": {"memoryProviders": _MEMORY_PROVIDER_BLOCK}},
        f"/apps/{APP}/api/{spelling}",
    )
    assert status == 200
    assert (
        seen["path"] == f"/api/{fenced_value}"
    ), f"{spelling!r} reached the backend's own router as {seen['path']!r}"
    assert seen["path"] != "/api/memory-provider/v1/put"
    assert seen["path"] != "/api/memory-provider"


@pytest.mark.asyncio
async def test_a_double_encoded_middle_segment_does_not_double_decode_into_the_route(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``qu%2569et`` decodes ONCE (the only decode aiohttp's router performs) to
    the seven characters ``qu%69et``: the fence sees a path that is not
    ``quiet`` and correctly does not refuse it. That decoded value still
    LOOKS like a valid percent-escape, so forwarding it unescaped would let a
    backend decoding its own request line once read ``%69`` as ``i`` and
    land on ``quiet`` anyway -- a bypass across the two hops, not the gateway
    decoding twice (it never does). Re-escaping the literal ``%`` before
    forwarding makes the backend's one decode reproduce ``qu%69et``, never
    ``quiet``.
    """
    status, seen, _audits = await _call_through_real_proxy(
        tmp_path,
        monkeypatch,
        {"contributes": {"waitingAsks": _WAITING_ASKS_BLOCK}},
        f"/apps/{APP}/api/qu%2569et",
    )
    assert status == 200
    assert seen["path"] == "/api/qu%69et", f"reached the backend's own router as {seen['path']!r}"
    assert seen["path"] != "/api/quiet"


@pytest.mark.asyncio
async def test_a_double_encoded_leading_segment_does_not_double_decode_into_the_route(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``%2571uiet`` decodes ONCE to ``%71uiet``: the fence sees a path that
    is something other than ``quiet``. Forwarded unescaped, a backend's own
    single decode would read ``%71`` as ``q`` and land on ``quiet`` anyway --
    the companion case to the one above, with the double-encoded byte at the
    START of the segment rather than inside it."""
    status, seen, _audits = await _call_through_real_proxy(
        tmp_path,
        monkeypatch,
        {"contributes": {"waitingAsks": _WAITING_ASKS_BLOCK}},
        f"/apps/{APP}/api/%2571uiet",
    )
    assert status == 200
    assert seen["path"] == "/api/%71uiet", f"reached the backend's own router as {seen['path']!r}"
    assert seen["path"] != "/api/quiet"


@pytest.mark.asyncio
async def test_a_double_encoded_dot_dot_does_not_decode_into_a_parent_segment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Pins the ``..`` guard (``if ".." in path``), a check separate from both
    route fences, which is why the app declares neither fence here.
    ``%252E%252E/x`` decodes ONCE to ``%2E%2E/x``: no literal dot, so the guard
    correctly does not fire. Forwarded unescaped, a backend's own single
    decode would read ``%2E%2E`` as ``..`` and receive ``/api/../x``, a parent
    segment the guard exists to keep out. Escaping the literal ``%`` makes
    that one decode reproduce ``%2E%2E/x``, the text the guard judged."""
    status, seen, _audits = await _call_through_real_proxy(
        tmp_path,
        monkeypatch,
        {},
        f"/apps/{APP}/api/%252E%252E/x",
    )
    assert status == 200
    assert seen["target"] == "/api/%252E%252E/x"
    assert seen["path"] == "/api/%2E%2E/x", f"reached the backend's own router as {seen['path']!r}"
    assert ".." not in seen["path"]


# ── group 3: a spelling that is NOT the declared route under any decoding.
#    It must keep reaching the backend, with the forwarded wire bytes changed
#    only where a character the fence read as plain data (";", a bare "%",
#    a space, a control character, "?", "#" or a backslash) would otherwise
#    be mis-read as a URL separator by a parser downstream -- those escape
#    by the same rule as the bypass spellings above, so a plain path with
#    none of them (group 4 below) is untouched byte for byte. ──


@pytest.mark.asyncio
async def test_a_path_the_fence_does_not_name_still_reaches_the_backend(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Letters keep their case: ``quote`` never touches ``A``-``Z``, so this
    reaches the backend byte for byte, same as group 4 below."""
    status, seen, _audits = await _call_through_real_proxy(
        tmp_path,
        monkeypatch,
        {"contributes": {"waitingAsks": _WAITING_ASKS_BLOCK}},
        f"/apps/{APP}/api/QUIET",
    )
    assert status == 200
    assert seen["target"] == "/api/QUIET"


@pytest.mark.asyncio
async def test_a_semicolon_in_the_path_still_reaches_the_backend_re_escaped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``;`` matters because some backends parse their own request path with
    something like ``urlparse(self.path).path``, which drops everything from
    a ``;`` in the last segment onward as "path parameters" -- a decades-old
    CGI convention: ``urlparse("/api/quiet;x").path == "/api/quiet"``. A
    gateway that forwarded ``quiet;x`` literally would hand such a backend
    the fenced route back, by the backend's own parsing convention, the same
    shape as the ``?``/``#`` bypass above. Escaping ``;`` here closes that
    without the gateway needing to know which convention any given backend
    follows."""
    status, seen, _audits = await _call_through_real_proxy(
        tmp_path,
        monkeypatch,
        {"contributes": {"waitingAsks": _WAITING_ASKS_BLOCK}},
        f"/apps/{APP}/api/quiet%3Btoken%3Dabc",
    )
    assert status == 200
    # ";" is escaped (it is not in the safe set); "=" is a kept sub-delim and
    # stays as the fence saw it. Either way the backend's own single decode
    # of this reads back to "quiet;token=abc" -- the text the fence judged.
    assert seen["target"] == "/api/quiet%3Btoken=abc"
    assert seen["path"] == "/api/quiet;token=abc"


@pytest.mark.asyncio
async def test_a_bare_percent_in_the_path_still_reaches_the_backend_re_escaped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    status, seen, _audits = await _call_through_real_proxy(
        tmp_path,
        monkeypatch,
        {"contributes": {"waitingAsks": _WAITING_ASKS_BLOCK}},
        f"/apps/{APP}/api/quiet%25",
    )
    assert status == 200
    assert seen["target"] == "/api/quiet%25"
    assert seen["path"] == "/api/quiet%"


@pytest.mark.asyncio
async def test_sub_delim_characters_in_the_path_reach_the_backend_unchanged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every character the escape's ``safe`` set keeps -- the path separator
    aside, RFC 3986's sub-delims except ``;``, plus ``:`` and ``@`` --
    arrives as the decoded path holds it, byte for byte what the base sent,
    so a backend's own URL carrying one of these in a path segment (a key, a
    tag, a mail-style address) is not forced through an unasked-for
    re-encoding."""
    segment = "a:b@c!d$e&f'g(h)i*j+k,l=m"
    status, seen, _audits = await _call_through_real_proxy(
        tmp_path,
        monkeypatch,
        {"contributes": {"waitingAsks": _WAITING_ASKS_BLOCK}},
        f"/apps/{APP}/api/{segment}",
    )
    assert status == 200
    assert seen["target"] == f"/api/{segment}"
    assert seen["path"] == f"/api/{segment}"


# ── group 4: what must not change at all -- a plain path and its query reach
#    the backend byte for byte, and the HMAC signature still verifies ──


@pytest.mark.asyncio
async def test_a_plain_path_and_query_still_reach_the_backend_unchanged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    status, seen, _audits = await _call_through_real_proxy(
        tmp_path,
        monkeypatch,
        {"contributes": {"waitingAsks": _WAITING_ASKS_BLOCK}},
        f"/apps/{APP}/api/resolve?path=%2Ftmp&q=a+b%20c",
    )
    assert status == 200
    assert seen["target"] == "/api/resolve?path=%2Ftmp&q=a+b%20c"


@pytest.mark.asyncio
async def test_a_multi_segment_path_still_reaches_the_backend_unchanged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    status, seen, _audits = await _call_through_real_proxy(
        tmp_path,
        monkeypatch,
        {"contributes": {"memoryProviders": _MEMORY_PROVIDER_BLOCK}},
        f"/apps/{APP}/api/resolve/v1/put",
    )
    assert status == 200
    assert seen["target"] == "/api/resolve/v1/put"
