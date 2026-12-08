/**
 * agentRows — a Bot's chat draws every message another agent sent the Bot as
 * one folded row (`AgentFoldRow`), never as the person's own bubble. Pure
 * functions over the transcript, so they can be tested without the pane.
 *
 * Which row: a `user` row the gateway marked as sent by another agent. A crew
 * actor (`meta.turnActor: 'crew'`), a script cron's send (`meta.turnActor:
 * 'cron'`, stamped only on a send the transport attests as a cron's), a message
 * another chat delivered (`meta.relay`, which only the delivery path writes), or
 * a queued entry the gateway marked the same way (`meta.agentSent`,
 * `queueEntryAgentSent`, through the chat-state facade). Never an app's send (`'app'`) and never a
 * row a card sent (`meta.cardOrigin`): those stay the bubble they were.
 * Marks only, never the text, and `meta.human` (the gateway's mark for the
 * person's own send) always wins, so nothing the person types folds.
 *
 * Its state comes from turn order in the UNFILTERED transcript: the turn the
 * row started runs from the row to the next row that opens a turn
 * (`opensTurn`); the rows of one agent run (`meta.agentRun`) are one turn. The
 * Bot spoke in that turn (`replied`, no state text: the reply sits under the
 * row), it is still running (`running`), or it ended with no words for the
 * person (`read`). `read` needs the gateway's own sign that the turn ENDED
 * with nothing drawn answering it: the end-of-turn stamp on its reply row
 * (`endsItsTurn`), or the applied quiet-end tool row (`isQuietEndRow`) with
 * no later tool row in its turn (the model kept working past it). A
 * turn cut short (a restart, a failure, a dropped run) carries no stamp, so its
 * row shows no state: it never says "Read" for a turn that did not finish.
 * A row steered into a turn already running opens none of its own, so it
 * claims nothing: no state, no reply.
 *
 * Not "Only my messages": nothing here reads or changes that fold.
 */
import type { ChatMessage } from '../../types'
import { readRelay } from '../../pages/chat/sessionRelay'
import { opensTurn } from '../../pages/chat/RecoveryCard'
import { unseededUserText } from '../../pages/chat/userMessageText'
import { isQuietEndRow, queueEntryAgentSent } from '../../store/chatSlice'
import { endsItsTurn } from '../../lib/turnEnd'
import { isRetryNotice } from '../../lib/retryNotice'
import { isCrewmateChatRow, isCrewmateSpeech } from './crewmateBubbles'
import { i18nT } from '../../i18n/t'

/** The state a folded agent row shows. */
export type AgentRowState = 'none' | 'running' | 'read' | 'replied'

/** Whether `m` is a message another agent sent, drawn as the folded row. */
export function isAgentSentRow(m: ChatMessage): boolean {
  if (m.role !== 'user' || m.meta?.human === true) return false
  if (m.meta?.cardOrigin === true) return false
  const actor = m.meta?.turnActor
  return actor === 'crew' || actor === 'cron' || readRelay(m.meta) !== null || queueEntryAgentSent(m.meta).agentSent !== undefined
}

/** `messages` without the rows another agent sent, stored or still queued: the
 *  list a Bot's chat hands the follow-up options scan (`deriveFollowUpOptions`),
 *  so an agent's message under the Bot's question no longer ends the scan and the
 *  question's buttons stay. The person's own message is kept, so it still ends
 *  it. The same array when nothing is dropped, so a memo keyed on it holds.
 *
 *  One agent row is kept: the one whose turn ended in a terminal error (an
 *  `error` row that is not a retry notice), the last agent row of its run when
 *  it opened one. The scan crosses a failed turn by spending the error's one
 *  licence on that turn's opener; with the opener dropped, the licence would
 *  reach past the Bot's later reply to a question he already answered and bring
 *  its buttons back. Kept, the error is spent on its own turn, as in a chat
 *  that folds nothing: a question still open above that turn keeps its buttons,
 *  an answered one stays closed. */
export function withoutAgentRows(messages: ChatMessage[]): ChatMessage[] {
  const kept = messages.filter((m, i) => {
    if (m.role === 'queued') return !(m.meta?.human !== true && queueEntryAgentSent(m.meta).agentSent !== undefined)
    return !isAgentSentRow(m) || turnEndsInError(messages, i)
  })
  return kept.length === messages.length ? messages : kept
}

/** Whether the turn the agent row at `at` opened ended in a terminal error, and
 *  `at` is the row that turn's options scan crosses (the run's last agent row).
 *  A row steered into a turn already running opened none, so it is never kept:
 *  kept, it would spend the error's licence the turn's own opener needs. */
function turnEndsInError(messages: readonly ChatMessage[], at: number): boolean {
  if (!opensTurn(messages[at])) return false
  const run = agentRunOf(messages[at])
  for (let j = at + 1; j < messages.length; j++) {
    const m = messages[j]
    if (run && agentRunOf(m) === run) { if (isAgentSentRow(m)) return false; continue }
    if (opensTurn(m) || m.role === 'queued') return false
    if (m.role === 'error' && !isRetryNotice(m)) return true
  }
  return false
}

/** The sending chat's name: the title stamped at delivery (`meta.relay.senderTitle`,
 *  or the queued entry's `meta.agentSent.senderTitle`), else that chat's title
 *  now (`sessions`, keyed by the sender's key), else null ("Another chat").
 *  A script cron's send is "A scheduled job": its row carries only the
 *  `turnActor` stamp (`chat_api/chat_send.py`), no field that names the job.
 *  Never read out of the message's text. */
