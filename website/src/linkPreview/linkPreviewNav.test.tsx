import { describe, it, expect, afterEach, beforeEach, vi } from 'vitest'
import { createElement } from 'react'
import { render, waitFor, act, fireEvent } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import MarkdownRenderer from '../components/MarkdownRenderer'
import { APP_FRAME_TAG } from '../appFrame/frameProtocol'
import { hasTextPatterns, resetTextPatternsForTest, setTextPatternWorkerFactoryForTest } from './textPatterns'
import { scanTexts, type FromWorker, type ToWorker } from './textPatternScan'
import { readFrameMessage } from './linkPreviewProtocol'
import { CLICK_GRANT_MS, READY_TIMEOUT_MS } from './linkPreviewFrames'
import { onLinkPreviewNav, type LinkPreviewNav } from './linkPreviewNav'
import { GAP } from './linkPreviewPlace'
import { setAnswersPage } from './answering/answersPage'
import { framesIn, fromFrame, installFrameWindows, sentTo } from '../test/LinkPreviewFramesTestUtils'

installFrameWindows()

const listApps = vi.fn()
vi.mock('../api/client', () => ({ api: { listApps: () => listApps() } }))
// jsdom marks every event it is handed as untrusted, and a label's click and tap
// take the person's own only: a test's click stands in a real one.
vi.mock('../components/trustedClick', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../components/trustedClick')>()),
  isTrustedEvent: () => true,
}))

const LABEL = { id: 'label', pattern: '\\[R\\d+\\]' }
const SLOT = 'chat-7-1789049480'
const TS = '2026-11-21T20:40:12.345Z'
const MID = 'm_3f9c'

function app(sessionKey: boolean, granted = sessionKey) {
  const lp = { id: 'cards', entry: 'dist/lp.mjs', hosts: [], textPatterns: [LABEL], ...(sessionKey ? { sessionKey: true } : {}) }
  return {
    name: 'refs-app',
    enabled: true,
    manifest: { contributes: { linkPreviews: [lp], panelTabs: [{ id: 'questions', title: 'Questions', entry: 'dist/tab.mjs' }] } },
    linkPreviewGrant: { hosts: [], textPatterns: ['label::' + LABEL.pattern], sessionKey: granted },
  }
}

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

/** The layer, an approved app, and one chat message with a `[R4]` span in it. */
async function mount(apps: unknown[], props: { previewSlot?: string; messageTs?: string; previewMid?: string } = { previewSlot: SLOT, messageTs: TS, previewMid: MID }) {
  listApps.mockResolvedValue(apps)
  const mod = await import('./LinkPreviewLayer')
  mod.setLinkPreviewMintForTest(mint)
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(createElement(QueryClientProvider, { client: qc }, createElement(mod.default)))
  await waitFor(() => expect(hasTextPatterns()).toBe(true), { timeout: 5000 })
  const { container } = render(<MarkdownRenderer textPreviews content="see [R4] here" {...props} />)
  await settle()
  const span = container.querySelector('[data-link-preview-text]') as HTMLElement
  if (!span) throw new Error('no span')
  return span
}

/** Let a frame created for `span` load and answer ready. */
async function ready() {
  await act(async () => { await vi.advanceTimersByTimeAsync(0) })
  for (const f of framesIn()) fromFrame(f, 'ready')
  await act(async () => { await vi.advanceTimersByTimeAsync(50) })
  const [frame] = framesIn()
  return frame
}
const shows = (f: HTMLIFrameElement) => sentTo(f).filter((m) => m.type === 'show')
/** A message from `frame` answering its latest show (or `invocation`). */
function ask(frame: HTMLIFrameElement, type: string, data: Record<string, unknown>) {
  const last = shows(frame).at(-1)
  fromFrame(frame, type, { invocation: last?.invocation ?? 0, ...data })
}

let heard: LinkPreviewNav[] = []
let unsub = () => {}
beforeEach(() => {
  vi.useFakeTimers({ shouldAdvanceTime: true })
  setTextPatternWorkerFactoryForTest(worker)
  heard = []
  unsub = onLinkPreviewNav((req) => { heard.push(req); return true })
})
afterEach(async () => {
  unsub()
  ;(await import('./LinkPreviewLayer')).setLinkPreviewMintForTest()
  setTextPatternWorkerFactoryForTest()
  resetTextPatternsForTest()
  listApps.mockReset()
  mint.mockClear()
  document.body.replaceChildren()
  vi.useRealTimers()
})

