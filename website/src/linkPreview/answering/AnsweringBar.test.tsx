import { describe, it, expect, afterEach, beforeEach, onTestFinished, vi } from 'vitest'
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import type { PreviewFrame } from '../linkPreviewFrames'
import type { ToFrame } from '../linkPreviewProtocol'
import { BlockBox, blockBarRoot } from '../linkPreviewBlock'
import { attachUserScrollIntent } from '../../utils/searchScroll'
import { resetTextPatternsForTest, setLinkPreviewTextPatterns, setTextPatternWorkerFactoryForTest } from '../textPatterns'
import { scanTexts, type FromWorker, type ToWorker } from '../textPatternScan'
import { AnsweringMode } from './answeringMode'
import type { AnsweringSetup } from './answeringProtocol'
import { setAnswersPage, type AnswersSend, type AnswersSendOutcome } from './answersPage'
import AnsweringBar from './AnsweringBar'

// Script-made events stand in for the person's own presses here, except where a
// test says the press is not theirs.
const trust = vi.hoisted(() => ({ all: true }))
vi.mock('./personPress', () => ({ isPersonPress: () => trust.all }))

const KEY = 'cards-app:cards'
let mode: AnsweringMode
let stop: () => void
let clearPage: () => void
let sends: AnswersSend[]
let told: ToFrame[]
let frame: PreviewFrame

const setup = { place: 'Q4a · 2 of 3', hint: '⇥ take the offer', keys: [{ key: 'Tab', label: 'go' }], buttons: [{ id: 'go', label: 'go', hint: '⇥' }, { id: 'later', label: 'later' }], keepAt: 1 }

function enter() {
  act(() => {
    mode.onFrameMessage(frame, { type: 'answering', op: 'enter', invocation: 1, setup }, { slot: 'chat-7', messages: true }, () => {})
  })
}
/** The card hands its message for the line as it stands; `left` when it says how many questions are open. */
function hand(text: string, count: number, left?: number) {
  act(() => {
    mode.onFrameMessage(frame, { type: 'answering', op: 'hand', invocation: 1, text, count, rev: mode.state?.lineRev ?? 0, ...(left === undefined ? {} : { left }) }, null, () => {})
  })
}
const line = () => screen.getByTestId('answering-line') as HTMLInputElement
const press = async (el: Element, init: KeyboardEventInit) => { await act(async () => { fireEvent.keyDown(el, init) }) }

beforeEach(() => {
  trust.all = true
  sends = []
  told = []
  const el = document.createElement('iframe')
  el.getBoundingClientRect = () => ({ left: 100, top: 50, width: 600, height: 300, right: 700, bottom: 350, x: 100, y: 50, toJSON() {} })
  document.body.appendChild(el)
  frame = { key: KEY, appName: 'cards-app', el } as unknown as PreviewFrame
  // A set clock: no test here waits on the time between a press and the card's answer.
  mode = new AnsweringMode({ granted: () => true, appTitle: () => 'Answer Cards', post: (_f, msg) => told.push(msg), now: () => 5_000 })
  stop = mode.start()
  clearPage = setAnswersPage({ slot: 'chat-7', chatTitle: 'garden-log', send: async (req) => { sends.push(req); return { kind: 'sent' } } })
  render(<AnsweringBar mode={mode} />)
})
afterEach(() => {
  cleanup()
  stop()
  clearPage()
  document.body.replaceChildren()
})

