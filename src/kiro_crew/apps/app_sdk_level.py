"""The App Kit seam level this gateway provides (adoption pins require a minimum).

Level 9 adds ``permissions.bots``: an app's backend reaches the Bots the owner ticks
for it with its app token. Level 10 adds the agent tool gate's fence on an installed
app's ``credentialMasks``, and ``permissions.chatLaunch``: an app's page opens the
person's chat it declares; and ``permissions.browserSites``: the app's own agent
browses the pages the owner approved without a card per step, and the page's
``useBrowserMedia`` controls that tab's media through ``POST /api/browser/media``.
``ctx.embed``'s batch members share level 10.
Level 11 adds the page's ``BrowserView``, ``useBrowserView`` and ``useBrowserCoords``:
the live view of the app's own chat slot, with take over and hand back, behind the
``app_browser_sdk`` preview; and the SDK's ``appWebOriginStatus``.
Level 12 adds ``permissions.kiroOperations``: ``POST /api/apps/<name>/kiro/<operation>``
and ``ctx.kiro_call`` call the Kiro operations the owner approved for the app, with
the person's Kiro sign-in, which never reaches the app; and the SDK's
``SessionChanges`` and ``DiffView``.
Level 13 adds ``/api/apps/<name>/browser-sites``: the app's browsing list with the
sites the owner added, which the app and its backend read, and the owner's edits to
it; and the SDK's ``useBrowserSites``, whose add asks the owner in the dashboard.
Level 14 adds backend SDK names, one batch: ``canonical_file_path``, the gateway's
file path gate (the UNC and link screens and the sensitive-path list, answered as the
canonical path or None); and ``vet_public_url``, ``UrlRejectedError`` and
``address_is_not_public``, the gateway's outbound public-address check for a URL, or
a resolved address, an app's backend fetches. Level 14 also adds ``sniff_raster_mime``
and ``RASTER_SNIFF_BYTES``: the gateway's own raster sniffer, by reference. Level 14
also adds the descriptor-pinned path walk and copy: ``supports_pinned_walk``,
``is_reparse_point``, ``pin_parent``, ``copy_file_pinned``, ``fd_real_path`` and
``PinnedPathRefusal``.

Level 15 adds ``permissions.browserRecipes``: fixed clicks on CSS selectors the gateway
runs on the app's own agent's tab, through ``POST /api/browser/media`` (``action:
"recipe"``, the SDK's ``useBrowserMedia().runRecipe``) and, for a ``watch`` recipe, by
itself while the app's media plays; and the SDK's ``isStatusRow``, the chat's verdict
on a row the gateway wrote.
Level 16 adds the SDK's ``useKeepAlive``: a routed page stays mounted, hidden, while
the app says it is busy, and the dashboard names it on every page with Open and Stop.

Level 17 adds backend SDK names, one batch: ``iter_credential_matches`` and
``CREDENTIAL_PLACEHOLDER``, the gateway's credential scan over text an app holds and
the text its redactor writes; ``contains_exfiltration_url``, its exfiltration-URL
check, answered as a bool; ``DENIED_ROOT_PARTS``, the credential directory names
refused at any depth of a picked folder; ``minimal_env``, the location-hints-only
environment; ``git_hook_disable_args``, ``git_hook_disable_args_async`` and
``GitHookScanError``, the overrides that turn off a repository's config-defined git
hooks, listed by a sandboxed git; ``max_output_bytes`` on ``run_sandboxed_async`` with
``OutputLimitExceeded``; and ``record_or_raise`` on the audit writer (``ctx.audit``
and ``audit_log``), the fail-closed row, written only under the name the gateway
gave the app.

Level 18 adds backend SDK names, one batch: ``trusted_git_bin``,
``trusted_system_bin``, ``uv_executable`` and ``nvm_version_bin_dirs``, the gateway's
own lookups for the tools it runs; ``agent_template_host_values``, the values it
renders for the agent-template placeholders that name no app;
``address_covers_loopback``, the bind-address predicate; and ``extra_hidden_dirs`` on
the spawn names, more paths hidden from a child and nothing lifted.
Level 19 adds the page's ``FileTree``: the dashboard's project file tree, behind the
app's declared ``/api/project/tree``.

Level 20 adds the verified download: ``ctx.verified_download`` in-process and the
backend SDK's ``verified_download`` and ``VerifiedDownloadError`` in a spawned backend.
One https file, pinned by its sha256 and exact size, into the app's own data
directory, with one fetch per destination folder at a time.

Levels 21 to 38 are this build's own seams, numbered after the ones above.
Level 21 adds ``POST /api/apps/<app>/status-changed`` and
the SDK's ``useAppStatusRefresh``: an app has the owner's windows re-read its own
status routes at once. Level 22 adds the session-control open: a link-preview card's
``card.openSessionControl``, a status target's ``sessionControl``, the SDK's
``useSessionControlRequest``, and the ``opened`` answer to a card's open. Level 23
adds ``permissions.openFiles`` and the SDK's ``useOpenFile``: an app's UI opens a
local file in the default app on a click. Level 24 adds the SDK's
``useSessionControlJump``: a session control scrolls its own chat to one of its
messages, with the Back pill. Level 25 adds a session control's ``keys``: a key,
changeable in Settings → Shortcuts → Apps, opens its box in the chat on screen, and
the box reads the key's ``arg`` with ``via: 'key'``. Level 26 adds a session control
status answer's ``replyChips``: an app supplies the strings of Crew's reply chips for
one chat. Level 27 adds a session control's ``dock`` and ``stayOpen``: its box opens in
the composer dock, between the chat and the message box, and may stay open while the
person reads and clicks the chat. Level 28 adds the SDK's ``useSessionControlGo``: on a
click in its box, a session control opens its own box in another chat, with a request
the box reads as ``via: 'control'``. Level 29 adds a session control's
``composerInsert`` and the SDK's ``useInsertIntoComposer``: a docked box puts text in
its chat's message box at the caret, beside the draft, and reads nothing back but
whether it went in. Level 30 adds a session control key's ``keepOpen``: each press on
the open box hands it the key's ``arg`` again, as a new request, and never closes it.
Level 31 adds a link-preview card's ``card.step``: a pinned card moves to another of
its provider's labels in the same chat, which the chat brings into view, and the
chat's live region says the app's line.
Level 32 adds a link-preview provider's ``answering`` and a pinned card's
``card.answering``: on the person's press the card puts its chat into the answering
mode, where Crew draws the answer line and holds the keys; the card hands over the
message text, and the person's Shift+Enter, received by Crew, sends it once as
their message and ends the mode.
Level 33 lets the card whose answering mode is on move while the person answers:
right after Crew tells it their Enter (``kept``), a declared ``key`` or a
``button``, one ``card.step`` or ``card.jumpTo`` counts as their press, though
focus is in Crew's line.
Level 34 adds the answering setup's ``question``, the card's own key for the
question it is at: Crew keeps the words the person kept in its line under that
key, and the words they typed there and had not kept, and shows them in the
line again when the card comes back to it.
Level 36 adds the answering setup's ``last`` and a hand's ``left``: the card says
when the question it is at is the last open one, and with each handed message how
many waiting questions are still open. The person's own Enter there keeps the
answer and sends every kept answer as one message; no message of the card sends.
Level 35 is not this seam's: another open change holds that number.
Level 37 adds a hand's ``answers``: each kept answer's label and words, from which
Crew draws a small mark after the label, "kept", "Sending…", and the label dimmed
with "You: <words>" once sent. Crew keeps only the entries whose words the message
to be sent holds; an older Crew ignores the field.
Level 38 adds a link-preview provider's ``block``: its clicked card stands in the
chat under its label's text (``show`` says ``placement: 'block'`` and ``width``),
the text after it moves down, and Crew's answering bar is drawn in the same block.
Level 39 lets a link-preview card open its own tab or session control on the
click's grant with no card on screen (a label with nothing to show), and adds the
unpin's ``keepOpen``: ``card.pin(false, { keepOpen: true })`` lets a block pinned
during its click's show go back to being that click's card instead of closing.
Level 40 adds the answering mode's ``unconfirmed`` on its ``ended`` event: with
``why: 'sent'``, ``unconfirmed: true`` says the answer to the send was lost, so the
message may or may not be in the chat and the card can keep its answers; a
confirmed send carries no such field, and an older Crew never sends it.
Level 41 adds the second form of a link-preview provider's ``block``, the string
``"desk"``: its clicked card stands as a block on a desk screen only (the desktop
form with a fine primary pointer) and floats elsewhere, as with no ``block``. A
Crew below level 41 refuses a manifest whose ``block`` is not a boolean ("block
must be true or false"), so an app that declares ``"desk"`` does not install or
update there.
"""

APP_SDK_LEVEL = 41
