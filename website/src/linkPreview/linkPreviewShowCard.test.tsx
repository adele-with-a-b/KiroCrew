/**
 * App Kit level 35: a session control shows its own app's card at one of its
 * labels, on the person's act on the control (`useSessionControlShowCard`).
 * The hook reads the ask, the layer tests the refusals in their order and takes
 * the act last, the label is shown through the click's own path, and that show's
 * card may enter the answering mode once with no press in it.
 */
import { describe, it, expect, afterEach, beforeEach, vi } from 'vitest'

// jsdom marks every event it is handed as untrusted; a test says which ones
// stand in for the person's own.
const trust = vi.hoisted(() => ({ next: true }))
vi.mock('../components/trustedClick', () => ({ isTrustedClick: () => trust.next, isTrustedKey: () => trust.next, isTrustedEvent: () => trust.next }))
const listApps = vi.fn()
vi.mock('../api/client', () => ({ api: { listApps: () => listApps() } }))

import { createElement } from 'react'
import { render, renderHook, waitFor, act, fireEvent } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import MarkdownRenderer from '../components/MarkdownRenderer'
import { hasTextPatterns, resetTextPatternsForTest, setTextPatternWorkerFactoryForTest } from './textPatterns'
import { scanTexts, type FromWorker, type ToWorker } from './textPatternScan'
import { onLinkPreviewNav, type JumpOutcome, type LinkPreviewNav } from './linkPreviewNav'
import { setAnswersPage } from './answering/answersPage'
import { framesIn, fromFrame, installFrameWindows, sentTo } from '../test/LinkPreviewFramesTestUtils'
import {
  INSERT_ACT_MS,
  SessionControlRequestScope,
  clearSessionControlRequest,
  insertActClock,
  noteSessionControlAct,
  useInsertIntoComposer,
  useSessionControlShowCard,
  type SessionControlShowCardResult,
} from '../app-sdk/sessionControlRequest'

installFrameWindows()

const SLOT = 'chat-7-1789049480'
const SESSION = `dashboard:${SLOT}`
const CONTROL = 'cards-app:box'
const TS = '2026-11-21T20:40:12.345Z'
const MID = 'm_3f9c'
const LABEL = { message: { ts: TS, id: MID }, text: '[R4]' }

/** An installed app whose provider owns labels like `[R4]`, with a session control. */
function app(opts: { name?: string; pattern?: string; sessionKey?: boolean; answering?: boolean } = {}) {
  const { name = 'cards-app', pattern = '\\[R\\d+\\]', sessionKey = true, answering = false } = opts
  const lp = { id: 'cards', entry: 'dist/lp.mjs', hosts: [], textPatterns: [{ id: 'label', pattern }], sessionKey: true, ...(answering ? { answering: true } : {}) }
  return {
    name,
    enabled: true,
    manifest: { contributes: { linkPreviews: [lp] } },
    linkPreviewGrant: { hosts: [], textPatterns: ['label::' + pattern], sessionKey, ...(answering ? { answering: true } : {}) },
  }
}
/** Another installed app, whose provider owns labels like `[X1]`. */
const otherApp = () => app({ name: 'other-app', pattern: '\\[X\\d+\\]' })

/** The scan worker, run in this thread on a microtask (vitest has no `Worker`). */
function worker() {
  const w = {
    onmessage: null as ((e: MessageEvent<FromWorker>) => void) | null,
    terminate() {},
    postMessage(msg: ToWorker) {
      const hits = scanTexts(msg.patterns, msg.texts, () => {}, () => {})
      queueMicrotask(() => w.onmessage?.({ data: { type: 'done', batch: msg.batch, hits, rejected: [] } } as MessageEvent<FromWorker>))
    },
  }
  return w
}

const settle = async () => { await act(async () => { for (let i = 0; i < 6; i++) await Promise.resolve() }) }
const mint = vi.fn(async (appName: string) => ({ frame: `/app-frame/${appName}/lp/f/tok`, capability: 'cap', ttl: 3600 }))

type Show = NonNullable<ReturnType<typeof useSessionControlShowCard>>
interface Held { show: Show | null; insert: ReturnType<typeof useInsertIntoComposer> }
const held: Held = { show: null, insert: null }
/** The app's box: it hands out the hooks its scope gives it. */
function Box({ into }: { into: Held }) {
  const show = useSessionControlShowCard()
  const insert = useInsertIntoComposer()
  into.show = show
  into.insert = insert
  return null
}

