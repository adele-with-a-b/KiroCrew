/**
 * Draws the marks after an app's labels in the chat on screen (`answerMarksStore.ts`):
 * "kept: <words>", "Sending…", and after the send the label dimmed with a check
 * and "You: <words>", or "Delivery not confirmed yet." when its answer was lost.
 *
 * A mark is attributes on the label's own span (`data-answer-mark` with the
 * state, `data-answer-mark-text` with Crew's words), and a style rule draws the
 * words after the label (`chat-transcript.css`). None of it is the message's
 * text, so copy, the message actions and find-in-chat read the message as
 * before. The check is lucide's `Check`, drawn as the rule's mask
 * (`--answer-mark-check`), so it takes a theme token like any other icon.
 *
 * A screen reader gets the mark as the label's description: the drawn words
 * carry an empty alt text, and `aria-describedby` points at a hidden line this
 * layer writes for each mark. `aria-description` would be shorter, but it is
 * not carried everywhere, and the same choice is made in `ImageCommentLayer`.
 *
 * The spans are the chat's to make and remake (a row scrolled back into view, a
 * reply re-rendered), so the marks are written again after each change to the
 * page's DOM, on the next frame. Only a span in the chat on screen whose message
 * (`ts`, and `mid` when both have one) and whole text a mark names, and whose
 * label is that mark's app's, is marked.
 *
 * @module linkPreview/answering/AnswerMarks
 */
import { useLayoutEffect, useRef } from 'react'
import { Check } from 'lucide-react'
import { i18nT } from '../../i18n/t'
import { resolveTextPreview, subscribeTextPatterns, textPatternGeneration } from '../textPatterns'
import { answerMarks, answerMarksChat, sentMarks, subscribeAnswerMarks, type AnswerMark, type MarkRow, type OwnerOf } from './answerMarksStore'
import { answersPage, onAnswersPageChange } from './answersPage'

/** The session key prefix a chat message's preview scope carries (`LinkPreviewLayer`). */
const SESSION_PREFIX = 'dashboard:'
/** The id of the hidden line a marked label is described by, by its place. */
const DESCRIPTION_ID = 'kc-answer-mark-'
const MARK_ATTRS = ['data-answer-mark', 'data-answer-mark-text', 'aria-describedby'] as const

const ownerOf: OwnerOf = (text) => resolveTextPreview(text)?.owner ?? null

/** What one mark says: the words drawn after the label, and the line a screen
 *  reader hears (the drawn one says nothing about the check icon). */
export function markWords(mark: AnswerMark): { shown: string; said: string } {
  const words = mark.words
  if (mark.state === 'sending') {
    const sending = i18nT('components.linkPreview.answering.sending')
    return { shown: sending, said: sending }
  }
  if (mark.state === 'unconfirmed') {
    // The chat's own words for a send whose answer was lost.
    const unconfirmed = i18nT('pages.chatPage.delivery_unconfirmed_pending')
    return { shown: unconfirmed, said: unconfirmed }
  }
  if (mark.state === 'sent') {
    return {
      shown: i18nT('components.linkPreview.answering.mark_sent', { words }),
      said: i18nT('components.linkPreview.answering.mark_sent_said', { words }),
    }
  }
  const kept = i18nT('components.linkPreview.answering.mark_kept', { words })
  return { shown: kept, said: kept }
}

function put(el: HTMLElement, name: string, value: string): void {
  if (el.getAttribute(name) !== value) el.setAttribute(name, value)
}

function unmarkSpan(span: HTMLElement): void {
  for (const name of MARK_ATTRS) span.removeAttribute(name)
  span.style.removeProperty('--answer-mark-check')
}

export interface DrawOptions {
  /** The check icon's own markup as a CSS image, for the sent mark's mask. */
  check?: string
  /** The hidden element this layer writes each mark's spoken line into. */
  descriptions?: HTMLElement | null
}

/**
 * Mark the label spans under `root` that `marks` name in chat `chat`, and
 * unmark every other span that carries a mark. The first mark naming a label
 * wins. With `chat` null every mark goes.
 */
