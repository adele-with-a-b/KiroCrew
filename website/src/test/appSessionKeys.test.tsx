/**
 * App keys (`contributes.sessionControls[].keys`): the resolver (Crew's keys
 * win, the earlier app keeps a shared default, the person's choice wins over a
 * default), the key in the chat (opens the box on its chip with the key's `arg`,
 * the same key again closes unless it is `keepOpen`, another key or another open
 * keeps it open), and the Settings recorder (a held key is refused and named; a
 * free one is stored).
 *
 * The file runs as macOS: the fixture carries the keys of the app it stands for
 * (Alt+Shift+Q, Alt+Shift+L), and Alt+Shift+Q is free of Crew's own keys only on
 * a Mac. Off macOS it is Crew's mute-dictation key, which the resolver case
 * below pins. `IS_MAC` freezes at module load from `navigator.platform`, so the
 * platform is set in `vi.hoisted`, which runs before this file's imports are
 * evaluated.
 */
import { useEffect } from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

vi.hoisted(() => {
  Object.defineProperty(navigator, 'platform', { value: 'MacIntel', configurable: true })
})
import { act, cleanup, fireEvent, render, renderHook, screen, waitFor, within } from '@testing-library/react'
import { QueryClient } from '@tanstack/react-query'

import { renderHookWithProviders, renderWithProviders } from './helpers'
import { ShortcutsPanel } from '../pages/settings/ShortcutsPanel'
import { api } from '../api/client'
import { sendAppNav } from '../linkPreview/linkPreviewNav'
import { useComposerSessionControls, useSessionControlChips } from '../pages/chat/page/sessionControls'
import {
  INSERT_ACT_MS,
  SessionControlRequestScope,
  clearSessionControlRequest,
  insertActClock,
  peekSessionControlRequestForTest,
  useInsertIntoComposer,
  useSessionControlRequest,
  type ComposerInsertResult,
} from '../app-sdk/sessionControlRequest'
import { useAppKeyRecorder } from '../hooks/useAppSessionKeys'
import { IS_MAC, SHORTCUTS_ENABLED_KEY } from '../hooks/useKeyboardShortcuts'
import {
  APP_SESSION_KEYS_KEY,
  crewKeyOwner,
  loadAppKeyOverrides,
  matchAppKeyEvent,
  parseDeclaredKeys,
  parseKeyDefault,
  resolveAppKeys,
  setAppKeyBinding,
  type CrewKeys,
} from '../lib/appSessionKeys'
import { resolveShortcuts, type ShortcutPlatform } from '../lib/shortcutRegistry'
import type { ResolvedSessionControl } from '../hooks/useSessionControls'

vi.mock('../api/client', () => ({
  api: { listApps: vi.fn(), chatFolders: vi.fn(), appSessionStatus: vi.fn(), kirocrewConfig: vi.fn() },
}))
// jsdom marks every event it is handed as untrusted; a test stands in the person's key.
const trust = vi.hoisted(() => ({ next: true }))
vi.mock('../components/trustedClick', async (orig) => ({
  ...(await orig<typeof import('../components/trustedClick')>()),
  isTrustedEvent: () => trust.next,
}))
const mockApps = api.listApps as unknown as ReturnType<typeof vi.fn>
const clock = { t: 1_000 }

const KEYS = [
  { id: 'questions', label: 'Open Questions', default: 'Alt+Shift+Q', arg: { view: 'questions' } },
  { id: 'references', label: 'Open References', default: 'Alt+Shift+L', arg: { view: 'references' } },
]
const refsApp = {
  name: 'refs-app',
  enabled: true,
  installedAt: '2026-11-01T00:00:00Z',
  manifest: {
    displayName: 'Sample Notes',
    contributes: { sessionControls: [{ id: 'questions', entryPoint: 'dist/q.mjs', label: 'Questions', icon: 'Tag', keys: KEYS }] },
  },
}
const KEY = 'refs-app:questions'

