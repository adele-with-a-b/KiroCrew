/**
 * A Bot's thread on the Members page has an installed app's session controls,
 * as an ordinary chat has them: the chip under its composer with the status and
 * the app's reply chips, the open box (from the chip and from a card's open
 * request), and the chat's answers page, so a card's answering mode sends into
 * that thread.
 *
 * `Thread` is the Members thread's own wiring, as `MembersPageThreadColumn`
 * writes it: `usePaneSessionControls(slot)` handed to the thread's `ChatPane`
 * with the crew composer. The box is the real `SessionControlHost`; only the
 * app's bundle is stood in, by a made-up control that records each mount and
 * the session it is handed and holds typed words in its own state. That a pane
 * without the opt-in draws none of it is `ChatPane.appControlsOptOut.test.tsx`.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import type { ReactNode } from 'react'
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { Provider } from 'react-redux'
import { MemoryRouter, Route, Routes, useNavigate } from 'react-router-dom'
import { configureStore } from '@reduxjs/toolkit'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import type { RootState } from '../store'
import { ThemeProvider } from '../hooks/useTheme'
import chatReducer from '../store/chatSlice'
import dashboardReducer from '../store/dashboardSlice'
import notificationsReducer from '../store/notificationsSlice'
import { FOLLOWUP_CHIP_DEBOUNCE_MS } from '../components/FollowUpBar'
import { installFrameWindows } from './LinkPreviewFramesTestUtils'
import { FrameHost, type PreviewFrame, type ShowScope } from '../linkPreview/linkPreviewFrames'
import { readFrameMessage } from '../linkPreview/linkPreviewProtocol'
import { APP_FRAME_TAG } from '../appFrame/frameProtocol'
import { AnsweringMode } from '../linkPreview/answering/answeringMode'
import AnsweringBar from '../linkPreview/answering/AnsweringBar'
import { answersPage } from '../linkPreview/answering/answersPage'
import { sendAppNav } from '../linkPreview/linkPreviewNav'
import { clearSessionControlRequest } from '../app-sdk/sessionControlRequest'
import { selectSlotRunEpoch, settleStopNotRunning, startServerTurn } from '../store/chatSlice'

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
// Counts a send ending the box's dictation (`disarmForSend`), over the real hook.
const voiceSeam = vi.hoisted(() => ({ disarmForSend: vi.fn() }))
vi.mock('../chat-core/composer/useComposerVoice', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../chat-core/composer/useComposerVoice')>()
  return {
    ...actual,
    useComposerVoice: (host: Parameters<typeof actual.useComposerVoice>[0]) => {
      const cv = actual.useComposerVoice(host)
      return { ...cv, disarmForSend: () => { voiceSeam.disarmForSend(); cv.disarmForSend() } }
    },
  }
})
vi.mock('../hooks/useBranding', () => ({ useBranding: () => ({ botName: 'Test', avatar: '' }) }))
vi.mock('../hooks/useAgents', () => ({ useAgents: () => ({ agents: [{ name: 'default' }], defaultAgent: 'default' }) }))
vi.mock('../components/MarkdownRenderer', () => ({ default: ({ content }: { content: string }) => <span>{content}</span> }))
// The bar's keys stand in the person's own presses.
vi.mock('../linkPreview/answering/personPress', () => ({ isPersonPress: () => true }))
// The socket stood in; the turn-end status read stays the facade's real one.
vi.mock('../hooks/useWebSocket', async (orig) => ({
  ...(await orig<typeof import('../hooks/useWebSocket')>()),
  useWebSocket: () => ({ subscribeLogs: () => {} }),
}))
// jsdom marks every event untrusted; the app-key case stands in the person's key.
const trust = vi.hoisted(() => ({ next: false }))
vi.mock('../components/trustedClick', async (orig) => ({
  ...(await orig<typeof import('../components/trustedClick')>()),
  isTrustedEvent: (e: Event) => trust.next || e.isTrusted === true,
}))

/** Each mount of the app's own control module in the real host, and the session it was handed. */
const controlMounts = vi.hoisted(() => [] as Array<{ sessionKey: string; member?: string }>)
vi.mock('../app-sdk', () => ({
  AppApiProvider: (props: { children: ReactNode }) => <>{props.children}</>,
}))
// The app's bundle, stood in: a made-up control that holds the words typed into
// it in its own state, so a remount is seen as those words gone.
vi.mock('../components/appBundleImport', async () => {
  const { useEffect, useState } = await import('react')
  function MadeUpControl({ session }: { session: { sessionKey: string; member?: { name: string } } }) {
    const [typed, setTyped] = useState('')
    // One record per mount: the host keys the control on the session key, so
    // neither value changes while one control stays mounted.
    const { sessionKey } = session
    const member = session.member?.name
    useEffect(() => { controlMounts.push({ sessionKey, member }) }, [sessionKey, member])
    return (
      <div data-testid="sc-control" data-session-key={session.sessionKey}>
        <input aria-label="note" value={typed} onChange={e => setTyped(e.target.value)} />
      </div>
    )
  }
  return { importAppBundle: () => Promise.resolve({ default: MadeUpControl }) }
})

