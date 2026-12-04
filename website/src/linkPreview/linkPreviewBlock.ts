/**
 * A link-preview card as a block in the chat: the card of a provider that
 * declares `block`, asked for by a click, a tap or the card's own step, stands
 * under the block of text its label is in, inside the chat's scroller, and the
 * text after it moves down. Nothing here is React's: no node is added to a
 * rendered message.
 *
 * - The gap (`linkPreviewGaps.ts`): the room under the label's block of text,
 *   a mark on that block which `chat-transcript.css` draws.
 * - The holder. A zero-height `position: relative` element at the top of the
 *   scroller's content (`TranscriptScrollShell`), registered here with the
 *   list's own "to the bottom" call. A chat without one has no blocks: its
 *   cards float as before.
 * - The box (`BlockBox`). One per provider, `position: absolute` in the
 *   holder, laid over the gap at the row's width: the card's frame, and under
 *   it the root Crew's answering bar is drawn in. Its height is the gap's.
 * - The scroll rule (measured 2026-12-02 on a real build). The list moves the
 *   view by a row's whole growth when the row's top is above the view, so a gap
 *   opened by a reader at the bottom would push its own question out of sight.
 *   After every change of the gap the box writes the scroll itself, in a
 *   ResizeObserver made at that change, so after the list's own observers and
 *   before paint: on opening the block and its gap are kept where they are
 *   when they fit the room, else centred, top first when taller than the room;
 *   on a change of height and on closing the block's top goes back to where
 *   it was. A block opened at the bottom and closed at the bottom ends with
 *   the list's own call, which is what makes the list follow again.
 * - The person's own scroll is never taken back. Their scroll input (a wheel,
 *   a finger, a scrolling key, the scroll bar) ends the change still settling,
 *   and while their scroll runs a change of height or a closing writes no
 *   scroll at all: only a movement the list made is undone.
 * - A block ends with its chat: when the chat on the page is another one, and
 *   when the chat no longer holds the block's reply (deleted, or written again).
 *
 * shortcut: two providers' blocks under one block of text share its gap (the
 * taller one's room, the boxes laid over each other); no two providers have
 * claimed one label.
 *
 * @module linkPreview/linkPreviewBlock
 */
import { attachUserScrollIntent, type ScrollIntentDirection } from '../utils/searchScroll'
import { answersPage, onAnswersPageChange } from './answering/answersPage'
import { cardRoom } from './linkPreviewPlace'
import type { MessageRef } from './linkPreviewProtocol'
import { BLOCK_GAP_ATTR, ROW, blockEl, blockOf, clearGap, gapOf, labelsIn, sameTarget, scopesOf, setGap, writeMarks, type BlockTarget } from './linkPreviewGaps'

export const BLOCK_HOLDER_ATTR = 'data-link-preview-holder'
const BOX_ATTR = 'data-link-preview-block'
const BAR_ATTR = 'data-link-preview-block-bar'
/** A label missing this long from a reply that is on the page ends its block. */
export const LABEL_GONE_MS = 1500
/** A closed block's gap stays this long, so a click on the next label moves it instead of closing and opening. */
export const CLOSE_GRACE_MS = 80
/** How near the scroll's end counts as the reader being at the bottom. */
const AT_BOTTOM_PX = 2
/** The scroll is the person's own this long after their last scroll input, and
 *  after each scroll event that follows it (a key's glide, a finger's coast). */
export const HAND_SCROLL_MS = 200
/** Scroll events carry the person's scroll on no longer than this after their
 *  last input: past it a scroll is the list's own again (a reply being followed). */
export const HAND_COAST_MS = 3000
/** How often a block whose reply is not rendered asks its chat whether the reply is still there. */
const REPLY_CHECK_MS = 250

interface HolderHooks {
  /** The list's own scroll to the bottom, which makes it follow the bottom again. */
  toBottom(): void
  /** Whether the chat still holds a message stamped `ts`, rendered or not.
   *  Omitted: not known, and a block whose reply is not rendered waits for it. */
  has?(ts: string): boolean
}
const holders = new WeakMap<Element, HolderHooks>()