const crew = (platform: ShortcutPlatform = 'other'): CrewKeys => ({ shortcuts: resolveShortcuts({}, platform), panels: {}, search: { mode: 'mod-k' } })

const control = (over: Partial<ResolvedSessionControl>): ResolvedSessionControl => ({
  key: 'a:c', appName: 'a', appDisplayName: 'A', appVersion: '1', id: 'c', entryPoint: 'x.mjs', label: 'C', icon: '',
  allowedApi: [], allowedEvents: [], statusPath: '', processBacked: false, width: 340, openFiles: false,
  keys: [], installedAt: '', ...over,
})

/** The chip as the composer draws it, laid out (a hidden chat page draws no rects). */
function drawChip(key = KEY) {
  const chip = document.createElement('button')
  chip.setAttribute('data-session-control-key', key)
  chip.getClientRects = () => [{ width: 20, height: 20 }] as unknown as DOMRectList
  document.body.appendChild(chip)
  return chip
}

const press = (code: string, target: EventTarget = document.body, extra: KeyboardEventInit = {}) => {
  const e = new KeyboardEvent('keydown', { code, key: code.slice(3).toLowerCase(), altKey: true, shiftKey: true, bubbles: true, cancelable: true, ...extra })
  act(() => { target.dispatchEvent(e) })
  return e
}

async function mountComposer() {
  const hook = renderHookWithProviders(() =>
    useComposerSessionControls({ activeSlot: 'chat-1', currentSlot: undefined, queryClient: new QueryClient() }),
  )
  await waitFor(() => expect(hook.result.current.appKeys).toHaveLength(2))
  return hook
}

beforeEach(() => {
  vi.clearAllMocks()
  localStorage.clear()
  mockApps.mockResolvedValue([refsApp])
  ;(api.chatFolders as unknown as ReturnType<typeof vi.fn>).mockResolvedValue([])
  ;(api.appSessionStatus as unknown as ReturnType<typeof vi.fn>).mockResolvedValue({ state: 'none' })
  trust.next = true
  clock.t = 1_000
  insertActClock.now = () => clock.t
})
afterEach(() => {
  cleanup()
  document.body.replaceChildren()
  clearSessionControlRequest('dashboard:chat-1', KEY)
  insertActClock.now = () => performance.now()
})

