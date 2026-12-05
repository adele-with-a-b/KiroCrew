/**
 * The "Only my messages" view of a transcript: every run of consecutive turns
 * nobody typed becomes ONE fold line; the person's messages and the reply to
 * each stay as they are.
 *
 * Pure, and applied to the display rows AFTER grouping, so with the switch off
 * the caller never calls it and the rows are the ones the grouper made.
 *
 * What never goes into a fold, whoever started the turn:
 * - the newest turn, and everything after it. A turn nobody typed folds when
 *   the NEXT turn starts, so a running turn is never folded and nothing folds
 *   under the reader's eyes while it is written;
 * - a turn that holds an approval or a form still waiting for an answer;
 * - a turn that ended in an error no recovery followed;
 * - a turn that holds the row of the ask the record names, or a reply a
 *   label's card block is open on;
 * - a row whose owner cannot be told (`turnOwner.ts`).
 * Such a turn splits its run: the turns before and after it fold as lines of
 * their own.
 *
 * Which question waits, and its words, come from the caller (the same record
 * the sessions list draws its "Needs you" from): this module reads no message
 * text and counts nothing of its own. The record names the row of the oldest
 * ask only. When it names no row, or one that is not loaded, its asks could sit
 * in any line: the line nearest the composer says how many wait, with the
 * oldest's words. When the named row is loaded, its turn is drawn. With one
 * ask waiting nothing more is said. With more than one, the newer asks may sit
 * in later replies: for a chat an installed app's store of waiting asks knows,
 * the record counts every waiting record and names the oldest one's reply
 * (only for a chat no store knows do labelled questions come from the newest
 * reply alone). So the line nearest the composer says "Needs you" and the
 * count, without words, when its run starts after the named row; a last run
 * that lies before it could hold no newer ask, and says nothing. An approval
 * or a form keeps its own turn drawn. A wait is never inside closed lines that
 * say nothing.
 *
 * @module pages/chat/ownTurnsFold
 */
import { msgIdentityKey } from '../../chat-core/transcript/rowKeys'
import type { ChatMessage } from '../../types'
import { isRecoveryInjection, opensRunTurn } from './groupDisplayItems'
import { turnOpenerOwner, turnStretches } from './turnOwner'
import type { DisplayItem, OwnTurnsFold, TurnItem } from './types'

/** Row-key namespace of a fold line. No message key spells it. */
const FOLD_KEY_PREFIX = 'own-fold:'

/** The wait the sessions list shows for this chat, as the fold needs it. */
export interface FoldNeeds {
  /** `meta.mid` of the row that holds the oldest ask, or null when the record
   *  names no row (a question card, an approval held elsewhere, a form). */
  rowId: string | null
  /** The ask's label and first words, as the sessions list shows them. */
  words: string
  /** How many asks wait; only the oldest one's row is named. */
  count: number
}

export interface FoldOptions {
  /** Ids of turns whose fold line the reader opened (`OwnTurnsFold.members`). */
  openIds: ReadonlySet<string>
  /** The transcript's per-message identity (`useStableRowKeys`). */
  msgKey: (m: ChatMessage) => string
  /** What waits on the person in this chat, or null. */
  needs: FoldNeeds | null
  /** Replies that hold a label's open card block: their turn stays drawn. */
  keep?: readonly KeptReply[]
}

/** A reply as a label's card block names it: its `ts`, and its `meta.mid` when known. */
export interface KeptReply { ts: string; id?: string }

const keeps = (m: ChatMessage, keep: readonly KeptReply[]) =>
  keep.some(k => k.ts === m.ts && (!k.id || !m.meta?.mid || k.id === m.meta.mid))

/** Whether a row is an approval or a form that still waits for an answer. */
function waitsForAnAnswer(m: ChatMessage): boolean {
  return (m.role === 'permission' || m.role === 'elicitation') && !m.meta?.resolved
}

/**
 * Which messages may sit inside a fold, and which of them is the prompt of a
 * turn nobody typed (one per turn, so their number is the line's count).
 * `stays` names rows whose whole turn stays drawn as well (the named ask's
 * row, a reply a card block is open on).
 */