describe('link-preview cards: a click opens one', () => {
  it('a mouse click on a span shows its card at once, told it was a click', async () => {
    const span = await mount([app(false)])
    fireEvent.pointerDown(span, { pointerType: 'mouse' })
    fireEvent.click(span)
    const frame = await ready()
    expect(shows(frame)).toEqual([expect.objectContaining({ text: '[R4]', trigger: 'click' })])
  })

  it('a click on a span whose hover card is already up tells the app again, as a click', async () => {
    const span = await mount([app(false)])
    fireEvent.pointerOver(span)
    await act(async () => { await vi.advanceTimersByTimeAsync(0) })
    const frame = await ready()
    await act(async () => { await vi.advanceTimersByTimeAsync(400) })
    expect(shows(frame).map((m) => m.trigger)).toEqual(['hover'])
    fireEvent.pointerDown(span, { pointerType: 'mouse' })
    fireEvent.click(span)
    await act(async () => { await vi.advanceTimersByTimeAsync(50) })
    expect(shows(frame).map((m) => m.trigger)).toEqual(['hover', 'click'])
    expect(sentTo(frame).some((m) => m.type === 'leave')).toBe(false)
  })

  it('a modified click, a non-primary button, or a drag that selected the span opens nothing', async () => {
    const span = await mount([app(false)])
    fireEvent.click(span, { metaKey: true })
    fireEvent.click(span, { button: 1 })
    const sel = window.getSelection()
    sel?.selectAllChildren(span.parentElement as HTMLElement)
    fireEvent.click(span)
    sel?.removeAllRanges()
    await act(async () => { await vi.advanceTimersByTimeAsync(50) })
    expect(framesIn()).toEqual([])
  })
})

describe('link-preview cards: which message the span is in', () => {
  it('an app approved for sessionKey is told the chat and the message', async () => {
    const span = await mount([app(true)])
    fireEvent.click(span)
    const frame = await ready()
    expect(shows(frame)[0]).toMatchObject({ sessionKey: `dashboard:${SLOT}`, message: { ts: TS, id: MID } })
  })

  it('an app not approved for it is told neither', async () => {
    for (const a of [app(false), app(true, false)]) {
      const span = await mount([a])
      fireEvent.click(span)
      const frame = await ready()
      expect(shows(frame)[0]).not.toHaveProperty('message')
      expect(shows(frame)[0]).not.toHaveProperty('sessionKey')
      document.body.replaceChildren()
      resetTextPatternsForTest()
    }
  })

  it('a row with no mid sends its ts alone; a host that named no local slot sends no message', async () => {
    let span = await mount([app(true)], { previewSlot: SLOT, messageTs: TS })
    fireEvent.click(span)
    let frame = await ready()
    expect(shows(frame)[0].message).toEqual({ ts: TS })
    document.body.replaceChildren()
    resetTextPatternsForTest()
    span = await mount([app(true)], { messageTs: TS, previewMid: MID })
    fireEvent.click(span)
    frame = await ready()
    expect(shows(frame)[0]).not.toHaveProperty('message')
  })
})

describe('link-preview cards: open the app tab, jump to a message', () => {
  /** A card shown and opened, then clicked in. A clicked span's card may open its
   *  tab once on its own (the click grant), so the gesture rule is shown on a hover. */
  async function shown(apps: unknown[], props?: Parameters<typeof mount>[1], how: 'click' | 'hover' = 'click') {
    const span = await mount(apps, props)
    if (how === 'click') fireEvent.click(span)
    else fireEvent.pointerOver(span)
    const frame = await ready()
    if (how === 'hover') await act(async () => { await vi.advanceTimersByTimeAsync(400) })
    fromFrame(frame, 'open')
    clickIn(frame)
    return frame
  }
  /** The person's click in the card: a live activation, and focus in its frame. */
  function clickIn(frame: HTMLIFrameElement) {
    Object.defineProperty(navigator, 'userActivation', { configurable: true, value: { isActive: true } })
    frame.focus()
  }
  afterEach(() => {
    Reflect.deleteProperty(navigator, 'userActivation')
    ;(document.activeElement as HTMLElement | null)?.blur?.()
  })

  it('a card asks nothing without the person\'s click in it: no activation, or focus elsewhere', async () => {
    const frame = await shown([app(true)], undefined, 'hover')
    Reflect.deleteProperty(navigator, 'userActivation')
    ask(frame, 'openPanelTab', { tab: 'questions', payload: 1 })
    ask(frame, 'jump', { ts: TS })
    clickIn(frame)
    frame.blur()
    ask(frame, 'openPanelTab', { tab: 'questions', payload: 1 })
    ask(frame, 'jump', { ts: TS })
    expect(heard).toEqual([])
    clickIn(frame)
    ask(frame, 'jump', { ts: TS })
    expect(heard).toHaveLength(1)
  })

  it("a shown card opens its own app's tab in the chat it was shown in, with its payload", async () => {
    const frame = await shown([app(true)])
    ask(frame, 'openPanelTab', { tab: 'questions', payload: { label: '[R4]' } })
    expect(heard).toEqual([{ kind: 'open', slot: SLOT, appName: 'refs-app', target: { kind: 'panelTab', id: 'questions' }, payload: { label: '[R4]' }, via: 'link' }])
  })

  it('a card of an app not approved for sessionKey opens no tab: the tab would tell it the chat', async () => {
    for (const a of [app(false), app(true, false)]) {
      const frame = await shown([a])
      ask(frame, 'openPanelTab', { tab: 'questions', payload: 1 })
      document.body.replaceChildren()
      resetTextPatternsForTest()
    }
    expect(heard).toEqual([])
  })

  it('a card that turns itself into an overlay cannot answer for a show made before', async () => {
    const frame = await shown([app(true)])
    const before = shows(frame).at(-1)?.invocation
    fromFrame(frame, 'regions', { rects: [{ left: 0, top: 0, width: 100, height: 100 }] })
    clickIn(frame)
    fromFrame(frame, 'jump', { invocation: before, ts: TS })
    expect(heard).toEqual([])
    // A show made while it is an overlay can. The first click closes the
    // clicked card; the next one shows it again.
    const span = document.querySelector('[data-link-preview-text]') as HTMLElement
    fireEvent.click(span)
    fireEvent.click(span)
    await act(async () => { await vi.advanceTimersByTimeAsync(50) })
    clickIn(frame)
    ask(frame, 'jump', { ts: TS })
    expect(heard).toEqual([expect.objectContaining({ kind: 'jump', slot: SLOT })])
  })

  it('an approved card jumps to any message of its own chat, not only the one its text is in, and says which it left from', async () => {
    const frame = await shown([app(true)])
    ask(frame, 'jump', { ts: '2026-11-21T19:00:00.000Z', id: 'm_1' })
    expect(heard).toEqual([{ kind: 'jump', slot: SLOT, target: { ts: '2026-11-21T19:00:00.000Z', id: 'm_1' }, from: { ts: TS, id: MID } }])
    // The chat scrolls away under the card, so the card goes.
    expect(sentTo(frame).filter((m) => m.type === 'hide').map((m) => m.reason)).toEqual(['scroll'])
  })

  it('a jump no chat takes leaves the card up', async () => {
    unsub()
    unsub = onLinkPreviewNav(() => false)
    const frame = await shown([app(true)])
    ask(frame, 'jump', { ts: TS })
    expect(sentTo(frame).filter((m) => m.type === 'hide')).toEqual([])
  })

  it('a jump from an app not approved for sessionKey is refused', async () => {
    const frame = await shown([app(false)])
    ask(frame, 'jump', { ts: TS })
    expect(heard).toEqual([])
  })

  it('a hidden card, an older show, or a message in no local chat asks nothing', async () => {
    let frame = await shown([app(true)])
    ask(frame, 'openPanelTab', { tab: 'questions', payload: 1, invocation: 0 })
    ask(frame, 'jump', { ts: TS, invocation: 0 })
    fromFrame(frame, 'close')
    ask(frame, 'openPanelTab', { tab: 'questions', payload: 1 })
    ask(frame, 'jump', { ts: TS })
    expect(heard).toEqual([])
    document.body.replaceChildren()
    resetTextPatternsForTest()
    frame = await shown([app(true)], { messageTs: TS })
    ask(frame, 'openPanelTab', { tab: 'questions', payload: 1 })
    ask(frame, 'jump', { ts: TS })
    expect(heard).toEqual([])
  })
})

