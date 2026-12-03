import { describe, it, expect, afterEach, beforeEach, vi } from 'vitest'
import { CLICK_GRANT_MS, FrameHost, type PreviewFrame, type ShowScope, type StepLanding } from './linkPreviewFrames'
import { readFrameMessage, type ShowTrigger } from './linkPreviewProtocol'
import { APP_FRAME_TAG } from '../appFrame/frameProtocol'
import { installFrameWindows, sentTo } from '../test/LinkPreviewFramesTestUtils'
import { AnsweringMode } from './answering/answeringMode'
import { setAnswersPage } from './answering/answersPage'

installFrameWindows()

const KEY = 'cards-app:cards'
const SCOPE: ShowScope = { slot: 'chat-7', origin: { ts: 't1' }, messages: true }
const rect = (top: number) => ({ left: 100, top, width: 40, height: 16 })
const SETUP = { place: 'Q4a · 1 of 3', keys: [], buttons: [] }

let host: FrameHost
let mode: AnsweringMode
let stop: () => void
let clearPage: () => void

beforeEach(() => {
  vi.useFakeTimers({ shouldAdvanceTime: true })
  mode = new AnsweringMode({
    granted: () => true,
    appTitle: (key) => key,
    // nosemgrep: javascript.browser.security.wildcard-postmessage-configuration.wildcard-postmessage-configuration -- a test's own frame in jsdom
    post: (frame, msg) => frame.el.contentWindow?.postMessage({ [APP_FRAME_TAG]: 1, ...msg }, '*'),
  })
  stop = mode.start()
  host = new FrameHost({
    mint: async () => ({ frame: '/app-frame/cards-app/lp/f/tok', capability: 'cap', ttl: 3600 }),
    theme: () => 'light',
    onFailed() {},
    onTextPatternsOff() {},
    onEscape() {},
    onFramesChanged() {},
    onAnswering: (frame, msg, gate, reply) => mode.onFrameMessage(frame, msg, gate, reply),
    onCardGone: (frame) => mode.cardGone(frame),
    relayedPress: (frame) => mode.takePress(frame),
  })
  clearPage = setAnswersPage({ slot: 'chat-7', chatTitle: 'garden-log', send: async () => ({ kind: 'sent' }) })
})
afterEach(() => {
  stop()
  clearPage()
  host.disposeAll()
  Reflect.deleteProperty(navigator, 'userActivation')
  document.body.replaceChildren()
  vi.useRealTimers()
})

/** A ready hover frame of the provider `key`. */
async function readyFrame(key = KEY): Promise<PreviewFrame> {
  const frame = host.hoverFrame(key, 'cards-app')
  host.handle(frame, { type: 'ready' })
  await frame.ready
  return frame
}
/** Show the label in `frame`; the card opens and pins itself, as a card that
 *  wants the answering mode does on a click. `byAct`: the host made the show for
 *  the person's act on the app's session control. */
async function shownPinned(frame: PreviewFrame, trigger: ShowTrigger, byAct = false) {
  expect(await host.show(frame, { text: '[Q4a]' }, rect(50), undefined, { trigger, scope: SCOPE, ...(byAct ? { byAct: true } : {}) })).toBe(true)
  host.handle(frame, { type: 'open', invocation: frame.invocation })
  host.handle(frame, { type: 'pin', invocation: frame.invocation, pinned: true })
}
/** A frame message as the frame posts it, read the way the host reads one. */
function fromFrame(frame: PreviewFrame, m: Record<string, unknown>) {
  const msg = readFrameMessage({ [APP_FRAME_TAG]: 1, invocation: frame.invocation, ...m })
  if (msg) host.handle(frame, msg)
}
let requests = 0
/** The card asks for the answering mode; no press was made in it. */
const enter = (frame: PreviewFrame, extra: Record<string, unknown> = {}) => {
  requests += 1
  fromFrame(frame, { type: 'answering', op: 'enter', request: requests, ...SETUP, ...extra })
}
/** How each `enter` of `frame` was answered, in order: `true`, or the refusal. */
const answers = (frame: PreviewFrame) =>
  sentTo(frame.el).filter((m) => m.type === 'answered').map((m) => (m.ok === true ? true : m.reason))

