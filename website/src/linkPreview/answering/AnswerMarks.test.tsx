import { describe, it, expect, afterEach, beforeEach, onTestFinished } from 'vitest'
import { act, render } from '@testing-library/react'
import AnswerMarks, { drawAnswerMarks } from './AnswerMarks'
import { keepMarks, resetAnswerMarksForTest, sendingMarks, settleMarks, type AnswerMark, type MarkRow } from './answerMarksStore'
import { setAnswersPage } from './answersPage'
import { resetTextPatternsForTest, setLinkPreviewTextPatterns, setTextPatternWorkerFactoryForTest, textPatternHits } from '../textPatterns'
import { scanTexts, type FromWorker, type ToWorker } from '../textPatternScan'

const KEY = 'cards-app:cards'
const OTHER = 'tickets-app:tickets'
const WORDS = 'go, but phone first'
const TEXT = 'Water the ferns? [Q1a] And the roses? [Q6a] Ticket TK-12 too.'

const mark = (over: Partial<AnswerMark> = {}): AnswerMark =>
  ({ message: { ts: 't1', id: 'm1' }, text: '[Q1a]', words: WORDS, owner: KEY, state: 'kept', ...over })

/** One chat message's rendered root, with a label span per match of `TEXT`. */
function message(ts: string, mid?: string, slot = 'chat-7'): HTMLElement {
  const root = document.createElement('div')
  root.setAttribute('data-link-preview-scope', '')
  root.setAttribute('data-link-preview-session', `dashboard:${slot}`)
  root.setAttribute('data-link-preview-ts', ts)
  if (mid) root.setAttribute('data-link-preview-mid', mid)
  let at = 0
  for (const hit of textPatternHits(TEXT)) {
    root.append(TEXT.slice(at, hit.start))
    const span = document.createElement('span')
    span.className = 'link-preview-text'
    span.setAttribute('data-link-preview-text', '')
    span.textContent = TEXT.slice(hit.start, hit.end)
    root.append(span)
    at = hit.end
  }
  root.append(TEXT.slice(at))
  document.body.append(root)
  return root
}

const spanFor = (root: HTMLElement, text: string) =>
  [...root.querySelectorAll<HTMLElement>('[data-link-preview-text]')].find((s) => s.textContent === text)
/** The state, the words drawn, and the line a screen reader is pointed at. */
const shown = (root: HTMLElement, text: string) => {
  const span = spanFor(root, text)
  if (!span?.hasAttribute('data-answer-mark')) return null
  const said = document.getElementById(span.getAttribute('aria-describedby') ?? '')
  return `${span.getAttribute('data-answer-mark')}|${span.getAttribute('data-answer-mark-text')}|${said?.textContent ?? 'no line'}`
}
/** The hidden element the spoken lines are written into. */
let said: HTMLElement
const draw = (chat: string | null, marks: Parameters<typeof drawAnswerMarks>[2], check?: string) =>
  drawAnswerMarks(document, chat, marks, { descriptions: said, ...(check === undefined ? {} : { check }) })

beforeEach(async () => {
  setTextPatternWorkerFactoryForTest(() => {
    const w = {
      onmessage: null as ((e: MessageEvent<FromWorker>) => void) | null,
      terminate() {},
      postMessage(msg: ToWorker) {
        const hits = scanTexts(msg.patterns, msg.texts)
        w.onmessage?.({ data: { type: 'done', batch: msg.batch, hits } } as MessageEvent<FromWorker>)
      },
    }
    return w
  })
  setLinkPreviewTextPatterns([
    { key: KEY, appName: 'cards-app', textPatterns: [{ pattern: '\\[Q\\d+[a-z]\\]', tone: 'warn' }] },
    { key: OTHER, appName: 'tickets-app', textPatterns: [{ pattern: 'TK-\\d+' }] },
  ])
  // The scan is flushed in a microtask; the stand-in above answers inside the post.
  textPatternHits(TEXT)
  await Promise.resolve()
  await Promise.resolve()
  said = document.createElement('div')
  said.hidden = true
  document.body.append(said)
})
afterEach(() => {
  resetTextPatternsForTest()
  setTextPatternWorkerFactoryForTest()
  document.body.replaceChildren()
})

