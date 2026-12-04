/**
 * A block in the chat, driven through the layer: a pinned block holds no hover
 * back, and a block let go of its pin with `keepOpen` is its click's card again,
 * which Crew's own Escape and a click elsewhere end, also after a scroll.
 */
import { describe, it, expect, afterEach, beforeEach, vi } from 'vitest'

// jsdom marks every event it is handed as untrusted; these stand in for the person's own.
vi.mock('../components/trustedClick', () => ({ isTrustedClick: () => true, isTrustedKey: () => true, isTrustedEvent: () => true }))
const listApps = vi.fn()
vi.mock('../api/client', () => ({ api: { listApps: () => listApps() } }))
// The screen the layer reads at a show: Crew's phone form (`useIsMobile`) and
// whether the primary pointer is fine (`(pointer: fine)`, faked below).
const form = vi.hoisted(() => ({ phone: false, fine: true }))
vi.mock('../hooks/useIsMobile', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../hooks/useIsMobile')>()),
  useIsMobile: () => form.phone,
}))

import { createElement } from 'react'
import { render, waitFor, act, fireEvent } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import MarkdownRenderer from '../components/MarkdownRenderer'
import { hasTextPatterns, resetTextPatternsForTest, setTextPatternWorkerFactoryForTest } from './textPatterns'
import { scanTexts, type FromWorker, type ToWorker } from './textPatternScan'
import { CLOSE_GRACE_MS } from './linkPreviewBlock'
import { READY_TIMEOUT_MS } from './linkPreviewFrames'
import { framesIn, fromFrame, installFrameWindows, sentTo } from '../test/LinkPreviewFramesTestUtils'
import { SLOT, makeChat, setRect, type TestChat } from '../test/linkPreviewBlockTestUtils'

installFrameWindows()

const PATTERN = '\\[R\\d+\\]'
const APP = {
  name: 'cards-app',
  enabled: true,
  manifest: { contributes: { linkPreviews: [{ id: 'cards', entry: 'dist/lp.mjs', hosts: [], textPatterns: [{ id: 'label', pattern: PATTERN }], sessionKey: true, block: true }] } },
  linkPreviewGrant: { hosts: [], textPatterns: ['label::' + PATTERN], sessionKey: true },
}

/** The scan worker, run in this thread on a microtask (vitest has no `Worker`). */
function worker() {
  const w = {
    onmessage: null as ((e: MessageEvent<FromWorker>) => void) | null,
    terminate() {},
    postMessage(msg: ToWorker) {
      const hits = scanTexts(msg.patterns, msg.texts, () => {}, () => {})
      queueMicrotask(() => w.onmessage?.({ data: { type: 'done', batch: msg.batch, hits, rejected: [] } } as unknown as MessageEvent<FromWorker>))
    },
  }
  return w
}

const mint = vi.fn(async (appName: string) => ({ frame: `/app-frame/${appName}/lp/f/tok`, capability: 'cap', ttl: 3600 }))
const run = (ms = 0) => act(async () => { await vi.advanceTimersByTimeAsync(ms) })
/** The test DOM lays nothing out, so no gap is measured: a block stands while its frame is shown. */
const seen = (f: HTMLIFrameElement) => f.style.visibility === 'visible'
const shows = (f: HTMLIFrameElement) => sentTo(f).filter((m) => m.type === 'show')
const hides = (f: HTMLIFrameElement) => sentTo(f).filter((m) => m.type === 'hide')
/** A message from `frame` answering its latest show. */
const ask = (frame: HTMLIFrameElement, type: string, data: Record<string, unknown> = {}) =>
  act(async () => { fromFrame(frame, type, { invocation: shows(frame).at(-1)?.invocation ?? 0, ...data }) })

/** The app, declaring `block` as given. */
const appWith = (block: unknown) => ({
  ...APP,
  manifest: { contributes: { linkPreviews: [{ ...APP.manifest.contributes.linkPreviews[0], block }] } },
})

let chat: TestChat
/** The layer with the app, and one reply holding `[R4]` and `[R5]` in the chat on screen. */
async function mount(block: unknown = true): Promise<{ r4: HTMLElement; r5: HTMLElement }> {
  listApps.mockResolvedValue([appWith(block)])
  const mod = await import('./LinkPreviewLayer')
  mod.setLinkPreviewMintForTest(mint)
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(createElement(QueryClientProvider, { client: qc }, createElement(mod.default)))
  await waitFor(() => expect(hasTextPatterns()).toBe(true), { timeout: 5000 })
  chat = makeChat()
  const row = document.createElement('div')
  row.setAttribute('data-display-index', '0')
  chat.list.append(row)
  setRect(row, { left: 200, top: 0, width: 800, height: 400 })
  setRect(chat.holder, { left: 200, top: 0, width: 800 })
  render(<MarkdownRenderer textPreviews content={'see [R4] here\n\nand [R5] there'} previewSlot={SLOT} messageTs="t1" />, { container: row })
  await act(async () => { for (let i = 0; i < 6; i++) await Promise.resolve() })
  await run()
  const span = (text: string) => [...row.querySelectorAll<HTMLElement>('[data-link-preview-text]')].find((s) => s.textContent === text) as HTMLElement
  const r4 = span('[R4]')
  setRect(r4, { left: 220, top: 100, width: 30, height: 16 })
  const r5 = span('[R5]')
  setRect(r5, { left: 220, top: 140, width: 30, height: 16 })
  return { r4, r5 }
}

/** Let every frame made so far load and answer ready. */
async function ready() {
  await run()
  for (const f of framesIn()) fromFrame(f, 'ready')
  await run(50)
}
const blockFrame = () => framesIn().find((f) => chat.holder.contains(f)) as HTMLIFrameElement
const floatingFrame = () => framesIn().find((f) => !chat.holder.contains(f))

