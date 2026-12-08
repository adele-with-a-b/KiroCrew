// A Bot's thread pane (`ChatPane` with `messageJumps`, as the Members page
// mounts it) takes the chat page's message jumps for its own slot: a `jump`
// request (an installed app's box going to a message, a card's step to a label
// out of view) scrolls the message into view and rings it, and a link's
// message (`landAt`) lands once the rows draw it. A jump for another slot, and
// any jump to a pane that did not opt in, is refused as before.
//
// happy-dom has no layout, so rects are hand-set on the rows the pane renders,
// and frames are queued by hand (as ChatPane.quoteJump.test.tsx does).

import { describe, it, expect, vi, beforeEach, afterEach, onTestFinished } from 'vitest'
import { render, act, waitFor, within } from '@testing-library/react'
import type { RootState } from '../store'
import { Provider } from 'react-redux'
import { MemoryRouter, useLocation, useNavigate, useSearchParams, type NavigateFunction } from 'react-router-dom'
import { configureStore } from '@reduxjs/toolkit'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { ThemeProvider } from '../hooks/useTheme'
import chatReducer from '../store/chatSlice'
import dashboardReducer from '../store/dashboardSlice'
import notificationsReducer from '../store/notificationsSlice'
import type { ChatMessage } from '../types'

const detail = vi.hoisted(() => ({ messages: [] as unknown[], has_more: false }))
vi.mock('../api/client', () => ({
  api: {
    chatSlots: vi.fn().mockResolvedValue([]),
    chatSlotDetail: vi.fn(() => Promise.resolve({ messages: detail.messages, running: false, has_more: detail.has_more, total: detail.messages.length })),
    chatHistory: vi.fn().mockResolvedValue({ sessions: [] }),
    models: vi.fn().mockResolvedValue([]),
    agents: vi.fn().mockResolvedValue([]),
    agentDetail: vi.fn().mockResolvedValue({}),
    workspaces: vi.fn().mockResolvedValue({ workspaces: [] }),
    spawnList: vi.fn().mockResolvedValue({ agents: [] }),
  },
  SEARCH_MIN_CHARS: 2,
}))
vi.mock('../hooks/useVoiceInput', () => ({ useVoiceInput: () => ({ recording: false, transcribing: false, toggle: vi.fn() }), voiceInputSupported: false }))
vi.mock('../hooks/useBranding', () => ({ useBranding: () => ({ botName: 'Test', avatar: '' }) }))
vi.mock('../hooks/useAgents', () => ({ useAgents: () => ({ agents: [], defaultAgent: 'default' }) }))
vi.mock('../components/MarkdownRenderer', () => ({ default: ({ content }: { content: string }) => <span>{content}</span> }))
vi.mock('../hooks/useWebSocket', () => ({ useWebSocket: () => ({ subscribeLogs: () => {} }) }))

Object.defineProperty(window, 'matchMedia', {
  writable: true,
  value: vi.fn().mockReturnValue({ matches: false, addEventListener: vi.fn(), removeEventListener: vi.fn() }),
})

import { api } from '../api/client'
import ChatPane from '../components/ChatPane'
import type { PaneLanding } from '../components/chatPaneJumps'
import { sendAppNav, type JumpOutcome } from '../linkPreview/linkPreviewNav'
import { modelsDegraded } from '../providers/modelListHealth'
import { useThreadLinkLanding } from '../pages/members/threadLinkLanding'

const SLOT = 'member-juniper'
const OTHER = 'member-bo'

/** Five rows, each its own display row; the question is row 1, far above the view. */
const transcript: ChatMessage[] = [
  { role: 'user', content: 'plan the release', cls: '', ts: 't0', meta: { mid: 'm0' } },
  { role: 'assistant', content: 'the waiting question', cls: '', ts: 't1', meta: { mid: 'm1' } },
  { role: 'user', content: 'second prompt', cls: '', ts: 't2', meta: { mid: 'm2' } },
  { role: 'assistant', content: 'second reply', cls: '', ts: 't3', meta: { mid: 'm3' } },
  { role: 'user', content: 'third prompt', cls: '', ts: 't4', meta: { mid: 'm4' } },
]

