import { describe, it, expect, afterEach, beforeEach, vi } from 'vitest'
import { FrameHost, type PreviewFrame, type ShowScope } from './linkPreviewFrames'
import { CLOSE_GRACE_MS, LABEL_GONE_MS } from './linkPreviewBlock'
import { BLOCK_GAP_ATTR } from './linkPreviewGaps'
import { readFrameMessage, type FromFrame } from './linkPreviewProtocol'
import { APP_FRAME_TAG } from '../appFrame/frameProtocol'
import { installFrameWindows, sentTo } from '../test/LinkPreviewFramesTestUtils'
import { SLOT, addReply, label, makeChat, setRect, showChat, type TestChat } from '../test/linkPreviewBlockTestUtils'

installFrameWindows()

const KEY = 'refs-app:cards'
const APP = 'refs-app'
const SCOPE: ShowScope = { slot: SLOT, origin: { ts: 't1' }, messages: true }
const LINK = { text: '[Q4a]', message: { ts: 't1' } }
const rect = (top: number) => ({ left: 100, top, width: 40, height: 16 })
const marked = () => [...document.querySelectorAll<HTMLElement>(`[${BLOCK_GAP_ATTR}]`)]
const gapPx = (el: HTMLElement) => el.style.getPropertyValue('--link-preview-gap')
const lastTo = (frame: PreviewFrame, type: string) => sentTo(frame.el).filter((m) => m.type === type).at(-1)

let host: FrameHost
let chat: TestChat
let p4: HTMLElement

function makeHost(extra: Partial<ConstructorParameters<typeof FrameHost>[0]> = {}) {
  return new FrameHost({
    mint: async () => ({ frame: '/app-frame/refs-app/lp/f/tok', capability: 'cap', ttl: 3600 }),
    theme: () => 'light',
    onFailed() {},
    onTextPatternsOff() {},
    onEscape() {},
    onFramesChanged() {},
    onOpen: () => true,
    ...extra,
  })
}

/** A chat with one reply, 800 px wide, on the page. */
function stage(): TestChat {
  const c = makeChat()
  const { row } = addReply(c.list, 't1', `<p>${label('[Q4a]')} Ship both?</p><p>${label('[Q5a]')} And the pump?</p>`)
  setRect(row, { left: 200, top: 0, width: 800, height: 400 })
  setRect(c.holder, { left: 200, top: 0, width: 800 })
  return c
}

/** The provider's block frame in the slot, ready; the test DOM lays nothing
 *  out, so its box is as tall as the frame's own height plus 12. */
async function readyBlock(holder: HTMLElement = chat.holder): Promise<PreviewFrame> {
  const frame = host.blockFrame(KEY, APP, holder)
  if (!frame) throw new Error('no block frame')
  // The box is in the holder at once; the frame joins it when its document is minted.
  const inner = holder.querySelector('[data-link-preview-block]')?.firstElementChild as HTMLElement
  setRect(inner, () => ({ height: (parseFloat(frame.el.style.height) || 0) + 12 }))
  host.handle(frame, { type: 'ready' })
  await frame.ready
  return frame
}
async function readyFloating(): Promise<PreviewFrame> {
  const frame = host.hoverFrame(KEY, APP)
  host.handle(frame, { type: 'ready' })
  await frame.ready
  return frame
}
/** A click's block card, open under [Q4a]. */
async function openBlock(): Promise<PreviewFrame> {
  const frame = await readyBlock()
  expect(await host.show(frame, LINK, rect(50), undefined, { trigger: 'click', scope: SCOPE, nth: 0 })).toBe(true)
  host.handle(frame, { type: 'open', invocation: frame.invocation })
  return frame
}
const closed = () => { vi.advanceTimersByTime(CLOSE_GRACE_MS + 1); return marked().length === 0 }

beforeEach(() => {
  vi.useFakeTimers({ shouldAdvanceTime: true })
  host = makeHost()
  chat = stage()
  p4 = chat.list.querySelector('p') as HTMLElement
})
afterEach(() => {
  host.disposeAll()
  document.body.replaceChildren()
  vi.useRealTimers()
})

