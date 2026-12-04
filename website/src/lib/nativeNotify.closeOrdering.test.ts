/**
 * The order a banner close keeps against the service-worker shows this page
 * asked for (`closeNativeNotifications` and `swShows` in ./nativeNotify).
 *
 * A close waits for the show asked before it. It closes nothing once a newer
 * show for the same tag was asked, because that banner is a newer note's. It
 * closes the constructor banner a show fell back to while the close waited.
 * The service worker and the page `Notification` constructor are stand-ins;
 * the module is the real one.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'

vi.mock('./embedded', () => ({ isEmbeddedPane: vi.fn(() => false) }))
vi.mock('./electron', () => ({ isElectron: false }))
import { closeNativeNotifications, postNativeNotification } from './nativeNotify'

type Banner = { tag: string; close: ReturnType<typeof vi.fn> }

class FakeNotification {
  static permission = 'granted'
  static requestPermission = vi.fn()
  static instances: FakeNotification[] = []
  tag?: string
  onclick: (() => void) | null = null
  close = vi.fn()
  constructor(_title: string, options?: NotificationOptions) {
    this.tag = options?.tag
    FakeNotification.instances.push(this)
  }
}

/** A registration that is ready once `ready` settles. A show replaces the
 *  banner of its tag, as a tag does on screen; every banner it ever showed is
 *  returned, so a close of a replaced one is seen too. */
function worker(ready: Promise<unknown>): Banner[] {
  const everShown: Banner[] = []
  let onScreen: Banner[] = []
  const reg = {
    showNotification: vi.fn(async (_title: string, options?: NotificationOptions) => {
      const banner = { tag: options?.tag ?? '', close: vi.fn() }
      everShown.push(banner)
      onScreen = [...onScreen.filter((b) => b.tag !== banner.tag), banner]
    }),
    getNotifications: vi.fn(async (filter?: { tag?: string }) =>
      onScreen.filter((b) => !filter?.tag || b.tag === filter.tag)),
  }
  Object.defineProperty(navigator, 'serviceWorker', {
    configurable: true,
    value: { ready: ready.then(() => reg), getRegistration: vi.fn(async () => reg) },
  })
  return everShown
}

/** Every promise step queued so far has run. */
const settled = () => new Promise((resolve) => setTimeout(resolve, 0))

beforeEach(() => {
  FakeNotification.instances = []
  vi.stubGlobal('Notification', FakeNotification)
})

afterEach(() => {
  vi.useRealTimers()
  vi.unstubAllGlobals()
  delete (navigator as unknown as { serviceWorker?: unknown }).serviceWorker
})

describe('closeNativeNotifications and the shows asked around it', () => {
  it('closes nothing when a second show for the tag is asked after it and the first show lands later', async () => {
    let release!: () => void
    const everShown = worker(new Promise<void>((resolve) => { release = resolve }))
    const tag = 'key:needs-you:needs-you:order-1'
    postNativeNotification('First ask', { body: 'a', tag, silent: true })
    closeNativeNotifications([tag])
    postNativeNotification('Second ask', { body: 'b', tag, silent: true })
    release()
    await settled()
    // Both shows landed. The close was for the first note, whose banner the
    // second replaced; the second note's banner stays.
    expect(everShown).toHaveLength(2)
    for (const banner of everShown) expect(banner.close).not.toHaveBeenCalled()
    // The control: a close asked after the second show closes its banner.
    closeNativeNotifications([tag])
    await settled()
    expect(everShown[1].close).toHaveBeenCalledTimes(1)
  })

  it('closes the constructor banner a show fell back to when the ready wait timed out', async () => {
    vi.useFakeTimers()
    worker(new Promise(() => {}))
    const tag = 'key:needs-you:needs-you:order-2'
    postNativeNotification('Ask', { body: 'a', tag, silent: true })
    closeNativeNotifications([tag])
    expect(FakeNotification.instances).toHaveLength(0)
    // Past the 2 s ready timeout: the show falls back to the constructor.
    await vi.advanceTimersByTimeAsync(2_500)
    vi.useRealTimers()
    await settled()
    const fallback = FakeNotification.instances.filter((n) => n.tag === tag)
    expect(fallback).toHaveLength(1)
    expect(fallback[0].close).toHaveBeenCalledTimes(1)
  })
})
