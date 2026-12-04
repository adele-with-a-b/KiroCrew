"""``POST /api/sandbox-doc/file``: a widget frame whose page is an .html file on this machine.

A reply may name its widget page by path instead of carrying it::

    <mcwidget title="Votes" src="/absolute/path/page.html"></mcwidget>

The reply text, and so everything kept from it (chat history, summaries, memory,
search), holds the path only, and the artifact store holds nothing: an empty body
registers no widget artifact (``widget_artifacts.register_widgets``). The
dashboard builds the frame's shell exactly as for an inline widget
(``buildSrcdoc`` in ``website/src/lib/widgetSrcdoc.ts``: the wrapper, the theme
variables, the meta CSP and the host scripts), with :data:`FILE_PAGE_SLOT` where
the widget's html goes, and posts it with the path. This route reads the file,
puts its text in the slot and stashes the composed document through the same mint
as ``POST /api/sandbox-doc`` (:func:`sandbox_doc.stash_document`). The answer is
the frame URL only: the page's bytes go to the stash, which the frame's single
GET pops, and nowhere else. They are not answered to the dashboard, logged or
written.

The read is the file viewer's, by calling it: :func:`_open_checked`, the
envelope ``/api/file-raw`` and ``/api/file-html`` share (path validation and
its denylist, the sensitive-path check, a regular file only, no-follow open,
bounded read), so a hardening change to it lands here too. The route keeps the
viewer's owner gate and, at registration, its remote-chat guard. On top it is
stricter: an absolute path only, ``.html`` or ``.htm`` on the name asked for and
on the file opened (a link is resolved and judged by what it opens, the viewer's
rule), UTF-8 text with no NUL, at most the stash's own bound for page and shell
together, and the credential pass ``/api/file-html`` runs over a page.

The page's text is not parsed into the shell, it is placed in it: the HTML
parser reads it in the body, after the meta CSP and the host scripts that
precede the slot, and the response carries the stash's own CSP header. Markup
that breaks the host scripts after the slot (an unclosed ``<script>`` or
comment) breaks only its own frame: its height report, never the sandbox.

Every refusal carries a ``code`` the frame shows in words: ``missing``,
``not_allowed``, ``too_large``, ``not_page`` (and ``bad_shell`` / ``bad_body``
for a malformed request, which only a broken dashboard sends).
"""

from __future__ import annotations

import asyncio
import functools
import os

from aiohttp import web

from kiro_crew.dashboard.handlers import files as _files
from kiro_crew.dashboard.handlers import sandbox_doc as _sd

#: Where the page goes in the shell. The dashboard's ``FILE_PAGE_SLOT``
#: (``website/src/lib/widgetFileSource.ts``) is the same string.
FILE_PAGE_SLOT = "<!--mc-file-page-->"
_SLOT_BYTES = FILE_PAGE_SLOT.encode("ascii")

_TOOL = "widget_file_page"
_UTF8_BOM = b"\xef\xbb\xbf"

#: The open-and-check envelope's statuses, mapped onto this route's codes.
_ENVELOPE_CODES = {
    400: ("not_allowed", 403),  # path validation refused it (invalid, or its denylist)
    403: ("not_allowed", 403),  # the sensitive-path check, or a link at the last step
    404: ("missing", 404),  # nothing there, or not a regular file
    413: ("too_large", 413),
}
_WORDS = {
    "missing": "no page file at this path",
    "not_allowed": "the file viewer does not open this path",
    "too_large": "the page is too large to show",
    "not_page": "not an html page in UTF-8",
}


def _refuse(code: str, status: int, path: str = "", *, audit: bool = True) -> web.Response:
    if audit:
        _files._sel().log_tool_invocation(
            session_key="dashboard",
            tool_name=_TOOL,
            outcome="denied" if status != 404 else "not_found",
            resources=path,
            error=code,
        )
    return web.json_response({"error": _WORDS.get(code, code), "code": code}, status=status)


