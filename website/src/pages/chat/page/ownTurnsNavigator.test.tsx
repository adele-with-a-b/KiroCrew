/**
 * The turn navigator and the turn keys with "Only my messages" (`useChatNavigation`
 * over the rows `useTranscriptRows` draws, the way `useTranscriptPins` wires them).
 *
 * Off: mark for mark what the navigator draws without the feature. On: one mark
 * per turn the person opened, none for a run nobody typed, and no mark on a
 * closed fold line, so a step (Alt+Up / Alt+Down jumps to a mark's row) never
 * lands inside one and "Turn n of N" counts the person's turns.
 */
import { createElement, type ReactNode } from 'react'
import { describe, expect, it, vi } from 'vitest'
import { renderHook } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'

import { useChatNavigation } from '../../../hooks/useChatNavigation'
import type { ChatMessage } from '../../../types'
import { buildMessageToDisplayIdx } from '../groupDisplayItems'
import type { FoldNeeds } from '../ownTurnsFold'
import type { DisplayItem } from '../types'
import { useTranscriptRows } from './transcriptRows'

vi.mock('../../../api/client', () => ({ api: { resolveNavLinks: vi.fn().mockResolvedValue({ summaries: [] }) } }))

const msg = (role: string, content: string, ts: string, meta?: Record<string, unknown>) =>
  ({ role, content, ts, cls: '', ...(meta ? { meta } : {}) }) as ChatMessage
const NO_APPS: ReadonlySet<string> = new Set()
const NONE: ReadonlySet<string> = new Set()
type OwnTurns = { on: boolean; openIds: ReadonlySet<string>; needs: FoldNeeds | null }

const chat = [
  msg('user', 'first question', 't0', { human: true }), msg('assistant', 'first answer', 't1'),
  msg('user', 'a note', 't2', { relay: { senderKey: 'chat-7', via: 'session_send' } }), msg('assistant', 'noted', 't3'),
  msg('user', 'the nightly report', 't4', { turnActor: 'cron' }), msg('assistant', 'reported', 't5'),
  msg('user', 'second question', 't6', { human: true }), msg('assistant', 'second answer', 't7'),
  msg('user', 'third question', 't8'), msg('assistant', 'third answer', 't9'),
]

function wrapper({ children }: { children: ReactNode }) {
  return createElement(QueryClientProvider, { client: new QueryClient() }, children)
}

function nav(ownTurns?: OwnTurns, messages: ChatMessage[] = chat) {
  const displayItemsRef = { current: [] as DisplayItem[] }
  return renderHook(() => {
    const rows = useTranscriptRows({
      messages, transcriptLoaded: true, slotRunning: false, activeSlot: 'chat-a', appToolCallIds: NO_APPS, displayItemsRef, scrollerRef: { current: null }, ownTurns,
    })
    const map = buildMessageToDisplayIdx(rows.renderedDisplayItems)
    const sections = useChatNavigation(rows.renderedTranscript.messages, map, !!ownTurns?.on).sections
    return { sections, items: rows.renderedDisplayItems }
  }, { wrapper }).result.current
}
const closedLine = (item: DisplayItem | undefined) => item?.kind === 'turn' && !!item.ownFold && !item.ownFold.open

describe('the navigator with "Only my messages"', () => {
  it('off: every mark it draws without the feature, the note and the report included', () => {
    const plain = nav()
    const off = nav({ on: false, openIds: NONE, needs: null })
    expect(off.sections).toEqual(plain.sections)
    expect(plain.sections.map(s => s.ts)).toEqual(['t0', 't2', 't4', 't6', 't8'])
  })

  it('on: one mark per turn the person opened, none inside a closed line, counted as the person\'s turns', () => {
    const { sections, items } = nav({ on: true, openIds: NONE, needs: null })
    expect(sections.map(s => s.ts)).toEqual(['t0', 't6', 't8'])
    expect(items.some(closedLine)).toBe(true)
    for (const s of sections) expect(closedLine(items[s.displayIdx])).toBe(false)
  })

  it('on with the line open: still the person\'s turns only', () => {
    const closed = nav({ on: true, openIds: NONE, needs: null }).items.find(closedLine)
    const members = closed?.kind === 'turn' ? closed.ownFold!.members : []
    const { sections, items } = nav({ on: true, openIds: new Set(members), needs: null })
    expect(items.some(it => it.kind === 'turn' && it.ownFold?.open)).toBe(true)
    expect(sections.map(s => s.ts)).toEqual(['t0', 't6', 't8'])
  })

  it('on: a reply with a label in a turn nobody typed, which stays drawn, has a mark of its own; off it has none', () => {
    const labelled = chat.map(m => (m.ts === 't3' ? { ...m, content: 'noted\n\n[R2] the lorem plan' } : m))
    const on = nav({ on: true, openIds: NONE, needs: null }, labelled)
    expect(on.sections.map(s => s.ts)).toEqual(['t0', 't3', 't6', 't8'])
    for (const s of on.sections) expect(closedLine(on.items[s.displayIdx])).toBe(false)
    expect(nav(undefined, labelled).sections.map(s => s.ts)).toEqual(['t0', 't2', 't4', 't6', 't8'])
  })

  // The replies the turns nobody typed ended on (t3, t5) stay drawn with the switch on.
  const ended = () => chat.map(m => (m.ts === 't3' || m.ts === 't5' ? { ...m, meta: { turn_stats: { elapsed_ms: 900 } } } : m))
  const drawnRow = (items: DisplayItem[], ts: string) => items.some(it => it.kind === 'single' && it.msg.ts === ts)

  it('on: the reply a turn nobody typed ended on is drawn and gets no mark', () => {
    const { sections, items } = nav({ on: true, openIds: NONE, needs: null }, ended())
    expect(drawnRow(items, 't3') && drawnRow(items, 't5')).toBe(true)
    expect(sections.map(s => s.ts)).toEqual(['t0', 't6', 't8'])
  })

  it('on, with ended replies drawn: no step lands on a row inside a closed line', () => {
    const { sections, items } = nav({ on: true, openIds: NONE, needs: null }, ended())
    expect(items.filter(closedLine).length).toBe(2)
    for (const s of sections) expect(closedLine(items[s.displayIdx])).toBe(false)
  })
})
