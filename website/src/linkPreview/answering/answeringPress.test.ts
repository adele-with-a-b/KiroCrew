import { describe, it, expect, afterEach, beforeEach, vi } from 'vitest'
import { FrameHost, type PreviewFrame, type ShowScope, type StepRequest } from '../linkPreviewFrames'
import { readFrameMessage, type MessageRef } from '../linkPreviewProtocol'
import { APP_FRAME_TAG } from '../../appFrame/frameProtocol'
import { installFrameWindows, sentTo } from '../../test/LinkPreviewFramesTestUtils'
import { AnsweringMode, RELAYED_PRESS_MS, enterSends } from './answeringMode'
import { setAnswersPage, type AnswersSend, type AnswersSendOutcome } from './answersPage'

// The person's own presses are the events `press()` makes; every other event is
// script-made, as one a page script dispatches would be.
const real = vi.hoisted(() => new WeakSet<Event>())
vi.mock('./personPress', () => ({ isPersonPress: (e: Event) => real.has(e) }))

installFrameWindows()

const KEY = 'cards-app:cards'
const OTHER = 'other-app:cards'
const SCOPE: ShowScope = { slot: 'chat-7', origin: { ts: 't1' }, messages: true }
const rect = (top: number) => ({ left: 100, top, width: 40, height: 16 })

let host: FrameHost
let mode: AnsweringMode
let stop: () => void
let clearPage: () => void
let now: number
let steps: StepRequest[]
let jumps: MessageRef[]
let sends: AnswersSend[]

beforeEach(() => {
  now = 5_000
  steps = []
  jumps = []
  sends = []
  mode = new AnsweringMode({
    granted: () => true,
    appTitle: (key) => key,
    // nosemgrep: javascript.browser.security.wildcard-postmessage-configuration.wildcard-postmessage-configuration -- a test's own frame in jsdom
    post: (frame, msg) => frame.el.contentWindow?.postMessage({ [APP_FRAME_TAG]: 1, ...msg }, '*'),
    now: () => now,
  })
  stop = mode.start()
  host = new FrameHost({
    mint: async () => ({ frame: '/app-frame/cards-app/lp/f/tok', capability: 'cap', ttl: 3600 }),
    theme: () => 'light',
    onFailed() {},
    onTextPatternsOff() {},
    onEscape() {},
    onFramesChanged() {},
    onStep: (_key, ask) => { steps.push(ask); return () => {} },
    onJump: (_app, target) => { jumps.push(target) },
    onAnswering: (frame, msg, gate, reply) => mode.onFrameMessage(frame, msg, gate, reply),
    onCardGone: (frame) => mode.cardGone(frame),
    relayedPress: (frame) => mode.takePress(frame),
  })
  clearPage = setAnswersPage({ slot: 'chat-7', chatTitle: 'garden-log', send: async (req) => { sends.push(req); return { kind: 'sent' } } })
})
afterEach(() => {
  stop()
  clearPage()
  host.disposeAll()
  Reflect.deleteProperty(navigator, 'userActivation')
  document.body.replaceChildren()
})

/** A ready, shown, opened and pinned card of `key`. */
async function pinnedCard(key = KEY, app = 'cards-app'): Promise<PreviewFrame> {
  const frame = host.hoverFrame(key, app)
  host.handle(frame, { type: 'ready' })
  await frame.ready
  expect(await host.show(frame, { text: '[Q4a]' }, rect(50), undefined, { trigger: 'click', scope: SCOPE })).toBe(true)
  host.handle(frame, { type: 'open', invocation: frame.invocation })
  host.handle(frame, { type: 'pin', invocation: frame.invocation, pinned: true })
  return frame
}
/** The person clicked in `frame`: a live activation with focus in the card. */
function clickedIn(frame: PreviewFrame) {
  Object.defineProperty(navigator, 'userActivation', { configurable: true, value: { isActive: true } })
  frame.el.tabIndex = 0
  frame.el.focus()
}
/** Focus is in Crew's own page, as it is while the person answers in Crew's line:
 *  the browser's activation is live (they are typing) but not in any card. */