describe('FrameHost: the enter grant of a show made for the person\'s act on a session control', () => {
  it('lets that show\'s card enter the answering mode with no press in the card', async () => {
    const frame = await readyFrame()
    await shownPinned(frame, 'click', true)
    enter(frame)
    expect(answers(frame)).toEqual([true])
    expect(mode.state?.frame).toBe(frame)
  })

  it('lets exactly one enter pass: the second is refused as any enter without a press', async () => {
    const frame = await readyFrame()
    await shownPinned(frame, 'click', true)
    enter(frame)
    expect(mode.escape()).toBe(true)
    enter(frame)
    expect(answers(frame)).toEqual([true, 'no_click'])
    expect(mode.state).toBeNull()
  })

  it('is spent by the first enter even when the mode refuses it', async () => {
    const frame = await readyFrame()
    await shownPinned(frame, 'click', true)
    clearPage()
    enter(frame)
    clearPage = setAnswersPage({ slot: 'chat-7', chatTitle: 'garden-log', send: async () => ({ kind: 'sent' }) })
    enter(frame)
    expect(answers(frame)).toEqual(['not_on_screen', 'no_click'])
  })

  it('lets none pass once CLICK_GRANT_MS have gone by since the show', async () => {
    const frame = await readyFrame()
    await shownPinned(frame, 'click', true)
    vi.advanceTimersByTime(CLICK_GRANT_MS + 1)
    enter(frame)
    expect(answers(frame)).toEqual(['no_click'])
    expect(mode.state).toBeNull()
  })

  it('is not made by a hover show, nor by a click or tap on the label itself', async () => {
    for (const trigger of ['hover', 'click', 'tap'] as const) {
      const frame = await readyFrame(`cards-app:${trigger}`)
      await shownPinned(frame, trigger)
      enter(frame)
      expect(answers(frame)).toEqual(['no_click'])
    }
    expect(mode.state).toBeNull()
  })

  it('is not made by a hover show the host marks by mistake: only a click or tap show carries it', async () => {
    const frame = await readyFrame()
    await shownPinned(frame, 'hover', true)
    enter(frame)
    expect(answers(frame)).toEqual(['no_click'])
  })

  it('cannot be set by anything the frame sends', async () => {
    const frame = await readyFrame()
    await shownPinned(frame, 'click')
    fromFrame(frame, { type: 'show', byAct: true, trigger: 'click' })
    enter(frame, { byAct: true, pressed: true, enterGrant: { invocation: frame.invocation, at: performance.now() } })
    expect(answers(frame)).toEqual(['no_click'])
    expect(frame.enterGrant).toBeNull()
  })

  it('ends with a newer show of the frame, and an enter for an earlier show leaves it alone', async () => {
    const frame = await readyFrame()
    await shownPinned(frame, 'click', true)
    const granted = frame.invocation
    // A late message for a show before the granted one neither passes nor spends it.
    fromFrame(frame, { type: 'answering', op: 'enter', request: 900, invocation: granted - 1, ...SETUP })
    expect(frame.enterGrant).toEqual(expect.objectContaining({ invocation: granted }))
    // The card's own step shows it again: that show was not made for the act.
    expect(await host.show(frame, { text: '[Q5a]' }, rect(80), undefined, { trigger: 'step', scope: SCOPE })).toBe(true)
    expect(frame.enterGrant).toBeNull()
    enter(frame)
    expect(answers(frame).at(-1)).not.toBe(true)
    expect(mode.state).toBeNull()
  })

  it('outlives the pin, which ends the click grant: a card pins before it asks', async () => {
    const frame = await readyFrame()
    expect(await host.show(frame, { text: '[Q4a]' }, rect(50), undefined, { trigger: 'click', scope: SCOPE, byAct: true })).toBe(true)
    host.handle(frame, { type: 'open', invocation: frame.invocation })
    expect(frame.clickGrant).not.toBeNull()
    host.handle(frame, { type: 'pin', invocation: frame.invocation, pinned: true })
    expect(frame.clickGrant).toBeNull()
    expect(frame.enterGrant).not.toBeNull()
  })
})

describe('FrameHost: whether a card\'s step is still open', () => {
  it('is open from the step until its answer, not after it', async () => {
    const lands: StepLanding[] = []
    const stepping = new FrameHost({
      mint: async () => ({ frame: '/app-frame/cards-app/lp/f/tok', capability: 'cap', ttl: 3600 }),
      theme: () => 'light',
      onFailed() {},
      onTextPatternsOff() {},
      onEscape() {},
      onFramesChanged() {},
      onStep: (_key, _ask, hooks) => { lands.push(hooks); return () => {} },
    })
    const frame = stepping.hoverFrame(KEY, 'cards-app')
    stepping.handle(frame, { type: 'ready' })
    await frame.ready
    expect(await stepping.show(frame, { text: '[Q4a]' }, rect(50), undefined, { trigger: 'click', scope: SCOPE })).toBe(true)
    stepping.handle(frame, { type: 'open', invocation: frame.invocation })
    stepping.handle(frame, { type: 'pin', invocation: frame.invocation, pinned: true })
    Object.defineProperty(navigator, 'userActivation', { configurable: true, value: { isActive: true } })
    frame.el.tabIndex = 0
    frame.el.focus()
    expect(stepping.stepOpen()).toBe(false)
    const msg = readFrameMessage({ [APP_FRAME_TAG]: 1, type: 'step', invocation: frame.invocation, ts: 't9', text: '[Q6a]', request: 7 })
    if (msg) stepping.handle(frame, msg)
    expect(stepping.stepOpen()).toBe(true)
    lands[0].land(rect(90), { text: '[Q6a]' })
    lands[0].done(true)
    // The answer follows the card's new show, a few microtasks on.
    for (let i = 0; i < 8; i++) await Promise.resolve()
    expect(sentTo(frame.el).filter((m) => m.type === 'stepped')).toEqual([expect.objectContaining({ request: 7, ok: true })])
    expect(stepping.stepOpen()).toBe(false)
    stepping.disposeAll()
  })
})