def _from_envelope(refusal: web.Response) -> web.Response:
    """The envelope's refusal (already audited) in this route's codes."""
    mapped = _ENVELOPE_CODES.get(refusal.status)
    if mapped is None:
        # file_busy (503) and read_failed (500) keep their own code: the frame
        # offers its retry for both.
        return refusal
    return _refuse(*mapped, audit=False)


async def api_sandbox_doc_from_file(request: web.Request) -> web.Response:
    """``POST /api/sandbox-doc/file`` ``{"path", "shell"}``: the frame URL for that page."""
    owner_denied = await _files.require_owner_dashboard_request(request, _TOOL)
    if owner_denied is not None:
        return owner_denied
    try:
        body = await request.json()
    except Exception:
        return _refuse("bad_body", 400, audit=False)
    if not isinstance(body, dict):
        return _refuse("bad_body", 400, audit=False)
    path, shell = body.get("path"), body.get("shell")
    if not isinstance(shell, str) or shell.count(FILE_PAGE_SLOT) != 1:
        return _refuse("bad_shell", 400, audit=False)
    if not isinstance(path, str) or not path or not os.path.isabs(path):
        return _refuse("not_allowed", 403, path if isinstance(path, str) else "")
    if not path.lower().endswith(_files._HTML_VIEW_EXTS):
        return _refuse("not_page", 415, path)
    # The viewer's HTML page route's own admission cap: the credential pass is
    # CPU-bound and shares its pool.
    if not _files._HTML_VIEW_IN_FLIGHT.acquire(blocking=False):
        return _files._probe_busy_response(resource=path, tool_name=_TOOL)
    try:
        return await _mint(request, path, shell)
    finally:
        _files._HTML_VIEW_IN_FLIGHT.release()


async def _mint(request: web.Request, path: str, shell: str) -> web.Response:
    """:func:`api_sandbox_doc_from_file` past its gates: read, check, redact, splice, stash."""
    try:
        opened = await _files._run_path_probe(
            functools.partial(
                _files._open_checked, path, tool_name=_TOOL, max_bytes=_sd._MAX_BYTES
            ),
            transfer=True,
            stall_path=path,
        )
    except _files._PathProbeBusy:
        return _files._probe_busy_response(resource=path, tool_name=_TOOL)
    if isinstance(opened, _files._OpenRefusal):
        return _from_envelope(opened.response)
    # The name checked above is the caller's; the file opened must be a page too.
    if not str(opened.path).lower().endswith(_files._HTML_VIEW_EXTS):
        return _refuse("not_page", 415, opened.path)
    data = opened.data.removeprefix(_UTF8_BOM)
    if b"\x00" in data[: _files._FILE_READ_SNIFF_BYTES]:
        return _refuse("not_page", 415, opened.path)
    try:
        data.decode("utf-8")
    except UnicodeDecodeError:
        return _refuse("not_page", 415, opened.path)
    redact_fn = await _files._html_page_redactor(request)
    chunks = await asyncio.get_running_loop().run_in_executor(
        _files._HTML_VIEW_RENDER_POOL, _files._redact_html_page, data, redact_fn
    )
    if chunks is None:
        return _refuse("too_large", 413, opened.path)
    try:
        head, tail = shell.encode("utf-8").split(_SLOT_BYTES)
    except (UnicodeEncodeError, ValueError):
        return _refuse("bad_shell", 400, audit=False)
    size = len(head) + sum(len(c) for c in chunks) + len(tail)
    if size > _sd._MAX_BYTES:
        return _refuse("too_large", 413, opened.path)
    doc = b"".join([head, *chunks, tail])
    answer = _sd.stash_document(doc, request.remote or "")
    if answer.status == 200:
        _files._sel().log_tool_invocation(
            session_key="dashboard", tool_name=_TOOL, outcome="success", resources=opened.path
        )
    return answer
