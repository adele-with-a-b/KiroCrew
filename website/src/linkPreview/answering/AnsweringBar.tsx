/**
 * What Crew draws while a card's answering mode is on (`answeringMode.ts`):
 *
 * - under the pinned card, in the card's width: Crew's answer line, the preview
 *   line (the count, the chat's name and the exact message, cut with "..."; a
 *   click opens it whole), and the button row: the buttons the card asked for and
 *   Crew's own "keep, next", which reads "send prompt" while Shift is held. Its
 *   height is told to the card's host (`reserve`), which places the card so the
 *   bar fits under it and above the message box;
 * - the mode line under the message box: the app, the card's place, the keys.
 *   The card's keys sit in their own group, which drops whole keys from its end
 *   when the line is short; Crew's own keys are always drawn whole. While a send
 *   is in flight no key does anything, so the line shows "Sending…" and no key.
 *
 * Keys: in Crew's line and on the page (but never in the message box or any
 * other text field, which keep their own keys), Enter keeps, Shift+Enter sends,
 * Escape leaves, and the card's declared keys go to the card. A send happens only
 * on the person's own press (`isPersonPress`), once, never on key repeat. Where
 * the card says it is at the last open question, Enter and the button read
 * "send N answers" and that Enter, once kept, sends them all (`enterSends`).
 *
 * @module linkPreview/answering/AnsweringBar
 */
import { useEffect, useLayoutEffect, useRef, useState, useSyncExternalStore, type ReactNode } from 'react'
import { createPortal } from 'react-dom'
import { Loader2 } from 'lucide-react'
import { i18nT } from '../../i18n/t'
import { focusComposerNow } from '../../pages/chat/composerFocus'
import { isEditableTarget } from '../../utils/editableTarget'
import { blockBarRoot } from '../linkPreviewBlock'
import type { PreviewFrame } from '../linkPreviewFrames'
import { resolveTextPreview, subscribeTextPatterns, textPatternGeneration, textPatternHits, type TextPatternTone } from '../textPatterns'
import { enterSends, type AnsweringMode, type ModeState } from './answeringMode'
import { keyName, type DeclaredKey } from './answeringProtocol'
import { isPersonPress } from './personPress'

interface Box { left: number; top: number; width: number }

const sameBox = (a: Box | null, b: Box | null) =>
  a === b || (!!a && !!b && a.left === b.left && a.top === b.top && a.width === b.width)

/** Follows `read()` every frame while mounted, re-rendering only when it moves. */
function useFollow(read: () => Box | null): Box | null {
  const [box, setBox] = useState<Box | null>(() => read())
  const readRef = useRef(read)
  readRef.current = read
  useLayoutEffect(() => {
    let raf = 0
    let last: Box | null = null
    const tick = () => {
      const next = readRef.current()
      if (!sameBox(last, next)) { last = next; setBox(next) }
      raf = requestAnimationFrame(tick)
    }
    tick()
    return () => cancelAnimationFrame(raf)
  }, [])
  return box
}

/** Which keys a press is: the send, the keep, the leave, or neither. */
function pressOf(e: { key: string; shiftKey: boolean; ctrlKey: boolean; altKey: boolean; metaKey: boolean; isComposing?: boolean }): 'send' | 'keep' | 'leave' | null {
  if (e.isComposing) return null
  if (e.key === 'Escape') return 'leave'
  if (e.key !== 'Enter' || e.ctrlKey || e.altKey || e.metaKey) return null
  return e.shiftKey ? 'send' : 'keep'
}

/** The person's key in Crew's bar or on the page, as the mode takes it. True when taken. */
function takeKey(mode: AnsweringMode, e: KeyboardEvent, inLine: boolean): boolean {
  const press = pressOf(e)
  if (press === 'leave') return mode.escape()
  if (press === 'send') {
    if (!e.repeat && isPersonPress(e)) void mode.pressSend()
    return true
  }
  if (press === 'keep') {
    // On the page, Enter on a focused button or link stays its own click.
    if (!inLine) return false
    if (!e.repeat) mode.keep(e)
    return true
  }
  const name = keyName(e)
  return name !== null && mode.key(name, e)
}

