/**
 * The room a link-preview card takes when it stands as a block in the chat
 * (`linkPreviewBlock.ts`): the open gaps, and the marks that draw them.
 *
 * A gap is one attribute (`data-link-preview-gap`) and one custom property
 * (`--link-preview-gap`) on the block of text the card's label is in (its
 * paragraph, list item, quote or heading; a table's wrapper), which
 * `chat-transcript.css` draws as that much room under the block's text. No
 * node is added to a rendered message. The marks are written from the store
 * here, again after every commit of a rendered message (`useBlockGaps`): a row
 * that left the list's window and came back is a new node. Never in a copy the
 * measure farm draws.
 *
 * Kept apart from `linkPreviewBlock.ts` so the message renderer, which every
 * page that shows markdown loads, takes only this.
 *
 * @module linkPreview/linkPreviewGaps
 */
import { useLayoutEffect } from 'react'
import type { MessageRef } from './linkPreviewProtocol'

export const BLOCK_GAP_ATTR = 'data-link-preview-gap'
const GAP_VAR = '--link-preview-gap'
const SESSION_PREFIX = 'dashboard:'
const FARM = '[data-farm-index]'
const SCOPE = '[data-link-preview-scope]'
const LABEL = '[data-link-preview-text]'
/** A chat row, as the list marks it. */
export const ROW = '[data-display-index]'

/** The label a block stands under: the chat, the message, the label's text and
 *  which of its copies in that message (0 for the first). */
export interface BlockTarget {
  slot: string
  message: MessageRef
  text: string
  nth: number
}

export const sameTarget = (a: BlockTarget, b: BlockTarget) =>
  a.slot === b.slot && a.message.ts === b.message.ts && a.message.id === b.message.id && a.text === b.text && a.nth === b.nth

/** The open gaps, by provider key. */
const gaps = new Map<string, { target: BlockTarget; px: number }>()
/** Some element carries a mark, so a write with no gap left still has one to take off. */
let marked = false

/** The rendered messages `t` names, the measure farm's copies left out. */
export function scopesOf(t: BlockTarget): HTMLElement[] {
  const session = SESSION_PREFIX + t.slot
  const out: HTMLElement[] = []
  for (const scope of document.querySelectorAll<HTMLElement>(SCOPE)) {
    if (scope.getAttribute('data-link-preview-session') !== session) continue
    if (scope.getAttribute('data-link-preview-ts') !== t.message.ts) continue
    const mid = scope.getAttribute('data-link-preview-mid')
    if (t.message.id && mid && mid !== t.message.id) continue
    if (!scope.closest(FARM)) out.push(scope)
  }
  return out
}

/** Every copy of the label `text` in `scopes`, in document order. */
export function labelsIn(scopes: HTMLElement[], text: string): HTMLElement[] {
  const out: HTMLElement[] = []
  for (const scope of scopes) {
    for (const span of scope.querySelectorAll<HTMLElement>(LABEL)) {
      if (span.closest(SCOPE) === scope && (span.textContent ?? '') === text) out.push(span)
    }
  }
  return out
}

/** The block of text a label sits in, which its gap opens under; null in a
 *  farm copy and for a label in no block. */
export function blockOf(span: Element): HTMLElement | null {
  if (span.closest(FARM)) return null
  const scope = span.closest(SCOPE)
  const el = span.closest<HTMLElement>('.markdown-table') ?? span.closest<HTMLElement>('table') ?? span.closest<HTMLElement>('p, li, blockquote, h1, h2, h3, h4, h5, h6')
  return el && scope && scope !== el && scope.contains(el) ? el : null
}

/** The block `t` names, when its message is on the page. */
export function blockEl(t: BlockTarget): HTMLElement | null {
  const span = labelsIn(scopesOf(t), t.text)[t.nth]
  return span ? blockOf(span) : null
}

/** The provider's open gap, if it has one. */
export function gapOf(key: string): { target: BlockTarget; px: number } | undefined {
  return gaps.get(key)
}

const gapListeners = new Set<() => void>()
/** Told when a block opens, moves to another message or closes; not when its height changes. */
export function onGapsChange(listener: () => void): () => void {
  gapListeners.add(listener)
  return () => { gapListeners.delete(listener) }
}
const tellGaps = () => { for (const l of [...gapListeners]) l() }

/** The messages of `slot` that hold an open block, as one string (`ts`, then
 *  `id`, per message), so a reader can compare two snapshots by value. */
export function openBlockMessages(slot: string | null): string {
  const out: string[] = []
  for (const { target } of gaps.values()) {
    if (target.slot === slot) out.push(`${target.message.ts}\n${target.message.id ?? ''}`)
  }
  return out.sort().join('\n')
}

/** Open the provider's gap under `target`, move it there, or change its height. */
export function setGap(key: string, target: BlockTarget, px: number): void {
  const was = gaps.get(key)?.target
  gaps.set(key, { target, px })
  writeMarks()
  if (!was || was.slot !== target.slot || was.message.ts !== target.message.ts || was.message.id !== target.message.id) tellGaps()
}

/** Close the provider's gap. */
export function clearGap(key: string): void {
  if (gaps.delete(key)) { writeMarks(); tellGaps() }
}

/** Write the marks the store asks for, and take off every other one. */
export function writeMarks(): void {
  if (!gaps.size && !marked) return
  const want = new Map<HTMLElement, number>()
  for (const g of gaps.values()) {
    const el = g.px > 0 ? blockEl(g.target) : null
    // Two providers' gaps under one block share the taller one's room.
    if (el) want.set(el, Math.max(want.get(el) ?? 0, g.px))
  }
  for (const el of document.querySelectorAll<HTMLElement>(`[${BLOCK_GAP_ATTR}]`)) {
    if (want.has(el)) continue
    el.removeAttribute(BLOCK_GAP_ATTR)
    el.style.removeProperty(GAP_VAR)
  }
  for (const [el, px] of want) {
    const value = `${px}px`
    if (!el.hasAttribute(BLOCK_GAP_ATTR)) el.setAttribute(BLOCK_GAP_ATTR, '')
    if (el.style.getPropertyValue(GAP_VAR) !== value) el.style.setProperty(GAP_VAR, value)
  }
  marked = want.size > 0
}

/** For every rendered message: the marks are written again after each of its
 *  commits. Costs one comparison while no block is open. */
export function useBlockGaps(): void {
  useLayoutEffect(() => { if (gaps.size || marked) writeMarks() })
}