/** The scroll shell's holder element, with its list's call. Returns its undo. */
export function registerBlockHolder(el: HTMLElement, hooks: HolderHooks): () => void {
  holders.set(el, hooks)
  return () => { if (holders.get(el) === hooks) holders.delete(el) }
}

function holderOf(el: Element): HTMLElement | null {
  for (let p = el.parentElement; p; p = p.parentElement) {
    for (const c of p.children) {
      if (c.hasAttribute(BLOCK_HOLDER_ATTR)) return holders.has(c) ? (c as HTMLElement) : null
    }
  }
  return null
}

/** Whether this screen is a desk screen, for a provider whose card stands as a
 *  block there only (`block: 'desk'`): the desktop form (`phoneForm`, the
 *  layer's `useIsMobile()`, the one form signal of `website/docs/narrow-viewport.md`)
 *  and a fine primary pointer, so a phone and a touch tablet are not. Asked at
 *  each show; a block already standing is not asked again. */
export function deskScreen(phoneForm: boolean): boolean {
  if (phoneForm || typeof window.matchMedia !== 'function') return false
  return window.matchMedia('(pointer: fine)').matches
}

/** Where a card asked for at the label `span` stands as a block: its chat's
 *  holder and the label's name. Null when it cannot (a chat with no holder, a
 *  farm copy, a label in no block or no row): the card floats. */
export function blockSpot(span: HTMLElement, slot: string, message: MessageRef): { holder: HTMLElement; target: BlockTarget } | null {
  const row = blockOf(span)?.closest(ROW)
  const holder = row ? holderOf(row) : null
  if (!holder) return null
  const text = span.textContent ?? ''
  const nth = labelsIn(scopesOf({ slot, message, text, nth: 0 }), text).indexOf(span)
  return nth < 0 ? null : { holder, target: { slot, message, text, nth } }
}

/** The root Crew's answering bar is drawn in for the card frame `frame`, when
 *  that card stands as a block. */
export function blockBarRoot(frame: Element): HTMLElement | null {
  return frame.closest(`[${BOX_ATTR}]`)?.querySelector<HTMLElement>(`[${BAR_ATTR}]`) ?? null
}

const atBottom = (sc: HTMLElement) => sc.scrollHeight - sc.scrollTop - sc.clientHeight < AT_BOTTOM_PX

/** Scroll `sc` so the block at `r`, `height` tall with its gap, stands in the
 *  room its chat leaves free: at `want` when it fits there, else centred, top
 *  first when it is taller than the room. */
function land(sc: HTMLElement, r: DOMRect, height: number, want: number | null): void {
  const box = sc.getBoundingClientRect()
  // The room of the block's column, asked from the scroller's middle: the
  // header is above it and the message box below, wherever the block is now.
  const room = cardRoom({ left: r.left, top: box.top + box.height / 2, width: r.width, height: 0 })
  let top = want
  if (top === null || top < room.top || top + height > room.bottom) {
    top = height > room.bottom - room.top ? room.top : (room.top + room.bottom - height) / 2
  }
  const delta = r.top - top
  if (Math.abs(delta) >= 1) sc.scrollTop += delta
}

/** A step of the provider `key`, whose block is open, to the label `span`:
 *  bring that label's block into the room as it will stand once the gap is
 *  under it, so nothing moves again when the gap arrives. False when the
 *  provider has no open block: the caller centres the label itself. */
export function centreBlockFor(key: string, span: HTMLElement): boolean {
  const gap = gapOf(key)
  const el = gap ? blockOf(span) : null
  const row = el?.closest(ROW)
  const sc = row ? holderOf(row)?.parentElement : null
  if (!gap || !el || !sc) return false
  const r = el.getBoundingClientRect()
  land(sc, r, r.height + (el.hasAttribute(BLOCK_GAP_ATTR) ? 0 : gap.px), null)
  return true
}

