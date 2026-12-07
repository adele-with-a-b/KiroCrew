/**
 * The "Only my messages" view of a transcript: every run of consecutive turns
 * nobody typed becomes ONE fold line, cut where a reply stays drawn; the
 * person's messages and the reply to each stay as they are.
 *
 * Pure, and applied to the display rows AFTER grouping, so with the switch off
 * the caller never calls it and the rows are the ones the grouper made.
 *
 * What never goes into a fold, whoever started the turn:
 * - a reply that carries a reference label, a question label or `[OPTIONS:]`
 *   choices (`replyAsks.ts`), the reply a run turn ended on (`endsItsTurn`,
 *   handed up past a row that draws no text), the row of the ask the record
 *   names, and a reply a label's card block is open on: that row alone is
 *   drawn, and the rest of its turn folds on either side of it;
 * - while the transcript is running, the newest turn and everything after it,
 *   so nothing folds under the reader's eyes while it is written; and a turn
 *   the reader saw being written, until the next turn's prompt arrives;
 * - a turn that holds an approval or a form still waiting for an answer;
 * - a row whose owner cannot be told (`turnOwner.ts`).
 * A row or turn that stays drawn splits its run: what lies before and after it
 * folds as lines of its own. A turn the grouper drew as one block is cut into
 * blocks at such a row.
 *
 * Which question waits, and its words, come from the caller (the same record
 * the sessions list draws its "Needs you" from): this module counts no ask of
 * its own. The record names the row of the oldest
 * ask only. When it names no row, or one that is not loaded, its asks could sit
 * in any line: the line nearest the composer says how many wait, with the
 * oldest's words. When the named row is loaded, it is drawn. With one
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
import { isSystemNoticeRow } from '../../lib/systemNotice'
import { endsItsTurn } from '../../lib/turnEnd'
import { isHiddenInvisibleAssistantRow } from '../../utils/invisibleText'
import { isEnvelopeRow, isTurnStatusRow, opensRunTurn } from './groupDisplayItems'
import { opensTurn } from './RecoveryCard'
import { carriesFindableAsk } from './replyAsks'
import { isOtherRowInTurn, isRerunOfTurnNobodyTyped, turnOpenerOwner, turnStretches } from './turnOwner'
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
  /** Replies that hold a label's open card block: each stays drawn. */
  keep?: readonly KeptReply[]
  /** Whether the transcript's newest turn is still being written: then it,
   *  and what follows it, stays drawn. */
  running?: boolean
  /** The prompt key of a turn the reader saw being written (`heldTurnKey`):
   *  while it is still the newest turn it stays drawn, ended or not. */
  held?: string | null
}

/** A reply as a label's card block names it: its `ts`, and its `meta.mid` when known. */
export interface KeptReply { ts: string; id?: string }

const keeps = (m: ChatMessage, keep: readonly KeptReply[]) =>
  keep.some(k => k.ts === m.ts && (!k.id || !m.meta?.mid || k.id === m.meta.mid))

/** Whether a row is an approval or a form that still waits for an answer. */
function waitsForAnAnswer(m: ChatMessage): boolean {
  return (m.role === 'permission' || m.role === 'elicitation') && !m.meta?.resolved
}

const noText = new WeakMap<ChatMessage, boolean>()

/** Whether an agent row draws no text: invisible text only, or only a steering
 *  note, file chips aside (how `TurnBlock.tsx` counts the agent's text rows).
 *  Remembered per row object, as `carriesFindableAsk` is, so a streaming flush
 *  reads no settled row's text again. */
function drawsNoText(m: ChatMessage): boolean {
  let known = noText.get(m)
  if (known === undefined) noText.set(m, known = isHiddenInvisibleAssistantRow(m, { fileChips: false, steerChip: false }))
  return known
}

/**
 * Whether the row at `i` is the reply a run turn ended on: the agent's own
 * reply (not a system notice, not an envelope) that draws text and carries the
 * turn's end (`endsItsTurn`: the runner's stamp or the store's live mark), or
 * sits above a row of its turn that carries the end and draws no text (a
 * steering note only), as the reply footer moves up. A say-nothing reply
 * (invisible text only) hands nothing up: that turn ended quiet.
 *
 * shortcut: the walk below is `replyTurnStats`'s (`replyFooter.ts`), which
 * reads the runner's stamp only; repeated here so the live mark counts too and
 * live equals reloaded. Upgrade: one walk in `replyFooter.ts` that takes the
 * end test, read by both.
 */
