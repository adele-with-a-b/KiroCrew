/**
 * Who opened a turn: the person, or something else (a check-in, a report, a
 * note from another chat, a scheduled delivery).
 *
 * The ONE rule for that question. The transcript's "Only my messages" fold
 * reads it (`ownTurnsFold.ts`); any other surface that must tell the person's
 * turns from the rest reads it from here too, so two surfaces cannot disagree.
 *
 * The rule errs one way only. A row is the person's unless it carries a mark
 * that says who else sent it, so a road that writes the person's message with
 * no mark at all (a retry, an edit and resend, a queued message restored after
 * a restart, a messaging channel's message, a send through the API) still
 * reads as theirs. The cost is a turn left open that could have folded; the
 * other error, a person's own message folded away, cannot happen by a missing
 * mark.
 *
 * Known limit: a send made through the API by a script that holds the owner's
 * access carries no mark that tells it from the owner's typing, so it reads as
 * the person's.
 *
 * @module pages/chat/turnOwner
 */
import type { ChatMessage } from '../../types'
import { isSynthesisInjection, opensDisplayTurn, opensRunTurn } from './groupDisplayItems'
import { readRelay } from './sessionRelay'

/** `person`: the person started it. `other`: nobody typed it. */
export type TurnOwner = 'person' | 'other'

/**
 * The `meta.turnActor` values that say automation sent a `user` row. CLOSED on
 * purpose: only a value the gateway is known to stamp for a sender that is not
 * a person belongs here. `app` is left out (a person's press inside an app's
 * own page is sent with the app's access, and no mark tells that press from
 * the app's own send), and a value this build does not know reads as the
 * person's.
 */
export const AUTOMATION_TURN_ACTORS: ReadonlySet<string> = new Set(['cron', 'crew'])

/** The `inject` kind an inline app's own message arrives as. It can be the
 *  person's press inside that app, so it is never read as a turn nobody typed. */
const APP_MESSAGE_INJECT_KIND = 'mcp_app'

/** The `inject` kind a workflow's result arrives as, asking the agent to answer
 *  the request that started the workflow. */
const WORKFLOW_RESULT_INJECT_KIND = 'workflow'

/**
 * Whether `msg` is a message the person sent: a `user` row that carries no
 * mark of another sender.
 *
 * - The gateway's own mark for a person's send (`meta.human`) settles it.
 * - A note another chat delivered carries `meta.relay`, which only the
 *   gateway's delivery writes.
 * - A row an automation sent carries one of {@link AUTOMATION_TURN_ACTORS}.
 *
 * Everything else under the `user` role is the person's, a card's reply and an
 * app's send included. Marks only: the row's text is never read, so nothing a
 * person can type (a delivery line, a report's header) makes their own message
 * read as somebody else's. A note stored before `meta.relay` existed therefore
 * reads as the person's and stays open.
 */
export function isPersonRow(msg: ChatMessage): boolean {
  if (msg.role !== 'user') return false
  const meta = msg.meta
  if (meta?.human === true) return true
  if (readRelay(meta)) return false
  const actor = meta?.turnActor
  return !(typeof actor === 'string' && AUTOMATION_TURN_ACTORS.has(actor))
}

/**
 * How `msg` bears on who owns the rows from it on.
 *
 * - `'person'`: a message of the person's. It opens a stretch that is theirs,
 *   also when it was typed into a turn already running: what is written after
 *   it reads as its reply.
 * - `'other'`: the prompt of a turn nobody typed (a check-in, a report, a note
 *   from another chat, a scheduled or automated delivery).
 * - `'continues'`: the row belongs to whatever stretch it sits in. A row that
 *   opens no turn; a sub-agent's completion, the synthesis that closes a
 *   fan-out and a workflow's result (they answer the request that started
 *   them, so a workflow a turn nobody typed started stays nobody's); and a row
 *   somebody else steered or parked into a running turn, which must not take
 *   the rest of the person's reply with it.
 */
export function turnOpenerOwner(msg: ChatMessage): TurnOwner | 'continues' {
  if (isPersonRow(msg)) return 'person'
  if (!opensDisplayTurn(msg)) return 'continues'
  if (msg.role === 'subagent' || isSynthesisInjection(msg)) return 'continues'
  if (msg.role === 'inject' && msg.meta?.injectKind === WORKFLOW_RESULT_INJECT_KIND) return 'continues'
  if (msg.role === 'inject' && msg.meta?.injectKind === APP_MESSAGE_INJECT_KIND) return 'person'
  if (!opensRunTurn(msg)) return 'continues'
  return 'other'
}

