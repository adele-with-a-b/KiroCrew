/**
 * Whether an agent reply carries something the person must be able to find
 * again: a reference label (`[R4]`), a question label (`[Q4a]`) opening one of
 * its lines, or the choices of an `[OPTIONS: …]` line.
 *
 * The ONE rule for that question in the browser. The "Only my messages" fold
 * keeps such a reply drawn whoever started its turn (`ownTurnsFold.ts`), and
 * the turn navigator marks it (`hooks/useChatNavigation.ts`), so the two
 * cannot disagree.
 *
 * The label line is the one the gateway's waiting-ask records read
 * (`_LABEL_RE` and `question_labels` in `src/kiro_crew/dashboard/needs_you.py`,
 * with the fence walker `_FenceWalk` in `src/kiro_crew/constants.py`), ported
 * rule for rule: lines split as Python's `splitlines` splits them; up to three
 * spaces, an optional list marker, heading marks or opening emphasis, then the
 * bracketed label, not followed by `(` (a link); a fence line, a line inside a
 * fence and a quoted line are not one; a fence closes only on a run of its own
 * character at least as long with nothing after it; and a fence run after a
 * list marker, a quote marker or four or more spaces makes the rest of the
 * text unreadable, so no later line counts. The records count question labels
 * only, as asks; a reference label is found again too, so it counts here. The
 * `[OPTIONS:]` line is read by `parseOptions`, the parser that draws the chips,
 * so a reply counts exactly when it draws them.
 *
 * Text only: who sent the turn is `turnOwner.ts`'s question, never this one's.
 *
 * @module pages/chat/replyAsks
 */
import { parseOptions } from '../../app-sdk/protocol/options'
import { isSystemNoticeKind } from '../../lib/systemNotice'
import type { ChatMessage } from '../../types'
import { isEnvelopeRow } from './groupDisplayItems'

/** A line that opens with a label (`_LABEL_RE`, plus reference labels). */
const LABEL_LINE_RE = /^ {0,3}(?:(?:[-*+]|\d{1,9}[.)])[ \t]+)?(?:#{1,6}[ \t]+)?(?:(?:\*\*|__|\*|_)[ \t]*)?\[(?:Q\d{1,9}[a-z]|R\d{1,9})\](?!\()/
/** A fence line (`_FENCE_DELIM_LINE_RE`). */
const FENCE_RE = /^[ \t]{0,3}(`{3,}|~{3,})/
/** A fence run the walker cannot place (`_AMBIGUOUS_FENCE_LINE_RE`). */
const AMBIGUOUS_FENCE_RE = /^[ \t>+*\-\d.)]{0,40}(`{3,}|~{3,})/
const QUOTE_RE = /^ {0,3}>/
/** The line breaks Python's `str.splitlines` splits on. */
const LINE_BREAK_RE = /\r\n|[\n\r\v\f\x1c\x1d\x1e\x85\u2028\u2029]/

/** Whether `text` has a line that opens with a label, outside code and quotes. */
export function hasLabelLine(text: string): boolean {
  if (!text.includes('[Q') && !text.includes('[R')) return false
  let fence: string | null = null
  for (const line of text.split(LINE_BREAK_RE)) {
    const f = FENCE_RE.exec(line)
    if (fence) {
      if (f && f[1][0] === fence[0] && f[1].length >= fence.length && !line.slice(f[0].length).trim()) fence = null
      continue
    }
    if (f) { fence = f[1]; continue }
    if (AMBIGUOUS_FENCE_RE.test(line)) return false
    if (QUOTE_RE.test(line)) continue
    if (LABEL_LINE_RE.test(line)) return true
  }
  return false
}

const answers = new WeakMap<ChatMessage, boolean>()

/**
 * Whether `msg` is an agent reply that carries a label line or `[OPTIONS:]`
 * choices. Not a system notice, and not an envelope another writer appends
 * (a workflow result, a sub-agent's completion: `isEnvelopeRow`), which is a
 * report to the agent, not its reply. Remembered per message object, so a
 * streaming flush reads no settled row's text again.
 */
export function carriesFindableAsk(msg: ChatMessage): boolean {
  if (msg.role !== 'assistant') return false
  const known = answers.get(msg)
  if (known !== undefined) return known
  const text = msg.content || ''
  const found = !!text && !isSystemNoticeKind(msg.kind ?? (msg.meta?.kind as string | undefined)) && !isEnvelopeRow(msg) &&
    (hasLabelLine(text) || (text.includes('[OPTION') && parseOptions(text).options.length > 0))
  answers.set(msg, found)
  return found
}