/** Home or End in Crew's line: the caret goes to the line's start or end
 *  (selecting to there with Shift). The line takes them itself because under a
 *  card that stands as a block it is inside the chat's scroller, where on a Mac
 *  those keys would scroll the chat. True when taken. */
function lineEdge(line: HTMLInputElement, e: KeyboardEvent): boolean {
  if ((e.key !== 'Home' && e.key !== 'End') || e.ctrlKey || e.altKey || e.metaKey) return false
  const to = e.key === 'Home' ? 0 : line.value.length
  const from = e.shiftKey ? (line.selectionDirection === 'backward' ? line.selectionEnd : line.selectionStart) ?? to : to
  line.setSelectionRange(Math.min(from, to), Math.max(from, to), to < from ? 'backward' : 'forward')
  return true
}

/** Tells the card's host how many px Crew draws under `frame`; 0 when none. */
type Reserve = (frame: PreviewFrame, px: number) => void

export default function AnsweringBar({ mode, reserve }: { mode: AnsweringMode; reserve?: Reserve }) {
  const s = useSyncExternalStore(mode.subscribe, mode.getSnapshot)
  return s ? <AnsweringOn key={s.token} mode={mode} s={s} reserve={reserve} /> : null
}

function AnsweringOn({ mode, s, reserve }: { mode: AnsweringMode; s: ModeState; reserve?: Reserve }) {
  const barRef = useRef<HTMLDivElement | null>(null)
  const lineRef = useRef<HTMLInputElement | null>(null)
  const card = useFollow(() => {
    const r = s.frame.el.getBoundingClientRect()
    return r.width > 0 ? { left: r.left, top: r.bottom, width: r.width } : null
  })
  // Under the message box of the chat the mode answers into: a pane's own (a
  // Bot's thread on the Members page) when that chat is drawn in one, else the
  // page's one composer.
  const modeLine = useFollow(() => {
    const box = (document.querySelector(`[data-pane-slot="${CSS.escape(s.slot)}"] [data-testid="input-wrapper"]`)
      ?? document.querySelector('[data-testid="input-wrapper"]'))?.getBoundingClientRect()
    return box && box.width > 0 ? { left: box.left, top: box.bottom + 6, width: box.width } : null
  })

  // The bar hangs under the card: its height is kept free there, as it changes
  // (the preview opened whole, a notice line), and given back when it goes.
  const frame = s.frame
  const drawn = card !== null
  useLayoutEffect(() => {
    const bar = barRef.current
    if (!bar || !reserve) return
    const tell = () => reserve(frame, bar.offsetHeight)
    tell()
    const watch = typeof ResizeObserver === 'undefined' ? null : new ResizeObserver(tell)
    watch?.observe(bar)
    return () => { watch?.disconnect(); reserve(frame, 0) }
  }, [drawn, frame, reserve])

  // Focus moves to Crew's line when the mode starts; the message box's draft is
  // left as it was.
  useEffect(() => { lineRef.current?.focus({ preventScroll: true }) }, [])
  // When the mode ends, focus goes back to the message box from Crew's bar, and,
  // for an end the person made (`escaped`, `sent`, `left`), also from the mode's
  // own card or from nowhere. Read in a layout cleanup, while the bar is still in
  // the page, and moved on the next frame, once Crew's line is gone.
  const slot = s.slot
  useLayoutEffect(() => {
    const bar = barRef.current
    return () => {
      // Still on: the bar only went with the card's rect, or the card entered again.
      if (mode.state) return
      const active = document.activeElement
      const why = mode.lastEnd
      const own = why === 'escaped' || why === 'sent' || why === 'left'
      const back = !!bar?.contains(active) || (own && (active === frame.el || !active || active === document.body))
      if (back) requestAnimationFrame(() => focusComposerNow(slot))
    }
  }, [drawn, mode, frame, slot])

  // The mode's keys, in Crew's bar and on the page: everywhere but another text
  // field (the message box keeps its own Enter and Shift+Enter). Shift held
  // anywhere turns "keep, next" into "send prompt".
  useEffect(() => {
    const onDown = (e: KeyboardEvent) => {
      if (e.key === 'Shift') mode.setShift(true)
      const inBar = !!barRef.current?.contains(e.target as Node)
      if (!inBar && isEditableTarget(e)) return
      const line = e.target === lineRef.current ? lineRef.current : null
      if (takeKey(mode, e, line !== null) || (line && lineEdge(line, e))) { e.preventDefault(); e.stopPropagation() }
    }
    const onUp = (e: KeyboardEvent) => { if (e.key === 'Shift') mode.setShift(false) }
    const onBlur = () => mode.setShift(false)
    document.addEventListener('keydown', onDown, true)
    document.addEventListener('keyup', onUp, true)
    window.addEventListener('blur', onBlur)
    return () => {
      document.removeEventListener('keydown', onDown, true)
      document.removeEventListener('keyup', onUp, true)
      window.removeEventListener('blur', onBlur)
    }
  }, [mode])

  const sending = s.status === 'sending'
  const h = s.handed && s.handed.count > 0 && s.handed.text ? s.handed : null
  // At the last open question their Enter sends: the button says so, with the count.
  const enterCount = enterSends(s)
  const keepLabel = sending
    ? i18nT('components.linkPreview.answering.sending')
    : s.shift ? i18nT('components.linkPreview.answering.send_prompt')
      : enterCount ? i18nT('components.linkPreview.answering.send_answers', { count: enterCount })
        : i18nT('components.linkPreview.answering.keep_next')
  const keepButton = s.setup.keepAt === null ? null : (
    <button
      key="keep"
      type="button"
      data-testid="answering-keep"
      data-armed={s.shift ? 'send' : 'keep'}
      disabled={sending}
      aria-busy={sending}
      className={`inline-flex items-center gap-1.5 rounded-md border px-2.5 py-1 text-[13px] ${s.shift || sending ? 'border-accent bg-accent/80 text-white' : 'border-border bg-bg text-text hover:border-accent'}`}
      onClick={(e) => {
        if (!isPersonPress(e.nativeEvent)) return
        if (e.shiftKey) void mode.pressSend()
        else mode.keep(e.nativeEvent)
      }}
    >
      {sending ? <Spinner /> : null}
      {keepLabel}
      {!sending ? <kbd className="rounded border border-current/40 px-1 text-[11px] font-mono opacity-80">{s.shift ? '⇧↵' : '↵'}</kbd> : null}
    </button>
  )
  const row = s.setup.buttons.map((b) => (
    <button
      key={b.id}
      type="button"
      data-testid="answering-button"
      disabled={sending}
      className="inline-flex items-center gap-1.5 rounded-md border border-border bg-bg px-2.5 py-1 text-[13px] text-text hover:border-accent"
      onClick={(e) => { if (isPersonPress(e.nativeEvent)) mode.button(b.id, e.nativeEvent) }}
    >
      {b.label}
      {b.hint ? <kbd className="rounded border border-border px-1 text-[11px] font-mono text-muted">{b.hint}</kbd> : null}
    </button>
  ))
  if (keepButton) row.splice(Math.min(s.setup.keepAt ?? 0, row.length), 0, keepButton)

  // A card that stands as a block in the chat (`linkPreviewBlock.ts`): the bar
  // is drawn in the block's own box, under the card's frame and as wide, so it
  // scrolls with the chat and its height is part of the room the block takes.
  const blockRoot = blockBarRoot(frame.el)
  const placed = (bar: ReactNode) => (blockRoot && bar ? createPortal(bar, blockRoot) : bar)

  return (
    <>
      {placed(card ? (
        <div
          ref={barRef}
          role="group"
          aria-label={i18nT('components.linkPreview.answering.bar_label', { app: s.appTitle })}
          data-testid="answering-bar"
          data-placement={blockRoot ? 'block' : 'floating'}
          className={`${blockRoot ? '-mt-px' : 'fixed z-[2147482001] shadow-lg'} rounded-b-lg border border-t-0 border-border bg-bg-elevated px-3 pb-3 pt-2 text-text`}
          style={blockRoot ? undefined : { left: card.left, top: card.top - 1, width: card.width }}
        >
          <input
            ref={lineRef}
            data-testid="answering-line"
            aria-label={i18nT('components.linkPreview.answering.line_label')}
            value={s.line}
            placeholder={s.setup.hint}
            disabled={sending}
            autoComplete="off"
            spellCheck
            className="w-full rounded-md border border-accent/60 bg-bg px-3 py-2 text-[14px] text-text placeholder:text-muted focus:outline-none focus:ring-1 focus:ring-accent"
            onChange={(e) => mode.setLine(e.target.value)}
          />
          <div className="mt-2 flex min-w-0 items-center gap-2 text-[12px] text-muted" data-testid="answering-preview">
            <span className="shrink-0 rounded border border-border px-1 text-[10px] leading-4">{i18nT('components.linkPreview.answering.crew_tag')}</span>
            {h ? (
              <>
                <span className="shrink-0">{i18nT('components.linkPreview.answering.answers_to', { count: h.count, chat: s.chatTitle })}</span>
                <button
                  type="button"
                  data-testid="answering-preview-text"
                  aria-expanded={s.full}
                  title={i18nT('components.linkPreview.answering.open_whole')}
                  className="min-w-0 truncate text-left text-text hover:underline"
                  onClick={() => mode.toggleFull()}
                >
                  <Toned text={h.text} owner={s.key} />
                </button>
              </>
            ) : (
              <span data-testid="answering-nothing" className={s.note === 'nothing' ? 'text-warn' : ''}>{i18nT('components.linkPreview.answering.nothing_kept')}</span>
            )}
            {s.note === 'updating' ? <span role="status" className="shrink-0 text-warn">{i18nT('components.linkPreview.answering.updating')}</span> : null}
            {s.note === 'kept' ? <span role="status" className="shrink-0 text-warn">{i18nT('components.linkPreview.answering.kept_not_sent')}</span> : null}
            {s.note === 'refused' ? <span role="status" className="shrink-0 text-warn" title={s.refusal}>{i18nT('components.linkPreview.answering.not_sent')}</span> : null}
          </div>
          {h && s.full ? (
            <div data-testid="answering-preview-full" className="mt-1 max-h-40 overflow-auto whitespace-pre-wrap break-words rounded border border-border bg-bg p-2 text-[13px] text-text"><Toned text={h.text} owner={s.key} /></div>
          ) : null}
          {row.length ? <div className="mt-2 flex flex-wrap items-center gap-2">{row}</div> : null}
        </div>
      ) : null)}
      <ModeLine s={s} box={modeLine} />
    </>
  )
}

