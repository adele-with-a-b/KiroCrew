/**
 * The message row's own action buttons, shared by the person's bubble
 * (`UserMessage`) and a Bot chat's folded agent row (`AgentFoldRow`), so both
 * offer the same Reply in thread, Quote and Copy: one icon, one label, one
 * done state each.
 */
import { useEffect, useRef, useState, type ReactNode } from 'react'
import { Check, Copy, MessageSquare, Quote, X } from 'lucide-react'
import QuotedMark, { QUOTED_BTN_CLS } from './QuotedMark'
import { copyToClipboard } from '../../utils/clipboard'
import { i18nT } from '../../i18n/t'

/** Outcome of the last Copy / Copy-link press, shown on the icon for 1.5s.
 *  `failed` is the refused clipboard write (permission, insecure context). */
export type CopyOutcome = 'idle' | 'ok' | 'failed'

/** How long a copy outcome stays on the icon. */
export const COPY_FLASH_MS = 1500

export const ROW_ACTION_BTN_CLS = 'text-muted hover:text-text p-0.5 rounded transition-colors'

export const copyOutcomeIcon = (state: CopyOutcome, idle: ReactNode) =>
  state === 'ok' ? <Check size={14} className="text-ok" />
    : state === 'failed' ? <X size={14} className="text-danger" />
      : idle

export const copyOutcomeLabel = (state: CopyOutcome, idle: string) =>
  state === 'ok' ? i18nT('pages.chat.userMessage.copied')
    : state === 'failed' ? i18nT('pages.chat.userMessage.copy_failed')
      : idle

/** Copy `text` and flash the outcome; the reset timer is cleared on unmount. */
export function useCopyOutcome(): [CopyOutcome, (text: string) => void] {
  const [copied, setCopied] = useState<CopyOutcome>('idle')
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null)
  useEffect(() => () => { if (timer.current) clearTimeout(timer.current) }, [])
  const copy = (text: string) => {
    const flash = (outcome: CopyOutcome) => {
      setCopied(outcome)
      if (timer.current) clearTimeout(timer.current)
      timer.current = setTimeout(() => { timer.current = null; setCopied('idle') }, COPY_FLASH_MS)
    }
    // A `false` (legacy fallback refused) is a copy that did not happen, as a rejection is.
    copyToClipboard(text).then(ok => flash(ok ? 'ok' : 'failed'), () => flash('failed'))
  }
  return [copied, copy]
}

export function ReplyInThreadButton({ onClick }: { onClick: () => void }) {
  const label = i18nT('pages.chat.thread.reply_in_thread')
  return (
    <button type="button" onClick={onClick} className={ROW_ACTION_BTN_CLS} data-testid="reply-in-thread" title={label} aria-label={label}>
      <MessageSquare size={14} />
    </button>
  )
}

export function QuoteMessageButton({ onClick, quoted }: { onClick: () => void; quoted: boolean }) {
  const label = i18nT('pages.chat.userMessage.quote_message')
  return (
    <button
      type="button"
      onClick={onClick}
      className={`inline-flex items-center gap-1 ${ROW_ACTION_BTN_CLS} ${quoted ? QUOTED_BTN_CLS : ''}`}
      data-testid="quote-message"
      title={label}
      aria-label={label}
    >
      {quoted ? <QuotedMark /> : <Quote size={14} />}
    </button>
  )
}

export function CopyMessageButton({ onClick, outcome }: { onClick: () => void; outcome: CopyOutcome }) {
  const label = i18nT('pages.chat.userMessage.copy')
  return (
    <button type="button" onClick={onClick} className={ROW_ACTION_BTN_CLS} data-testid="copy-message" title={label} aria-label={copyOutcomeLabel(outcome, label)}>
      {copyOutcomeIcon(outcome, <Copy size={14} />)}
    </button>
  )
}
