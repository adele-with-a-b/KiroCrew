/**
 * The page that draws a Bot's thread, for each road that opens one from outside
 * it: the bell note's buttons (`NotificationDetailPanel`) and a go, a status
 * item's or an app's session control's in another chat (`lib/statusGo`). The
 * chat page does not draw a Bot's thread; the Members page with that Bot
 * selected does, as the thread's sidebar row opens it.
 *
 * @module lib/memberThreadPage
 */
import { isMemberThreadSlot, memberSlugOfSlot } from '../hooks/unreadOnAttention'

/** A Members page link's message keys: the thread lands on that message
 *  (`pages/members/threadLinkLanding`). The chat page's deep-link keys, which a
 *  Bot thread's needs-you note carries too (`_link` in `dashboard/needs_you_notes.py`). */
export const THREAD_MSG_PARAM = 'msg'
export const THREAD_MID_PARAM = 'mid'

/** The roster's name for the Bot whose thread is `slotKey`: the row bound to that
 *  slot, else the one row carrying the key's slug (`memberSlugOfSlot`; the slug
 *  is lossy, so two rows with it name nobody). Null while the roster is unknown
 *  or no row is that Bot. */
export function memberNameOfThread(
  slotKey: string,
  rows: ReadonlyArray<{ name: string; slug: string; slot_key?: string }> | undefined,
): string | null {
  if (!slotKey || !rows) return null
  const bound = rows.find(r => !!r.slot_key && r.slot_key === slotKey)
  if (bound) return bound.name
  const slug = memberSlugOfSlot(slotKey)
  if (slug === null) return null
  const bySlug = rows.filter(r => r.slug === slug)
  return bySlug.length === 1 ? bySlug[0].name : null
}

/** The Members page that shows a mate thread, or null for any other session.
 *  The open slot's `agent` names the mate, else `member` (a note's), else the
 *  roster (`rows`, `memberNameOfThread`). An open thread none of them names opens
 *  the bare Members page; a thread in no open slot (closed, or the slot list not
 *  read yet) that none names is null, and the caller keeps the road it had
 *  before this page existed. */
export function memberThreadPage(
  slotKey: string | undefined,
  openSlot: { agent?: string } | null | undefined,
  member: { name: string } | null,
  slots: ReadonlyArray<{ key: string; mode?: string }>,
  rows?: ReadonlyArray<{ name: string; slug: string; slot_key?: string }>,
): string | null {
  if (!slotKey || !isMemberThreadSlot(slotKey, slots)) return null
  const name = openSlot?.agent || member?.name || memberNameOfThread(slotKey, rows)
  if (name) return memberPageOf(name)
  return openSlot ? '/members' : null
}

/** The Members page with the Bot `name` open. */
export function memberPageOf(name: string): string {
  return `/members?member=${encodeURIComponent(name)}`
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
