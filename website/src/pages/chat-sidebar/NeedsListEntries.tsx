/** The Needs-you card's entries for what a row's number counts beyond the card's
 *  own approval, question and options asks (`NeedsMeHoverCard`): a Crew Mode
 *  root's ask records, a reply's labelled questions, and the line that says how
 *  many more wait in the chat. Each carries "Open in chat". An ask record's
 *  answers only fill the chat's message box; the person still sends. */
import { ArrowUpRight, Tag } from 'lucide-react'
import type { WorkBoardItem } from '../../api/crewBoard'
import AskRecord from '../../components/crew/AskRecord'
import { Btn } from '../../components/ui'
import MarkdownRenderer from '../../components/MarkdownRenderer'
import { i18nT } from '../../i18n/t'
import type { LabelledLine } from './needsList'

export const ENTRY_BOX_CLS = 'rounded-lg bg-bg-hover px-2 py-[7px] text-[12px] leading-[16px]'

/** "Open in chat": the chat, at the message that asked when the row names one. */
export function OpenInChat({ onOpen, className = '' }: { onOpen: () => void; className?: string }) {
  return (
    <Btn type="button" onClick={onOpen} data-testid="needs-list-open-chat"
      className={`gap-1 px-1.5 py-0.5 border-transparent text-[11px] font-semibold text-accent ${className}`}>
      {i18nT('pages.chatSidebar.needsList.open_in_chat')}<ArrowUpRight size={11} aria-hidden />
    </Btn>
  )
}

/** One ask record a Crew Mode root holds for the person. */
export function CrewAskEntry({ item, onAnswer, onOpen }: { item: WorkBoardItem; onAnswer?: (label: string) => void; onOpen?: () => void }) {
  if (!item.ask) return null
  return (
    <li className={ENTRY_BOX_CLS} data-testid="needs-me-ask" data-kind="ask-record" data-counts="true">
      <AskRecord ask={item.ask} onAnswer={onAnswer} />
      <div className="mt-1.5 flex flex-wrap items-center justify-between gap-1.5">
        {onAnswer && item.ask.options.length > 0 && <span className="text-[11px] text-muted">{i18nT('pages.chatSidebar.needsList.answer_hint')}</span>}
        {onOpen && <OpenInChat onOpen={onOpen} className="ml-auto" />}
      </div>
    </li>
  )
}

/** One labelled question of the chat's newest reply: its label and its line. */
export function LabelledEntry({ entry, onOpen }: { entry: LabelledLine; onOpen?: () => void }) {
  return (
    <li className={ENTRY_BOX_CLS} data-testid="needs-me-ask" data-kind="labelled" data-counts="true">
      <span className="inline-flex items-center gap-1 shrink-0 rounded-full px-1.5 text-[10px] leading-[14px] font-semibold text-needs-fg bg-needs" data-testid="needs-list-label">
        <Tag size={10} aria-hidden />{entry.label}
      </span>
      {entry.line && <div className="mt-1.5 text-text-strong break-words min-w-0" data-testid="needs-me-ask-body"><MarkdownRenderer content={entry.line} softBreaks /></div>}
      {onOpen && <div className="mt-1.5 flex justify-end"><OpenInChat onOpen={onOpen} /></div>}
    </li>
  )
}

/** What the number counts that the card could not draw, and the way to it. */
export function MoreInChat({ count, onOpen }: { count: number; onOpen?: () => void }) {
  return (
    <li className={`${ENTRY_BOX_CLS} flex flex-wrap items-center justify-between gap-1.5`} data-testid="needs-list-more" data-more={count}>
      <span className="text-text">{i18nT('pages.chatSidebar.needsList.more', { count })}</span>
      {onOpen && <OpenInChat onOpen={onOpen} />}
    </li>
  )
}
