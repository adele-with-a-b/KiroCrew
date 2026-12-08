/**
 * The page that draws a Bot's thread, for each road that opens one from outside
 * it: the bell note's buttons (`NotificationDetailPanel`) and a go, a status
 * item's or an app's session control's in another chat (`lib/statusGo`). The
 * chat page does not draw a Bot's thread; the Members page with that Bot
 * selected does, as the thread's sidebar row opens it.
 *
 * @module lib/memberThreadPage
 */
import { isMemberThreadSlot } from '../hooks/unreadOnAttention'

/** A Members page link's message keys: the thread lands on that message
 *  (`pages/members/threadLinkLanding`). The chat page's deep-link keys, which a
 *  Bot thread's needs-you note carries too (`_link` in `dashboard/needs_you_notes.py`). */
export const THREAD_MSG_PARAM = 'msg'
export const THREAD_MID_PARAM = 'mid'

/** The Members page that shows a mate thread, or null for any other session.
 *  The open slot's `agent` names the mate, and an open thread without one opens
 *  the bare Members page. Once the thread has closed, `member` (a note's) names
 *  the mate, and without one this is null. */
export function memberThreadPage(
  slotKey: string | undefined,
  openSlot: { agent?: string } | null | undefined,
  member: { name: string } | null,
  slots: ReadonlyArray<{ key: string; mode?: string }>,
): string | null {
  if (!slotKey || !isMemberThreadSlot(slotKey, slots)) return null
  const name = openSlot ? openSlot.agent : member?.name
  if (name) return `/members?member=${encodeURIComponent(name)}`
  return openSlot ? '/members' : null
}

const BASE = 'http://host.invalid'

/**
 * `page` at the message `link` names, when `link` opens the same Bot's thread on
 * the same page (a needs-you note's own link, the address its link button
 * opens): the thread then lands at that message, read the way that link is
 * read. Otherwise `page` unchanged, which opens the thread as before.
 */
export function threadPageAtMessage(page: string, link: string | null | undefined): string {
  if (!link) return page
  let at: URL
  let to: URL
  try {
    at = new URL(link, BASE)
    to = new URL(page, BASE)
  } catch {
    return page
  }
  if (at.origin !== BASE || at.pathname !== to.pathname || at.searchParams.get('member') !== to.searchParams.get('member')) return page
  const ts = at.searchParams.get(THREAD_MSG_PARAM)
  if (!ts) return page
  const id = at.searchParams.get(THREAD_MID_PARAM)
  const keys = `${THREAD_MSG_PARAM}=${encodeURIComponent(ts)}${id ? `&${THREAD_MID_PARAM}=${encodeURIComponent(id)}` : ''}`
  return `${page}${page.includes('?') ? '&' : '?'}${keys}`
}