/** The `inject` kinds that run a turn again: an automatic recovery, and the
 *  request re-sent word for word when a turn wrote nothing. */
const RECOVERY_INJECT_KIND = 'recovery'
const REPLAY_INJECT_KIND = 'user_replay'

/**
 * The `meta.turnActor` values that say a turn running again was started by no
 * person. A run again carries the actor of the turn it repeats
 * (`chat_turn/turn_ledgers.py`, `_queue_recovery`), which the turn's entry set
 * once (`turn_entry.py`, `_crew_log_actor`): a queued entry's kind (cron,
 * resource, an automation notice's `autonudge`), a stamp (`crew`), a self-wake
 * (`autonudge`), a dispatch (`app`, `subagent`, `gateway`), else `user`. CLOSED,
 * like {@link AUTOMATION_TURN_ACTORS}: `user`, `app`, `subagent` (it answers a
 * request of the person's), `gateway`, any other value and none read as the
 * person's. `agent` is not here: no recovery is queued for a turn an agent
 * started (`_queue_recovery` returns first).
 */
const RERUN_BY_NOBODY_ACTORS: ReadonlySet<string> = new Set([...AUTOMATION_TURN_ACTORS, 'autonudge', 'resource'])

/**
 * Whether `msg` is a recovery or a replay of a turn nobody typed: its stored
 * actor is one of {@link RERUN_BY_NOBODY_ACTORS}. The actor is the turn's, and
 * a message the person typed into that turn while it ran (a steer) does not
 * change it, so this alone does not say the person's words are not in the turn
 * it repeats; `turnStretches` decides that from who opened the newest run turn
 * before it. Marks only.
 */
export function isRerunOfTurnNobodyTyped(msg: ChatMessage): boolean {
  if (msg.role !== 'inject') return false
  const kind = msg.meta?.injectKind
  if (kind !== RECOVERY_INJECT_KIND && kind !== REPLAY_INJECT_KIND) return false
  const actor = msg.meta?.turnActor
  return typeof actor === 'string' && RERUN_BY_NOBODY_ACTORS.has(actor)
}

/**
 * Whether `msg` is a row nobody typed that landed inside a turn and opens no
 * turn of its own (`turnOpenerOwner` says `continues`), so inside the person's
 * turn the fold folds the row itself, and nothing after it:
 *
 * - a note or a wake steered into a turn already running (`meta.steer`);
 * - an `inject` row that dispatches nothing: a note from a terminal, the command
 *   line or an app (`meta.noteSession`), a hook's halt marker, a policy-block
 *   notice, and an automatic recovery of the person's own turn (`injectKind:
 *   recovery`). A kind this build does not know reads the same way. A replay of
 *   the person's own request (`user_replay`) is their speech and is never one.
 *
 * Marks only, never text. A sub-agent's completion and a synthesis answer the
 * request that spawned them and are never one, and a run again of a turn
 * nobody typed opens its own stretch instead ({@link isRerunOfTurnNobodyTyped}).
 */
export function isOtherRowInTurn(msg: ChatMessage): boolean {
  if (isPersonRow(msg) || answersAnEarlierRequest(msg) || isRerunOfTurnNobodyTyped(msg)) return false
  if (msg.role === 'inject' && msg.meta?.injectKind === APP_MESSAGE_INJECT_KIND) return false
  if (msg.meta?.steer === true && opensDisplayTurn(msg)) return true
  return msg.role === 'inject' && !opensDisplayTurn(msg) && msg.meta?.injectKind !== REPLAY_INJECT_KIND
}

/** Whether `msg` is a sub-agent's completion or a fan-out's synthesis: a row
 *  that answers a request made earlier, by a turn this row does not name. */
function answersAnEarlierRequest(msg: ChatMessage): boolean {
  return msg.role === 'subagent' || isSynthesisInjection(msg)
}

/** One stretch of the transcript with one owner: `messages[start..end)`. */
export interface TurnStretch {
  start: number
  /** One past the stretch's last message. */
  end: number
  /**
   * Who started the turn the stretch belongs to. `null` means it cannot be
   * told, and a reader must then treat the stretch as the person's:
   *
   * - the rows before the first one that opens a stretch (the loaded part of a
   *   long chat can begin in the middle of a turn whose prompt is not loaded);
   * - a sub-agent's completion or a synthesis that arrives inside a stretch
   *   nobody typed while a request of the person's may still be waiting for
   *   it. Such a row does not say which turn spawned it, so until a synthesis
   *   has closed the fan-out the rows from it on are not claimed for
   *   automation.
   */
  owner: TurnOwner | null
}

