// A split-view pane (ChatPane, which a Bot's Sessions tab draws too) marks the
// blocks a person's message opened by the Sessions chat's own rule. Under the
// default Show Thinking Inline (off), the agent's text in such a block stays in
// view while its tool calls fold, and a block with no text of the agent's shows
// its reasoning; a check-in's block folds its note as a step. A bare
// ChatMessageList, what an app mounts, folds the note whoever opened the block.

import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, act, within, waitFor } from '@testing-library/react'
import type { ReactNode } from 'react'
import type { RootState } from '../store'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'
import { configureStore } from '@reduxjs/toolkit'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { ThemeProvider } from '../hooks/useTheme'
import chatReducer from '../store/chatSlice'
import dashboardReducer from '../store/dashboardSlice'
import notificationsReducer from '../store/notificationsSlice'

vi.mock('../api/client', () => ({
  api: {
    chatSlots: vi.fn().mockResolvedValue([]),
    chatSlotDetail: vi.fn().mockResolvedValue({ messages: [], running: false, has_more: false, total: 0 }),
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

import ChatPane from '../components/ChatPane'
import ChatMessageList from '../app-sdk/ChatMessageList'
import { hydrateSlotMessages } from '../store/chatSlice'
import { modelsDegraded } from '../providers/modelListHealth'
import { i18nT } from '../i18n/t'
import type { ChatMessage } from '../types'

const SLOT = 'pane-person-blocks'
const Q = 'Check the release branch and tell me whether it is ready.'
const NOTE = 'Reading the branch state first.'
const ANSWER = 'The release branch is ready: every check is green and nothing is waiting on review.'
const REASONING = 'Which checks matter for this release?'
const TWO_STEPS = i18nT('pages.chat.turnBlock.worked_through_step', { count: 2 })

const typed: ChatMessage = { role: 'user', content: Q, cls: '', ts: 't0', meta: { mid: 'm0' } }
const checkIn: ChatMessage = { role: 'nudge', content: '[auto-nudge cycle 2]', cls: '', ts: 't0', meta: { mid: 'm0' } }
const toolRow = (id: string, cmd: string, ts: string): ChatMessage =>
  ({ role: 'tool', content: `🔧 Running: ${cmd}`, cls: '', ts, meta: { tool_call_id: id, tool_input: cmd } })
const twoTools = [toolRow('c1', 'git status', 't2'), toolRow('c2', 'gh pr checks', 't3')]
/** A finished turn: a short note, two tool calls, the answer. */
const noteThenTools = (opener: ChatMessage): ChatMessage[] => [
  opener,
  { role: 'assistant', content: NOTE, cls: '', ts: 't1', meta: { mid: 'm1' } },
  ...twoTools,
  { role: 'assistant', content: ANSWER, cls: '', ts: 't4', meta: { mid: 'm4' } },
]
/** A finished turn that wrote no text: reasoning, then two tool calls. */
const reasoningThenTools: ChatMessage[] = [typed, { role: 'thinking', content: REASONING, cls: '', ts: 't1' }, ...twoTools]

function storeWithSlot() {
  return configureStore({
    reducer: { dashboard: dashboardReducer, chat: chatReducer, notifications: notificationsReducer },
    preloadedState: {
      dashboard: {
        status: null, connected: true,
        slots: [{ key: SLOT, messages: 0, running: false, mode: '', pending_approval: false, waiting_for_input: false, last_activity_ts: undefined }],
        slotsLoaded: true,
        unreadSlots: [], refreshTrigger: 0, approvalMode: 'normal',
        subagentRunning: {}, subagentDetails: {}, subagentText: {},
      } as unknown as RootState['dashboard'],
    } as Partial<RootState>,
  })
}

function mount(store: ReturnType<typeof storeWithSlot>, node: ReactNode) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <Provider store={store}>
      <QueryClientProvider client={qc}>
        <ThemeProvider>
          <MemoryRouter>{node}</MemoryRouter>
        </ThemeProvider>
      </QueryClientProvider>
    </Provider>,
  )
}

/** The pane with `messages` hydrated, after the reads its first mount queues. */
async function renderPane(messages: ChatMessage[]) {
  const store = storeWithSlot()
  const view = mount(store, <ChatPane slotKey={SLOT} />)
  act(() => {
    store.dispatch(hydrateSlotMessages({ slot: SLOT, messages, hasMore: false, bounded: false, total: messages.length, running: false }))
  })
  await waitFor(() => expect(modelsDegraded('acp')).toBe(true))
  await act(async () => { await Promise.resolve() })
  flushFrames()
  return view
}

/** Every copy of `text` is drawn and none sits in a closed fold. */
function inView(root: HTMLElement, text: string): boolean {
  const hits = within(root).queryAllByText(text)
  return hits.length > 0 && hits.every(el => el.closest('[data-collapsed="true"]') === null)
}

/** `text` is drawn, and every copy sits in a closed fold. */
function foldedAway(root: HTMLElement, text: string): boolean {
  const hits = within(root).queryAllByText(text)
  return hits.length > 0 && hits.every(el => el.closest('[data-collapsed="true"]') !== null)
}

let frames: { id: number; cb: FrameRequestCallback }[] = []
let nextId = 1
let clock = 0
let originalRaf: typeof requestAnimationFrame
let originalCancel: typeof cancelAnimationFrame
let nowSpy: ReturnType<typeof vi.spyOn>

/** Run the queued frames at 16 ms, and any they queue, up to a bound. */
function flushFrames() {
  clock = 16
  for (let round = 0; round < 50 && frames.length; round++) {
    const pending = frames.splice(0)
    act(() => { pending.forEach(f => f.cb(clock)) })
  }
}

beforeEach(() => {
  vi.clearAllMocks()
  localStorage.clear()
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

describe('a split-view pane keeps the agent\'s words in view in a block a person\'s message opened', () => {
  it('keeps the note before the tools in view and folds the two tool calls', async () => {
    const { container } = await renderPane(noteThenTools(typed))
    expect(inView(container, NOTE)).toBe(true)
    expect(container.textContent).toContain(TWO_STEPS)
  })

  it('shows the reasoning of a block that holds no text of the agent\'s, open', async () => {
    const { container } = await renderPane(reasoningThenTools)
    const bodies = within(container).queryAllByTestId('thinking-body')
    expect(bodies.map(b => b.textContent)).toEqual([REASONING])
    expect(inView(container, REASONING)).toBe(true)
  })

  it('folds the note of a block a check-in opened as a step', async () => {
    const { container } = await renderPane(noteThenTools(checkIn))
    expect(foldedAway(container, NOTE)).toBe(true)
  })
})

describe('a bare ChatMessageList, what an app mounts, folds as before', () => {
  it('folds the note of a block a person\'s message opened', () => {
    const { container } = mount(storeWithSlot(), <ChatMessageList messages={noteThenTools(typed)} running={false} collapseAllSteps />)
    expect(foldedAway(container, NOTE)).toBe(true)
  })
})
