/**
 * The "Only my messages" step of the transcript's rows (`useTranscriptRows`).
 *
 * Off is today: with the option absent or off, the rows the page draws are the
 * very array the steps before it made, so nothing downstream can differ. On,
 * a run of turns nobody typed is one row with a key of its own.
 */
import { describe, expect, it, vi } from 'vitest'
import { act, renderHook } from '@testing-library/react'

import { RUNNING_LATCH_MS } from '../../../hooks/useLatchedRunning'
import type { ChatMessage } from '../../../types'
import type { FoldNeeds, KeptReply } from '../ownTurnsFold'
import type { DisplayItem } from '../types'
import { useStableRowKeys, useTranscriptRows } from './transcriptRows'

const msg = (role: string, content: string, ts: string, meta?: Record<string, unknown>) =>
  ({ role, content, ts, cls: '', ...(meta ? { meta } : {}) }) as ChatMessage
const NO_APPS: ReadonlySet<string> = new Set()
const NONE: ReadonlySet<string> = new Set()

type OwnTurns = { on: boolean; openIds: ReadonlySet<string>; needs: FoldNeeds | null; keep?: readonly KeptReply[] }

const chat = [
  msg('user', 'first question', 't0', { human: true }), msg('assistant', 'first answer', 't1'),
  msg('nudge', 'check in', 't2'), msg('assistant', 'nothing new', 't3'),
  msg('user', 'a note', 't4', { relay: { senderKey: 'chat-7', via: 'session_send' } }), msg('assistant', 'noted', 't5'),
  msg('user', 'second question', 't6', { human: true }), msg('assistant', 'second answer', 't7'),
]

function mount(messages: ChatMessage[], ownTurns?: OwnTurns, running = false) {
  const displayItemsRef = { current: [] as DisplayItem[] }
  const scrollerRef = { current: null }
  return renderHook(
    ({ messages, ownTurns, running, slot = 'chat-a' }: { messages: ChatMessage[]; ownTurns?: OwnTurns; running?: boolean; slot?: string }) => {
      const rows = useTranscriptRows({
        messages, transcriptLoaded: true, slotRunning: running === true, activeSlot: slot, appToolCallIds: NO_APPS, displayItemsRef, scrollerRef, ownTurns,
      })
      const keys = useStableRowKeys({ renderedDisplayItems: rows.renderedDisplayItems, appToolCallIds: NO_APPS, activeSlot: slot })
      return { items: rows.renderedDisplayItems, before: rows.renderedTranscript.displayItems, keys: rows.renderedDisplayItems.map(keys.virtualKey), drawnRef: displayItemsRef }
    },
    { initialProps: { messages, ownTurns, running } },
  )
}
const isFold = (item: DisplayItem) => item.kind === 'turn' && !!item.ownFold

describe('switch off', () => {
  it('draws the rows the page drew before: the same array, the same keys', () => {
    const plain = mount(chat)
    const off = mount(chat, { on: false, openIds: NONE, needs: null })
    for (const view of [plain, off]) {
      expect(view.result.current.items).toBe(view.result.current.before)
      // The ref the scroll code reads is filled at commit: read it after the render.
      expect(view.result.current.drawnRef.current).toBe(view.result.current.before)
      expect(view.result.current.items.some(isFold)).toBe(false)
    }
    expect(off.result.current.items).toEqual(plain.result.current.items)
    expect(off.result.current.keys).toEqual(plain.result.current.keys)
  })

  it('is what a chat goes back to when the switch is turned off again', () => {
    const view = mount(chat)
    const before = view.result.current.items
    view.rerender({ messages: chat, ownTurns: { on: true, openIds: NONE, needs: null } })
    expect(view.result.current.items).not.toBe(before)
    view.rerender({ messages: chat, ownTurns: { on: false, openIds: NONE, needs: null } })
    expect(view.result.current.items).toBe(before)
  })
})

