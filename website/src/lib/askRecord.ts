/** A conductor's ask record (`WorkItemAsk`, the board read's `ask`): the one
 *  owner of whether a ledger item's ask stands for the person, of the clipping
 *  every surface quotes it with, and of the reply draft an answer writes. The
 *  Board's Needs-you rows and the sidebar's Needs-you card both read these, so
 *  the two never say or write an ask differently. */
import type { WorkBoardItem } from '../api/crewBoard'
import { i18nT } from '../i18n/t'

/** `text`, cut to `n` characters with an ellipsis when longer. */
export function clipText(text: string, n: number): string {
  return text.length > n ? `${text.slice(0, n - 1)}…` : text
}

/** The longest item title a reply draft quotes. */
export const DRAFT_TITLE_MAX = 70
/** The longest answer a reply draft carries. */
export const DRAFT_ANSWER_MAX = 200

/** The conductor recorded a current ask for the person (the board sends `ask` only then). */
export function hasAskRecord(item: Pick<WorkBoardItem, 'ask'>): boolean {
  return !!item.ask?.what
}

/** The item waits on the PERSON with an ask to show: the board read's own
 *  `awaits_person` (it already needs the conductor's current ask record, the
 *  same test as the sidebar's count) and the record itself. */
export function askStands(item: Pick<WorkBoardItem, 'awaits_person' | 'ask'>): boolean {
  return !!item.awaits_person && hasAskRecord(item)
}

/** The paragraph an answer puts in the conductor's chat box: which item it is
 *  about and the answer, which the person still sends themselves. An empty
 *  answer is the bare reference, for a reply they write. */
export function askReplyDraft(item: Pick<WorkBoardItem, 'title' | 'item_id'>, answer: string): string {
  return i18nT('components.crewMode.conductor_mode_reply_draft', { t: clipText(item.title, DRAFT_TITLE_MAX), id: item.item_id, answer: clipText(answer, DRAFT_ANSWER_MAX) })
}

/** The answers an item offers: its ask record's own, else the goal board's
 *  offered labels for it. */
export function askAnswers(item: Pick<WorkBoardItem, 'ask'>, offered: readonly string[] = []): string[] {
  const own = item.ask?.options ?? []
  return own.length ? own.map(o => o.label) : [...offered]
}

/** Standing asks, oldest record first (`written_at`, an ISO stamp: a byte
 *  compare orders it). */
export function standingAsks<T extends Pick<WorkBoardItem, 'awaits_person' | 'ask'>>(items: readonly T[]): T[] {
  return items.filter(askStands).sort((a, b) => {
    const x = a.ask?.written_at || '', y = b.ask?.written_at || ''
    return x < y ? -1 : x > y ? 1 : 0
  })
}