/** The layer with `apps`, one chat message holding `[R4]` and `[X1]`, and the
 *  app's box open for `control` in `sessionKey`. The spans, by their text. */
async function mount(apps: unknown[], box: { sessionKey?: string; control?: string; insert?: boolean } = {}) {
  listApps.mockResolvedValue(apps)
  const mod = await import('./LinkPreviewLayer')
  mod.setLinkPreviewMintForTest(mint)
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(createElement(QueryClientProvider, { client: qc }, createElement(mod.default)))
  await waitFor(() => expect(hasTextPatterns()).toBe(true), { timeout: 5000 })
  const { container } = render(<MarkdownRenderer textPreviews content="see [R4] and [X1] here" previewSlot={SLOT} messageTs={TS} previewMid={MID} />)
  await settle()
  const spans = new Map<string, HTMLElement>()
  for (const span of container.querySelectorAll<HTMLElement>('[data-link-preview-text]')) spans.set(span.textContent ?? '', span)
  render(
    <SessionControlRequestScope sessionKey={box.sessionKey ?? SESSION} control={box.control ?? CONTROL} insert={box.insert ? () => undefined : undefined}>
      <Box into={held} />
    </SessionControlRequestScope>,
  )
  return spans
}

/** Let the frames created so far load and answer ready. */
async function ready() {
  await act(async () => { await vi.advanceTimersByTimeAsync(0) })
  for (const f of framesIn()) fromFrame(f, 'ready')
  await act(async () => { await vi.advanceTimersByTimeAsync(50) })
  return framesIn()
}
const shows = (f: HTMLIFrameElement) => sentTo(f).filter((m) => m.type === 'show')
const answered = (f: HTMLIFrameElement) => sentTo(f).filter((m) => m.type === 'answered').map((m) => (m.ok === true ? true : m.reason))
/** A message from `frame` answering its latest show. */
function ask(frame: HTMLIFrameElement, type: string, data: Record<string, unknown>) {
  fromFrame(frame, type, { invocation: shows(frame).at(-1)?.invocation ?? 0, ...data })
}
/** The card opens, pins itself and asks for the answering mode; no press is made in it. */
async function pinAndEnter(frame: HTMLIFrameElement, request: number) {
  fromFrame(frame, 'open')
  await act(async () => { ask(frame, 'pin', { pinned: true }) })
  await act(async () => { ask(frame, 'answering', { op: 'enter', request, place: 'Q4a', keys: [], buttons: [] }) })
}
/** The person's act on the control: the chip's click, its key, a key or click in the box. */
const personActs = (sessionKey = SESSION, control = CONTROL) => noteSessionControlAct(sessionKey, control)
/** Call the hook and let what it started settle; how it answered, or 'pending'. */
async function call(label: unknown = LABEL): Promise<SessionControlShowCardResult | 'pending'> {
  let result: SessionControlShowCardResult | 'pending' = 'pending'
  void held.show!(label as Parameters<Show>[0]).then((r) => { result = r })
  await ready()
  await settle()
  return result
}

/** The card leaves the answering mode it started. */
const leaveMode = (frame: HTMLIFrameElement) => act(async () => { ask(frame, 'answering', { op: 'leave' }) })

const clock = { t: 1_000 }
let heard: LinkPreviewNav[] = []
/** Each jump the chat was asked for, to answer as the chat page would. */
let jumps: Array<(o: JumpOutcome) => void> = []
let unsub = () => {}
let clearPage = () => {}
let boxes: { mockRestore: () => void } | null = null
beforeEach(() => {
  vi.useFakeTimers({ shouldAdvanceTime: true })
  // jsdom lays nothing out: an element drawn in the chat has a box.
  boxes = vi.spyOn(Element.prototype, 'getClientRects').mockReturnValue([{}] as unknown as DOMRectList)
  setTextPatternWorkerFactoryForTest(worker)
  // Forward, never back: an act an earlier case noted is long past here.
  clock.t += 10 * INSERT_ACT_MS
  insertActClock.now = () => clock.t
  trust.next = true
  held.show = null
  held.insert = null
  heard = []
  jumps = []
  unsub = onLinkPreviewNav((req) => {
    heard.push(req)
    if (req.kind === 'jump' && req.onDone) jumps.push(req.onDone)
    return true
  })
  clearPage = setAnswersPage({ slot: SLOT, chatTitle: 'garden-log', send: async () => ({ kind: 'sent' }) })
})
afterEach(async () => {
  // A jump left unanswered would hold the next test's steps behind it.
  for (const done of jumps) done('replaced')
  boxes?.mockRestore()
  unsub()
  clearPage()
  clearSessionControlRequest(SESSION, CONTROL)
  ;(await import('./LinkPreviewLayer')).setLinkPreviewMintForTest()
  setTextPatternWorkerFactoryForTest()
  resetTextPatternsForTest()
  listApps.mockReset()
  mint.mockClear()
  insertActClock.now = () => performance.now()
  Reflect.deleteProperty(navigator, 'userActivation')
  document.body.replaceChildren()
  vi.useRealTimers()
})