function paneStore() {
  return configureStore({
    reducer: { dashboard: dashboardReducer, chat: chatReducer, notifications: notificationsReducer },
    preloadedState: {
      dashboard: {
        status: null, connected: true,
        slots: [{ key: SLOT, messages: 0, running: false, mode: 'member', agent: 'Juniper', pending_approval: false, waiting_for_input: false, last_activity_ts: undefined }],
        slotsLoaded: true,
        unreadSlots: [], refreshTrigger: 0, approvalMode: 'normal',
        subagentRunning: {}, subagentDetails: {}, subagentText: {},
      } as unknown as RootState['dashboard'],
    } as Partial<RootState>,
  })
}

function renderPane(jumps: { landAt?: PaneLanding } | undefined) {
  const store = paneStore()
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const tree = (j: typeof jumps) => (
    <Provider store={store}>
      <QueryClientProvider client={qc}>
        <ThemeProvider>
          <MemoryRouter>
            <ChatPane slotKey={SLOT} messageJumps={j} />
          </MemoryRouter>
        </ThemeProvider>
      </QueryClientProvider>
    </Provider>
  )
  const view = render(tree(jumps))
  return { ...view, again: (j: typeof jumps) => view.rerender(tree(j)) }
}

/** The Members page's column in small: the real link reader holds the landing,
 *  and the thread's pane is mounted only while `shown` (the page unmounts it
 *  while no slot is active, e.g. another Bot not yet opened this visit). */
const LINK = '/members?member=Juniper&msg=t1&mid=m1'
function Column({ shown, open }: { shown: boolean; open: { current: NavigateFunction | null } }) {
  const location = useLocation()
  const [, setSearchParams] = useSearchParams()
  open.current = useNavigate()
  const { landAt, taken } = useThreadLinkLanding({ search: location.search, memberParam: 'member', activeName: 'Juniper', setSearchParams })
  return shown ? <ChatPane slotKey={SLOT} messageJumps={{ landAt, onLandingTaken: taken }} /> : null
}

function renderColumn(at: string) {
  const store = paneStore()
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const open: { current: NavigateFunction | null } = { current: null }
  const tree = (shown: boolean) => (
    <Provider store={store}>
      <QueryClientProvider client={qc}>
        <ThemeProvider>
          <MemoryRouter initialEntries={[at]}>
            <Column shown={shown} open={open} />
          </MemoryRouter>
        </ThemeProvider>
      </QueryClientProvider>
    </Provider>
  )
  const view = render(tree(true))
  return { ...view, show: (shown: boolean) => view.rerender(tree(shown)), open: (path: string) => open.current?.(path) }
}

const rowsDrawn = async (container: HTMLElement) => {
  await waitFor(() => expect(container.querySelectorAll('[data-display-index]').length).toBe(5))
}

/** `rowsDrawn` under a faked `setTimeout`, where `waitFor` never ends: turns the
 *  fake clock a frame at a time (short of the landing's 500 ms), the microtasks
 *  and the frames, a bounded number of times. */
async function rowsDrawnFaked(container: HTMLElement) {
  const drawn = () => container.querySelectorAll('[data-display-index]').length
  for (let i = 0; i < 20 && drawn() < 5; i++) {
    await act(async () => { vi.advanceTimersByTime(16); await Promise.resolve() })
    flushFrames(clock + 16)
  }
  expect(drawn()).toBe(5)
}

/** Mounted, its page landed and its rows drawn. */
async function renderSettled(jumps: { landAt?: PaneLanding } | undefined) {
  const view = renderPane(jumps)
  await waitFor(() => expect(modelsDegraded('acp')).toBe(true))
  await waitFor(() => expect(view.container.querySelectorAll('[data-display-index]').length).toBe(5))
  await act(async () => { await Promise.resolve() })
  return view
}

const rect = (top: number, height: number): DOMRect => ({
  top, bottom: top + height, left: 0, right: 0, width: 0, height, x: 0, y: top, toJSON: () => ({}),
}) as DOMRect