/**
 * `messages` cut into stretches, in order and without gaps. A stretch begins
 * at every message of the person's, at every prompt of a turn nobody typed and
 * at a run again of such a turn inside the person's stretch while the newest
 * run turn is theirs (so a stretch owned by `other` holds exactly one such
 * row, its first), and where the owner stops being known.
 */
export function turnStretches(messages: readonly ChatMessage[]): TurnStretch[] {
  const out: TurnStretch[] = []
  // True while a fan-out the person started may still be waiting for its
  // completions: from a message of theirs until the next synthesis. The loaded
  // part can begin after such a message, so it starts true.
  let personFanOutMayBeOpen = true
  // Whether the newest row so far that opens a run turn is the person's.
  let inPersonRunTurn = false
  const begin = (start: number, owner: TurnOwner | null) => {
    const last = out[out.length - 1]
    if (last) last.end = start
    out.push({ start, end: messages.length, owner })
  }
  for (let i = 0; i < messages.length; i++) {
    const msg = messages[i]
    const opener = turnOpenerOwner(msg)
    const open = out[out.length - 1]
    if (opener === 'person') {
      begin(i, 'person')
      personFanOutMayBeOpen = true
    } else if (opener === 'other') {
      begin(i, 'other')
    } else if (open?.owner === 'person' && isRerunOfTurnNobodyTyped(msg) && inPersonRunTurn) {
      // The newest run turn is the person's, so an automation's actor cannot be
      // its own: a turn nobody typed, cut by their message and queued again
      // behind it (`_requeue_owner_cut`), also when they typed a second message
      // into their running turn. When the newest run turn is nobody's, they
      // steered or parked into it, and its recovery answers them: theirs.
      begin(i, 'other')
    } else if (!open) {
      begin(i, null)
    } else if (open.owner === 'other' && personFanOutMayBeOpen && answersAnEarlierRequest(msg)) {
      begin(i, null)
    }
    if (isSynthesisInjection(msg)) personFanOutMayBeOpen = false
    if (opensRunTurn(msg)) inPersonRunTurn = opener === 'person'
  }
  return out
}

/** The owner of the turn each message belongs to, in `messages` order (see
 *  {@link TurnStretch} for `null`). */
export function turnOwners(messages: readonly ChatMessage[]): (TurnOwner | null)[] {
  const out: (TurnOwner | null)[] = new Array(messages.length).fill(null)
  for (const stretch of turnStretches(messages)) out.fill(stretch.owner, stretch.start, stretch.end)
  return out
}

/** Whether display opener `msg` starts a fresh interim region: a person's or a
 *  check-in's prompt does; a sub-agent completion and an `inject` row stay in
 *  the region already open. */
export const opensInterimRegion = (msg: ChatMessage): boolean => msg.role !== 'subagent' && msg.role !== 'inject'

/**
 * The `byPerson` mark of the display blocks a grouper builds over `messages`,
 * so every grouper marks a block by the same row. The grouper calls `opens`
 * with each display opener in order, and `block` or `region` when it builds a
 * block or folds an interim region. A block takes its opener's owner, except
 * that a block opened on a sub-agent completion or a synthesis row takes the
 * owner of the row that opened the run turn it lands in (`opensRunTurn`: a
 * prompt or a turn-opening `inject` such as a cron delivery or an app's
 * message, never a steer or a parked send). A region takes the owner of the
 * prompt it started on (`opensInterimRegion`, a steer included), so the two
 * read different rows only where the region starts on a steer or folds across
 * a turn-opening `inject`. Before any row that opens a run turn the reference
 * row is the first loaded one, whose owner is `null` unless it opens a turn.
 * Only `other` leaves a block unmarked.
 */
export function createPersonMarker(messages: readonly ChatMessage[]) {
  const owners = turnOwners(messages)
  let prompt = 0
  let turn = 0
  let opener = 0
  const mark = (at: number): { byPerson?: true } => (owners[at] === 'other' ? {} : { byPerson: true })
  return {
    opens(msg: ChatMessage, idx: number): void {
      if (opensInterimRegion(msg)) prompt = idx
      if (answersAnEarlierRequest(msg)) {
        opener = turn
      } else {
        opener = idx
        if (opensRunTurn(msg)) turn = idx
      }
    },
    block: () => mark(opener),
    region: () => mark(prompt),
  }
}