describe('link-preview cards: a click on the span may open the tab once', () => {
  /** Show [R4] by a click (or tap, or hover) and open its card; no click in the card. */
  async function opened(how: 'click' | 'tap' | 'hover') {
    const span = await mount([app(true)])
    if (how === 'click') fireEvent.click(span)
    else if (how === 'tap') {
      fireEvent.pointerDown(span, { pointerType: 'touch' })
      fireEvent.pointerUp(span, { pointerType: 'touch' })
    } else fireEvent.pointerOver(span)
    const frame = await ready()
    if (how === 'hover') await act(async () => { await vi.advanceTimersByTimeAsync(400) })
    fromFrame(frame, 'open')
    return frame
  }
  const tab = { kind: 'open', slot: SLOT, appName: 'refs-app', target: { kind: 'panelTab', id: 'questions' }, payload: 1, via: 'link' }

  it('a clicked or tapped card opens its tab with no click in it, once', async () => {
    for (const how of ['click', 'tap'] as const) {
      heard = []
      const frame = await opened(how)
      expect(shows(frame).at(-1)?.trigger).toBe(how)
      ask(frame, 'openPanelTab', { tab: 'questions', payload: 1 })
      ask(frame, 'openPanelTab', { tab: 'questions', payload: 1 })
      expect(heard).toEqual([tab])
      document.body.replaceChildren()
      resetTextPatternsForTest()
    }
  })

  it('a hover card gets no grant', async () => {
    const frame = await opened('hover')
    ask(frame, 'openPanelTab', { tab: 'questions', payload: 1 })
    expect(heard).toEqual([])
  })

  it('the grant ends with its bound', async () => {
    const frame = await opened('click')
    await act(async () => { await vi.advanceTimersByTimeAsync(CLICK_GRANT_MS + 1) })
    ask(frame, 'openPanelTab', { tab: 'questions', payload: 1 })
    expect(heard).toEqual([])
  })

  it('a jump is not covered, and does not spend the grant', async () => {
    const frame = await opened('click')
    ask(frame, 'jump', { ts: TS })
    expect(heard).toEqual([])
    ask(frame, 'openPanelTab', { tab: 'questions', payload: 1 })
    expect(heard).toEqual([tab])
  })

  it('a card that is not open yet spends it on its one open; an ask for an older show leaves it', async () => {
    const span = await mount([app(true)])
    fireEvent.click(span)
    let frame = await ready()
    ask(frame, 'openPanelTab', { tab: 'questions', payload: 1 })
    expect(heard).toEqual([tab])
    fromFrame(frame, 'open')
    ask(frame, 'openPanelTab', { tab: 'questions', payload: 1 })
    expect(heard).toEqual([tab])
    heard = []
    document.body.replaceChildren()
    resetTextPatternsForTest()
    frame = await opened('click')
    ask(frame, 'openPanelTab', { tab: 'questions', payload: 1, invocation: 0 })
    expect(heard).toEqual([])
    ask(frame, 'openPanelTab', { tab: 'questions', payload: 1 })
    expect(heard).toEqual([tab])
  })

  it('a frame cannot make a grant of its own: what it sends never counts as a click', async () => {
    const frame = await opened('hover')
    const at = shows(frame).at(-1)?.invocation
    for (const type of ['show', 'click', 'tap', 'trigger', 'clickGrant']) fromFrame(frame, type, { invocation: at, trigger: 'click' })
    // Messages the host does read, carrying a click trigger it must not take:
    // each is asked after on its own, so nothing clears a grant in between.
    const sent: [string, Record<string, unknown>][] = [
      ['open', { trigger: 'click', clickGrant: { invocation: at, at: 0 } }],
      ['resize', { width: 300, height: 120, trigger: 'tap' }],
      ['pin', { pinned: false, trigger: 'click' }],
    ]
    for (const [type, data] of sent) {
      fromFrame(frame, type, data)
      ask(frame, 'openPanelTab', { tab: 'questions', payload: 1 })
    }
    expect(heard).toEqual([])
  })
})

