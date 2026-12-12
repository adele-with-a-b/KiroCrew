import { afterEach, describe, it, expect, vi } from 'vitest'
import { readFileSync } from 'node:fs'
import path from 'node:path'
import { loadSoundSettings, soundMayPlay } from '../hooks/useNotificationSound'

// A banner the service worker shows for a push (the dashboard closed, or open
// only in hidden tabs) must make no sound while the sound settings say no
// sound may play. These tests run the REAL sw.js push and activate handlers
// against a fake Cache Storage holding this browser's copy of the settings and
// a fake host answering /api/ui-prefs.

const SW_PATH = path.resolve(__dirname, '..', '..', 'public', 'sw.js')
const ORIGIN = 'https://dash.example'
const SOUND_CACHE = 'kirocrew-sound-choice'
const SOUND_URL = '/__kirocrew/sound-choice'
const SOUND_HOST_SEEN_URL = '/__kirocrew/sound-choice-host'
const SOUND_KEY = 'mc-notification-sound'
// Thursday 2026-12-10 12:00 local time.
const NOON = new Date(2026, 11, 10, 12, 0).getTime()

type Stored = Record<string, unknown>

/** Cache Storage as the worker uses it: named caches of url -> body text. */
function fakeCaches(seed: Record<string, Record<string, string>> = {}) {
  const stores = new Map<string, Map<string, string>>(
    Object.entries(seed).map(([name, entries]) => [name, new Map(Object.entries(entries))]),
  )
  const open = async (name: string) => {
    if (!stores.has(name)) stores.set(name, new Map())
    const store = stores.get(name)!
    return {
      addAll: async () => {},
      match: async (url: string) => (store.has(url) ? { text: async () => store.get(url)! } : undefined),
      put: async (url: string, resp: { text: () => Promise<string> }) => { store.set(url, await resp.text()) },
      delete: async (url: string) => store.delete(url),
    }
  }
  return {
    open,
    keys: async () => [...stores.keys()],
    delete: async (name: string) => stores.delete(name),
    stores,
  }
}

type HostAnswer = Stored | 'unreachable' | 'refused' | 'none' | 'hangs'

/** Run sw.js's push handler once, with no visible tab, and return the options
 *  of the banner it shows. `mine` is this browser's copy, `host` the host's,
 *  `seen` the host's copy as this browser's pages last saw it. */
async function pushOptions(
  mine: Stored | null,
  host: HostAnswer,
  payloadExtra: Record<string, unknown> = {},
  seen: Stored | null = null,
): Promise<Record<string, unknown>> {
  const listeners: Record<string, (e: unknown) => void> = {}
  const showNotification = vi.fn((_title: string, _opts: Record<string, unknown>) => Promise.resolve())
  const fakeSelf = {
    addEventListener: (kind: string, fn: (e: unknown) => void) => { listeners[kind] = fn },
    location: { origin: ORIGIN },
    skipWaiting: () => {},
    clients: { claim: () => {}, matchAll: async () => [] },
    registration: { showNotification },
  }
  const cached: Record<string, string> = {}
  if (mine) cached[SOUND_URL] = JSON.stringify(mine)
  if (seen) cached[SOUND_HOST_SEEN_URL] = JSON.stringify(seen)
  const caches = fakeCaches(Object.keys(cached).length ? { [SOUND_CACHE]: cached } : {})
  const fetchSpy = vi.fn(async (url: string, init?: RequestInit) => {
    if (url !== '/api/ui-prefs') throw new Error(`unexpected fetch ${url}`)
    if (host === 'unreachable') throw new TypeError('network down')
    if (host === 'hangs') {
      return new Promise<never>((_resolve, reject) => {
        init?.signal?.addEventListener('abort', () => reject(new DOMException('aborted', 'AbortError')))
      })
    }
    if (host === 'refused') return { ok: false, status: 401, json: async () => ({}) }
    const prefs = host === 'none' ? {} : { [SOUND_KEY]: JSON.stringify(host) }
    return { ok: true, status: 200, json: async () => ({ prefs }) }
  })
  new Function('self', 'caches', 'fetch', readFileSync(SW_PATH, 'utf8'))(fakeSelf, caches, fetchSpy)
  let pending: Promise<unknown> = Promise.resolve()
  listeners.push({
    data: { json: () => ({ web_push: 8030, notification: { title: 'Build finished', body: 'b', tag: 'ts:1', ...payloadExtra } }) },
    waitUntil: (p: Promise<unknown>) => { pending = p },
  })
  await pending
  expect(showNotification).toHaveBeenCalledTimes(1)
  return showNotification.mock.calls[0][1]
}