function ModeLine({ s, box }: { s: ModeState; box: Box | null }) {
  const sending = s.status === 'sending'
  // While a send is in flight every key is refused (Escape too: the end waits for
  // the send's answer), so none is drawn.
  const cardKeys = sending ? [] : helpKeys(s.setup.keys)
  // Enter reads "send N answers" exactly where it sends (`enterSends`).
  const enterCount = enterSends(s)
  const crewKeys = sending ? [] : [
    { k: '↵', what: enterCount ? i18nT('components.linkPreview.answering.send_answers', { count: enterCount }) : i18nT('components.linkPreview.answering.help_next') },
    { k: '⇧↵', what: i18nT('components.linkPreview.answering.help_send') },
    { k: 'esc', what: i18nT('components.linkPreview.answering.help_leave') },
  ]
  return (
    <div
      data-testid="answering-mode-line"
      role="status"
      className="fixed z-[2147482001] flex items-center gap-3 overflow-hidden whitespace-nowrap rounded-lg border border-accent/60 bg-bg-elevated pr-2 text-[12px] text-text shadow"
      style={box ? { left: box.left, top: box.top, width: box.width } : { left: 16, right: 16, bottom: 8 }}
    >
      <span className="bg-accent/20 px-2.5 py-1 font-semibold uppercase tracking-wide text-accent">
        {i18nT('components.linkPreview.answering.mode_name')}<span className="hidden font-normal normal-case tracking-normal opacity-80 sm:inline"> · {s.appTitle}</span>
      </span>
      {sending
        ? <span className="inline-flex items-center gap-1 text-accent"><Spinner />{i18nT('components.linkPreview.answering.sending')}</span>
        : s.setup.place ? <span className="text-accent">{s.setup.place}</span> : null}
      <span className="ml-auto flex min-w-0 items-center gap-2 text-muted">
        {/* The card's keys, hidden on a narrow window: one line high and wrapping,
            so a key with no room left goes whole onto a hidden line, from the end.
            The empty first item lets even the first key go when it alone does not fit. */}
        <span data-testid="answering-card-keys" className="hidden h-5 min-w-0 flex-wrap content-start justify-end gap-x-2 overflow-hidden sm:flex">
          <span aria-hidden="true" className="h-5" />
          {cardKeys.map(({ k, what }) => <HelpKey key={k + what} k={k} what={what} />)}
        </span>
        {crewKeys.map(({ k, what }) => <HelpKey key={k} k={k} what={what} />)}
      </span>
    </div>
  )
}