export function foldableRows(messages: readonly ChatMessage[], stays?: (m: ChatMessage) => boolean): { foldable: boolean[]; turnStarts: boolean[] } {
  const foldable: boolean[] = new Array(messages.length).fill(false)
  const turnStarts: boolean[] = new Array(messages.length).fill(false)
  let newestTurn = -1
  for (let i = messages.length - 1; i >= 0; i--) {
    if (opensRunTurn(messages[i])) { newestTurn = i; break }
  }
  for (const stretch of turnStretches(messages)) {
    if (stretch.owner !== 'other') continue
    // The newest turn and what follows it: it may still be running, and a
    // finished one folds only once the next turn starts.
    if (stretch.end > newestTurn) continue
    let waits = false
    let unrecoveredError = false
    for (let i = stretch.start; i < stretch.end && !waits; i++) {
      const m = messages[i]
      if (waitsForAnAnswer(m) || stays?.(m)) waits = true
      else if (m.role === 'error') unrecoveredError = true
      else if (isRecoveryInjection(m)) unrecoveredError = false
    }
    if (waits || unrecoveredError) continue
    foldable.fill(true, stretch.start, stretch.end)
    turnStarts[stretch.start] = true
  }
  return { foldable, turnStarts }
}

/** Calls `visit` with the index of every message `item` draws. */
function eachMessageIndex(item: DisplayItem, visit: (idx: number) => void): void {
  const ofTurnItem = (t: TurnItem) => {
    if (t.kind === 'single') visit(t.idx)
    else for (let k = 0; k < t.msgs.length; k++) visit(t.startIdx + k)
  }
  if (item.kind === 'turn') item.items.forEach(ofTurnItem)
  else ofTurnItem(item)
}

function flatten(run: readonly DisplayItem[]): TurnItem[] {
  const items: TurnItem[] = []
  for (const d of run) {
    if (d.kind === 'turn') items.push(...d.items)
    else items.push(d)
  }
  return items
}

function sameFold(a: OwnTurnsFold, b: OwnTurnsFold): boolean {
  return a.id === b.id && a.count === b.count && a.open === b.open && a.needs === b.needs && a.asks === b.asks &&
    a.members.length === b.members.length && a.members.every((m, i) => m === b.members[i])
}

/** Whether any loaded turn is one nobody typed: what the switch needs to have
 *  something to fold, now or once the next turn starts. */
export function hasTurnNobodyTyped(messages: readonly ChatMessage[]): boolean {
  // Every prompt nobody typed opens a stretch of its own, so the first one
  // found answers, without cutting the whole transcript into stretches.
  return messages.some(m => turnOpenerOwner(m) === 'other')
}

/** The fold member (`OwnTurnsFold.members`) of the turn that holds the row a
 *  saved reading place names (`ScrollAnchor`: the row's last message, or its
 *  first), when that turn is one `foldableRows` folds; else null. A turn drawn
 *  in full (the newest, one still waiting, an unrecovered error) names nothing,
 *  so it opens no run it joins later.
 *  shortcut: a turn the named ask or a card block keeps drawn is still named,
 *  so its line opens once it would fold; deciding from the folded rows would
 *  cover it. */
export function foldMemberOf(messages: readonly ChatMessage[], anchor: { key: string; alt?: string }, msgKey: (m: ChatMessage) => string): string | null {
  const at = messages.findIndex(m => {
    const id = msgIdentityKey(m, msgKey)
    return `a-${id}` === anchor.key || `l-${id}` === anchor.alt
  })
  if (at < 0 || !foldableRows(messages).foldable[at]) return null
  const stretch = turnStretches(messages).find(s => s.start <= at && at < s.end)
  return stretch ? msgIdentityKey(messages[stretch.start], msgKey) : null
}

/** The row key of a fold line, or undefined for any other row. Named by the
 *  run's FIRST turn: a turn that joins the run at its end (every new turn does,
 *  once the next one starts) leaves the key, and so the mounted line, alone. */
export function ownFoldKey(item: DisplayItem): string | undefined {
  return item.kind === 'turn' && item.ownFold ? item.ownFold.id : undefined
}