describe('linkPreviewProtocol: openPanelTab and jump', () => {
  const t = { [APP_FRAME_TAG]: 1 }
  it('reads any short tab id and a JSON copy of the payload, and nothing else', () => {
    const payload = { a: [1, 'x'] }
    const read = readFrameMessage({ ...t, type: 'openPanelTab', invocation: 3, tab: 'questions', payload })
    expect(read).toEqual({ type: 'openPanelTab', invocation: 3, tab: 'questions', payload })
    expect(read && 'payload' in read && read.payload).not.toBe(payload)
    expect(readFrameMessage({ ...t, type: 'openPanelTab', invocation: 3, tab: 'questions' })).toMatchObject({ payload: null })
    // A misspelled or foreign id is read, so the chat page answers it not_declared.
    for (const tab of ['app:other:tab', 'Questions', '1tab', 'x'.repeat(128)]) {
      expect(readFrameMessage({ ...t, type: 'openPanelTab', invocation: 3, tab, request: 4 })).toEqual({ type: 'openPanelTab', invocation: 3, tab, payload: null, request: 4 })
    }
    for (const tab of ['', 'x'.repeat(129), 7]) {
      expect(readFrameMessage({ ...t, type: 'openPanelTab', invocation: 3, tab })).toBeNull()
    }
    expect(readFrameMessage({ ...t, type: 'openPanelTab', invocation: 3, tab: 'q', payload: 10n })).toBeNull()
  })

  it('reads any short control id, so a wrong one is answered not_declared rather than dropped', () => {
    for (const control of ['Questions', 'my_control', 'x'.repeat(128)]) {
      expect(readFrameMessage({ ...t, type: 'openSessionControl', invocation: 3, control, payload: 1, request: 2 }))
        .toEqual({ type: 'openSessionControl', invocation: 3, control, payload: 1, request: 2 })
    }
    for (const control of ['', 'x'.repeat(129), 7]) {
      expect(readFrameMessage({ ...t, type: 'openSessionControl', invocation: 3, control, payload: 1 })).toBeNull()
    }
  })

  it('reads a jump as a short ts and an optional short id', () => {
    expect(readFrameMessage({ ...t, type: 'jump', invocation: 1, ts: TS, id: MID })).toEqual({ type: 'jump', invocation: 1, target: { ts: TS, id: MID } })
    expect(readFrameMessage({ ...t, type: 'jump', invocation: 1, ts: TS, id: 5 })).toEqual({ type: 'jump', invocation: 1, target: { ts: TS } })
    expect(readFrameMessage({ ...t, type: 'jump', invocation: 1, ts: TS, id: 'x'.repeat(129) })).toEqual({ type: 'jump', invocation: 1, target: { ts: TS } })
    for (const ts of [undefined, '', 'x'.repeat(129), 12]) {
      expect(readFrameMessage({ ...t, type: 'jump', invocation: 1, ts })).toBeNull()
    }
  })
})

