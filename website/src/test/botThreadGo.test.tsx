/**
 * An ordinary chat's go is untouched by the Bot thread road: an installed app's
 * session control in one chat going to another ordinary chat
 * (`useSessionControlGo`) switches the chat page to it and keeps the request
 * for that chat, as before. The go to a Bot's thread is pinned on the real
 * Members page (`pages/members/MembersPage.statusGo.test.tsx`).
 *
 * `Chat` stands in for the chat page: its go in flight is read by the page's
 * own `useStatusLinks`, and an app's box in its chat makes the go. Made-up apps
 * and words only.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { Provider } from 'react-redux'
import { MemoryRouter, Route, Routes, useLocation } from 'react-router-dom'
import { configureStore } from '@reduxjs/toolkit'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import type { RootState } from '../store'
import { useAppSelector } from '../store'
import { ThemeProvider } from '../hooks/useTheme'
import chatReducer from '../store/chatSlice'
import dashboardReducer from '../store/dashboardSlice'
import notificationsReducer from '../store/notificationsSlice'

vi.mock('../api/client', () => ({
  api: {
    chatSlots: vi.fn().mockResolvedValue([]),
    chatSlotDetail: vi.fn().mockResolvedValue({ messages: [], running: false, has_more: false, total: 0 }),
    sendChat: vi.fn().mockResolvedValue({ ok: true, json: () => Promise.resolve({ ok: true }) }),
    chatHistory: vi.fn().mockResolvedValue({ sessions: [] }),
    models: vi.fn().mockResolvedValue([]),
    agents: vi.fn().mockResolvedValue([]),
    agentDetail: vi.fn().mockResolvedValue({}),
    workspaces: vi.fn().mockResolvedValue({ workspaces: [] }),
    spawnList: vi.fn().mockResolvedValue({ agents: [] }),
    uploadFiles: vi.fn().mockResolvedValue({ paths: [] }),
    screenshot: vi.fn().mockResolvedValue({ path: null }),
    fileSearch: vi.fn().mockResolvedValue({ root: '/repo', results: [] }),
    chatSlotAgent: vi.fn().mockResolvedValue(undefined),
    dashboardConfig: vi.fn().mockResolvedValue({ quick_send: false }),
    kirocrewConfig: vi.fn().mockResolvedValue({ agent: {} }),
    agentResolvedModel: vi.fn().mockResolvedValue({ pinned: false }),
    listApps: vi.fn(),
    appSessionStatus: vi.fn().mockResolvedValue({ state: 'none' }),
    chatFolders: vi.fn().mockResolvedValue([]),
    sessionMeta: vi.fn().mockResolvedValue(null),
  },
  SEARCH_MIN_CHARS: 2,
  ApiError: class ApiError extends Error {
    status: number
    body: string
    constructor(status: number, message: string, body = '') {
      super(message)
      this.name = 'ApiError'
      this.status = status
      this.body = body
    }
  },
}))
vi.mock('../hooks/useVoiceInput', () => ({ useVoiceInput: () => ({ recording: false, transcribing: false, toggle: vi.fn() }), voiceInputSupported: false }))
vi.mock('../hooks/useBranding', () => ({ useBranding: () => ({ botName: 'Test', avatar: '' }) }))
vi.mock('../hooks/useAgents', () => ({ useAgents: () => ({ agents: [{ name: 'default' }], defaultAgent: 'default' }) }))
vi.mock('../components/MarkdownRenderer', () => ({ default: ({ content }: { content: string }) => <span>{content}</span> }))
vi.mock('../hooks/useWebSocket', async (orig) => ({
  ...(await orig<typeof import('../hooks/useWebSocket')>()),
  useWebSocket: () => ({ subscribeLogs: () => {} }),
}))
// jsdom marks every event untrusted: the app box's click stands in the person's.
vi.mock('../components/trustedClick', async (orig) => ({
  ...(await orig<typeof import('../components/trustedClick')>()),
  isTrustedClick: () => true,
}))
Object.defineProperty(window, 'matchMedia', {
  writable: true,
  value: vi.fn().mockReturnValue({ matches: false, addEventListener: vi.fn(), removeEventListener: vi.fn() }),
})

import { openStatusTarget, useStatusLinks } from '../pages/chat/useStatusLinks'
import { SessionControlRequestScope, clearSessionControlRequest, peekSessionControlRequestForTest, useSessionControlGo, type SessionControlGoResult } from '../app-sdk/sessionControlRequest'
import { getActiveStatusGo, setActiveStatusGo, useStatusGo } from '../lib/statusGo'
import { api } from '../api/client'

/** A Bot's thread and two ordinary chats. */
const A = 'member-scout'
const CHAT = 'chat-7'
const ORDINARY = 'chat-4'
const KEY = 'notes-app:questions'
const notesApp = {
  name: 'notes-app',
  enabled: true,
  manifest: {
    displayName: 'Notes',
    contributes: { sessionControls: [{ id: 'questions', entryPoint: 'dist/questions.mjs', label: 'Questions', icon: 'Tag', width: 396 }] },
  },
}

