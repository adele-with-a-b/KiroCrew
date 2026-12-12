/**
 * When each part of the stored sound settings was last chosen, and how two
 * copies of the value are combined so the newest choice of each part wins.
 *
 * The value under `SOUND_SETTINGS_KEY` carries a `changedAt` record: one epoch
 * ms per part, written by `saveSoundSettings` for the parts a save changed. A
 * part with no stamp (a value written before stamps existed, or by a tab of an
 * older build) counts as 0, and so does a stamp more than `MAX_STAMP_AHEAD_MS`
 * past the reader's clock: no later save could outrank it. `restoreStamps`
 * turns an unstamped part back into a dated one when the browser remembers
 * the value it last wrote or saw.
 *
 * The four parts that decide WHETHER a sound may play (`FOLLOWING_PARTS`: the
 * switch, the volume, a timed mute, the sound hours) follow the person: a copy
 * holding a newer stamp for one of them replaces it in every browser. The
 * `sounds` part (per-category choices, custom tones, uploaded file records)
 * says WHICH sound plays and names sounds that may exist in one browser only,
 * so a browser keeps its own; its stamp decides only which browser's copy the
 * host backup holds, the copy a new profile starts from.
 *
 * Pure: no storage, no network. `soundSettingsSync.ts` and the service worker
 * apply it; the worker repeats the four-part pick in plain JS (public/sw.js).
 */

export const SOUND_SETTINGS_KEY = 'mc-notification-sound'
/** The value as this build last wrote it to `SOUND_SETTINGS_KEY` in this
 *  browser, stamps included: the record `restoreStamps` reads when a tab of an
 *  older build has rewritten the value without them. */
export const SOUND_KEPT_KEY = 'mc-notification-sound-kept'

export const SOUND_PARTS = ['enabled', 'volume', 'mutedUntil', 'schedule', 'sounds'] as const
export type SoundPart = typeof SOUND_PARTS[number]
export type SoundStamps = Record<SoundPart, number>

/** The parts that decide whether a sound may play; they follow the person. */
export const FOLLOWING_PARTS: readonly SoundPart[] = ['enabled', 'volume', 'mutedUntil', 'schedule']

/** The stored fields each part is made of. */
const PART_FIELDS: Record<SoundPart, readonly string[]> = {
  enabled: ['enabled'],
  volume: ['volume'],
  mutedUntil: ['mutedUntil'],
  schedule: ['schedule'],
  sounds: ['perCategory', 'customTones', 'customFiles'],
}

export const STAMPS_FIELD = 'changedAt'

/** How far past the reader's clock a stamp may lie and still count: 10,000
 *  years, further than any two clocks differ, so a stamp written by a browser
 *  whose clock is wrong by days or years counts like any other and the next
 *  save after reading it outranks it by one. `Date.now()` never passes
 *  8.64e15 ms (the end of the Date range), so a stamp that counts stays below
 *  2^53, where one more is always a larger number. A stamp further ahead (a
 *  mangled or hand-written copy) counts as no stamp. */
export const MAX_STAMP_AHEAD_MS = 10_000 * 365 * 24 * 60 * 60 * 1000

type RawValue = Record<string, unknown>

/** The stored value as an object, or null when absent or not a JSON object. */
export function parseSoundValue(raw: string | null): RawValue | null {
  if (raw === null) return null
  try {
    const parsed: unknown = JSON.parse(raw)
    return parsed && typeof parsed === 'object' && !Array.isArray(parsed) ? (parsed as RawValue) : null
  } catch {
    return null
  }
}

/** The stamps a stored value carries, read at `now`; a missing or malformed
 *  stamp, or one more than `MAX_STAMP_AHEAD_MS` past `now`, is 0. */
export function readSoundStamps(value: RawValue | null, now: number): SoundStamps {
  const rec = value?.[STAMPS_FIELD]
  const src = rec && typeof rec === 'object' && !Array.isArray(rec) ? (rec as Record<string, unknown>) : {}
  const out = {} as SoundStamps
  for (const part of SOUND_PARTS) {
    const v = src[part]
    out[part] = typeof v === 'number' && Number.isFinite(v) && v > 0 && v <= now + MAX_STAMP_AHEAD_MS ? v : 0
  }
  return out
}

/** JSON with object keys sorted, so two equal values always compare equal. */
function stableJson(v: unknown): string {
  if (v === undefined) return 'undefined'
  if (v === null || typeof v !== 'object') return JSON.stringify(v)
  if (Array.isArray(v)) return `[${v.map(stableJson).join(',')}]`
  const keys = Object.keys(v as RawValue).filter(k => (v as RawValue)[k] !== undefined).sort()
  return `{${keys.map(k => `${JSON.stringify(k)}:${stableJson((v as RawValue)[k])}`).join(',')}}`
}

const partJson = (value: object, part: SoundPart): string =>
  stableJson(PART_FIELDS[part].map(f => (value as RawValue)[f]))

/**
 * The stamps after a save from `before` to `after`: a part the save changed is
 * stamped `now`, or one past its previous stamp when that is not earlier than
 * `now`, so a choice made after seeing another browser's always outranks it
 * even when this browser's clock runs behind. Other parts keep their stamp.
 */