describe('link-preview cards: a clicked or tapped card stays until it is closed', () => {
  const closes = (f: HTMLIFrameElement) => sentTo(f).filter((m) => m.type === 'leave' || m.type === 'hide').map((m) => (m.type === 'hide' ? `hide:${m.reason}` : 'leave'))
  async function clicked() {
    const span = await mount([app(true)])
    fireEvent.pointerDown(span, { pointerType: 'mouse' })
    fireEvent.click(span)
    const frame = await ready()
    fromFrame(frame, 'open')
    return { span, frame }
  }
  const click = (el: HTMLElement, init: MouseEventInit = {}) => {
    fireEvent.pointerDown(el, { pointerType: 'mouse' })
    fireEvent.click(el, init)
  }

  it('a clicked card still loading is not dropped by a hover over another span', async () => {
    const span = await mount([app(true)])
    const { container } = render(<MarkdownRenderer textPreviews content="and [R5] too" previewSlot={SLOT} messageTs={TS} previewMid={MID} />)
    await settle()
    const other = container.querySelector('[data-link-preview-text]') as HTMLElement
    click(span)
    const frame = await ready()
    // No `open` yet: the card is not on screen when the pointer crosses [R5].
    fireEvent.pointerOut(span, { relatedTarget: other })
    fireEvent.pointerOver(other)
    await act(async () => { await vi.advanceTimersByTimeAsync(1000) })
    expect(closes(frame)).toEqual([])
    expect(shows(frame).map((m) => m.text)).toEqual(['[R4]'])
  })

  it('leaving the span, and hovering another, does not close a clicked card', async () => {
    const { span, frame } = await clicked()
    fireEvent.pointerOut(span, { relatedTarget: frame })
    fireEvent.pointerOut(frame, { relatedTarget: document.body })
    fireEvent.pointerMove(document.body, { clientX: 500, clientY: 500 })
    await act(async () => { await vi.advanceTimersByTimeAsync(1000) })
    expect(closes(frame)).toEqual([])
    expect(shows(frame).map((m) => m.trigger)).toEqual(['click'])
  })

  it('Escape closes it', async () => {
    const { frame } = await clicked()
    fireEvent.keyDown(document, { key: 'Escape' })
    expect(closes(frame)).toEqual(['hide:escape'])
  })

  it('a click outside it closes it', async () => {
    const { frame } = await clicked()
    fireEvent.pointerDown(document.body, { pointerType: 'mouse' })
    fireEvent.click(document.body)
    expect(closes(frame)).toEqual(['leave', 'hide:click'])
  })

  it('a second click on the span closes it and opens nothing new', async () => {
    const { span, frame } = await clicked()
    fireEvent.pointerDown(span, { pointerType: 'mouse' })
    fireEvent.click(span)
    await act(async () => { await vi.advanceTimersByTimeAsync(50) })
    expect(closes(frame)).toEqual(['leave', 'hide:click'])
    expect(shows(frame)).toHaveLength(1)
  })

  it('a double-click on the span, selecting the label, leaves the card it opened', async () => {
    const { span, frame } = await clicked()
    click(span, { detail: 2 })
    await act(async () => { await vi.advanceTimersByTimeAsync(50) })
    expect(closes(frame)).toEqual([])
    expect(shows(frame)).toHaveLength(1)
  })

  it('a clicked card the app pinned no longer holds the span: the next click shows a new card, and hover works', async () => {
    const { span, frame } = await clicked()
    ask(frame, 'pin', { pinned: true })
    click(span)
    await act(async () => { await vi.advanceTimersByTimeAsync(0) })
    for (const f of framesIn()) if (f !== frame) fromFrame(f, 'ready')
    await act(async () => { await vi.advanceTimersByTimeAsync(50) })
    const fresh = framesIn().find((f) => f !== frame)
    expect(fresh && shows(fresh).map((m) => m.trigger)).toEqual(['click'])
    expect(closes(frame)).toEqual([])
    // The fresh card is a clicked one too; once it is gone, hover shows one again.
    if (fresh) ask(fresh, 'close', {})
    fireEvent.pointerOver(span)
    await act(async () => { await vi.advanceTimersByTimeAsync(400) })
    expect(fresh && shows(fresh).map((m) => m.trigger)).toEqual(['click', 'hover'])
  })

  it('an overlay that reports no regions has closed: the next click on the span opens it again', async () => {
    const { span, frame } = await clicked()
    fromFrame(frame, 'regions', { rects: [{ left: 0, top: 0, width: 100, height: 100 }] })
    fromFrame(frame, 'regions', { rects: [] })
    click(span)
    await act(async () => { await vi.advanceTimersByTimeAsync(50) })
    expect(shows(frame).map((m) => m.trigger)).toEqual(['click', 'click'])
    expect(closes(frame)).toEqual([])
  })

  it("an overlay's late empty regions, after a click moved to another span, leave that span's card closable", async () => {
    const { frame } = await clicked()
    const { container } = render(<MarkdownRenderer textPreviews content="and [R5] too" previewSlot={SLOT} messageTs={TS} previewMid={MID} />)
    await settle()
    const other = container.querySelector('[data-link-preview-text]') as HTMLElement
    fromFrame(frame, 'regions', { rects: [{ left: 0, top: 0, width: 100, height: 100 }] })
    click(other)
    await act(async () => { await vi.advanceTimersByTimeAsync(50) })
    expect(closes(frame)).toEqual(['leave', 'hide:click'])
    // The app closes [R4]'s window after [R5]'s click was already shown.
    fromFrame(frame, 'regions', { rects: [] })
    fireEvent.pointerDown(document.body, { pointerType: 'mouse' })
    fireEvent.click(document.body)
    expect(closes(frame)).toEqual(['leave', 'hide:click', 'leave', 'hide:click'])
  })

  it('a clicked card the app closed itself opens again on the next click, and hover works again', async () => {
    const { span, frame } = await clicked()
    ask(frame, 'close', {})
    fireEvent.pointerDown(span, { pointerType: 'mouse' })
    fireEvent.click(span)
    await act(async () => { await vi.advanceTimersByTimeAsync(50) })
    expect(shows(frame).map((m) => m.trigger)).toEqual(['click', 'click'])
    expect(closes(frame)).toEqual([])
  })

  it('a hover card still goes on leave', async () => {
    const span = await mount([app(true)])
    fireEvent.pointerOver(span)
    await act(async () => { await vi.advanceTimersByTimeAsync(0) })
    const frame = await ready()
    await act(async () => { await vi.advanceTimersByTimeAsync(400) })
    expect(shows(frame).map((m) => m.trigger)).toEqual(['hover'])
    fireEvent.pointerOut(span, { relatedTarget: document.body })
    expect(closes(frame)).toEqual(['leave'])
  })

  it('a tapped card closes on the next tap, which the dashboard also hides', async () => {
    const span = await mount([app(true)])
    const touch = { pointerType: 'touch' }
    fireEvent.pointerDown(span, touch)
    fireEvent.pointerUp(span, touch)
    const frame = await ready()
    fromFrame(frame, 'open')
    expect(shows(frame).map((m) => m.trigger)).toEqual(['tap'])
    fireEvent.pointerOut(span, touch)
    expect(closes(frame)).toEqual([])
    fireEvent.pointerDown(span, touch)
    fireEvent.pointerUp(span, touch)
    expect(closes(frame)).toEqual(['leave', 'hide:click'])
  })
})