function HelpKey({ k, what }: { k: string; what: string }) {
  return (
    <span className="inline-flex h-5 shrink-0 items-center gap-1">
      <kbd className="rounded border border-border px-1 font-mono text-[11px]">{k}</kbd>{what}
    </span>
  )
}

function Spinner() {
  return <Loader2 aria-hidden="true" className="lucide-inline motion-safe:animate-spin" />
}

/** The keys a card labelled, as the mode line writes them, in its order; ArrowUp
 *  and ArrowDown with the same label are one "↑↓", where the first of them is. */
function helpKeys(keys: readonly DeclaredKey[]): { k: string; what: string }[] {
  const up = keys.find(k => k.key === 'ArrowUp')
  const both = !!up?.label && up.label === keys.find(k => k.key === 'ArrowDown')?.label
  const out: { k: string; what: string }[] = []
  for (const { key, label } of keys) {
    if (!label) continue
    const arrow = key === 'ArrowUp' || key === 'ArrowDown'
    if (!both || !arrow) out.push({ k: shortKey(key), what: label })
    else if (!out.some(o => o.k === '↑↓')) out.push({ k: '↑↓', what: label })
  }
  return out
}

/** One part of a declared key name (`answeringProtocol.DECLARED_KEY_RE`) as a glyph. */
function glyphOf(part: string): string {
  if (part === 'Ctrl') return '⌃'
  if (part === 'Alt') return '⌥'
  if (part === 'Shift') return '⇧'
  if (part === 'ArrowUp') return '↑'
  if (part === 'ArrowDown') return '↓'
  if (part === 'Tab') return '⇥'
  return part.toLowerCase()
}