describe('AnsweringBar', () => {
  it('draws Crew’s line, the exact words with the count and the chat, and the buttons with keep, next', () => {
    enter()
    expect(document.activeElement).toBe(line())
    expect(screen.getByTestId('answering-nothing').textContent).toBe('Nothing kept yet')
    hand('Q1a yes, after lunch. Q6a skip.', 2)
    expect(screen.getByTestId('answering-preview').textContent).toContain('2 answers to garden-log')
    expect(screen.getByTestId('answering-preview-text').textContent).toBe('Q1a yes, after lunch. Q6a skip.')
    const row = screen.getAllByRole('button').filter((b) => b.closest('[data-testid="answering-bar"]') && b.dataset.testid !== 'answering-preview-text')
    expect(row.map((b) => b.textContent)).toEqual(['go⇥', 'keep, next↵', 'later'])
    expect(screen.getByTestId('answering-mode-line').textContent).toContain('Q4a · 2 of 3')
  })

  it('floats fixed under a floating card; under a card that stands as a block it is drawn in the block’s own box', () => {
    enter()
    const floating = screen.getByTestId('answering-bar')
    expect(floating.dataset.placement).toBe('floating')
    expect(floating.className).toContain('fixed')
    expect(floating.style.width).toBe('600px')
    act(() => { mode.escape() })
    expect(screen.queryByTestId('answering-bar')).toBeNull()
    // The card's frame in a block's box, as `FrameHost` puts it.
    const holder = document.createElement('div')
    document.body.append(holder)
    const box = new BlockBox(holder, KEY, () => {})
    box.frameRoot.append(frame.el)
    enter()
    const bar = screen.getByTestId('answering-bar')
    expect(bar.dataset.placement).toBe('block')
    expect(bar.parentElement).toBe(blockBarRoot(frame.el))
    expect(box.el.contains(bar)).toBe(true)
    expect(bar.className).not.toContain('fixed')
    expect(bar.style.width).toBe('')
    expect(document.activeElement).toBe(line())
    box.dispose()
  })

  it('while Shift is held keep, next reads send prompt; Shift+click on it sends', async () => {
    enter()
    hand('Q1a go', 1)
    await press(document.body, { key: 'Shift', shiftKey: true })
    expect(screen.getByTestId('answering-keep').textContent).toContain('send prompt')
    await act(async () => { fireEvent.click(screen.getByTestId('answering-keep'), { shiftKey: true }) })
    expect(sends).toEqual([{ text: 'Q1a go', count: 1, app: 'Answer Cards' }])
  })

  it('Shift+Enter in the line sends exactly what the whole-message view shows, once', async () => {
    const text = 'Q1a yes, after lunch.\nQ6a skip — «ok» 🌱  two  spaces'
    enter()
    hand(text, 2)
    fireEvent.click(screen.getByTestId('answering-preview-text'))
    const shown = screen.getByTestId('answering-preview-full').textContent
    const el = line()
    await press(el, { key: 'Enter', shiftKey: true })
    await press(el, { key: 'Enter', shiftKey: true })
    await press(document.body, { key: 'Enter', shiftKey: true })
    expect(sends).toEqual([{ text, count: 2, app: 'Answer Cards' }])
    expect(sends[0].text).toBe(shown)
    expect(screen.queryByTestId('answering-bar')).toBeNull()
  })

  it('a held key repeating, or a press that is not the person’s, sends nothing', async () => {
    enter()
    hand('Q1a go', 1)
    await press(line(), { key: 'Enter', shiftKey: true, repeat: true })
    trust.all = false
    await press(line(), { key: 'Enter', shiftKey: true })
    await act(async () => { fireEvent.click(screen.getByTestId('answering-keep'), { shiftKey: true }) })
    await press(document.body, { key: 'Enter', shiftKey: true })
    expect(sends).toEqual([])
    expect(mode.state?.status).toBe('on')
  })

  it('with nothing kept, Shift+Enter sends nothing and the line says so', async () => {
    enter()
    await press(line(), { key: 'Enter', shiftKey: true })
    expect(sends).toEqual([])
    expect(screen.getByTestId('answering-nothing').className).toContain('text-warn')
  })

  it('Enter keeps the line’s words and empties it; a declared key goes to the card', async () => {
    enter()
    fireEvent.change(line(), { target: { value: 'yes, after lunch' } })
    await press(line(), { key: 'Enter' })
    await press(line(), { key: 'Tab', code: 'Tab' })
    expect(line().value).toBe('')
    expect(told.map((m) => (m.type === 'answering' ? m.event : m))).toEqual([
      { kind: 'draft', text: 'yes, after lunch', rev: 1 },
      { kind: 'kept', text: 'yes, after lunch', rev: 2 },
      { kind: 'key', key: 'Tab' },
    ])
    expect(sends).toEqual([])
  })

  it('Enter, a declared key, keep, next and a card button are each noted as the person’s press for the card, once', async () => {
    enter()
    expect(mode.takePress(frame)).toBe(false)
    const presses: (() => Promise<void> | void)[] = [
      () => press(line(), { key: 'Enter' }),
      () => press(line(), { key: 'Tab', code: 'Tab' }),
      () => press(document.body, { key: 'Tab', code: 'Tab' }),
      () => { fireEvent.click(screen.getByTestId('answering-keep')) },
      () => { fireEvent.click(screen.getAllByTestId('answering-button')[1]) },
    ]
    for (const p of presses) {
      await p()
      expect(mode.takePress(frame)).toBe(true)
      expect(mode.takePress(frame)).toBe(false)
    }
    // Typing, Shift, and opening the whole message are not presses for the card.
    fireEvent.change(line(), { target: { value: 'yes' } })
    await press(document.body, { key: 'Shift', shiftKey: true })
    expect(mode.takePress(frame)).toBe(false)
  })

  it('a key or click that is not the person’s is told to the card but noted as no press', async () => {
    enter()
    trust.all = false
    await press(line(), { key: 'Enter' })
    await press(line(), { key: 'Tab', code: 'Tab' })
    fireEvent.click(screen.getByTestId('answering-keep'))
    fireEvent.click(screen.getAllByTestId('answering-button')[1])
    expect(told.map((m) => (m.type === 'answering' ? m.event.kind : m.type))).toEqual(['kept', 'key'])
    expect(mode.takePress(frame)).toBe(false)
  })

  it('back at a question they answered, Crew’s line holds the words they kept there, to edit', async () => {
    const at = (question: string) => act(() => {
      mode.onFrameMessage(frame, { type: 'answering', op: 'update', invocation: 1, setup: { question } }, null, () => {})
    })
    enter()
    at('q1')
    fireEvent.change(line(), { target: { value: 'yes, after lunch' } })
    await press(line(), { key: 'Enter' })
    at('q2')
    expect(line().value).toBe('')
    at('q1')
    expect(line().value).toBe('yes, after lunch')
    expect(document.activeElement).toBe(line())
    fireEvent.change(line(), { target: { value: 'yes, after lunch, at two' } })
    await press(line(), { key: 'Enter' })
    expect(told.at(-1)).toEqual({ type: 'answering', event: { kind: 'kept', text: 'yes, after lunch, at two', rev: mode.state?.lineRev } })
  })

  it('typing they left at a question is in Crew’s line again when the card comes back to it', () => {
    const at = (question: string) => act(() => {
      mode.onFrameMessage(frame, { type: 'answering', op: 'update', invocation: 1, setup: { question } }, null, () => {})
    })
    enter()
    at('q1')
    fireEvent.change(line(), { target: { value: 'half an ans' } })
    at('q2')
    expect(line().value).toBe('')
    at('q1')
    expect(line().value).toBe('half an ans')
    expect(document.activeElement).toBe(line())
  })

  it('tells the card’s host how tall the bar under the card is, and gives the room back when the mode ends', async () => {
    cleanup()
    const reserved: Array<[PreviewFrame, number]> = []
    const height = vi.spyOn(HTMLElement.prototype, 'offsetHeight', 'get').mockReturnValue(130)
    render(<AnsweringBar mode={mode} reserve={(f, px) => reserved.push([f, px])} />)
    enter()
    expect(reserved.length).toBeGreaterThan(0)
    expect(reserved.every(([f, px]) => f === frame && px === 130)).toBe(true)
    await press(line(), { key: 'Escape' })
    expect(reserved.at(-1)).toEqual([frame, 0])
    height.mockRestore()
  })

  it('Escape leaves the mode and sends nothing', async () => {
    enter()
    hand('Q1a go', 1)
    await press(line(), { key: 'Escape' })
    expect(screen.queryByTestId('answering-bar')).toBeNull()
    expect(sends).toEqual([])
    expect(told.at(-1)).toEqual({ type: 'answering', event: { kind: 'ended', why: 'escaped' } })
  })

  it('Home and End in Crew’s line move its caret and go no further, so the chat the line stands in is not scrolled', async () => {
    enter()
    const seen: string[] = []
    const onKey = (e: KeyboardEvent) => { seen.push(e.key) }
    document.body.addEventListener('keydown', onKey)
    onTestFinished(() => document.body.removeEventListener('keydown', onKey))
    await act(async () => { fireEvent.change(line(), { target: { value: 'both beds' } }) })
    line().setSelectionRange(4, 4)
    const home = new KeyboardEvent('keydown', { key: 'Home', bubbles: true, cancelable: true })
    await act(async () => { line().dispatchEvent(home) })
    expect(home.defaultPrevented).toBe(true)
    expect([line().selectionStart, line().selectionEnd]).toEqual([0, 0])
    const end = new KeyboardEvent('keydown', { key: 'End', shiftKey: true, bubbles: true, cancelable: true })
    await act(async () => { line().dispatchEvent(end) })
    expect(end.defaultPrevented).toBe(true)
    expect([line().selectionStart, line().selectionEnd]).toEqual([0, 9])
    expect(seen).toEqual([])
    expect(line().value).toBe('both beds')
    expect(mode.state).not.toBeNull()
  })

  it('keys typed in Crew’s line under a block are not the reader’s scroll of the chat it stands in; a page key is, and Escape still leaves', async () => {
    // The card's frame in a block's box inside a chat's scroller, as `FrameHost` puts it.
    const sc = document.createElement('div')
    const holder = document.createElement('div')
    sc.append(holder)
    document.body.append(sc)
    const box = new BlockBox(holder, KEY, () => {})
    box.frameRoot.append(frame.el)
    const intents: Array<string | undefined> = []
    const detach = attachUserScrollIntent(sc, (dir) => { intents.push(dir) })
    onTestFinished(() => { detach(); box.dispose() })
    enter()
    expect(sc.contains(line())).toBe(true)
    for (const key of [' ', 'ArrowUp', 'ArrowDown', 'ArrowLeft', 'ArrowRight', 'Home', 'End', 'a']) await press(line(), { key })
    expect(intents).toEqual([])
    await press(line(), { key: 'PageDown' })
    expect(intents).toEqual(['down'])
    await press(line(), { key: 'Escape' })
    expect(mode.state).toBeNull()
    expect(sends).toEqual([])
  })

  it('the message box keeps its own keys: Shift+Enter there neither sends nor is taken', async () => {
    const box = document.createElement('textarea')
    box.setAttribute('data-composer-input', '')
    box.value = 'remind me about the seeds'
    document.body.appendChild(box)
    enter()
    hand('Q1a go', 1)
    box.focus()
    const ev = new KeyboardEvent('keydown', { key: 'Enter', shiftKey: true, bubbles: true, cancelable: true })
    await act(async () => { box.dispatchEvent(ev) })
    expect(ev.defaultPrevented).toBe(false)
    expect(sends).toEqual([])
    expect(box.value).toBe('remind me about the seeds')
    // On the page itself (no text field) the mode holds Shift+Enter.
    box.blur()
    await press(document.body, { key: 'Enter', shiftKey: true })
    expect(sends).toEqual([{ text: 'Q1a go', count: 1, app: 'Answer Cards' }])
    expect(box.value).toBe('remind me about the seeds')
  })
})