/** A hover then a click on `[R4]`: its card stands as a block, open, pinned by the app. */
async function pinnedBlock(r4: HTMLElement) {
  fireEvent.pointerOver(r4)
  await ready()
  await run(1000)
  fireEvent.click(r4)
  await ready()
  const block = blockFrame()
  expect(shows(block).at(-1)).toMatchObject({ text: '[R4]', trigger: 'click', placement: 'block' })
  await ask(block, 'open')
  await ask(block, 'pin', { pinned: true })
  return block
}

/** `matchMedia` with a fine primary pointer as `form.fine` says, and nothing else matching. */
const media = (query: string) => ({
  matches: query === '(pointer: fine)' && form.fine,
  media: query,
  onchange: null,
  addEventListener() {},
  removeEventListener() {},
  addListener() {},
  removeListener() {},
  dispatchEvent: () => false,
})
let realMedia: PropertyDescriptor | undefined

let boxes: { mockRestore: () => void } | null = null
beforeEach(() => {
  form.phone = false
  form.fine = true
  realMedia = Object.getOwnPropertyDescriptor(window, 'matchMedia')
  Object.defineProperty(window, 'matchMedia', { configurable: true, writable: true, value: media })
  vi.useFakeTimers({ shouldAdvanceTime: true })
  boxes = vi.spyOn(Element.prototype, 'getClientRects').mockReturnValue([{}] as unknown as DOMRectList)
  setTextPatternWorkerFactoryForTest(worker)
})
afterEach(async () => {
  boxes?.mockRestore()
  chat?.undo()
  ;(await import('./LinkPreviewLayer')).setLinkPreviewMintForTest()
  setTextPatternWorkerFactoryForTest()
  resetTextPatternsForTest()
  listApps.mockReset()
  mint.mockClear()
  document.body.replaceChildren()
  vi.useRealTimers()
  if (realMedia) Object.defineProperty(window, 'matchMedia', realMedia)
  else delete (window as { matchMedia?: unknown }).matchMedia
})

describe('LinkPreviewLayer: a block on desk screens only', () => {
  it.each<[string, unknown, { phone: boolean; fine: boolean }, boolean]>([
    ['"desk" on a desk screen: a block, as with true', 'desk', { phone: false, fine: true }, true],
    ['"desk" on a narrow screen: the floating frame, and no block made on hover', 'desk', { phone: true, fine: true }, false],
    ['"desk" on a wide screen with a coarse pointer: the floating frame', 'desk', { phone: false, fine: false }, false],
    ['true on a narrow screen with a coarse pointer: a block, unchanged', true, { phone: true, fine: false }, true],
  ])('%s', async (_name, block, screenIs, inChat) => {
    Object.assign(form, screenIs)
    const { r4 } = await mount(block)
    fireEvent.pointerOver(r4)
    await ready()
    await run(1000)
    // A hover makes the block's frame only where a click would stand it there (`warmBlock`).
    expect(blockFrame() !== undefined).toBe(inChat)
    fireEvent.click(r4)
    await ready()
    expect(blockFrame() !== undefined).toBe(inChat)
    const shown = shows((inChat ? blockFrame() : floatingFrame()) as HTMLIFrameElement).at(-1)
    expect(shown).toMatchObject({ text: '[R4]', trigger: 'click' })
    expect(shown?.placement === 'block').toBe(inChat)
  })
})

describe('LinkPreviewLayer: a block the app pinned', () => {
  it('holds no hover back: another label hovered meanwhile gets its card', async () => {
    const { r4, r5 } = await mount()
    const block = await pinnedBlock(r4)
    const floating = floatingFrame()
    expect(floating).toBeDefined()
    fireEvent.pointerOut(r4, { relatedTarget: r5 })
    fireEvent.pointerOver(r5)
    await run(1000)
    expect(shows(floating as HTMLIFrameElement).at(-1)).toMatchObject({ text: '[R5]', trigger: 'hover' })
    // The block stays pinned through it.
    expect(hides(block)).toEqual([])
  })

  it('let go with keepOpen after a scroll, it stays, and Crew\'s Escape ends it', async () => {
    const { r4 } = await mount()
    const block = await pinnedBlock(r4)
    // Past the clicked card's ready timeout, a scroll that moves its label is one the layer reads.
    await run(READY_TIMEOUT_MS + 100)
    setRect(r4, { left: 220, top: 40, width: 30, height: 16 })
    fireEvent.scroll(window)
    await run()
    expect([seen(block), hides(block)]).toEqual([true, []])
    await ask(block, 'pin', { pinned: false, keepOpen: true })
    await run(CLOSE_GRACE_MS + 1)
    expect([seen(block), hides(block)]).toEqual([true, []])
    fireEvent.keyDown(document, { key: 'Escape' })
    await run(CLOSE_GRACE_MS + 1)
    expect(hides(block).at(-1)).toMatchObject({ reason: 'escape' })
    expect(seen(block)).toBe(false)
  })

  it('let go with keepOpen, a click elsewhere ends it', async () => {
    const { r4 } = await mount()
    const block = await pinnedBlock(r4)
    await ask(block, 'pin', { pinned: false, keepOpen: true })
    await run(CLOSE_GRACE_MS + 1)
    expect([seen(block), hides(block)]).toEqual([true, []])
    fireEvent.click(chat.list)
    await run(CLOSE_GRACE_MS + 1)
    expect(hides(block).at(-1)).toMatchObject({ reason: 'click' })
    expect(seen(block)).toBe(false)
  })
})
