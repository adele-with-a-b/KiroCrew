/**
 * A `ChatPane` that does not opt into an app's session controls (the split view,
 * the session grid, the Members side panel's session pane) draws none of them:
 * no chip, no status probe, no dock slot, and no answers page, so the split
 * view keeps its "no answers page" rule. Only what exists before the opt-in is
 * imported here, so this file runs, and passes, at the change's merge-base too.
 * The opted-in pane is `ChatPane.appControls.test.tsx`.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import type { ReactNode } from 'react'
import { act, cleanup, render, screen, waitFor } from '@testing-library/react'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'
import { configureStore } from '@reduxjs/toolkit'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import type { RootState } from '../store'
import { ThemeProvider } from '../hooks/useTheme'
import chatReducer from '../store/chatSlice'
import dashboardReducer from '../store/dashboardSlice'
import notificationsReducer from '../store/notificationsSlice'
import { answersPage } from '../linkPreview/answering/answersPage'

vi.mock('react-virtuoso', () => ({
  Virtuoso: ({ data, itemContent }: { data?: unknown[]; itemContent: (index: number, item: unknown) => ReactNode }) => (
    <div data-testid="virtuoso">{data?.map((d: unknown, i: number) => <div key={i}>{itemContent(i, d)}</div>)}</div>
  ),
}))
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
    appSessionStatus: vi.fn(),
    chatFolders: vi.fn().mockResolvedValue([]),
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
vi.mock('../hooks/useWebSocket', () => ({ useWebSocket: () => ({ subscribeLogs: () => {} }) }))

Object.defineProperty(window, 'matchMedia', {
  writable: true,
  value: vi.fn().mockReturnValue({ matches: false, addEventListener: vi.fn(), removeEventListener: vi.fn() }),
})

import ChatPane from '../components/ChatPane'
import CrewComposer from '../pages/members/CrewComposer'
import { api } from '../api/client'

const A = 'chat-41'
const KEY = 'notes-app:questions'
const notesApp = {
  name: 'notes-app',
  enabled: true,
  manifest: {
    displayName: 'Notes',
    contributes: { sessionControls: [{ id: 'questions', entryPoint: 'dist/questions.mjs', label: 'Questions', icon: 'Tag', width: 396, dock: true, statusPath: 'questions-status' }] },
  },
}
const mock = (f: unknown) => f as ReturnType<typeof vi.fn>

beforeEach(() => {
  vi.clearAllMocks()
  mock(api.listApps).mockResolvedValue([notesApp])
  mock(api.appSessionStatus).mockResolvedValue({ state: 'warn', tooltip: 'Two questions open', detail: 'Q4a' })
  mock(api.chatSlotDetail).mockResolvedValue({
    messages: [
      { role: 'user', content: `hello ${A}`, ts: '2026-12-01T00:00:00Z' },
      { role: 'assistant', content: `Reply in ${A}.`, ts: '2026-12-01T00:00:01Z' },
    ],
    running: false, has_more: false, total: 2,
  })
})
afterEach(() => { cleanup() })

describe('a pane that does not opt in', () => {
  it('draws no chip, probes no status, mounts no dock slot and registers no answers page', async () => {
    const store = configureStore({
      reducer: { dashboard: dashboardReducer, chat: chatReducer, notifications: notificationsReducer },
      preloadedState: {
        dashboard: {
          status: null, connected: true,
          slots: [{ key: A, name: 'scout', messages: 2, running: false, mode: 'member', agent: 'scout', pending_approval: false, waiting_for_input: false, last_activity_ts: undefined }],
          unreadSlots: [], refreshTrigger: 0, approvalMode: 'normal',
          subagentRunning: {}, subagentDetails: {}, subagentText: {},
        } as unknown as RootState['dashboard'],
      } as Partial<RootState>,
    })
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    await act(async () => {
      render(
        <Provider store={store}>
          <QueryClientProvider client={qc}>
            <ThemeProvider>
              <MemoryRouter initialEntries={['/members']}>
                <ChatPane slotKey={A} agentLocked composerInput={CrewComposer} frameless crewmate={{ name: 'scout' }} />
              </MemoryRouter>
            </ThemeProvider>
          </QueryClientProvider>
        </Provider>,
      )
    })
    // The pane's own transcript has rendered, so its mount effects have run.
    await waitFor(() => expect(screen.getByText(`Reply in ${A}.`)).toBeTruthy())
    // The app list, a chip's only source, is read by nobody here (an opted-in
    // pane reads it on mount), so no chip can be drawn.
    expect(mock(api.listApps)).not.toHaveBeenCalled()
    expect(document.querySelector(`[data-session-control-key="${KEY}"]`)).toBeNull()
    expect(mock(api.appSessionStatus)).not.toHaveBeenCalled()
    expect(screen.queryByTestId('session-control-dock-slot')).toBeNull()
    expect(answersPage()).toBeNull()
  })
})