function endedTurnOn(messages: readonly ChatMessage[], i: number): boolean {
  const m = messages[i]
  if (m.role !== 'assistant' || isSystemNoticeRow(m) || isEnvelopeRow(m) || drawsNoText(m)) return false
  if (endsItsTurn(m)) return true
  for (let j = i + 1; j < messages.length; j++) {
    const later = messages[j]
    if (later.role === 'user' || opensTurn(later)) return false
    if (isSystemNoticeRow(later)) continue
    if (later.role === 'assistant' && drawsNoText(later)) {
      if (endsItsTurn(later) && !isHiddenInvisibleAssistantRow(later)) return true
      continue
    }
    if (later.role === 'assistant' || later.role === 'streaming') return false
  }
  return false
}

/**
 * Which messages may sit inside a fold, and which of them names a turn nobody
 * typed (one per turn, so their number is the line's count).
 *
 * - A turn nobody typed folds whole (its prompt, steps, errors, retry notices
 *   and stop cards), except the replies that carry a label or choices
 *   (`replyAsks.ts`), the reply each run turn in it ended on (`endedTurnOn`)
 *   and the rows `stays` names (the named ask's row, a reply a card block is
 *   open on): each such row stays drawn on its own.
 * - A turn that holds an approval or a form still waiting for an answer stays
 *   drawn whole.
 * - While `running`, the newest turn and what follows it stay drawn: nothing
 *   folds while it is written. A turn the reader saw being written (`held`)
 *   stays drawn after it ends, while it is the newest: it folds once the next
 *   turn's prompt arrives, and on a page that never saw it run. A turn whose
 *   last reply says it ended (`endsItsTurn`) and that nobody saw run is not
 *   held again by a running flag that comes before the next turn's prompt.
 * - In a turn the person typed, a row nobody typed that landed in it (a note or
 *   a wake steered in, a note from a terminal, a hook's or a policy's notice, an
 *   automatic recovery: `isOtherRowInTurn`) folds on its own and names itself;
 *   everything else there, an error included, stays.
 *
 * `memberAt[i]` is the index of the row that names the turn row `i` folds
 * with, or -1 for a row that does not fold. `promptOf[i]` is the index of the
 * prompt of the turn nobody typed that row `i` belongs to, or -1: a line that
 * holds the rest of a turn after a drawn row opens with the line that holds
 * its prompt.
 */
export function foldableRows(messages: readonly ChatMessage[], stays?: (m: ChatMessage) => boolean, options: { running?: boolean; held?: string | null; msgKey?: (m: ChatMessage) => string } = {}): { foldable: boolean[]; turnStarts: boolean[]; memberAt: number[]; promptOf: number[] } {
  const foldable: boolean[] = new Array(messages.length).fill(false)
  const turnStarts: boolean[] = new Array(messages.length).fill(false)
  const memberAt: number[] = new Array(messages.length).fill(-1)
  const promptOf: number[] = new Array(messages.length).fill(-1)
  let newestTurn = messages.length
  const { running, held, msgKey } = options
  if (running || held) {
    const newest = newestRunTurn(messages)
    const watched = newest >= 0 && !!held && !!msgKey && msgKey(messages[newest]) === held
    if (newest >= 0 && (watched || (running && !hasEnded(messages, newest)))) newestTurn = newest
  }
  for (const stretch of turnStretches(messages)) {
    if (stretch.owner === 'person') {
      for (let i = stretch.start; i < stretch.end; i++) {
        if (i >= newestTurn || !isOtherRowInTurn(messages[i])) continue
        foldable[i] = true
        turnStarts[i] = true
        memberAt[i] = i
      }
      continue
    }
    if (stretch.owner !== 'other') continue
    if (stretch.end > newestTurn) continue
    let waits = false
    for (let i = stretch.start; i < stretch.end && !waits; i++) waits = waitsForAnAnswer(messages[i])
    if (waits) continue
    // The prompt names the turn. The rows after a row drawn on its own fold in
    // another line, named by their own first row, so each line opens apart.
    let member = stretch.start
    let afterDrawn = false
    for (let i = stretch.start; i < stretch.end; i++) {
      const m = messages[i]
      if (carriesFindableAsk(m) || endedTurnOn(messages, i) || stays?.(m)) { afterDrawn = true; continue }
      if (afterDrawn) { member = i; afterDrawn = false }
      foldable[i] = true
      memberAt[i] = member
      promptOf[i] = stretch.start
    }
    // One per turn, so the line's count is of turns: the rest of a turn after
    // a drawn row counts in the line that holds its prompt.
    turnStarts[stretch.start] = foldable[stretch.start]
  }
  return { foldable, turnStarts, memberAt, promptOf }
}

