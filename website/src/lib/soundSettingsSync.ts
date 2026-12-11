/**
 * Keeps the sound settings the same in every browser the person opens this
 * dashboard in, and leaves a copy where the service worker can read it.
 *
 * The value (`SOUND_SETTINGS_KEY`) is on the host backup's list, but the
 * backup is read only by a profile that has never synced (uiPrefs.ts, design
 * decision 1), so by itself it does not carry a choice made in one browser to
 * another that has synced. This module reads the host's copy while a page is
 * open and combines it
 * with this browser's by the stamps in soundSettingsStamps.ts: for the switch,
 * the volume, a timed mute and the sound hours the newest choice wins, in
 * this browser and on the host. It is the only writer of this key to the
 * host; the generic sync leaves it alone (`SELF_SYNCED_PREF_KEYS`).
 *
 * When a pass runs: once at boot, every `SYNC_INTERVAL_MS` while the page is
 * open, when the page is shown again or gets focus, when the browser comes
 * back online, and shortly after a save in this window. A pass that cannot
 * reach the host changes nothing here: the browser keeps the value it holds.
 */
import { MC_SOUND_SETTINGS_CHANGED_EVENT } from '../hooks/notificationEvent'
import { SOUND_SETTINGS_KEY, adoptSoundValue, mergeSoundValues } from '../hooks/soundSettingsStamps'
import { safeGetItem, safeRemoveItem, safeSetItem } from '../utils/safeStorage'
import { apiTransport } from '../api/apiTransport'

const ENDPOINT = '/api/ui-prefs'
/** How often an open page reads the host's copy. A browser may stretch this
 *  for a tab in the background. */
export const SYNC_INTERVAL_MS = 30_000
/** A read slower than this is given up; the browser keeps what it holds. */
const READ_TIMEOUT_MS = 3000
/** A save is sent this long after it lands, so a dragged slider sends once. */
const SAVE_DEBOUNCE_MS = 500

/** Where the service worker reads this browser's copy (public/sw.js holds the
 *  same two names). Cache Storage is per origin and shared by the pages and
 *  the worker of that origin, and nothing else can write it. */
export const SW_SOUND_CACHE = 'kirocrew-sound-choice'
export const SW_SOUND_URL = '/__kirocrew/sound-choice'

/** Set by a settings import that restored the host copy: the next pass takes
 *  the host's value whole, as the newest choice. */
const ADOPT_HOST_KEY = 'mc-notification-sound-adopt-host'

/** Detail of the settings-changed event a pass fires when it took a newer
 *  choice from the host, so an open Settings panel can show it. */
export interface SoundSettingsChangedDetail { fromHost?: boolean }

let started = false
let paused = false
let inFlight: Promise<void> | null = null
let again = false
let pollTimer: ReturnType<typeof setInterval> | undefined
let saveTimer: ReturnType<typeof setTimeout> | undefined

/** Leave this browser's current value where the service worker reads it. */
export async function writeWorkerCopy(): Promise<void> {
  if (typeof caches === 'undefined') return
  try {
    const raw = safeGetItem(SOUND_SETTINGS_KEY)
    const cache = await caches.open(SW_SOUND_CACHE)
    if (raw === null) await cache.delete(SW_SOUND_URL)
    else await cache.put(SW_SOUND_URL, new Response(raw, { headers: { 'Content-Type': 'application/json' } }))
  } catch {
    /* no Cache Storage here (an insecure origin): a push keeps the system sound */
  }
}

async function readHostValue(): Promise<{ ok: boolean; raw: string | null }> {
  const controller = new AbortController()
  const timer = setTimeout(() => controller.abort(), READ_TIMEOUT_MS)
  try {
    const res = await apiTransport.request(ENDPOINT, { signal: controller.signal })
    if (!res.ok) return { ok: false, raw: null }
    const body: unknown = await res.json()
    const prefs = (body as { prefs?: unknown } | null)?.prefs
    if (!prefs || typeof prefs !== 'object' || Array.isArray(prefs)) return { ok: false, raw: null }
    const value = (prefs as Record<string, unknown>)[SOUND_SETTINGS_KEY]
    return { ok: true, raw: typeof value === 'string' ? value : null }
  } catch {
    return { ok: false, raw: null }
  } finally {
    clearTimeout(timer)
  }
}

async function upload(raw: string): Promise<void> {
  try {
    await apiTransport.request(ENDPOINT, {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ prefs: { [SOUND_SETTINGS_KEY]: raw } }),
    })
  } catch {
    /* offline: the next pass sends it, since the host copy is still older */
  }
}

