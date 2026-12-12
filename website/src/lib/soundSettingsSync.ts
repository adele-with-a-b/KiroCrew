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
 * this browser and on the host. The generic sync never uploads this key
 * (`SELF_SYNCED_PREF_KEYS`); this module is its writer from the pages of this
 * build.
 *
 * When a pass runs: once at boot, every `SYNC_INTERVAL_MS` while the page is
 * open, when the page is shown again or gets focus, when the browser comes
 * back online, when the connection to the Crew comes back, and shortly after
 * a save in this window. A pass that cannot reach the host changes nothing
 * here: the browser keeps the value it holds. Until the first pass after the
 * start, or after the connection comes back, has read the host's copy, no
 * sound plays (`holdSoundUntilHostCopyRead`).
 */
import { MC_SOUND_SETTINGS_CHANGED_EVENT } from '../hooks/notificationEvent'
import {
  SOUND_KEPT_KEY, SOUND_SETTINGS_KEY, adoptSoundValue, mergeSoundValues, parseSoundValue, restoreStamps,
  type SoundMerge,
} from '../hooks/soundSettingsStamps'
import { holdSoundUntilHostCopyRead, releaseSoundHold } from '../hooks/useNotificationSound'
import { safeGetItem, safeRemoveItem, safeSetItem } from '../utils/safeStorage'
import { isGatewayConnected, subscribeGatewayConnected } from '../utils/errorReport'
import { apiTransport } from '../api/apiTransport'

const ENDPOINT = '/api/ui-prefs'
/** How often an open page reads the host's copy. A browser may stretch this
 *  for a tab in the background. */
export const SYNC_INTERVAL_MS = 30_000
/** A read or an upload with no answer after this long is given up; the
 *  browser keeps what it holds. */
export const REQUEST_TIMEOUT_MS = 3000
/** A save is sent this long after it lands, so a dragged slider sends once. */
const SAVE_DEBOUNCE_MS = 500

/** Where the service worker reads this browser's copy and the host's copy as
 *  this browser last saw it (public/sw.js holds the same names). Cache Storage
 *  is per origin and shared by the pages and the worker of that origin, and
 *  nothing else can write it. */
export const SW_SOUND_CACHE = 'kirocrew-sound-choice'
export const SW_SOUND_URL = '/__kirocrew/sound-choice'
export const SW_HOST_SEEN_URL = '/__kirocrew/sound-choice-host'

/** Set by a settings import that restored the host copy, to when it was made:
 *  the next pass takes the host's value whole, except a part chosen here
 *  since. */
const ADOPT_HOST_KEY = 'mc-notification-sound-adopt-host'
/** The host's value as this browser last read or wrote it, stamps included:
 *  the record `restoreStamps` reads for a host copy that lost its stamps. */
const HOST_SEEN_KEY = 'mc-notification-sound-host'
/** Names the Crew whose host copy a value is kept in step with. The host holds
 *  one under this key in its backup; this browser holds the one it last saw
 *  there under the same key. A pane address can pass from one Crew to another
 *  with this browser's storage still holding the first Crew's value. */
const CREW_MARK_KEY = 'mc-notification-sound-crew'

/** Detail of the settings-changed event a pass fires when it took a newer
 *  choice from the host, so an open Settings panel can show it. */
export interface SoundSettingsChangedDetail { fromHost?: boolean }

let started = false
let paused = false
let inFlight: Promise<void> | null = null
let again = false
let pollTimer: ReturnType<typeof setInterval> | undefined
let saveTimer: ReturnType<typeof setTimeout> | undefined
let unsubscribeGateway: (() => void) | undefined
/** Saves made in this window, and how many of them the host holds. */
let saves = 0
let savesSent = 0
/** The host refused this page the copy (signed out, or not the owner): the
 *  interval stops reading until something else starts a pass. */
let refused = false
/** A read of the host's copy has landed since this page loaded, so the copy
 *  last seen there is one the closing send may build on. */
let hostReadThisLoad = false

/** This browser's value with any stamp an older build's tab dropped put back. */
function localValue(now: number): { raw: string | null; restored: string | null } {
  const raw = safeGetItem(SOUND_SETTINGS_KEY)
  const parsed = parseSoundValue(raw)
  const value = restoreStamps(parsed, parseSoundValue(safeGetItem(SOUND_KEPT_KEY)), now)
  return { raw, restored: value === parsed ? raw : JSON.stringify(value) }
}

/** Leave this browser's current value, and the host's as last seen, where the
 *  service worker reads them. */
export async function writeWorkerCopy(): Promise<void> {
  if (typeof caches === 'undefined') return
  try {
    const { restored } = localValue(Date.now())
    const seen = safeGetItem(HOST_SEEN_KEY)
    const cache = await caches.open(SW_SOUND_CACHE)
    const json = { headers: { 'Content-Type': 'application/json' } }
    if (restored === null) await cache.delete(SW_SOUND_URL)
    else await cache.put(SW_SOUND_URL, new Response(restored, json))
    if (seen === null) await cache.delete(SW_HOST_SEEN_URL)
    else await cache.put(SW_HOST_SEEN_URL, new Response(seen, json))
  } catch {
    /* no Cache Storage here (an insecure origin): a push keeps the system sound */
  }
}