function focusInCrewsLine() {
  const line = document.createElement('input')
  document.body.appendChild(line)
  line.focus()
}
/** A frame message as the frame posts it, read the way the host reads one. */
function fromFrame(frame: PreviewFrame, m: Record<string, unknown>) {
  const msg = readFrameMessage({ [APP_FRAME_TAG]: 1, invocation: frame.invocation, ...m })
  if (msg) host.handle(frame, msg)
}
const SETUP = { place: 'Q4a · 2 of 3', keys: [{ key: 'Tab', label: 'next' }], buttons: [{ id: 'later', label: 'Later' }] }
/** `frame`'s mode is on and focus has moved to Crew's line. */
async function modeOn(): Promise<PreviewFrame> {
  const frame = await pinnedCard()
  clickedIn(frame)
  fromFrame(frame, { type: 'answering', op: 'enter', request: 1, ...SETUP })
  expect(mode.state?.frame).toBe(frame)
  focusInCrewsLine()
  return frame
}
let requests = 100
const step = (frame: PreviewFrame) => {
  requests += 1
  fromFrame(frame, { type: 'step', ts: 't9', id: 'm9', text: '[Q6a]', request: requests })
}
const jump = (frame: PreviewFrame) => fromFrame(frame, { type: 'jump', ts: 't9', id: 'm9' })
/** Why `frame`'s steps were refused at the gate (`replaced` is a taken step a newer one ended). */
const refusals = (frame: PreviewFrame) =>
  sentTo(frame.el).filter((m) => m.type === 'stepped' && m.ok === false && m.reason !== 'replaced').map((m) => m.reason)
/** The person's own key or click on Crew's page. */
const press = () => { const e = new Event('keydown'); real.add(e); return e }

describe('the answering mode: a press Crew relayed lets its card move', () => {
  it('Enter, a declared key and a button in Crew’s line each let the card step, with focus in Crew’s line', async () => {
    const frame = await modeOn()
    mode.setLine('yes')
    mode.keep(press())
    step(frame)
    expect(mode.key('Tab', press())).toBe(true)
    step(frame)
    mode.button('later', press())
    step(frame)
    expect(refusals(frame)).toEqual([])
    expect(steps).toHaveLength(3)
    expect(steps[0]).toMatchObject({ slot: 'chat-7', target: { ts: 't9', id: 'm9' }, text: '[Q6a]' })
  })

  it('and lets it jump the chat', async () => {
    const frame = await modeOn()
    expect(mode.key('Tab', press())).toBe(true)
    jump(frame)
    expect(jumps).toEqual([{ ts: 't9', id: 'm9' }])
  })

  it('one press is one move: a second step or jump from it is refused, in either order', async () => {
    const frame = await modeOn()
    mode.keep(press())
    step(frame)
    step(frame)
    jump(frame)
    expect(steps).toHaveLength(1)
    expect(refusals(frame)).toEqual(['no_click'])
    expect(jumps).toEqual([])

    mode.keep(press())
    jump(frame)
    jump(frame)
    step(frame)
    expect(jumps).toHaveLength(1)
    expect(steps).toHaveLength(1)
    expect(refusals(frame)).toEqual(['no_click', 'no_click'])
  })

  it('two presses before the card moves are still one move', async () => {
    const frame = await modeOn()
    mode.keep(press())
    expect(mode.key('Tab', press())).toBe(true)
    step(frame)
    step(frame)
    expect(steps).toHaveLength(1)
    expect(refusals(frame)).toEqual(['no_click'])
  })

  it('a step refused for another reason still uses the press up', async () => {
    const frame = await modeOn()
    mode.keep(press())
    fromFrame(frame, { type: 'step', invocation: frame.invocation - 1, ts: 't9', text: '[Q6a]', request: 7 })
    step(frame)
    expect(refusals(frame)).toEqual(['not_shown', 'no_click'])
    expect(steps).toEqual([])
  })

  it('it lapses: good up to the bound, gone a millisecond past it, and never with a clock that ran back', async () => {
    const frame = await modeOn()
    mode.keep(press())
    now += RELAYED_PRESS_MS
    step(frame)
    expect(steps).toHaveLength(1)

    mode.keep(press())
    now += RELAYED_PRESS_MS + 1
    step(frame)
    mode.keep(press())
    now -= 1
    jump(frame)
    expect(steps).toHaveLength(1)
    expect(jumps).toEqual([])
    expect(refusals(frame)).toEqual(['no_click'])
    // A lapsed press is gone, not stored: nothing is left for a later ask.
    step(frame)
    expect(refusals(frame)).toEqual(['no_click', 'no_click'])
  })

  it('typing in Crew’s line is not a press: a draft lets nothing move', async () => {
    const frame = await modeOn()
    mode.setLine('y')
    mode.setLine('ye')
    step(frame)
    jump(frame)
    expect(refusals(frame)).toEqual(['no_click'])
    expect(steps).toEqual([])
    expect(jumps).toEqual([])
  })
})

