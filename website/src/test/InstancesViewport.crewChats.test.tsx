/**
 * A crew's tab on a dashboard address that cannot embed its pane (the phone, a
 * tunnel or proxy origin) lists the crew's open chats, and each one opens in the
 * crew window through the dashboard address. On a local address the pane loads
 * as before. Spec: docs/system-specs/modules/instances.md, "Non-loopback
 * dashboard origin".
 */
import { useState, type ReactNode } from 'react'
import { describe, it, expect, vi, beforeEach, afterEach, onTestFinished } from 'vitest'
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { Provider } from 'react-redux'
import { BrowserRouter, useNavigate } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { createConnectedTestStore } from './helpers'
import { ThemeProvider } from '../hooks/useTheme'

const mocks = vi.hoisted(() => ({
  listInstances: vi.fn(),
  instanceChatSlots: vi.fn(),
  instancesCapabilities: vi.fn(),
  crewPeerPost: vi.fn(),
  crewPeerGet: vi.fn(),
  connectInstance: vi.fn(),
  refreshInstanceToken: vi.fn(),
  disconnectInstance: vi.fn(),
}))
// Every other client call answers empty.
vi.mock('../api/client', async () => ({
  ApiError: (await vi.importActual<typeof import('../api/client')>('../api/client')).ApiError,
  api: new Proxy(mocks as Record<string | symbol, unknown>, {
    get: (t, prop) => {
      if (!(prop in t)) t[prop] = vi.fn().mockResolvedValue({})
      return t[prop]
    },
  }),
}))
vi.mock('../lib/embedded', () => ({ isEmbeddedPane: vi.fn(() => false) }))
// The test document's own origin is a local one; a test off it says so here.
vi.mock('../lib/tunnelOrigin', async importOriginal => {
  const actual = await importOriginal<typeof import('../lib/tunnelOrigin')>()
  return { ...actual, isEmbeddableLoopbackOrigin: vi.fn(actual.isEmbeddableLoopbackOrigin) }
})

import InstancesViewport from '../components/InstancesViewport'
import {
  NavigationBackGuard, NavigationLeaveGuardProvider, usePublishNavigationStake, useRegisterNavigationLeaveGuard,
} from '../components/NavigationLeaveGuard'
import { crewAddressPath, useCrewAddressLink } from '../lib/crewDeepLink'
import {
  _resetRouteHistoryPositionForTest, getRouteHistoryPosition, isTrapEntry, recordRouteNavigation, routerEntry,
} from '../lib/routeHistoryPosition'
import { isEmbeddableLoopbackOrigin } from '../lib/tunnelOrigin'
import CrewChatWindow from '../pages/chat/crew-window/CrewChatWindow'
import {
  closeCrewWindow, currentCrewWindow, readCrewDraft, reloadCrewWindowForTest, useCrewWindow, writeCrewDraft,
} from '../pages/chat/crew-window/crewWindowStore'
import { removeWarm, setActiveId } from '../store/instancesSlice'

const NOW = new Date('2026-11-28T15:00:00Z')

function crew(state: string) {
  return {
    id: 'cd-1', name: 'Studio Mac', ssh_host: 'studio-alias', remote_port: 7777, local_port: 7778, ttl: '20h', remote_bin: '',
    status: { instance_id: 'cd-1', state, local_port: 7778, remote_port: 7777 },
  }
}

const SLOTS = [
  { key: 'k-sourdough', title: 'Sourdough schedule', agent: 'default', running: false, last_turn_ts: '2026-11-28T14:07:00Z' },
  { key: 'k-flour', title: 'Flour order for December', agent: 'default', running: true, last_turn_ts: '2026-11-28T14:59:00Z' },
]

/** The shell's address-link hook over the viewport, on a real history, as the app mounts them. */
function Shell() {
  useCrewAddressLink()
  return <InstancesViewport />
}

/** The local page under the crew's tab (hidden, still mounted), holding a draft. */
function DraftPage({ guard }: { guard: () => boolean }) {
  useRegisterNavigationLeaveGuard(guard)
  usePublishNavigationStake(true)
  return null
}

