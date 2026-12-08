/**
 * The two places a Bot's chat ties a folded agent row (`AgentFoldRow`) to the
 * Bot's reply in its turn:
 *
 * - `AgentRowEntry`: the row, with "Asked you" while that reply holds the ask
 *   that waits on the person.
 * - `AgentReplyMarks`: the end of that reply's footer line, a link naming the
 *   row ("Atlas lead's report": a press scrolls to the row, opens it and
 *   outlines it), and "Waits on you" while the reply holds that ask.
 *
 * "Holds the ask that waits on the person" is the gateway's own per-reply
 * answer, the slot's `reply_ask` naming the reply's `meta.mid`, not set aside
 * (`pages/chat/useReplyAskOn`); no rule of its own is written here.
 */
import { ChevronRight, Hand } from 'lucide-react'
import AgentFoldRow, { type AgentFoldRowProps } from './AgentFoldRow'
import { useReplyAskOn } from '../../pages/chat/useReplyAskOn'
import { i18nT } from '../../i18n/t'

function useWaitsOnYou(slotKey: string | undefined, replyMid: string | undefined): boolean {
  const ask = useReplyAskOn(slotKey, replyMid)
  return !!ask && !ask.set_aside
}

export function AgentRowEntry({ slotKey, replyMid, ...row }: Omit<AgentFoldRowProps, 'askedYou'> & { slotKey?: string; replyMid?: string }) {
  const asked = useWaitsOnYou(slotKey, replyMid)
  return <AgentFoldRow {...row} askedYou={asked} />
}

export function AgentReplyMarks({ slotKey, replyMid, sender, onOpenRow }: {
  slotKey?: string
  replyMid?: string
  /** The answered row's sender (null: "Another chat"); no row, no link. */
  sender?: string | null
  /** Land on the answered row; absent, no link is drawn. */
  onOpenRow?: () => void
}) {
  const waits = useWaitsOnYou(slotKey, replyMid)
  const link = onOpenRow && sender !== undefined
  if (!link && !waits) return null
  return (
    <>
      {waits && (
        <>
          <span aria-hidden="true">·</span>
          <span className="inline-flex shrink-0 items-center gap-0.5 text-needs" data-testid="agent-reply-waits">
            <Hand size={11} aria-hidden="true" />
            {i18nT('pages.chat.agentFoldRow.waits_on_you')}
          </span>
        </>
      )}
      {link && (
        <>
          <span aria-hidden="true">·</span>
          <button type="button" className="inline-flex shrink-0 items-center gap-0.5 text-accent hover:underline cursor-pointer" data-testid="agent-reply-link" onClick={onOpenRow}>
            {sender ? i18nT('pages.chat.agentFoldRow.report_of', { name: sender }) : i18nT('pages.chat.agentFoldRow.report_of_unnamed')}
            <ChevronRight size={11} aria-hidden="true" />
          </button>
        </>
      )}
    </>
  )
}
