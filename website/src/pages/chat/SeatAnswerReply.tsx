import type { ComponentProps } from 'react'
import AssistantMessage from './AssistantMessage'
import { fmtMessageTime, fmtMessageTimeFull } from './messageTime'
import { i18nT } from '../../i18n/t'
import type { ChatMessage } from '../../types'

/** A seat's answer the gateway copied into its front (`seat_front_answer.py`).
 *  The row stays a `notice` in the data, so no turn folds around it; only its
 *  draw is a reply. Matched with the role, as `TurnBlock`'s fold rule does. */
export function isSeatAnswerRow(m: ChatMessage): boolean {
  return m.role === 'notice' && m.meta?.kind === 'seat_answer'
}

/** The seat's title, read at draw time from the session titles by the row's
 *  `meta.seat`, so a renamed seat shows its new name. Undefined when the seat
 *  is not listed (closed and gone). */
export function seatTitleOf(m: ChatMessage, titles?: ReadonlyMap<string, string>): string | undefined {
  const seat = m.meta?.seat
  return (typeof seat === 'string' && seat && titles?.get(seat)) || undefined
}

/** What a host may hand the copy: what reads the text and the row's own
 *  actions (copy link, pin, quote). Nothing that acts on this chat's agent. */
type SeatAnswerReplyProps = Pick<ComponentProps<typeof AssistantMessage>,
  'sessions' | 'onSessionOpen' | 'activeSession' | 'onFileOpen' | 'onFolderOpen' | 'onArtifactOpen'
  | 'onQuote' | 'onAsk' | 'copyOnSelect' | 'linkPreviews' | 'slotKey' | 'slotTitle' | 'mode'
  | 'pinned' | 'onTogglePin' | 'onQuoteMessage'> & {
  message: ChatMessage
  /** Every session title by key, for the mark; not gated on a live socket. */
  titles?: ReadonlyMap<string, string>
}

/** The copy drawn by the reply component, its footer line naming the seat.
 *  Nothing that would run this chat's own agent or that belongs to the seat's
 *  turn is passed: no Regenerate, fork, versions, thread, plan, turn stats,
 *  file chips, decision strips or sub-agent record. */
export default function SeatAnswerReply({ message: m, titles, ...rest }: SeatAnswerReplyProps) {
  const title = seatTitleOf(m, titles)
  const from = title
    ? i18nT('pages.chat.assistantMessage.copied_from_chat', { title })
    : i18nT('pages.chat.userMessage.seed_from_session')
  return (
    <AssistantMessage
      {...rest}
      content={m.content}
      isStreaming={false}
      showFooter
      timestamp={fmtMessageTime(m.ts) || undefined}
      timestampTitle={fmtMessageTimeFull(m.ts)}
      messageTs={m.ts}
      speakerName={title ?? from}
      copiedFrom={from}
    />
  )
}