const VIEW_H = 400
const docTops = [100, 900, 1300, 1700, 2100]
const heights = [700, 100, 100, 100, 100]
/** The reader sits at the newest rows; row 1 is far above the view. */
function layOut(container: HTMLElement) {
  const scroller = container.querySelector('.chat-container') as HTMLElement
  Object.defineProperty(scroller, 'getBoundingClientRect', { configurable: true, value: () => rect(0, VIEW_H) })
  let scrollTop = 1700
  Object.defineProperties(scroller, {
    clientHeight: { configurable: true, get: () => VIEW_H },
    scrollHeight: { configurable: true, get: () => 3000 },
    scrollTop: { configurable: true, get: () => scrollTop, set: (v: number) => { scrollTop = v } },
    scrollTo: { configurable: true, value: (o: ScrollToOptions) => { if (typeof o.top === 'number') scrollTop = o.top } },
  })
  const rows = Array.from(container.querySelectorAll('[data-display-index]')) as HTMLElement[]
  rows.forEach((row, i) => {
    Object.defineProperty(row, 'getBoundingClientRect', { configurable: true, value: () => rect(docTops[i] - scrollTop, heights[i]) })
  })
  return { rows, get scrollTop() { return scrollTop } }
}

/** Whether `row`'s whole box is inside the scroller's view. */
const inView = (row: HTMLElement) => {
  const r = row.getBoundingClientRect()
  return r.top >= 0 && r.bottom <= VIEW_H
}
const ringed = (row: HTMLElement, words: string) => within(row).getByText(words).closest('.animate-msg-highlight')

interface QueuedFrame { id: number; cb: FrameRequestCallback }
let frames: QueuedFrame[] = []
let nextId = 1
let clock = 0
let originalRaf: typeof requestAnimationFrame
let originalCancel: typeof cancelAnimationFrame
let nowSpy: ReturnType<typeof vi.spyOn>

function flushFrames(at: number) {
  clock = at
  for (let round = 0; round < 50 && frames.length; round++) {
    const pending = frames.splice(0)
    act(() => { pending.forEach(f => f.cb(at)) })
  }
}

beforeEach(() => {
  vi.clearAllMocks()
  localStorage.clear()
  detail.messages = transcript
  detail.has_more = false
  frames = []
  nextId = 1
  clock = 0
  originalRaf = globalThis.requestAnimationFrame
  originalCancel = globalThis.cancelAnimationFrame
  globalThis.requestAnimationFrame = ((cb: FrameRequestCallback) => { const id = nextId++; frames.push({ id, cb }); return id }) as typeof requestAnimationFrame
  globalThis.cancelAnimationFrame = ((id: number) => { frames = frames.filter(f => f.id !== id) }) as typeof cancelAnimationFrame
  nowSpy = vi.spyOn(performance, 'now').mockImplementation(() => clock)
})

afterEach(() => {
  nowSpy.mockRestore()
  globalThis.requestAnimationFrame = originalRaf
  globalThis.cancelAnimationFrame = originalCancel
})