Object.defineProperty(window, 'matchMedia', {
  writable: true,
  value: vi.fn().mockReturnValue({ matches: false, addEventListener: vi.fn(), removeEventListener: vi.fn() }),
})

import ChatPane from '../components/ChatPane'
import CrewComposer from '../pages/members/CrewComposer'
import { usePaneSessionControls } from '../components/paneSessionControls'
import { useAnswersPage } from '../pages/chat/page/useAnswersPage'
import { api } from '../api/client'
import { crewDisplayName } from '../components/AgentSelector'

installFrameWindows()

const A = 'chat-41'
const B = 'chat-42'
const KEY = 'notes-app:questions'
const notesApp = {
  name: 'notes-app',
  enabled: true,
  manifest: {
    displayName: 'Notes',
    contributes: { sessionControls: [{ id: 'questions', entryPoint: 'dist/questions.mjs', label: 'Questions', icon: 'Tag', width: 396, dock: true, statusPath: 'questions-status', keys: [{ id: 'questions', label: 'Open Questions', default: 'Ctrl+Shift+N' }] }] },
  },
}
const rowsFor = (slot: string) => [
  { role: 'user', content: `hello ${slot}`, ts: '2026-12-01T00:00:00Z' },
  { role: 'assistant', content: `Reply in ${slot}.`, ts: '2026-12-01T00:00:01Z' },
]

const mock = (f: unknown) => f as ReturnType<typeof vi.fn>

function makeStore() {
  const slot = (key: string, name: string) => ({ key, name, messages: 2, running: false, mode: 'member', agent: name, pending_approval: false, waiting_for_input: false, last_activity_ts: undefined })
  return configureStore({
    reducer: { dashboard: dashboardReducer, chat: chatReducer, notifications: notificationsReducer },
    preloadedState: {
      dashboard: {
        status: null, connected: true,
        slots: [slot(A, 'scout'), slot(B, 'pilot')],
        unreadSlots: [], refreshTrigger: 0, approvalMode: 'normal',
        subagentRunning: {}, subagentDetails: {}, subagentText: {},
      } as unknown as RootState['dashboard'],
    } as Partial<RootState>,
  })
}

/** The Members page's key gate for the thread (`threadKeysOn` there), as the test sets it. */
const page = vi.hoisted(() => ({ keysOff: false }))
/** The Members thread's pane, wired as `MembersPageThreadColumn` wires it. */
function Thread({ slot }: { slot: string }) {
  const appControls = usePaneSessionControls(slot, { keysOff: page.keysOff })
  return <ChatPane slotKey={slot} agentLocked composerInput={CrewComposer} frameless crewmate={{ name: slot === A ? 'scout' : 'pilot' }} appControls={appControls} />
}

