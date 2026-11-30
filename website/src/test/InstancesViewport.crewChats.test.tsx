/**
 * A crew's tab on a dashboard address that cannot embed its pane (the phone, a
 * tunnel or proxy origin) lists the crew's open chats, and each one opens in the
 * crew window through the dashboard address. On a local address the pane loads
 * as before. Spec: docs/system-specs/modules/instances.md, "Non-loopback
 * dashboard origin".
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { Provider } from 'react-redux'
import { BrowserRouter } from 'react-router-dom'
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
import { NavigationLeaveGuardProvider, usePublishNavigationStake, useRegisterNavigationLeaveGuard } from '../components/NavigationLeaveGuard'
import { useCrewAddressLink } from '../lib/crewDeepLink'
import { isEmbeddableLoopbackOrigin } from '../lib/tunnelOrigin'
import { closeCrewWindow, currentCrewWindow } from '../pages/chat/crew-window/crewWindowStore'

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

/** Mounted under the app's leave-guard provider, as `main.tsx` does; `draftGuard`
 *  puts a page with an unsaved draft under the tab. */
function mount(warm: Record<string, { port: number; token: string }> = {}, draftGuard?: () => boolean) {
  window.history.replaceState(null, '', '/chat')
  const store = createConnectedTestStore({
    instances: { warm, activeId: 'cd-1', mru: ['cd-1'], unread: {}, ready: {}, host: null },
  })
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
  render(
    <QueryClientProvider client={qc}><Provider store={store}><ThemeProvider><BrowserRouter><NavigationLeaveGuardProvider>
      {draftGuard && <DraftPage guard={draftGuard} />}
      <Shell />
    </NavigationLeaveGuardProvider></BrowserRouter></ThemeProvider></Provider></QueryClientProvider>,
  )
  return store
}

/** Let an open that was (wrongly) started reach the crew window before it is checked. */
const settle = () => act(async () => { await new Promise(resolve => setTimeout(resolve, 0)) })

const offLocalAddress = () => vi.mocked(isEmbeddableLoopbackOrigin).mockReturnValue(false)

beforeEach(() => {
  vi.clearAllMocks()
  // A test below makes the create fail; no later test inherits that.
  mocks.crewPeerPost.mockReset()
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
  closeCrewWindow()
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

describe("a crew's tab on a local address", () => {
  it('still loads the pane and lists nothing', async () => {
    mount({ 'cd-1': { port: 7778, token: 'tok' } })
    await waitFor(() => expect(document.querySelector('iframe')).not.toBeNull())
    expect(document.querySelector('iframe')?.getAttribute('src')).toBe('http://localhost:7778/?token=tok')
    expect(screen.queryByTestId('remote-crew-chat-list')).toBeNull()
    expect(mocks.instanceChatSlots).not.toHaveBeenCalled()
  })
})
