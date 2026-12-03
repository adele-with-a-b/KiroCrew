/**
 * A seat's turn end that names its linked front (`answered_in_front`) rings
 * nothing in the seat: the gateway copied the answer into the front and the
 * front's own frame rang for it. Everything else the page does with the frame
 * stays: the unread mark, the idle status, the refreshes. A frame without the
 * field, or with any value but a non-empty string, rings as before, and so does
 * the front's own frame. Driven over the dashboard socket, the way the app wires
 * the chat_done arm.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { renderHook, act } from '@testing-library/react'
import { createElement, type ReactNode } from 'react'
import { Provider } from 'react-redux'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'

const { postNativeNotification } = vi.hoisted(() => ({ postNativeNotification: vi.fn() }))

vi.mock('../api/client', () => ({
  api: {
    chatSlots: vi.fn().mockResolvedValue([]),
    voiceConfig: vi.fn().mockResolvedValue({ autoSpeak: false }),
    approvals: vi.fn().mockResolvedValue([]),
    notifications: vi.fn().mockResolvedValue({ notifications: [], unread: 0 }),
    notificationChannels: vi.fn().mockResolvedValue([]),
    chatSlotDetail: vi.fn().mockResolvedValue({ messages: [], running: false, has_more: false, total: 0, queue: [] }),
    autonudgeList: vi.fn().mockResolvedValue({ enabled: false, loops: [] }),
    monitorsList: vi.fn().mockResolvedValue({ enabled: false, monitors: [] }),
    pendingQuestions: vi.fn().mockResolvedValue([]),
    sessions: vi.fn().mockResolvedValue({ sessions: [], has_more: false }),
  },
}))
// The opt-in and away checks are not under test: every eligible completion
// reaches the toast, so the spy records the attention gate alone.
vi.mock('../hooks/chatCompleteNotify', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../hooks/chatCompleteNotify')>()),
  shouldNotifyOnChatComplete: (opts: { slot?: string | null; reconnecting: boolean }) => !!opts.slot && !opts.reconnecting,
}))
vi.mock('../lib/nativeNotify', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../lib/nativeNotify')>()),
  postNativeNotification,
}))

import { useWebSocket } from '../hooks/useWebSocket'
import { store as globalStore } from '../store'
import { setActiveSlot, clearMessages } from '../store/chatSlice'
import { markSlotRead, sseSlots } from '../store/dashboardSlice'
import { _resetSlotReadRelayForTest } from '../lib/slotReadRelay'
import { MC_NOTIFICATION_EVENT, TURN_DONE_KIND } from '../hooks/notificationEvent'
import { _resetTurnErrorsForTest } from '../hooks/turnError'

const SEAT = 'slot-seat'
const FRONT = 'slot-front'
const ELSEWHERE = 'slot-elsewhere'
const WS_INSTANCES: MockWebSocket[] = []

class MockWebSocket {
  static CONNECTING = 0
  static OPEN = 1
  static CLOSING = 2
  static CLOSED = 3
  readyState = MockWebSocket.CONNECTING
  onopen: ((ev: Event) => void) | null = null
  onmessage: ((ev: MessageEvent) => void) | null = null
  onclose: ((ev: CloseEvent) => void) | null = null
  onerror: ((ev: Event) => void) | null = null
  send = vi.fn()
  close = vi.fn(() => { this.readyState = MockWebSocket.CLOSED })
  constructor(public url: string) { WS_INSTANCES.push(this) }
  simulateOpen() { this.readyState = MockWebSocket.OPEN; this.onopen?.(new Event('open')) }
  simulateMessage(data: unknown) { this.onmessage?.(new MessageEvent('message', { data: JSON.stringify(data) })) }
}

describe('a seat turn end whose answer rang its front', () => {
  let chimes: string[] = []
  const onChime = (e: Event) => { chimes.push((e as CustomEvent<{ kind: string }>).detail.kind) }
  let actions: string[] = []

  beforeEach(() => {
    vi.clearAllMocks()
    localStorage.clear()
    _resetSlotReadRelayForTest()
    _resetTurnErrorsForTest()
    WS_INSTANCES.length = 0
    vi.stubGlobal('WebSocket', MockWebSocket)
    chimes = []
    actions = []
    window.addEventListener(MC_NOTIFICATION_EVENT, onChime)
    // Both chats are off screen, so a turn end badges them.
    globalStore.dispatch(setActiveSlot(ELSEWHERE))
  })

  afterEach(() => {
    window.removeEventListener(MC_NOTIFICATION_EVENT, onChime)
    vi.restoreAllMocks()
    _resetSlotReadRelayForTest()
    _resetTurnErrorsForTest()
    vi.unstubAllGlobals()
    globalStore.dispatch(markSlotRead(SEAT))
    globalStore.dispatch(markSlotRead(FRONT))
    globalStore.dispatch(sseSlots([]))
    globalStore.dispatch(clearMessages())
    globalStore.dispatch(setActiveSlot(null))
  })

  function mount() {
    // Every action the page dispatches, by type (a thunk as `thunk`), so two
    // frames can be compared on everything they do besides ringing.
    const dispatch = globalStore.dispatch
    vi.spyOn(globalStore, 'dispatch').mockImplementation(((a: unknown) => {
      actions.push(typeof a === 'function' ? 'thunk' : (a as { type: string }).type)
      return dispatch(a as never)
    }) as typeof globalStore.dispatch)
    const wrapper = ({ children }: { children: ReactNode }) => {
      const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
      return createElement(Provider, { store: globalStore },
        createElement(QueryClientProvider, { client: qc }, children))
    }
    renderHook(() => useWebSocket(), { wrapper })
    const ws = WS_INSTANCES[0]
    act(() => { ws.simulateOpen() })
    globalStore.dispatch(sseSlots([
      { key: ELSEWHERE, messages: 1, running: false },
      { key: SEAT, title: 'Seat', messages: 1, running: true },
      { key: FRONT, title: 'Front', messages: 1, running: false },
    ]))
    return ws
  }
  const send = (ws: MockWebSocket, frame: unknown) => act(() => { ws.simulateMessage(frame) })
  const row = (slot: string, role: string) =>
    ({ type: 'chat_message', data: { slot, role, content: 'x', ts: '2026-12-03T00:00:01Z' } })
  const done = (slot: string, extra: Record<string, unknown> = {}) =>
    ({ type: 'chat_done', data: { slot, ts: '2026-12-03T00:00:05Z', turn: 1, continuing: false, needs_input: false, run_seconds: 0, ...extra } })
  const turnChimes = () => chimes.filter(k => k === TURN_DONE_KIND).length
  const unread = () => globalStore.getState().dashboard.unreadSlots
  const status = (slot: string) => globalStore.getState().chat.slotStatusDetail[slot]
  const toastBody = () => (postNativeNotification.mock.lastCall?.[1] as { body?: string } | undefined)?.body

  it('with the field: no chime, no toast and no banner; the turn still ends and the seat still badges', () => {
    const ws = mount()
    send(ws, row(SEAT, 'assistant'))
    send(ws, done(SEAT, { answered_in_front: FRONT }))
    expect(turnChimes()).toBe(0)
    expect(postNativeNotification).not.toHaveBeenCalled()
    expect(unread()).toContain(SEAT)
    expect(status(SEAT)).toEqual({ kind: 'idle' })
  })

  it('with the field and needs_input: still quiet', () => {
    const ws = mount()
    send(ws, row(SEAT, 'assistant'))
    send(ws, done(SEAT, { answered_in_front: FRONT, needs_input: true }))
    expect(turnChimes()).toBe(0)
    expect(postNativeNotification).not.toHaveBeenCalled()
    expect(unread()).toContain(SEAT)
  })

  it('with the field over a turn that ended in an error: still quiet (the front got the error line)', () => {
    const ws = mount()
    send(ws, row(SEAT, 'error'))
    send(ws, done(SEAT, { answered_in_front: FRONT }))
    expect(turnChimes()).toBe(0)
    expect(postNativeNotification).not.toHaveBeenCalled()
    expect(unread()).toContain(SEAT)
  })

  it.each([
    ['no field', {}],
    ['an empty string', { answered_in_front: '' }],
    ['a number', { answered_in_front: 2 }],
    ['null', { answered_in_front: null }],
    ['an object', { answered_in_front: { key: FRONT } }],
  ])('with %s: the seat rings as before', (_case, extra) => {
    const ws = mount()
    send(ws, row(SEAT, 'assistant'))
    send(ws, done(SEAT, extra))
    expect(turnChimes()).toBe(1)
    expect(postNativeNotification).toHaveBeenCalledTimes(1)
    expect(toastBody()).toBe('Response ready')
  })

  it('without the field, a turn that paused for input reads "Waiting for your input" as before', () => {
    const ws = mount()
    send(ws, row(SEAT, 'assistant'))
    send(ws, done(SEAT, { needs_input: true }))
    expect(turnChimes()).toBe(1)
    expect(toastBody()).toBe('Waiting for your input')
  })

  it("the front's own frame carries no field and rings once", () => {
    const ws = mount()
    send(ws, row(FRONT, 'notice'))
    send(ws, done(FRONT))
    expect(turnChimes()).toBe(1)
    expect(postNativeNotification).toHaveBeenCalledTimes(1)
    expect(postNativeNotification.mock.calls[0][0]).toBe('Front')
    expect(unread()).toContain(FRONT)
  })

  it('the same frame with and without the field differs only in the ring', () => {
    const ws = mount()
    const effects = (extra: Record<string, unknown>, ts: string) => {
      globalStore.dispatch(markSlotRead(SEAT))
      chimes = []
      postNativeNotification.mockClear()
      send(ws, row(SEAT, 'assistant'))
      actions = []
      send(ws, done(SEAT, { ts, ...extra }))
      return {
        actions: [...actions],
        unread: unread().includes(SEAT),
        status: status(SEAT),
        rang: { chimes: turnChimes(), toasts: postNativeNotification.mock.calls.length },
      }
    }
    const plain = effects({}, '2026-12-03T00:00:05Z')
    const named = effects({ answered_in_front: FRONT }, '2026-12-03T00:00:09Z')
    expect(plain.rang).toEqual({ chimes: 1, toasts: 1 })
    expect(named.rang).toEqual({ chimes: 0, toasts: 0 })
    expect(named.actions.length).toBeGreaterThan(0)
    expect({ ...named, rang: null }).toEqual({ ...plain, rang: null })
  })
})