describe('FrameHost: a card as a block in the chat', () => {
  it('a hover makes the provider\'s block frame ahead, in the chat\'s holder, and takes no slot', async () => {
    host.warmBlock(KEY, APP, chat.holder)
    expect(chat.holder.querySelectorAll('[data-link-preview-block]').length).toBe(1)
    expect(host.isBlock(KEY)).toBe(false)
    const warmed = host.frames()
    expect(warmed.length).toBe(1)
    // The click takes that frame: no second one is made, and it is in the box.
    const frame = await readyBlock()
    expect(frame).toBe(warmed[0])
    expect(chat.holder.querySelectorAll('[data-link-preview-block]').length).toBe(1)
    expect(chat.holder.querySelectorAll('iframe').length).toBe(1)
    expect(chat.holder.contains(frame.el)).toBe(true)
    expect(host.isBlock(KEY)).toBe(true)
    expect(host.blockFrame(KEY, APP, chat.holder)).toBe(frame)
  })

  it('its show says the block placement and the row\'s width, and is refused without the label\'s chat or message', async () => {
    const frame = await readyBlock()
    expect(await host.show(frame, { text: '[Q4a]' }, rect(50), undefined, { trigger: 'click', scope: SCOPE })).toBe(false)
    expect(await host.show(frame, LINK, rect(50), undefined, { trigger: 'click' })).toBe(false)
    expect(lastTo(frame, 'show')).toBeUndefined()
    expect(await host.show(frame, LINK, rect(50), undefined, { trigger: 'click', scope: SCOPE, nth: 0 })).toBe(true)
    expect(lastTo(frame, 'show')).toMatchObject({ text: '[Q4a]', trigger: 'click', placement: 'block', width: 800 })
    // Nothing moved under the label before the card said it is ready.
    expect(marked()).toEqual([])
  })

  it('the gap opens when the card opens, follows its height, and closes when the card closes itself', async () => {
    const frame = await openBlock()
    expect(frame.visible).toBe(true)
    expect(marked()).toEqual([p4])
    expect(gapPx(p4)).toBe(`${parseFloat(frame.el.style.height) + 12}px`)
    host.handle(frame, { type: 'resize', invocation: frame.invocation, width: 420, height: 300 })
    expect(frame.el.style.height).toBe('300px')
    // Crew sets a block's width: what the card asked for is not taken.
    expect(frame.width).toBe(800)
    expect(gapPx(p4)).toBe('312px')
    host.handle(frame, { type: 'close', invocation: frame.invocation })
    expect(frame.visible).toBe(false)
    expect(host.isBlock(KEY)).toBe(false)
    expect(closed()).toBe(true)
  })

  it('a taller card than the cap is cut at the cap', async () => {
    const frame = await openBlock()
    host.handle(frame, { type: 'resize', invocation: frame.invocation, width: 420, height: 5000 })
    expect(frame.el.style.height).toBe('800px')
  })

  it('a scroll keeps it; Escape ends it, tells the app, and its frame is kept for the next block', async () => {
    const frame = await openBlock()
    host.hideUnpinned('scroll')
    expect(frame.visible).toBe(true)
    expect(marked()).toEqual([p4])
    host.hideUnpinned('escape')
    expect(frame.visible).toBe(false)
    expect(lastTo(frame, 'hide')).toMatchObject({ reason: 'escape' })
    expect(host.isBlock(KEY)).toBe(false)
    expect(closed()).toBe(true)
    expect(host.blockFrame(KEY, APP, chat.holder)).toBe(frame)
  })

  it('takes the slot from the floating frame for its click, and gives it back when a floating card is asked for', async () => {
    const floating = await readyFloating()
    expect(await host.show(floating, LINK, rect(50), undefined, { trigger: 'hover', scope: SCOPE })).toBe(true)
    host.handle(floating, { type: 'open', invocation: floating.invocation })
    expect(floating.visible).toBe(true)
    const frame = await openBlock()
    expect(floating.visible).toBe(false)
    expect(lastTo(floating, 'hide')).toMatchObject({ reason: 'click' })
    expect(host.frames()).toContain(floating)
    expect(host.hoverFrame(KEY, APP)).toBe(floating)
    expect(frame.visible).toBe(false)
    expect(host.isBlock(KEY)).toBe(false)
    expect(closed()).toBe(true)
  })

  it('pinned, it leaves the slot and the next click on its provider floats; unpinned, it closes', async () => {
    const frame = await openBlock()
    host.handle(frame, { type: 'pin', invocation: frame.invocation, pinned: true })
    expect(frame.pinned).toBe(true)
    expect(host.isBlock(KEY)).toBe(false)
    expect(host.blockFrame(KEY, APP, chat.holder)).toBeNull()
    host.hideUnpinned('escape')
    expect(frame.visible).toBe(true)
    expect(marked()).toEqual([p4])
    host.handle(frame, { type: 'pin', invocation: frame.invocation, pinned: false })
    expect(frame.pinned).toBe(false)
    expect(frame.visible).toBe(false)
    expect(closed()).toBe(true)
    expect(host.blockFrame(KEY, APP, chat.holder)).toBe(frame)
  })

  it('is not dragged or docked', async () => {
    const frame = await openBlock()
    const box = frame.el.closest('[data-link-preview-block]') as HTMLElement
    const before = [box.style.left, box.style.top, frame.el.style.height]
    host.handle(frame, { type: 'drag', invocation: frame.invocation, dx: 40, dy: 40 })
    expect(frame.moved).toBe(false)
    expect([box.style.left, box.style.top, frame.el.style.height]).toEqual(before)
    expect(frame.placement).toBe('block')
  })

  it('is made again in the chat on screen when its own chat went', async () => {
    const frame = await openBlock()
    chat.sc.remove()
    const next = stage()
    const again = await readyBlock(next.holder)
    expect(again).not.toBe(frame)
    expect(next.holder.contains(again.el)).toBe(true)
    expect(host.frames()).not.toContain(frame)
    expect(frame.el.isConnected).toBe(false)
  })

  it('ends at once when another chat is on the page: its gap closes, the provider\'s slot is free and its click is over', async () => {
    const over: string[] = []
    const keep: Array<boolean | undefined> = []
    host.disposeAll()
    host = makeHost({ onClosed: (key) => over.push(key), onCardGone: (_frame, keepLine) => keep.push(keepLine) })
    const frame = await openBlock()
    // A chat switch with no click on the page (a key, the back button): no frame has to run.
    showChat('chat-8')
    expect(frame.visible).toBe(false)
    expect(host.isBlock(KEY)).toBe(false)
    // What holds hover back in the layer is a clicked card still in its slot: there is none.
    expect(host.hasHoverFrame(KEY)).toBe(false)
    expect(over).toEqual([KEY])
    // The chat went: the mode has its own rule for that, and no line is put by.
    expect(keep.at(-1)).toBe(false)
    expect(closed()).toBe(true)
    // Its frame is kept for the provider's next block in this holder.
    showChat(SLOT)
    expect(host.blockFrame(KEY, APP, chat.holder)).toBe(frame)
  })

  it('a block whose label left its reply ends saying the typed line is to be kept', async () => {
    const keep: Array<boolean | undefined> = []
    host.disposeAll()
    host = makeHost({ onCardGone: (_frame, keepLine) => keep.push(keepLine) })
    const frame = await openBlock()
    for (const span of [...p4.querySelectorAll('[data-link-preview-text]')]) span.remove()
    vi.advanceTimersByTime(LABEL_GONE_MS + 200)
    expect(frame.visible).toBe(false)
    expect(keep.at(-1)).toBe(true)
  })

  it('goes with the host', async () => {
    await openBlock()
    host.disposeAll()
    expect(chat.holder.children.length).toBe(0)
    expect(marked()).toEqual([])
  })
})