const ON: Stored = { enabled: true, volume: 0.35, perCategory: { all: 'chime' } }
const OFF: Stored = { ...ON, enabled: false }

afterEach(() => {
  vi.useRealTimers()
})

describe('a pushed banner obeys the sound settings', () => {
  it('is silent when this browser has the switch off', async () => {
    vi.useFakeTimers({ now: NOON, toFake: ['Date'] })
    const opts = await pushOptions(OFF, 'unreachable')
    expect(opts.silent).toBe(true)
    expect(opts.body).toBe('b') // the banner itself still shows
  })

  it('keeps the system sound, as before, when sound may play', async () => {
    vi.useFakeTimers({ now: NOON, toFake: ['Date'] })
    expect((await pushOptions(ON, 'unreachable')).silent).toBeUndefined()
    expect((await pushOptions(null, 'unreachable')).silent).toBeUndefined()
    expect((await pushOptions(null, 'none')).silent).toBeUndefined()
  })

  it('is silent at volume 0, during a timed mute and outside the sound hours', async () => {
    vi.useFakeTimers({ now: NOON, toFake: ['Date'] })
    expect((await pushOptions({ ...ON, volume: 0 }, 'unreachable')).silent).toBe(true)
    expect((await pushOptions({ ...ON, mutedUntil: NOON + 60_000 }, 'unreachable')).silent).toBe(true)
    expect((await pushOptions({ ...ON, mutedUntil: NOON - 60_000 }, 'unreachable')).silent).toBeUndefined()
    const morningOnly = { on: true, days: Array(7).fill({ from: 8 * 60, to: 11 * 60 }) }
    expect((await pushOptions({ ...ON, schedule: morningOnly }, 'unreachable')).silent).toBe(true)
    expect((await pushOptions({ ...ON, schedule: { ...morningOnly, on: false } }, 'unreachable')).silent).toBeUndefined()
  })

  it('follows a switch turned off in another browser while this one was closed', async () => {
    // This browser's copy says on (chosen at NOON - 2h); the host holds the
    // switch turned off later in another browser.
    vi.useFakeTimers({ now: NOON, toFake: ['Date'] })
    const mine = { ...ON, changedAt: { enabled: NOON - 7_200_000 } }
    const host = { ...OFF, changedAt: { enabled: NOON - 3_600_000 } }
    expect((await pushOptions(mine, host)).silent).toBe(true)
    // With no copy here at all, the host's copy decides.
    expect((await pushOptions(null, host)).silent).toBe(true)
  })

  it('keeps this browser\'s newer choice over an older host copy', async () => {
    vi.useFakeTimers({ now: NOON, toFake: ['Date'] })
    const mine = { ...ON, changedAt: { enabled: NOON - 600_000 } }
    const host = { ...OFF, changedAt: { enabled: NOON - 3_600_000 } }
    expect((await pushOptions(mine, host)).silent).toBeUndefined()
    // And the other way round, part by part: the host's later mute wins while
    // this browser's later volume stays.
    const mine2 = { ...ON, volume: 0.6, changedAt: { volume: NOON - 60_000, mutedUntil: NOON - 7_200_000 } }
    const host2 = { ...ON, volume: 0, mutedUntil: NOON + 3_600_000, changedAt: { volume: NOON - 7_200_000, mutedUntil: NOON - 600_000 } }
    expect((await pushOptions(mine2, host2)).silent).toBe(true)
  })

  it('uses this browser\'s copy when the host refuses or cannot be reached', async () => {
    vi.useFakeTimers({ now: NOON, toFake: ['Date'] })
    expect((await pushOptions(OFF, 'refused')).silent).toBe(true)
    expect((await pushOptions(OFF, 'none')).silent).toBe(true)
  })

  it('reads nothing about sound from the push payload', async () => {
    vi.useFakeTimers({ now: NOON, toFake: ['Date'] })
    const opts = await pushOptions(ON, 'unreachable', { silent: true, enabled: false, changedAt: { enabled: NOON } })
    expect(opts.silent).toBeUndefined()
    const off = await pushOptions(OFF, 'unreachable', { silent: false, enabled: true })
    expect(off.silent).toBe(true)
  })

  it('gives the same answer as soundMayPlay for the same stored value', async () => {
    const days = [{ from: 9 * 60, to: 17 * 60 }, null, { from: 0, to: 24 * 60 }, { from: 13 * 60, to: 14 * 60 }, null, null, { from: 600, to: 601 }]
    const values: Stored[] = [
      ON, OFF, { ...ON, volume: 0 }, { ...ON, volume: 2 }, { ...ON, volume: -1 }, { ...ON, enabled: 'no' },
      { ...ON, mutedUntil: NOON + 1 }, { ...ON, mutedUntil: NOON }, { ...ON, schedule: { on: true, days } },
      { ...ON, schedule: { on: true, days: days.slice(1) } }, { ...ON, schedule: { on: true, days: [{ from: 5, to: 5 }, ...days.slice(1)] } },
      { perCategory: {} },
    ]
    for (const at of [NOON, NOON + 3_600_000 * 2, NOON - 3_600_000 * 5]) {
      vi.useFakeTimers({ now: at, toFake: ['Date'] })
      for (const value of values) {
        localStorage.setItem(SOUND_KEY, JSON.stringify(value))
        const expected = soundMayPlay(loadSoundSettings(), at)
        const opts = await pushOptions(value, 'unreachable')
        expect({ value, at, silent: opts.silent === true }).toEqual({ value, at, silent: !expected })
      }
      vi.useRealTimers()
    }
    localStorage.removeItem(SOUND_KEY)
  })
})