describe('reading and resolving app keys', () => {
  it('runs as macOS', () => {
    expect(IS_MAC).toBe(true)
  })

  it('parses the manifest grammar and refuses what install refuses', () => {
    expect(parseKeyDefault('Alt+Shift+Q')).toEqual({ key: 'q', alt: true, shift: true })
    expect(parseKeyDefault('Mod+/')).toEqual({ key: '/', mod: true })
    expect(parseKeyDefault('Alt+ArrowUp')).toEqual({ key: 'ArrowUp', alt: true })
    expect(parseKeyDefault('Mod+Enter')).toEqual({ key: 'Enter', mod: true })
    for (const bad of ['Q', 'Shift+Q', 'Alt+Alt+Q', 'Cmd+Q', 'Alt+Escape', 7, '']) expect(parseKeyDefault(bad)).toBeNull()
    expect(parseDeclaredKeys([{ id: 'a', label: 'A' }, { id: 'a', label: 'B' }, { id: 'Bad', label: 'C' }, { id: 'b' }, 'x'])
      .map(k => k.id)).toEqual(['a'])
  })

  it("Crew's own keys hold every chord a registry entry, a jump family, a panel toggle or the search key answers to", () => {
    expect(crewKeyOwner({ key: 'r', alt: true, shift: true }, 'other', crew())).toEqual({ kind: 'shortcut', id: 'reject-approval' })
    expect(crewKeyOwner({ key: 'j', alt: true }, 'other', crew())).toEqual({ kind: 'shortcut', id: 'chat-letters' })
    expect(crewKeyOwner({ key: '3', alt: true }, 'mac', crew())).toEqual({ kind: 'shortcut', id: 'chat-3', n: 3 })
    expect(crewKeyOwner({ key: 'b', mod: true }, 'other', crew())).toEqual({ kind: 'panel', id: 'session-panel' })
    expect(crewKeyOwner({ key: 'k', mod: true }, 'other', crew())).toEqual({ kind: 'search' })
    // Alt+Shift+Q is Crew's mute-dictation key off macOS; on a Mac that key is
    // Ctrl+Shift+M and Alt+Shift+Q is free for an app.
    expect(crewKeyOwner({ key: 'q', alt: true, shift: true }, 'other', crew())).toEqual({ kind: 'shortcut', id: 'toggle-dictation-mute' })
    expect(crewKeyOwner({ key: 'q', alt: true, shift: true }, 'mac', crew('mac'))).toBeNull()
    expect(crewKeyOwner({ key: 'm', ctrl: true, shift: true }, 'mac', crew('mac'))).toEqual({ kind: 'shortcut', id: 'toggle-dictation-mute' })
    expect(crewKeyOwner({ key: 'y', alt: true, shift: true }, 'other', crew())).toBeNull()
  })

  it('find, the message box Enter, raw paste and the editing keys are Crew’s too, though no registry entry names them', () => {
    for (const [chord, platform] of [
      [{ key: 'f', mod: true }, 'mac'],
      [{ key: 'Enter', mod: true }, 'other'],
      [{ key: 'Enter', ctrl: true }, 'mac'],
      [{ key: 'v', mod: true, shift: true }, 'other'],
      [{ key: 'c', mod: true }, 'mac'],
      [{ key: 'z', mod: true, shift: true }, 'mac'],
    ] as const) expect(crewKeyOwner(chord, platform, crew())).toEqual({ kind: 'editing' })
  })

  it('AltGr typing (Windows reports Ctrl+Alt) never matches an app key', () => {
    const [key] = resolveAppKeys([control({ keys: parseDeclaredKeys([{ id: 'k', label: 'K', default: 'Ctrl+Alt+Q' }]) })], {}, 'other', crew())
    const ev = (altGraph: boolean) => ({ code: 'KeyQ', key: altGraph ? '@' : 'q', ctrlKey: true, altKey: true, metaKey: false, shiftKey: false, getModifierState: (m: string) => altGraph && m === 'AltGraph' })
    expect(matchAppKeyEvent(ev(false), [key], 'other')?.id).toBe('a:c:k')
    expect(matchAppKeyEvent(ev(true), [key], 'other')).toBeNull()
  })

  it("a default Crew holds is off and named; between two apps the one installed first keeps it; the person's choice wins", () => {
    const early = control({ key: 'notes:box', installedAt: '2026-01-01', keys: parseDeclaredKeys([{ id: 'open', label: 'Open', default: 'Alt+Shift+Q' }]) })
    const late = control({ key: 'refs:box', installedAt: '2026-06-01', keys: parseDeclaredKeys([
      { id: 'q', label: 'Q', default: 'Alt+Shift+Q' },
      { id: 'r', label: 'R', default: 'Alt+Shift+R' },
      { id: 'l', label: 'L', default: 'Alt+Shift+L' },
    ]) })
    const [open, q, r, l] = resolveAppKeys([late, early], { 'refs:box:l': null }, 'mac', crew('mac'))
    expect(open.chord).toEqual({ key: 'q', alt: true, shift: true })
    expect(q.chord).toBeNull()
    expect(q.off && 'app' in q.off && q.off.app.id).toBe('notes:box:open')
    expect(r.chord).toBeNull()
    expect(r.off).toEqual({ crew: { kind: 'shortcut', id: 'reject-approval' } })
    expect(l).toMatchObject({ chord: null, off: null })
    const [, q2] = resolveAppKeys([late, early], { 'refs:box:q': { key: 'y', alt: true, shift: true } }, 'mac', crew('mac'))
    expect(q2).toMatchObject({ chord: { key: 'y', alt: true, shift: true }, off: null })
  })
})

