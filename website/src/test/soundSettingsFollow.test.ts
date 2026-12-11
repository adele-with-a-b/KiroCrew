import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { readFileSync } from 'node:fs'
import path from 'node:path'
import {
  loadSoundSettings, saveSoundSettings, soundMayPlay, type SoundSettings,
} from '../hooks/useNotificationSound'
import { MC_SOUND_SETTINGS_CHANGED_EVENT } from '../hooks/notificationEvent'
import {
  SW_SOUND_CACHE, SW_SOUND_URL, SYNC_INTERVAL_MS,
  __resetSoundSettingsSyncForTests, startSoundSettingsSync, syncSoundSettingsNow,
} from '../lib/soundSettingsSync'
import {
  __resetUiPrefsSyncForTests, adoptHostUiPrefsOnNextLoad, hydrateUiPrefs,
} from '../lib/uiPrefs'

// The sound settings follow the person: a choice saved in one browser becomes
// the choice in the others they use, the newest choice of each part wins, and
// a browser that cannot reach the host keeps what it holds. Each "browser"
// below is its own localStorage; the host is one /api/ui-prefs document.

const KEY = 'mc-notification-sound'
const T0 = new Date(2026, 11, 10, 9, 0).getTime()
const MIN = 60_000

let host: Record<string, string> = {}
let reachable: 'yes' | 'no' | 'refuses' | 'hangs' = 'yes'
const browsers = new Map<string, Record<string, string>>()
let current = ''

function stubHost() {
  const spy = vi.fn((url: string, init?: RequestInit) => {
    if (url !== '/api/ui-prefs') return Promise.reject(new Error(`unexpected ${url}`))
    if (reachable === 'no') return Promise.reject(new TypeError('offline'))
    if (reachable === 'hangs') {
      return new Promise((_resolve, reject) => {
        init?.signal?.addEventListener('abort', () => reject(new DOMException('aborted', 'AbortError')))
      })
    }
    if (reachable === 'refuses') return Promise.resolve({ ok: false, status: 503, json: async () => ({}) })
    if (init?.method === 'PUT') {
      const patch = JSON.parse(init.body as string).prefs as Record<string, string | null>
      for (const [k, v] of Object.entries(patch)) {
        if (v === null) delete host[k]
        else host[k] = v
      }
    }
    return Promise.resolve({ ok: true, status: 200, json: async () => ({ prefs: { ...host } }) })
  })
  vi.stubGlobal('fetch', spy as unknown as typeof fetch)
  return spy
}

/** Close the current browser and open `name`, with its own storage. */
function openBrowser(name: string) {
  if (current) {
    const saved: Record<string, string> = {}
    for (let i = 0; i < localStorage.length; i++) {
      const k = localStorage.key(i)!
      saved[k] = localStorage.getItem(k)!
    }
    browsers.set(current, saved)
  }
  __resetSoundSettingsSyncForTests()
  __resetUiPrefsSyncForTests()
  localStorage.clear()
  for (const [k, v] of Object.entries(browsers.get(name) ?? {})) localStorage.setItem(k, v)
  current = name
}

function save(at: number, mutate: (s: SoundSettings) => SoundSettings) {
  vi.setSystemTime(at)
  expect(saveSoundSettings(mutate(loadSoundSettings()))).toBe(true)
}

async function pass(at: number) {
  vi.setSystemTime(at)
  await syncSoundSettingsNow()
}

const hostValue = () => JSON.parse(host[KEY]) as Record<string, unknown>

beforeEach(() => {
  vi.useFakeTimers({ now: T0 })
  host = {}
  reachable = 'yes'
  browsers.clear()
  current = ''
  localStorage.clear()
  stubHost()
})

afterEach(() => {
  __resetSoundSettingsSyncForTests()
  __resetUiPrefsSyncForTests()
  vi.useRealTimers()
  vi.unstubAllGlobals()
  localStorage.clear()
})