describe('the worker picks each part by the pages\' rules', () => {
  it('does not let a host stamp past every clock decide the banner', async () => {
    vi.useFakeTimers({ now: NOON, toFake: ['Date'] })
    const mine = { ...OFF, changedAt: { enabled: NOON - 3_600_000 } }
    const host = { ...ON, changedAt: { enabled: 2 ** 53 } }
    expect((await pushOptions(mine, host)).silent).toBe(true)
  })

  it('reads a host stamp from a clock two days ahead like any other', async () => {
    vi.useFakeTimers({ now: NOON, toFake: ['Date'] })
    const mine = { ...ON, changedAt: { enabled: NOON - 3_600_000 } }
    const host = { ...OFF, changedAt: { enabled: NOON + 2 * 86_400_000 } }
    expect((await pushOptions(mine, host)).silent).toBe(true)
  })

  it('settles two equal stamps on off, as the pages do', async () => {
    vi.useFakeTimers({ now: NOON, toFake: ['Date'] })
    const at = NOON - 3_600_000
    const mine = { ...ON, changedAt: { enabled: at } }
    const host = { ...OFF, changedAt: { enabled: at } }
    expect((await pushOptions(mine, host)).silent).toBe(true)
  })

  it('follows a switch an older build sent to the host without stamps', async () => {
    vi.useFakeTimers({ now: NOON, toFake: ['Date'] })
    const at = NOON - 3_600_000
    const mine = { ...ON, changedAt: { enabled: at } }
    expect((await pushOptions(mine, OFF, {}, mine)).silent).toBe(true)
    // The same unstamped copy, unchanged since the pages saw it, decides nothing.
    expect((await pushOptions(mine, ON, {}, { ...ON, changedAt: { enabled: at - 1 } })).silent).toBeUndefined()
  })

  it('shows the banner by this browser\'s copy once the host has not answered in 1.5 s', async () => {
    vi.useFakeTimers({ now: NOON })
    const done = pushOptions(OFF, 'hangs')
    await vi.advanceTimersByTimeAsync(1500)
    expect((await done).silent).toBe(true)
  })
})

describe('the worker keeps the sound copy across updates', () => {
  it('purges old shell caches but not the sound copy on activate', async () => {
    const listeners: Record<string, (e: unknown) => void> = {}
    const fakeSelf = {
      addEventListener: (kind: string, fn: (e: unknown) => void) => { listeners[kind] = fn },
      location: { origin: ORIGIN },
      skipWaiting: () => {},
      clients: { claim: () => {}, matchAll: async () => [] },
      registration: { showNotification: vi.fn() },
    }
    const caches = fakeCaches({
      'kirocrew-shell-old': { '/': 'old shell' },
      [SOUND_CACHE]: { [SOUND_URL]: JSON.stringify(OFF) },
    })
    new Function('self', 'caches', 'fetch', readFileSync(SW_PATH, 'utf8'))(fakeSelf, caches, vi.fn())
    let pending: Promise<unknown> = Promise.resolve()
    listeners.activate({ waitUntil: (p: Promise<unknown>) => { pending = p } })
    await pending
    expect([...caches.stores.keys()]).toEqual([SOUND_CACHE])
  })
})