/** A fold line's second identity, named by the run's LAST turn: the end that
 *  holds when an older page of history lands and feeds the run's head. */
export function ownFoldTailKey(item: DisplayItem): string | undefined {
  if (item.kind !== 'turn' || !item.ownFold) return undefined
  const members = item.ownFold.members
  return members.length ? FOLD_KEY_PREFIX + members[members.length - 1] : item.ownFold.id
}

/**
 * A folder for one transcript. It keeps the lines it made last time and hands
 * the same object back for a run that did not change, so a streaming flush
 * re-renders no settled fold line.
 *
 * Returns `items` itself when nothing folds.
 */
export function createOwnTurnsFolder(): (items: DisplayItem[], messages: readonly ChatMessage[], options: FoldOptions) => DisplayItem[] {
  let prev = new Map<string, DisplayItem & { kind: 'turn' }>()
  return (items, messages, { openIds, msgKey, needs, keep: keepReplies = [] }) => {
    const named = needs?.rowId ?? null
    // The named ask's turn and a turn with a card block open on its reply stand
    // in the chat as drawn; the turns around them fold as lines of their own.
    const stays = (m: ChatMessage) => (!!named && m.meta?.mid === named) || (keepReplies.length > 0 && keeps(m, keepReplies))
    const { foldable, turnStarts } = foldableRows(messages, stays)
    const runs: { from: number; to: number }[] = []
    let from = -1
    for (let i = 0; i < items.length; i++) {
      let draws = false
      let all = true
      eachMessageIndex(items[i], (idx) => {
        draws = true
        if (!foldable[idx]) all = false
      })
      const folds = draws && all
      if (folds && from < 0) from = i
      if (!folds && from >= 0) { runs.push({ from, to: i }); from = -1 }
    }
    if (from >= 0) runs.push({ from, to: items.length })
    if (runs.length === 0) { prev = new Map(); return items }
    // What the line nearest the composer carries (see the module note). No row
    // named, or one not loaded: the count and the oldest's words. The named row
    // loaded and more than one waiting: the count alone, when that last run
    // starts after the named row and so could hold a newer ask.
    const namedAt = named ? messages.findIndex(m => m.meta?.mid === named) : -1
    let lastStart = -1
    eachMessageIndex(items[runs[runs.length - 1].from], (idx) => { if (lastStart < 0 || idx < lastStart) lastStart = idx })
    const unplaced = !needs ? 0 : namedAt < 0 ? needs.count : needs.count > 1 && lastStart > namedAt ? needs.count : 0
    const words = namedAt < 0 ? needs?.words ?? '' : ''

    const next = new Map<string, DisplayItem & { kind: 'turn' }>()
    const out: DisplayItem[] = []
    let at = 0
    for (let r = 0; r < runs.length; r++) {
      const run = runs[r]
      for (; at < run.from; at++) out.push(items[at])
      const rows = items.slice(run.from, run.to)
      const members: string[] = []
      for (const row of rows) {
        eachMessageIndex(row, (idx) => {
          if (turnStarts[idx]) members.push(msgIdentityKey(messages[idx], msgKey))
        })
      }
      // A run always holds the prompt of its first turn; the fallback keeps a
      // line drawable if a row kind this module does not know breaks that.
      const lead = members[0] ?? `${run.from}`
      const carries = unplaced > 0 && r === runs.length - 1
      const fold: OwnTurnsFold = {
        id: FOLD_KEY_PREFIX + lead,
        members,
        count: Math.max(1, members.length),
        open: members.some(id => openIds.has(id)),
        needs: carries ? words : null,
        ...(carries ? { asks: unplaced } : {}),
      }
      const held = fold.open ? [] : flatten(rows)
      const was = prev.get(fold.id)
      const same = was && was.ownFold && sameFold(was.ownFold, fold) &&
        was.items.length === held.length && was.items.every((t, i) => t === held[i])
      const line = same ? was : { kind: 'turn' as const, items: held, complete: true, ownFold: fold }
      next.set(fold.id, line)
      out.push(line)
      if (fold.open) out.push(...rows)
      at = run.to
    }
    for (; at < items.length; at++) out.push(items[at])
    prev = next
    return out
  }
}