describe('the answering mode: what never makes a press', () => {
  it('no message from the card does, whatever it says', async () => {
    const frame = await modeOn()
    const shapes: Record<string, unknown>[] = [
      { type: 'answering', op: 'update', place: 'pressed', pressed: true, press: 1 },
      { type: 'answering', op: 'hand', text: 'Q1a go', count: 1, rev: mode.state?.lineRev, pressed: true },
      { type: 'answering', op: 'enter', ...SETUP, pressed: true },
      { type: 'answering', op: 'kept', text: 'x' }, { type: 'answering', op: 'key', key: 'Tab' },
      { type: 'answering', op: 'button', id: 'later' }, { type: 'answering', op: 'press' },
      { type: 'answering', event: { kind: 'key', key: 'Tab' } }, { type: 'key', key: 'Tab' },
      { type: 'keydown', key: 'Enter' }, { type: 'click' }, { type: 'pressed' },
    ]
    for (const s of shapes) {
      fromFrame(frame, s)
      step(frame)
      jump(frame)
    }
    expect(steps).toEqual([])
    expect(jumps).toEqual([])
    expect(refusals(frame)).toEqual(shapes.map(() => 'no_click'))
    expect(mode.takePress(frame)).toBe(false)
  })

  it('a script-made event does not, and neither does a relay with no event', async () => {
    const frame = await modeOn()
    mode.keep(new Event('keydown'))
    step(frame)
    expect(mode.key('Tab', new KeyboardEvent('keydown', { key: 'Tab' }))).toBe(true)
    step(frame)
    mode.button('later', new MouseEvent('click'))
    step(frame)
    mode.keep()
    expect(mode.key('Tab')).toBe(true)
    mode.button('later')
    step(frame)
    jump(frame)
    expect(steps).toEqual([])
    expect(jumps).toEqual([])
    expect(refusals(frame)).toEqual(['no_click', 'no_click', 'no_click', 'no_click'])
  })

  it('a key the card did not declare, or a button it did not ask for, is not relayed and makes none', async () => {
    const frame = await modeOn()
    expect(mode.key('Ctrl+L', press())).toBe(false)
    mode.button('nope', press())
    step(frame)
    expect(refusals(frame)).toEqual(['no_click'])
  })

  it('another card cannot use it, and its ask leaves the press for the card it was relayed to', async () => {
    const frame = await modeOn()
    const other = await pinnedCard(OTHER, 'other-app')
    focusInCrewsLine()
    mode.keep(press())
    fromFrame(other, { type: 'step', ts: 't9', text: '[Q6a]', request: 3 })
    jump(other)
    expect(refusals(other)).toEqual(['no_click'])
    expect(steps).toEqual([])
    expect(jumps).toEqual([])
    step(frame)
    expect(steps).toHaveLength(1)
  })

  it.each([
    ['Escape', (f: PreviewFrame) => { void f; mode.escape() }],
    ['the card’s leave', (f: PreviewFrame) => fromFrame(f, { type: 'answering', op: 'leave' })],
    ['the chat on screen changing', (f: PreviewFrame) => { void f; clearPage(); clearPage = setAnswersPage({ slot: 'chat-9', chatTitle: 'other', send: async () => ({ kind: 'sent' }) }) }],
  ])('leaving the mode by %s clears it', async (_name, leave) => {
    const frame = await modeOn()
    mode.keep(press())
    leave(frame)
    expect(mode.state).toBeNull()
    step(frame)
    jump(frame)
    expect(refusals(frame)).toEqual(['no_click'])
    expect(steps).toEqual([])
    expect(jumps).toEqual([])
  })

  it('a press does not carry into a mode entered again', async () => {
    const frame = await modeOn()
    mode.keep(press())
    clickedIn(frame)
    fromFrame(frame, { type: 'answering', op: 'enter', request: 2, ...SETUP })
    focusInCrewsLine()
    step(frame)
    expect(refusals(frame)).toEqual(['no_click'])
  })

  it('it never starts the mode: enter still needs the click in the card, and leaves the press alone', async () => {
    const frame = await modeOn()
    mode.keep(press())
    fromFrame(frame, { type: 'answering', op: 'enter', request: 9, ...SETUP })
    expect(sentTo(frame.el).filter((m) => m.type === 'answered' && m.request === 9)).toEqual([
      expect.objectContaining({ ok: false, reason: 'no_click' }),
    ])
    step(frame)
    expect(steps).toHaveLength(1)
  })
})