/** The ordinary chat page's answers page (`ChatPage`'s `useAnswersPage`), with its send recorded. */
const chatPageSends = vi.hoisted(() => [] as Array<{ text?: string; slot?: string; meta?: Record<string, unknown> }>)
function ChatRoute() {
  useAnswersPage({
    slot: 'chat-7', chatTitle: 'garden-log', canSend: () => true, steerFlag: () => undefined,
    send: async (text, slot, _s, _i, _n, _u, _r, _f, rowMeta) => { chatPageSends.push({ text, slot, meta: rowMeta }); return true },
  })
  return <div data-testid="chat-route" />
}
let go: (to: string) => void = () => {}
function Nav() { const n = useNavigate(); go = (to) => n(to); return null }

async function renderThread(slot = A, { route = '/members' }: { route?: string } = {}) {
  const store = makeStore()
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const ui = (s: string) => (
    <Provider store={store}>
      <QueryClientProvider client={qc}>
        <ThemeProvider>
          <MemoryRouter initialEntries={[route]}>
            <Nav />
            <Routes>
              <Route path="/members" element={<Thread slot={s} />} />
              <Route path="/chat" element={<ChatRoute />} />
              <Route path="/elsewhere" element={<div data-testid="elsewhere" />} />
            </Routes>
          </MemoryRouter>
        </ThemeProvider>
      </QueryClientProvider>
    </Provider>
  )
  let utils!: ReturnType<typeof render>
  await act(async () => { utils = render(ui(slot)) })
  await waitFor(() => expect(screen.getByText(`Reply in ${slot}.`)).toBeTruthy())
  return { ...utils, store, switchTo: async (s: string) => { await act(async () => { utils.rerender(ui(s)) }); await waitFor(() => expect(screen.getByText(`Reply in ${s}.`)).toBeTruthy()) } }
}

const chip = () => document.querySelector<HTMLButtonElement>(`[data-session-control-key="${KEY}"]`)

beforeEach(() => {
  vi.clearAllMocks()
  controlMounts.length = 0
  trust.next = false
  page.keysOff = false
  chatPageSends.length = 0
  sessionStorage.clear()
  localStorage.clear()
  mock(api.listApps).mockResolvedValue([notesApp])
  mock(api.chatSlotDetail).mockImplementation((slot: string) => Promise.resolve({ messages: rowsFor(slot), running: false, has_more: false, total: 2 }))
  mock(api.appSessionStatus).mockImplementation((_app: string, _path: string, params: { session_key: string }) =>
    Promise.resolve(params.session_key === `dashboard:${A}`
      ? { state: 'warn', tooltip: 'Two questions open', detail: 'Q4a', replyChips: { options: ['Q4a agreed', 'Q4a later'] } }
      : { state: 'none' }))
  mock(api.sendChat).mockResolvedValue({ ok: true, json: () => Promise.resolve({ ok: true }) })
})
afterEach(() => {
  cleanup()
  clearSessionControlRequest(`dashboard:${A}`, KEY)
  clearSessionControlRequest(`dashboard:${B}`, KEY)
  vi.useRealTimers()
})

