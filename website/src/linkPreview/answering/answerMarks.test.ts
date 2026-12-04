import { describe, it, expect, afterEach, beforeEach } from 'vitest'
import type { PreviewFrame } from '../linkPreviewFrames'
import { resetTextPatternsForTest, setLinkPreviewTextPatterns, setTextPatternWorkerFactoryForTest, textPatternHits } from '../textPatterns'
import { scanTexts, type FromWorker, type ToWorker } from '../textPatternScan'
import { answerMarks, keptMarks, readAnswerItems, resetAnswerMarksForTest, rowIndexOf, sentMarks, type AnswerItem, type MarkRow } from './answerMarksStore'
import { AnsweringMode } from './answeringMode'
import { readAnsweringMessage } from './answeringProtocol'
import { setAnswersPage, type AnswersSend, type AnswersSendOutcome } from './answersPage'

const KEY = 'cards-app:cards'
const OTHER = 'tickets-app:tickets'
/** Every "[Q…]" is this app's label, every "TK-…" the other app's. */
const ownerOf = (text: string) => (/^\[Q\d+[a-z]\]$/.test(text) ? KEY : /^TK-\d+$/.test(text) ? OTHER : null)

const ROWS: MarkRow[] = [
  { role: 'assistant', content: 'Water the ferns? [Q1a] And the roses? [Q6a] Ticket TK-12 too.', ts: 't1', meta: { mid: 'm1' } },
  { role: 'assistant', content: 'A later reply, which also writes [Q1a].', ts: 't2', meta: { mid: 'm2' } },
]
const ITEM = (text: string, words: string, ts = 't1', id?: string): AnswerItem => ({ message: id ? { ts, id } : { ts }, text, words })
const HANDED = '[Q1a] go, but phone first. [Q6a] skip.'

let mode: AnsweringMode
let stop: () => void
let clearPage: () => void
let sends: AnswersSend[]
let answer: () => Promise<AnswersSendOutcome>
let frame: PreviewFrame
let rows: MarkRow[]

/** The two apps' patterns, and the chat's text scanned, so a label has an owner
 *  (`resolveTextPreview`). The scan worker runs in this thread: vitest has no
 *  `Worker`, and its answer is awaited rather than slept on. */
async function patterns() {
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
  for (const row of ROWS) textPatternHits(String(row.content))
  // The scan is flushed in a microtask; this stand-in answers inside the post.
  await Promise.resolve()
  await Promise.resolve()
}

beforeEach(() => {
  sends = []
  rows = [...ROWS]
  answer = async () => ({ kind: 'sent' })
  resetAnswerMarksForTest()
  const el = document.createElement('iframe')
  document.body.appendChild(el)
  frame = { key: KEY, appName: 'cards-app', el } as unknown as PreviewFrame
  mode = new AnsweringMode({ granted: () => true, appTitle: () => 'Answer Cards', post: () => {} })
  stop = mode.start()
  clearPage = setAnswersPage({ slot: 'chat-7', chatTitle: 'garden-log', rows: () => rows, send: (req) => { sends.push(req); return answer() } })
})
afterEach(() => {
  stop()
  clearPage()
  resetAnswerMarksForTest()
  resetTextPatternsForTest()
  setTextPatternWorkerFactoryForTest()
  document.body.replaceChildren()
})

/** The card's message, read the way the dashboard reads one. */
function card(op: string, fields: Record<string, unknown> = {}) {
  const msg = readAnsweringMessage({ op, request: 1, ...fields }, 1)
  if (msg) mode.onFrameMessage(frame, msg, op === 'enter' ? { slot: 'chat-7', messages: true } : null, () => {})
}
const enter = () => card('enter', { place: 'Q1a · 1 of 3', keys: [{ key: 'Tab' }] })
/** A hand with `answers`; `undefined` hands none at all, as today's card does. */
const hand = (text: string, count: number, answers?: unknown) =>
  card('hand', { text, count, rev: mode.state?.lineRev, ...(answers === undefined ? {} : { answers }) })
const marks = () => answerMarks().map((m) => `${m.owner === KEY ? 'own' : m.owner} ${m.text} ${m.state}: ${m.words}`)

describe('readAnswerItems', () => {
  it('keeps the one shape and drops an entry with no usable message, label or words', () => {
    expect(readAnswerItems([{ message: { ts: 't1', id: 'm1' }, text: '[Q1a]', words: 'go' }])).toEqual([ITEM('[Q1a]', 'go', 't1', 'm1')])
    const bad = [
      { text: '[Q1a]', words: 'go' }, // the ruling: no `message`
      { message: { id: 'm1' }, text: '[Q1a]', words: 'go' }, // no `ts`
      { message: 't1', text: '[Q1a]', words: 'go' },
      { message: { ts: 't1' }, text: '', words: 'go' },
      { message: { ts: 't1' }, text: 'x'.repeat(129), words: 'go' },
      { message: { ts: 't1' }, text: '[Q1a]', words: '' },
      { message: { ts: 't1' }, text: '[Q1a]', words: 'x'.repeat(201) },
      { message: { ts: 't1' }, text: '[Q1a]', words: 'two\nlines' }, // not one clean line
      { message: { ts: 't1' }, text: '[Q1a]', words: ' go' },
      { message: { ts: 't1' }, text: '[Q1a]', words: 'go‮back' }, // a bidi override
      '[Q1a] go',
      null,
    ]
    for (const b of bad) expect(readAnswerItems([b])).toEqual([])
    expect(readAnswerItems('[Q1a] go')).toEqual([])
    expect(readAnswerItems(undefined)).toEqual([])
  })
})

