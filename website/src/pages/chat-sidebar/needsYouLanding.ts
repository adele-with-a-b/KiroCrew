/** Opening a waiting chat at its ask. The row's click opens the chat as always;
 *  when the gateway named the transcript row the oldest ask sits on, the chat's
 *  own message jump (`sendAppNav`, the one a link-preview card and the pinned
 *  prompt use) then scrolls to that row and marks it. With no row id nothing more
 *  happens. */
import { sendAppNav } from '../../linkPreview/linkPreviewNav'
import type { MessageRef } from '../../linkPreview/linkPreviewProtocol'
import type { NeedsYou } from '../../types'

/** How many frames the jump is offered for: the chat page takes it once the
 *  opened chat is the one on screen, a few renders after the switch. */
export const LANDING_TRIES = 120

type Schedule = (fn: () => void) => void
const nextFrame: Schedule = fn => { requestAnimationFrame(fn) }

function offerJump(slot: string, target: MessageRef, schedule: Schedule): void {
  let tries = 0
  const attempt = () => {
    if (sendAppNav({ kind: 'jump', slot, target }) === true) return
    tries += 1
    if (tries < LANDING_TRIES) schedule(attempt)
  }
  schedule(attempt)
}

export function landOnAsk(slot: string, needs: NeedsYou | null, schedule: Schedule = nextFrame): void {
  if (!needs?.row_id) return
  offerJump(slot, { id: needs.row_id, ts: needs.oldest_ts ? new Date(needs.oldest_ts * 1000).toISOString() : '' }, schedule)
}

/** Open a needs-you note's own link (`/chat?sid=<slot>&msg=<ask start>&mid=<row>`,
 *  `dashboard/needs_you_notes.py` `_link`) with `open`, the window's in-app
 *  link opener, then offer the opened chat the same jump to the ask's row. A
 *  link that names no row only opens the chat. A Bot thread's link
 *  (`/members?member=<Bot>&msg=&mid=`) names no `sid`: the Members page lands
 *  its own pane on the row (`pages/members/threadLinkLanding.ts`). */
export function landOnAskLink(url: string, open: (path: string) => void, schedule: Schedule = nextFrame): void {
  open(url)
  let params: URLSearchParams
  try {
    params = new URL(url, 'http://local.invalid').searchParams
  } catch {
    return
  }
  const slot = params.get('sid')
  const id = params.get('mid')
  if (!slot || !id) return
  offerJump(slot, { id, ts: params.get('msg') ?? '' }, schedule)
}
