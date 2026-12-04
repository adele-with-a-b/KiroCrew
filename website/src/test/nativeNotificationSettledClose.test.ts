/**
 * An answered ask closes its chat's OS banner, and a click on a needs-you
 * banner the page raised opens the chat at the question.
 *
 * The gateway settles a chat's needs-you note with a quiet, passive replacement
 * under the same source and key (`dashboard/needs_you_notes.py`), so it carries
 * the very tag the banner was shown with. These tests run the REAL hook against
 * a real store and stand in only for the platform: the service worker
 * registration a browser tab shows through, and the page `Notification`
 * constructor the desktop app shows through.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { renderHook, act, waitFor } from '@testing-library/react'
import { createElement } from 'react'
import { Provider } from 'react-redux'
import { createTestStore } from './helpers'
import { useNativeNotification } from '../hooks/useNativeNotification'
import { addNotification } from '../store/notificationsSlice'
import { onLinkPreviewNav, type LinkPreviewNav } from '../linkPreview/linkPreviewNav'
import { landOnAskLink } from '../pages/chat-sidebar/needsYouLanding'
import type { Notification as AppNotification } from '../types'

const shell = vi.hoisted(() => ({ isElectron: false }))
vi.mock('../lib/electron', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../lib/electron')>()),
  get isElectron() { return shell.isElectron },
}))

class FakeNotification {
  static permission = 'granted'
  static requestPermission = vi.fn()
  static instances: FakeNotification[] = []
  title: string
  tag?: string
  onclick: ((ev: Event) => unknown) | null = null
  close = vi.fn()
  constructor(title: string, options?: NotificationOptions) {
    this.title = title
    this.tag = options?.tag
    FakeNotification.instances.push(this)
  }
}

/** A banner the service worker registration lists. */
type Shown = { tag: string; close: ReturnType<typeof vi.fn> }
type NavLike = { serviceWorker?: unknown }

/** A browser tab's registration: what it shows it lists, until closed. */
function registration(shown: Shown[]) {
  const reg = {
    showNotification: vi.fn(async (_title: string, options?: NotificationOptions) => {
      shown.push({ tag: options?.tag ?? '', close: vi.fn() })
    }),
    getNotifications: vi.fn(async (filter?: { tag?: string }) =>
      shown.filter((s) => !filter?.tag || s.tag === filter.tag)),
  }
  ;(navigator as unknown as NavLike).serviceWorker = {
    ready: Promise.resolve(reg),
    getRegistration: vi.fn(async () => reg),
  }
  return reg
}

function mount(openLink?: (url: string) => void) {
  const store = createTestStore()
  function wrapper({ children }: { children: React.ReactNode }) {
    return createElement(Provider, { store }, children)
  }
  renderHook(() => useNativeNotification('Kiro Crew', '/avatar.png', openLink), { wrapper })
  return store
}

const LINK = '/chat?sid=chat-1&msg=2027-01-15T07%3A56%3A00.000Z&mid=m-ask'
const tagOf = (slot: string) => `key:needs-you:needs-you:${slot}`

/** A chat's raise, as the gateway delivers it. */
const raise = (slot = 'chat-1', over: Record<string, unknown> = {}): AppNotification => ({
  kind: 'needs_you',
  title: 'Release plan needs you',
  body: 'Q1a Ship tonight?',
  ts: `${slot}:1`,
  channel: 'system.needs_you',
  priority: 'default',
  source: 'needs-you',
  key: `needs-you:${slot}`,
  group_key: slot,
  slot,
  tag: tagOf(slot),
  url: slot === 'chat-1' ? LINK : `/chat?sid=${slot}`,
  ...over,
}) as AppNotification

/** Its settled replacement: same source, key and tag; quiet, passive. */
const settle = (slot = 'chat-1', over: Record<string, unknown> = {}): AppNotification => raise(slot, {
  ts: `${slot}:2`,
  body: 'Answered · note settled on its own',
  priority: 'passive',
  quiet: true,
  no_banner: true,
  needs_you_quiet: true,
  needs_you_settled: true,
  ...over,
})