export function drawAnswerMarks(root: ParentNode, chat: string | null, marks: readonly AnswerMark[], opts: DrawOptions = {}): void {
  const want = new Map<HTMLElement, AnswerMark>()
  if (chat && marks.length) {
    for (const scope of root.querySelectorAll<HTMLElement>('[data-link-preview-scope]')) {
      if (scope.getAttribute('data-link-preview-session') !== SESSION_PREFIX + chat) continue
      const ts = scope.getAttribute('data-link-preview-ts')
      const mid = scope.getAttribute('data-link-preview-mid')
      const here = marks.filter((m) => m.message.ts === ts && (!m.message.id || !mid || m.message.id === mid))
      if (!here.length) continue
      for (const span of scope.querySelectorAll<HTMLElement>('[data-link-preview-text]')) {
        if (span.closest('[data-link-preview-scope]') !== scope || want.has(span)) continue
        const text = span.textContent ?? ''
        const mark = here.find((m) => m.text === text && ownerOf(text) === m.owner)
        if (mark) want.set(span, mark)
      }
    }
  }
  for (const span of root.querySelectorAll<HTMLElement>('[data-answer-mark]')) if (!want.has(span)) unmarkSpan(span)
  const said: string[] = []
  for (const [span, mark] of want) {
    const words = markWords(mark)
    const id = DESCRIPTION_ID + said.length
    said.push(words.said)
    put(span, 'data-answer-mark', mark.state)
    put(span, 'data-answer-mark-text', words.shown)
    put(span, 'aria-describedby', id)
    if (opts.check && span.style.getPropertyValue('--answer-mark-check') !== opts.check) {
      span.style.setProperty('--answer-mark-check', opts.check)
    }
  }
  const box = opts.descriptions
  if (!box) return
  // One hidden line per mark, in the order the labels were marked. The lines are
  // this layer's own DOM: the element React renders for them has no children.
  while (box.childElementCount > said.length) box.lastElementChild?.remove()
  said.forEach((line, i) => {
    const el = box.children[i] ?? box.appendChild(document.createElement('span'))
    put(el as HTMLElement, 'id', DESCRIPTION_ID + i)
    if (el.textContent !== line) el.textContent = line
  })
}

/** The marks for the chat on screen: the page's own first, then the sent ones
 *  its loaded rows record. A page mark whose send was not confirmed goes once a
 *  loaded row records that send (the same label with the same words). The rows
 *  are walked again only when the chat, the labels' owners or the rows changed
 *  (`sentOf`). */
function marksOnScreen(): { chat: string | null; marks: readonly AnswerMark[] } {
  const page = answersPage()
  if (!page) return { chat: null, marks: [] }
  const own = answerMarksChat() === page.slot ? answerMarks() : []
  const sent = sentOf(page.slot, page.rows?.() ?? [])
  const proven = (m: AnswerMark) => m.state === 'unconfirmed' && sent.some((s) => s.message.ts === m.message.ts && s.text === m.text && s.words === m.words)
  return { chat: page.slot, marks: [...own.filter((m) => !proven(m)), ...sent] }
}

let readSlot: string | null = null
let readRows: readonly MarkRow[] | null = null
let readGeneration = -1
let readSent: AnswerMark[] = []
function sentOf(slot: string, rows: readonly MarkRow[]): AnswerMark[] {
  const generation = textPatternGeneration()
  const same = slot === readSlot && generation === readGeneration
  // A reply coming in makes a new rows array at each change but adds no row: when
  // the last walk found no sent mark and the count holds, there is none to draw,
  // and the rows are not walked. A row added or gone is walked again, so a sent
  // mark comes back after a reload.
  // shortcut: a sent record written into a row already loaded shows once a row is
  // added; key on a row version if rows start changing their meta in place.
  if (same && (rows === readRows || (!readSent.length && rows.length === readRows?.length))) return readSent
  readSlot = slot
  readRows = rows
  readGeneration = generation
  readSent = sentMarks(rows, ownerOf)
  return readSent
}

/** The lucide icon's own markup as a CSS image, for the sent mark's mask. */
function cssImage(el: Element | null): string {
  const svg = el?.querySelector('svg')
  return svg ? `url("data:image/svg+xml,${encodeURIComponent(new XMLSerializer().serializeToString(svg))}")` : ''
}

export default function AnswerMarks() {
  const iconRef = useRef<HTMLSpanElement | null>(null)
  const saidRef = useRef<HTMLDivElement | null>(null)
  useLayoutEffect(() => {
    const check = cssImage(iconRef.current)
    const descriptions = saidRef.current
    let raf = 0
    const draw = () => {
      raf = 0
      const { chat, marks } = marksOnScreen()
      // Nothing to draw and nothing drawn: no walk over the chat.
      if (!marks.length && !document.querySelector('[data-answer-mark]')) return
      drawAnswerMarks(document, chat, marks, { check, descriptions })
    }
    const soon = () => { if (!raf) raf = requestAnimationFrame(draw) }
    // Attributes are not watched: this layer's own writes do not wake it.
    const watch = typeof MutationObserver === 'undefined' ? null : new MutationObserver(soon)
    watch?.observe(document.body, { childList: true, subtree: true, characterData: true })
    const stops = [subscribeAnswerMarks(soon), onAnswersPageChange(soon), subscribeTextPatterns(soon)]
    soon()
    return () => {
      watch?.disconnect()
      for (const stop of stops) stop()
      if (raf) cancelAnimationFrame(raf)
      drawAnswerMarks(document, null, [], { descriptions })
    }
  }, [])
  return (
    <>
      <span ref={iconRef} hidden><Check aria-hidden="true" /></span>
      {/* The marks' spoken lines; written by this layer, so no children here. */}
      <div ref={saidRef} hidden data-answer-mark-descriptions="" />
    </>
  )
}
