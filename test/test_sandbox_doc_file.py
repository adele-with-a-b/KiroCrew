"""``POST /api/sandbox-doc/file``: a widget frame whose page is an .html file on this machine.

A reply names the page by path (``<mcwidget title="..." src="/abs/page.html"></mcwidget>``)
so the page's text is never chat text. The dashboard posts the frame's shell (built as
for any widget, with the slot where the page goes) and the path; the gateway reads the
file through the file viewer's own checks, puts its text in the slot and stashes the
document through the frame mint. These rows pin that the read is the viewer's
(``_open_checked``, called, not copied), that it is stricter on top (absolute, ``.html``
or ``.htm``, UTF-8, the mint's size bound), that every refusal carries a ``code`` the
frame words, and that the page's bytes reach the stash and no answer.
"""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from dashboard_owner_helpers import as_owner

from kiro_crew.dashboard import token_auth_paths
from kiro_crew.dashboard.handlers import files as files_mod
from kiro_crew.dashboard.handlers import sandbox_doc as sd
from kiro_crew.dashboard.handlers import sandbox_doc_file as sdf
from kiro_crew.security import redaction_switch
from kiro_crew.testing.synthetic_credentials import github_classic

#: A page only this file writes: the word is what the rows look for in answers.
_MARKER = "zephyrine-quoll"
_PAGE = f'<h1>Votes</h1><p>{_MARKER}</p><button data-action="send">Send</button>'


def _shell(slot: str = sdf.FILE_PAGE_SLOT) -> str:
    return (
        '<!DOCTYPE html><html><head><meta http-equiv="Content-Security-Policy" '
        "content=\"default-src 'self'\"></head><body><script>/*before*/</script>"
        f"{slot}<script>/*after*/</script></body></html>"
    )


def _app() -> web.Application:
    app = web.Application()
    sd.register_sandbox_doc_routes(app)
    return as_owner(app)


@pytest.fixture(autouse=True)
def _clean_stash():
    with sd._lock:
        sd._stash.clear()
    yield
    with sd._lock:
        sd._stash.clear()


@pytest.fixture
def mock_sel():
    with patch("kiro_crew.sel.sel") as m:
        m.return_value = MagicMock()
        yield m.return_value


@pytest.fixture
def redaction_on(_floor_monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    _floor_monkeypatch.setattr(redaction_switch, "_path", lambda: tmp_path / "redaction.json")
    _floor_monkeypatch.setattr(redaction_switch, "DEFAULT_REDACTION_ENABLED", True)


async def _post(path, shell: str | None = None, headers: dict | None = None):
    body = {"path": str(path), "shell": _shell() if shell is None else shell}
    async with TestClient(TestServer(_app())) as client:
        resp = await client.post("/api/sandbox-doc/file", json=body, headers=headers or {})
        return resp.status, await resp.read()


def _stashed() -> list[bytes]:
    with sd._lock:
        return [raw for _exp, raw in sd._stash.values()]


@pytest.mark.asyncio
async def test_the_page_goes_into_the_slot_and_only_the_url_comes_back(tmp_path, mock_sel):
    f = tmp_path / "votes.html"
    f.write_text(_PAGE, encoding="utf-8")
    status, raw = await _post(f)
    assert status == 200, raw
    body = json.loads(raw)
    assert set(body) == {"url"}
    assert body["url"].startswith(sd.SANDBOX_DOC_PREFIX)
    assert _MARKER.encode() not in raw, "the page's text came back to the dashboard"
    [doc] = _stashed()
    text = doc.decode("utf-8")
    assert sdf.FILE_PAGE_SLOT not in text
    assert text.index("/*before*/") < text.index(_MARKER) < text.index("/*after*/")
    assert text.startswith(_shell().split(sdf.FILE_PAGE_SLOT)[0])


@pytest.mark.asyncio
async def test_the_minted_url_names_the_stashed_document(tmp_path, mock_sel):
    f = tmp_path / "votes.htm"
    f.write_text(_PAGE, encoding="utf-8")
    status, raw = await _post(f)
    assert status == 200, raw
    doc_id = json.loads(raw)["url"][len(sd.SANDBOX_DOC_PREFIX) :].split("/")[0]
    with sd._lock:
        assert doc_id in sd._stash


@pytest.mark.asyncio
async def test_a_missing_file_is_refused_as_missing(tmp_path, mock_sel):
    status, raw = await _post(tmp_path / "gone.html")
    assert status == 404
    assert json.loads(raw)["code"] == "missing"
    assert _stashed() == []


@pytest.mark.asyncio
async def test_a_directory_is_not_a_page_file(tmp_path, mock_sel):
    d = tmp_path / "folder.html"
    d.mkdir()
    status, raw = await _post(d)
    assert status == 404
    assert json.loads(raw)["code"] == "missing"
    assert _stashed() == []


@pytest.mark.asyncio
async def test_a_relative_path_is_refused_before_any_read(tmp_path, mock_sel):
    with patch.object(files_mod, "_open_checked") as opened:
        status, raw = await _post("pages/votes.html")
    assert status == 403
    assert json.loads(raw)["code"] == "not_allowed"
    opened.assert_not_called()


@pytest.mark.asyncio
async def test_the_read_is_the_file_viewers_own_envelope(tmp_path, mock_sel):
    """Called, not copied: a patch of the viewer's ``_open_checked`` is what runs."""
    f = tmp_path / "votes.html"
    f.write_text(_PAGE, encoding="utf-8")
    real = files_mod._open_checked
    with patch.object(files_mod, "_open_checked", side_effect=real) as opened:
        status, _ = await _post(f)
    assert status == 200
    opened.assert_called_once()
    assert opened.call_args.args[0] == str(f)
    assert opened.call_args.kwargs["max_bytes"] == sd._MAX_BYTES


@pytest.mark.asyncio
async def test_a_path_the_file_viewer_refuses_is_refused_here(tmp_path, mock_sel):
    f = tmp_path / "votes.html"
    f.write_text(_PAGE, encoding="utf-8")
    with patch.object(files_mod, "is_sensitive_path", return_value=True):
        status, raw = await _post(f)
    assert status == 403
    assert json.loads(raw)["code"] == "not_allowed"
    assert _MARKER.encode() not in raw
    assert _stashed() == []


@pytest.mark.asyncio
async def test_a_path_validation_refuses_is_refused_here(tmp_path, mock_sel):
    f = tmp_path / "votes.html"
    f.write_text(_PAGE, encoding="utf-8")
    with patch("kiro_crew.hooks.validate_file_path", return_value=None):
        status, raw = await _post(f)
    assert status == 403
    assert json.loads(raw)["code"] == "not_allowed"
    assert _stashed() == []


@pytest.mark.asyncio
async def test_a_link_named_html_to_a_file_that_is_not_is_refused(tmp_path, mock_sel):
    """The viewer resolves the link and checks what it opens: so does this read."""
    target = tmp_path / "notes.txt"
    target.write_text(_PAGE, encoding="utf-8")
    link = tmp_path / "votes.html"
    link.symlink_to(target)
    status, raw = await _post(link)
    assert status == 415
    assert json.loads(raw)["code"] == "not_page"
    assert _stashed() == []


@pytest.mark.asyncio
async def test_a_file_that_is_not_html_is_refused_before_it_is_read(tmp_path, mock_sel):
    f = tmp_path / "votes.txt"
    f.write_text(_PAGE, encoding="utf-8")
    with patch.object(files_mod, "_open_checked") as opened:
        status, raw = await _post(f)
    assert status == 415
    assert json.loads(raw)["code"] == "not_page"
    opened.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "data",
    [b"<p>caf\xe9</p>", b"<\x00p\x00>\x00"],
    ids=["latin-1", "utf-16"],
)
async def test_a_page_that_is_not_utf8_text_is_refused(tmp_path, mock_sel, data):
    f = tmp_path / "votes.html"
    f.write_bytes(data)
    status, raw = await _post(f)
    assert status == 415
    assert json.loads(raw)["code"] == "not_page"
    assert _stashed() == []