describe('link-preview cards: a clicked card and a scroll', () => {
  const closes = (f: HTMLIFrameElement) => sentTo(f).filter((m) => m.type === 'leave' || m.type === 'hide').map((m) => (m.type === 'hide' ? `hide:${m.reason}` : 'leave'))
  const click = (el: HTMLElement) => {
    fireEvent.pointerDown(el, { pointerType: 'mouse' })
    fireEvent.click(el)
  }
  /** The chat scrolls (a reply streaming in): `el` moves by `dy`, then the scroll
   *  event fires. jsdom lays nothing out, so a span starts at the window's top:
   *  by default it moves down, still in view. */
  function scrollChat(el: HTMLElement, dy = 120) {
    const r = el.getBoundingClientRect()
    const top = r.top + dy
    el.getBoundingClientRect = () => ({ ...r, top, y: top, bottom: top + r.height, toJSON() {} })
    fireEvent.scroll(window)
  }
  /** `el` laid out at `top` in the window. */
  function layOut(el: HTMLElement, top: number) {
    el.getBoundingClientRect = () => ({ left: 100, top, width: 40, height: 16, right: 140, bottom: top + 16, x: 100, y: top, toJSON() {} })
  }
  /** Something else scrolls (the sidebar, the transcript settling): the span stays put. */
  const scrollElsewhere = () => fireEvent.scroll(window)
  /** The app approved for the answering mode as well. */
  function answeringApp() {
    const a = app(true)
    const [lp] = a.manifest.contributes.linkPreviews
    return { ...a, manifest: { contributes: { ...a.manifest.contributes, linkPreviews: [{ ...lp, answering: true }] } }, linkPreviewGrant: { ...a.linkPreviewGrant, answering: true } }
  }
  /** The card pins or unpins itself: a frame message, which may change the frame list. */
  const pin = (frame: HTMLIFrameElement, pinned: boolean) => act(async () => { ask(frame, 'pin', { pinned }) })
  /** A click on [R4] opens its card, which pins itself and asks for the answering mode. */
  async function pinnedForMode(apps: unknown[]) {
    const span = await mount(apps)
    click(span)
    const frame = await ready()
    fromFrame(frame, 'open')
    Object.defineProperty(navigator, 'userActivation', { configurable: true, value: { isActive: true } })
    frame.focus()
    await pin(frame, true)
    await act(async () => { ask(frame, 'answering', { op: 'enter', request: 1, place: 'Q4a', keys: [], buttons: [] }) })
    return { span, frame }
  }
  const answered = (f: HTMLIFrameElement) => sentTo(f).filter((m) => m.type === 'answered')
  let clearPage = () => {}
  afterEach(() => {
    clearPage()
    clearPage = () => {}
    Reflect.deleteProperty(navigator, 'userActivation')
    ;(document.activeElement as HTMLElement | null)?.blur?.()
  })

  it('a card the app unpins once its mode was refused stays on a scroll that leaves its span, and closes as a clicked card', async () => {
    const { frame } = await pinnedForMode([app(true)])
    expect(answered(frame)).toEqual([expect.objectContaining({ request: 1, ok: false, reason: 'not_granted' })])
    await pin(frame, false)
    scrollElsewhere()
    expect(frame.isConnected).toBe(true)
    expect(frame.style.visibility).toBe('visible')
    expect(closes(frame)).toEqual([])
    click(document.body)
    expect(closes(frame)).toEqual(['leave', 'hide:click'])
  })

  it('one the app unpins once the mode was left with Escape stays too, and Escape then closes it', async () => {
    clearPage = setAnswersPage({ slot: SLOT, chatTitle: 'garden-log', send: async () => ({ kind: 'sent' }) })
    const { frame } = await pinnedForMode([answeringApp()])
    expect(answered(frame)).toEqual([expect.objectContaining({ request: 1, ok: true })])
    // Escape with the mode on is the mode's: it ends, and the card unpins itself.
    await act(async () => { fireEvent.keyDown(document.body, { key: 'Escape' }) })
    expect(sentTo(frame).filter((m) => m.type === 'answering').at(-1)).toMatchObject({ event: { kind: 'ended', why: 'escaped' } })
    expect(closes(frame)).toEqual([])
    await pin(frame, false)
    scrollElsewhere()
    expect(frame.isConnected).toBe(true)
    expect(frame.style.visibility).toBe('visible')
    expect(closes(frame)).toEqual([])
    fireEvent.keyDown(document.body, { key: 'Escape' })
    expect(closes(frame)).toEqual(['hide:escape'])
  })

  it('such a card still goes once its span left the page', async () => {
    const { span, frame } = await pinnedForMode([app(true)])
    await pin(frame, false)
    span.remove()
    scrollElsewhere()
    // Off the screen: hidden, or gone with its frame.
    expect(frame.isConnected && frame.style.visibility === 'visible').toBe(false)
    expect(closes(frame)).toEqual(['hide:scroll'])
  })

  it('a clicked card the person pinned and unpinned still goes on the next scroll, as before', async () => {
    const span = await mount([app(true)])
    click(span)
    const frame = await ready()
    fromFrame(frame, 'open')
    await pin(frame, true)
    await pin(frame, false)
    scrollElsewhere()
    expect(frame.isConnected).toBe(false)
    expect(closes(frame)).toEqual(['hide:scroll'])
  })

  it('one the app unpins after the pointer went on to another span still goes on the next scroll, as before', async () => {
    const { frame } = await pinnedForMode([app(true)])
    const { container } = render(<MarkdownRenderer textPreviews content="and [R5] too" previewSlot={SLOT} messageTs={TS} previewMid={MID} />)
    await settle()
    const other = container.querySelector('[data-link-preview-text]') as HTMLElement
    fireEvent.pointerOver(other)
    await act(async () => { await vi.advanceTimersByTimeAsync(0) })
    const next = framesIn().find((f) => f !== frame)
    if (!next) throw new Error('no newer frame')
    fromFrame(next, 'ready')
    await act(async () => { await vi.advanceTimersByTimeAsync(400) })
    expect(shows(next).map((m) => m.text)).toEqual(['[R5]'])
    await pin(frame, false)
    scrollElsewhere()
    expect(frame.isConnected).toBe(false)
  })

  for (const [when, started] of [['before its show is sent', false], ['while its frame still loads', true]] as const) {
    it(`a click opens its card though the chat moves the span ${when}`, async () => {
      const span = await mount([app(true)])
      click(span)
      // Started: the show was sent and waits for the frame; else it waits for its 0 ms timer.
      if (started) await act(async () => { await vi.advanceTimersByTimeAsync(0) })
      scrollChat(span)
      const frame = await ready()
      expect(shows(frame).map((m) => m.trigger)).toEqual(['click'])
      fromFrame(frame, 'open')
      expect(frame.style.visibility).toBe('visible')
      expect(closes(frame)).toEqual([])
    })
  }

  it('a click on a span whose frame is loaded opens its card though the chat moves the span before the card is open', async () => {
    const span = await mount([app(true)])
    click(span)
    const frame = await ready()
    fromFrame(frame, 'open')
    click(document.body) // closed: the frame stays, loaded
    click(span)
    await act(async () => { await vi.advanceTimersByTimeAsync(0) })
    expect(shows(frame).map((m) => m.trigger)).toEqual(['click', 'click'])
    scrollChat(span)
    fromFrame(frame, 'open')
    expect(frame.style.visibility).toBe('visible')
    expect(closes(frame)).toEqual(['leave', 'hide:click'])
  })

  it('a clicked overlay that drew a window is told the scroll that moves its span, as before', async () => {
    const span = await mount([app(true)])
    click(span)
    const frame = await ready()
    fromFrame(frame, 'regions', { rects: [{ left: 0, top: 0, width: 100, height: 100 }] })
    scrollChat(span)
    expect(closes(frame)).toEqual(['hide:scroll'])
  })

  /** A hover on a second span, `[R5]`, past its delay: what every frame was shown. */
  async function hoverAnother() {
    const { container } = render(<MarkdownRenderer textPreviews content="and [R5] too" previewSlot={SLOT} messageTs={TS} previewMid={MID} />)
    await settle()
    fireEvent.pointerOver(container.querySelector('[data-link-preview-text]') as HTMLElement)
    await act(async () => { await vi.advanceTimersByTimeAsync(400) })
    return framesIn().flatMap((f) => shows(f).map((m) => `${m.trigger}:${m.text}`))
  }

  it('a click no card came for by the ready timeout ends on a scroll that moves its span: hover works again', async () => {
    const span = await mount([app(true)])
    click(span)
    const frame = await ready()
    expect(shows(frame).map((m) => m.trigger)).toEqual(['click'])
    await act(async () => { await vi.advanceTimersByTimeAsync(READY_TIMEOUT_MS) })
    scrollChat(span)
    expect(await hoverAnother()).toContain('hover:[R5]')
  })

  it('a clicked overlay whose window the app closed ends on a scroll that moves its span: hover works again', async () => {
    const span = await mount([app(true)])
    click(span)
    const frame = await ready()
    fromFrame(frame, 'regions', { rects: [{ left: 0, top: 0, width: 100, height: 100 }] })
    fromFrame(frame, 'regions', { rects: [] })
    scrollChat(span)
    expect(await hoverAnother()).toContain('hover:[R5]')
  })

  for (const [when, sentFirst] of [['while its frame still loads', false], ['after its show was sent', true]] as const) {
    it(`a clicked card kept through a scroll that moves its span ${when} opens beside the span where it is now`, async () => {
      const span = await mount([app(true)])
      layOut(span, 400)
      click(span)
      await act(async () => { await vi.advanceTimersByTimeAsync(0) })
      if (sentFirst) await ready()
      scrollChat(span, -120)
      const frame = await ready()
      if (!sentFirst) expect(shows(frame)[0]).toMatchObject({ rect: { left: 100, top: 280, width: 40, height: 16 } })
      fromFrame(frame, 'open')
      expect(frame.style.visibility).toBe('visible')
      expect({ left: frame.style.left, top: frame.style.top }).toEqual({ left: '100px', top: `${280 + 16 + GAP}px` })
      // Up, it stays past the ready timeout.
      await act(async () => { await vi.advanceTimersByTimeAsync(READY_TIMEOUT_MS) })
      expect(frame.style.visibility).toBe('visible')
      expect(closes(frame)).toEqual([])
    })
  }

  it('a clicked card on its way whose span the chat moves out of view opens nowhere, and hover works again', async () => {
    const span = await mount([app(true)])
    layOut(span, 400)
    click(span)
    const frame = await ready()
    expect(shows(frame).map((m) => m.trigger)).toEqual(['click'])
    scrollChat(span, -440)
    expect(closes(frame)).toEqual(['hide:scroll'])
    ask(frame, 'open', {})
    expect(frame.style.visibility).not.toBe('visible')
    expect(await hoverAnother()).toContain('hover:[R5]')
  })

  it('a clicked card on its way whose span the chat moves partly past the window top opens nowhere', async () => {
    const span = await mount([app(true)])
    layOut(span, 400)
    click(span)
    const frame = await ready()
    scrollChat(span, -405)
    expect(closes(frame)).toEqual(['hide:scroll'])
  })

  it('a clicked card already open stays put on a scroll that moves its span, and on a later resize', async () => {
    const span = await mount([app(true)])
    layOut(span, 400)
    click(span)
    const frame = await ready()
    ask(frame, 'open', {})
    const at = { left: frame.style.left, top: frame.style.top }
    scrollChat(span, -120)
    expect({ left: frame.style.left, top: frame.style.top }).toEqual(at)
    ask(frame, 'resize', { width: 360, height: 200 })
    expect({ left: frame.style.left, top: frame.style.top }).toEqual(at)
    expect(closes(frame)).toEqual([])
  })

  it('a clicked overlay that drew a window after a scroll kept its click is told nothing at the ready timeout with no scroll', async () => {
    const span = await mount([app(true)])
    click(span)
    const frame = await ready()
    scrollChat(span)
    expect(closes(frame)).toEqual([])
    fromFrame(frame, 'regions', { rects: [{ left: 0, top: 0, width: 100, height: 100 }] })
    await act(async () => { await vi.advanceTimersByTimeAsync(READY_TIMEOUT_MS) })
    expect(closes(frame)).toEqual([])
  })

  it('a click kept on its way by a scroll is not ended past the ready timeout by a scroll that leaves its span where that scroll put it: the next move ends it', async () => {
    const span = await mount([app(true)])
    layOut(span, 400)
    click(span)
    const frame = await ready()
    scrollChat(span)
    await act(async () => { await vi.advanceTimersByTimeAsync(READY_TIMEOUT_MS) })
    scrollElsewhere()
    expect(closes(frame)).toEqual([])
    scrollChat(span)
    expect(closes(frame)).toEqual(['hide:scroll'])
    expect(await hoverAnother()).toContain('hover:[R5]')
  })

  it('a hovered card that is open stays when its span is clicked and the chat moves it before the click is shown', async () => {
    const span = await mount([app(true)])
    fireEvent.pointerOver(span)
    await act(async () => { await vi.advanceTimersByTimeAsync(0) })
    const frame = await ready()
    await act(async () => { await vi.advanceTimersByTimeAsync(400) })
    fromFrame(frame, 'open')
    click(span)
    // In the click's own 0 ms wait: its show is not sent yet.
    scrollChat(span)
    await act(async () => { await vi.advanceTimersByTimeAsync(50) })
    expect(shows(frame).map((m) => m.trigger)).toEqual(['hover', 'click'])
    expect(frame.style.visibility).toBe('visible')
    expect(closes(frame)).toEqual([])
  })

  for (const [when, wait] of [['still in its delay', 0], ['waiting for its frame', 400]] as const) {
    it(`a hover's show ${when} still goes on a scroll that moves its span, as before`, async () => {
      const span = await mount([app(true)])
      fireEvent.pointerOver(span)
      await act(async () => { await vi.advanceTimersByTimeAsync(wait) })
      scrollChat(span)
      await act(async () => { await vi.advanceTimersByTimeAsync(400) })
      const frame = await ready()
      expect(shows(frame)).toEqual([])
    })
  }
})
