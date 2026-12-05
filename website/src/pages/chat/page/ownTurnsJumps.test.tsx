/**
 * Every jump to a message opens the "Only my messages" fold line it is folded
 * into, and lands on the message (`useNavToDisplayIndex`'s `navToMessage`, which
 * every road below goes through). Each road is driven through its own hook with
 * the real jump, over rows the folder made with the switch on: a closed line
 * that holds a check-in turn with a card reply and a tool row.
 *
 * Off (no closed line among the rows), the opener is never called: the jump is
 * the one it is without the feature.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, renderHook } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import type { ReactNode } from 'react'

vi.mock('../../../hooks/useChatPins', () => ({
  useChatPins: () => ({
    pins: [], loading: false, error: null, clearError: vi.fn(), isPinned: () => false,
    pinMessage: vi.fn(), unpinMessage: vi.fn(), unpinById: vi.fn(), refresh: vi.fn(),
  }),
}))
vi.mock('../../../hooks/usePanelTabs', async (orig) => ({ ...(await orig<typeof import('../../../hooks/usePanelTabs')>()), openPanelView: vi.fn() }))

import { requestMessageJump } from '../../../lib/pendingMessageJump'
import { openActivityToTool } from '../../../store/chatSlice'
import { createTestStore } from '../../../test/helpers'
import type { ChatMessage } from '../../../types'
import { groupDisplayItems } from '../groupDisplayItems'
import { createOwnTurnsFolder } from '../ownTurnsFold'
import type { DisplayItem, OwnTurnsFold } from '../types'
import { useNavToDisplayIndex } from '../useNavToDisplayIndex'
import { useTranscriptJumps } from './transcriptJumps'
import { useTranscriptPins } from './transcriptPins'

const msg = (role: string, ts: string, meta?: Record<string, unknown>) =>
  ({ role, content: `${role} ${ts}`, ts, cls: '', ...(meta ? { meta } : {}) }) as ChatMessage

const typed = msg('user', 't0', { human: true, mid: 'm0' })
const checkIn = msg('nudge', 't2', { mid: 'm2' })
const card = msg('assistant', 't3', { mid: 'm3' })
const tool = msg('tool', 't4', { tool_call_id: 'call-9' })
const cron = msg('user', 't6', { turnActor: 'cron', mid: 'm6' })
const messages = [
  typed, msg('assistant', 't1'),
  checkIn, card, tool, msg('assistant', 't5'),
  cron, msg('assistant', 't7'),
  msg('nudge', 't8'), msg('assistant', 't9'),
]
const fold = (open: ReadonlySet<string>) =>
  createOwnTurnsFolder()(groupDisplayItems(messages).turns, messages, { openIds: open, msgKey: m => m.ts as string, needs: null })

function setup({ items = fold(new Set()), initialMsg = null as string | null } = {}) {
  const store = createTestStore()
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const wrapper = ({ children }: { children: ReactNode }) => (
    <Provider store={store}><QueryClientProvider client={client}>{children}</QueryClientProvider></Provider>
  )
  const opened: OwnTurnsFold[] = []
  const openFoldRef = { current: (f: OwnTurnsFold) => { opened.push(f) } }
  const scroller = document.createElement('div')
  const scrollerRef = { current: scroller }
  const displayItemsRef = { current: items as DisplayItem[] }
  const initialMsgRef = { current: initialMsg }
  const hook = renderHook(() => {
    const nav = useNavToDisplayIndex({ scrollerRef, displayItemsRef, mountIndex: () => false, scrollToDisplayIndex: () => true, openFoldRef })
    const pins = useTranscriptPins({
      embedded: false, dispatch: vi.fn() as never, isMobile: false, activeSlot: 'slot-a', messages, messagesRef: { current: messages },
      slotRunning: false, splitMode: false, crewWindow: null, slotHasMore: false, slotOldestIndex: 0, cursorIsForActiveSlot: true,
      loadingOlder: false, activeViewIsBoundedPage: false, isWelcomeState: false, activeSlotRemoteBound: false, scrollerRef,
      search: { isOpen: false } as never, navToDisplayIndex: nav.navToDisplayIndex, navToMessage: nav.navToMessage, pinnedJumpChrome: () => 0,
      scrollToPinnedPrompt: vi.fn(), markStep: vi.fn(), markJump: vi.fn(), splitFeatureEnabled: false, regenerating: false, setEditLast: vi.fn(),
      editSeqRef: { current: 0 }, renderedDisplayItems: items, renderedTranscript: { messages, displayItems: items },
      rowsTrailList: false, insertIntoComposer: vi.fn(),
    })
    useTranscriptJumps({
      messages, messageToDisplayIdx: pins.messageToDisplayIdx, navToMessage: nav.navToMessage, rowOfMessage: nav.rowOfMessage,
      activeSlot: 'slot-a', cursorIsForActiveSlot: true, slotHasMore: false, slotOldestIndex: 0,
      initialMsgRef, initialMidRef: { current: null }, initialSidRef: { current: null },
      markJump: vi.fn(), clearJumpMark: vi.fn(), handleJumpToPinnedMessage: pins.handleJumpToPinnedMessage, scrollerRef,
    })
    return { nav, pins }
  }, { wrapper })
  const line = items.find((it): it is DisplayItem & { kind: 'turn' } => it.kind === 'turn' && !!it.ownFold)?.ownFold
  return { hook, store, opened, line, items }
}

beforeEach(() => {
  vi.useFakeTimers()
  vi.stubGlobal('requestAnimationFrame', () => 1)
  vi.stubGlobal('cancelAnimationFrame', () => {})
})
afterEach(() => { vi.useRealTimers(); vi.unstubAllGlobals() })

describe('a jump to a message inside a closed line', () => {
  it('the rows hold one closed line, with the check-in, the card reply, the tool row, the report and the newest check-in, which has ended, in it', () => {
    const { line, items } = setup()
    expect(line?.open).toBe(false)
    expect(line?.count).toBe(3)
    expect(items.filter(it => it.kind === 'turn' && it.ownFold)).toHaveLength(1)
  })

  it('navToMessage opens that line, and still jumps', () => {
    const { hook, opened, line } = setup()
    let landed = false
    act(() => { landed = hook.result.current.nav.navToMessage(card) })
    expect(landed).toBe(true)
    expect(opened).toEqual([line])
  })

  it('the turn navigator\'s row jump (a mark on the line\'s row) opens it', () => {
    const { hook, opened, line, items } = setup()
    act(() => { hook.result.current.nav.navToDisplayIndex(items.findIndex(it => it.kind === 'turn' && !!it.ownFold)) })
    expect(opened).toEqual([line])
  })

  it('a pin opens it', () => {
    const { hook, opened, line } = setup()
    act(() => { hook.result.current.pins.handleJumpToPin('t3', 'm3') })
    expect(opened).toEqual([line])
  })

  it('a quote card opens it', () => {
    const { hook, opened, line } = setup()
    act(() => { hook.result.current.pins.handleJumpToQuote({ role: 'assistant', content: 'x', ts: 't3', mid: 'm3' } as never) })
    expect(opened).toEqual([line])
  })

  it('a label card\'s jump to its message opens it', () => {
    const { hook, opened, line } = setup()
    act(() => { hook.result.current.pins.handleJumpToPinnedMessage('t3', 'm3', { origin: 'link' }) })
    expect(opened).toEqual([line])
  })

  it('a hit of Search all chats opens it', () => {
    const { opened, line } = setup()
    act(() => { requestMessageJump({ slotKey: 'slot-a', ts: 't3', mid: 'm3' }) })
    expect(opened).toEqual([line])
  })

  it('"Show in chat" on a tool row opens it', () => {
    const { store, opened, line } = setup()
    act(() => { store.dispatch(openActivityToTool('call-9')) })
    expect(opened).toEqual([line])
  })

  it('a ?msg= link opens it', () => {
    const { opened, line } = setup({ initialMsg: 't3' })
    act(() => { vi.advanceTimersByTime(600) })
    expect(opened).toEqual([line])
  })

  it('editing the last request, when that request is folded, opens its line', () => {
    const { hook, opened, line } = setup()
    act(() => { hook.result.current.pins.handleEditLastRequest() })
    expect(opened).toEqual([line])
  })
})

describe('no closed line to open', () => {
  it('an open line, the switch off, or a row outside every line: the opener is never called', () => {
    const open = setup({ items: fold(new Set(setup().line!.members)) })
    expect(open.line?.open).toBe(true)
    act(() => { open.hook.result.current.nav.navToMessage(card) })
    expect(open.opened).toEqual([])
    const off = setup({ items: groupDisplayItems(messages).turns })
    act(() => { off.hook.result.current.nav.navToMessage(card) })
    act(() => { off.hook.result.current.pins.handleJumpToPin('t3', 'm3') })
    expect(off.opened).toEqual([])
    const outside = setup()
    act(() => { outside.hook.result.current.nav.navToMessage(typed) })
    expect(outside.opened).toEqual([])
  })
})
