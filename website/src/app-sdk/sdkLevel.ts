/**
 * The App Kit seam level this dashboard provides. Mirrors
 * `src/kiro_crew/apps/app_sdk_level.py`; `test/test_app_sdk_level_mirror.py` pins
 * the two equal. An app bundle reads it (namespace import, feature-detected) to
 * tell an older host from one that has the seams it was built against. Level 9
 * adds `permissions.bots`: an app's backend reaches the Bots the owner ticks for it
 * with its app token. Level 10 opens a batch: the fence on an installed app's
 * `credentialMasks`, `permissions.chatLaunch`, and `permissions.browserSites` with the
 * page's `useBrowserMedia` (play, pause, seek and volume on the app's own agent's tab).
 * Level 11 adds `BrowserView`, `useBrowserView` and `useBrowserCoords`: the live view of
 * the app's own chat slot, with take over and hand back, behind `app_browser_sdk`; and
 * `appWebOriginStatus`. Level 12 adds `permissions.kiroOperations`: the gateway calls
 * the Kiro operations the owner approved for the app, with the person's Kiro sign-in;
 * and `SessionChanges` and `DiffView`. Level 13 adds `useBrowserSites`: the app's
 * browsing list (declared sites and the ones the owner added), and the owner's edits
 * through `/api/apps/<name>/browser-sites`, where adding a site asks the owner first.
 * Level 14 adds backend SDK names, one batch: `canonical_file_path`, the gateway's file
 * path gate (the UNC and link screens and the sensitive-path list, answered as the
 * canonical path or None); and `vet_public_url`, `UrlRejectedError` and
 * `address_is_not_public`, the gateway's outbound public-address check for a URL, or a
 * resolved address, an app's backend fetches.
 * Level 14 also adds `sniff_raster_mime` and `RASTER_SNIFF_BYTES`: the gateway's
 * raster sniffer, by reference.
 * Level 14 also adds the pinned path walk and copy (`pin_parent`,
 * `copy_file_pinned`); the dashboard gains nothing at that level.
 *
 * Level 15 adds `permissions.browserRecipes` and `useBrowserMedia().runRecipe`: fixed
 * clicks on selectors the gateway runs on the app's own agent's tab, no model asked;
 * and `isStatusRow`, the chat's verdict on a row the gateway wrote.
 * Level 16 adds `useKeepAlive`: a routed page stays mounted, hidden, while the app
 * says it is busy, and the dashboard names it on every page with Open and Stop.
 *
 * Level 17 adds a batch of backend SDK names (the credential scan and placeholder, the
 * exfiltration-URL check, the credential directory names, the minimal environment,
 * the git hook overrides, the output cap on `run_sandboxed_async` and the fail-closed
 * audit row); the dashboard gains nothing at that level.
 *
 * Level 18 adds a batch of backend SDK names (the trusted tool lookups, the host
 * agent-template values, the bind-address predicate and hidden paths on a sandboxed
 * spawn); the dashboard gains nothing at that level.
 * Level 19 adds `FileTree`: the dashboard's project file tree, behind the app's
 * declared `/api/project/tree`.
 *
 * Level 20 adds the backend's verified download (`ctx.verified_download` and the
 * backend SDK's `verified_download`); the dashboard gains nothing at that level.
 *
 * Level 21 adds `useAppStatusRefresh` and
 * `POST /api/apps/<app>/status-changed`: an app re-reads its own status chips and top-bar items at once.
 * Level 22 adds the session-control open: `card.openSessionControl`, a status target's
 * `sessionControl`, `useSessionControlRequest`, and the `opened` answer to a card's open.
 * Level 23 adds `permissions.openFiles` and `useOpenFile`: an app opens a local file on a click.
 * Level 24 adds `useSessionControlJump`: a session control scrolls its own chat to
 * one of its messages, with the Back pill.
 * Level 25 adds a session control's `keys`: a key, changeable in Settings →
 * Shortcuts → Apps, opens its box in the chat on screen with `via: 'key'`.
 * Level 26 adds a session control status answer's `replyChips`: an app supplies
 * the strings of Crew's reply chips for one chat.
 * Level 27 adds a session control's `dock` and `stayOpen`: its box opens in the
 * composer dock, above the message box, and may stay open while the chat is used.
 * Level 28 adds `useSessionControlGo`: on a click in its box, a session control
 * opens its own box in another chat, read there with `via: 'control'`.
 * Level 29 adds a session control's `composerInsert` and `useInsertIntoComposer`:
 * a docked box puts text in its chat's message box at the caret, and reads
 * nothing back but whether it went in.
 * Level 30 adds a session control key's `keepOpen`: each press on the open box
 * hands it the key's `arg` again, as a new request, and never closes it.
 * Level 31 adds a link-preview card's `card.step`: a pinned card moves to another
 * of its provider's labels in the same chat, which the chat brings into view, and
 * the chat's live region says the app's line.
 * Level 32 adds a link-preview provider's `answering` and a pinned card's
 * `card.answering`: on the person's press the card puts its chat into the
 * answering mode, where Crew draws the answer line and holds the keys; the card
 * hands over the message text, and the person's Shift+Enter, received by Crew,
 * sends it once as their message and ends the mode.
 * Level 33 lets the card whose answering mode is on move while the person answers:
 * right after Crew tells it their Enter (`kept`), a declared `key` or a `button`,
 * one `card.step` or `card.jumpTo` counts as their press, though focus is in
 * Crew's line.
 * Level 34 adds the answering setup's `question`, the card's own key for the
 * question it is at: Crew keeps the words the person kept in its line under that
 * key, and the words they typed there and had not kept, and shows them in the
 * line again when the card comes back to it.
 * Level 36 adds the answering setup's `last` and a hand's `left`: the card says
 * when the question it is at is the last open one, and with each handed message
 * how many waiting questions are still open. The person's own Enter there keeps
 * the answer and sends every kept answer as one message; no message of the card
 * sends. Level 35 is not this seam's: another open change holds that number.
 * Level 37 adds a hand's `answers`: each kept answer's label and words, from
 * which Crew draws a small mark after the label, "kept", "Sending…", and the
 * label dimmed with "You: <words>" once sent. Crew keeps only the entries whose
 * words the message to be sent holds; an older Crew ignores the field.
 * Level 38 adds a link-preview provider's `block`: its clicked card stands in the
 * chat under its label's text (`show` says `placement: 'block'` and `width`), the
 * text after it moves down, and Crew's answering bar is drawn in the same block.
 * Level 39 lets a link-preview card open its own tab or session control on the
 * click's grant with no card on screen (a label with nothing to show), and adds
 * the unpin's `keepOpen`: `card.pin(false, { keepOpen: true })` lets a block pinned
 * during its click's show go back to being that click's card instead of closing.
 * Level 40 adds the answering mode's `unconfirmed` on its `ended` event: with
 * `why: 'sent'`, `unconfirmed: true` says the answer to the send was lost, so the
 * message may or may not be in the chat and the card can keep its answers; a
 * confirmed send carries no such field, and an older Crew never sends it.
 * Level 41 adds the second form of a link-preview provider's `block`, the string
 * `"desk"`: its clicked card stands as a block on a desk screen only (the desktop
 * form with a fine primary pointer) and floats elsewhere, as with no `block`. A
 * Crew below level 41 refuses a manifest whose `block` is not a boolean ("block
 * must be true or false"), so an app that declares `"desk"` does not install or
 * update there.
 */
export const APP_SDK_LEVEL = 41
