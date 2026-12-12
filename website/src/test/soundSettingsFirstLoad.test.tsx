import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
vi.mock('@radix-ui/react-select', async () => await import('./__mocks__/@radix-ui/react-select'))
import { render, screen, act, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { NotificationsPanel } from '../pages/settings/NotificationsPanel'
import {
  __resetForTests, loadSoundSettings, saveSoundSettings, soundMayPlay,
} from '../hooks/useNotificationSound'
import {
  __resetSoundSettingsSyncForTests, startSoundSettingsSync, syncSoundSettingsNow,
} from '../lib/soundSettingsSync'
import { __resetUiPrefsSyncForTests, hydrateUiPrefs } from '../lib/uiPrefs'

// A sound choice saved under one address of a Crew is the choice the first
// time the page loads under another address of the same Crew, where this
// browser holds nothing yet. Each address has its own storage (modelled by
// clearing it); both read the one /api/ui-prefs document of the Crew.

vi.mock('../hooks/usePushSubscription', () => ({
  usePushSubscription: () => ({
    supported: true, needsInstall: false, subscribed: false, busy: false, error: null,
    subscribe: vi.fn(() => Promise.resolve()), unsubscribe: vi.fn(() => Promise.resolve()),
  }),
}))

const KEY = 'mc-notification-sound'
let crew: Record<string, string> = {}
let reachable = true
/** While set, a read of the Crew's copy waits for it. */
let answerAfter: Promise<void> | null = null

beforeEach(() => {
  crew = {}
  reachable = true
  answerAfter = null
  localStorage.clear()
  vi.stubGlobal('fetch', vi.fn(async (url: string, init?: RequestInit) => {
    if (url !== '/api/ui-prefs') throw new Error(`unexpected ${url}`)
    if (!reachable) throw new TypeError('offline')
    if (init?.method === 'PUT') Object.assign(crew, JSON.parse(init.body as string).prefs)
    else if (answerAfter) await answerAfter
    return { ok: true, status: 200, json: async () => ({ prefs: { ...crew } }) }
  }) as unknown as typeof fetch)
})

afterEach(() => {
  __resetSoundSettingsSyncForTests()
  __resetUiPrefsSyncForTests()
  vi.unstubAllGlobals()
  localStorage.clear()
})

/** Under the first address: turn the switch off; the save reaches the Crew. */
async function switchOffUnderFirstAddress() {
  expect(saveSoundSettings({ ...loadSoundSettings(), enabled: false })).toBe(true)
  await syncSoundSettingsNow()
  expect(JSON.parse(crew[KEY]).enabled).toBe(false)
}

/** The first load under another address: its storage holds nothing. */
function openOtherAddress() {
  __resetSoundSettingsSyncForTests()
  __resetUiPrefsSyncForTests()
  __resetForTests()
  localStorage.clear()
}

function drawPage() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(
    <MemoryRouter initialEntries={['/settings?tab=notifications&sub=sound']}>
      <QueryClientProvider client={qc}><NotificationsPanel /></QueryClientProvider>
    </MemoryRouter>,
  )
}

const soundSwitch = () => screen.getByRole('switch', { name: /Play sound on new notifications/i })

describe('a sound choice saved under one address of a Crew', () => {
  it('reads off on the first load under another address when the Crew answers before the page draws', async () => {
    await switchOffUnderFirstAddress()
    openOtherAddress()
    // The first restore of an empty profile reads the Crew's copy (main.tsx
    // reloads after it; the reloaded page draws from what it wrote).
    expect(await hydrateUiPrefs()).toBeGreaterThan(0)
    drawPage()
    await act(async () => {
      startSoundSettingsSync()
      await syncSoundSettingsNow()
    })
    expect(soundSwitch().getAttribute('aria-checked')).toBe('false')
    expect(soundMayPlay(loadSoundSettings())).toBe(false)
  })

  it('reads off there when the Crew is reached only after the page has drawn', async () => {
    await switchOffUnderFirstAddress()
    openOtherAddress()
    reachable = false
    // The first restore fails; main.tsx draws the page with nothing restored
    // and starts the sound sync, whose first read fails too.
    await hydrateUiPrefs().catch(() => 0)
    expect(localStorage.getItem(KEY)).toBeNull()
    drawPage()
    await act(async () => {
      startSoundSettingsSync()
      await syncSoundSettingsNow()
    })
    expect(soundSwitch().getAttribute('aria-checked')).toBe('true')

    // The Crew answers now; the page takes its copy when it next reads it.
    reachable = true
    act(() => { window.dispatchEvent(new Event('focus')) })
    await waitFor(() => expect(soundSwitch().getAttribute('aria-checked')).toBe('false'))
    expect(soundMayPlay(loadSoundSettings())).toBe(false)
  })
})

describe('a first load before the Crew has answered', () => {
  it('plays nothing on a profile holding no choice until the Crew answers', async () => {
    await switchOffUnderFirstAddress()
    openOtherAddress()
    let answer!: () => void
    answerAfter = new Promise<void>(resolve => { answer = resolve })
    drawPage()
    act(() => { startSoundSettingsSync() })
    expect(soundMayPlay(loadSoundSettings())).toBe(false)
    await act(async () => {
      answer()
      await syncSoundSettingsNow()
    })
    expect(soundSwitch().getAttribute('aria-checked')).toBe('false')
    expect(soundMayPlay(loadSoundSettings())).toBe(false)
  })

  it('plays nothing on a page holding an older choice, and reads off once the Crew answers', async () => {
    // This address holds the switch on; another address turned it off since.
    expect(saveSoundSettings({ ...loadSoundSettings(), volume: 0.5 })).toBe(true)
    const held = JSON.parse(localStorage.getItem(KEY)!) as { changedAt: Record<string, number> }
    const later = held.changedAt.volume + 1000
    crew[KEY] = JSON.stringify({ ...held, enabled: false, changedAt: { ...held.changedAt, enabled: later } })
    let answer!: () => void
    answerAfter = new Promise<void>(resolve => { answer = resolve })
    drawPage()
    act(() => { startSoundSettingsSync() })
    expect(soundSwitch().getAttribute('aria-checked')).toBe('true')
    expect(soundMayPlay(loadSoundSettings())).toBe(false)
    await act(async () => {
      answer()
      await syncSoundSettingsNow()
    })
    expect(soundSwitch().getAttribute('aria-checked')).toBe('false')
    expect(soundMayPlay(loadSoundSettings())).toBe(false)
  })
})
