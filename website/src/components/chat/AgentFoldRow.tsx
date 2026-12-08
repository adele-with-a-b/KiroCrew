/**
 * AgentFoldRow — a message another agent sent the Bot, drawn in the Bot's chat
 * as ONE folded row (`agentRows.ts` says which rows and in what state): the
 * sender's name, the message's first line, its state, its time. A press opens
 * THAT row in place, the whole message under it behind the step body's rule,
 * with "Hide"; a second press or "Hide" closes it. It is never the person's
 * bubble, but the opened message offers the bubble's own Reply in thread, Quote
 * and Copy (`MessageRowActions`); Copy and Quote take the text without the
 * delivery line.
 *
 * The header's accessible name is its visible text (sender, first line, state,
 * time), so a voice command can say what the reader sees; the running dot is
 * decorative, so the state is said once. The sender's name takes at most 40% of
 * the space the row leaves the sender and the first line, and ends in an
 * ellipsis, the full name in its `title`: a long name never pushes "Asked you",
 * the state or the time off the row, nor the first line out of it at phone width.
 *
 * Built from the transcript's folded step row (`CollapsibleToolGroup`): the same
 * header, chevron, running dot, open body and link (`foldRowClasses`,
 * `FoldRowParts`). Its open state outlives the row being recycled
 * (`useRowDisclosure`), and a jump that lands on it (a pin, a quote, a search
 * hit, the reply footer's link) opens it and outlines it (`JumpRevealContext`).
 */
import { memo, useEffect, useRef, type ReactNode } from 'react'
import { Hand } from 'lucide-react'
import type { ChatMessage } from '../../types'
import { isJumpTarget, useJumpReveal } from '../../hooks/JumpRevealContext'
import { useRowDisclosure } from '../../pages/chat/rowDisclosure'
import { FOLD_ROW_BODY_CLS, FOLD_ROW_HEADER_CLS, FOLD_ROW_LINK_CLS, FOLD_ROW_RESTING_RING_CLS } from '../../pages/chat/foldRowClasses'
import { FoldChevron, FoldRunningDot } from '../../pages/chat/FoldRowParts'
import { CopyMessageButton, QuoteMessageButton, ReplyInThreadButton, useCopyOutcome } from '../../pages/chat/MessageRowActions'
import { useDoneFlash } from '../../hooks/useDoneFlash'
import { ICON_ACTION_ROW_CLS } from '../../utils/touchActions'
import type { AgentRowState } from './agentRows'
import { i18nT } from '../../i18n/t'
import { useLanguageGeneration } from '../../i18n/useLanguageGeneration'

export interface AgentFoldRowProps {
  message: ChatMessage
  /** The sending chat's name, or null for a row that names none ("Another chat"). */
  sender: string | null
  firstLine: string
  state: AgentRowState
  /** The reply of this row's turn holds the ask that waits on the person. */
  askedYou?: boolean
  /** The Bot's name, for "<Bot> is on it". */
  botName: string
  time?: string
  timeTitle?: string
  /** The row's transcript key, so its open state survives a remount. */
  disclosureKey?: string
  /** The whole message, drawn only while the row is open. */
  renderBody: () => ReactNode
  /** The message as the agent wrote it (the delivery line removed): what Copy
   *  copies and Quote quotes. */
  text?: string
  /** Quote `text` into the composer; absent, no Quote. */
  onQuote?: (text: string) => void
  /** Open (or start) the thread on this message; absent, no Reply in thread. */
  onReplyInThread?: () => void
}

const AgentFoldRow = memo(function AgentFoldRow({ message, sender, firstLine, state, askedYou = false, botName, time, timeTitle, disclosureKey, renderBody, text, onQuote, onReplyInThread }: AgentFoldRowProps) {
  useLanguageGeneration()
  const [expanded, setExpanded] = useRowDisclosure(disclosureKey, false)
  const name = sender ?? i18nT('pages.chat.agentFoldRow.another_chat')
  // A jump that lands here opens the row: a closed row holds its text out of
  // the page, so the reader would land on words they cannot see.
  const { ts: revealTs, mid: revealMid, seq: revealSeq } = useJumpReveal()
  const landed = isJumpTarget(message, revealTs, revealMid)
  const setRef = useRef(setExpanded)
  setRef.current = setExpanded
  useEffect(() => { if (landed) setRef.current(true) }, [landed, revealSeq])
  const ring = landed ? 'ring-accent ring-2' : FOLD_ROW_RESTING_RING_CLS
  const [copied, copy] = useCopyOutcome()
  const [quoted, flashQuoted] = useDoneFlash()
  return (
    <div className="my-1 w-full" data-testid="agent-fold-row" data-agent-row-state={state} data-landed={landed ? '' : undefined}>
      <button
        type="button"
        className={`${FOLD_ROW_HEADER_CLS} ${ring} hover:text-text min-w-0`}
        onClick={() => setExpanded(e => !e)}
        aria-expanded={expanded}
      >
        {/* Decorative here: the state text beside it says "<Bot> is on it". */}
        {state === 'running' ? <FoldRunningDot /> : <FoldChevron expanded={expanded} />}
        {/* One box for the two texts, so the sender's cap is a share of what
            the row leaves them: at phone width the first line keeps its part. */}
        <span className="flex min-w-0 flex-1 items-center gap-2">
          <span className="min-w-0 max-w-[40%] shrink truncate text-text" title={name} data-testid="agent-fold-row-sender">{name}</span>
          <span className="min-w-0 flex-1 truncate font-body" data-testid="agent-fold-row-first-line">{firstLine}</span>
        </span>
        {askedYou && (
          <span className="inline-flex shrink-0 items-center gap-[5px] font-body text-needs" data-testid="agent-fold-row-asked">
            <Hand size={12} aria-hidden="true" />
            {i18nT('pages.chat.agentFoldRow.asked_you')}
          </span>
        )}
        {!askedYou && state === 'running' && (
          <span className="shrink-0 font-body" data-testid="agent-fold-row-state">{i18nT('pages.chat.agentFoldRow.on_it', { name: botName })}</span>
        )}
        {!askedYou && state === 'read' && (
          <span className="shrink-0 font-body" data-testid="agent-fold-row-state">
            <span className="hidden sm:inline">{i18nT('pages.chat.agentFoldRow.read_quiet')}</span>
            <span className="sm:hidden">{i18nT('pages.chat.agentFoldRow.read_short')}</span>
          </span>
        )}
        {time && <span className="shrink-0 tabular-nums" title={timeTitle}>{time}</span>}
      </button>
      {expanded && (
        <div className={`${FOLD_ROW_BODY_CLS} flex flex-col gap-1 font-body text-text`} data-testid="agent-fold-row-body">
          {renderBody()}
          <div className="mt-1 flex flex-wrap items-center gap-2">
            <button type="button" className={FOLD_ROW_LINK_CLS} onClick={() => setExpanded(false)}>
              {i18nT('pages.chat.agentFoldRow.hide')}
            </button>
            <div className={`flex items-center ${ICON_ACTION_ROW_CLS}`} data-testid="agent-fold-row-actions">
              {onReplyInThread && <ReplyInThreadButton onClick={onReplyInThread} />}
              {onQuote && text && <QuoteMessageButton onClick={() => { onQuote(text); flashQuoted(true) }} quoted={!!quoted} />}
              {text && <CopyMessageButton onClick={() => copy(text)} outcome={copied} />}
            </div>
          </div>
        </div>
      )}
    </div>
  )
})

export default AgentFoldRow