describe('outside the answering mode the gate is as it was', () => {
  it('no mode: a step or jump needs the click in the card, and a click moves it as before', async () => {
    const frame = await pinnedCard()
    focusInCrewsLine()
    step(frame)
    jump(frame)
    expect(refusals(frame)).toEqual(['no_click'])
    expect(steps).toEqual([])
    expect(jumps).toEqual([])

    clickedIn(frame)
    step(frame)
    step(frame)
    jump(frame)
    jump(frame)
    expect(steps).toHaveLength(2)
    expect(jumps).toHaveLength(2)
    expect(refusals(frame)).toEqual(['no_click'])
  })

  it('a host with no answering mode asks nothing and refuses as before', async () => {
    host.disposeAll()
    host = new FrameHost({
      mint: async () => ({ frame: '/app-frame/cards-app/lp/f/tok', capability: 'cap', ttl: 3600 }),
      theme: () => 'light',
      onFailed() {},
      onTextPatternsOff() {},
      onEscape() {},
      onFramesChanged() {},
      onStep: (_key, ask) => { steps.push(ask); return () => {} },
      onJump: (_app, target) => { jumps.push(target) },
    })
    const frame = await pinnedCard()
    focusInCrewsLine()
    step(frame)
    jump(frame)
    expect(refusals(frame)).toEqual(['no_click'])
    expect(steps).toEqual([])
    expect(jumps).toEqual([])
  })

  it('in the mode, a click in the card still moves it with no press relayed', async () => {
    const frame = await modeOn()
    clickedIn(frame)
    step(frame)
    jump(frame)
    expect(steps).toHaveLength(1)
    expect(jumps).toHaveLength(1)
  })
})