describe('a sound choice saved in one browser reaches the others', () => {
  it('turns the switch off in a browser that held it on, at its next pass', async () => {
    openBrowser('laptop')
    save(T0, s => ({ ...s, enabled: true, volume: 0.5 }))
    await pass(T0)
    openBrowser('desktop')
    await pass(T0 + MIN) // a profile holding nothing takes the host's value
    expect(loadSoundSettings().volume).toBe(0.5)
    save(T0 + 2 * MIN, s => ({ ...s, enabled: false }))
    await pass(T0 + 2 * MIN)

    openBrowser('laptop')
    expect(loadSoundSettings().enabled).toBe(true)
    await pass(T0 + 3 * MIN)
    expect(loadSoundSettings().enabled).toBe(false)
    expect(soundMayPlay(loadSoundSettings(), T0 + 3 * MIN)).toBe(false)
  })

  it('reaches an open page within the stated interval, with no action there', async () => {
    openBrowser('laptop')
    save(T0, s => ({ ...s, enabled: true }))
    await pass(T0)
    const fromHost = vi.fn()
    const listener = (e: Event) => fromHost((e as CustomEvent).detail)
    window.addEventListener(MC_SOUND_SETTINGS_CHANGED_EVENT, listener)
    startSoundSettingsSync()
    await syncSoundSettingsNow() // the pass the start ran, and one more

    // Another browser turns the switch off and sends it to the host.
    host[KEY] = JSON.stringify({ ...JSON.parse(host[KEY]), enabled: false, changedAt: { enabled: T0 + MIN } })
    vi.setSystemTime(T0 + 2 * MIN)
    await vi.advanceTimersByTimeAsync(SYNC_INTERVAL_MS - 1)
    expect(loadSoundSettings().enabled).toBe(true)
    await vi.advanceTimersByTimeAsync(1)
    await vi.waitFor(() => expect(loadSoundSettings().enabled).toBe(false))
    expect(fromHost).toHaveBeenCalledWith({ fromHost: true })
    window.removeEventListener(MC_SOUND_SETTINGS_CHANGED_EVENT, listener)
  })

  it('takes it at once when the page gets focus again', async () => {
    openBrowser('laptop')
    save(T0, s => ({ ...s, enabled: true }))
    await pass(T0)
    startSoundSettingsSync()
    await syncSoundSettingsNow()
    host[KEY] = JSON.stringify({ ...JSON.parse(host[KEY]), enabled: false, changedAt: { enabled: T0 + MIN } })
    window.dispatchEvent(new Event('focus'))
    await vi.waitFor(() => expect(loadSoundSettings().enabled).toBe(false))
  })

  it('sends a save to the host shortly after it lands', async () => {
    openBrowser('laptop')
    startSoundSettingsSync()
    await syncSoundSettingsNow()
    save(T0 + MIN, s => ({ ...s, enabled: false }))
    expect(host[KEY]).toBeUndefined()
    await vi.advanceTimersByTimeAsync(1000)
    await vi.waitFor(() => expect(hostValue().enabled).toBe(false))
  })
})

describe('the newest choice wins in every browser', () => {
  it('keeps a choice made while the host could not be reached, and sends it later', async () => {
    openBrowser('laptop')
    save(T0, s => ({ ...s, enabled: true }))
    await pass(T0)
    openBrowser('desktop')
    await pass(T0)

    // The laptop goes offline and turns the switch off.
    openBrowser('laptop')
    reachable = 'no'
    save(T0 + 2 * MIN, s => ({ ...s, enabled: false }))
    await pass(T0 + 2 * MIN)
    expect(loadSoundSettings().enabled).toBe(false)

    // Meanwhile the desktop changes the volume, before the laptop's choice.
    openBrowser('desktop')
    reachable = 'yes'
    save(T0 + MIN, s => ({ ...s, volume: 0.8 }))
    await pass(T0 + MIN)
    expect(hostValue().enabled).toBe(true)

    // Back online, the laptop keeps its newer switch and takes the newer volume.
    openBrowser('laptop')
    await pass(T0 + 3 * MIN)
    expect(loadSoundSettings()).toMatchObject({ enabled: false, volume: 0.8 })
    expect(hostValue()).toMatchObject({ enabled: false, volume: 0.8 })

    openBrowser('desktop')
    await pass(T0 + 4 * MIN)
    expect(loadSoundSettings()).toMatchObject({ enabled: false, volume: 0.8 })
  })

  it('does not bring back an older switch with a newer change to another part', async () => {
    openBrowser('laptop')
    save(T0, s => ({ ...s, enabled: true }))
    await pass(T0)
    openBrowser('desktop')
    await pass(T0)
    save(T0 + MIN, s => ({ ...s, enabled: false }))
    await pass(T0 + MIN)

    // The laptop, offline, never saw that, and changes the volume later.
    openBrowser('laptop')
    reachable = 'no'
    save(T0 + 2 * MIN, s => ({ ...s, volume: 0.9 }))
    reachable = 'yes'
    await pass(T0 + 3 * MIN)
    expect(loadSoundSettings()).toMatchObject({ enabled: false, volume: 0.9 })
    expect(hostValue()).toMatchObject({ enabled: false, volume: 0.9 })
  })

  it('lets a choice made after seeing another one win, even on a clock that runs behind', async () => {
    openBrowser('laptop')
    save(T0 + 60 * MIN, s => ({ ...s, enabled: false }))
    await pass(T0 + 60 * MIN)
    // The desktop's clock is an hour behind the laptop's.
    openBrowser('desktop')
    await pass(T0)
    expect(loadSoundSettings().enabled).toBe(false)
    save(T0 + MIN, s => ({ ...s, enabled: true }))
    await pass(T0 + MIN)

    openBrowser('laptop')
    await pass(T0 + 61 * MIN)
    expect(loadSoundSettings().enabled).toBe(true)
  })

  it('stamps only the parts a save changed', () => {
    openBrowser('laptop')
    save(T0, s => ({ ...s, volume: 0.4 }))
    save(T0 + MIN, s => ({ ...s, enabled: false }))
    const stored = JSON.parse(localStorage.getItem(KEY)!) as { changedAt: Record<string, number> }
    expect(stored.changedAt).toEqual({ enabled: T0 + MIN, volume: T0, mutedUntil: 0, schedule: 0, sounds: 0 })
  })

  it('leaves which sound plays to each browser, and backs up the newest', async () => {
    openBrowser('laptop')
    save(T0, s => ({ ...s, perCategory: { all: 'ding' } }))
    await pass(T0)
    openBrowser('desktop')
    save(T0 + MIN, s => ({ ...s, perCategory: { all: 'pop' } }))
    await pass(T0 + MIN)
    expect(loadSoundSettings().perCategory.all).toBe('pop')
    expect((hostValue().perCategory as Record<string, string>).all).toBe('pop')

    openBrowser('laptop')
    await pass(T0 + 2 * MIN)
    expect(loadSoundSettings().perCategory.all).toBe('ding')
  })

  it('makes a settings import that restored the host copy the newest choice', async () => {
    openBrowser('laptop')
    save(T0 + 10 * MIN, s => ({ ...s, enabled: true, volume: 0.3 }))
    await pass(T0 + 10 * MIN)
    openBrowser('desktop')
    await pass(T0 + 10 * MIN)

    // The import replaces the host copy with an archive's older value.
    host[KEY] = JSON.stringify({ enabled: false, volume: 0.7, perCategory: { all: 'blip' }, changedAt: { enabled: T0 } })
    expect(await adoptHostUiPrefsOnNextLoad()).toBe(true)
    // The reload: the first restore runs, then the sound sync.
    __resetUiPrefsSyncForTests()
    __resetSoundSettingsSyncForTests()
    vi.setSystemTime(T0 + 20 * MIN)
    await hydrateUiPrefs()
    await pass(T0 + 20 * MIN)
    expect(loadSoundSettings()).toMatchObject({ enabled: false, volume: 0.7, perCategory: { all: 'blip' } })

    openBrowser('laptop')
    await pass(T0 + 21 * MIN)
    expect(loadSoundSettings()).toMatchObject({ enabled: false, volume: 0.7 })
  })
})