describe('an app key in the chat on screen', () => {
  it('opens the box on its chip with the arg, a second key of the box keeps it open, the same key again closes it', async () => {
    const { result } = await mountComposer()
    drawChip()
    const e = press('KeyQ')
    expect(e.defaultPrevented).toBe(true)
    expect(result.current.openSessionControl).toEqual({ key: KEY, slot: 'chat-1' })
    expect(peekSessionControlRequestForTest('dashboard:chat-1', KEY)).toMatchObject({ payload: { view: 'questions' }, via: 'key' })
    const opened = result.current.openSessionControl
    press('KeyL')
    expect(result.current.openSessionControl).toBe(opened)
    expect(peekSessionControlRequestForTest('dashboard:chat-1', KEY)).toMatchObject({ payload: { view: 'references' }, via: 'key' })
    press('KeyL')
    expect(result.current.openSessionControl).toBeNull()
    expect(peekSessionControlRequestForTest('dashboard:chat-1', KEY)).toBeNull()
  })

  it("takes only the person's own key: a dispatched chord opens nothing, hands nothing over and starts no insert window", async () => {
    const { result } = await mountComposer()
    drawChip()
    // The box's insert, for the chat and control the key is for.
    let insert: ((t: string) => ComposerInsertResult) | null = null
    function Probe() {
      insert = useInsertIntoComposer()
      return null
    }
    render(<SessionControlRequestScope sessionKey="dashboard:chat-1" control={KEY} insert={() => undefined}><Probe /></SessionControlRequestScope>)
    clock.t += INSERT_ACT_MS + 1
    trust.next = false
    expect(press('KeyQ').defaultPrevented).toBe(false)
    expect(result.current.openSessionControl).toBeNull()
    expect(peekSessionControlRequestForTest('dashboard:chat-1', KEY)).toBeNull()
    expect(insert!('Q4a')).toEqual({ ok: false, code: 'no_gesture' })
    trust.next = true
    expect(press('KeyQ').defaultPrevented).toBe(true)
    expect(result.current.openSessionControl).toEqual({ key: KEY, slot: 'chat-1' })
    expect(insert!('Q4a')).toEqual({ ok: true })
    // A scripted press of the key that opened it does not close it either.
    trust.next = false
    press('KeyQ')
    expect(result.current.openSessionControl).toEqual({ key: KEY, slot: 'chat-1' })
  })

  it('the key that closes a docked box from inside it hands focus back to the chip', async () => {
    const { result } = await mountComposer()
    const chip = drawChip()
    press('KeyQ')
    // The box as the host draws a docked one, with focus in the app's own field.
    const box = document.createElement('div')
    box.setAttribute('data-session-control-dock', KEY)
    const field = document.createElement('textarea')
    box.appendChild(field)
    document.body.appendChild(box)
    field.focus()
    press('KeyQ', field)
    expect(result.current.openSessionControl).toBeNull()
    expect(document.activeElement).toBe(chip)
  })

  it('a box opened another way stays open on its key, with the new arg', async () => {
    const { result } = await mountComposer()
    drawChip()
    press('KeyQ')
    act(() => { sendAppNav({ kind: 'open', slot: 'chat-1', appName: 'refs-app', target: { kind: 'sessionControl', id: 'questions' }, payload: { label: 'Q4a' }, via: 'link' }) })
    press('KeyQ')
    expect(result.current.openSessionControl).toEqual({ key: KEY, slot: 'chat-1' })
    expect(peekSessionControlRequestForTest('dashboard:chat-1', KEY)).toMatchObject({ payload: { view: 'questions' }, via: 'key' })
  })

  it('runs before a box that stops the keys typed in it, and passes on with no chip, in a terminal, or with shortcuts off', async () => {
    const { result } = await mountComposer()
    // No chip drawn: the key does nothing and is not claimed.
    expect(press('KeyQ').defaultPrevented).toBe(false)
    const chip = drawChip()
    const term = document.createElement('div')
    term.className = 'xterm'
    document.body.appendChild(term)
    expect(press('KeyQ', term).defaultPrevented).toBe(false)
    localStorage.setItem(SHORTCUTS_ENABLED_KEY, '0')
    expect(press('KeyQ').defaultPrevented).toBe(false)
    localStorage.removeItem(SHORTCUTS_ENABLED_KEY)
    expect(result.current.openSessionControl).toBeNull()
    // A field inside the popover, whose host stops every key but Escape.
    const box = document.createElement('div')
    box.addEventListener('keydown', ev => ev.stopPropagation())
    const field = document.createElement('textarea')
    box.appendChild(field)
    document.body.appendChild(box)
    press('KeyQ', field)
    expect(result.current.openSessionControl).toEqual({ key: KEY, slot: 'chat-1' })
    chip.remove()
  })

  it("a held key's repeats are claimed (nothing typed) but act once; under a modal dialog the key passes on", async () => {
    const { result } = await mountComposer()
    drawChip()
    press('KeyQ')
    const opened = result.current.openSessionControl
    const seq = peekSessionControlRequestForTest('dashboard:chat-1', KEY)?.seq
    for (let i = 0; i < 3; i++) expect(press('KeyQ', document.body, { repeat: true }).defaultPrevented).toBe(true)
    expect(result.current.openSessionControl).toBe(opened)
    expect(peekSessionControlRequestForTest('dashboard:chat-1', KEY)?.seq).toBe(seq)
    const sheet = document.createElement('div')
    sheet.setAttribute('aria-modal', 'true')
    document.body.appendChild(sheet)
    expect(press('KeyQ').defaultPrevented).toBe(false)
    expect(result.current.openSessionControl).toBe(opened)
    sheet.remove()
    press('KeyQ')
    expect(result.current.openSessionControl).toBeNull()
  })

  it('a key changed in Settings applies at once; a cleared one does nothing', async () => {
    const { result } = await mountComposer()
    drawChip()
    act(() => { setAppKeyBinding(`${KEY}:questions`, { key: 'y', alt: true, shift: true }) })
    expect(press('KeyQ').defaultPrevented).toBe(false)
    press('KeyY')
    expect(result.current.openSessionControl).toEqual({ key: KEY, slot: 'chat-1' })
    act(() => { setAppKeyBinding(`${KEY}:references`, null) })
    expect(press('KeyL').defaultPrevented).toBe(false)
  })

  it("the chip's hover names its first live key", async () => {
    const { result } = await mountComposer()
    const chips = renderHook(() => useSessionControlChips({
      sessionControls: result.current.sessionControls, openSessionControl: null, activeSlot: 'chat-1',
      sessionControlStatuses: {}, appKeys: result.current.appKeys,
    })).result.current
    expect(chips[0].shortcut?.aria).toBe('Alt+Shift+Q')
  })
})