/** One provider's block: the box in the holder, its gap, and the scroll rule. */
export class BlockBox {
  readonly el: HTMLDivElement
  /** The card's frame is appended here, and stays: moving a frame reloads it. */
  readonly frameRoot: HTMLDivElement
  /** The row's width the box was last laid out at; what the card is told. */
  width = 0
  private readonly inner: HTMLDivElement
  private readonly sized: ResizeObserver | null
  private target: BlockTarget | null = null
  private shown = false
  private px = 0
  private raf = 0
  private seq = 0
  private rows: ResizeObserver | null = null
  private watched: Element | null = null
  /** The change of the gap still settling: where the block's top was, and
   *  whether it is an opening (centred when it does not fit there). */
  private pending: { want: number | null; centre: boolean } | null = null
  private openedAtBottom = false
  private missingSince = 0
  private closing: number | undefined
  /** The person's own scroll: when their last scroll input was, until when the
   *  scroll is theirs, and whether they hold the scroll bar. */
  private inputAt = -Infinity
  private handUntil = -Infinity
  private grabbed = false
  private askedAt = -Infinity
  private goneAsks = 0
  private readonly detach: Array<() => void> = []

  /** `onGone`: the block cannot stand any more. `chatStays` is true when the
   *  chat on the page is still the block's (its label left a reply that is on
   *  the page, or the chat no longer holds the reply); it is not when the chat
   *  itself went (its holder, or another chat on the page). */
  constructor(readonly holder: HTMLElement, private readonly key: string, private readonly onGone: (chatStays?: boolean) => void) {
    const div = () => document.createElement('div')
    this.el = div()
    this.el.setAttribute(BOX_ATTR, key)
    // `z-index: 1`: without one the reply's own text is hit before the frame.
    Object.assign(this.el.style, { position: 'absolute', zIndex: '1', left: '0px', top: '0px', width: '0px' })
    this.inner = div()
    this.inner.style.padding = '8px 0 4px'
    this.frameRoot = div()
    const bar = div()
    bar.setAttribute(BAR_ATTR, '')
    this.inner.append(this.frameRoot, bar)
    this.el.append(this.inner)
    this.draw(false)
    holder.append(this.el)
    // The frame's height and the bar's make the gap's.
    this.sized = typeof ResizeObserver === 'undefined' ? null : new ResizeObserver(() => this.sync())
    this.sized?.observe(this.inner)
    const sc = holder.parentElement
    if (sc) {
      // A scroll event carries the person's scroll on: one that follows their
      // input (a key's glide, a finger's coast), and every one while they hold
      // the scroll bar, where it also ends the change still settling.
      const onScroll = () => {
        const now = performance.now()
        if (this.grabbed) this.pending = null
        if (this.grabbed || (now < this.handUntil && now - this.inputAt < HAND_COAST_MS)) this.handUntil = now + HAND_SCROLL_MS
      }
      // A press on the scroller itself, on none of its content, is a press on
      // its scroll bar where the bar takes no room (the helper sees only a bar
      // that does). It is added after the helper's own listener, so it runs last.
      const onDown = (e: Event) => { if (e.target === sc) this.hand('grab') }
      const onUp = () => { this.grabbed = false }
      this.detach.push(attachUserScrollIntent(sc, (dir) => this.hand(dir)))
      sc.addEventListener('scroll', onScroll, { passive: true })
      sc.addEventListener('pointerdown', onDown, { passive: true })
      window.addEventListener('pointerup', onUp, true)
      window.addEventListener('pointercancel', onUp, true)
      this.detach.push(
        () => sc.removeEventListener('scroll', onScroll),
        () => sc.removeEventListener('pointerdown', onDown),
        () => window.removeEventListener('pointerup', onUp, true),
        () => window.removeEventListener('pointercancel', onUp, true),
      )
    }
    this.detach.push(onAnswersPageChange(() => { if (this.elsewhere()) this.left() }))
  }

  /** The chat went from under the block. What a closing block does for its own
   *  chat (the list's call at the bottom) is not for the chat that is there now. */
  private left(): void {
    this.openedAtBottom = false
    this.onGone()
  }

  /** Point the box at a label. An open gap moves there in one change. */
  aim(target: BlockTarget): void {
    if (gapOf(this.key) && !(this.target && sameTarget(this.target, target))) this.change(target, true)
    else this.target = target
    this.place()
  }

