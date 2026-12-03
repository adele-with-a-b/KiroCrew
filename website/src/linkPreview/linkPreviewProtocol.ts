/**
 * The message protocol between the dashboard and a link-preview frame.
 *
 * An app's card runs in an app frame (`apps/app_frame.py`): `sandbox="allow-scripts"`
 * with no `allow-same-origin`, so its origin is opaque and `postMessage` is the
 * only channel. What every app frame shares (the tag, the rate bound) is in
 * `appFrame/frameProtocol.ts`.
 *
 * Dashboard to frame (the frame's bootstrap turns these into provider calls):
 *
 * - `init { capability, theme }` once the frame has loaded
 * - `capability { capability }` a renewed capability for `ctx.fetch`
 * - `show { invocation, url? | text?, rect, theme, modifiers, trigger, placement?, sessionKey?, message? }`
 *   the hovered link or text, where it is, the modifier keys held when the hover
 *   began, how the card was asked for (`hover`, a mouse `click`, a touch `tap`),
 *   and which side of the link the card is put on (`above` or `below`; absent in
 *   overlay mode). For a provider that declares `block`, a click, a tap or a
 *   step in a chat that can hold one says `placement: 'block'` and `width`: the
 *   card stands under the label's block of text, as wide as Crew says, and
 *   reports only its height.
 *   For an app the owner approved for `sessionKey`: the chat and the message
 *   (`{ ts, id? }`) the link or text sits in.
 *   `invocation` numbers the shows of one frame; a card message (`open`, `close`,
 *   `resize`, `pin`, `drag`, `dock`) carries the one it answers, and one for an
 *   older show is dropped.
 * - `placement { invocation, placement }` the latest show's card was moved to the
 *   other side of its link (its own `resize`, or the window's).
 * - `opened { request, ok, reason? }` the answer to an `openPanelTab` or
 *   `openSessionControl` that carried a `request` number: opened, or refused
 *   with an `OpenRefusal` (`linkPreviewNav.ts`).
 * - `leave`, `hide { reason }`, `theme { theme }`, `dispose`
 * - `key { key, code, shift }` a key pressed in the dashboard while a card shows,
 *   so a card's own shortcuts work without a click into it first. Never while
 *   the dashboard's focus is in a text field, and never with Ctrl, Alt or Meta.
 *
 * Frame to dashboard (read by `readFrameMessage`, which drops anything else):
 *
 * - `ready`, `failed { message }` the module activated, or did not
 * - `open`, `close` show or hide this frame
 * - `resize { width, height }` the card's size; the dashboard clamps it
 * - `pin { pinned, keepOpen? }` a pinned card stays when the pointer leaves or the
 *   chat scrolls. `keepOpen: true` on an unpin lets a block go without closing it
 *   (`FrameHost`'s `pin`); read only as exactly `true`, and only on an unpin.
 * - `drag { dx, dy }` move the card by this much
 * - `dock { edge }` stick the card to the left or right edge, or `null` to undock
 * - `textPatternsOff { ids }`, `escape`, `capabilityExpired`
 * - `openPanelTab { invocation, tab, payload }` open this app's own side-panel tab
 *   `tab` (a `contributes.panelTabs[].id`) in the chat that show came from, and hand
 *   the tab `payload` (`usePanelTabRequest`). Only for an app approved for
 *   `sessionKey` (the tab is told its chat), while that chat is on screen, right
 *   after the person's click in the card, or once, within `CLICK_GRANT_MS`, for
 *   the show a click or tap on the link made while its card is up.
 * - `openSessionControl { invocation, control, payload, request? }` open this
 *   app's own session control `control` (a `contributes.sessionControls[].id`):
 *   its chip's popover under the message box of the chat that show came from,
 *   handing it `payload` (`useSessionControlRequest`). The same rules as
 *   `openPanelTab`, and the same click grant: one click on a link opens ONE
 *   target, a tab or a control, never both. A payload over
 *   `MAX_OPEN_PAYLOAD_BYTES` is answered `too_large`.
 *   For both opens any tab or control id up to 128 characters is read, so the
 *   chat page answers a wrong one `not_declared` (the bootstrap answers an
 *   empty, longer or non-string one so without sending it).
 * - `jump { invocation, ts, id? }` scroll the chat that show came from to one of its
 *   messages and light it, with a Back pill. Only for an app approved for
 *   `sessionKey`, while that chat is on screen, right after a click in the card.
 * - `step { invocation, ts, id?, text, line?, request? }` move this PINNED card to
 *   another of this provider's labels in the same chat: the span whose text is
 *   `text` in message `{ ts, id? }`, paged in and scrolled into view when it is
 *   far up. The card is shown again there (a new `show`, `trigger: 'step'`), and
 *   `line`, the app's own words, is spoken by the transcript's live region. The
 *   same rules as `jump`, and the card must be pinned. Answered `stepped`.
 *
 * Dashboard to frame, for a step: `stepped { request, ok, reason? }`, with a
 * `StepRefusal` when it did not land.
 * - `answering { op, ... }` the answering mode (`answering/answeringProtocol.ts`):
 *   enter or leave it, change what it shows, hand over the message text. Never a
 *   send: only the person's press on Crew's page sends.
 * - `regions { rects }` overlay mode, for a provider that manages several windows
 *   of its own (pinned cards, a dock, dialogs): the frame covers the viewport and
 *   is clipped to these rects, so everywhere else the page stays clickable. Its
 *   first `regions` puts the frame in this mode; `open`, `close`, `resize`, `pin`,
 *   `drag` and `dock` are then ignored, since the provider moves its own windows.
 *
 * A message larger than `MAX_MESSAGE_BYTES`, or past a frame's burst allowance
 * (`BURST_CAPACITY`, refilled at `BURST_PER_SECOND`), is dropped unread.
 *
 * The dashboard positions and sizes the frame. Nothing the frame says reaches the
 * dashboard's DOM: a message only moves, sizes, clips, shows or hides that one
 * iframe, opens that app's own tab, or scrolls the chat its show came from.
 *
 * @module linkPreview/linkPreviewProtocol
 */