describe('keepOpen: a key pressed again and again on the open box', () => {
  const NEXT = { id: 'next', label: 'Next question', default: 'Alt+Shift+Y', arg: { go: 'next' }, keepOpen: true }
  const mountWithNext = () => {
    mockApps.mockResolvedValue([{ ...refsApp, manifest: { ...refsApp.manifest, contributes: { sessionControls: [
      { ...refsApp.manifest.contributes.sessionControls[0], keys: [KEYS[0], NEXT] },
    ] } } }])
    return mountComposer()
  }
  const seq = () => peekSessionControlRequestForTest('dashboard:chat-1', KEY)?.seq

  it('reads keepOpen as the install check holds it: only the JSON true', () => {
    expect(parseDeclaredKeys([
      { id: 'a', label: 'A', keepOpen: true },
      { id: 'b', label: 'B', keepOpen: 'true' },
      { id: 'c', label: 'C', keepOpen: 1 },
      { id: 'd', label: 'D' },
    ]).map(k => k.keepOpen)).toEqual([true, false, false, false])
  })

  it('opens a closed box, then hands the open box its arg again as a new request, and never closes it', async () => {
    const { result } = await mountWithNext()
    drawChip()
    expect(press('KeyY').defaultPrevented).toBe(true)
    expect(result.current.openSessionControl).toEqual({ key: KEY, slot: 'chat-1' })
    const opened = result.current.openSessionControl
    const first = seq()!
    expect(peekSessionControlRequestForTest('dashboard:chat-1', KEY)).toMatchObject({ payload: { go: 'next' }, via: 'key' })
    for (let i = 1; i <= 3; i++) {
      expect(press('KeyY').defaultPrevented).toBe(true)
      // The same box, never remounted, with a request it can tell apart.
      expect(result.current.openSessionControl).toBe(opened)
      expect(seq()).toBe(first + i)
      expect(peekSessionControlRequestForTest('dashboard:chat-1', KEY)).toMatchObject({ payload: { go: 'next' }, via: 'key' })
    }
  })

  it('leaves the default toggle as it was: the key without keepOpen still closes the box it opened', async () => {
    const { result } = await mountWithNext()
    drawChip()
    press('KeyQ')
    expect(result.current.openSessionControl).toEqual({ key: KEY, slot: 'chat-1' })
    press('KeyQ')
    expect(result.current.openSessionControl).toBeNull()
    // Opened by the keepOpen key, the box takes the toggle key as another open,
    // and that key's next press closes it.
    press('KeyY')
    press('KeyQ')
    expect(result.current.openSessionControl).toEqual({ key: KEY, slot: 'chat-1' })
    expect(peekSessionControlRequestForTest('dashboard:chat-1', KEY)).toMatchObject({ payload: { view: 'questions' } })
    press('KeyQ')
    expect(result.current.openSessionControl).toBeNull()
  })

  it('a box opened another way takes the keepOpen key as a new request and stays open', async () => {
    const { result } = await mountWithNext()
    drawChip()
    act(() => { sendAppNav({ kind: 'open', slot: 'chat-1', appName: 'refs-app', target: { kind: 'sessionControl', id: 'questions' }, payload: { label: 'Q4a' }, via: 'link' }) })
    const before = seq()!
    press('KeyY')
    press('KeyY')
    expect(result.current.openSessionControl).toEqual({ key: KEY, slot: 'chat-1' })
    expect(seq()).toBe(before + 2)
    expect(peekSessionControlRequestForTest('dashboard:chat-1', KEY)).toMatchObject({ payload: { go: 'next' }, via: 'key' })
  })

  it("a held keepOpen key's repeats are claimed but hand nothing over", async () => {
    const { result } = await mountWithNext()
    drawChip()
    press('KeyY')
    const opened = result.current.openSessionControl
    const first = seq()
    for (let i = 0; i < 3; i++) expect(press('KeyY', document.body, { repeat: true }).defaultPrevented).toBe(true)
    expect(result.current.openSessionControl).toBe(opened)
    expect(seq()).toBe(first)
  })

  it('the box reads each press through useSessionControlRequest as a request it has not handled', async () => {
    await mountWithNext()
    drawChip()
    const handled: number[] = []
    function Box() {
      const req = useSessionControlRequest()
      // Each request is a new object, so this runs once per request.
      useEffect(() => { if (req) handled.push(req.seq) }, [req])
      return null
    }
    render(<SessionControlRequestScope sessionKey="dashboard:chat-1" control={KEY}><Box /></SessionControlRequestScope>)
    press('KeyY')
    press('KeyY')
    press('KeyY', document.body, { repeat: true })
    press('KeyY')
    expect(handled).toHaveLength(3)
    expect(new Set(handled).size).toBe(3)
  })

  it("restarts a lapsed insert window on the person's press of the keepOpen key, never on a dispatched one", async () => {
    const { result } = await mountWithNext()
    drawChip()
    let insert: ((t: string) => ComposerInsertResult) | null = null
    function Probe() {
      insert = useInsertIntoComposer()
      return null
    }
    render(<SessionControlRequestScope sessionKey="dashboard:chat-1" control={KEY} insert={() => undefined}><Probe /></SessionControlRequestScope>)
    press('KeyY')
    const opened = result.current.openSessionControl
    clock.t += INSERT_ACT_MS + 1
    expect(insert!('Q4a')).toEqual({ ok: false, code: 'no_gesture' })
    press('KeyY')
    expect(insert!('Q4a')).toEqual({ ok: true })
    clock.t += INSERT_ACT_MS + 1
    trust.next = false
    const before = seq()
    expect(press('KeyY').defaultPrevented).toBe(false)
    expect(seq()).toBe(before)
    expect(insert!('Q4a')).toEqual({ ok: false, code: 'no_gesture' })
    expect(result.current.openSessionControl).toBe(opened)
  })
})