export function agentRowSender(m: ChatMessage, sessions?: ReadonlyMap<string, string>): string | null {
  const relay = readRelay(m.meta)
  const mark = queueEntryAgentSent(m.meta).agentSent
  const stamped = relay?.senderTitle ?? mark?.senderTitle
  if (stamped) return stamped
  const key = relay?.senderKey ?? mark?.senderKey
  const live = key ? sessions?.get(key)?.trim() : undefined
  if (live) return live
  return m.meta?.turnActor === 'cron' ? i18nT('pages.chat.agentFoldRow.scheduled_job') : null
}

/** The message's text as the agent wrote it: the gateway's delivery line removed. */
export function agentRowText(m: ChatMessage): string {
  return unseededUserText(m.content || '', m.meta as Record<string, unknown> | undefined).trim()
}

/** The row's one-line gist: the text's first non-empty line. When that line
 *  opens with the sender's own name ("Atlas lead, report for ..."), the name the
 *  row already shows is dropped from it ("Report for ..."). */
export function agentRowFirstLine(text: string, sender: string | null): string {
  const line = text.split(/\r?\n/).map(l => l.trim()).find(Boolean) ?? ''
  if (!sender || !line.toLowerCase().startsWith(sender.toLowerCase())) return line
  const rest = line.slice(sender.length).replace(/^\s*[,:;–—-]\s*/, '')
  if (!rest || rest.length === line.length - sender.length) return line
  return rest.charAt(0).toUpperCase() + rest.slice(1)
}

/** What the turn `row` started holds: its state, and the Bot's last reply in
 *  it (the one the reply's footer and the "Asked you" mark key off). `transcript`
 *  is the unfiltered list the pane drew from; `running` is the chat's turn. */
export function agentRowTurn(
  transcript: readonly ChatMessage[] | undefined,
  row: ChatMessage,
  running: boolean,
): { state: AgentRowState; reply: ChatMessage | null } {
  // A row steered into a running turn opened none: it claims no state and no reply.
  if (row.meta?.queuedBubble || !transcript || !opensTurn(row)) return { state: 'none', reply: null }
  const at = indexOfRow(transcript, row)
  if (at < 0) return { state: 'none', reply: null }
  const run = agentRunOf(row)
  let reply: ChatMessage | null = null
  let answered = false
  // The turn's own end-of-turn stamp: the per-turn stats (or the live end
  // mark) on its last reply row, or the applied quiet-end tool row when it is
  // the turn's last tool row (a later tool row means the model kept working
  // past it, as `selectTurnInterrupted`'s `sawLaterTool` reads it).
  let stamped = false
  let quietEnd = false
  let ended = false
  // The run's reply is shown under its last agent row only.
  let last = true
  for (let j = at + 1; j < transcript.length; j++) {
    const m = transcript[j]
    // A row of the same agent run is the same turn, a wake row among them too.
    if (run && agentRunOf(m) === run) { if (isAgentSentRow(m)) last = false; continue }
    if (opensTurn(m)) { ended = true; break }
    if (endsItsTurn(m)) stamped = true
    if (isQuietEndRow(m)) quietEnd = true
    else if (m.role === 'tool') quietEnd = false
    if (isCrewmateSpeech(m)) { reply = m; answered = true; continue }
    // Anything else the chat draws under the row (an error, a stop, a pending
    // approval, a change card) answers it as a reply does: no state text.
    if (m.role !== 'user' && isCrewmateChatRow(m)) answered = true
  }
  if (answered) return { state: 'replied', reply: last ? reply : null }
  if (stamped || quietEnd) return { state: 'read', reply: null }
  if (!ended && running) return { state: 'running', reply: null }
  return { state: 'none', reply: null }
}

/** The agent run (`meta.agentRun`) a drained row came out of: the gateway's
 *  one id per run of queued agent messages it took as ONE turn
 *  (`_dequeue_agent_run`, `AGENT_RUN_META` in `chat_utils_injected_rows.py`),
 *  which every row of the run carries. Bounded; anything else is no run. */
export function agentRunOf(m: ChatMessage): string | undefined {
  const run = m.meta?.agentRun
  return typeof run === 'string' && run && run.length <= 64 ? run : undefined
}

/** The agent row whose turn produced `reply`, or null: walking back from the
 *  reply, the row that opened its turn, when that row is an agent's. When the
 *  opener belongs to an agent run, the run's last agent row: the turn answers
 *  the whole run, and the link names it once. The case known from turn order
 *  and the gateway's run mark only; a reply in the person's turn names none. */
export function agentRowAnswered(transcript: readonly ChatMessage[] | undefined, reply: ChatMessage): ChatMessage | null {
  if (!transcript) return null
  const at = indexOfRow(transcript, reply)
  for (let j = at - 1; j >= 0; j--) {
    const m = transcript[j]
    if (!opensTurn(m)) continue
    const run = agentRunOf(m)
    if (!run) return isAgentSentRow(m) ? m : null
    for (let k = j; k >= 0 && agentRunOf(transcript[k]) === run; k--) {
      if (isAgentSentRow(transcript[k])) return transcript[k]
    }
    return null
  }
  return null
}

/** `row`'s place in `transcript`: the same object, else the row with its `ts`
 *  and `mid` (a host may hand the renderer a copy of a stored row). */
function indexOfRow(transcript: readonly ChatMessage[], row: ChatMessage): number {
  const same = transcript.indexOf(row)
  if (same >= 0 || !row.ts) return same
  const mid = row.meta?.mid
  return transcript.findIndex(m => m.role === row.role && m.ts === row.ts && (mid === undefined || m.meta?.mid === mid))
}