describe('keptMarks: what a hand may mark', () => {
  const keep = (answers: AnswerItem[], over: { text?: string; count?: number; rows?: MarkRow[] } = {}) =>
    keptMarks(answers, { owner: KEY, text: HANDED, count: 9, rows: ROWS, ownerOf, ...over })

  it('keeps an entry whose row is loaded, holds the label, is this app’s, and whose words the text holds', () => {
    expect(keep([ITEM('[Q1a]', 'go, but phone first'), ITEM('[Q6a]', 'skip')])).toEqual([
      ITEM('[Q1a]', 'go, but phone first', 't1', 'm1'), ITEM('[Q6a]', 'skip', 't1', 'm1'),
    ])
  })

  it('drops an entry whose message names a row that is not loaded', () => {
    expect(keep([ITEM('[Q1a]', 'go, but phone first', 'gone')])).toEqual([])
    expect(keep([ITEM('[Q1a]', 'go, but phone first', 't1', 'other-mid')])).toEqual([])
  })

  it('drops an entry whose message does not hold that label: text alone never places a mark', () => {
    // [Q6a] is written in t1 only, so the same entry against t2 is dropped.
    expect(keep([ITEM('[Q6a]', 'skip', 't2', 'm2')])).toEqual([])
    expect(keep([ITEM('[Q6a]', 'skip', 't1', 'm1')])).toEqual([ITEM('[Q6a]', 'skip', 't1', 'm1')])
  })

  it('drops another app’s label, and words the handed text does not hold', () => {
    expect(keep([ITEM('TK-12', 'go, but phone first')])).toEqual([])
    expect(keep([ITEM('[Q1a]', 'water them all')])).toEqual([])
  })

  it('keeps at most the hand’s count, and one mark per label', () => {
    expect(keep([ITEM('[Q1a]', 'go, but phone first'), ITEM('[Q6a]', 'skip')], { count: 1 })).toEqual([ITEM('[Q1a]', 'go, but phone first', 't1', 'm1')])
    expect(keep([ITEM('[Q1a]', 'go, but phone first'), ITEM('[Q1a]', 'skip')])).toEqual([ITEM('[Q1a]', 'go, but phone first', 't1', 'm1')])
  })

  it('rowIndexOf matches on ts, and on the id only when both carry one', () => {
    expect(rowIndexOf(ROWS, { ts: 't2' })).toBe(1)
    expect(rowIndexOf(ROWS, { ts: 't2', id: 'm2' })).toBe(1)
    expect(rowIndexOf(ROWS, { ts: 't2', id: 'm1' })).toBe(-1)
    expect(rowIndexOf(ROWS, { ts: 'gone' })).toBe(-1)
  })
})