describe('FrameHost: a block with no card to show, and a block let go of its pin', () => {
  const pin = (frame: PreviewFrame, pinned: boolean, keepOpen?: unknown) =>
    host.handle(frame, readFrameMessage({ [APP_FRAME_TAG]: 1, type: 'pin', invocation: frame.invocation, pinned, ...(keepOpen === undefined ? {} : { keepOpen }) }) as FromFrame)
  const Q5 = { text: '[Q5a]', message: { ts: 't1' } }

  it('a click on a label with no card opens the app\'s box, and nothing in the chat moves', async () => {
    const opened: unknown[] = []
    host.disposeAll()
    host = makeHost({ onOpen: (...args) => { opened.push(args); return true } })
    const frame = await readyBlock()
    expect(await host.show(frame, LINK, rect(50), undefined, { trigger: 'click', scope: SCOPE, nth: 0 })).toBe(true)
    host.handle(frame, { type: 'openSessionControl', invocation: frame.invocation, control: 'questions', payload: null, request: 1 })
    host.handle(frame, { type: 'close', invocation: frame.invocation })
    expect(lastTo(frame, 'opened')).toMatchObject({ request: 1, ok: true })
    expect(opened).toHaveLength(1)
    expect(frame.visible).toBe(false)
    expect(marked()).toEqual([])
    expect(host.isBlock(KEY)).toBe(false)
  })

  it('the protocol reads keepOpen only as exactly true, and only on an unpin', () => {
    const read = (m: Record<string, unknown>) => readFrameMessage({ [APP_FRAME_TAG]: 1, type: 'pin', invocation: 3, ...m })
    expect(read({ pinned: false, keepOpen: true })).toEqual({ type: 'pin', invocation: 3, pinned: false, keepOpen: true })
    expect(read({ pinned: true, keepOpen: true })).toEqual({ type: 'pin', invocation: 3, pinned: true })
    for (const keepOpen of ['true', 1, {}, false, null]) expect(read({ pinned: false, keepOpen })).toEqual({ type: 'pin', invocation: 3, pinned: false })
  })

  it('pinned during its click, an unpin with keepOpen gives it back as that click\'s card: a scroll keeps it, Escape ends it', async () => {
    const gone: boolean[] = []
    host.disposeAll()
    host = makeHost({ onCardGone: () => gone.push(true) })
    const frame = await openBlock()
    pin(frame, true)
    pin(frame, false, true)
    expect(frame.pinned).toBe(false)
    expect(frame.visible).toBe(true)
    expect(host.isBlock(KEY)).toBe(true)
    expect(marked()).toEqual([p4])
    // Its answering mode, if any, ended as on a floating card's unpin.
    expect(gone).toHaveLength(1)
    host.hideUnpinned('scroll')
    expect(frame.visible).toBe(true)
    host.hideUnpinned('escape')
    expect(frame.visible).toBe(false)
    expect(lastTo(frame, 'hide')).toMatchObject({ reason: 'escape' })
    expect(closed()).toBe(true)
  })

  for (const why of ['click', 'blur'] as const) {
    it(`let go so, a ${why} ends it`, async () => {
      const frame = await openBlock()
      pin(frame, true)
      pin(frame, false, true)
      expect(frame.visible).toBe(true)
      host.hideUnpinned(why)
      expect(frame.visible).toBe(false)
      expect(host.isBlock(KEY)).toBe(false)
    })
  }

  it('let go so, a click on another of its labels moves the block there', async () => {
    const frame = await openBlock()
    pin(frame, true)
    pin(frame, false, true)
    expect(frame.visible).toBe(true)
    expect(host.blockFrame(KEY, APP, chat.holder)).toBe(frame)
    expect(await host.show(frame, Q5, rect(80), undefined, { trigger: 'click', scope: SCOPE, nth: 0 })).toBe(true)
    host.handle(frame, { type: 'open', invocation: frame.invocation })
    expect(frame.visible).toBe(true)
    expect(marked()).toContain(chat.list.querySelectorAll('p')[1])
  })

  // The click is over, or the slot is another frame's: the unpin closes, as a bare one does.
  const closes: [string, (frame: PreviewFrame) => void][] = [
    ['the pointer went on', () => host.leave(KEY)],
    ['the person pressed Escape while it was pinned', () => host.hideUnpinned('escape')],
    ['a floating card of its provider was asked for', () => { host.hoverFrame(KEY, APP) }],
  ]
  for (const [why, between] of closes) {
    it(`an unpin with keepOpen closes it when ${why}`, async () => {
      const frame = await openBlock()
      pin(frame, true)
      between(frame)
      pin(frame, false, true)
      expect(frame.visible).toBe(false)
      expect(host.isBlock(KEY)).toBe(false)
      expect(closed()).toBe(true)
    })
  }

  it('an unpin with keepOpen closes a block pinned after its click opened something', async () => {
    const frame = await openBlock()
    host.handle(frame, { type: 'openSessionControl', invocation: frame.invocation, control: 'questions', payload: null })
    pin(frame, true)
    pin(frame, false, true)
    expect(frame.visible).toBe(false)
  })

  it('an unpin whose keepOpen is not exactly true closes it, as today', async () => {
    const frame = await openBlock()
    pin(frame, true)
    pin(frame, false, 'true')
    expect(frame.visible).toBe(false)
    expect(closed()).toBe(true)
  })

  it('pinned, it holds no hover back: its provider\'s slot is empty until a floating card is asked for, which gets the frame it parked', async () => {
    const floating = await readyFloating()
    const frame = await openBlock()
    pin(frame, true)
    // What holds hover back in the layer is a frame in the clicked card's slot.
    expect(host.hasHoverFrame(KEY)).toBe(false)
    expect(host.holdsBlock(KEY)).toBe(true)
    expect(host.hoverFrame(KEY, APP)).toBe(floating)
    expect(host.holdsBlock(KEY)).toBe(false)
    expect(frame.visible).toBe(true)
  })
})

describe('FrameHost: the floating frame a block parked cannot show itself', () => {
  it('with the block pinned, its open leaves it hidden, and Escape ends what it ended before', async () => {
    const floating = await readyFloating()
    const frame = await openBlock()
    host.handle(frame, { type: 'pin', invocation: frame.invocation, pinned: true })
    host.handle(floating, { type: 'open', invocation: floating.invocation })
    expect(floating.visible).toBe(false)
    host.hideUnpinned('escape')
    expect(floating.visible).toBe(false)
    // A pinned block stands through Escape, as it did.
    expect(frame.visible).toBe(true)
    host.handle(frame, { type: 'pin', invocation: frame.invocation, pinned: false })
    expect(frame.visible).toBe(false)
    expect(closed()).toBe(true)
  })

  it('with the block in the slot, its open leaves it hidden too', async () => {
    const floating = await readyFloating()
    const frame = await openBlock()
    host.handle(floating, { type: 'open', invocation: floating.invocation })
    expect(floating.visible).toBe(false)
    host.hideUnpinned('escape')
    expect(frame.visible).toBe(false)
    expect(floating.visible).toBe(false)
  })
})