describe("a Bot's thread pane takes the chat page's message jumps for its own slot", () => {
  it("an app box's go-to-message scrolls the thread's message into view and rings it", async () => {
    const { container } = await renderSettled({})
    flushFrames(16)
    const geom = layOut(container)
    expect(inView(geom.rows[1])).toBe(false)
    const done: JumpOutcome[] = []
    let taken: unknown
    // The request a session control's `useSessionControlJump` sends.
    act(() => { taken = sendAppNav({ kind: 'jump', slot: SLOT, target: { ts: 't1', id: 'm1' }, from: 'view', onDone: o => { done.push(o) } }) })
    flushFrames(5000)
    expect(taken).toBe(true)
    expect(done).toEqual([true])
    expect(inView(geom.rows[1])).toBe(true)
    expect(ringed(geom.rows[1], 'the waiting question')).not.toBeNull()
  })

  it("a card's step to a question out of view lands on it, and can be taken back", async () => {
    const { container } = await renderSettled({})
    flushFrames(16)
    layOut(container)
    // The reader has scrolled up off the bottom, so the take-back returns to the row they were on.
    act(() => { container.querySelector('.chat-container')!.dispatchEvent(new Event('scroll')) })
    flushFrames(32)
    const geom = layOut(container)
    const answers: Array<{ o: JumpOutcome; back?: () => void }> = []
    // The request `linkPreviewStep` sends for a label not wholly in view.
    act(() => { sendAppNav({ kind: 'jump', slot: SLOT, target: { ts: 't1', id: 'm1' }, from: 'view', onDone: (o, back) => { answers.push({ o, back }) } }) })
    flushFrames(5000)
    expect(answers.map(a => a.o)).toEqual([true])
    expect(answers[0].o).not.toBe('not_on_screen')
    expect(inView(geom.rows[1])).toBe(true)
    // The step's own take-back returns the view to where it was.
    expect(answers[0].back).toBeTypeOf('function')
    act(() => { answers[0].back?.() })
    flushFrames(10000)
    expect(geom.scrollTop).toBe(1700)
    expect(inView(geom.rows[1])).toBe(false)
    expect(ringed(geom.rows[1], 'the waiting question')).toBeNull()
  })

  it('a link naming a thread message lands on it once the rows draw it, and the same message asked again lands again', async () => {
    const view = await renderSettled(undefined)
    flushFrames(16)
    const geom = layOut(view.container)
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
    onTestFinished(() => { vi.useRealTimers() })
    act(() => { view.again({ landAt: { ts: 't1', id: 'm1', seq: 1 } }) })
    act(() => { vi.advanceTimersByTime(500) })
    flushFrames(5000)
    expect(inView(geom.rows[1])).toBe(true)
    expect(ringed(geom.rows[1], 'the waiting question')).not.toBeNull()

    geom.rows[1].scrollIntoView = () => {}
    act(() => { (view.container.querySelector('.chat-container') as HTMLElement).scrollTop = 1700 })
    expect(inView(geom.rows[1])).toBe(false)
    act(() => { view.again({ landAt: { ts: 't1', id: 'm1', seq: 2 } }) })
    act(() => { vi.advanceTimersByTime(500) })
    flushFrames(10000)
    expect(inView(geom.rows[1])).toBe(true)
  })

  it("a jump for another slot is not taken, and nothing moves", async () => {
    const { container } = await renderSettled({})
    flushFrames(16)
    const geom = layOut(container)
    const done: JumpOutcome[] = []
    let taken: unknown
    act(() => { taken = sendAppNav({ kind: 'jump', slot: OTHER, target: { ts: 't1', id: 'm1' }, from: 'view', onDone: o => { done.push(o) } }) })
    flushFrames(5000)
    expect(taken).toBe('not_on_screen')
    expect(done).toEqual([])
    expect(geom.scrollTop).toBe(1700)
    act(() => { taken = sendAppNav({ kind: 'jump', slot: OTHER, target: { ts: 't1', id: 'm1' } }) })
    expect(taken).toBe('not_on_screen')
    expect(geom.scrollTop).toBe(1700)
  })

  it('a pane that did not opt in takes no jump, as before', async () => {
    const { container } = await renderSettled(undefined)
    flushFrames(16)
    const geom = layOut(container)
    let taken: unknown
    act(() => { taken = sendAppNav({ kind: 'jump', slot: SLOT, target: { ts: 't1', id: 'm1' }, from: 'view' }) })
    flushFrames(5000)
    expect(taken).toBe('not_on_screen')
    expect(geom.scrollTop).toBe(1700)
  })

  it('a message older than the loaded page is refused as before', async () => {
    detail.has_more = true
    const { container } = await renderSettled({})
    flushFrames(16)
    layOut(container)
    const done: JumpOutcome[] = []
    // Older than every loaded row: it may be on a page the pane does not load.
    act(() => { sendAppNav({ kind: 'jump', slot: SLOT, target: { ts: 's0', id: 'm-old' }, onDone: o => { done.push(o) } }) })
    expect(done).toEqual(['not_on_screen'])
  })

  it("a link given before the thread's page loads still lands when that page takes longer than 5 s", async () => {
    let release: () => void = () => {}
    vi.mocked(api.chatSlotDetail).mockImplementationOnce(() => new Promise(resolve => {
      release = () => resolve({ messages: transcript, running: false, has_more: false, total: transcript.length } as never)
    }))
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
    onTestFinished(() => { vi.useRealTimers() })
    const view = renderPane({ landAt: { ts: 't1', id: 'm1', seq: 1 } })
    // A slow phone or relay load: the deep link's 5 s safety timer would have run out.
    act(() => { vi.advanceTimersByTime(6000) })
    await act(async () => { release(); await Promise.resolve() })
    // The query's own notifications ride a zero-delay timer.
    await rowsDrawnFaked(view.container)
    flushFrames(16)
    act(() => { vi.advanceTimersByTime(500) })
    flushFrames(5000)
    const rows = Array.from(view.container.querySelectorAll('[data-display-index]')) as HTMLElement[]
    expect(ringed(rows[1], 'the waiting question')).not.toBeNull()
  })

  it("a jump asked for before the thread's rows load is held, then lands once they do", async () => {
    const view = renderPane({})
    const done: JumpOutcome[] = []
    let taken: unknown
    act(() => { taken = sendAppNav({ kind: 'jump', slot: SLOT, target: { ts: 't1', id: 'm1' }, from: 'view', onDone: o => { done.push(o) } }) })
    expect(taken).toBe(true)
    // Not answered "not found" while the thread's page is still on its way.
    expect(done).toEqual([])
    await waitFor(() => expect(modelsDegraded('acp')).toBe(true))
    await rowsDrawn(view.container)
    flushFrames(5000)
    await waitFor(() => expect(done).toEqual([true]))
    const rows = Array.from(view.container.querySelectorAll('[data-display-index]')) as HTMLElement[]
    expect(ringed(rows[1], 'the waiting question')).not.toBeNull()
  })

  it('a message the whole thread does not hold is not found', async () => {
    const { container } = await renderSettled({})
    flushFrames(16)
    const geom = layOut(container)
    const done: JumpOutcome[] = []
    act(() => { sendAppNav({ kind: 'jump', slot: SLOT, target: { ts: 's0', id: 'm-gone' }, onDone: o => { done.push(o) } }) })
    expect(done).toEqual(['not_found'])
    expect(geom.scrollTop).toBe(1700)
  })
})

