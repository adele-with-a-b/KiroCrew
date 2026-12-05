/**
 * A note the gateway's producer stamped `no_banner` (`NotificationPayload.no_banner`)
 * raises no OS notification, and nothing else about it changes: it is in the
 * bell, unread, and counted. A note without the flag, or with it false, is
 * toasted as before.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { renderHook, act } from '@testing-library/react'
import { createElement } from 'react'
import { Provider } from 'react-redux'
import { createTestStore } from './helpers'
import { useNativeNotification } from '../hooks/useNativeNotification'
import { addNotification, isSilencedNote } from '../store/notificationsSlice'
import type { Notification as AppNotification } from '../types'

class FakeNotification {
  static permission = 'granted'
  static requestPermission = vi.fn()
  static instances: Array<{ title: string; body?: string; close: ReturnType<typeof vi.fn> }> = []
  title: string
  body?: string
  close = vi.fn()
  constructor(title: string, options?: { body?: string }) {
    this.title = title
    this.body = options?.body
    FakeNotification.instances.push(this)
  }
}

function mount() {
  const store = createTestStore()
  function wrapper({ children }: { children: React.ReactNode }) {
    return createElement(Provider, { store }, children)
  }
  renderHook(() => useNativeNotification('Kiro Crew', '/avatar.png'), { wrapper })
  return store
}

const note = (ts: string, title: string, over: Partial<AppNotification> = {}): AppNotification =>
  ({ kind: 'needs_you', title, body: 'Q4a Ship it tonight?', ts, channel: 'system.needs_you', priority: 'default', ...over }) as AppNotification

describe('useNativeNotification and a no_banner note', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    FakeNotification.instances = []
    vi.stubGlobal('Notification', FakeNotification)
    // Away from the window, so a note that may toast does.
    Object.defineProperty(document, 'hidden', { configurable: true, get: () => true })
  })

  afterEach(() => {
    vi.unstubAllGlobals()
    delete (document as { hidden?: boolean }).hidden
  })

  it('raises no OS notification for it, and leaves it unread in the bell', () => {
    const store = mount()
    act(() => { store.dispatch(addNotification(note('1.0', 'Release train needs you', { no_banner: true }))) })
    expect(FakeNotification.instances).toHaveLength(0)
    const [held] = store.getState().notifications.items
    expect(held.title).toBe('Release train needs you')
    expect(held.acked).toBeFalsy()
    // The bell's unread rule counts it, as any unflagged note.
    expect(isSilencedNote(held)).toBe(false)
  })

  it('toasts the next note that carries no flag', () => {
    const store = mount()
    act(() => { store.dispatch(addNotification(note('1.0', 'Release train needs you', { no_banner: true }))) })
    act(() => { store.dispatch(addNotification(note('2.0', 'Docs refresh needs you'))) })
    expect(FakeNotification.instances.map(i => i.title)).toEqual(['Docs refresh needs you'])
  })

  it('toasts a note whose flag is false, as before', () => {
    const store = mount()
    act(() => { store.dispatch(addNotification(note('1.0', 'Release train needs you', { no_banner: false }))) })
    expect(FakeNotification.instances.map(i => i.title)).toEqual(['Release train needs you'])
  })

  it('a settled needs-you note raises nothing and closes the banner its raise showed', () => {
    const keyed = { source: 'needs-you', key: 'needs-you:chat-1', tag: 'key:needs-you:needs-you:chat-1' }
    const store = mount()
    act(() => { store.dispatch(addNotification(note('1.0', 'Release train needs you', keyed))) })
    expect(FakeNotification.instances).toHaveLength(1)
    const settled = { ...keyed, quiet: true, no_banner: true, priority: 'passive', needs_you_settled: true }
    act(() => { store.dispatch(addNotification(note('2.0', 'Release train needs you', settled as Partial<AppNotification>))) })
    expect(FakeNotification.instances).toHaveLength(1)
    expect(FakeNotification.instances[0].close).toHaveBeenCalledTimes(1)
  })

  it('a no_banner note that is not settled closes nothing', () => {
    const keyed = { source: 'needs-you', key: 'needs-you:chat-1', tag: 'key:needs-you:needs-you:chat-1' }
    const store = mount()
    act(() => { store.dispatch(addNotification(note('1.0', 'Release train needs you', keyed))) })
    // An update in place: quiet, no banner, still waiting.
    act(() => { store.dispatch(addNotification(note('2.0', 'Release train needs you', { ...keyed, quiet: true, no_banner: true }))) })
    expect(FakeNotification.instances[0].close).not.toHaveBeenCalled()
  })
})