describe('useSessionControlShowCard: the card is shown as a click shows it', () => {
  it('is null outside a session control', () => {
    const { result } = renderHook(() => useSessionControlShowCard())
    expect(result.current).toBeNull()
  })

  it('shows its own app\'s card at a label in view, told it was a click, and scrolls nothing', async () => {
    await mount([app(), otherApp()])
    personActs()
    expect(await call()).toEqual({ ok: true })
    const [frame] = framesIn()
    expect(shows(frame)).toEqual([expect.objectContaining({ text: '[R4]', trigger: 'click', sessionKey: SESSION, message: { ts: TS, id: MID } })])
    expect(heard.filter((r) => r.kind === 'jump')).toEqual([])
  })

  it('that show\'s card enters the answering mode once with no press in it', async () => {
    await mount([app({ answering: true })])
    personActs()
    expect(await call()).toEqual({ ok: true })
    const [frame] = framesIn()
    await pinAndEnter(frame, 1)
    expect(answered(frame)).toEqual([true])
    // The card leaves the mode; its second enter has no grant left.
    await leaveMode(frame)
    await act(async () => { ask(frame, 'answering', { op: 'enter', request: 2, place: 'Q4a', keys: [], buttons: [] }) })
    expect(answered(frame)).toEqual([true, 'no_click'])
  })

  it('the card of a label the person clicked still needs a press in it to enter the mode', async () => {
    const spans = await mount([app({ answering: true })])
    const span = spans.get('[R4]')!
    fireEvent.pointerDown(span, { pointerType: 'mouse' })
    fireEvent.click(span)
    const [frame] = await ready()
    expect(shows(frame)).toEqual([expect.objectContaining({ trigger: 'click' })])
    await pinAndEnter(frame, 1)
    expect(answered(frame)).toEqual(['no_click'])
  })

  it('a label out of view is jumped to from the view, and the jump\'s refusal is the answer', async () => {
    await mount([app()])
    personActs()
    const far = { message: { ts: '2026-11-20T08:00:00.000Z' }, text: '[R9]' }
    let result: SessionControlShowCardResult | null = null
    void held.show!(far).then((r) => { result = r })
    await settle()
    expect(heard).toEqual([expect.objectContaining({ kind: 'jump', slot: SLOT, target: far.message, from: 'view' })])
    expect(result).toBeNull()
    jumps.at(-1)?.('load_failed')
    await settle()
    expect(result).toEqual({ ok: false, reason: 'load_failed' })
    // The chat has no such message: the same word as a label that is nobody's.
    personActs()
    void held.show!(far).then((r) => { result = r })
    await settle()
    jumps.at(-1)?.('not_found')
    await settle()
    expect(result).toEqual({ ok: false, reason: 'not_found' })
    expect(framesIn()).toEqual([])
  })

  it('a newer call replaces one still on its way', async () => {
    await mount([app()])
    const far = { message: { ts: '2026-11-20T08:00:00.000Z' }, text: '[R9]' }
    let first: SessionControlShowCardResult | null = null
    personActs()
    void held.show!(far).then((r) => { first = r })
    await settle()
    expect(first).toBeNull()
    personActs()
    void held.show!({ message: { ts: '2026-11-20T09:00:00.000Z' }, text: '[R8]' })
    await settle()
    expect(first).toEqual({ ok: false, reason: 'replaced' })
  })

  it('the person\'s own click on a label replaces one still on its way', async () => {
    const spans = await mount([app()])
    const far = { message: { ts: '2026-11-20T08:00:00.000Z' }, text: '[R9]' }
    let asked: SessionControlShowCardResult | null = null
    personActs()
    void held.show!(far).then((r) => { asked = r })
    await settle()
    const span = spans.get('[R4]')!
    fireEvent.pointerDown(span, { pointerType: 'mouse' })
    fireEvent.click(span)
    await settle()
    expect(asked).toEqual({ ok: false, reason: 'replaced' })
  })

  it('the person\'s own click on a label replaces a call still waiting on the worker, and their card stays', async () => {
    const spans = await mount([app()])
    const far = { message: { ts: '2026-11-20T08:00:00.000Z' }, text: '[R9]' }
    let asked: SessionControlShowCardResult | null = null
    personActs()
    void held.show!(far).then((r) => { asked = r })
    // No turn has passed: the worker has not said whose `[R9]` is.
    const span = spans.get('[R4]')!
    fireEvent.pointerDown(span, { pointerType: 'mouse' })
    fireEvent.click(span)
    const [frame] = await ready()
    await settle()
    expect(asked).toEqual({ ok: false, reason: 'replaced' })
    expect(heard.filter((r) => r.kind === 'jump')).toEqual([])
    expect(framesIn()).toEqual([frame])
    expect(shows(frame)).toEqual([expect.objectContaining({ text: '[R4]', trigger: 'click' })])
  })

  it('Escape replaces a call still waiting on the worker, and the act is not spent', async () => {
    await mount([app()])
    const far = { message: { ts: '2026-11-20T08:00:00.000Z' }, text: '[R9]' }
    let asked: SessionControlShowCardResult | null = null
    personActs()
    void held.show!(far).then((r) => { asked = r })
    fireEvent.keyDown(document.body, { key: 'Escape' })
    await settle()
    expect(asked).toEqual({ ok: false, reason: 'replaced' })
    expect(heard.filter((r) => r.kind === 'jump')).toEqual([])
    expect(framesIn()).toEqual([])
    // The act is still the person's to use: the next call shows on it.
    expect(await call()).toEqual({ ok: true })
  })

  it('the page losing focus replaces a call still waiting on the worker', async () => {
    await mount([app()])
    const far = { message: { ts: '2026-11-20T08:00:00.000Z' }, text: '[R9]' }
    let asked: SessionControlShowCardResult | null = null
    personActs()
    void held.show!(far).then((r) => { asked = r })
    // The blur is read on a timer; run it with no turn for the worker between.
    act(() => {
      window.dispatchEvent(new Event('blur'))
      vi.advanceTimersByTime(0)
    })
    await settle()
    expect(asked).toEqual({ ok: false, reason: 'replaced' })
    expect(heard.filter((r) => r.kind === 'jump')).toEqual([])
    expect(framesIn()).toEqual([])
  })

  it('two calls waiting on the worker together are told oldest first: the older takes the act, the newer finds none', async () => {
    await mount([app()])
    const far = { message: { ts: '2026-11-20T08:00:00.000Z' }, text: '[R9]' }
    let first: SessionControlShowCardResult | null = null
    let second: SessionControlShowCardResult | null = null
    personActs()
    void held.show!(far).then((r) => { first = r })
    void held.show!({ message: { ts: '2026-11-20T09:00:00.000Z' }, text: '[R8]' }).then((r) => { second = r })
    await settle()
    // The older is on its way to its label; it did not replace the newer.
    expect(heard).toEqual([expect.objectContaining({ kind: 'jump', slot: SLOT, target: far.message, from: 'view' })])
    expect(first).toBeNull()
    expect(second).toEqual({ ok: false, reason: 'no_click' })
  })
})