describe('AnsweringBar mode line and preview line', () => {
  function enterWith(keys: AnsweringSetup['keys']) {
    act(() => {
      mode.onFrameMessage(frame, { type: 'answering', op: 'enter', invocation: 1, setup: { ...setup, keys } }, { slot: 'chat-7', messages: true }, () => {})
    })
  }
  const cardKeys = () => screen.getByTestId('answering-card-keys')
  const modeLine = () => screen.getByTestId('answering-mode-line')
  const kbds = (el: Element) => [...el.querySelectorAll('kbd')].map((k) => k.textContent)

  it('writes the card’s keys in its order: one ↑↓ for two arrows with one label, ⌃ and a lower-case letter for Ctrl', () => {
    enterWith([
      { key: 'ArrowUp', label: 'move' }, { key: 'ArrowDown', label: 'move' }, { key: 'Tab', label: 'go' },
      { key: 'Ctrl+L', label: 'later' }, { key: 'Ctrl+Shift+O', label: '' },
    ])
    expect(cardKeys().textContent).toBe('↑↓move⇥go⌃llater')
    expect(modeLine().textContent).toContain('↑↓move⇥go⌃llater↵next⇧↵sendescleave')
  })

  it('keeps two arrows apart when their labels differ, and puts a joined pair where its first arrow is', () => {
    enterWith([{ key: 'ArrowUp', label: 'previous' }, { key: 'ArrowDown', label: 'next' }, { key: 'Ctrl+Alt+R', label: 'read' }])
    expect(kbds(cardKeys())).toEqual(['↑', '↓', '⌃⌥r'])
    act(() => { mode.onFrameMessage(frame, { type: 'answering', op: 'leave', invocation: 1 }, null, () => {}) })
    enterWith([{ key: 'Tab', label: 'go' }, { key: 'ArrowDown', label: 'move' }, { key: 'ArrowUp', label: 'move' }])
    expect(kbds(cardKeys())).toEqual(['⇥', '↑↓'])
  })

  it('puts only the card’s keys in the group that drops whole keys from its end; Crew’s own never shrink', () => {
    enterWith([{ key: 'Tab', label: 'go' }, { key: 'Ctrl+L', label: 'later' }])
    const group = cardKeys()
    // One line high and wrapping, with what wraps hidden: a key that does not fit
    // goes whole. The empty first item lets the first key go too. Hidden on a phone.
    expect(group.className.split(' ')).toEqual(expect.arrayContaining(['h-5', 'flex-wrap', 'overflow-hidden', 'min-w-0', 'hidden', 'sm:flex']))
    expect(group.firstElementChild?.getAttribute('aria-hidden')).toBe('true')
    expect(group.firstElementChild?.textContent).toBe('')
    expect(kbds(group)).toEqual(['⇥', '⌃l'])
    const crew = [...modeLine().querySelectorAll('kbd')].filter((k) => !group.contains(k))
    expect(crew.map((k) => k.textContent)).toEqual(['↵', '⇧↵', 'esc'])
    for (const k of crew) expect(k.parentElement?.className.split(' ')).toContain('shrink-0')
  })

  it('while sending, a spinner beside "Sending…" and no key at all, not even esc', async () => {
    let answer: (o: AnswersSendOutcome) => void = () => {}
    clearPage()
    clearPage = setAnswersPage({ slot: 'chat-7', chatTitle: 'garden-log', send: (req) => { sends.push(req); return new Promise<AnswersSendOutcome>((r) => { answer = r }) } })
    enterWith([{ key: 'Tab', label: 'go' }])
    hand('Q1a go', 1)
    await press(line(), { key: 'Enter', shiftKey: true })
    expect(mode.state?.status).toBe('sending')
    expect(modeLine().textContent).toContain('Sending…')
    expect(kbds(modeLine())).toEqual([])
    expect(modeLine().textContent).not.toContain('leave')
    const spins = (el: Element) => [...el.querySelectorAll('svg')].filter((svg) => svg.classList.contains('motion-safe:animate-spin'))
    expect(spins(modeLine())).toHaveLength(1)
    expect(spins(screen.getByTestId('answering-keep'))).toHaveLength(1)
    await act(async () => { answer({ kind: 'sent' }) })
    expect(screen.queryByTestId('answering-mode-line')).toBeNull()
  })

  it('tags Crew’s preview line "Crew"', () => {
    enterWith([])
    expect(within(screen.getByTestId('answering-preview')).getByText('Crew').tagName).toBe('SPAN')
  })

  it('lights the labels in the words its own app’s patterns match, in their tones, and links nothing', async () => {
    // An in-thread stand-in for the scan worker (vitest has no `Worker`).
    setTextPatternWorkerFactoryForTest(() => {
      const w = {
        onmessage: null as ((e: MessageEvent<FromWorker>) => void) | null,
        terminate() {},
        postMessage(msg: ToWorker) {
          const hits = scanTexts(msg.patterns, msg.texts)
          queueMicrotask(() => w.onmessage?.({ data: { type: 'done', batch: msg.batch, hits } } as MessageEvent<FromWorker>))
        },
      }
      return w
    })
    onTestFinished(() => { resetTextPatternsForTest(); setTextPatternWorkerFactoryForTest() })
    setLinkPreviewTextPatterns([
      { key: KEY, appName: 'cards-app', textPatterns: [{ pattern: 'Q\\d+[a-z]', tone: 'warn' }] },
      { key: 'tickets-app:tickets', appName: 'tickets-app', textPatterns: [{ pattern: 'TK-\\d+', tone: 'danger' }] },
    ])
    const text = 'Q1a go, but TK-1234 first. Q6a go.'
    enterWith([])
    hand(text, 2)
    const shown = screen.getByTestId('answering-preview-text')
    await waitFor(() => expect([...shown.querySelectorAll('span')].map((s) => s.textContent)).toEqual(['Q1a', 'Q6a']))
    expect([...shown.querySelectorAll('span')].every((s) => s.className === 'text-warn')).toBe(true)
    expect(shown.textContent).toBe(text)
    expect(shown.querySelector('a, [data-link-preview-text]')).toBeNull()
  })
})