export function stampSave(before: object, after: object, previous: SoundStamps, now: number): SoundStamps {
  const out = { ...previous }
  for (const part of SOUND_PARTS) {
    if (partJson(before, part) !== partJson(after, part)) out[part] = Math.max(now, previous[part] + 1)
  }
  return out
}

function copyPart(target: RawValue, source: RawValue, part: SoundPart): void {
  for (const f of PART_FIELDS[part]) {
    if (Object.hasOwn(source, f)) target[f] = source[f]
    else delete target[f]
  }
}

/** Whether `a` holds a newer copy of `part` than `b`. Equal unstamped copies
 *  never outrank each other; two equal nonzero stamps fall to the copy whose
 *  part sorts lower, so every browser settles on the same one and, for the
 *  switch, off wins a tie with on. */
function outranks(a: RawValue, as: SoundStamps, b: RawValue, bs: SoundStamps, part: SoundPart): boolean {
  if (as[part] !== bs[part]) return as[part] > bs[part]
  if (as[part] === 0) return false
  return partJson(a, part) < partJson(b, part)
}

/**
 * `value` with a stamp put back on each part that carries none, from `record`:
 * the copy of the same value this browser last wrote or saw, stamps and all. A
 * part equal to the record's takes the record's stamp; a part that differs was
 * chosen since, by something that writes no stamps (a tab of an older build),
 * so it counts as chosen `now`. Without a record the value is left as it is.
 */
export function restoreStamps(value: RawValue | null, record: RawValue | null, now: number): RawValue | null {
  if (value === null || record === null) return value
  const vs = readSoundStamps(value, now)
  const rs = readSoundStamps(record, now)
  const stamps = { ...vs }
  let changed = false
  for (const part of SOUND_PARTS) {
    if (vs[part] !== 0) continue
    if (partJson(value, part) !== partJson(record, part)) stamps[part] = Math.max(now, rs[part] + 1)
    else if (rs[part] !== 0) stamps[part] = rs[part]
    else continue
    changed = true
  }
  return changed ? { ...value, [STAMPS_FIELD]: stamps } : value
}

export interface SoundMerge {
  /** The value this browser should now hold, or null when it holds it already. */
  local: string | null
  /** The value the host should now hold, or null when it holds it already. */
  upload: string | null
}

/**
 * Combine this browser's stored value with the host's copy, reading stamps at
 * `now`.
 *
 * Each following part (`FOLLOWING_PARTS`) takes whichever copy holds the newer
 * stamp; this browser keeps its own `sounds`. The host is sent the newest copy
 * of every part, `sounds` included. A browser holding no value takes the
 * host's whole, as a first restore does; a host holding none is sent this
 * browser's.
 */
export function mergeSoundValues(localRaw: string | null, hostRaw: string | null, now: number): SoundMerge {
  const local = parseSoundValue(localRaw)
  const host = parseSoundValue(hostRaw)
  if (host === null) return { local: null, upload: local === null ? null : localRaw }
  if (local === null) return { local: hostRaw, upload: null }
  const ls = readSoundStamps(local, now)
  const hs = readSoundStamps(host, now)
  const nextLocal: RawValue = { ...local }
  const nextHost: RawValue = { ...host }
  const localStamps = { ...ls }
  const hostStamps = { ...hs }
  let localChanged = false
  let hostChanged = false
  for (const part of SOUND_PARTS) {
    if (outranks(local, ls, host, hs, part)) {
      copyPart(nextHost, local, part)
      hostStamps[part] = ls[part]
      hostChanged = true
    } else if (FOLLOWING_PARTS.includes(part) && outranks(host, hs, local, ls, part)) {
      copyPart(nextLocal, host, part)
      localStamps[part] = hs[part]
      localChanged = true
    }
  }
  nextLocal[STAMPS_FIELD] = localStamps
  nextHost[STAMPS_FIELD] = hostStamps
  return {
    local: localChanged ? JSON.stringify(nextLocal) : null,
    upload: hostChanged ? JSON.stringify(nextHost) : null,
  }
}

/**
 * What a settings import that restored the host copy makes of it on the first
 * pass after it, `since` being when the import was made. Every part is taken
 * from the host, `sounds` included, and dated no earlier than `since`, so the
 * other browsers take the imported value too; a part this browser saved after
 * `since` is a later choice, so it is kept and dated past the imported one.
 * Null when the host holds no value.
 */
export function adoptSoundValue(hostRaw: string, localRaw: string | null, since: number, now: number): SoundMerge | null {
  const host = parseSoundValue(hostRaw)
  if (host === null) return null
  const local = parseSoundValue(localRaw)
  const ls = readSoundStamps(local, now)
  const hs = readSoundStamps(host, now)
  const next: RawValue = { ...host }
  const stamps = { ...hs }
  let hostChanged = false
  for (const part of SOUND_PARTS) {
    if (local !== null && ls[part] > since) {
      copyPart(next, local, part)
      stamps[part] = Math.max(ls[part], hs[part] + 1)
    } else {
      stamps[part] = Math.max(hs[part], since)
    }
    if (stamps[part] !== hs[part]) hostChanged = true
  }
  next[STAMPS_FIELD] = stamps
  const raw = JSON.stringify(next)
  return { local: raw, upload: hostChanged ? raw : null }
}