describe('the answering mode: Enter at the last open question sends every kept answer', () => {
  const KEPT = 'after lunch'
  const BEFORE = 'Q1a yes.'
  const WHOLE = 'Q1a yes. Q2a after lunch.'
  const SENT = { text: WHOLE, count: 2, app: KEY }

  const state = () => {
    const s = mode.state
    if (!s) throw new Error('the mode is not on')
    return s
  }
  /** A `hand` as the card posts it, for the line as it stands unless `extra` names a `rev`. */
  const hand = (frame: PreviewFrame, text: string, count: number, extra: Record<string, unknown> = {}) => {
    requests += 1
    fromFrame(frame, { type: 'answering', op: 'hand', request: requests, text, count, rev: mode.state?.lineRev, ...extra })
  }
  /** What the card's last call was answered: true, or why not. */
  const answered = (frame: PreviewFrame) => {
    const reply = sentTo(frame.el).filter((m) => m.type === 'answered').pop()
    return reply?.ok === true ? true : reply?.reason
  }
  /** Lets a started send be answered. No timer: the page's send is already resolved. */
  const settle = async () => { for (let i = 0; i < 10; i += 1) await Promise.resolve() }
  const last = (frame: PreviewFrame, extra: Record<string, unknown> = { last: true }) => {
    requests += 1
    fromFrame(frame, { type: 'answering', op: 'update', request: requests, ...extra })
  }
  /** The person's words for the one open question are in Crew's line, and the
   *  card handed the one answer kept before, with one question left. */
  function typed(frame: PreviewFrame) {
    mode.setLine(KEPT)
    hand(frame, BEFORE, 1, { left: 1 })
  }
  /** The mode on at the last open question, the words for it typed. */
  async function atLast(): Promise<PreviewFrame> {
    const frame = await modeOn()
    last(frame)
    typed(frame)
    expect(enterSends(state())).toBe(2)
    return frame
  }
  /** The control each breaking case ends on: from here the person's own Enter
   *  still sends, once, so the case held back a send that was otherwise there. */
  async function ownEnterSends(frame: PreviewFrame) {
    const before = sends.length
    typed(frame)
    mode.keep(press())
    hand(frame, WHOLE, 2, { left: 0 })
    await settle()
    expect(sends.slice(before)).toEqual([SENT])
    expect(mode.state).toBeNull()
  }

  it('the person’s own Enter keeps the words, and the card’s hand for that line sends them all, once', async () => {
    const frame = await atLast()
    mode.keep(press())
    expect(state().line).toBe('')
    await settle()
    expect(sends).toEqual([])
    hand(frame, WHOLE, 2, { left: 0 })
    hand(frame, WHOLE, 2, { left: 0 })
    expect(answered(frame)).toBe('busy')
    await settle()
    expect(sends).toEqual([SENT])
    expect(mode.state).toBeNull()
    const told = sentTo(frame.el).filter((m) => m.type === 'answering').map((m) => m.event as { kind: string })
    expect(told.filter((e) => e.kind === 'ended')).toEqual([{ kind: 'ended', why: 'sent' }])
  })

  it('with no Enter of the person pending, a hand sends nothing, whatever it says', async () => {
    const frame = await atLast()
    hand(frame, WHOLE, 2, { left: 0 })
    hand(frame, WHOLE, 2, { left: 0, last: true, send: true, press: true })
    await settle()
    expect(sends).toEqual([])
    expect(state().note).toBeNull()
    await ownEnterSends(frame)
  })

  it('a script-made Enter arms nothing, and neither does a held key repeating', async () => {
    const frame = await atLast()
    mode.keep(new Event('keydown'))
    hand(frame, WHOLE, 2, { left: 0 })
    typed(frame)
    const held = new KeyboardEvent('keydown', { key: 'Enter', repeat: true })
    real.add(held)
    mode.keep(held)
    hand(frame, WHOLE, 2, { left: 0 })
    await settle()
    expect(sends).toEqual([])
    expect(state().note).toBeNull()
    await ownEnterSends(frame)
  })

  it.each<[string, Record<string, unknown>]>([
    ['above 0', { left: 1 }],
    ['not said', {}],
    ['a string', { left: '0' }],
    ['a fraction', { left: 0.5 }],
    ['below 0', { left: -1 }],
    ['null', { left: null }],
  ])('a hand whose left is %s sends nothing and uses the press up: the words stay kept', async (_name, extra) => {
    const frame = await atLast()
    mode.keep(press())
    hand(frame, WHOLE, 2, extra)
    await settle()
    expect(sends).toEqual([])
    expect(state().note).toBe('kept')
    expect(state().handed).toMatchObject({ text: WHOLE, count: 2 })
    // One press, one hand: a second hand that says 0 is no press of theirs.
    hand(frame, WHOLE, 2, { left: 0 })
    await settle()
    expect(sends).toEqual([])
    await ownEnterSends(frame)
  })

  it('a hand built from an older line sends nothing; the hand for the press’s own line does', async () => {
    const frame = await atLast()
    const older = state().lineRev
    mode.keep(press())
    hand(frame, WHOLE, 2, { left: 0, rev: older })
    expect(answered(frame)).toBe('stale')
    await settle()
    expect(sends).toEqual([])
    hand(frame, WHOLE, 2, { left: 0 })
    await settle()
    expect(sends).toEqual([SENT])
  })

  it.each<[string, number, number]>([
    ['at the end of the window', RELAYED_PRESS_MS, 1],
    ['a millisecond after the window', RELAYED_PRESS_MS + 1, 0],
    ['long after it', 60_000, 0],
    ['on a clock that went back', -1, 0],
  ])('a hand %s: %i ms after the press, %i sent', async (_name, later, count) => {
    const frame = await atLast()
    mode.keep(press())
    now += later
    hand(frame, WHOLE, 2, { left: 0 })
    await settle()
    expect(sends).toHaveLength(count)
    if (count) return
    // Kept, not sent, and Shift+Enter is the way on: it sends what was handed.
    expect(state().note).toBe('kept')
    expect(state().handed).toMatchObject({ text: WHOLE, count: 2, left: 0 })
    await mode.pressSend()
    expect(sends).toEqual([SENT])
  })

  it('a handed text without the words they just kept is not sent', async () => {
    const frame = await atLast()
    mode.keep(press())
    hand(frame, 'Q1a yes. Q2a something else.', 2, { left: 0 })
    await settle()
    expect(sends).toEqual([])
    expect(state().note).toBe('kept')
    await ownEnterSends(frame)
  })

  it.each<[string, string, number, true | string]>([
    ['with no answer', '', 0, true],
    ['that would act as more than text', '/clear after lunch', 1, 'not_literal'],
  ])('a hand %s uses the press up with nothing sent', async (_name, text, count, reply) => {
    const frame = await atLast()
    mode.keep(press())
    hand(frame, text, count, { left: 0 })
    expect(answered(frame)).toBe(reply)
    expect(state().note).toBe('kept')
    hand(frame, WHOLE, 2, { left: 0 })
    await settle()
    expect(sends).toEqual([])
    await ownEnterSends(frame)
  })

  it.each<[string, () => void]>([
    ['typing in the line', () => { mode.setLine('after lunch, or later') }],
    ['a declared key', () => { mode.key('Tab', press()) }],
    ['a key the card did not declare', () => { mode.key('Ctrl+L', press()) }],
    ['a card button', () => { mode.button('later', press()) }],
    ['Shift+Enter before the card handed', () => { void mode.pressSend() }],
  ])('%s after the Enter drops the press: the card’s hand sends nothing', async (_name, then) => {
    const frame = await atLast()
    mode.keep(press())
    then()
    hand(frame, WHOLE, 2, { left: 0 })
    await settle()
    expect(sends).toEqual([])
    await ownEnterSends(frame)
  })

  it.each<[string, (frame: PreviewFrame) => void]>([
    ['Escape', (_frame: PreviewFrame) => { mode.escape() }],
    ['the card’s leave', (frame: PreviewFrame) => { fromFrame(frame, { type: 'answering', op: 'leave' }) }],
    ['the card going', (frame: PreviewFrame) => { mode.cardGone(frame) }],
  ])('%s after the Enter ends the mode with nothing sent', async (_name, end) => {
    const frame = await atLast()
    mode.keep(press())
    end(frame)
    hand(frame, WHOLE, 2, { left: 0 })
    await settle()
    expect(mode.state).toBeNull()
    expect(sends).toEqual([])
  })

  it('where the card does not say last, or stops saying it, Enter only keeps', async () => {
    const frame = await modeOn()
    typed(frame)
    expect(enterSends(state())).toBe(0)
    mode.keep(press())
    hand(frame, WHOLE, 2, { left: 0 })
    last(frame)
    typed(frame)
    expect(enterSends(state())).toBe(2)
    // An update that does not say it again clears it.
    last(frame, { place: 'Q2a · 2 of 2' })
    expect(state().setup.last).toBeUndefined()
    expect(enterSends(state())).toBe(0)
    mode.keep(press())
    hand(frame, WHOLE, 2, { left: 0 })
    last(frame, { last: 'true' })
    typed(frame)
    expect(enterSends(state())).toBe(0)
    await settle()
    expect(sends).toEqual([])
    last(frame)
    await ownEnterSends(frame)
  })

  it.each<[string, string]>([['an empty line', ''], ['a line of spaces', '   ']])('Enter on %s arms nothing', async (_name, line) => {
    const frame = await atLast()
    mode.setLine(line)
    hand(frame, BEFORE, 1, { left: 1 })
    expect(enterSends(state())).toBe(0)
    mode.keep(press())
    hand(frame, BEFORE, 1, { left: 0 })
    await settle()
    expect(sends).toEqual([])
    expect(state().note).toBeNull()
    await ownEnterSends(frame)
  })

  // The card builds its text from the words it was told (`kept`), and Crew reads
  // that text cleaned (`readOfferedText`): a character the cleaning drops is gone
  // from the text, so the kept words are compared in that same form.
  it.each<[string, string]>([
    ['a zero-width space', 'after\u200b lunch'],
    ['a direction mark', 'after \u202elunch'],
    ['a control character', 'after\u0007 lunch'],
  ])('a line with %s inside sends on Enter, as the same line without it does', async (_name, line) => {
    const frame = await atLast()
    mode.setLine(line)
    hand(frame, BEFORE, 1, { left: 1 })
    expect(enterSends(state())).toBe(2)
    mode.keep(press())
    hand(frame, `${BEFORE} Q2a ${line}.`, 2, { left: 0 })
    await settle()
    expect(sends).toEqual([SENT])
    expect(mode.state).toBeNull()
  })

  it.each<[string, string]>([
    ['a zero-width space alone', '\u200b'],
    ['dropped characters and spaces', ' \u200b \u202e\u0007 '],
  ])('Enter on a line of %s arms nothing, as on an empty line', async (_name, line) => {
    const frame = await atLast()
    mode.setLine(line)
    hand(frame, BEFORE, 1, { left: 1 })
    expect(enterSends(state())).toBe(0)
    mode.keep(press())
    hand(frame, BEFORE, 1, { left: 0 })
    await settle()
    expect(sends).toEqual([])
    expect(state().note).toBeNull()
    await ownEnterSends(frame)
  })

  it.each<[string, string]>([
    ['a tab', 'after\tlunch'],
    ['a line feed', 'after\nlunch'],
  ])('a line with %s inside still sends on Enter: the cleaning keeps it', async (_name, line) => {
    const frame = await atLast()
    mode.setLine(line)
    hand(frame, BEFORE, 1, { left: 1 })
    mode.keep(press())
    hand(frame, `${BEFORE} Q2a ${line}.`, 2, { left: 0 })
    await settle()
    expect(sends).toEqual([{ text: `${BEFORE} Q2a ${line}.`, count: 2, app: KEY }])
  })

  it('a clean line is armed as typed, trimmed: its words must be in the text as typed', async () => {
    const frame = await atLast()
    mode.setLine('  after  lunch ')
    hand(frame, BEFORE, 1, { left: 1 })
    mode.keep(press())
    hand(frame, WHOLE, 2, { left: 0 })
    await settle()
    expect(sends).toEqual([])
    expect(state().note).toBe('kept')
    mode.setLine('  after  lunch ')
    hand(frame, BEFORE, 1, { left: 1 })
    mode.keep(press())
    hand(frame, 'Q1a yes. Q2a after  lunch.', 2, { left: 0 })
    await settle()
    expect(sends).toEqual([{ text: 'Q1a yes. Q2a after  lunch.', count: 2, app: KEY }])
  })

  it('entered at the last question with nothing handed yet, Enter sends the one answer', async () => {
    const frame = await pinnedCard()
    clickedIn(frame)
    fromFrame(frame, { type: 'answering', op: 'enter', request: 1, ...SETUP, last: true })
    focusInCrewsLine()
    expect(enterSends(state())).toBe(0)
    mode.setLine('yes')
    expect(enterSends(state())).toBe(1)
    mode.keep(press())
    hand(frame, 'Q1a yes', 1, { left: 0 })
    await settle()
    expect(sends).toEqual([{ text: 'Q1a yes', count: 1, app: KEY }])
  })

  it('the words read "send N answers" only where what the card handed agrees', async () => {
    const frame = await atLast()
    hand(frame, WHOLE, 2, { left: 0 })
    expect(enterSends(state())).toBe(2)
    // None left, and the words in Crew's line are not in what the card handed.
    hand(frame, BEFORE, 1, { left: 0 })
    expect(enterSends(state())).toBe(0)
    hand(frame, BEFORE, 1, { left: 2 })
    expect(enterSends(state())).toBe(0)
    hand(frame, BEFORE, 1)
    expect(enterSends(state())).toBe(0)
    hand(frame, '', 0, { left: 0 })
    expect(enterSends(state())).toBe(0)
    hand(frame, '', 0, { left: 1 })
    expect(enterSends(state())).toBe(1)
  })

  // A hand answers one line number, and each change of the line moves it on, so
  // the last hand Crew took can be for the line one character ago.
  /** None left, the card's hand taken for the line one character short of the
   *  words, then the last character typed: that hand lags the line. */
  function lagging(frame: PreviewFrame) {
    mode.setLine('after lunc')
    hand(frame, 'Q1a yes. Q2a after lunc.', 2, { left: 0 })
    mode.setLine(KEPT)
    expect(state().handed?.rev).toBe(state().lineRev - 1)
  }

  it('a fast Enter, the last hand for the line one character ago: Enter arms, and the hand for the kept line sends', async () => {
    const frame = await modeOn()
    last(frame)
    lagging(frame)
    expect(enterSends(state())).toBe(2)
    mode.keep(press())
    hand(frame, WHOLE, 2, { left: 0 })
    await settle()
    expect(sends).toEqual([SENT])
    expect(mode.state).toBeNull()
  })

  it('a hand for the line as it stands, none left, without its words: Enter only keeps', async () => {
    const frame = await modeOn()
    last(frame)
    mode.setLine(KEPT)
    hand(frame, BEFORE, 1, { left: 0 })
    expect(enterSends(state())).toBe(0)
    mode.keep(press())
    hand(frame, BEFORE, 1, { left: 0 })
    await settle()
    expect(sends).toEqual([])
    expect(state().note).toBeNull()
  })

  it('a lagging hand, then a hand for the kept line without the words: armed, not sent, and the line says kept', async () => {
    const frame = await modeOn()
    last(frame)
    lagging(frame)
    expect(enterSends(state())).toBe(2)
    mode.keep(press())
    hand(frame, BEFORE, 1, { left: 0 })
    await settle()
    expect(sends).toEqual([])
    expect(state().note).toBe('kept')
  })

  it('a card that says last and then never hands: nothing is sent, however long', async () => {
    await atLast()
    mode.keep(press())
    now += 60_000
    await settle()
    expect(sends).toEqual([])
    expect(state()).toMatchObject({ status: 'on', line: '' })
  })

  it('Enter while that send is in flight does nothing: one press, one send', async () => {
    let release: (outcome: AnswersSendOutcome) => void = () => {}
    clearPage()
    clearPage = setAnswersPage({
      slot: 'chat-7', chatTitle: 'garden-log',
      send: (req) => { sends.push(req); return new Promise<AnswersSendOutcome>((r) => { release = r }) },
    })
    const frame = await atLast()
    mode.keep(press())
    hand(frame, WHOLE, 2, { left: 0 })
    expect(state().status).toBe('sending')
    mode.keep(press())
    mode.setLine('again')
    hand(frame, WHOLE, 2, { left: 0 })
    expect(answered(frame)).toBe('busy')
    release({ kind: 'sent' })
    await settle()
    expect(sends).toEqual([SENT])
    expect(mode.state).toBeNull()
  })
})