describe('useSessionControlShowCard: the refusals, in their order', () => {
  it('not_found: an unusable message or text, another app\'s label, no app\'s label', async () => {
    await mount([app(), otherApp()])
    for (const bad of [
      null,
      { text: '[R4]' },
      { message: { ts: 4 }, text: '[R4]' },
      { message: { ts: TS }, text: '' },
      { message: { ts: TS }, text: 4 },
      { message: { ts: TS }, text: '[R4]' + 'x'.repeat(125) },
      { message: { ts: TS, id: MID }, text: '[X1]' },
      { message: { ts: TS, id: MID }, text: 'see' },
    ]) {
      personActs()
      expect(await call(bad)).toEqual({ ok: false, reason: 'not_found' })
    }
    expect(framesIn()).toEqual([])
    expect(heard).toEqual([])
  })

  it('another app\'s label reads not_found before anything is told about this app\'s grant or the chat', async () => {
    // Not granted, not on screen, and no act: still the one word.
    clearPage()
    await mount([app({ sessionKey: false }), otherApp()])
    expect(await call({ message: { ts: TS, id: MID }, text: '[X1]' })).toEqual({ ok: false, reason: 'not_found' })
  })

  it('not_granted: the owner did not approve the chat for this app\'s provider', async () => {
    clearPage()
    await mount([app({ sessionKey: false })])
    expect(await call()).toEqual({ ok: false, reason: 'not_granted' })
    expect(framesIn()).toEqual([])
  })

  it('not_on_screen: the control\'s chat is not the one drawn', async () => {
    clearPage()
    await mount([app()])
    personActs()
    expect(await call()).toEqual({ ok: false, reason: 'not_on_screen' })
    clearPage = setAnswersPage({ slot: 'chat-8', chatTitle: 'other', send: async () => ({ kind: 'sent' }) })
    expect(await call()).toEqual({ ok: false, reason: 'not_on_screen' })
    // Neither refusal spent the act: the chat drawn again, the same act shows the card.
    clearPage()
    clearPage = setAnswersPage({ slot: SLOT, chatTitle: 'garden-log', send: async () => ({ kind: 'sent' }) })
    expect(await call()).toEqual({ ok: true })
  })

  it('busy: an answering mode is on in this chat, and the act is not spent on it', async () => {
    await mount([app({ answering: true })])
    personActs()
    expect(await call()).toEqual({ ok: true })
    const [frame] = framesIn()
    await pinAndEnter(frame, 1)
    expect(answered(frame)).toEqual([true])
    personActs()
    expect(await call()).toEqual({ ok: false, reason: 'busy' })
    // The mode ends; the act the busy call left is still good.
    await leaveMode(frame)
    expect(await call()).toEqual({ ok: true })
  })

  it('no_click: no act of the person, an act too long ago, or an act already spent', async () => {
    await mount([app()])
    expect(await call()).toEqual({ ok: false, reason: 'no_click' })
    personActs()
    clock.t += INSERT_ACT_MS + 1
    expect(await call()).toEqual({ ok: false, reason: 'no_click' })
    personActs()
    clock.t += INSERT_ACT_MS
    expect(await call()).toEqual({ ok: true })
    // One call per act: the second needs a new one.
    expect(await call()).toEqual({ ok: false, reason: 'no_click' })
    personActs()
    expect(await call()).toEqual({ ok: true })
  })

  it('an act on another control, or in another chat, is not this control\'s', async () => {
    await mount([app()])
    personActs(SESSION, 'cards-app:other')
    personActs('dashboard:chat-8', CONTROL)
    expect(await call()).toEqual({ ok: false, reason: 'no_click' })
    expect(framesIn()).toEqual([])
  })

  it('a show does not spend the insert\'s window, nor an insert the show\'s act', async () => {
    await mount([app()], { insert: true })
    personActs()
    expect(held.insert!('Q4a agreed')).toEqual({ ok: true })
    expect(await call()).toEqual({ ok: true })
    expect(held.insert!('Q4b agreed')).toEqual({ ok: true })
  })

  it('load_failed: the card\'s frame failed to load', async () => {
    await mount([app()])
    personActs()
    let result: SessionControlShowCardResult | null = null
    void held.show!(LABEL).then((r) => { result = r })
    await act(async () => { await vi.advanceTimersByTimeAsync(0) })
    await act(async () => { for (const f of framesIn()) fromFrame(f, 'failed', { message: 'boom' }) })
    await settle()
    expect(result).toEqual({ ok: false, reason: 'load_failed' })
  })
})

describe('a label takes the person\'s own click and tap only', () => {
  it('a click or a tap a script made opens no card and makes no grant', async () => {
    const spans = await mount([app()])
    const span = spans.get('[R4]')!
    trust.next = false
    fireEvent.pointerDown(span, { pointerType: 'mouse' })
    fireEvent.click(span)
    fireEvent.pointerDown(span, { pointerType: 'touch' })
    fireEvent.pointerUp(span, { pointerType: 'touch' })
    await act(async () => { await vi.advanceTimersByTimeAsync(50) })
    expect(framesIn()).toEqual([])
    // The person's own click still opens it.
    trust.next = true
    fireEvent.pointerDown(span, { pointerType: 'mouse' })
    fireEvent.click(span)
    const [frame] = await ready()
    expect(shows(frame)).toEqual([expect.objectContaining({ text: '[R4]', trigger: 'click' })])
  })
})