/** The index of the row that opens the newest run turn, or -1. */
function newestRunTurn(messages: readonly ChatMessage[]): number {
  for (let i = messages.length - 1; i >= 0; i--) if (opensRunTurn(messages[i])) return i
  return -1
}

/**
 * The key of the newest turn's prompt while that turn is being written (it has
 * not ended), else null. The page notes it while the transcript runs, and
 * passes it back as `held`: a turn the reader saw run stays drawn after it ends,
 * until the next turn's prompt arrives.
 */
export function heldTurnKey(messages: readonly ChatMessage[], msgKey: (m: ChatMessage) => string): string | null {
  const newest = newestRunTurn(messages)
  return newest >= 0 && !hasEnded(messages, newest) ? msgKey(messages[newest]) : null
}

/** Whether the turn opened at `from` has ended: its last row that is not a
 *  status row (an error, a notice, a system notice) is the reply its end is
 *  stamped on. A recovery that resumes it, or any later row, makes it run again. */
function hasEnded(messages: readonly ChatMessage[], from: number): boolean {
  for (let i = messages.length - 1; i > from; i--) {
    const m = messages[i]
    if (isTurnStatusRow(m) || m.role === 'notice') continue
    return endsItsTurn(m)
  }
  return false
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

/** Whether two turn blocks carry the same fields besides their rows (`complete`,
 *  `interim`, any the grouper adds), so a cut piece may keep its object. */
function sameShell(a: DisplayItem & { kind: 'turn' }, b: DisplayItem & { kind: 'turn' }): boolean {
  const keys = new Set([...Object.keys(a), ...Object.keys(b)])
  keys.delete('items')
  for (const k of keys) if ((a as unknown as Record<string, unknown>)[k] !== (b as unknown as Record<string, unknown>)[k]) return false
  return true
}

const sameIds = (a: readonly string[] = [], b: readonly string[] = []) => a.length === b.length && a.every((id, i) => id === b[i])

function sameFold(a: OwnTurnsFold, b: OwnTurnsFold): boolean {
  return a.id === b.id && a.count === b.count && a.open === b.open && a.needs === b.needs && a.asks === b.asks &&
    sameIds(a.members, b.members) && sameIds(a.promptIds, b.promptIds)
}

/** Whether any loaded turn is one nobody typed, or a note nobody typed was
 *  steered into a turn: what the switch needs to have something to fold, now
 *  or once the running turn ends. */
export function hasTurnNobodyTyped(messages: readonly ChatMessage[]): boolean {
  // Every prompt nobody typed opens a stretch of its own, so the first one
  // found answers, without cutting the whole transcript into stretches.
  return messages.some(m => turnOpenerOwner(m) === 'other' || isOtherRowInTurn(m) || isRerunOfTurnNobodyTyped(m))
}

/** The fold member (`OwnTurnsFold.members`) of the turn that holds the row a
 *  saved reading place names (`ScrollAnchor`: the row's last message, or its
 *  first), when `foldableRows` folds that row (read as if no turn were
 *  running); else null. A row drawn (a reply with a label, a reply a turn
 *  ended on, a turn still waiting) names nothing, so it opens no run it joins
 *  later.
 *  shortcut: a row the named ask or a card block keeps drawn is still named,
 *  so its line opens once it would fold; deciding from the folded rows would
 *  cover it. */
export function foldMemberOf(messages: readonly ChatMessage[], anchor: { key: string; alt?: string }, msgKey: (m: ChatMessage) => string): string | null {
  const at = messages.findIndex(m => {
    const id = msgIdentityKey(m, msgKey)
    return `a-${id}` === anchor.key || `l-${id}` === anchor.alt
  })
  if (at < 0) return null
  const member = foldableRows(messages).memberAt[at]
  return member >= 0 ? msgIdentityKey(messages[member], msgKey) : null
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
  let prevCuts = new Map<string, DisplayItem & { kind: 'turn' }>()
  return (items, messages, { openIds, msgKey, needs, keep: keepReplies = [], running = false, held = null }) => {
    const named = needs?.rowId ?? null
    // The named ask's row and a reply with a card block open on it stand in the
    // chat as drawn; the rows around them fold as lines of their own.
    const stays = (m: ChatMessage) => (!!named && m.meta?.mid === named) || (keepReplies.length > 0 && keeps(m, keepReplies))
    const { foldable, turnStarts, memberAt, promptOf } = foldableRows(messages, stays, { running, held, msgKey })
    const foldsWhole = (item: DisplayItem | TurnItem) => {
      let draws = false
      let all = true
      eachMessageIndex(item, (idx) => {
        draws = true
        if (!foldable[idx]) all = false
      })
      return draws && all
    }
    // A block that holds both rows that fold and rows that stay drawn (a reply
    // with a label in a turn nobody typed) is cut where they meet: the rows that
    // fold join the lines around it, the rest stays a block of its own (or one
    // row). A cut block keeps its object while its rows do not change.
    const nextCuts = new Map<string, DisplayItem & { kind: 'turn' }>()
    let cut = false
    const pieces: DisplayItem[] = []
    for (const item of items) {
      if (item.kind !== 'turn' || foldsWhole(item) || !item.items.some(foldsWhole)) { pieces.push(item); continue }
      cut = true
      let seg: TurnItem[] = []
      const flush = () => {
        if (!seg.length) return
        // A drawn row alone (the reply with a label) is drawn as itself; rows
        // that fold stay a block, so an opened line draws them as the turn's
        // steps, the way the switch off draws them.
        if (seg.length === 1 && !foldsWhole(seg[0])) pieces.push(seg[0])
        else {
          const first = seg[0].kind === 'single' ? seg[0].msg : seg[0].msgs[0]
          const key = msgIdentityKey(first, msgKey)
          const was = prevCuts.get(key)
          const block = was && sameShell(was, item) && was.items.length === seg.length && was.items.every((t, i) => t === seg[i])
            ? was
            : { ...item, items: seg }
          nextCuts.set(key, block)
          pieces.push(block)
        }
        seg = []
      }
      let segFolds: boolean | null = null
      for (const t of item.items) {
        const f = foldsWhole(t)
        if (segFolds !== null && f !== segFolds) flush()
        segFolds = f
        seg.push(t)
      }
      flush()
    }
    prevCuts = nextCuts
    if (cut) items = pieces
    const runs: { from: number; to: number }[] = []
    let from = -1
    for (let i = 0; i < items.length; i++) {
      const folds = foldsWhole(items[i])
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
      // The prompts of the turns whose rest this line holds after a drawn row:
      // the line opens when the line that holds that prompt does, and its
      // "Hide" closes both (`useOwnTurnsView`'s `toggleFold`).
      const promptIds: string[] = []
      let starts = 0
      for (const row of rows) {
        eachMessageIndex(row, (idx) => {
          if (memberAt[idx] === idx) {
            members.push(msgIdentityKey(messages[idx], msgKey))
            if (promptOf[idx] >= 0 && promptOf[idx] !== idx) promptIds.push(msgIdentityKey(messages[promptOf[idx]], msgKey))
          }
          if (turnStarts[idx]) starts++
        })
      }
      // A run always holds the row that names its first part; the fallback
      // keeps a line drawable if a row kind this module does not know breaks that.
      const lead = members[0] ?? `${run.from}`
      const carries = unplaced > 0 && r === runs.length - 1
      const fold: OwnTurnsFold = {
        id: FOLD_KEY_PREFIX + lead,
        members,
        count: Math.max(1, starts),
        open: members.some(id => openIds.has(id)) || promptIds.some(id => openIds.has(id)),
        needs: carries ? words : null,
        ...(carries ? { asks: unplaced } : {}),
        ...(promptIds.length ? { promptIds } : {}),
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