describe('Settings → Shortcuts → Apps', () => {
  it('lists each app key with its keys, names the holder of a default that is off, and Clear stores the clearing', async () => {
    const clash = { id: 'reject', label: 'Reject', default: 'Alt+Shift+R' }
    mockApps.mockResolvedValue([{ ...refsApp, manifest: { ...refsApp.manifest, contributes: { sessionControls: [
      { ...refsApp.manifest.contributes.sessionControls[0], keys: [...KEYS, clash] },
    ] } } }])
    renderWithProviders(<ShortcutsPanel />)
    await waitFor(() => expect(screen.getAllByTestId('app-key-row')).toHaveLength(3))
    const [questions, , reject] = screen.getAllByTestId('app-key-row')
    expect(within(questions).getByText('Sample Notes · Open Questions')).toBeTruthy()
    expect(within(reject).getByText(/so it is off/)).toBeTruthy()
    expect(within(reject).queryByRole('button', { name: /clear/i })).toBeNull()
    fireEvent.click(within(questions).getByRole('button', { name: /clear/i }))
    expect(loadAppKeyOverrides()).toEqual({ [`${KEY}:questions`]: null })
    await waitFor(() => expect(within(screen.getAllByTestId('app-key-row')[0]).queryByRole('button', { name: /clear/i })).toBeNull())
  })
})

