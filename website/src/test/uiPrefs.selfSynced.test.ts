import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { __resetUiPrefsSyncForTests, flushUiPrefs, hydrateUiPrefs } from '../lib/uiPrefs'
import { loadSoundSettings, saveSoundSettings } from '../hooks/useNotificationSound'
import { lastPatch, mockFetch, okJson } from './uiPrefsTestUtils'

// The settings backup leaves the sound value to its own owner
// (lib/soundSettingsSync.ts), which decides by when each part was chosen. The
// backup must never send a copy of it that the owner did not combine with the
// host's, and a first restore must not put an older host copy over a value
// this browser holds. Every other copied key keeps its behaviour.

const SOUND = 'mc-notification-sound'
const T0 = new Date(2026, 11, 10, 9, 0).getTime()

beforeEach(() => {
  localStorage.clear()
  __resetUiPrefsSyncForTests()
  vi.useFakeTimers({ now: T0 })
})

afterEach(() => {
  vi.useRealTimers()
  vi.unstubAllGlobals()
  __resetUiPrefsSyncForTests()
  localStorage.clear()
})

describe('the backup sync and the sound value', () => {
  it('never uploads the sound value, while another copied key flushes as before', async () => {
    // A synced profile: the first restore ran against an empty host.
    mockFetch(() => okJson({ prefs: {} }))
    expect(await hydrateUiPrefs()).toBe(0)

    // Changed here while the host held a newer choice from another browser.
    localStorage.setItem(SOUND, JSON.stringify({ enabled: true, volume: 0.35, perCategory: { all: 'chime' } }))
    localStorage.setItem('mc-reading-width', 'full')
    const spy = mockFetch(() => okJson({ prefs: {} }))
    await flushUiPrefs()
    expect(lastPatch(spy)).toEqual({ 'mc-reading-width': 'full' })
  })

  it('keeps a sound choice made after a failed restore, and lets the host win for other keys as before', async () => {
    // The first restore fails while this profile holds nothing.
    mockFetch(() => ({ ok: false, status: 503, json: () => Promise.resolve({}) }))
    expect(await hydrateUiPrefs()).toBe(0)

    // The person turns the sound off; a page also writes a default for mc-ui.
    vi.setSystemTime(T0 + 60_000)
    expect(saveSoundSettings({ ...loadSoundSettings(), enabled: false })).toBe(true)
    localStorage.setItem('mc-ui', 'chat')

    // The next restore succeeds against an older host copy.
    mockFetch(() => okJson({
      prefs: {
        [SOUND]: JSON.stringify({ enabled: true, volume: 0.35, perCategory: { all: 'chime' } }),
        'mc-ui': 'cli',
      },
    }))
    await hydrateUiPrefs()
    expect(loadSoundSettings().enabled).toBe(false)
    expect(localStorage.getItem('mc-ui')).toBe('cli')
  })

  it('still fills an absent sound value from the host on a first restore', async () => {
    const value = JSON.stringify({ enabled: false, volume: 0.2, perCategory: { all: 'ding' } })
    mockFetch(() => okJson({ prefs: { [SOUND]: value } }))
    expect(await hydrateUiPrefs()).toBe(1)
    expect(localStorage.getItem(SOUND)).toBe(value)
  })
})