  /** The card is ready to be seen: the gap opens under its label. */
  open(): void {
    window.clearTimeout(this.closing)
    this.closing = undefined
    this.shown = true
    if (!this.target) return
    if (gapOf(this.key)) this.sync()
    else {
      this.px = this.measure()
      const sc = this.holder.parentElement
      this.openedAtBottom = !!sc && atBottom(sc)
      this.change(this.target, true)
      if (!this.raf) this.raf = requestAnimationFrame(this.tick)
    }
    this.place()
  }

  /** The card went: its box is hidden now, and its gap closes unless the box
   *  is opened again within `CLOSE_GRACE_MS`. */
  close(): void {
    this.shown = false
    this.draw(false)
    if (!gapOf(this.key) || this.closing !== undefined) return
    this.closing = window.setTimeout(() => {
      this.closing = undefined
      if (this.shown) return
      this.change(null, false)
      cancelAnimationFrame(this.raf)
      this.raf = 0
    }, CLOSE_GRACE_MS)
  }

  /** The frame's height or the bar's changed: the gap follows now. */
  sync(): void {
    const px = this.measure()
    if (px === this.px) return
    this.px = px
    if (gapOf(this.key) && this.target) this.change(this.target, false)
  }

  dispose(): void {
    window.clearTimeout(this.closing)
    cancelAnimationFrame(this.raf)
    this.raf = 0
    this.seq += 1
    this.pending = null
    for (const off of this.detach.splice(0)) off()
    this.sized?.disconnect()
    this.rows?.disconnect()
    clearGap(this.key)
    this.el.remove()
  }

  /** The person's own scroll input. Any of it ends the change still settling;
   *  one that names a movement (a wheel, a finger's path, a scrolling key, the
   *  scroll bar) makes the scroll that follows theirs too. */
  private hand(dir?: ScrollIntentDirection): void {
    this.pending = null
    this.grabbed = dir === 'grab'
    if (!dir) return
    this.inputAt = performance.now()
    this.handUntil = this.inputAt + HAND_SCROLL_MS
  }

  /** The scroll that runs now is the person's own. */
  private byHand(): boolean {
    return performance.now() < this.handUntil
  }

  /** The block is open and the chat on the page is another chat. Where no
   *  chat is named (a split view, between two chats) it is not known, and the
   *  reply check below is what ends a block. Once closed it is not asked again. */
  private elsewhere(): boolean {
    const page = answersPage()
    return this.shown && !!this.target && page !== null && page.slot !== this.target.slot
  }

  /** The chat no longer holds the block's reply. Asked a few times a second,
   *  only while the reply is not rendered, and believed the second time in a
   *  row: a list that is loading again is not a reply that went. */
  private replyGone(now: number): boolean {
    if (!this.shown || !this.target || now - this.askedAt < REPLY_CHECK_MS) return false
    this.askedAt = now
    const gone = holders.get(this.holder)?.has?.(this.target.message.ts) === false
    this.goneAsks = gone ? this.goneAsks + 1 : 0
    return this.goneAsks > 1
  }

  private measure(): number {
    return Math.ceil(this.inner.getBoundingClientRect().height)
  }

  /** One change of the gap: to `next` (opened, moved, or its height), or closed. */
  private change(next: BlockTarget | null, centre: boolean): void {
    const el = next ? blockEl(next) : this.target ? blockEl(this.target) : null
    // While the person scrolls, a change of height or a closing keeps no place:
    // the top it would go back to is already behind their scroll.
    const theirs = !centre && this.byHand()
    this.pending = { want: el && !theirs ? el.getBoundingClientRect().top : null, centre }
    if (next) {
      this.target = next
      setGap(this.key, next, this.px)
    } else clearGap(this.key)
    this.watch(el)
    // The observer above answers in this frame; this is for a page without one,
    // and what ends the change.
    const seq = ++this.seq
    requestAnimationFrame(() => requestAnimationFrame(() => {
      if (seq !== this.seq) return
      this.settle()
      this.pending = null
      if (next) return
      this.rows?.disconnect()
      this.rows = null
      this.watched = null
      const sc = this.holder.parentElement
      if (this.openedAtBottom && sc && atBottom(sc)) holders.get(this.holder)?.toBottom()
      this.openedAtBottom = false
    }))
  }