describe('the mode writes the page’s marks', () => {
  it('a hand with answers marks them kept; one without answers changes nothing', async () => {
    await patterns()
    enter()
    hand(HANDED, 2, [{ message: { ts: 't1', id: 'm1' }, text: '[Q1a]', words: 'go, but phone first' }])
    expect(marks()).toEqual(['own [Q1a] kept: go, but phone first'])
    // Today's card: `{ text, count, rev }` and no `answers` at all.
    hand(HANDED, 2)
    expect(marks()).toEqual(['own [Q1a] kept: go, but phone first'])
  })

  it('a hand whose text no longer holds a mark’s words drops it, with or without answers', async () => {
    await patterns()
    enter()
    hand(HANDED, 2, [{ message: { ts: 't1' }, text: '[Q1a]', words: 'go, but phone first' }])
    hand('[Q6a] skip.', 1)
    expect(marks()).toEqual([])
  })

  it('the send takes them to sending, carries them on the row, and the answer settles them', async () => {
    await patterns()
    enter()
    mode.setLine('go, but phone first')
    hand(HANDED, 2, [{ message: { ts: 't1' }, text: '[Q1a]', words: 'go, but phone first' }, { message: { ts: 't1' }, text: '[Q6a]', words: 'skip' }])
    const sending = mode.pressSend()
    expect(marks()).toEqual(['own [Q1a] sending: go, but phone first', 'own [Q6a] sending: skip'])
    await sending
    expect(sends[0].items).toEqual([ITEM('[Q1a]', 'go, but phone first', 't1', 'm1'), ITEM('[Q6a]', 'skip', 't1', 'm1')])
    expect(marks()).toEqual(['own [Q1a] sent: go, but phone first', 'own [Q6a] sent: skip'])
  })

  it('a refused send puts them back to kept; a lost answer marks them not confirmed, never sent', async () => {
    await patterns()
    enter()
    hand(HANDED, 1, [{ message: { ts: 't1' }, text: '[Q1a]', words: 'go, but phone first' }])
    answer = async () => ({ kind: 'refused', reason: 'offline' })
    await mode.pressSend()
    expect(marks()).toEqual(['own [Q1a] kept: go, but phone first'])
    answer = async () => ({ kind: 'unconfirmed' })
    await mode.pressSend()
    expect(marks()).toEqual(['own [Q1a] unconfirmed: go, but phone first'])
  })

  it('a label answered again after a lost answer is kept again, and the next send settles it', async () => {
    await patterns()
    enter()
    hand(HANDED, 1, [{ message: { ts: 't1' }, text: '[Q1a]', words: 'go, but phone first' }])
    answer = async () => ({ kind: 'unconfirmed' })
    await mode.pressSend()
    enter()
    hand(HANDED, 1, [{ message: { ts: 't1' }, text: '[Q1a]', words: 'go, but phone first' }])
    expect(marks()).toEqual(['own [Q1a] kept: go, but phone first'])
    answer = async () => ({ kind: 'sent' })
    await mode.pressSend()
    expect(marks()).toEqual(['own [Q1a] sent: go, but phone first'])
  })

  it('the kept mark outlives Escape and goes when the chat on screen changes', async () => {
    await patterns()
    enter()
    hand(HANDED, 1, [{ message: { ts: 't1' }, text: '[Q1a]', words: 'go, but phone first' }])
    mode.escape()
    expect(mode.state).toBeNull()
    expect(marks()).toEqual(['own [Q1a] kept: go, but phone first'])
    clearPage()
    clearPage = setAnswersPage({ slot: 'chat-9', chatTitle: 'other', rows: () => [], send: async () => ({ kind: 'refused' }) })
    expect(marks()).toEqual([])
  })

  it('without the scan’s answer no label is any app’s, so nothing is marked', () => {
    enter()
    hand(HANDED, 1, [{ message: { ts: 't1' }, text: '[Q1a]', words: 'go, but phone first' }])
    expect(marks()).toEqual([])
  })
})

describe('sentMarks: read back from the loaded rows', () => {
  const sent = (over: Partial<MarkRow> = {}, items: unknown = [{ message: { ts: 't1', id: 'm1' }, text: '[Q1a]', words: 'go, but phone first' }]): MarkRow => ({
    role: 'user', content: HANDED, ts: 't3', meta: { mid: 'm3', answers: { count: 1, app: 'Answer Cards', items } }, ...over,
  })

  it('marks the labels a sent row records', () => {
    expect(sentMarks([...ROWS, sent()], ownerOf)).toEqual([
      { ...ITEM('[Q1a]', 'go, but phone first', 't1', 'm1'), owner: KEY, state: 'sent' },
    ])
  })

  it('drops an item whose row is not loaded, is not before the sent row, or does not hold the label', () => {
    expect(sentMarks([...ROWS, sent({}, [{ message: { ts: 'gone' }, text: '[Q1a]', words: 'go, but phone first' }])], ownerOf)).toEqual([])
    expect(sentMarks([...ROWS, sent({}, [{ message: { ts: 't3', id: 'm3' }, text: '[Q1a]', words: 'go, but phone first' }])], ownerOf)).toEqual([])
    expect(sentMarks([...ROWS, sent({}, [{ message: { ts: 't2', id: 'm2' }, text: '[Q6a]', words: 'skip' }])], ownerOf)).toEqual([])
  })

  it('drops an item whose words the sent row’s own text does not hold, and one with no label owner', () => {
    expect(sentMarks([...ROWS, sent({ content: '[Q6a] skip.' })], ownerOf)).toEqual([])
    expect(sentMarks([...ROWS, sent({}, [{ message: { ts: 't1' }, text: 'TK-12', words: 'go, but phone first' }])], () => null)).toEqual([])
  })

  it('reads only a person’s row the gateway stored, and only the one shape', () => {
    expect(sentMarks([...ROWS, sent({ role: 'assistant' })], ownerOf)).toEqual([])
    expect(sentMarks([...ROWS, sent({ meta: { answers: { count: 1, app: 'A', items: [{ message: { ts: 't1' }, text: '[Q1a]', words: 'go, but phone first' }] } } })], ownerOf)).toEqual([])
    expect(sentMarks([...ROWS, sent({}, 'items')], ownerOf)).toEqual([])
    expect(sentMarks(ROWS, ownerOf)).toEqual([])
  })
})