@pytest.mark.asyncio
async def test_a_page_over_the_mint_bound_is_refused_as_too_large(tmp_path, mock_sel, monkeypatch):
    monkeypatch.setattr(sd, "_MAX_BYTES", 400)
    f = tmp_path / "votes.html"
    f.write_text("<p>" + "x" * 500 + "</p>", encoding="utf-8")
    status, raw = await _post(f)
    assert status == 413
    assert json.loads(raw)["code"] == "too_large"
    assert _stashed() == []


@pytest.mark.asyncio
async def test_page_and_shell_together_over_the_bound_are_too_large(
    tmp_path, mock_sel, monkeypatch
):
    monkeypatch.setattr(sd, "_MAX_BYTES", len(_shell()) + 40)
    f = tmp_path / "votes.html"
    f.write_text("<p>" + "x" * 60 + "</p>", encoding="utf-8")
    status, raw = await _post(f)
    assert status == 413
    assert json.loads(raw)["code"] == "too_large"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "shell",
    ["<html><body>no slot</body></html>", _shell(sdf.FILE_PAGE_SLOT * 2), ""],
    ids=["no-slot", "two-slots", "empty"],
)
async def test_a_shell_without_exactly_one_slot_is_refused(tmp_path, mock_sel, shell):
    f = tmp_path / "votes.html"
    f.write_text(_PAGE, encoding="utf-8")
    status, raw = await _post(f, shell=shell)
    assert status == 400
    assert json.loads(raw)["code"] == "bad_shell"
    assert _stashed() == []


@pytest.mark.asyncio
async def test_a_credential_in_the_page_is_redacted_as_the_viewer_redacts(
    tmp_path, mock_sel, redaction_on
):
    token = github_classic(seed=31)
    f = tmp_path / "votes.html"
    f.write_text(f"<p>{_MARKER}</p><p>{token}</p>", encoding="utf-8")
    status, _ = await _post(f)
    assert status == 200
    [doc] = _stashed()
    assert token.encode() not in doc
    assert _MARKER.encode() in doc


@pytest.mark.asyncio
async def test_the_owner_gate_runs_before_the_read(tmp_path, mock_sel):
    f = tmp_path / "votes.html"
    f.write_text(_PAGE, encoding="utf-8")
    refusal = web.json_response({"error": "owner only"}, status=403)

    async def _refuse(_request, _tool):
        return refusal

    with (
        patch.object(files_mod, "require_owner_dashboard_request", side_effect=_refuse),
        patch.object(files_mod, "_open_checked") as opened,
    ):
        status, _ = await _post(f)
    assert status == 403
    opened.assert_not_called()


def test_the_route_needs_the_signed_in_session() -> None:
    """Not on the auth bypass list: only the minted ``/sandbox-doc/`` URL is token-gated."""
    path = "/api/sandbox-doc/file"
    assert not any(path.startswith(p) for p in token_auth_paths._BYPASS_PREFIXES)
    assert path not in token_auth_paths._BYPASS_EXACT
    assert not token_auth_paths._exact_method_bypass(path, "POST")


def test_the_route_is_registered_beside_the_mint() -> None:
    app = web.Application()
    sd.register_sandbox_doc_routes(app)
    routes = {(r.method, r.resource.canonical) for r in app.router.routes() if r.resource}
    assert ("POST", "/api/sandbox-doc/file") in routes
    assert ("POST", "/api/sandbox-doc") in routes