  /** Watch the block's row with an observer made now: after every observer the
   *  list has, so it answers after the list's own reaction in the same frame. */
  private watch(el: Element | null): void {
    this.rows?.disconnect()
    this.rows = null
    const row = el?.closest(ROW) ?? null
    this.watched = row
    if (!el || !row || typeof ResizeObserver === 'undefined') return
    this.rows = new ResizeObserver(() => {
      this.settle()
      this.place()
    })
    this.rows.observe(row)
    this.rows.observe(el)
  }

  /** The scroll rule, for the change still settling. */
  private settle(): void {
    const p = this.pending
    const el = this.target ? blockEl(this.target) : null
    const sc = this.holder.parentElement
    if (!p || !el || !sc || p.want === null) return
    const r = el.getBoundingClientRect()
    if (p.centre) land(sc, r, r.height, p.want)
    else if (Math.abs(r.top - p.want) >= 1) sc.scrollTop += r.top - p.want
  }

  /** Every frame while the gap is open: the label's block is found again (its
   *  row may have left the window, or come back as a new node) and the box is
   *  laid over its gap. */
  private readonly tick = (): void => {
    this.raf = requestAnimationFrame(this.tick)
    if (!this.holder.isConnected || this.elsewhere()) { this.left(); return }
    if (!this.target || !gapOf(this.key)) return
    const el = blockEl(this.target)
    if (el) {
      this.missingSince = 0
      if (!el.hasAttribute(BLOCK_GAP_ATTR)) writeMarks()
      if (el.closest(ROW) !== this.watched) this.watch(el)
    } else if (scopesOf(this.target).length > 0) {
      // The reply is on the page and the label is not in it any more. A row
      // out of the list's window is not this: its block comes back with it.
      const now = performance.now()
      if (!this.missingSince) this.missingSince = now
      else if (now - this.missingSince > LABEL_GONE_MS) { this.missingSince = 0; this.onGone(true); return }
    } else {
      this.missingSince = 0
      if (this.replyGone(performance.now())) { this.goneAsks = 0; this.onGone(true); return }
    }
    this.place(el)
  }

  /** Lay the box over the gap: the row's content box wide, from the gap's top. */
  private place(el: HTMLElement | null = this.target ? blockEl(this.target) : null): void {
    const row = el?.closest<HTMLElement>(ROW) ?? null
    if (!el || !row) { this.draw(false); return }
    const rr = row.getBoundingClientRect()
    const hr = this.holder.getBoundingClientRect()
    const br = el.getBoundingClientRect()
    const rs = getComputedStyle(row)
    const es = getComputedStyle(el)
    const px = (v: string) => parseFloat(v) || 0
    const open = el.hasAttribute(BLOCK_GAP_ATTR)
    const width = Math.max(0, Math.round(rr.width - px(rs.paddingLeft) - px(rs.paddingRight)))
    const style = {
      left: `${Math.round(rr.left + px(rs.paddingLeft) - hr.left)}px`,
      // The gap is the last thing inside the block's own padding and border.
      top: `${Math.round(br.bottom - px(es.paddingBottom) - px(es.borderBottomWidth) - (open ? this.px : 0) - hr.top)}px`,
      width: `${width}px`,
    }
    const s = this.el.style
    if (s.left !== style.left || s.top !== style.top || s.width !== style.width) Object.assign(s, style)
    this.width = width
    this.draw(this.shown && open)
  }

  /** Hidden, the box keeps its width (the card lays itself out before it is
   *  seen) and takes no height, so it adds nothing to what the chat scrolls. */
  private draw(visible: boolean): void {
    const s = this.el.style
    const next = visible ? 'visible' : 'hidden'
    if (s.visibility === next) return
    Object.assign(s, visible
      ? { visibility: 'visible', height: 'auto', overflow: 'visible', pointerEvents: 'auto' }
      : { visibility: 'hidden', height: '0px', overflow: 'hidden', pointerEvents: 'none' })
  }
}