describe('a Bot thread on the Members page: the app\'s chips', () => {
  it('draws the control\'s chip under the thread\'s composer, with its status and the app\'s reply chips', async () => {
    await renderThread()
    await waitFor(() => expect(chip()).toBeTruthy())
    expect(mock(api.appSessionStatus)).toHaveBeenCalledWith('notes-app', 'questions-status', { session_key: `dashboard:${A}` }, false)
    await waitFor(() => expect(chip()!.textContent).toContain('Q4a'))
    // The app's reply chips, in place of the reply's own.
    expect(await screen.findByRole('button', { name: 'Q4a agreed' })).toBeTruthy()
    expect(screen.getByRole('button', { name: 'Q4a later' })).toBeTruthy()
  })

  it('a click on the chip opens the box bound to the thread: `dashboard:<slot>` and the Bot\'s name', async () => {
    await renderThread()
    await waitFor(() => expect(chip()).toBeTruthy())
    fireEvent.click(chip()!)
    await waitFor(() => expect(screen.getByTestId('sc-control')).toBeTruthy())
    expect(controlMounts).toEqual([{ sessionKey: `dashboard:${A}`, member: crewDisplayName({ name: 'scout' }) }])
    // A second click closes it.
    fireEvent.click(chip()!)
    await waitFor(() => expect(screen.queryByTestId('sc-control')).toBeNull())
  })

  it('a card\'s open request for the thread\'s chat opens the box; one for another chat is not taken', async () => {
    await renderThread()
    await waitFor(() => expect(chip()).toBeTruthy())
    let other: ReturnType<typeof sendAppNav> = true
    act(() => { other = sendAppNav({ kind: 'open', slot: B, appName: 'notes-app', target: { kind: 'sessionControl', id: 'questions' }, payload: { label: 'Q1a' }, via: 'link' }) })
    expect(other).toBe('not_on_screen')
    expect(screen.queryByTestId('sc-control')).toBeNull()
    let mine: ReturnType<typeof sendAppNav> = false
    act(() => { mine = sendAppNav({ kind: 'open', slot: A, appName: 'notes-app', target: { kind: 'sessionControl', id: 'questions' }, payload: { label: 'Q4a' }, via: 'link' }) })
    expect(mine).toBe(true)
    await waitFor(() => expect(screen.getByTestId('sc-control').getAttribute('data-session-key')).toBe(`dashboard:${A}`))
  })

  it('sending one of the app\'s reply chips turns that list off until the app answers again', async () => {
    await renderThread()
    const agreed = await screen.findByRole('button', { name: 'Q4a agreed' })
    vi.useFakeTimers({ shouldAdvanceTime: true })
    fireEvent.doubleClick(agreed)
    act(() => { vi.advanceTimersByTime(FOLLOWUP_CHIP_DEBOUNCE_MS + 10) })
    vi.useRealTimers()
    await waitFor(() => expect(mock(api.sendChat)).toHaveBeenCalledTimes(1))
    expect(mock(api.sendChat).mock.calls[0][0]).toContain('Q4a agreed')
    await waitFor(() => expect(screen.queryByRole('button', { name: 'Q4a agreed' })).toBeNull())
  })

  it('a failed app list, or a failed status probe, draws the chat page\'s "controls unavailable" notice in the thread', async () => {
    mock(api.listApps).mockRejectedValue(new Error('apps route down'))
    const first = await renderThread()
    expect(await screen.findByText('Session controls unavailable')).toBeTruthy()
    first.unmount()
    mock(api.listApps).mockResolvedValue([notesApp])
    mock(api.appSessionStatus).mockRejectedValue(new Error('probe down'))
    await renderThread()
    await waitFor(() => expect(chip()).toBeTruthy())
    expect(await screen.findByText('Session controls unavailable')).toBeTruthy()
  })

  it('the notice keeps the message column, as the bars beside it in the status stack do', async () => {
    mock(api.listApps).mockRejectedValue(new Error('apps route down'))
    await renderThread()
    const notice = await screen.findByText('Session controls unavailable')
    const stack = screen.getByTestId('composer-status-stack')
    // The column the card slot below uses: its gutter and the content-width clamp.
    const column = notice.closest('.px-4.mx-auto.w-full') as HTMLElement | null
    expect(column).not.toBeNull()
    expect(stack.contains(column)).toBe(true)
    expect(column!.style.maxWidth).toBe('var(--mc-content-width, 900px)')
  })

  it('the end of the thread\'s turn asks the app\'s status again, and the sent list comes back with the newer answer', async () => {
    const view = await renderThread()
    const agreed = await screen.findByRole('button', { name: 'Q4a agreed' })
    vi.useFakeTimers({ shouldAdvanceTime: true })
    fireEvent.doubleClick(agreed)
    act(() => { vi.advanceTimersByTime(FOLLOWUP_CHIP_DEBOUNCE_MS + 10) })
    vi.useRealTimers()
    await waitFor(() => expect(screen.queryByRole('button', { name: 'Q4a agreed' })).toBeNull())
    const asked = mock(api.appSessionStatus).mock.calls.length
    // The Bot's turn runs and ends in the thread's chat (not the chat page's
    // active chat): the store's own turn start and turn end for that slot.
    act(() => { view.store.dispatch(startServerTurn({ slot: A, epoch: selectSlotRunEpoch(view.store.getState() as RootState, A) })) })
    act(() => { view.store.dispatch(settleStopNotRunning({ slot: A })) })
    await waitFor(() => expect(mock(api.appSessionStatus).mock.calls.length).toBeGreaterThan(asked))
    expect(mock(api.appSessionStatus)).toHaveBeenLastCalledWith('notes-app', 'questions-status', { session_key: `dashboard:${A}` }, false)
    // The app's answer to that later ask lifts the sent list's hold.
    expect(await screen.findByRole('button', { name: 'Q4a agreed' })).toBeTruthy()
  })
})