describe("a Bot's thread lands on a link's message once per link", () => {
  it('a pane mounted again under the same link does not land again; the same link opened again does', async () => {
    const view = renderColumn('/members?member=Juniper')
    await waitFor(() => expect(modelsDegraded('acp')).toBe(true))
    await rowsDrawn(view.container)
    await act(async () => { await Promise.resolve() })
    flushFrames(16)
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
    onTestFinished(() => { vi.useRealTimers() })
    // The note's link opened while the thread is open: it lands.
    act(() => { view.open(LINK) })
    act(() => { vi.advanceTimersByTime(500) })
    flushFrames(5000)
    const firstRows = Array.from(view.container.querySelectorAll('[data-display-index]')) as HTMLElement[]
    expect(ringed(firstRows[1], 'the waiting question')).not.toBeNull()

    // Another Bot opened (no slot active while its thread opens), then this one
    // again: the pane mounts afresh under the same column.
    act(() => { view.show(false) })
    act(() => { view.show(true) })
    await rowsDrawnFaked(view.container)
    flushFrames(5016)
    const geom = layOut(view.container)
    act(() => { vi.advanceTimersByTime(6000) })
    flushFrames(10000)
    expect(geom.scrollTop).toBe(1700)
    expect(ringed(geom.rows[1], 'the waiting question')).toBeNull()

    // The same link opened again is a new landing.
    act(() => { view.open(LINK) })
    act(() => { vi.advanceTimersByTime(500) })
    flushFrames(15000)
    expect(inView(geom.rows[1])).toBe(true)
    expect(ringed(geom.rows[1], 'the waiting question')).not.toBeNull()
  })
})
