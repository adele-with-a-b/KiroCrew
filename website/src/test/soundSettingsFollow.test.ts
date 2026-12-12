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
  __resetUiPrefsSyncForTests, adoptHostUiPrefsOnNextLoad, hydrateUiPrefs, pauseUiPrefsSync, resumeUiPrefsSync,
} from '../lib/uiPrefs'
import { __resetGatewayConnectedForTests, setGatewayConnected } from '../utils/errorReport'

// The sound settings follow the person: a choice saved in one browser becomes
// the choice in the others they use, the newest choice of each part wins, and
// a browser that cannot reach the host keeps what it holds. Each "browser"
// below is its own localStorage; the host is one /api/ui-prefs document.

const KEY = 'mc-notification-sound'
const T0 = new Date(2026, 11, 10, 9, 0).getTime()
const MIN = 60_000

let host: Record<string, string> = {}
let reachable: 'yes' | 'no' | 'refuses' | 'hangs' | 'signed-out' | 'not-owner' | 'upload-hangs' = 'yes'
let fetchSpy: ReturnType<typeof stubHost>
let atKeyBound = false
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
    // A refusal whose body still carries a document: a page that read it
    // anyway would take the host's newer value.
    if (reachable === 'refuses') return Promise.resolve({ ok: false, status: 503, json: async () => ({ prefs: { ...host } }) })
    if (reachable === 'signed-out') return Promise.resolve({ ok: false, status: 401, json: async () => ({}) })
    if (reachable === 'not-owner') return Promise.resolve({ ok: false, status: 403, json: async () => ({}) })
    if (reachable === 'upload-hangs' && init?.method === 'PUT') {
      return new Promise((_resolve, reject) => {
        init.signal?.addEventListener('abort', () => reject(new DOMException('aborted', 'AbortError')))
      })
    }
    if (init?.method === 'PUT' && atKeyBound) {
      // A backup holding as many keys as it may refuses a patch that adds one.
      const keys = Object.keys(JSON.parse(init.body as string).prefs as Record<string, unknown>)
      if (keys.some(k => !(k in host))) return Promise.resolve({ ok: false, status: 400, json: async () => ({}) })
    }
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
const reads = () => fetchSpy.mock.calls.filter(([, init]) => !init?.method).length
const DAY = 24 * 60 * MIN

/** The stored value with its stamps dropped, as a tab of an older build writes it. */
function unstamped(raw: string): Record<string, unknown> {
  const { changedAt: _stamps, ...value } = JSON.parse(raw) as Record<string, unknown>
  return value
}

beforeEach(() => {
  vi.useFakeTimers({ now: T0 })
  host = {}
  reachable = 'yes'
  atKeyBound = false
  browsers.clear()
  current = ''
  localStorage.clear()
  __resetGatewayConnectedForTests()
  fetchSpy = stubHost()
})