import { displaySafe, finite, readTagged, tagged } from '../appFrame/frameProtocol'
import type { OpenRefusal } from './linkPreviewNav'
import { readAnsweringMessage, type AnsweringEvent, type AnsweringMessage, type AnsweringRefusal } from './answering/answeringProtocol'

export { BURST_CAPACITY, BURST_PER_SECOND, messageBytes } from '../appFrame/frameProtocol'

export interface AnchorRect {
  left: number
  top: number
  width: number
  height: number
}

export interface Modifiers {
  alt: boolean
  shift: boolean
  ctrl: boolean
  meta: boolean
}

/** One chat message: its `ts`, and its `mid` (`id`) when it has one. */
export interface MessageRef {
  ts: string
  id?: string
}

/** How a card was asked for: the hover delay ran out, a mouse click, a touch tap,
 *  or the card's own `step` moved it to this label. */
export type ShowTrigger = 'hover' | 'click' | 'tap' | 'step'

/** Why a card's `step` did not land:
 *  - `no_click`: no click or key in the card just before;
 *  - `not_shown`: the card is not showing, is an overlay, or the step is for an earlier show;
 *  - `not_pinned`: the card is not pinned (a step scrolls the chat, which closes an unpinned card);
 *  - `not_approved`: the owner did not approve this app for `sessionKey`;
 *  - `not_on_screen`: the chat is not the one on screen (another chat, split view);
 *  - `not_found`: the chat has no such message, or no such label of this provider in it;
 *  - `load_failed`: a page of older history failed to load;
 *  - `replaced`: a newer step (or another jump) took its place.
 *  The bootstrap adds `no_answer` when the host never answers. */
export type StepRefusal = 'no_click' | 'not_shown' | 'not_pinned' | 'not_approved' | 'not_on_screen' | 'not_found' | 'load_failed' | 'replaced'