describe('the Settings recorder', () => {
  it("refuses a key Crew or another app key holds and keeps listening; stores a free one; Escape keeps the old", async () => {
    const { result: composer } = await mountComposer()
    const { result } = renderHook(() => useAppKeyRecorder(composer.current.appKeys))
    const id = `${KEY}:references`
    act(() => { result.current.startRecording(id) })
    // A browser sends each held modifier's own keydown before the letter's.
    press('AltLeft', document.body, { key: 'Alt', shiftKey: false })
    press('ShiftLeft', document.body, { key: 'Shift' })
    press('MetaLeft', document.body, { key: 'Meta', altKey: false, shiftKey: false, metaKey: true })
    // A numpad key is outside the grammar, and would never fire from the numpad.
    press('Numpad5', document.body, { key: '5' })
    expect(result.current.recordingId).toBe(id)
    expect(result.current.refused).toBeNull()
    expect(loadAppKeyOverrides()).toEqual({})
    press('KeyR')
    expect(result.current.refused?.holder).toEqual({ crew: { kind: 'shortcut', id: 'reject-approval' } })
    expect(result.current.recordingId).toBe(id)
    press('KeyQ')
    expect(result.current.refused?.holder && 'app' in result.current.refused.holder && result.current.refused.holder.app.id).toBe(`${KEY}:questions`)
    expect(loadAppKeyOverrides()).toEqual({})
    press('KeyJ')
    expect(result.current.recordingId).toBeNull()
    expect(loadAppKeyOverrides()).toEqual({ [id]: { key: 'j', alt: true, shift: true } })
    act(() => { result.current.startRecording(id) })
    press('Escape', document.body, { key: 'Escape', altKey: false, shiftKey: false })
    expect(result.current.recordingId).toBeNull()
    expect(JSON.parse(localStorage.getItem(APP_SESSION_KEYS_KEY)!)).toEqual({ [id]: { key: 'j', alt: true, shift: true } })
  })
})
