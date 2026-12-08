/**
 * Which reply draws the end of a turn. The runner stamps the turn's last reply
 * (`isTurnEnd`) and the store marks it when a live turn ends (`endsItsTurn`),
 * but that row can draw no words: a reply that is only a steering note. The
 * turn then ends, for the reader, on its last reply above that row that does
 * draw words. A row that is invisible-only (the bare U+200B a quiet turn ends
 * on, an empty row) keeps the end to itself: that turn ended quiet, and hands
 * nothing up.
 *
 * One rule for every reader that asks (`drawsItsTurnEnd`): the bubble that
 * draws a reply written wholly inside a thinking block as its answer (the
 * Sessions chat, the SDK list and a Bot's chat, which asks it against its
 * unfiltered transcript), search (`searchableText`) and the spoken tail
 * (`announcementTail`); the option chips (`deriveFollowUpOptions`, under
 * `app-sdk/protocol/`, which imports no display layer) still read the row that
 * carries the end (`endsItsTurn`). The collapse-all fold's pin (`TurnBlock`'s `findEndedTurnReplies`) reads
 * `turnEndReplyIndex` on the stamp alone. The footer's own move up
 * (`replyTurnStats`) asks a different question, what the surface draws (a
 * Steered chip included), and keeps its own walk; its stops
 * (`endsTheTurnWalk`) and its test of the row it moves up from
 * (`handsItsEndUp`) are the ones below.
 *
 * @module pages/chat/turnEndReply
 */
import type { ChatMessage } from '../../types'
import { endsItsTurn } from '../../lib/turnEnd'
import { stripOptionMarkers } from '../../app-sdk/protocol/optionMarker'
import { extractSteeringAcks } from '../../app-sdk/protocol/steering'
import { isHiddenInvisibleAssistantRow } from '../../utils/invisibleText'
import { isReplyTextRow } from './groupDisplayItems'
import { opensTurn } from './RecoveryCard'

/** Strip steering notes, OPTIONS/markdown formatting, and format chars; return visible text length. */
export function substantiveLength(text: string): number {
  return stripOptionMarkers(extractSteeringAcks(text).cleaned)
    .replace(/\p{Cf}/gu, '')
    .replace(/[#*_`>\-|]/g, '')
    .trim().length
}

/**
 * Where every walk for a turn's end stops: a person's row (a steer too) or a
 * row that opens a turn of its own (`opensTurn`: an auto-nudge cycle, a cron,
 * a sub-agent completion, a synthesis), so a later turn never reaches into an
 * earlier one.
 */
export function endsTheTurnWalk(row: ChatMessage): boolean {
  return row.role === 'user' || opensTurn(row)
}

/** A row that carries file changes (`meta.file_changes`, a non-empty list). */
const carriesFileChanges = (row: ChatMessage): boolean => {
  const changes = row.meta?.file_changes
  return Array.isArray(changes) && changes.length > 0
}

/** A reply that draws no words on a surface that draws no Steered chip. */
const drawsNoWords = (row: ChatMessage): boolean => isHiddenInvisibleAssistantRow(row, { steerChip: false })

/**
 * Whether a reply that ended its turn hands that end up to the reply above it:
 * it draws no words on this surface (`isHidden`: by default a reply that is
 * only a steering note) and is not invisible-only. An invisible-only row keeps
 * its end to itself. The footer asks this alone; the reply readers ask it
 * through `turnEndReplyIndex`, which first keeps the end on a row that carries
 * file changes.
 */
export function handsItsEndUp(row: ChatMessage, isHidden: (row: ChatMessage) => boolean = drawsNoWords): boolean {
  return row.role === 'assistant' && isHidden(row) && !isHiddenInvisibleAssistantRow(row)
}

/**
 * The index of the row that draws the end of the turn ended at row `end`:
 * `end` itself, unless it hands its end up (`handsItsEndUp`); then the turn's
 * last reply above it that draws words, or -1 when there is none. An end row
 * that carries file changes keeps its end on every surface, whatever the
 * surface's hiding rule: a Bot's chat hides its file chips, so a quiet end row
 * that wrote a file would otherwise hand a thinking-block plan up as the reply.
 * shortcut: a steered turn that changed files and ended on a steering-note-only
 * row keeps its whole-block answer in the closed reasoning row; lift this when
 * that case gets its own rule. The check is here, not in `handsItsEndUp`, so
 * the footer (`replyTurnStats`) still moves a Bot's stats up from such a row. The walk
 * passes a slot that holds no message (`undefined`: a tool group of a display
 * block) and every row that is not the agent's own text, and stops at the end
 * of an earlier turn or where `endsTheTurnWalk` stops. `endsTurn` says what
 * ends a turn: the store's live mark or the server's stamp (`endsItsTurn`, the
 * default), or the stamp alone (`isTurnEnd`).
 */
export function turnEndReplyIndex(
  rows: readonly (ChatMessage | undefined)[],
  end: number,
  endsTurn: (m: ChatMessage) => boolean = endsItsTurn,
  isHidden?: (row: ChatMessage) => boolean,
): number {
  const last = rows[end]
  if (!last || carriesFileChanges(last) || !handsItsEndUp(last, isHidden)) return end
  for (let k = end - 1; k >= 0; k--) {
    const prev = rows[k]
    if (!prev) continue
    if (endsTheTurnWalk(prev) || endsTurn(prev)) return -1
    if (isReplyTextRow(prev) && substantiveLength(prev.content) > 0) return k
  }
  return -1
}

/**
 * Whether reply `m`, drawn at `index` of `rows`, draws its turn's end: it ended
 * the turn itself (`endsItsTurn`), or the row that did, before
 * `endsTheTurnWalk` stops, hands that end up to it (`turnEndReplyIndex`).
 * `rows` must be the whole transcript, the rows a surface hides included: a
 * surface that draws a filtered list asks against its unfiltered one, with its
 * own `isHidden`. `m` is passed apart from `rows` because a page draws a
 * deferred snapshot of its rows while handing the walk the live list.
 */
export function drawsItsTurnEnd(
  m: ChatMessage,
  rows: readonly ChatMessage[],
  index: number,
  isHidden?: (row: ChatMessage) => boolean,
): boolean {
  if (endsItsTurn(m)) return true
  if (m.role !== 'assistant') return false
  for (let j = index + 1; j < rows.length; j++) {
    const later = rows[j]
    if (endsTheTurnWalk(later)) return false
    if (endsItsTurn(later)) return turnEndReplyIndex(rows, j, endsItsTurn, isHidden) === index
  }
  return false
}