describe('AnsweringBar at the last open question', () => {
  const BEFORE = 'Q1a yes.'
  const WHOLE = 'Q1a yes. Q2a after lunch.'
  const SENT = { text: WHOLE, count: 2, app: 'Answer Cards' }
  const modeLine = () => screen.getByTestId('answering-mode-line')
  const keep = () => screen.getByTestId('answering-keep')
  const type = (text: string) => { fireEvent.change(line(), { target: { value: text } }) }
  /** Lets a started send be answered. No timer: the page's send is already resolved. */
  const settle = () => act(async () => { for (let i = 0; i < 10; i += 1) await Promise.resolve() })
  /** The mode on, the card saying whether it is at the last open question. */
  function enterAt(last: boolean) {
    act(() => {
      mode.onFrameMessage(frame, { type: 'answering', op: 'enter', invocation: 1, setup: last ? { ...setup, last: true } : setup }, { slot: 'chat-7', messages: true }, () => {})
    })
  }
  /** One answer kept before, one question open, and the words for it typed. */
  function typed() {
    type('after lunch')
    hand(BEFORE, 1, 1)
  }

  it('the mode line and the button read "send N answers" only there, with words in the line', () => {
    enterAt(true)
    hand(BEFORE, 1, 1)
    // Nothing typed: Enter would keep nothing, so it reads next.
    expect(modeLine().textContent).toContain('↵next')
    expect(keep().textContent).toBe('keep, next↵')
    typed()
    expect(modeLine().textContent).toContain('↵send 2 answers')
    expect(modeLine().textContent).not.toContain('↵next')
    expect(modeLine().textContent).toContain('⇧↵send')
    expect(keep().textContent).toBe('send 2 answers↵')
    hand('', 0, 1)
    expect(modeLine().textContent).toContain('↵send 1 answer')
    expect(keep().textContent).toBe('send 1 answer↵')
    // The card stops saying it: Enter reads next again.
    act(() => { mode.onFrameMessage(frame, { type: 'answering', op: 'update', invocation: 1, setup: { place: 'Q5a' } }, null, () => {}) })
    expect(modeLine().textContent).toContain('↵next')
    expect(keep().textContent).toBe('keep, next↵')
  })

  it('a card that does not say last keeps "next", and its Enter only keeps', async () => {
    enterAt(false)
    typed()
    expect(modeLine().textContent).toContain('↵next')
    expect(keep().textContent).toBe('keep, next↵')
    await press(line(), { key: 'Enter' })
    hand(WHOLE, 2, 0)
    await settle()
    expect(sends).toEqual([])
    expect(screen.getByTestId('answering-bar')).toBeTruthy()
  })

  it('Enter in the line keeps the words and, once the card hands them with none left, sends all as one message', async () => {
    enterAt(true)
    typed()
    await press(line(), { key: 'Enter' })
    expect(line().value).toBe('')
    await settle()
    expect(sends).toEqual([])
    hand(WHOLE, 2, 0)
    await settle()
    expect(sends).toEqual([SENT])
    expect(screen.queryByTestId('answering-bar')).toBeNull()
    expect(told.at(-1)).toEqual({ type: 'answering', event: { kind: 'ended', why: 'sent' } })
  })

  it('a plain click on the button there sends the same way', async () => {
    enterAt(true)
    typed()
    await act(async () => { fireEvent.click(keep()) })
    hand(WHOLE, 2, 0)
    await settle()
    expect(sends).toEqual([SENT])
  })

  it('a held key repeating keeps nothing, and an Enter that is not the person’s keeps and never sends', async () => {
    enterAt(true)
    typed()
    await press(line(), { key: 'Enter', repeat: true })
    expect(line().value).toBe('after lunch')
    trust.all = false
    await press(line(), { key: 'Enter' })
    expect(line().value).toBe('')
    hand(WHOLE, 2, 0)
    await settle()
    expect(sends).toEqual([])
    expect(screen.getByTestId('answering-preview').textContent).not.toContain('Kept, not sent')
    // Their own Enter, from the same place, does send.
    trust.all = true
    typed()
    await press(line(), { key: 'Enter' })
    hand(WHOLE, 2, 0)
    await settle()
    expect(sends).toEqual([SENT])
  })

  it('a hand that leaves a question open says kept, not sent; Shift+Enter then sends', async () => {
    enterAt(true)
    typed()
    await press(line(), { key: 'Enter' })
    hand(WHOLE, 2, 1)
    await settle()
    expect(sends).toEqual([])
    expect(screen.getByTestId('answering-preview').textContent).toContain('Kept, not sent. Press ⇧↵ to send.')
    await press(line(), { key: 'Enter', shiftKey: true })
    expect(sends).toEqual([SENT])
  })
})