describe('switch on', () => {
  it('draws a run of turns nobody typed as one row, keyed by the run and by no message', () => {
    const view = mount(chat, { on: true, openIds: NONE, needs: null })
    const { items, keys } = view.result.current
    expect(items.map(isFold)).toEqual([false, false, true, false, false])
    const line = items[2] as DisplayItem & { kind: 'turn' }
    expect(line.ownFold?.count).toBe(2)
    expect(keys[2]).toBe(line.ownFold?.id)
    expect(new Set(keys).size).toBe(keys.length)
    // The rows around it keep the keys they have with the switch off.
    const off = mount(chat).result.current
    expect([keys[0], keys[1], keys[3], keys[4]]).toEqual([off.keys[0], off.keys[1], off.keys[6], off.keys[7]])
  })

  it('takes the wait into the fold: the row that holds the named ask stays drawn, its prompt folds, and with more than one waiting the line after it counts them', () => {
    const asked = chat.map(m => (m.ts === 't3' ? { ...m, meta: { mid: 'm-ask' } } : m))
    const needs = (count: number): FoldNeeds => ({ rowId: 'm-ask', words: 'Q3a · Should I restart the job?', count })
    const lineOf = (items: DisplayItem[]) => (items.filter(isFold).pop() as DisplayItem & { kind: 'turn' }).ownFold
    const one = mount(asked, { on: true, openIds: NONE, needs: needs(1) }).result.current.items
    expect(one.map(isFold)).toEqual([false, false, true, false, true, false, false])
    expect([lineOf(one)?.needs, lineOf(one)?.asks ?? 0]).toEqual([null, 0])
    const two = mount(asked, { on: true, openIds: NONE, needs: needs(2) }).result.current.items
    expect(two.map(isFold)).toEqual([false, false, true, false, true, false, false])
    expect([lineOf(two)?.needs, lineOf(two)?.asks ?? 0]).toEqual(['', 2])
    // A named row that is not loaded is counted on the line nearest the composer.
    const older = mount(chat, { on: true, openIds: NONE, needs: needs(2) }).result.current.items
    expect([lineOf(older)?.needs, lineOf(older)?.asks ?? 0]).toEqual(['Q3a · Should I restart the job?', 2])
  })

  it('a reply with a card block open stays drawn, its prompt and the turn after it fold, and all fold as one once the block closes', () => {
    const view = mount(chat, { on: true, openIds: NONE, needs: null, keep: [{ ts: 't3' }] })
    expect(view.result.current.items.map(isFold)).toEqual([false, false, true, false, true, false, false])
    view.rerender({ messages: chat, ownTurns: { on: true, openIds: NONE, needs: null, keep: [] } })
    expect(view.result.current.items.map(isFold)).toEqual([false, false, true, false, false])
  })

  it('hands back the very rows of a chat with nothing to fold', () => {
    const personOnly = chat.filter(m => m.ts === 't0' || m.ts === 't1' || m.ts === 't6' || m.ts === 't7')
    const view = mount(personOnly, { on: true, openIds: NONE, needs: null })
    expect(view.result.current.items).toBe(view.result.current.before)
  })

  it('keeps the fold line the same object while a reply streams under it', () => {
    const on = { on: true, openIds: NONE, needs: null }
    const view = mount([...chat, msg('streaming', 'thi', 't8')], on)
    const line = view.result.current.items.find(isFold)
    view.rerender({ messages: [...chat, msg('streaming', 'thinking', 't8')], ownTurns: on })
    expect(view.result.current.items.find(isFold)).toBe(line)
  })

  it('an opened line is a header row followed by its turns, each with the key it has unfolded', () => {
    const closed = mount(chat, { on: true, openIds: NONE, needs: null }).result.current
    const line = closed.items[2] as DisplayItem & { kind: 'turn' }
    const open = mount(chat, { on: true, openIds: new Set(line.ownFold!.members), needs: null }).result.current
    const off = mount(chat).result.current
    expect(open.items.map(isFold)).toEqual([false, false, true, false, false, false, false, false, false])
    expect(open.keys[2]).toBe(closed.keys[2])
    expect(open.keys.filter((_, i) => i !== 2)).toEqual(off.keys)
  })
})

describe('a turn nobody typed that ran while the chat was open', () => {
  const on = { on: true, openIds: NONE, needs: null }
  const asked = [msg('user', 'first question', 't0', { human: true }), msg('assistant', 'first answer', 't1', { turnEnded: true })]
  const wake = msg('nudge', 'check in', 't2')
  const ended = [...asked, wake, msg('assistant', 'nothing new', 't3', { turnEnded: true })]

  it('stays drawn after it ends, until the next turn\'s prompt arrives; it folds on a remount and when the switch is turned off and on', () => {
    vi.useFakeTimers()
    try {
      const view = mount([...asked, wake, msg('streaming', 'looking', 't3')], on, true)
      expect(view.result.current.items.some(isFold)).toBe(false)
      view.rerender({ messages: ended, ownTurns: on, running: false })
      act(() => { vi.advanceTimersByTime(RUNNING_LATCH_MS + 100) })
      expect(view.result.current.items.some(isFold)).toBe(false)
      expect(mount(ended, on).result.current.items.some(isFold)).toBe(true)
      const next = [...ended, msg('nudge', 'check in', 't4'), msg('assistant', 'still nothing', 't5', { turnEnded: true })]
      view.rerender({ messages: next, ownTurns: on, running: false })
      const lines = view.result.current.items.filter(isFold) as (DisplayItem & { kind: 'turn' })[]
      // Each prompt folds; the reply each turn ended on stays drawn between them.
      expect(lines.map(l => l.ownFold?.count)).toEqual([1, 1])
      expect(view.result.current.items.some(item => item.kind === 'single' && item.msg.ts === 't3')).toBe(true)
      const flipped = mount([...asked, wake, msg('streaming', 'looking', 't3')], on, true)
      flipped.rerender({ messages: ended, ownTurns: on, running: false })
      act(() => { vi.advanceTimersByTime(RUNNING_LATCH_MS + 100) })
      flipped.rerender({ messages: ended, ownTurns: { ...on, on: false }, running: false })
      flipped.rerender({ messages: ended, ownTurns: on, running: false })
      expect(flipped.result.current.items.some(isFold)).toBe(true)
    } finally {
      vi.useRealTimers()
    }
  })

  it('folds when the reader comes back to the chat from another one: entering a chat noted nothing', () => {
    vi.useFakeTimers()
    try {
      const view = mount([...asked, wake, msg('streaming', 'looking', 't3')], on, true)
      view.rerender({ messages: ended, ownTurns: on, running: false })
      act(() => { vi.advanceTimersByTime(RUNNING_LATCH_MS + 100) })
      expect(view.result.current.items.some(isFold)).toBe(false)
      view.rerender({ messages: asked, ownTurns: on, running: false, slot: 'chat-b' })
      view.rerender({ messages: ended, ownTurns: on, running: false, slot: 'chat-a' })
      expect(view.result.current.items.some(isFold)).toBe(true)
    } finally {
      vi.useRealTimers()
    }
  })
})