describe('with the host unreachable a browser keeps the value it holds', () => {
  for (const mode of ['no', 'refuses', 'hangs'] as const) {
    it(`keeps it when the host ${mode === 'no' ? 'cannot be reached' : mode === 'refuses' ? 'refuses' : 'never answers'}`, async () => {
      openBrowser('laptop')
      save(T0, s => ({ ...s, enabled: false, volume: 0.2 }))
      const held = localStorage.getItem(KEY)
      host[KEY] = JSON.stringify({ enabled: true, volume: 0.35, perCategory: { all: 'chime' } })
      reachable = mode
      const done = pass(T0 + MIN)
      await vi.advanceTimersByTimeAsync(5000)
      await done
      expect(localStorage.getItem(KEY)).toBe(held)
      expect(loadSoundSettings()).toMatchObject({ enabled: false, volume: 0.2 })
    })
  }
})

describe('the page leaves its copy where the service worker reads it', () => {
  it('makes a pushed banner silent after the switch is turned off here', async () => {
    const stores = new Map<string, Map<string, string>>()
    const caches = {
      open: async (name: string) => {
        if (!stores.has(name)) stores.set(name, new Map())
        const store = stores.get(name)!
        return {
          addAll: async () => {},
          match: async (url: string) => (store.has(url) ? { text: async () => store.get(url)! } : undefined),
          put: async (url: string, resp: Response) => { store.set(url, await resp.text()) },
          delete: async (url: string) => store.delete(url),
        }
      },
      keys: async () => [...stores.keys()],
      delete: async (name: string) => stores.delete(name),
    }
    vi.stubGlobal('caches', caches)
    openBrowser('laptop')
    startSoundSettingsSync()
    save(T0, s => ({ ...s, enabled: false }))
    await vi.waitFor(() => expect(stores.get(SW_SOUND_CACHE)?.get(SW_SOUND_URL)).toBe(localStorage.getItem(KEY)))

    reachable = 'no'
    const listeners: Record<string, (e: unknown) => void> = {}
    const showNotification = vi.fn((_t: string, _o: Record<string, unknown>) => Promise.resolve())
    const fakeSelf = {
      addEventListener: (kind: string, fn: (e: unknown) => void) => { listeners[kind] = fn },
      location: { origin: 'https://dash.example' },
      skipWaiting: () => {},
      clients: { claim: () => {}, matchAll: async () => [] },
      registration: { showNotification },
    }
    const swPath = path.resolve(__dirname, '..', '..', 'public', 'sw.js')
    new Function('self', 'caches', 'fetch', readFileSync(swPath, 'utf8'))(fakeSelf, caches, fetch)
    let pending: Promise<unknown> = Promise.resolve()
    listeners.push({
      data: { json: () => ({ web_push: 8030, notification: { title: 'Build finished', body: 'b', tag: 't' } }) },
      waitUntil: (p: Promise<unknown>) => { pending = p },
    })
    await pending
    expect(showNotification.mock.calls[0][1].silent).toBe(true)
  })
})