describe('a Bot thread on the Members page: the app\'s keys', () => {
  const press = () => {
    const e = new KeyboardEvent('keydown', { code: 'KeyN', key: 'N', ctrlKey: true, shiftKey: true, bubbles: true, cancelable: true })
    act(() => { document.body.dispatchEvent(e) })
    return e
  }
  /** The chip laid out, as a browser draws it (the test DOM draws no rects). */
  const laidOut = (el: HTMLElement) => { el.getClientRects = () => [{ width: 20, height: 20 }] as unknown as DOMRectList }

  it('under the page\'s gate (a cover, or the side panel\'s session in focus) the key opens nothing; with the thread in front it opens the box', async () => {
    trust.next = true
    page.keysOff = true
    const view = await renderThread()
    await waitFor(() => expect(chip()).toBeTruthy())
    laidOut(chip()!)
    expect(press().defaultPrevented).toBe(false)
    expect(screen.queryByTestId('sc-control')).toBeNull()
    // The page lifts its gate (the cover closed, focus back in the thread).
    page.keysOff = false
    await view.switchTo(A)
    laidOut(chip()!)
    expect(press().defaultPrevented).toBe(true)
    await waitFor(() => expect(screen.getByTestId('sc-control').getAttribute('data-session-key')).toBe(`dashboard:${A}`))
  })
})