function makeStore() {
  const bot = (key: string, name: string) => ({ key, name, messages: 0, running: false, mode: 'member', agent: name, pending_approval: false, waiting_for_input: false, last_activity_ts: undefined })
  const chat = (key: string) => ({ key, title: key, messages: 0, running: false, mode: '', pending_approval: false, waiting_for_input: false, last_activity_ts: undefined })
  return configureStore({
    reducer: { dashboard: dashboardReducer, chat: chatReducer, notifications: notificationsReducer },
    preloadedState: {
      dashboard: {
        status: null, connected: true,
        slots: [bot(A, 'scout'), chat(CHAT), chat(ORDINARY)],
        unreadSlots: [], refreshTrigger: 0, approvalMode: 'normal',
        subagentRunning: {}, subagentDetails: {}, subagentText: {},
      } as unknown as RootState['dashboard'],
      chat: { ...chatReducer(undefined, { type: '@@init' }), activeSlot: CHAT },
    } as Partial<RootState>,
  })
}

/** An app's box in chat `CHAT`: a press goes to `sid` with a payload. */
const seen: SessionControlGoResult[] = []
function Box({ sid }: { sid: string }) {
  const go = useSessionControlGo()
  return <button type="button" onClick={() => seen.push(go!(sid, { label: 'Q4a' }))}>go from box</button>
}
/** The chat page: its go reader, and the app's box in its chat. */
function Chat({ sid }: { sid: string }) {
  const activeSlot = useAppSelector(s => s.chat.activeSlot)
  useStatusLinks({ statusParam: null, activeSlot, open: openStatusTarget })
  return (
    <div data-testid="chat-page">
      <SessionControlRequestScope sessionKey={`dashboard:${CHAT}`} control={KEY}>
        <Box sid={sid} />
      </SessionControlRequestScope>
    </div>
  )
}
/** A status item's go, from the top bar on every page. */
function StatusGo({ sid }: { sid: string }) {
  const go = useStatusGo()
  return <button type="button" onClick={() => go('notes-app', { sid, sessionControl: 'questions', arg: { label: 'Q7b' } })}>status go</button>
}
function Where() {
  const { pathname, search } = useLocation()
  return <output data-testid="where">{pathname + search}</output>
}

async function renderAt(route: string, sid: string) {
  const store = makeStore()
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  await act(async () => {
    render(
      <Provider store={store}>
        <QueryClientProvider client={qc}>
          <ThemeProvider>
            <MemoryRouter initialEntries={[route]}>
              <StatusGo sid={sid} />
              <Where />
              <Routes>
                <Route path="/chat" element={<Chat sid={sid} />} />
              </Routes>
            </MemoryRouter>
          </ThemeProvider>
        </QueryClientProvider>
      </Provider>,
    )
  })
  return store
}

const requestIn = (slot: string) => peekSessionControlRequestForTest(`dashboard:${slot}`, KEY)

beforeEach(() => {
  vi.clearAllMocks()
  seen.length = 0
  sessionStorage.clear()
  localStorage.clear()
  vi.mocked(api.listApps).mockResolvedValue([notesApp] as never)
})
afterEach(() => {
  cleanup()
  setActiveStatusGo(null)
  for (const slot of [A, CHAT, ORDINARY]) clearSessionControlRequest(`dashboard:${slot}`, KEY)
})

describe("an ordinary chat's go", () => {
  it("an ordinary chat's go stays on the chat page, as before", async () => {
    const store = await renderAt('/chat', ORDINARY)
    fireEvent.click(screen.getByText('go from box'))
    expect(seen).toEqual([{ ok: true }])
    expect(store.getState().chat.activeSlot).toBe(ORDINARY)
    expect(screen.getByTestId('where')).toHaveTextContent(/^\/chat$/)
    expect(getActiveStatusGo()).toMatchObject({ to: ORDINARY, from: CHAT, pending: { via: 'control' } })
    expect(getActiveStatusGo()).not.toHaveProperty('page')
    expect(requestIn(A)).toBeNull()
  })

  it("a status item's go to an ordinary chat, from a page that is not a chat, opens the chat page on it", async () => {
    const store = await renderAt('/settings', ORDINARY)
    fireEvent.click(screen.getByText('status go'))
    await waitFor(() => expect(screen.getByTestId('where')).toHaveTextContent(/^\/chat$/))
    expect(store.getState().chat.activeSlot).toBe(ORDINARY)
    expect(getActiveStatusGo()).toMatchObject({ to: ORDINARY, from: null, pending: { arg: { label: 'Q7b' } } })
    expect(getActiveStatusGo()).not.toHaveProperty('page')
  })
})