type HostRead =
  | { kind: 'read'; raw: string | null; mark: string | null }
  | { kind: 'answered'; status: number }
  | { kind: 'unreached' }

async function readHost(): Promise<HostRead> {
  const controller = new AbortController()
  const timer = setTimeout(() => controller.abort(), REQUEST_TIMEOUT_MS)
  try {
    const res = await apiTransport.request(ENDPOINT, { signal: controller.signal })
    if (!res.ok) return { kind: 'answered', status: res.status }
    const body: unknown = await res.json()
    const prefs = (body as { prefs?: unknown } | null)?.prefs
    if (!prefs || typeof prefs !== 'object' || Array.isArray(prefs)) return { kind: 'answered', status: res.status }
    const read = (key: string) => {
      const v = (prefs as Record<string, unknown>)[key]
      return typeof v === 'string' ? v : null
    }
    return { kind: 'read', raw: read(SOUND_SETTINGS_KEY), mark: read(CREW_MARK_KEY) }
  } catch {
    return { kind: 'unreached' }
  } finally {
    clearTimeout(timer)
  }
}

/** Send `patch` to the host; true when it answered with success. Bounded by
 *  `REQUEST_TIMEOUT_MS`, except the send a closing page leaves behind. */
async function upload(patch: Record<string, string>, keepalive = false): Promise<boolean> {
  const controller = new AbortController()
  const timer = keepalive ? undefined : setTimeout(() => controller.abort(), REQUEST_TIMEOUT_MS)
  try {
    const res = await apiTransport.request(ENDPOINT, {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ prefs: patch }),
      ...(keepalive ? { keepalive: true } : { signal: controller.signal }),
    })
    return res.ok
  } catch {
    /* offline or no answer: the next pass sends it, since the host copy is still older */
    return false
  } finally {
    clearTimeout(timer)
  }
}

/** A new mark for a host copy that has none: short, so the backup's
 *  credential filter never takes it for a secret. */
function newCrewMark(): string {
  return Date.now().toString(36) + Math.floor(Math.random() * 36 ** 4).toString(36).padStart(4, '0')
}

function announceFromHost(): void {
  const detail: SoundSettingsChangedDetail = { fromHost: true }
  window.dispatchEvent(new CustomEvent(MC_SOUND_SETTINGS_CHANGED_EVENT, { detail }))
}

/** When the import that armed the adopt mark was made, or null for none. A
 *  mark with no readable time counts as made now. */
function adoptSince(now: number): number | null {
  const raw = safeGetItem(ADOPT_HOST_KEY)
  if (raw === null) return null
  const at = Number(raw)
  return Number.isFinite(at) ? at : now
}

/** Write only a change, so a pass that found nothing new fires no `storage`
 *  event in this origin's other tabs. */
function setOrRemove(key: string, value: string | null): boolean {
  if (safeGetItem(key) === value) return false
  if (value === null) safeRemoveItem(key)
  else safeSetItem(key, value)
  return true
}

/** Combine what the host holds with this browser's value. */
async function takeHost(hostRaw: string | null, hostMark: string | null, savedHere: boolean): Promise<boolean> {
  const now = Date.now()
  const local = localValue(now)
  const localMark = safeGetItem(CREW_MARK_KEY)
  if (localMark !== null && hostMark !== localMark && !(savedHere && hostRaw === null)) {
    // This value was kept in step with another Crew's copy (or this Crew's was
    // replaced): it is not merged into this one. A host value is taken whole,
    // as a profile holding nothing takes it; with none, nothing is sent until
    // the person saves a choice here.
    if (hostRaw === null) return false
    if (!safeSetItem(SOUND_SETTINGS_KEY, hostRaw)) return false
    setOrRemove(SOUND_KEPT_KEY, hostRaw)
    setOrRemove(HOST_SEEN_KEY, hostRaw)
    setOrRemove(CREW_MARK_KEY, hostMark)
    setOrRemove(ADOPT_HOST_KEY, null)
    announceFromHost()
    return false
  }
  const hostParsed = parseSoundValue(hostRaw)
  const hostValue = restoreStamps(hostParsed, parseSoundValue(safeGetItem(HOST_SEEN_KEY)), now)
  const host = hostValue === hostParsed ? hostRaw : JSON.stringify(hostValue)
  const since = adoptSince(now)
  const adopted = since !== null && host !== null ? adoptSoundValue(host, local.restored, since, now) : null
  const merge: SoundMerge = adopted ?? mergeSoundValues(local.restored, host, now)
  const nextLocal = merge.local ?? local.restored
  if (nextLocal !== local.raw && nextLocal !== null) {
    if (!safeSetItem(SOUND_SETTINGS_KEY, nextLocal)) return false
    if (merge.local !== null) announceFromHost()
    else void writeWorkerCopy()
  }
  if (nextLocal !== null) setOrRemove(SOUND_KEPT_KEY, nextLocal)
  setOrRemove(ADOPT_HOST_KEY, null)
  // A host copy given its stamps back here is sent again, so every browser
  // reads the same stamps.
  const value = merge.upload ?? (host !== hostRaw ? host : null)
  const sent = value !== null && !paused && await upload({ [SOUND_SETTINGS_KEY]: value })
  if (setOrRemove(HOST_SEEN_KEY, sent ? value : host)) void writeWorkerCopy()
  // The mark is sent on its own, so a backup already holding as many keys as
  // it may still takes the value.
  if (hostMark !== null) setOrRemove(CREW_MARK_KEY, hostMark)
  else if (!paused) await upload({ [CREW_MARK_KEY]: newCrewMark() })
  return sent || value === null
}