describe('a Bot thread on the Members page: answering mode', () => {
  const SCOPE = (slot: string): ShowScope => ({ slot, origin: { ts: 't1' }, messages: true })
  let host: FrameHost
  let mode: AnsweringMode
  let stop: () => void
  let replies: unknown[]
  beforeEach(() => {
    replies = []
    mode = new AnsweringMode({
      granted: () => true,
      appTitle: () => 'Notes',
      // nosemgrep: javascript.browser.security.wildcard-postmessage-configuration.wildcard-postmessage-configuration -- a test's own frame in jsdom
      post: (frame, msg) => frame.el.contentWindow?.postMessage({ [APP_FRAME_TAG]: 1, ...msg }, '*'),
    })
    stop = mode.start()
    host = new FrameHost({
      mint: async () => ({ frame: '/app-frame/notes-app/lp/f/tok', capability: 'cap', ttl: 3600 }),
      theme: () => 'light',
      onFailed() {}, onTextPatternsOff() {}, onEscape() {}, onFramesChanged() {},
      onAnswering: (frame, msg, gate, reply) => mode.onFrameMessage(frame, msg, gate, (r) => { replies.push(r); reply(r) }),
      onCardGone: (frame) => mode.cardGone(frame),
    })
  })
  afterEach(() => {
    stop()
    host.disposeAll()
    Reflect.deleteProperty(navigator, 'userActivation')
  })
  const fromFrame = (frame: PreviewFrame, m: Record<string, unknown>) => {
    const msg = readFrameMessage({ [APP_FRAME_TAG]: 1, invocation: frame.invocation, ...m })
    if (msg) host.handle(frame, msg)
  }
  /** A ready, shown, opened, pinned and clicked card in chat `slot`, then its `enter`. */
  async function enterIn(slot: string) {
    const frame = host.hoverFrame(KEY, 'notes-app')
    host.handle(frame, { type: 'ready' })
    await frame.ready
    // Inside act: the card taking focus and its `enter` both update the page
    // (the message box's focus, the answer bar).
    let shown = false
    await act(async () => {
      shown = await host.show(frame, { text: '[Q4a]' }, { left: 100, top: 50, width: 40, height: 16 }, undefined, { trigger: 'click', scope: SCOPE(slot) })
      host.handle(frame, { type: 'open', invocation: frame.invocation })
      host.handle(frame, { type: 'pin', invocation: frame.invocation, pinned: true })
      Object.defineProperty(navigator, 'userActivation', { configurable: true, value: { isActive: true } })
      frame.el.tabIndex = 0
      frame.el.focus()
      fromFrame(frame, { type: 'answering', op: 'enter', request: 1, place: 'Q4a · 1 of 1', hint: 'go', keys: [{ key: 'Tab', label: 'go' }] })
    })
    expect(shown).toBe(true)
    return frame
  }

  it('enters in the thread\'s chat; Shift+Enter on Crew\'s line sends into the thread once, with `meta.answers`; the line names the Bot and sits under the thread\'s box', async () => {
    const rect = (top: number, height: number) => () => ({ left: 10, top, width: 300, height, right: 310, bottom: top + height, x: 10, y: top, toJSON() {} }) as DOMRect
    // Another message box on the page, ahead of the thread's in the document.
    const other = document.createElement('div')
    other.setAttribute('data-testid', 'input-wrapper')
    other.getBoundingClientRect = rect(700, 40)
    document.body.prepend(other)
    await renderThread()
    const box = document.querySelector<HTMLElement>(`[data-pane-slot="${A}"] [data-testid="input-wrapper"]`)!
    box.getBoundingClientRect = rect(400, 50)
    render(<AnsweringBar mode={mode} />)
    expect(answersPage()?.slot).toBe(A)
    const frame = await enterIn(A)
    expect(replies).toEqual([true])
    expect(mode.state?.slot).toBe(A)
    // The card laid out, as a browser draws it: the bar hangs under it, and
    // follows its rect every frame.
    frame.el.getBoundingClientRect = rect(50, 300)
    act(() => { fromFrame(frame, { type: 'answering', op: 'hand', request: 2, text: 'Q4a yes, after lunch.', count: 1, rev: mode.state?.lineRev ?? 0 }) })
    // The line names the chat it answers into as the thread's row does: the Bot.
    await waitFor(() => expect(screen.getByTestId('answering-preview').textContent).toContain(`1 answer to ${crewDisplayName({ name: 'scout' })}`))
    // The mode line hangs under the thread's own message box.
    expect(screen.getByTestId('answering-mode-line').style.top).toBe('456px')
    await act(async () => { fireEvent.keyDown(screen.getByTestId('answering-line'), { key: 'Enter', shiftKey: true }) })
    await waitFor(() => expect(mock(api.sendChat)).toHaveBeenCalledTimes(1))
    const [text, slot, , , meta] = mock(api.sendChat).mock.calls[0]
    expect(text).toBe('Q4a yes, after lunch.')
    expect(slot).toBe(A)
    expect(meta).toMatchObject({ answers: { count: 1, app: 'Notes' } })
    other.remove()
  })

  // A failed answer, as the chat page's isolated send with its own failure
  // report fails (`composerSend.ts`): said once, by the card's bar.
  const rowsOf = (view: { store: { getState(): unknown } }) => (view.store.getState() as RootState).chat.slotMessages[A] ?? []
  const answerRows = (view: { store: { getState(): unknown } }) => rowsOf(view).filter(m => m.role === 'user' && m.content === 'Q4a yes, after lunch.')

  it('a lost answer keeps its words in the thread, marked not yet confirmed, and adds no error row', async () => {
    mock(api.sendChat).mockRejectedValue(new TypeError('Failed to fetch'))
    const view = await renderThread()
    const frame = await enterIn(A)
    fromFrame(frame, { type: 'answering', op: 'hand', request: 2, text: 'Q4a yes, after lunch.', count: 1, rev: mode.state?.lineRev ?? 0 })
    await act(async () => { await mode.pressSend() })
    expect(mock(api.sendChat)).toHaveBeenCalledTimes(1)
    // Never shown as sent: the bubble stays, with its pending mark.
    expect(answerRows(view)).toHaveLength(1)
    expect(answerRows(view)[0].meta?.deliveryUnconfirmed).toBe(true)
    // Drawn as the chat page draws it: the answers row, its words behind
    // "Show full message", with the pending line.
    expect(await screen.findByText(/Delivery pending/)).toBeTruthy()
    // Said once: no error row and no notice under it; the mode ended unconfirmed.
    expect(rowsOf(view).filter(m => m.role === 'error' || m.role === 'notice')).toEqual([])
    expect(mode.state).toBeNull()
  })

  it('a refused answer is said once, in the bar, with the server\'s reason; no error row and no bubble', async () => {
    mock(api.sendChat).mockResolvedValue({ ok: false, status: 409, json: () => Promise.resolve({ error: 'slot agent mismatch' }) })
    const view = await renderThread()
    const frame = await enterIn(A)
    fromFrame(frame, { type: 'answering', op: 'hand', request: 2, text: 'Q4a yes, after lunch.', count: 1, rev: mode.state?.lineRev ?? 0 })
    await act(async () => { await mode.pressSend() })
    expect(mock(api.sendChat)).toHaveBeenCalledTimes(1)
    expect(mode.state?.note).toBe('refused')
    expect(mode.state?.refusal).toContain('slot agent mismatch')
    // The words stay in the bar, to send again.
    expect(mode.state?.handed?.text).toBe('Q4a yes, after lunch.')
    expect(rowsOf(view).filter(m => m.role === 'error')).toEqual([])
    expect(answerRows(view)).toEqual([])
  })

  it('a late answer keeps its bubble, marked not yet confirmed, and adds no notice under it', async () => {
    // The send's deadline fired (`response-late`): the bar says it, once.
    mock(api.sendChat).mockRejectedValue(new DOMException('The send took too long.', 'AbortError'))
    const view = await renderThread()
    const frame = await enterIn(A)
    fromFrame(frame, { type: 'answering', op: 'hand', request: 2, text: 'Q4a yes, after lunch.', count: 1, rev: mode.state?.lineRev ?? 0 })
    await act(async () => { await mode.pressSend() })
    expect(mock(api.sendChat)).toHaveBeenCalledTimes(1)
    expect(answerRows(view)).toHaveLength(1)
    expect(answerRows(view)[0].meta?.deliveryUnconfirmed).toBe(true)
    expect(rowsOf(view).filter(m => m.role === 'error' || m.role === 'notice')).toEqual([])
  })

  /** One answer sent from the card, delivered. */
  async function sendAnswer() {
    const view = await renderThread()
    const frame = await enterIn(A)
    fromFrame(frame, { type: 'answering', op: 'hand', request: 2, text: 'Q4a yes, after lunch.', count: 1, rev: mode.state?.lineRev ?? 0 })
    voiceSeam.disarmForSend.mockClear()
    await act(async () => { await mode.pressSend() })
    expect(mock(api.sendChat)).toHaveBeenCalledTimes(1)
    await waitFor(() => expect(answerRows(view)).toHaveLength(1))
    return view
  }

  it('an answer leaves the dictation in the thread\'s box running', async () => {
    await sendAnswer()
    // Dictation into the box is the person's own, not the card's.
    expect(voiceSeam.disarmForSend).not.toHaveBeenCalled()
  })

  it('an answer is not read aloud as the person\'s message', async () => {
    const view = await sendAnswer()
    // The thread's live region speaks no "You: …" line for the card's words.
    const live = view.container.querySelector(`[data-pane-slot="${A}"] .chat-container [aria-live]`)
    expect(live).not.toBeNull()
    expect(live!.textContent ?? '').not.toContain('Q4a yes, after lunch.')
  })

  it('a card for another chat is refused `not_on_screen`', async () => {
    await renderThread()
    await enterIn(B)
    expect(replies).toEqual(['not_on_screen'])
    expect(mode.state).toBeNull()
  })

  it('switching Bot A to B: no box stays open, the control is mounted afresh for B (A\'s typed words gone), and A\'s armed mode sends nothing into B', async () => {
    const view = await renderThread()
    await waitFor(() => expect(chip()).toBeTruthy())
    fireEvent.click(chip()!)
    await waitFor(() => expect(screen.getByTestId('sc-control')).toBeTruthy())
    // Words typed into A's control, held in its own state.
    fireEvent.change(screen.getByRole('textbox', { name: 'note' }), { target: { value: 'for scout only' } })
    expect((screen.getByRole('textbox', { name: 'note' }) as HTMLInputElement).value).toBe('for scout only')
    const frame = await enterIn(A)
    fromFrame(frame, { type: 'answering', op: 'hand', request: 2, text: 'Q4a yes.', count: 1, rev: mode.state?.lineRev ?? 0 })
    expect(mode.state?.slot).toBe(A)
    await view.switchTo(B)
    expect(screen.queryByTestId('sc-control')).toBeNull()
    expect(answersPage()?.slot).toBe(B)
    // The chat change ended A's mode; a press now sends nothing anywhere.
    expect(mode.state).toBeNull()
    await act(async () => { await mode.pressSend() })
    expect(mock(api.sendChat)).not.toHaveBeenCalled()
    await waitFor(() => expect(chip()).toBeTruthy())
    fireEvent.click(chip()!)
    await waitFor(() => expect(screen.getByTestId('sc-control').getAttribute('data-session-key')).toBe(`dashboard:${B}`))
    // A fresh mount for B, under the real host: nothing of A's typing is in it.
    expect(controlMounts.map(m => m.sessionKey)).toEqual([`dashboard:${A}`, `dashboard:${B}`])
    expect((screen.getByRole('textbox', { name: 'note' }) as HTMLInputElement).value).toBe('')
  })

  it('leaving the Members page drops its answers page; the ordinary chat page then answers as today', async () => {
    await renderThread()
    expect(answersPage()?.slot).toBe(A)
    await act(async () => { go('/elsewhere') })
    await waitFor(() => expect(screen.getByTestId('elsewhere')).toBeTruthy())
    expect(answersPage()).toBeNull()
    await act(async () => { go('/chat') })
    await waitFor(() => expect(screen.getByTestId('chat-route')).toBeTruthy())
    expect(answersPage()?.slot).toBe('chat-7')
    const frame = await enterIn('chat-7')
    expect(replies).toEqual([true])
    fromFrame(frame, { type: 'answering', op: 'hand', request: 2, text: 'Q4a yes.', count: 1, rev: mode.state?.lineRev ?? 0 })
    await act(async () => { await mode.pressSend() })
    expect(chatPageSends).toEqual([{ text: 'Q4a yes.', slot: 'chat-7', meta: { answers: { count: 1, app: 'Notes' } } }])
    expect(mock(api.sendChat)).not.toHaveBeenCalled()
  })
})