describe('drawAnswerMarks', () => {
  it('writes the state, Crew’s words and a description on the label, and nothing on the others', () => {
    const row = message('t1', 'm1')
    draw('chat-7', [mark()])
    expect(shown(row, '[Q1a]')).toBe(`kept|kept: ${WORDS}|kept: ${WORDS}`)
    expect(shown(row, '[Q6a]')).toBeNull()
    expect(shown(row, 'TK-12')).toBeNull()
  })

  it('a sent mark says "You", and its description says it was sent, for a reader with no icon', () => {
    const row = message('t1', 'm1')
    draw('chat-7', [mark({ state: 'sent' })], 'url("check")')
    expect(shown(row, '[Q1a]')).toBe(`sent|You: ${WORDS}|Sent. You: ${WORDS}`)
    expect(spanFor(row, '[Q1a]')?.style.getPropertyValue('--answer-mark-check')).toBe('url("check")')
  })

  it('a mark whose send was not confirmed says so, to the eye and to a reader, and is not drawn as sent', () => {
    const row = message('t1', 'm1')
    draw('chat-7', [mark({ state: 'unconfirmed' })], 'url("check")')
    expect(shown(row, '[Q1a]')).toBe('unconfirmed|Delivery not confirmed yet.|Delivery not confirmed yet.')
  })

  it('the mark is not the message’s text: the span’s own words are unchanged', () => {
    const row = message('t1', 'm1')
    const before = row.textContent
    draw('chat-7', [mark(), mark({ text: '[Q6a]', words: 'skip', state: 'sending' })])
    expect(row.textContent).toBe(before)
    expect(spanFor(row, '[Q1a]')?.textContent).toBe('[Q1a]')
    expect(shown(row, '[Q6a]')).toBe('sending|Sending…|Sending…')
  })

  it('marks no label in another chat, in another message, or of another app', () => {
    const other = message('t1', 'm1', 'chat-9')
    const row = message('t1', 'm1')
    const later = message('t2', 'm2')
    // The second mark claims the other app's label as this app's.
    draw('chat-7', [mark(), mark({ text: 'TK-12' })])
    expect(shown(other, '[Q1a]')).toBeNull()
    expect(shown(later, '[Q1a]')).toBeNull()
    expect(shown(row, 'TK-12')).toBeNull()
    expect(shown(row, '[Q1a]')).not.toBeNull()
    // Its own app may mark it.
    draw('chat-7', [mark({ owner: OTHER, text: 'TK-12' })])
    expect(shown(row, 'TK-12')).not.toBeNull()
  })

  it('a mark with an id marks the row with that id only; one without an id marks the row with that ts', () => {
    const row = message('t1', 'm1')
    draw('chat-7', [mark({ message: { ts: 't1', id: 'other' } })])
    expect(shown(row, '[Q1a]')).toBeNull()
    draw('chat-7', [mark({ message: { ts: 't1' } })])
    expect(shown(row, '[Q1a]')).not.toBeNull()
  })

  it('a mark that is gone, and every mark when the chat goes, is taken off the label with its line', () => {
    const row = message('t1', 'm1')
    draw('chat-7', [mark()])
    draw('chat-7', [])
    expect(shown(row, '[Q1a]')).toBeNull()
    expect(said.childElementCount).toBe(0)
    draw('chat-7', [mark()])
    draw(null, [mark()])
    expect(shown(row, '[Q1a]')).toBeNull()
    expect(said.childElementCount).toBe(0)
    expect(spanFor(row, '[Q1a]')?.style.getPropertyValue('--answer-mark-check')).toBe('')
  })
})

describe('AnswerMarks', () => {
  it('while a reply comes in, rows that hold no sent mark are not walked again; a row added is', async () => {
    let walks = 0
    const row = (ts: string): MarkRow => ({ get role() { walks += 1; return 'assistant' }, content: TEXT, ts })
    let rows: MarkRow[] = [row('t1'), row('t2')]
    const clear = setAnswersPage({ slot: 'chat-7', chatTitle: 'garden-log', rows: () => rows, send: async () => ({ kind: 'refused' }) })
    const view = render(<AnswerMarks />)
    onTestFinished(() => { view.unmount(); clear() })
    const frame = () => new Promise<void>((r) => requestAnimationFrame(() => r()))
    /** A change to the page, as each piece of a reply makes, and the frames after it. */
    const change = () => act(async () => {
      document.body.append(document.createTextNode('.'))
      await Promise.resolve()
      await frame()
      await frame()
    })
    await change()
    // Read once: a sent mark in a loaded row must be found with nothing drawn yet.
    expect(walks).toBe(2)
    rows = [rows[0], row('t2')]
    await change()
    await change()
    expect(walks).toBe(2)
    rows = [...rows, row('t3')]
    await change()
    expect(walks).toBe(5)
  })

  it.each<[string, string, string]>([
    ['the same words: the row’s sent mark replaces it', WORDS, `sent|You: ${WORDS}|Sent. You: ${WORDS}`],
    ['other words for that label: it stays', 'after lunch', 'unconfirmed|Delivery not confirmed yet.|Delivery not confirmed yet.'],
  ])('a mark whose send was not confirmed, and a loaded row that records a send of %s', async (_name, words, after) => {
    const item = { message: { ts: 't1', id: 'm1' }, text: '[Q1a]', words: WORDS }
    let rows: MarkRow[] = [{ role: 'assistant', content: TEXT, ts: 't1', meta: { mid: 'm1' } }]
    const clear = setAnswersPage({ slot: 'chat-7', chatTitle: 'garden-log', rows: () => rows, send: async () => ({ kind: 'refused' }) })
    keepMarks('chat-7', KEY, [item])
    sendingMarks('chat-7', KEY, `[Q1a] ${WORDS}`)
    settleMarks('chat-7', KEY, 'unconfirmed')
    const root = message('t1', 'm1')
    const view = render(<AnswerMarks />)
    onTestFinished(() => { view.unmount(); clear(); resetAnswerMarksForTest() })
    const frame = () => new Promise<void>((r) => requestAnimationFrame(() => r()))
    const change = () => act(async () => {
      document.body.append(document.createTextNode('.'))
      await Promise.resolve()
      await frame()
      await frame()
    })
    await change()
    expect(shown(root, '[Q1a]')).toBe('unconfirmed|Delivery not confirmed yet.|Delivery not confirmed yet.')
    // A person's row, stored by the gateway, records a send for that label.
    rows = [...rows, { role: 'user', content: `[Q1a] ${words}`, ts: 't2', meta: { mid: 'm2', answers: { count: 1, app: 'Answer Cards', items: [{ ...item, words }] } } }]
    await change()
    expect(shown(root, '[Q1a]')).toBe(after)
  })
})