afterEach(() => {
  __resetSoundSettingsSyncForTests()
  __resetUiPrefsSyncForTests()
  __resetGatewayConnectedForTests()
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
      // Newer than this browser's in every part: a read that went through
      // would turn the sound back on here.
      const later = T0 + MIN / 2
      host[KEY] = JSON.stringify({
        enabled: true, volume: 0.35, perCategory: { all: 'chime' },
        changedAt: { enabled: later, volume: later, mutedUntil: later, schedule: later, sounds: later },
      })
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

describe('a later save always outranks what a copy holds', () => {
  it('outranks a host stamp past what a later save can count to', async () => {
    openBrowser('laptop')
    save(T0, s => ({ ...s, enabled: false }))
    await pass(T0)
    host[KEY] = JSON.stringify({ ...hostValue(), enabled: true, changedAt: { enabled: 2 ** 53 } })
    await pass(T0 + MIN)
    save(T0 + 2 * MIN, s => ({ ...s, enabled: false }))
    await pass(T0 + 2 * MIN)
    await pass(T0 + 3 * MIN)
    expect(loadSoundSettings().enabled).toBe(false)
    expect(hostValue().enabled).toBe(false)
  })

  it('does not let a stamp far ahead of every clock win over a save made before it was read', async () => {
    openBrowser('laptop')
    save(T0, s => ({ ...s, volume: 0.5 }))
    await pass(T0)
    const stamps = hostValue().changedAt as Record<string, number>
    host[KEY] = JSON.stringify({ ...hostValue(), changedAt: { ...stamps, enabled: T0 + 20_000 * 365 * DAY } })
    save(T0 + MIN, s => ({ ...s, enabled: false }))
    await pass(T0 + 2 * MIN)
    expect(loadSoundSettings().enabled).toBe(false)
    expect(hostValue().enabled).toBe(false)
  })

  it('settles two equal stamps on off, here and on the host', async () => {
    openBrowser('laptop')
    save(T0, s => ({ ...s, enabled: false }))
    await pass(T0)
    host[KEY] = JSON.stringify({ ...hostValue(), enabled: true })
    await pass(T0 + MIN)
    expect(loadSoundSettings().enabled).toBe(false)
    expect(hostValue().enabled).toBe(false)
  })
})

describe('a browser whose clock is wrong by days keeps and follows choices', () => {
  const soundPuts = () => fetchSpy.mock.calls.filter(([, init]) =>
    init?.method === 'PUT' && KEY in (JSON.parse(init.body as string).prefs as Record<string, unknown>)).length

  /** The laptop's clock is right; the fast browser's runs two days ahead and
   *  turns the switch off there; the laptop then reads that. */
  async function offFromAClockTwoDaysAhead() {
    openBrowser('laptop')
    save(T0, s => ({ ...s, volume: 0.5 }))
    await pass(T0)
    openBrowser('fast')
    await pass(T0 + 2 * DAY)
    save(T0 + 2 * DAY + MIN, s => ({ ...s, enabled: false }))
    await pass(T0 + 2 * DAY + MIN)
    openBrowser('laptop')
    await pass(T0 + 2 * MIN)
    expect(loadSoundSettings().enabled).toBe(false)
  }

  it('keeps a choice made on a clock two days behind, and the other browser follows it', async () => {
    openBrowser('laptop')
    save(T0 + 2 * DAY, s => ({ ...s, enabled: false }))
    await pass(T0 + 2 * DAY)
    // The desktop's clock is two days behind the laptop's.
    openBrowser('desktop')
    await pass(T0)
    expect(loadSoundSettings().enabled).toBe(false)
    save(T0 + MIN, s => ({ ...s, enabled: true }))
    await pass(T0 + MIN)

    openBrowser('laptop')
    await pass(T0 + 2 * DAY + 2 * MIN)
    expect(loadSoundSettings().enabled).toBe(true)
    openBrowser('desktop')
    await pass(T0 + 3 * MIN)
    expect(loadSoundSettings().enabled).toBe(true)
    expect(hostValue().enabled).toBe(true)
  })

  it('lets a later choice elsewhere win over one made on a clock two days ahead', async () => {
    await offFromAClockTwoDaysAhead()
    save(T0 + 3 * MIN, s => ({ ...s, enabled: true }))
    await pass(T0 + 3 * MIN)

    openBrowser('fast')
    await pass(T0 + 2 * DAY + 4 * MIN)
    expect(loadSoundSettings().enabled).toBe(true)
    openBrowser('laptop')
    await pass(T0 + 5 * MIN)
    expect(loadSoundSettings().enabled).toBe(true)
    expect(hostValue().enabled).toBe(true)
  })

  it('sends nothing more once two browsers whose clocks differ by days agree', async () => {
    await offFromAClockTwoDaysAhead()
    openBrowser('fast')
    await pass(T0 + 2 * DAY + 3 * MIN)
    const settled = soundPuts()
    for (let i = 4; i < 8; i++) {
      openBrowser(i % 2 === 0 ? 'fast' : 'laptop')
      await pass((i % 2 === 0 ? T0 + 2 * DAY : T0) + i * MIN)
    }
    expect(soundPuts()).toBe(settled)
    expect(hostValue().enabled).toBe(false)
  })
})

describe('a choice that arrives without stamps counts as a new choice', () => {
  it('keeps a switch turned off in a tab of an older build that shares this storage', async () => {
    openBrowser('laptop')
    save(T0, s => ({ ...s, enabled: false, volume: 0.5 }))
    save(T0 + 1000, s => ({ ...s, enabled: true }))
    await pass(T0 + 1000)
    openBrowser('desktop')
    await pass(T0 + 1000)

    // The older tab writes the whole value back without its stamps.
    openBrowser('laptop')
    localStorage.setItem(KEY, JSON.stringify({ ...unstamped(localStorage.getItem(KEY)!), enabled: false }))
    await pass(T0 + MIN)
    expect(loadSoundSettings()).toMatchObject({ enabled: false, volume: 0.5 })
    expect(hostValue()).toMatchObject({ enabled: false, volume: 0.5 })

    openBrowser('desktop')
    await pass(T0 + 2 * MIN)
    expect(loadSoundSettings()).toMatchObject({ enabled: false, volume: 0.5 })
  })

  it('keeps a switch an older build sent to the host, over a stamped copy in another browser', async () => {
    openBrowser('laptop')
    save(T0, s => ({ ...s, enabled: false, volume: 0.5 }))
    save(T0 + 1000, s => ({ ...s, enabled: true }))
    await pass(T0 + 1000)
    openBrowser('desktop')
    await pass(T0 + 1000)

    // Elsewhere, an older build's tab turns it off; its backup sends the value without stamps.
    host[KEY] = JSON.stringify({ ...unstamped(host[KEY]), enabled: false })
    await pass(T0 + MIN)
    expect(loadSoundSettings().enabled).toBe(false)
    expect(hostValue().enabled).toBe(false)

    openBrowser('laptop')
    await pass(T0 + 2 * MIN)
    expect(loadSoundSettings()).toMatchObject({ enabled: false, volume: 0.5 })
    expect(hostValue()).toMatchObject({ enabled: false, volume: 0.5 })
  })
})

describe('the page sends and reads within bounds', () => {
  it('sends a choice made just before the page closes', async () => {
    openBrowser('laptop')
    startSoundSettingsSync()
    await syncSoundSettingsNow()
    save(T0 + MIN, s => ({ ...s, enabled: false }))
    window.dispatchEvent(new Event('pagehide'))
    const sent = fetchSpy.mock.calls.filter(([, init]) => init?.method === 'PUT' && init.keepalive === true)
    expect(sent).toHaveLength(1)
    const prefs = JSON.parse(sent[0][1]!.body as string).prefs as Record<string, string>
    expect(JSON.parse(prefs[KEY]).enabled).toBe(false)
  })

  it('sends nothing as it closes before it has read the host copy, and the choice goes up at the next read', async () => {
    openBrowser('desktop')
    save(T0, s => ({ ...s, enabled: false }))
    await pass(T0)
    // A page whose reads of the host time out while a PUT would still land.
    openBrowser('laptop')
    const serve = fetchSpy.getMockImplementation()!
    fetchSpy.mockImplementation((url: string, init?: RequestInit) => {
      if (init?.method === 'PUT') return serve(url, init)
      return new Promise((_resolve, reject) => {
        init?.signal?.addEventListener('abort', () => reject(new DOMException('aborted', 'AbortError')))
      })
    })
    startSoundSettingsSync()
    save(T0 + MIN, s => ({ ...s, volume: 0.8 }))
    window.dispatchEvent(new Event('pagehide'))
    expect(fetchSpy.mock.calls.filter(([, init]) => init?.method === 'PUT' && init.keepalive === true)).toHaveLength(0)
    expect(hostValue().enabled).toBe(false)

    // The next load of that browser reaches the host.
    fetchSpy.mockImplementation(serve)
    openBrowser('laptop')
    await pass(T0 + 2 * MIN)
    expect(hostValue()).toMatchObject({ enabled: false, volume: 0.8 })
    expect(loadSoundSettings()).toMatchObject({ enabled: false, volume: 0.8 })
  })

  it('goes on following the host after an upload that never answers', async () => {
    openBrowser('laptop')
    startSoundSettingsSync()
    await syncSoundSettingsNow()
    reachable = 'upload-hangs'
    save(T0 + MIN, s => ({ ...s, enabled: false }))
    await vi.advanceTimersByTimeAsync(500 + 3000 + 100)
    reachable = 'yes'
    const before = reads()
    window.dispatchEvent(new Event('focus'))
    await vi.waitFor(() => expect(hostValue().enabled).toBe(false))
    expect(reads()).toBeGreaterThan(before)
  })

  it('does not hold a settings import behind an upload that never answers', async () => {
    openBrowser('laptop')
    startSoundSettingsSync()
    await syncSoundSettingsNow()
    reachable = 'upload-hangs'
    save(T0 + MIN, s => ({ ...s, enabled: false }))
    await vi.advanceTimersByTimeAsync(600)
    let pausedNow = false
    void pauseUiPrefsSync().then(() => { pausedNow = true })
    await vi.advanceTimersByTimeAsync(3000)
    await vi.waitFor(() => expect(pausedNow).toBe(true))
    resumeUiPrefsSync()
  })

  for (const mode of ['signed-out', 'not-owner'] as const) {
    it(`stops reading on every tick once the host refuses the page (${mode})`, async () => {
      openBrowser('laptop')
      reachable = mode
      startSoundSettingsSync()
      await syncSoundSettingsNow()
      const first = reads()
      await vi.advanceTimersByTimeAsync(SYNC_INTERVAL_MS * 4)
      expect(reads()).toBe(first)
      // The person's own action still asks again.
      window.dispatchEvent(new Event('focus'))
      await vi.waitFor(() => expect(reads()).toBe(first + 1))
    })
  }

  it('stops its passes while a settings import runs, and runs one when it is resumed', async () => {
    openBrowser('laptop')
    startSoundSettingsSync()
    await syncSoundSettingsNow()
    await pauseUiPrefsSync()
    const paused = reads()
    await vi.advanceTimersByTimeAsync(SYNC_INTERVAL_MS * 2)
    window.dispatchEvent(new Event('focus'))
    expect(reads()).toBe(paused)
    resumeUiPrefsSync()
    await vi.waitFor(() => expect(reads()).toBe(paused + 1))
  })
})

describe('no sound plays before the host copy is read', () => {
  it('plays nothing on a first load until the first read lands', async () => {
    openBrowser('laptop')
    host[KEY] = JSON.stringify({ enabled: true, volume: 0.5, perCategory: { all: 'chime' } })
    reachable = 'hangs'
    startSoundSettingsSync()
    expect(soundMayPlay(loadSoundSettings())).toBe(false)
    // The read gives up while the connection to the Crew is up: still nothing.
    await vi.advanceTimersByTimeAsync(3100)
    expect(soundMayPlay(loadSoundSettings())).toBe(false)
    reachable = 'yes'
    window.dispatchEvent(new Event('focus'))
    await vi.waitFor(() => expect(soundMayPlay(loadSoundSettings())).toBe(true))
  })

  it('plays nothing on a first load while the host answers without its copy', async () => {
    openBrowser('laptop')
    host[KEY] = JSON.stringify({ enabled: false, volume: 0.5, perCategory: { all: 'chime' }, changedAt: { enabled: T0 } })
    // A server error: this profile holds no choice, so the default would sound.
    reachable = 'refuses'
    startSoundSettingsSync()
    await syncSoundSettingsNow()
    expect(soundMayPlay(loadSoundSettings())).toBe(false)
    // A success whose body carries no prefs.
    reachable = 'yes'
    fetchSpy.mockImplementationOnce(() => Promise.resolve({ ok: true, status: 200, json: async () => ({}) }))
    await syncSoundSettingsNow()
    expect(soundMayPlay(loadSoundSettings())).toBe(false)
    // The read lands: the host's off is taken and the wait is over.
    await syncSoundSettingsNow()
    expect(loadSoundSettings().enabled).toBe(false)
    save(T0 + MIN, s => ({ ...s, enabled: true }))
    expect(soundMayPlay(loadSoundSettings())).toBe(true)
    // A refusal is final for this page: the value it holds decides.
    setGatewayConnected(false)
    reachable = 'signed-out'
    setGatewayConnected(true)
    expect(soundMayPlay(loadSoundSettings())).toBe(false)
    await vi.waitFor(() => expect(soundMayPlay(loadSoundSettings())).toBe(true))
  })

  it('uses the choice it holds once the connection to the Crew is down', async () => {
    openBrowser('laptop')
    save(T0, s => ({ ...s, volume: 0.5 }))
    reachable = 'no'
    startSoundSettingsSync()
    await syncSoundSettingsNow()
    expect(soundMayPlay(loadSoundSettings())).toBe(false)
    setGatewayConnected(false)
    expect(soundMayPlay(loadSoundSettings())).toBe(true)
  })

  it('takes the host copy before a sound plays when the connection comes back', async () => {
    openBrowser('laptop')
    save(T0, s => ({ ...s, volume: 0.5 }))
    startSoundSettingsSync()
    await syncSoundSettingsNow()
    expect(soundMayPlay(loadSoundSettings())).toBe(true)
    setGatewayConnected(false)
    // Meanwhile another browser turns the switch off.
    host[KEY] = JSON.stringify({ ...hostValue(), enabled: false, changedAt: { enabled: T0 + MIN } })
    vi.setSystemTime(T0 + 2 * MIN)
    setGatewayConnected(true)
    expect(soundMayPlay(loadSoundSettings())).toBe(false)
    await vi.waitFor(() => expect(loadSoundSettings().enabled).toBe(false))
    expect(soundMayPlay(loadSoundSettings())).toBe(false)
  })
})

describe('a Crew\'s choice stays with that Crew', () => {
  const crewOf = new Map<string, Record<string, string>>()
  beforeEach(() => { crewOf.clear() })
  const serveCrew = (name: string) => {
    if (!crewOf.has(name)) crewOf.set(name, {})
    host = crewOf.get(name)!
  }

  /** Crew W turns the switch off; then a pane address used by Crew A, whose
   *  switch was turned on later, holds A's value. */
  async function paneHeldByCrewA() {
    serveCrew('W')
    openBrowser('w-laptop')
    save(T0 + MIN, s => ({ ...s, enabled: false }))
    await pass(T0 + MIN)
    serveCrew('A')
    openBrowser('pane')
    save(T0, s => ({ ...s, enabled: false }))
    save(T0 + 2 * MIN, s => ({ ...s, enabled: true }))
    await pass(T0 + 2 * MIN)
    await pass(T0 + 2 * MIN + 1000)
  }

  it('does not merge a value kept for one Crew into another Crew\'s copy', async () => {
    await paneHeldByCrewA()
    // The address now serves Crew W.
    serveCrew('W')
    await pass(T0 + 3 * MIN)
    expect(hostValue().enabled).toBe(false)
    expect(loadSoundSettings().enabled).toBe(false)
  })

  it('backs up the sound value on a host that takes no new key', async () => {
    openBrowser('laptop')
    save(T0, s => ({ ...s, volume: 0.5 }))
    host[KEY] = JSON.stringify({ enabled: true, volume: 0.35, perCategory: { all: 'chime' } })
    atKeyBound = true
    await pass(T0 + MIN)
    expect(hostValue().volume).toBe(0.5)
  })

  it('sends nothing of another Crew\'s to a Crew that holds no value, until a choice is saved there', async () => {
    await paneHeldByCrewA()
    serveCrew('N')
    await pass(T0 + 3 * MIN)
    expect(host[KEY]).toBeUndefined()
    startSoundSettingsSync()
    save(T0 + 4 * MIN, s => ({ ...s, volume: 0.9 }))
    await vi.advanceTimersByTimeAsync(1000)
    await vi.waitFor(() => expect(hostValue().volume).toBe(0.9))
  })
})

describe('a settings import is the newest choice, and only until a later one', () => {
  it('lets another browser take an import the host dated, instead of sending its own parts back', async () => {
    openBrowser('laptop')
    save(T0, s => ({ ...s, volume: 0.3 }))
    await pass(T0)
    openBrowser('desktop')
    await pass(T0)
    save(T0 + 5 * MIN, s => ({ ...s, volume: 0.4 }))
    await pass(T0 + 5 * MIN)
    // The import installs an archive's older choice, dated by the host at the import.
    const at = T0 + 10 * MIN
    host[KEY] = JSON.stringify({
      enabled: false, volume: 0.7, perCategory: { all: 'blip' },
      changedAt: { enabled: at, volume: at, mutedUntil: at, schedule: at, sounds: at },
    })
    await pass(at + 1000)
    expect(loadSoundSettings()).toMatchObject({ enabled: false, volume: 0.7 })
    expect(hostValue()).toMatchObject({ enabled: false, volume: 0.7 })
  })

  it('keeps a choice made after the import when the first read after it failed', async () => {
    openBrowser('laptop')
    save(T0, s => ({ ...s, volume: 0.3 }))
    await pass(T0)
    const at = T0 + MIN
    host[KEY] = JSON.stringify({
      enabled: true, volume: 0.7, perCategory: { all: 'blip' },
      changedAt: { enabled: at, volume: at, mutedUntil: at, schedule: at, sounds: at },
    })
    vi.setSystemTime(at)
    expect(await adoptHostUiPrefsOnNextLoad()).toBe(true)
    // The reload: the Crew cannot be reached for its first read.
    __resetUiPrefsSyncForTests()
    __resetSoundSettingsSyncForTests()
    reachable = 'no'
    await hydrateUiPrefs().catch(() => 0)
    await pass(T0 + 2 * MIN)
    save(T0 + 3 * MIN, s => ({ ...s, enabled: false }))
    reachable = 'yes'
    await pass(T0 + 4 * MIN)
    expect(loadSoundSettings()).toMatchObject({ enabled: false, volume: 0.7, perCategory: { all: 'blip' } })
    expect(hostValue()).toMatchObject({ enabled: false, volume: 0.7 })
  })
})
