/**
 * The per-chat state of the "Only my messages" view and the reading place it
 * holds across a press (`useOwnTurnsView`, `useOwnTurnsPlaceHold`).
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, renderHook } from '@testing-library/react'

import type { NeedsYouRow } from '../../../lib/needsYou'
import { requestOwnTurnsToggle } from '../../../lib/ownTurnsToggle'
import type { ChatMessage } from '../../../types'
import type { DisplayItem, OwnTurnsFold } from '../types'
import { groupDisplayItems } from '../groupDisplayItems'
import { createOwnTurnsFolder } from '../ownTurnsFold'
import { useOwnTurnsPlaceHold, useOwnTurnsView, type OwnTurnsView } from './useOwnTurnsView'
import { saveScrollAnchor } from '../../../hooks/virtualizer/ScrollAnchorCache'
import { clearGap, setGap } from '../../../linkPreview/linkPreviewGaps'

const msg = (role: string, ts: string, meta?: Record<string, unknown>) =>
  ({ role, content: ts, ts, cls: '', ...(meta ? { meta } : {}) }) as ChatMessage
const typedOnly = [msg('user', 't0', { human: true }), msg('assistant', 't1')]
const withCheckIn = [...typedOnly, msg('nudge', 't2'), msg('assistant', 't3'), msg('user', 't4', { human: true })]
const KEY = (slot: string) => `mc-own-turns:${slot}`

type Props = { activeSlot: string; messages: ChatMessage[]; shown: boolean; slot?: NeedsYouRow | null }
const mount = (over: Partial<Props> = {}) => renderHook(
  (props: Props) => useOwnTurnsView(props),
  { initialProps: { activeSlot: 'chat-a', messages: withCheckIn, shown: true, slot: null, ...over } },
)

beforeEach(() => localStorage.clear())
afterEach(() => { localStorage.clear(); vi.restoreAllMocks(); vi.unstubAllGlobals() })

describe('the switch of one chat', () => {
  it('starts off, changes no row and stores nothing until it is pressed', () => {
    const view = mount()
    expect(view.result.current.chip?.on).toBe(false)
    expect(view.result.current.rows).toBeUndefined()
    expect(localStorage.length).toBe(0)
  })

  it('a press turns it on and remembers it; the next turns it off and forgets it', () => {
    const view = mount()
    act(() => view.result.current.chip!.onToggle())
    expect(view.result.current.chip?.on).toBe(true)
    expect(view.result.current.rows?.on).toBe(true)
    expect(localStorage.getItem(KEY('chat-a'))).toBe('1')
    act(() => view.result.current.chip!.onToggle())
    expect(view.result.current.chip?.on).toBe(false)
    expect(view.result.current.rows).toBeUndefined()
    expect(localStorage.getItem(KEY('chat-a'))).toBeNull()
    expect(localStorage.length).toBe(0)
  })

  it('is each chat\'s own: another chat is off, and coming back finds it on', () => {
    const view = mount()
    act(() => view.result.current.chip!.onToggle())
    view.rerender({ activeSlot: 'chat-b', messages: withCheckIn, shown: true, slot: null })
    expect(view.result.current.chip?.on).toBe(false)
    expect(view.result.current.rows).toBeUndefined()
    view.rerender({ activeSlot: 'chat-a', messages: withCheckIn, shown: true, slot: null })
    expect(view.result.current.chip?.on).toBe(true)
    // A page opened later reads the same memory.
    expect(mount().result.current.chip?.on).toBe(true)
  })

  it('is not there in a chat with nothing to fold, remembered or not', () => {
    localStorage.setItem(KEY('chat-a'), '1')
    const view = mount({ messages: typedOnly })
    expect(view.result.current.chip).toBeNull()
    expect(view.result.current.rows).toBeUndefined()
    // It appears with the first turn nobody typed, as it was left.
    view.rerender({ activeSlot: 'chat-a', messages: withCheckIn, shown: true, slot: null })
    expect(view.result.current.chip?.on).toBe(true)
  })

  it('folds nothing where the title row does not draw it', () => {
    localStorage.setItem(KEY('chat-a'), '1')
    const view = mount({ shown: false })
    expect(view.result.current.chip).toBeNull()
    expect(view.result.current.rows).toBeUndefined()
    act(() => requestOwnTurnsToggle())
    expect(view.result.current.rows).toBeUndefined()
    expect(localStorage.getItem(KEY('chat-a'))).toBe('1')
  })
})

describe('the key', () => {
  it('presses the switch that is on screen', () => {
    const view = mount()
    act(() => requestOwnTurnsToggle())
    expect(view.result.current.chip?.on).toBe(true)
    act(() => requestOwnTurnsToggle())
    expect(view.result.current.chip?.on).toBe(false)
  })

  it('does nothing in a chat with nothing to fold', () => {
    const view = mount({ messages: typedOnly })
    act(() => requestOwnTurnsToggle())
    expect(view.result.current.rows).toBeUndefined()
    expect(localStorage.length).toBe(0)
  })
})

describe('fold lines', () => {
  const line = (open: boolean): OwnTurnsFold => ({ id: 'own-fold:t2', members: ['t2', 't6'], count: 2, open, needs: null })

  it('open one at a time, by every turn of the run, and leave the switch on', () => {
    const view = mount()
    act(() => view.result.current.chip!.onToggle())
    expect([...view.result.current.rows!.openIds]).toEqual([])
    act(() => view.result.current.toggleFold(line(false)))
    expect([...view.result.current.rows!.openIds].sort()).toEqual(['t2', 't6'])
    expect(view.result.current.chip?.on).toBe(true)
    act(() => view.result.current.toggleFold({ id: 'own-fold:t9', members: ['t9'], count: 1, open: false, needs: null }))
    expect([...view.result.current.rows!.openIds].sort()).toEqual(['t2', 't6', 't9'])
    act(() => view.result.current.toggleFold(line(true)))
    expect([...view.result.current.rows!.openIds]).toEqual(['t9'])
    expect(localStorage.length).toBe(1)
  })

  it('are closed again in another chat', () => {
    const view = mount()
    act(() => view.result.current.chip!.onToggle())
    act(() => view.result.current.toggleFold(line(false)))
    localStorage.setItem(KEY('chat-b'), '1')
    view.rerender({ activeSlot: 'chat-b', messages: withCheckIn, shown: true, slot: null })
    expect([...view.result.current.rows!.openIds]).toEqual([])
  })
})

describe('a jump to a row inside a closed line', () => {
  it('opens the line by every turn of its run, holding no reading place, and leaves the switch on', () => {
    localStorage.setItem(KEY('chat-a'), '1')
    const view = mount()
    const hold = vi.fn()
    view.result.current.beforeChangeRef.current = hold
    act(() => view.result.current.revealFold({ id: 'own-fold:t2', members: ['t2', 't6'], count: 2, open: false, needs: null }))
    expect([...view.result.current.rows!.openIds].sort()).toEqual(['t2', 't6'])
    expect(view.result.current.chip?.on).toBe(true)
    expect(hold).not.toHaveBeenCalled()
  })

  it('fills the page\'s opener, and empties it on unmount', () => {
    const revealRef = { current: null as ((fold: OwnTurnsFold) => void) | null }
    const view = renderHook(() => useOwnTurnsView({ activeSlot: 'chat-a', messages: withCheckIn, shown: true, slot: null, revealRef }))
    expect(revealRef.current).toBe(view.result.current.revealFold)
    view.unmount()
    expect(revealRef.current).toBeNull()
  })
})

describe('the reading place a chat is entered at', () => {
  it('on: a row inside a fold line opens that line from the first rows drawn', () => {
    localStorage.setItem(KEY('chat-a'), '1')
    saveScrollAnchor('chat-a', { key: 'a-t3', top: 40, alt: 'l-t3' })
    const view = mount()
    expect([...view.result.current.rows!.openIds]).toEqual(['t2'])
  })

  it('waits for the chat\'s rows when they are not loaded yet', () => {
    localStorage.setItem(KEY('chat-a'), '1')
    saveScrollAnchor('chat-a', { key: 'a-t3', top: 40 })
    const view = mount({ messages: [] })
    view.rerender({ activeSlot: 'chat-a', messages: withCheckIn, shown: true, slot: null })
    expect([...view.result.current.rows!.openIds]).toEqual(['t2'])
  })

  describe('in a turn nobody typed that is drawn in full', () => {
    const older = [...typedOnly, msg('nudge', 't2'), msg('assistant', 't3')]
    const lines = (messages: ChatMessage[], openIds: ReadonlySet<string>) =>
      createOwnTurnsFolder()(groupDisplayItems(messages).turns, messages, { openIds, msgKey: m => m.ts as string, needs: null })
        .flatMap(item => (item.kind === 'turn' && item.ownFold ? [item.ownFold] : []))
    // Entered with the place in the turn of t5, then the turn joins the run of t2.
    const enter = (first: ChatMessage[], later: ChatMessage[]) => {
      localStorage.setItem(KEY('chat-a'), '1')
      saveScrollAnchor('chat-a', { key: 'a-t6', top: 40, alt: 'l-t6' })
      const view = mount({ messages: first })
      expect([...view.result.current.rows!.openIds]).toEqual([])
      view.rerender({ activeSlot: 'chat-a', messages: later, shown: true, slot: null })
      const openIds = view.result.current.rows!.openIds
      expect([...openIds]).toEqual([])
      const now = lines(later, openIds)
      expect(now.map(l => l.open)).toEqual([false])
      expect(now[0].members).toEqual(expect.arrayContaining(['t2', 't5']))
    }

    it('one with an approval still waiting: opens nothing, and once it is answered the run is still closed', () => {
      const waiting = (meta: Record<string, unknown>) =>
        [...older, msg('nudge', 't5'), msg('assistant', 't6'), msg('permission', 't7', meta), msg('user', 't8', { human: true }), msg('assistant', 't9')]
      enter(waiting({ approval_id: 'a1' }), waiting({ approval_id: 'a1', resolved: 'allow' }))
    })
  })

  it('on a reply with a label, which stays drawn: opens nothing', () => {
    localStorage.setItem(KEY('chat-a'), '1')
    saveScrollAnchor('chat-a', { key: 'a-t6', top: 40, alt: 'l-t6' })
    const labelled = { ...msg('assistant', 't6'), content: '[R1] t6' } as ChatMessage
    const view = mount({ messages: [...typedOnly, msg('nudge', 't2'), msg('assistant', 't3'), msg('nudge', 't5'), labelled, msg('user', 't8', { human: true })] })
    expect([...view.result.current.rows!.openIds]).toEqual([])
  })

  // The newest turn and a turn whose error had no recovery fold like any other
  // turn nobody typed, so a place in one opens its line.
  for (const [what, tail] of [
    ['the newest turn', [msg('nudge', 't5'), msg('assistant', 't6')]],
    ['a turn whose error had no recovery', [msg('nudge', 't5'), msg('assistant', 't6'), msg('error', 't7'), msg('user', 't8', { human: true })]],
  ] as const) {
    it(`in ${what}: opens its line`, () => {
      localStorage.setItem(KEY('chat-a'), '1')
      saveScrollAnchor('chat-a', { key: 'a-t6', top: 40, alt: 'l-t6' })
      const view = mount({ messages: [...typedOnly, ...tail] })
      expect([...view.result.current.rows!.openIds]).toEqual(['t5'])
    })
  }

  it('off: opens nothing, and the place is not read', () => {
    saveScrollAnchor('chat-a', { key: 'a-t3', top: 40 })
    const read = vi.spyOn(Storage.prototype, 'getItem')
    const view = mount()
    expect(read.mock.calls.map(([k]) => k)).not.toContain('vc_anchor3_chat-a')
    act(() => view.result.current.chip!.onToggle())
    expect([...view.result.current.rows!.openIds]).toEqual([])
  })
})

describe('a label\'s card block open on a reply', () => {
  const target = (ts: string, id?: string) => ({ slot: 'chat-a', message: id ? { ts, id } : { ts }, text: 'Q2a', nth: 0 })
  afterEach(() => { clearGap('test-a'); clearGap('test-b') })

  it('on: the rows keep the reply it stands under, until it closes', () => {
    localStorage.setItem(KEY('chat-a'), '1')
    const view = mount()
    expect(view.result.current.rows!.keep).toEqual([])
    act(() => setGap('test-a', target('t3', 'm-3'), 120))
    expect(view.result.current.rows!.keep).toEqual([{ ts: 't3', id: 'm-3' }])
    // A block of another chat is not this chat's.
    act(() => setGap('test-b', { ...target('t9'), slot: 'chat-b' }, 80))
    expect(view.result.current.rows!.keep).toEqual([{ ts: 't3', id: 'm-3' }])
    act(() => clearGap('test-a'))
    expect(view.result.current.rows!.keep).toEqual([])
  })

  it('off: a block opening and closing draws nothing again', () => {
    let renders = 0
    renderHook(() => { renders += 1; return useOwnTurnsView({ activeSlot: 'chat-a', messages: withCheckIn, shown: true, slot: null }) })
    const before = renders
    act(() => setGap('test-a', target('t3'), 120))
    act(() => clearGap('test-a'))
    expect(renders).toBe(before)
  })
})

describe('what waits on the person', () => {
  const row = (needs_you: unknown) => ({ key: 'chat-a', needs_you }) as unknown as NeedsYouRow
  const on = (slot: NeedsYouRow | null) => {
    localStorage.setItem(KEY('chat-a'), '1')
    return mount({ slot }).result.current.rows!.needs
  }

  it('is the sessions list\'s own answer for the chat: its row, its words and how many wait', () => {
    expect(on(row({ count: 2, oldest_ts: 5, first_words: 'Q3a · Should I restart the job?', row_id: 'm-ask', kinds: ['labelled'] })))
      .toEqual({ rowId: 'm-ask', words: 'Q3a · Should I restart the job?', count: 2 })
  })

  it('names no row when the list knows of none (an approval, a question card)', () => {
    expect(on(row({ count: 1, oldest_ts: 5, first_words: '', row_id: null, kinds: ['approval'] }))).toEqual({ rowId: null, words: '', count: 1 })
    expect(on({ key: 'chat-a', pending_approval: true } as unknown as NeedsYouRow)).toEqual({ rowId: null, words: '', count: 1 })
  })

  it('is nothing when the chat waits on nobody', () => {
    expect(on(row(null))).toBeNull()
    expect(on(null)).toBeNull()
  })
})

describe('the reading place', () => {
  const single = (m: ChatMessage, idx: number): DisplayItem => ({ kind: 'single', msg: m, idx })
  const foldLine = (id: string): DisplayItem => ({ kind: 'turn', items: [], complete: true, ownFold: { id, members: [id], count: 1, open: false, needs: null } })
  const keyOf = (item: DisplayItem) => (item.kind === 'single' ? `row-${item.msg.ts}` : item.kind === 'turn' && item.ownFold ? item.ownFold.id : 'other')
  const p0 = msg('user', 'p0', { human: true })
  const n1 = msg('nudge', 'n1')
  const n2 = msg('assistant', 'n2')
  const p3 = msg('user', 'p3', { human: true })

  /** A scroller whose rows sit where `tops` says, in page coordinates. */
  function stage() {
    const scroller = document.createElement('div')
    document.body.appendChild(scroller)
    scroller.scrollTop = 0
    let scrollTop = 500
    Object.defineProperty(scroller, 'scrollTop', { get: () => scrollTop, set: (v: number) => { scrollTop = v }, configurable: true })
    const box = (top: number, height: number) => ({ top, bottom: top + height, height, left: 0, right: 0, width: 0, x: 0, y: top, toJSON: () => ({}) }) as DOMRect
    scroller.getBoundingClientRect = () => box(100, 600)
    const draw = (tops: number[]) => {
      scroller.replaceChildren(...tops.map((top, index) => {
        const el = document.createElement('div')
        el.dataset.displayIndex = String(index)
        // A row moves with the scroll position, as a laid-out one does.
        el.getBoundingClientRect = () => box(top - (scrollTop - 500), 40)
        return el
      }))
    }
    const frames: FrameRequestCallback[] = []
    vi.stubGlobal('requestAnimationFrame', (cb: FrameRequestCallback) => frames.push(cb))
    vi.stubGlobal('cancelAnimationFrame', () => {})
    const frame = () => { const cb = frames.shift(); if (cb) act(() => cb(0)) }
    return { scroller, draw, frame, pending: () => frames.length, at: () => scrollTop }
  }

  function mountHold(scroller: HTMLElement, first: DisplayItem[], estimateRowTop: (index: number) => number | null = () => null) {
    const beforeChangeRef: OwnTurnsView['beforeChangeRef'] = { current: null }
    const view = { chip: null, rows: undefined, toggleFold: () => {}, beforeChangeRef } satisfies OwnTurnsView
    const displayItemsRef = { current: first }
    const scrollerRef = { current: scroller }
    const hook = renderHook(
      ({ items }: { items: DisplayItem[] }) => {
        displayItemsRef.current = items
        useOwnTurnsPlaceHold({ view, scrollerRef, displayItemsRef, estimateRowTopRef: { current: estimateRowTop }, renderedDisplayItems: items, rowKey: keyOf })
      },
      { initialProps: { items: first } },
    )
    return { hook, beforeChangeRef }
  }

  it('a press of the switch keeps the nearest message the person typed where it was on screen', () => {
    const s = stage()
    const unfolded = [single(p0, 0), single(n1, 1), single(n2, 2), single(p3, 3)]
    s.draw([40, 150, 250, 400])
    const { hook, beforeChangeRef } = mountHold(s.scroller, unfolded)
    // p0 ends above the visible part; p3 is on screen, 300 px under its top.
    beforeChangeRef.current!({ kind: 'person' })
    // Folded: the two rows between became one short line and p3 moved up 150 px.
    s.draw([40, 150, 250])
    hook.rerender({ items: [single(p0, 0), foldLine('own-fold:n1'), single(p3, 3)] })
    expect(s.at()).toBe(350)
    expect(s.scroller.children[2].getBoundingClientRect().top - 100).toBe(300)
  })

  it('prefers a typed message that starts on screen to one cut by the top edge', () => {
    const s = stage()
    const unfolded = [single(p0, 0), single(n1, 1), single(n2, 2), single(p3, 3)]
    // p0 starts 20 px above the visible part and shows its last 20 px; p3 is whole, 300 px under the top.
    s.draw([80, 150, 250, 400])
    const { hook, beforeChangeRef } = mountHold(s.scroller, unfolded)
    beforeChangeRef.current!({ kind: 'person' })
    s.draw([80, 150, 250])
    hook.rerender({ items: [single(p0, 0), foldLine('own-fold:n1'), single(p3, 3)] })
    expect(s.at()).toBe(350)
    expect(s.scroller.children[2].getBoundingClientRect().top - 100).toBe(300)
  })

  it('holds a message cut by the top edge when no other starts on screen', () => {
    const s = stage()
    const rows = [single(p0, 0), single(n1, 1), single(n2, 2), single(p3, 3)]
    // p3 is 100 px under the visible part; p0 is the nearer one.
    s.draw([80, 150, 250, 800])
    const { hook, beforeChangeRef } = mountHold(s.scroller, rows)
    beforeChangeRef.current!({ kind: 'person' })
    // An older page landed in the same commit and pushed every row down 80 px.
    s.draw([160, 230, 330, 880])
    hook.rerender({ items: [...rows] })
    expect(s.at()).toBe(580)
  })

  it('a press of a fold line keeps that line where it was', () => {
    const s = stage()
    const closed = [single(p0, 0), foldLine('own-fold:n1'), single(p3, 3)]
    s.draw([40, 150, 250])
    const { hook, beforeChangeRef } = mountHold(s.scroller, closed)
    beforeChangeRef.current!({ kind: 'fold', id: 'own-fold:n1' })
    // An older page landed in the same commit and pushed every row down 80 px.
    s.draw([40, 120, 230, 270, 370])
    hook.rerender({ items: [single(msg('user', 'older', { human: true }), 0), single(p0, 1), foldLine('own-fold:n1'), single(n1, 2), single(p3, 4)] })
    expect(s.at()).toBe(580)
  })

  it('puts the row back while late measurements still move it, then lets go', () => {
    const s = stage()
    s.draw([40, 150, 250, 400])
    const { hook, beforeChangeRef } = mountHold(s.scroller, [single(p0, 0), single(n1, 1), single(n2, 2), single(p3, 3)])
    beforeChangeRef.current!({ kind: 'person' })
    s.draw([40, 150, 250])
    hook.rerender({ items: [single(p0, 0), foldLine('own-fold:n1'), single(p3, 3)] })
    expect(s.at()).toBe(350)
    // The fold line measured 20 px taller a frame later.
    s.draw([40, 150, 270])
    s.frame()
    expect(s.at()).toBe(370)
    while (s.pending()) s.frame()
    // Let go: a later move of the row is the reader's, or the list's own.
    s.draw([40, 150, 400])
    hook.rerender({ items: [single(p0, 0), foldLine('own-fold:n1'), single(p3, 3), single(msg('assistant', 'new'), 4)] })
    expect(s.pending()).toBe(0)
    expect(s.at()).toBe(370)
  })

  it('brings the held message back when the fold left it outside the drawn rows', () => {
    const s = stage()
    s.draw([40, 150, 250, 400])
    // The list's own estimate: the held message, row 2 once folded, sits 2,000 px into the content.
    const { hook, beforeChangeRef } = mountHold(s.scroller, [single(p0, 0), single(n1, 1), single(n2, 2), single(p3, 3)], index => (index === 2 ? 2000 : null))
    // p3 is on screen, 300 px under the scroller's top.
    beforeChangeRef.current!({ kind: 'person' })
    // Folded: the list is far shorter, and the window now draws other rows only.
    s.draw([40, 150])
    hook.rerender({ items: [single(p0, 0), foldLine('own-fold:n1'), single(p3, 3)] })
    expect(s.at()).toBe(1700)
    // The row is drawn a frame later, 6 px off the estimate: corrected against the row itself.
    s.draw([40, 150, 1606])
    s.frame()
    expect(s.at()).toBe(1706)
    expect(s.scroller.children[2].getBoundingClientRect().top - 100).toBe(300)
    while (s.pending()) s.frame()
    expect(s.at()).toBe(1706)
  })

  it('stops waiting for a held message the list never draws', () => {
    const s = stage()
    s.draw([40, 150, 250, 400])
    const { hook, beforeChangeRef } = mountHold(s.scroller, [single(p0, 0), single(n1, 1), single(n2, 2), single(p3, 3)], () => 2000)
    beforeChangeRef.current!({ kind: 'person' })
    s.draw([40, 150])
    hook.rerender({ items: [single(p0, 0), foldLine('own-fold:n1'), single(p3, 3)] })
    let frames = 0
    while (s.pending() && frames < 60) { s.frame(); frames += 1 }
    expect(s.pending()).toBe(0)
    expect(frames).toBeLessThan(20)
    expect(s.at()).toBe(1700)
  })

  it('leaves the place alone when the list cannot say where an undrawn row is', () => {
    const s = stage()
    s.draw([40, 150, 250, 400])
    const { hook, beforeChangeRef } = mountHold(s.scroller, [single(p0, 0), single(n1, 1), single(n2, 2), single(p3, 3)])
    beforeChangeRef.current!({ kind: 'person' })
    s.draw([40, 150])
    hook.rerender({ items: [single(p0, 0), foldLine('own-fold:n1'), single(p3, 3)] })
    expect(s.at()).toBe(500)
  })

  it('moves nothing when no row of that kind is drawn', () => {
    const s = stage()
    s.draw([150, 250])
    const { hook, beforeChangeRef } = mountHold(s.scroller, [single(n1, 0), single(n2, 1)])
    beforeChangeRef.current!({ kind: 'person' })
    s.draw([150])
    hook.rerender({ items: [foldLine('own-fold:n1')] })
    expect(s.at()).toBe(500)
    expect(s.pending()).toBe(0)
  })
})