/** A declared key as the mode line writes it (`Ctrl+Alt+R` as `⌃⌥r`). */
export function shortKey(key: string): string {
  return key.split('+').map(glyphOf).join('')
}

/** The theme token each pattern tone colours with. */
const TONE_CLASS: Record<TextPatternTone, string> = {
  accent: 'text-accent', info: 'text-info', ok: 'text-ok', warn: 'text-warn', danger: 'text-danger', muted: 'text-muted',
}

/**
 * `text` with the matches of its own app's text patterns (`owner`, the provider
 * key) in their tones, as the chat lights them, and never a link or a card's
 * hover: no `data-link-preview-text`. Plain until the scan worker has answered.
 * shortcut: each handed text takes a place in the scan cache (`MAX_CACHED_TEXTS`),
 * so very long typing in the mode could fill it; scan uncached if that is seen.
 */
function Toned({ text, owner }: { text: string; owner: string }) {
  useSyncExternalStore(subscribeTextPatterns, textPatternGeneration)
  const out: ReactNode[] = []
  let at = 0
  for (const h of textPatternHits(text)) {
    const part = text.slice(h.start, h.end)
    if (!h.tone || h.start < at || resolveTextPreview(part)?.owner !== owner) continue
    out.push(text.slice(at, h.start), <span key={h.start} className={TONE_CLASS[h.tone]}>{part}</span>)
    at = h.end
  }
  out.push(text.slice(at))
  return <>{out}</>
}