async function runPass(): Promise<void> {
  const host = await readHost()
  if (paused) return
  if (host.kind === 'unreached') {
    // With no connection to the Crew nothing from it can arrive, so the value
    // held here decides; the hold comes back when the connection does.
    if (!isGatewayConnected()) releaseSoundHold()
    return
  }
  if (host.kind === 'answered') {
    // The host answered without a copy for this page. A refusal (signed out,
    // not the owner) is final for this page: the interval stops asking and
    // the value held here decides. Any other answer (a server error, a
    // throttle, a body with no prefs) is a read that has not landed.
    refused = host.status === 401 || host.status === 403
    if (refused || !isGatewayConnected()) releaseSoundHold()
    return
  }
  refused = false
  // Read after the request: a save that landed while it was out is combined.
  const counted = saves
  if (await takeHost(host.raw, host.mark, counted !== savesSent)) savesSent = counted
  hostReadThisLoad = true
  releaseSoundHold()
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
  saves += 1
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
const onTick = () => {
  if (!refused) void syncSoundSettingsNow()
}
/** With the connection to the Crew down nothing from it can arrive, so the
 *  value held here decides; when it comes back, no sound plays until the
 *  host's copy is read again. */
const onGatewayChange = () => {
  if (!isGatewayConnected()) {
    releaseSoundHold()
    return
  }
  holdSoundUntilHostCopyRead()
  void syncSoundSettingsNow()
}
/** A page closing sends what the host does not hold yet, by the copy it last
 *  saw there; a send left to the next pass would never run. A page that has
 *  not read the host's copy since it loaded sends nothing: a PUT replaces the
 *  whole value, and it would carry parts nobody chose there (a default, or a
 *  copy seen on an earlier load) as if they were new. A choice saved there
 *  stays in this browser, stamped, and goes up at the next read that lands. */
const onPageHide = () => {
  if (paused || !hostReadThisLoad) return
  const seen = safeGetItem(HOST_SEEN_KEY)
  if (seen === null && saves === savesSent) return
  const now = Date.now()
  const { upload: value } = mergeSoundValues(localValue(now).restored, seen, now)
  if (value !== null) void upload({ [SOUND_SETTINGS_KEY]: value }, true)
}

/** Start following the host's copy. Idempotent. */
export function startSoundSettingsSync(): void {
  if (started) return
  started = true
  holdSoundUntilHostCopyRead()
  window.addEventListener(MC_SOUND_SETTINGS_CHANGED_EVENT, onSettingsChanged)
  window.addEventListener('storage', onStorage)
  window.addEventListener('focus', onWake)
  window.addEventListener('online', onWake)
  window.addEventListener('pagehide', onPageHide)
  document.addEventListener('visibilitychange', onShown)
  unsubscribeGateway = subscribeGatewayConnected(onGatewayChange)
  pollTimer = setInterval(onTick, SYNC_INTERVAL_MS)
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

/** The host copy was restored on purpose: the next page load takes it, except
 *  a part chosen in this browser after now. */
export function adoptHostSoundSettingsOnNextLoad(): void {
  safeSetItem(ADOPT_HOST_KEY, String(Date.now()))
}

export function __resetSoundSettingsSyncForTests(): void {
  started = false
  paused = false
  inFlight = null
  again = false
  saves = 0
  savesSent = 0
  refused = false
  hostReadThisLoad = false
  if (pollTimer !== undefined) clearInterval(pollTimer)
  if (saveTimer !== undefined) clearTimeout(saveTimer)
  pollTimer = undefined
  saveTimer = undefined
  unsubscribeGateway?.()
  unsubscribeGateway = undefined
  window.removeEventListener(MC_SOUND_SETTINGS_CHANGED_EVENT, onSettingsChanged)
  window.removeEventListener('storage', onStorage)
  window.removeEventListener('focus', onWake)
  window.removeEventListener('online', onWake)
  window.removeEventListener('pagehide', onPageHide)
  document.removeEventListener('visibilitychange', onShown)
  releaseSoundHold()
}