/** Longest label text a step may name (a span's whole text), and longest spoken line. */
export const MAX_STEP_TEXT_CHARS = 128
export const MAX_STEP_LINE_CHARS = 160

/** Which side of its link the dashboard put the card on; `block`: under the
 *  label's block of text, in the chat itself (`linkPreviewBlock.ts`). */
export type Placement = 'above' | 'below' | 'block'

/** What one hover shows: a link's URL or a pattern's matched text, and, for an app
 *  the owner approved for it, the session key of the chat the message is in and
 *  that message. */
export type PreviewLink = {
  url?: string
  text?: string
  sessionKey?: string
  message?: MessageRef
}

export type ToFrame =
  | { type: 'init'; capability: string | null; theme: 'dark' | 'light' }
  | { type: 'capability'; capability: string | null }
  | ({ type: 'show'; invocation: number; rect: AnchorRect; theme: 'dark' | 'light'; modifiers?: Modifiers; trigger?: ShowTrigger; placement?: Placement; width?: number } & PreviewLink)
  | { type: 'leave' }
  | { type: 'hide'; reason: string }
  | { type: 'theme'; theme: 'dark' | 'light' }
  | { type: 'dispose' }
  | { type: 'key'; key: string; code: string; shift: boolean }
  | { type: 'placement'; invocation: number; placement: Placement }
  | { type: 'opened'; request: number; ok: boolean; reason?: OpenRefusal }
  | { type: 'stepped'; request: number; ok: boolean; reason?: StepRefusal }
  // The answering mode (`answering/answeringProtocol.ts`).
  | { type: 'answering'; event: AnsweringEvent }
  | { type: 'answered'; request: number; ok: boolean; reason?: AnsweringRefusal }

export type FromFrame =
  | { type: 'ready' }
  | { type: 'failed'; message: string }
  | { type: 'open'; invocation: number }
  | { type: 'close'; invocation: number }
  | { type: 'resize'; invocation: number; width: number; height: number }
  | { type: 'pin'; invocation: number; pinned: boolean; keepOpen?: true }
  | { type: 'drag'; invocation: number; dx: number; dy: number }
  | { type: 'dock'; invocation: number; edge: 'left' | 'right' | null }
  | { type: 'textPatternsOff'; ids: string[] }
  | { type: 'escape' }
  | { type: 'capabilityExpired' }
  | { type: 'regions'; rects: AnchorRect[] }
  | { type: 'openPanelTab'; invocation: number; tab: string; payload: unknown; request?: number }
  | { type: 'openSessionControl'; invocation: number; control: string; payload: unknown; request?: number }
  | { type: 'jump'; invocation: number; target: MessageRef }
  | { type: 'step'; invocation: number; target: MessageRef; text: string; line?: string; request?: number }
  | AnsweringMessage

/** Longest message `ts` or `mid` a frame may name, and longest tab or control id. */
const MAX_ID_CHARS = 128

/** A frame's tab or control id: any short string. The chat page compares it with
 *  the app's own declarations, so a wrong one is answered `not_declared`, never
 *  dropped unread. */
function readOpenId(raw: unknown): string | null {
  return typeof raw === 'string' && raw && raw.length <= MAX_ID_CHARS ? raw : null
}

/** A frame's `{ ts, id? }`, or null when `ts` is not a short string. */
export function readMessageRef(ts: unknown, id: unknown): MessageRef | null {
  if (typeof ts !== 'string' || !ts || ts.length > MAX_ID_CHARS) return null
  return typeof id === 'string' && id && id.length <= MAX_ID_CHARS ? { ts, id } : { ts }
}

/** A JSON copy of `value`, or undefined when it is not plain JSON. */
function jsonCopy(value: unknown): unknown {
  if (value === undefined) return null
  try {
    return JSON.parse(JSON.stringify(value)) as unknown
  } catch {
    return undefined
  }
}