describe('AnsweringBar gives the focus back to the message box when its line leaves', () => {
  let box: HTMLTextAreaElement
  beforeEach(() => {
    box = document.createElement('textarea')
    box.setAttribute('data-composer-input', '')
    document.body.appendChild(box)
  })
  /** The card's frame in a block's box in a chat, as `FrameHost` puts it. */
  function block(): BlockBox {
    const holder = document.createElement('div')
    document.body.append(holder)
    const made = new BlockBox(holder, KEY, () => {})
    made.frameRoot.append(frame.el)
    onTestFinished(() => made.dispose())
    return made
  }
  const gone = () => {
    expect(mode.state).toBeNull()
    expect(screen.queryByTestId('answering-line')).toBeNull()
  }
  /** As Chromium does at once with a field that is disabled while it holds the
   *  focus: the focus falls to the page. (The test DOM leaves it on the field.) */
  function focusFalls() {
    const away = document.createElement('button')
    document.body.appendChild(away)
    away.focus()
    away.blur()
    away.remove()
    expect(document.activeElement).toBe(document.body)
  }

  it('Escape in the line, under a floating card and under a block: the next key is typed in the message box', async () => {
    enter()
    expect(document.activeElement).toBe(line())
    await press(line(), { key: 'Escape' })
    gone()
    expect(document.activeElement).toBe(box)
    block()
    enter()
    expect(blockBarRoot(frame.el)?.contains(line())).toBe(true)
    expect(document.activeElement).toBe(line())
    await press(line(), { key: 'Escape' })
    gone()
    expect(document.activeElement).toBe(box)
  })

  it('the card ends the mode, or the card goes from under the line (the line put by or not): the focus is in the message box', () => {
    for (const end of [
      () => mode.onFrameMessage(frame, { type: 'answering', op: 'leave', invocation: 1 }, null, () => {}),
      () => mode.cardGone(frame),
      () => mode.cardGone(frame, true),
    ]) {
      enter()
      expect(document.activeElement).toBe(line())
      act(end)
      gone()
      expect(document.activeElement).toBe(box)
    }
  })

  it('a block that ends under the focused line: hidden where it stands, or taken out of the page with its frame', () => {
    // As `FrameHost.endBlock`: the box is hidden first, then the mode is told.
    const kept = block()
    enter()
    expect(document.activeElement).toBe(line())
    act(() => { kept.close(); mode.cardGone(frame, true) })
    gone()
    expect(document.activeElement).toBe(box)
    // As `FrameHost.destroy`: the mode is told, then the frame and its box leave the page at once.
    const out = block()
    enter()
    expect(document.activeElement).toBe(line())
    act(() => { mode.cardGone(frame); frame.el.remove(); out.dispose() })
    gone()
    expect(document.activeElement).toBe(box)
  })

  it('a block that left the page with its chat before the mode was told: the focus, nowhere by then, goes to the message box', () => {
    const made = block()
    enter()
    expect(document.activeElement).toBe(line())
    // The chat goes: its holder leaves the page, the block and Crew's line in it. Only then does the page say so.
    act(() => { made.holder.remove() })
    expect(document.activeElement).toBe(document.body)
    act(() => { clearPage() })
    expect(mode.state).toBeNull()
    expect(document.activeElement).toBe(box)
  })

  it('the mode’s own send from the line: the disabled line loses the focus, and once it is sent the focus is in the message box', async () => {
    let answer: (o: AnswersSendOutcome) => void = () => {}
    clearPage()
    clearPage = setAnswersPage({ slot: 'chat-7', chatTitle: 'garden-log', send: (req) => { sends.push(req); return new Promise<AnswersSendOutcome>((r) => { answer = r }) } })
    enter()
    hand('Q1a go', 1)
    await press(line(), { key: 'Enter', shiftKey: true })
    expect(mode.state?.status).toBe('sending')
    expect(line().disabled).toBe(true)
    focusFalls()
    await act(async () => { answer({ kind: 'sent' }) })
    expect(sends).toEqual([{ text: 'Q1a go', count: 1, app: 'Answer Cards' }])
    gone()
    expect(document.activeElement).toBe(box)
  })

  it('a send that is refused leaves the mode on and the focus where it is: nothing is moved while the line stays', async () => {
    let answer: (o: AnswersSendOutcome) => void = () => {}
    clearPage()
    clearPage = setAnswersPage({ slot: 'chat-7', chatTitle: 'garden-log', send: (req) => { sends.push(req); return new Promise<AnswersSendOutcome>((r) => { answer = r }) } })
    enter()
    hand('Q1a go', 1)
    await press(line(), { key: 'Enter', shiftKey: true })
    focusFalls()
    await act(async () => { answer({ kind: 'refused', reason: 'not now' }) })
    expect(mode.state?.status).toBe('on')
    expect(document.activeElement).toBe(document.body)
  })

  it('a button of Crew’s bar held the focus: it goes back too', () => {
    enter()
    screen.getByTestId('answering-keep').focus()
    act(() => { mode.cardGone(frame) })
    gone()
    expect(document.activeElement).toBe(box)
  })

  it('never takes the focus from where the person is: another field keeps it, and a focus that is nowhere stays nowhere', async () => {
    const other = document.createElement('input')
    document.body.appendChild(other)
    enter()
    other.focus()
    act(() => { mode.cardGone(frame) })
    gone()
    expect(document.activeElement).toBe(other)
    enter()
    expect(document.activeElement).toBe(line())
    line().blur()
    expect(document.activeElement).toBe(document.body)
    await press(document.body, { key: 'Escape' })
    gone()
    expect(document.activeElement).toBe(document.body)
    // A block gone with its chat while they were in another field: left there too.
    const made = block()
    enter()
    other.focus()
    act(() => { made.holder.remove(); clearPage() })
    expect(mode.state).toBeNull()
    expect(document.activeElement).toBe(other)
  })

  it('while the mode goes on, the line keeps the focus: a hand, a kept answer and a step of the card do not move it', async () => {
    enter()
    hand('Q1a go', 1, 2)
    await act(async () => { fireEvent.change(line(), { target: { value: 'both beds' } }) })
    await press(line(), { key: 'Enter' })
    act(() => { mode.onFrameMessage(frame, { type: 'answering', op: 'update', invocation: 1, setup: { ...setup, place: 'Q6a · 3 of 3' } }, null, () => {}) })
    expect(mode.state).not.toBeNull()
    expect(document.activeElement).toBe(line())
  })
})