beforeEach(() => {
  vi.clearAllMocks()
  shell.isElectron = false
  FakeNotification.instances = []
  vi.stubGlobal('Notification', FakeNotification)
  // Away from the window, so a raise shows its banner.
  Object.defineProperty(document, 'hidden', { configurable: true, get: () => true })
})

afterEach(() => {
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
  delete (document as { hidden?: boolean }).hidden
  delete (navigator as unknown as NavLike).serviceWorker
  delete (window as { kirocrew?: unknown }).kirocrew
})

describe('an answered ask in a browser tab', () => {
  it('closes the banner its chat raised', async () => {
    const shown: Shown[] = []
    registration(shown)
    const store = mount()
    act(() => { store.dispatch(addNotification(raise())) })
    await waitFor(() => expect(shown.map((s) => s.tag)).toEqual([tagOf('chat-1')]))
    act(() => { store.dispatch(addNotification(settle())) })
    await waitFor(() => expect(shown[0].close).toHaveBeenCalledTimes(1))
  })

  it('closes, when the page opens, the banner a push left before the answer', async () => {
    // The device was asleep when the chat was answered: the worker's push
    // banner is still listed, and the page loads the settled note.
    const left = { tag: tagOf('chat-1'), close: vi.fn() }
    const other = { tag: tagOf('chat-2'), close: vi.fn() }
    registration([left, other])
    const store = createTestStore()
    store.dispatch(addNotification(settle()))
    store.dispatch(addNotification(raise('chat-2', { acked: true })))
    function wrapper({ children }: { children: React.ReactNode }) {
      return createElement(Provider, { store }, children)
    }
    renderHook(() => useNativeNotification('Kiro Crew', '/avatar.png'), { wrapper })
    await waitFor(() => expect(left.close).toHaveBeenCalledTimes(1))
    expect(other.close).not.toHaveBeenCalled()
  })

  it('closes nothing for a note of another source that carries the same fields', async () => {
    const lookalike = { tag: 'key:system:needs-you:chat-9', close: vi.fn() }
    const answered = { tag: tagOf('chat-2'), close: vi.fn() }
    registration([lookalike, answered])
    const store = mount()
    act(() => { store.dispatch(addNotification(settle('chat-9', { source: 'system', tag: lookalike.tag }))) })
    act(() => { store.dispatch(addNotification(settle('chat-2'))) })
    // The second close went through the same path after the first could have.
    await waitFor(() => expect(answered.close).toHaveBeenCalledTimes(1))
    expect(lookalike.close).not.toHaveBeenCalled()
  })

  it('leaves the banner of a chat that asks again after its answer', async () => {
    const shown: Shown[] = []
    registration(shown)
    const store = mount()
    act(() => { store.dispatch(addNotification(raise())) })
    await waitFor(() => expect(shown).toHaveLength(1))
    act(() => { store.dispatch(addNotification(settle())) })
    await waitFor(() => expect(shown[0].close).toHaveBeenCalledTimes(1))
    act(() => { store.dispatch(addNotification(raise('chat-1', { ts: 'chat-1:3', body: 'Q2a Tag the build?' }))) })
    await waitFor(() => expect(shown).toHaveLength(2))
    act(() => { store.dispatch(addNotification(raise('chat-2'))) })
    act(() => { store.dispatch(addNotification(settle('chat-2'))) })
    await waitFor(() => expect(shown[2].close).toHaveBeenCalledTimes(1))
    expect(shown[1].close).not.toHaveBeenCalled()
  })
})