/** A page that starts a draft only when told, so the leave guard's trap is
 *  pushed after the tap, whose push is what tells the guard where the top is. */
function LateDraft({ answer }: { answer: () => boolean }) {
  const [dirty, setDirty] = useState(false)
  useRegisterNavigationLeaveGuard(() => !dirty || answer())
  usePublishNavigationStake(dirty)
  return <button onClick={() => setDirty(true)}>Start a draft</button>
}

/** Opens the dashboard address the way the list's tap does, from any tab. */
function OpenAddress() {
  const navigate = useNavigate()
  return <button onClick={() => navigate(crewAddressPath('cd-1', 'k-sourdough'))}>Open the address</button>
}

/** A router move from in the app: the chat page's URL writer replaces the
 *  entry, a page change pushes one. */
function Go({ to, replace = false }: { to: string; replace?: boolean }) {
  const navigate = useNavigate()
  return <button onClick={() => navigate(to, { replace })}>{(replace ? 'Replace with ' : 'Go to ') + to}</button>
}

/** The crew window as the chat page draws it, from the window store. */
function WindowHost() {
  const target = useCrewWindow()
  return target ? <CrewChatWindow key={`${target.instanceId}:${target.key}`} target={target} /> : null
}

/** Mounted under the app's leave-guard provider, as `main.tsx` does; `draftGuard`
 *  puts a page with an unsaved draft under the tab. `reload` mounts again on the
 *  entry the last mount left, its state included, with the store on Local, as
 *  a page reload does. `extra` mounts before the shell, `after` after it, so
 *  their `popstate` listeners run before or after the address link's. */
function mount(
  warm: Record<string, { port: number; token: string }> = {},
  draftGuard?: () => boolean,
  { reload = false, extra, after }: { reload?: boolean; extra?: ReactNode; after?: ReactNode } = {},
) {
  if (!reload) window.history.replaceState(null, '', '/chat')
  const store = createConnectedTestStore({
    instances: { warm, activeId: reload ? null : 'cd-1', mru: ['cd-1'], unread: {}, ready: {}, host: null },
  })
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
  render(
    <QueryClientProvider client={qc}><Provider store={store}><ThemeProvider><BrowserRouter><NavigationLeaveGuardProvider>
      {draftGuard && <DraftPage guard={draftGuard} />}
      {extra}
      <Shell />
      {after}
    </NavigationLeaveGuardProvider></BrowserRouter></ThemeProvider></Provider></QueryClientProvider>,
  )
  return Object.assign(store, { qc })
}

/** Let an open that was (wrongly) started reach the crew window before it is checked. */
const settle = () => act(async () => { await new Promise(resolve => setTimeout(resolve, 0)) })

const SOURDOUGH = { instanceId: 'cd-1', key: 'k-sourdough' }
/** The mark the address link leaves on the entry it opened the window on. */
const markOnEntry = () => (window.history.state as { crewTab?: unknown } | null)?.crewTab

/** Tap the chat and wait for its window: the address link marks the entry in
 *  the same step as it opens the window. */
async function tapSourdough() {
  fireEvent.click(await screen.findByText('Sourdough schedule'))
  await waitFor(() => expect(currentCrewWindow()).toEqual(SOURDOUGH))
}

/** happy-dom moves the stack and fires `popstate` inside `back()` and `go()`. */
const pressBack = () => act(async () => { window.history.back() })
const pressForward = () => act(async () => { window.history.forward() })

const offLocalAddress = () => vi.mocked(isEmbeddableLoopbackOrigin).mockReturnValue(false)

beforeEach(() => {
  vi.clearAllMocks()
  // A test below makes the create fail; no later test inherits that, nor
  // another test's capabilities answer (clearAllMocks keeps implementations).
  mocks.crewPeerPost.mockReset()
  mocks.instancesCapabilities.mockReset()
  vi.useFakeTimers({ toFake: ['Date'] })
  vi.setSystemTime(NOW)
  closeCrewWindow()
  mocks.listInstances.mockResolvedValue({ instances: [crew('connected')], warm_set_cap: 5 })
  mocks.instanceChatSlots.mockResolvedValue(SLOTS)
  mocks.crewPeerGet.mockResolvedValue([])
  mocks.connectInstance.mockResolvedValue({ state: 'connected', local_port: 7778, token: 'tok' })
})