/** `{ request }` when the frame numbered its open so it can be answered, else nothing. */
function requestOf(raw: unknown): { request?: number } {
  return typeof raw === 'number' && Number.isSafeInteger(raw) && raw >= 0 ? { request: raw } : {}
}

/** At most this many rects in one `regions` message; the rest are dropped. */
export const MAX_REGIONS = 32
/** Largest message a frame may send, as JSON text. */
export const MAX_MESSAGE_BYTES = 8192
/** The frame message in `data`, or null when it is not one this protocol defines. */
export function readFrameMessage(data: unknown): FromFrame | null {
  const m = readTagged(data)
  if (!m) return null
  const invocation = typeof m.invocation === 'number' && Number.isInteger(m.invocation) && m.invocation >= 0 ? m.invocation : -1
  switch (m.type) {
    case 'ready':
    case 'escape':
    case 'capabilityExpired':
      return { type: m.type }
    case 'open':
    case 'close':
      return { type: m.type, invocation }
    case 'failed':
      return { type: 'failed', message: typeof m.message === 'string' ? m.message.slice(0, 200) : '' }
    case 'resize':
      return { type: 'resize', invocation, width: finite(m.width), height: finite(m.height) }
    case 'pin':
      return { type: 'pin', invocation, pinned: m.pinned === true, ...(m.pinned !== true && m.keepOpen === true ? { keepOpen: true as const } : {}) }
    case 'drag':
      return { type: 'drag', invocation, dx: finite(m.dx), dy: finite(m.dy) }
    case 'dock':
      return { type: 'dock', invocation, edge: m.edge === 'left' || m.edge === 'right' ? m.edge : null }
    case 'textPatternsOff':
      return {
        type: 'textPatternsOff',
        ids: Array.isArray(m.ids) ? m.ids.filter((x): x is string => typeof x === 'string').slice(0, 64) : [],
      }
    case 'regions': {
      const raw = Array.isArray(m.rects) ? m.rects.slice(0, MAX_REGIONS) : []
      const rects: AnchorRect[] = []
      for (const r of raw) {
        if (!r || typeof r !== 'object') continue
        const q = r as Record<string, unknown>
        const rect = { left: finite(q.left), top: finite(q.top), width: finite(q.width), height: finite(q.height) }
        if (rect.width > 0 && rect.height > 0) rects.push(rect)
      }
      return { type: 'regions', rects }
    }
    case 'openPanelTab': {
      const tab = readOpenId(m.tab)
      const payload = tab === null ? undefined : jsonCopy(m.payload)
      return tab === null || payload === undefined ? null : { type: 'openPanelTab', invocation, tab, payload, ...requestOf(m.request) }
    }
    case 'openSessionControl': {
      const control = readOpenId(m.control)
      const payload = control === null ? undefined : jsonCopy(m.payload)
      return control === null || payload === undefined ? null : { type: 'openSessionControl', invocation, control, payload, ...requestOf(m.request) }
    }
    case 'jump': {
      const target = readMessageRef(m.ts, m.id)
      return target ? { type: 'jump', invocation, target } : null
    }
    case 'step': {
      const target = readMessageRef(m.ts, m.id)
      const text = typeof m.text === 'string' && m.text && m.text.length <= MAX_STEP_TEXT_CHARS ? m.text : null
      if (!target || text === null) return null
      // The spoken line is the app's own words, shown as nothing but speech: cleaned,
      // and dropped whole when blank or too long, never cut to say less than it did.
      const line = typeof m.line === 'string' ? displaySafe(m.line).trim() : ''
      const spoken = line && line.length <= MAX_STEP_LINE_CHARS ? { line } : {}
      return { type: 'step', invocation, target, text, ...spoken, ...requestOf(m.request) }
    }
    case 'answering':
      return readAnsweringMessage(m, invocation)
    default:
      return null
  }
}

export function toFrame(msg: ToFrame): Record<string, unknown> {
  return tagged(msg)
}