describe('an answered ask in the desktop app', () => {
  it('closes the banner it raised, which no registration lists', async () => {
    shell.isElectron = true
    const reg = registration([])
    const store = mount()
    act(() => { store.dispatch(addNotification(raise())) })
    expect(reg.showNotification).not.toHaveBeenCalled()
    expect(FakeNotification.instances.map((n) => n.tag)).toEqual([tagOf('chat-1')])
    act(() => { store.dispatch(addNotification(settle())) })
    await waitFor(() => expect(FakeNotification.instances[0].close).toHaveBeenCalledTimes(1))
  })

  it('closes only the newest banner kept for a tag, and none of another chat', async () => {
    shell.isElectron = true
    const store = mount()
    act(() => { store.dispatch(addNotification(raise('chat-1'))) })
    act(() => { store.dispatch(addNotification(raise('chat-2'))) })
    act(() => { store.dispatch(addNotification(raise('chat-1', { ts: 'chat-1:1b', body: 'Q1a Ship tonight or wait?' }))) })
    const [first, second, newest] = FakeNotification.instances
    act(() => { store.dispatch(addNotification(settle('chat-1'))) })
    await waitFor(() => expect(newest.close).toHaveBeenCalledTimes(1))
    expect(second.close).not.toHaveBeenCalled()
    // The OS replaced the first banner with the newest one under the same tag.
    expect(first.close).not.toHaveBeenCalled()
  })

  it('brings the window forward and opens the chat at the question on a click', () => {
    shell.isElectron = true
    const showWindow = vi.fn()
    ;(window as { kirocrew?: unknown }).kirocrew = { isElectron: true, showWindow }
    const openLink = vi.fn()
    const store = mount(openLink)
    act(() => { store.dispatch(addNotification(raise())) })
    const [shown] = FakeNotification.instances
    expect(shown.onclick).toBeTypeOf('function')
    shown.onclick?.(new Event('click'))
    expect(showWindow).toHaveBeenCalledTimes(1)
    expect(openLink).toHaveBeenCalledWith(LINK)
  })

  it('focuses the window on a shell older than the show call, and still opens the chat', () => {
    shell.isElectron = true
    ;(window as { kirocrew?: unknown }).kirocrew = { isElectron: true }
    const focus = vi.spyOn(window, 'focus').mockImplementation(() => {})
    const openLink = vi.fn()
    const store = mount(openLink)
    act(() => { store.dispatch(addNotification(raise())) })
    FakeNotification.instances[0].onclick?.(new Event('click'))
    expect(focus).toHaveBeenCalledTimes(1)
    expect(openLink).toHaveBeenCalledWith(LINK)
  })

  it('leaves the click of another channel\'s banner as it was', () => {
    shell.isElectron = true
    const showWindow = vi.fn()
    ;(window as { kirocrew?: unknown }).kirocrew = { isElectron: true, showWindow }
    const openLink = vi.fn()
    const store = mount(openLink)
    act(() => {
      store.dispatch(addNotification({
        kind: 'agent', title: 'Build finished', body: 'b', ts: '9', channel: 'system.agent',
        priority: 'default', source: 'system', tag: 'ts:9', url: '/chat?sid=b',
      } as AppNotification))
    })
    const [shown] = FakeNotification.instances
    expect(shown.onclick).toBeNull()
    expect(showWindow).not.toHaveBeenCalled()
    expect(openLink).not.toHaveBeenCalled()
  })
})

describe('landOnAskLink', () => {
  it('opens the link, then offers the chat a jump to the ask\'s row', () => {
    const asked: LinkPreviewNav[] = []
    const off = onLinkPreviewNav((req) => { asked.push(req); return asked.length >= 2 })
    const open = vi.fn()
    const frames: Array<() => void> = []
    landOnAskLink(LINK, open, (fn) => { frames.push(fn) })
    expect(open).toHaveBeenCalledWith(LINK)
    // Not on screen yet on the first frame; taken on the second.
    frames.shift()?.()
    frames.shift()?.()
    expect(frames).toHaveLength(0)
    off()
    expect(asked).toHaveLength(2)
    expect(asked[1]).toMatchObject({
      kind: 'jump',
      slot: 'chat-1',
      target: { id: 'm-ask', ts: '2027-01-15T07:56:00.000Z' },
    })
  })

  it('opens a link that names no row and offers no jump', () => {
    const asked: LinkPreviewNav[] = []
    const off = onLinkPreviewNav((req) => { asked.push(req); return true })
    const open = vi.fn()
    const frames: Array<() => void> = []
    landOnAskLink('/chat?sid=chat-1', open, (fn) => { frames.push(fn) })
    off()
    expect(open).toHaveBeenCalledWith('/chat?sid=chat-1')
    expect(frames).toHaveLength(0)
    expect(asked).toHaveLength(0)
  })
})