afterEach(() => {
  vi.useRealTimers()
  vi.mocked(isEmbeddableLoopbackOrigin).mockReset()
  // A window host is still mounted here (testing-library unmounts after this hook).
  act(() => { closeCrewWindow() })
  window.history.replaceState(null, '', '/')
})

describe("a crew's tab off a local address", () => {
  it("lists the crew's open chats, newest first, with one New chat row and the notice, in place of the card", async () => {
    offLocalAddress()
    mount()
    expect(await screen.findByRole('heading', { name: 'Chats on Studio Mac' })).toBeTruthy()
    await screen.findByText('Sourdough schedule')
    const titles = ['Flour order for December', 'Sourdough schedule'].map(t => screen.getByText(t))
    expect(titles[0].compareDocumentPosition(titles[1]) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    // The busy chat says so; the crew sends no detail of what it is doing.
    expect(screen.getAllByText('Working…')).toHaveLength(1)
    expect(screen.getByTestId('remote-crew-chat-status')).toHaveTextContent('2 chats')
    expect(screen.getByRole('button', { name: 'New chat' })).toBeEnabled()
    expect(screen.getByText(/Only chats show here\. For the rest of Studio Mac/)).toBeTruthy()
    expect(document.body.textContent).not.toContain('This pane needs a local dashboard address')
    expect(document.querySelector('iframe')).toBeNull()
    expect(mocks.instanceChatSlots).toHaveBeenCalledWith('cd-1')
  })

  it('reads no folder tree: the list draws no folders', async () => {
    offLocalAddress()
    mount()
    await screen.findByText('Sourdough schedule')
    expect(mocks.crewPeerGet).not.toHaveBeenCalledWith('cd-1', 'api/chat/folders')
  })

  it('says why when the list read fails with no rows, and shows no count', async () => {
    offLocalAddress()
    mocks.instanceChatSlots.mockRejectedValue(new Error('crew did not answer'))
    mount()
    expect(await screen.findByText('Sessions from Studio Mac are unavailable right now.')).toBeTruthy()
    expect(screen.getByText('crew did not answer')).toBeTruthy()
    expect(screen.getByTestId('remote-crew-chat-status').textContent).toBe('')
  })

  it('opens a tapped chat in the crew window over the local chat page, through the dashboard address', async () => {
    offLocalAddress()
    const store = mount()
    fireEvent.click(await screen.findByText('Sourdough schedule'))
    await waitFor(() => expect(currentCrewWindow()).toEqual({ instanceId: 'cd-1', key: 'k-sourdough' }))
    expect(store.getState().instances.activeId).toBeNull()
    expect(window.location.pathname).toBe('/chat')
    expect(window.location.search).toBe('')
  })

  it('starts a New chat on the crew and opens it in the crew window', async () => {
    offLocalAddress()
    mocks.instancesCapabilities.mockResolvedValue({ version_match: true })
    mocks.crewPeerPost.mockResolvedValue({ key: 'k-new' })
    mount()
    // Enabled once the crew list says the crew is connected.
    const newChat = await screen.findByRole('button', { name: 'New chat' })
    await waitFor(() => expect(newChat).toBeEnabled())
    fireEvent.click(newChat)
    await waitFor(() => expect(currentCrewWindow()).toEqual({ instanceId: 'cd-1', key: 'k-new' }))
    expect(mocks.crewPeerPost).toHaveBeenCalledTimes(1)
    expect(mocks.crewPeerPost).toHaveBeenCalledWith('cd-1', 'api/chat/slots', expect.objectContaining({ memory_mode: expect.any(String) }))
  })

  it('shows why a New chat create failed, and opens nothing', async () => {
    offLocalAddress()
    mocks.instancesCapabilities.mockResolvedValue({ version_match: true })
    mocks.crewPeerPost.mockRejectedValue(new Error('crew refused the new chat'))
    mount()
    const newChat = await screen.findByRole('button', { name: 'New chat' })
    await waitFor(() => expect(newChat).toBeEnabled())
    fireEvent.click(newChat)
    expect(await screen.findByTestId('remote-crew-new-chat-error')).toHaveTextContent('crew refused the new chat')
    expect(mocks.crewPeerPost).toHaveBeenCalledTimes(1)
    expect(currentCrewWindow()).toBeNull()
    expect(window.location.pathname + window.location.search).toBe('/chat')
  })

  // The local page under the tab is hidden, not unmounted: opening a chat
  // navigates away from it, so the page is asked first, as on every in-app exit.
  it('asks the page under the tab before a tap leaves it, and a refusal opens nothing and shows that page', async () => {
    offLocalAddress()
    const keepDraft = vi.fn(() => false)
    const store = mount({}, keepDraft)
    const row = await screen.findByText('Sourdough schedule')
    const entries = window.history.length
    fireEvent.click(row)
    await settle()
    expect(keepDraft).toHaveBeenCalledTimes(1)
    expect(currentCrewWindow()).toBeNull()
    expect(window.history.length).toBe(entries)
    expect(window.location.pathname + window.location.search).toBe('/chat')
    expect(markOnEntry()).toBeUndefined()
    // The draft, and whatever its page raised, are in the local pane.
    expect(store.getState().instances.activeId).toBeNull()
  })

  it('asks before New chat creates, so a refusal creates no chat on the crew', async () => {
    offLocalAddress()
    mocks.instancesCapabilities.mockResolvedValue({ version_match: true })
    mocks.crewPeerPost.mockResolvedValue({ key: 'k-new' })
    const keepDraft = vi.fn(() => false)
    const store = mount({}, keepDraft)
    const newChat = await screen.findByRole('button', { name: 'New chat' })
    await waitFor(() => expect(newChat).toBeEnabled())
    fireEvent.click(newChat)
    await settle()
    expect(keepDraft).toHaveBeenCalledTimes(1)
    expect(mocks.instancesCapabilities).not.toHaveBeenCalled()
    expect(mocks.crewPeerPost).not.toHaveBeenCalled()
    expect(currentCrewWindow()).toBeNull()
    expect(store.getState().instances.activeId).toBeNull()
  })

  it('asks once for New chat: a yes at the press covers the open after the create', async () => {
    offLocalAddress()
    mocks.instancesCapabilities.mockResolvedValue({ version_match: true })
    mocks.crewPeerPost.mockResolvedValue({ key: 'k-new' })
    const discardDraft = vi.fn(() => true)
    mount({}, discardDraft)
    const newChat = await screen.findByRole('button', { name: 'New chat' })
    await waitFor(() => expect(newChat).toBeEnabled())
    fireEvent.click(newChat)
    await waitFor(() => expect(currentCrewWindow()).toEqual({ instanceId: 'cd-1', key: 'k-new' }))
    expect(discardDraft).toHaveBeenCalledTimes(1)
  })

  it('says the crew is offline and offers no New chat while it is not connected', async () => {
    offLocalAddress()
    mocks.listInstances.mockResolvedValue({ instances: [crew('disconnected')], warm_set_cap: 5 })
    // The tab's own reconnect does not get through either.
    mocks.connectInstance.mockRejectedValue(new Error('host unreachable'))
    mount()
    await waitFor(() => expect(screen.getByTestId('remote-crew-chat-status')).toHaveTextContent('Offline'))
    expect(screen.getByRole('button', { name: 'New chat' })).toBeDisabled()
    expect(mocks.instanceChatSlots).not.toHaveBeenCalled()
  })
})

describe("each chat's latest line in a crew's chat list", () => {
  const LINE = 'The proof is rising well, shape it at four.'
  const row = (title: string) => screen.getByText(title).closest('[data-session-row]') as HTMLElement
  const listWith = async (slot: Record<string, unknown>) => {
    offLocalAddress()
    mocks.instanceChatSlots.mockResolvedValue([{ ...SLOTS[0], ...slot }])
    mount()
    await screen.findByText('Sourdough schedule')
    return row('Sourdough schedule')
  }

  it('shows an idle chat\'s latest line in place of "Click to open here"', async () => {
    const r = await listWith({ last_message: LINE })
    expect(r.querySelector('[data-session-preview]')).toHaveTextContent(LINE)
    expect(r).not.toHaveTextContent('Click to open here')
  })

  it('keeps "Click to open here" on a chat with no line', async () => {
    const r = await listWith({})
    expect(r).toHaveTextContent('Click to open here')
    expect(r.querySelector('[data-session-preview]')).toBeNull()
  })

  it('reads "Needs approval" before the line while an approval waits', async () => {
    const r = await listWith({ last_message: LINE, pending_approval: true })
    expect(r).toHaveTextContent(`Needs approval · ${LINE}`)
  })

  it('reads "Needs your answer" alone while a question waits: the line is from before it', async () => {
    const r = await listWith({ last_message: LINE, needs_input: true })
    expect(r).toHaveTextContent('Needs your answer')
    expect(r).not.toHaveTextContent(LINE)
  })

  it('keeps "Working…" on a running chat', async () => {
    const r = await listWith({ last_message: LINE, running: true })
    expect(r).toHaveTextContent('Working…')
    expect(r).not.toHaveTextContent(LINE)
  })

  it.each([
    ['a number', 42],
    ['an object', { text: LINE }],
    ['a list', [LINE]],
  ])('draws no line, and keeps the row, when the line is %s', async (_name, value) => {
    const r = await listWith({ last_message: value })
    expect(r.querySelector('[data-session-preview]')).toBeNull()
    expect(r).toHaveTextContent('Click to open here')
  })
})

describe("Back and Forward over a tap in a crew's chat list", () => {
  it("Back after a tap shows the crew's list again, with the crew window closed", async () => {
    offLocalAddress()
    const store = mount()
    await tapSourdough()
    expect(store.getState().instances.activeId).toBeNull()
    await pressBack()
    await waitFor(() => expect(store.getState().instances.activeId).toBe('cd-1'))
    expect(currentCrewWindow()).toBeNull()
  })

  it('Forward after that Back opens the chat again over the local chat page, and adds no entry', async () => {
    offLocalAddress()
    const store = mount()
    await tapSourdough()
    const entries = window.history.length
    await pressBack()
    await waitFor(() => expect(store.getState().instances.activeId).toBe('cd-1'))
    await pressForward()
    await waitFor(() => expect(currentCrewWindow()).toEqual(SOURDOUGH))
    expect(store.getState().instances.activeId).toBeNull()
    await pressBack()
    await waitFor(() => expect(store.getState().instances.activeId).toBe('cd-1'))
    expect(currentCrewWindow()).toBeNull()
    expect(window.history.length).toBe(entries)
  })

  it("Back from a second tap, made after switching to the crew's tab from the first chat, shows the list", async () => {
    offLocalAddress()
    const store = mount()
    await tapSourdough()
    // A tab switch back to the crew's tab (no history entry), then a second chat from the list.
    act(() => { store.dispatch(setActiveId('cd-1')) })
    fireEvent.click(screen.getByText('Flour order for December'))
    await waitFor(() => expect(currentCrewWindow()).toEqual({ instanceId: 'cd-1', key: 'k-flour' }))
    await pressBack()
    await waitFor(() => expect(store.getState().instances.activeId).toBe('cd-1'))
    expect(currentCrewWindow()).toBeNull()
  })

  it("keeps react-router's own entry state under the mark, so the arrows read the stack as before", async () => {
    offLocalAddress()
    const store = mount()
    const listIdx = routerEntry().idx as number
    await tapSourdough()
    expect(markOnEntry()).toEqual({ crew: 'cd-1', opened: SOURDOUGH })
    expect(window.history.state).toEqual(expect.objectContaining({ idx: listIdx + 1, key: expect.any(String), usr: null }))
    expect(routerEntry()).toEqual({ idx: listIdx + 1, state: null })
    expect(isTrapEntry(routerEntry().state)).toBe(false)
    _resetRouteHistoryPositionForTest()
    recordRouteNavigation('PUSH')
    expect(getRouteHistoryPosition()).toEqual({ canGoBack: true, canGoForward: false })
    await pressBack()
    await waitFor(() => expect(store.getState().instances.activeId).toBe('cd-1'))
    recordRouteNavigation('POP')
    expect(routerEntry().idx).toBe(listIdx)
    expect(getRouteHistoryPosition().canGoForward).toBe(true)
    _resetRouteHistoryPositionForTest()
  })

  // The app mounts the guard first, and it moves behind the address link once
  // a page change gives it a new `navigate`: both orders.
  it.each(['before', 'after'])('a draft started over the chat is still asked about by Back (guard %s the link), and a yes lands on the crew\'s list', async order => {
    offLocalAddress()
    const answer = vi.fn(() => false)
    const guard = <><NavigationBackGuard /><LateDraft answer={answer} /></>
    const store = mount({}, undefined, order === 'before' ? { extra: guard } : { after: guard })
    await tapSourdough()
    const entries = window.history.length
    fireEvent.click(screen.getByRole('button', { name: 'Start a draft' }))
    // The guard's trap: one duplicate entry over the marked one.
    await waitFor(() => expect(window.history.length).toBe(entries + 1))
    await pressBack()
    await waitFor(() => expect(answer).toHaveBeenCalledTimes(1))
    expect(currentCrewWindow()).toEqual(SOURDOUGH)
    expect(store.getState().instances.activeId).toBeNull()
    answer.mockReturnValue(true)
    await pressBack()
    await waitFor(() => expect(store.getState().instances.activeId).toBe('cd-1'))
    expect(answer).toHaveBeenCalledTimes(2)
    expect(currentCrewWindow()).toBeNull()
  })

  it.each(['before', 'after'])('a Back answered no leaves a window the person closed closed (guard %s the link)', async order => {
    offLocalAddress()
    const answer = vi.fn(() => false)
    const guard = <><NavigationBackGuard /><LateDraft answer={answer} /></>
    mount({}, undefined, order === 'before' ? { extra: guard } : { after: guard })
    await tapSourdough()
    act(() => { closeCrewWindow() })
    fireEvent.click(screen.getByRole('button', { name: 'Start a draft' }))
    await waitFor(() => expect(isTrapEntry(routerEntry().state)).toBe(true))
    await pressBack()
    await waitFor(() => expect(answer).toHaveBeenCalledTimes(1))
    await settle()
    expect(currentCrewWindow()).toBeNull()
  })

  it('keeps the words of an edit left open in the crew window when Back closes it, for the message box', async () => {
    offLocalAddress()
    vi.stubGlobal('EventSource', class { addEventListener() {} close() {} })
    onTestFinished(() => { vi.unstubAllGlobals() })
    writeCrewDraft(SOURDOUGH, '')
    mocks.instancesCapabilities.mockResolvedValue({ version_match: true })
    mocks.crewPeerGet.mockImplementation((_id: string, path: string) => Promise.resolve(
      path.endsWith('?limit=200') ? { running: false, messages: [{ role: 'user', content: 'Plan the bake', ts: 't1' }] } : [],
    ))
    const store = mount({}, undefined, { extra: <WindowHost /> })
    await tapSourdough()
    fireEvent.click(await screen.findByRole('button', { name: 'Edit & Resend' }, { timeout: 5000 }))
    fireEvent.change(screen.getByRole('textbox', { name: 'Edit message' }), { target: { value: 'Plan the bake for Saturday' } })
    await pressBack()
    await waitFor(() => expect(store.getState().instances.activeId).toBe('cd-1'))
    expect(screen.queryByTestId('crew-chat-window')).toBeNull()
    expect(readCrewDraft(SOURDOUGH)).toBe('Plan the bake for Saturday')
    await pressForward()
    expect(await screen.findByRole('textbox', { name: 'Message the agent on Studio Mac…' })).toHaveValue('Plan the bake for Saturday')
  })

  it("keeps the mark through the chat page's own replace of the entry, so Back and Forward still read it", async () => {
    offLocalAddress()
    const store = mount({}, undefined, { extra: <Go to="/chat?sid=local-x" replace /> })
    await tapSourdough()
    fireEvent.click(screen.getByRole('button', { name: 'Replace with /chat?sid=local-x' }))
    await waitFor(() => expect(window.location.search).toBe('?sid=local-x'))
    expect(markOnEntry()).toEqual({ crew: 'cd-1', opened: SOURDOUGH })
    await pressBack()
    await waitFor(() => expect(store.getState().instances.activeId).toBe('cd-1'))
    expect(currentCrewWindow()).toBeNull()
    await pressForward()
    await waitFor(() => expect(currentCrewWindow()).toEqual(SOURDOUGH))
  })

  it('drops the mark when a replace takes the entry off the chat page, so Forward there opens no window', async () => {
    offLocalAddress()
    mount({}, undefined, { extra: <Go to="/settings" replace /> })
    await tapSourdough()
    fireEvent.click(screen.getByRole('button', { name: 'Replace with /settings' }))
    await waitFor(() => expect(window.location.pathname).toBe('/settings'))
    await settle()
    expect(markOnEntry()).toBeUndefined()
    await pressBack()
    await waitFor(() => expect(currentCrewWindow()).toBeNull())
    await pressForward()
    await settle()
    expect(currentCrewWindow()).toBeNull()
  })

  it('a reload on the chat with its window open keeps the mark, so Back still shows the list', async () => {
    offLocalAddress()
    mount()
    await tapSourdough()
    cleanup()
    reloadCrewWindowForTest()
    const again = mount({}, undefined, { reload: true })
    await waitFor(() => expect(currentCrewWindow()).toEqual(SOURDOUGH))
    await settle()
    expect(again.getState().instances.activeId).toBeNull()
    await pressBack()
    await waitFor(() => expect(again.getState().instances.activeId).toBe('cd-1'))
    expect(currentCrewWindow()).toBeNull()
  })

  it('a jump of several steps below the chat leaves the tab as it was, and a page opened there is not read as the list', async () => {
    offLocalAddress()
    const store = mount({}, undefined, { extra: <><Go to="/chat?step=1" /><Go to="/settings" /></> })
    // Entry 0 on Local, entry 1 the crew's list, entry 2 the chat.
    act(() => { store.dispatch(setActiveId(null)) })
    fireEvent.click(screen.getByRole('button', { name: 'Go to /chat?step=1' }))
    act(() => { store.dispatch(setActiveId('cd-1')) })
    await tapSourdough()
    await act(async () => { window.history.go(-2) })
    await settle()
    expect(store.getState().instances.activeId).toBeNull()
    expect(currentCrewWindow()).toEqual(SOURDOUGH)
    // A page opened from entry 0 takes entry 1, where the list was.
    fireEvent.click(screen.getByRole('button', { name: 'Go to /settings' }))
    await pressBack()
    await pressForward()
    await settle()
    expect(window.location.pathname).toBe('/settings')
    expect(store.getState().instances.activeId).toBeNull()
    expect(currentCrewWindow()).toEqual(SOURDOUGH)
  })

  it("Back after New chat shows the crew's list again, with the window closed", async () => {
    offLocalAddress()
    mocks.instancesCapabilities.mockResolvedValue({ version_match: true })
    mocks.crewPeerPost.mockResolvedValue({ key: 'k-new' })
    const store = mount()
    const newChat = await screen.findByRole('button', { name: 'New chat' })
    await waitFor(() => expect(newChat).toBeEnabled())
    fireEvent.click(newChat)
    await waitFor(() => expect(currentCrewWindow()).toEqual({ instanceId: 'cd-1', key: 'k-new' }))
    await pressBack()
    await waitFor(() => expect(store.getState().instances.activeId).toBe('cd-1'))
    expect(currentCrewWindow()).toBeNull()
  })

  it('a second tap, made after Back from the first chat, has its own Back and Forward', async () => {
    offLocalAddress()
    const store = mount()
    const flour = { instanceId: 'cd-1', key: 'k-flour' }
    await tapSourdough()
    await pressBack()
    await waitFor(() => expect(store.getState().instances.activeId).toBe('cd-1'))
    fireEvent.click(screen.getByText('Flour order for December'))
    await waitFor(() => expect(currentCrewWindow()).toEqual(flour))
    await pressBack()
    await waitFor(() => expect(store.getState().instances.activeId).toBe('cd-1'))
    expect(currentCrewWindow()).toBeNull()
    await pressForward()
    await waitFor(() => expect(currentCrewWindow()).toEqual(flour))
    expect(store.getState().instances.activeId).toBeNull()
  })

  it('a reload shows the remembered pane, not the mark, and the next Back and Forward still read the mark', async () => {
    offLocalAddress()
    const store = mount()
    await tapSourdough()
    // On the chat's entry the window is closed and the crew's tab brought forward.
    act(() => { closeCrewWindow(); store.dispatch(setActiveId('cd-1')) })
    await waitFor(() => expect(sessionStorage.getItem('mc-active-pane')).toBe('cd-1'))
    cleanup()
    reloadCrewWindowForTest()
    const again = mount({}, undefined, { reload: true })
    await waitFor(() => expect(again.getState().instances.activeId).toBe('cd-1'))
    expect(currentCrewWindow()).toBeNull()
    await pressBack()
    await settle()
    expect(again.getState().instances.activeId).toBe('cd-1')
    expect(currentCrewWindow()).toBeNull()
    await pressForward()
    await waitFor(() => expect(currentCrewWindow()).toEqual(SOURDOUGH))
    expect(again.getState().instances.activeId).toBeNull()
  })

  // A crew still listed but no longer a tab: the switcher's own rule, as the pane restore reads it.
  it.each([
    ['has left the list', [], false],
    ['is listed but no longer a tab', [crew('disconnected')], true],
  ])('Back off a chat whose crew %s closes the window and stays on Local', async (_case, instances, cold) => {
    offLocalAddress()
    const store = mount()
    await tapSourdough()
    store.qc.setQueryData(['instances'], { instances, warm_set_cap: 5 })
    if (cold) act(() => { store.dispatch(removeWarm('cd-1')) })
    await pressBack()
    await waitFor(() => expect(currentCrewWindow()).toBeNull())
    expect(store.getState().instances.activeId).toBeNull()
  })

  it('leaves no mark for an address link opened with Local forward: Back moves no tab, as before', async () => {
    const store = mount({ 'cd-1': { port: 7778, token: 'tok' } }, undefined, { extra: <OpenAddress /> })
    act(() => { store.dispatch(setActiveId(null)) })
    fireEvent.click(screen.getByRole('button', { name: 'Open the address' }))
    await waitFor(() => expect(currentCrewWindow()).toEqual(SOURDOUGH))
    await settle()
    expect(markOnEntry()).toBeUndefined()
    await pressBack()
    await settle()
    expect(store.getState().instances.activeId).toBeNull()
    expect(currentCrewWindow()).toEqual(SOURDOUGH)
  })
})

describe("a crew's tab on a local address", () => {
  it('still loads the pane and lists nothing', async () => {
    mount({ 'cd-1': { port: 7778, token: 'tok' } })
    await waitFor(() => expect(document.querySelector('iframe')).not.toBeNull())
    expect(document.querySelector('iframe')?.getAttribute('src')).toBe('http://localhost:7778/?token=tok')
    expect(screen.queryByTestId('remote-crew-chat-list')).toBeNull()
    expect(mocks.instanceChatSlots).not.toHaveBeenCalled()
  })
})
