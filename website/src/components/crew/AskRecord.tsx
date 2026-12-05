/** One conductor's ask record as the person reads it: what it asks, why only
 *  they can decide, each answer with what it leads to, and the answer the
 *  conductor recommends, marked, with its reason. The Board's Needs-you row and
 *  the sidebar's Needs-you card both draw it, so they show the same record the
 *  same way (lib/askRecord owns the rules under it).
 *
 *  With `onAnswer` each answer is a button: it hands its label to the caller,
 *  which only FILLS a chat box (`askReplyDraft`); nothing here sends. Without it
 *  the answers are read-only lines. */
import { Sparkles } from 'lucide-react'
import type { WorkItemAsk } from '../../api/crewBoard'
import { Btn } from '../ui'
import { i18nT } from '../../i18n/t'
import { clipText } from '../../lib/askRecord'

/** The longest answer label drawn; the draft carries more (`DRAFT_ANSWER_MAX`). */
const LABEL_MAX = 80

export default function AskRecord({ ask, hideWhat = false, onAnswer, className = '' }: {
  ask: WorkItemAsk
  /** The row already quotes what it asks (the Board's "Asks:" line). */
  hideWhat?: boolean
  onAnswer?: (label: string) => void
  className?: string
}) {
  const options = ask.options ?? []
  const pick = options.some(o => o.label === ask.pick) ? ask.pick : ''
  return (
    <div className={`min-w-0 text-[12px] leading-[17px] ${className}`} data-testid="ask-record">
      {!hideWhat && <div className="font-semibold text-text-strong break-words" data-testid="ask-record-what">{ask.what}</div>}
      {ask.why && <div className="mt-0.5 text-text break-words" data-testid="ask-record-why">{i18nT('components.askRecord.why', { why: ask.why })}</div>}
      {options.length > 0 && (
        <ul className="list-none m-0 mt-1.5 p-0 flex flex-col gap-1" data-testid="ask-record-options">
          {options.map(o => {
            const picked = o.label === pick
            const label = clipText(o.label, LABEL_MAX)
            return (
              <li key={o.label} className="flex flex-wrap items-baseline gap-x-1.5 gap-y-0.5 min-w-0" data-testid="ask-record-option" data-pick={picked ? 'true' : undefined}>
                {onAnswer
                  ? (
                    <Btn type="button" primary={picked} onClick={() => onAnswer(o.label)} data-testid="ask-record-answer"
                      aria-label={i18nT('components.askRecord.answer_aria', { answer: o.label })}
                      className="px-2 py-0.5 text-[12px] font-semibold max-w-full break-words text-left">{label}</Btn>
                  )
                  : <span className={`break-words ${picked ? 'font-semibold text-text-strong' : 'text-text'}`} data-testid="ask-record-label">{label}</span>}
                {picked && (
                  <span className="inline-flex items-center gap-1 shrink-0 rounded-full px-1.5 text-[10px] leading-[14px] font-semibold text-accent bg-accent-subtle" data-testid="ask-record-recommended">
                    <Sparkles size={10} aria-hidden />{i18nT('components.askRecord.recommended')}
                  </span>
                )}
                {o.outcome && <span className="basis-full text-muted break-words" data-testid="ask-record-outcome">{i18nT('components.askRecord.leads_to', { outcome: o.outcome })}</span>}
              </li>
            )
          })}
        </ul>
      )}
      {pick && ask.pick_why && <div className="mt-1 text-muted break-words" data-testid="ask-record-pick-why">{i18nT('components.askRecord.pick_why', { why: ask.pick_why })}</div>}
    </div>
  )
}
