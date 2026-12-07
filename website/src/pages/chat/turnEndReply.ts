/**
 * Which reply draws the end of a turn. The runner stamps the turn's last reply
 * (`isTurnEnd`) and the store marks it when a live turn ends (`endsItsTurn`),
 * but that row can draw no words: a reply that is only a steering note. The
 * turn then ends, for the reader, on its last reply above that row that does
 * draw words. One rule for every reader that asks: the collapse-all fold's pin
 * (`TurnBlock`'s `findEndedTurnReplies`) and the bubble that draws a reply
 * written wholly inside a thinking block as its answer (`drawsItsTurnEnd`).
 * The footer's own move up (`replyTurnStats`) asks a different question, what
 * the surface draws (a Steered chip included), and keeps its own walk.
 *
 * @module pages/chat/turnEndReply
 */
import type { ChatMessage } from '../../types'
import { endsItsTurn } from '../../lib/turnEnd'
import { stripOptionMarkers } from '../../app-sdk/protocol/optionMarker'
import { extractSteeringAcks } from '../../app-sdk/protocol/steering'
import { isReplyTextRow } from './groupDisplayItems'

/** Strip steering notes, OPTIONS/markdown formatting, and format chars; return visible text length. */
export function substantiveLength(text: string): number {
  return stripOptionMarkers(extractSteeringAcks(text).cleaned)
    .replace(/\p{Cf}/gu, '')
    .replace(/[#*_`>\-|]/g, '')
    .trim().length
}

/**
 * The index of the row that draws the end of the turn ended at row `end`:
 * `end` itself when it draws words, else the turn's last reply above it that
 * does, or -1 when there is none. The walk passes a slot that holds no message
 * (`undefined`: a tool group of a display block) and every row that is not the
 * agent's own text, and stops at the end of an earlier turn or at a person's
 * row. `endsTurn` says what ends a turn: the store's live mark or the server's
 * stamp (`endsItsTurn`, the default), or the stamp alone (`isTurnEnd`).
 */
export function turnEndReplyIndex(
  rows: readonly (ChatMessage | undefined)[],
  end: number,
  endsTurn: (m: ChatMessage) => boolean = endsItsTurn,
): number {
  const last = rows[end]
  if (!last || substantiveLength(last.content) > 0) return end
  for (let k = end - 1; k >= 0; k--) {
    const prev = rows[k]
    if (!prev) continue
    if (prev.role === 'user' || endsTurn(prev)) return -1
    if (isReplyTextRow(prev) && substantiveLength(prev.content) > 0) return k
  }
  return -1
}

/**
 * Whether reply `m`, drawn at `index` of `rows`, draws its turn's end: it ended
 * the turn itself (`endsItsTurn`), or the row that did, before any other reply
 * with words and before the next person's row, draws none. `m` is passed apart
 * from `rows` because a page draws a deferred snapshot of its rows while
 * handing the walk the live list.
 */
export function drawsItsTurnEnd(m: ChatMessage, rows: readonly ChatMessage[], index: number): boolean {
  if (endsItsTurn(m)) return true
  if (m.role !== 'assistant') return false
  for (let j = index + 1; j < rows.length; j++) {
    const later = rows[j]
    if (later.role === 'user') return false
    if (endsItsTurn(later)) return turnEndReplyIndex(rows, j) === index
  }
  return false
}