function announceFromHost(): void {
  const detail: SoundSettingsChangedDetail = { fromHost: true }
  window.dispatchEvent(new CustomEvent(MC_SOUND_SETTINGS_CHANGED_EVENT, { detail }))
}

async function runPass(): Promise<void> {
  const host = await readHostValue()
  if (!host.ok || paused) return
  // Read after the request: a save that landed while it was out is combined.
  const localRaw = safeGetItem(SOUND_SETTINGS_KEY)
  if (safeGetItem(ADOPT_HOST_KEY) !== null) {
    const adopted = host.raw === null ? null : adoptSoundValue(host.raw, localRaw, Date.now())
    if (adopted !== null) {
      if (!safeSetItem(SOUND_SETTINGS_KEY, adopted)) return
      safeRemoveItem(ADOPT_HOST_KEY)
      announceFromHost()
      await upload(adopted)
      return
    }
    safeRemoveItem(ADOPT_HOST_KEY)
  }
  const merge = mergeSoundValues(localRaw, host.raw)
  if (merge.local !== null) {
    if (!safeSetItem(SOUND_SETTINGS_KEY, merge.local)) return
    announceFromHost()
  }
  if (merge.upload !== null && !paused) await upload(merge.upload)
}

/** Run one pass now; a call while one runs makes it run once more after. */
export async function syncSoundSettingsNow(): Promise<void> {
  if (paused) return
  if (inFlight) {
    again = true
    return inFlight
  }
  inFlight = (async () => {
    try {
      do {
        again = false
        await runPass()
      } while (again && !paused)
    } finally {
      inFlight = null
    }
  })()
  return inFlight
}

const onSettingsChanged = (e: Event) => {
  void writeWorkerCopy()
  if ((e as CustomEvent<SoundSettingsChangedDetail | null>).detail?.fromHost) return
  if (saveTimer !== undefined) clearTimeout(saveTimer)
  saveTimer = setTimeout(() => {
    saveTimer = undefined
    void syncSoundSettingsNow()
  }, SAVE_DEBOUNCE_MS)
}
const onStorage = (e: StorageEvent) => {
  if (e.key === null || e.key === SOUND_SETTINGS_KEY) void writeWorkerCopy()
}
const onShown = () => {
  if (document.visibilityState === 'visible') void syncSoundSettingsNow()
}
const onWake = () => { void syncSoundSettingsNow() }

/** Start following the host's copy. Idempotent. */
export function startSoundSettingsSync(): void {
  if (started) return
  started = true
  window.addEventListener(MC_SOUND_SETTINGS_CHANGED_EVENT, onSettingsChanged)
  window.addEventListener('storage', onStorage)
  window.addEventListener('focus', onWake)
  window.addEventListener('online', onWake)
  document.addEventListener('visibilitychange', onShown)
  pollTimer = setInterval(onWake, SYNC_INTERVAL_MS)
  void writeWorkerCopy()
  void syncSoundSettingsNow()
}

/** Stop sending and taking values while something rewrites the host copy
 *  (the settings import); waits for a pass already running. */
export async function pauseSoundSettingsSync(): Promise<void> {
  paused = true
  if (saveTimer !== undefined) {
    clearTimeout(saveTimer)
    saveTimer = undefined
  }
  while (inFlight) {
    try {
      await inFlight
    } catch {
      /* a pass reports nothing; this only waits for it to end */
    }
  }
}

export function resumeSoundSettingsSync(): void {
  if (!paused) return
  paused = false
  if (started) void syncSoundSettingsNow()
}

/** The host copy was restored on purpose: the next page load takes it. */
export function adoptHostSoundSettingsOnNextLoad(): void {
  safeSetItem(ADOPT_HOST_KEY, '1')
}

export function __resetSoundSettingsSyncForTests(): void {
  started = false
  paused = false
  inFlight = null
  again = false
  if (pollTimer !== undefined) clearInterval(pollTimer)
  if (saveTimer !== undefined) clearTimeout(saveTimer)
  pollTimer = undefined
  saveTimer = undefined
  window.removeEventListener(MC_SOUND_SETTINGS_CHANGED_EVENT, onSettingsChanged)
  window.removeEventListener('storage', onStorage)
  window.removeEventListener('focus', onWake)
  window.removeEventListener('online', onWake)
  document.removeEventListener('visibilitychange', onShown)
}
