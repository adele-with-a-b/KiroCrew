/**
 * A stand-in chat for the tests of a link-preview card as a block: a scroller
 * with the holder, rows with rendered replies and their labels, and frames run
 * by hand. The test DOM lays nothing out, so a test gives the boxes it needs.
 */
import { vi } from 'vitest'
import { setAnswersPage } from '../linkPreview/answering/answersPage'
import { BLOCK_HOLDER_ATTR, registerBlockHolder } from '../linkPreview/linkPreviewBlock'

export const SLOT = 'chat-7'

export interface TestChat {
  sc: HTMLElement
  holder: HTMLElement
  list: HTMLElement
  toBottom: ReturnType<typeof vi.fn>
  /** The stamps of the messages the chat holds, rendered or not: what the holder's `has` answers from. */
  held: Set<string>
  undo: () => void
}

/** Say which chat is on the page, as the chat page does. */
export function showChat(slot: string): () => void {
  return setAnswersPage({ slot, chatTitle: 'garden-log', send: async () => ({ kind: 'refused' }) })
}

/** A chat's scroller with its registered holder first, then the list; it is
 *  the chat on the page. `held`: the holder answers `has` from that set (a
 *  holder without one does not know which messages its chat holds). */
export function makeChat(register = true, held?: Set<string>): TestChat {
  const sc = document.createElement('div')
  const holder = document.createElement('div')
  holder.setAttribute(BLOCK_HOLDER_ATTR, '')
  const list = document.createElement('div')
  sc.append(holder, list)
  document.body.append(sc)
  const toBottom = vi.fn()
  const hooks = held ? { toBottom, has: (ts: string) => held.has(ts) } : { toBottom }
  const undo = register ? registerBlockHolder(holder, hooks) : () => {}
  showChat(SLOT)
  return { sc, holder, list, toBottom, held: held ?? new Set(), undo }
}

/** A row with one rendered reply of the chat `slot`, stamped `ts`. Labels are
 *  written `<span data-link-preview-text>[Q4a]</span>` in `html`. */
export function addReply(parent: HTMLElement, ts: string, html: string, slot = SLOT): { row: HTMLElement; scope: HTMLElement } {
  const row = document.createElement('div')
  row.setAttribute('data-display-index', '0')
  const scope = document.createElement('div')
  scope.setAttribute('data-link-preview-scope', '')
  scope.setAttribute('data-link-preview-session', `dashboard:${slot}`)
  scope.setAttribute('data-link-preview-ts', ts)
  // Parsed apart and brought into this document: nothing here writes HTML into a live node.
  const parsed = new DOMParser().parseFromString(html, 'text/html')
  scope.replaceChildren(...[...parsed.body.childNodes].map((node) => document.importNode(node, true)))
  row.append(scope)
  parent.append(row)
  return { row, scope }
}

export const label = (text: string) => `<span data-link-preview-text>${text}</span>`

/** The label spans reading `text`, in document order. */
export function spans(text: string, root: ParentNode = document): HTMLElement[] {
  return [...root.querySelectorAll<HTMLElement>('[data-link-preview-text]')].filter((s) => s.textContent === text)
}

/** Give `el` a box. `box` may be a function, read at each call. */
export function setRect(el: Element, box: Partial<DOMRect> | (() => Partial<DOMRect>)): void {
  el.getBoundingClientRect = () => {
    const b = typeof box === 'function' ? box() : box
    const left = b.left ?? 0
    const top = b.top ?? 0
    const width = b.width ?? 0
    const height = b.height ?? 0
    return { left, top, width, height, right: left + width, bottom: top + height, x: left, y: top, toJSON() { return {} } } as DOMRect
  }
}

/** Give a scroller its sizes; `scrollTop` stays writable. */
export function setScroll(sc: HTMLElement, scrollHeight: number, clientHeight: number, scrollTop: number): void {
  Object.defineProperty(sc, 'scrollHeight', { configurable: true, value: scrollHeight })
  Object.defineProperty(sc, 'clientHeight', { configurable: true, value: clientHeight })
  Object.defineProperty(sc, 'scrollTop', { configurable: true, writable: true, value: scrollTop })
}

/** Animation frames run by hand, and the clock they read. */
export function installFrames(): { run: (times?: number) => void; clock: { now: number } } {
  let queue = new Map<number, FrameRequestCallback>()
  let running: Map<number, FrameRequestCallback> | null = null
  let next = 0
  const clock = { now: 1000 }
  vi.stubGlobal('requestAnimationFrame', (cb: FrameRequestCallback) => { queue.set(++next, cb); return next })
  vi.stubGlobal('cancelAnimationFrame', (id: number) => { queue.delete(id); running?.delete(id) })
  vi.spyOn(performance, 'now').mockImplementation(() => clock.now)
  return {
    clock,
    /** Run the frames asked for so far, `times` rounds: a frame asked for inside one runs in the next. */
    run(times = 1) {
      for (let i = 0; i < times; i++) {
        running = queue
        queue = new Map()
        for (const cb of running.values()) cb(clock.now)
        running = null
      }
    },
  }
}
