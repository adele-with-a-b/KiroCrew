/**
 * Reads take turns, so a send always finds a free connection.
 *
 * A browser opens six connections to the gateway. Slow re-reads (worker lists,
 * the board, the roster) used to hold all six, and a send then waited in the
 * browser's queue until the composer's timer gave up on it.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { api } from './client'
import { READ_GATE_WIDTH, __resetReadGateForTests, asFrontRead, gatedRead } from './readGate'
import { readCrewWorkers, resetCrewWorkersPoll } from '../lib/crewWorkersPoll'
import { fetchSlots } from '../store/dashboardSlice'
import { readSwitchPageEarly, switchSlot } from '../store/chatSlice'
import { __resetEarlyReadForTests } from '../store/chat/slotSwitch'
import { createTestStore } from '../test/helpers'

interface Call { url: string; method: string; answer: (r: Response) => void; fail: (e: unknown) => void }
let calls: Call[] = []

const json = (body: unknown) => new Response(JSON.stringify(body), { status: 200, headers: { 'Content-Type': 'application/json' } })
/** Let the promise chains between an answer and the next read's start run. */
const settle = () => new Promise(resolve => setTimeout(resolve, 0))
const reads = () => calls.filter(c => c.method === 'GET').length

beforeEach(() => {
  calls = []
  __resetReadGateForTests()
  vi.stubGlobal('fetch', vi.fn((url: string, init?: RequestInit) => new Promise<Response>((answer, fail) => {
    calls.push({ url: String(url), method: (init?.method ?? 'GET').toUpperCase(), answer, fail })
  })))
})

afterEach(() => {
  vi.unstubAllGlobals()
})

describe('reads to the gateway', () => {
  it('go out at most four at a time, and a send goes out past them at once', async () => {
    const lists = Array.from({ length: 6 }, (_, i) => api.crewWorkers(`root-${i}`).catch(() => undefined))
    expect(reads()).toBe(READ_GATE_WIDTH)

    void api.sendChat('hello', 'slot-1')
    expect(calls.at(-1)).toMatchObject({ method: 'POST', url: '/api/chat?ws=1' })
    expect(reads()).toBe(READ_GATE_WIDTH)

    // One answer arrives whole: the next read in line takes its place.
    calls[0].answer(json({ workers: [] }))
    await settle()
    expect(reads()).toBe(READ_GATE_WIDTH + 1)
    expect(calls.at(-1)?.url).toContain('root-4')

    for (const call of calls) call.answer(json({ workers: [] }))
    await settle()
    for (const call of calls) call.answer(json({ workers: [] }))
    await Promise.all(lists)
    expect(reads()).toBe(6)
  })

  it('a failed read gives its place to the next one', async () => {
    for (let i = 0; i < 5; i++) void api.crewWorkers(`root-${i}`).catch(() => undefined)
    expect(reads()).toBe(4)
    calls[1].fail(new TypeError('Failed to fetch'))
    await settle()
    expect(reads()).toBe(5)
  })

  it('worker lists keep their own cap of two inside the four, and nothing is left waiting', async () => {
    resetCrewWorkersPoll()
    const lists = Array.from({ length: 5 }, (_, i) => readCrewWorkers(`root-${i}`))
    await settle()
    const boards = Array.from({ length: 4 }, (_, i) => api.crewBoard(`c-${i}`).catch(() => undefined))
    await settle()
    const out = (part: string) => calls.filter(c => c.url.includes(part)).length
    expect(out('/crew-workers')).toBe(2)
    expect(out('/api/crew-board')).toBe(2)

    for (let round = 0; round < 10; round++) {
      for (const call of calls) call.answer(json(call.url.includes('/crew-workers') ? { workers: [] } : { items: [] }))
      await settle()
    }
    await Promise.all([...lists, ...boards])
    expect(out('/crew-workers')).toBe(5)
    expect(out('/api/crew-board')).toBe(4)
  })
})

describe('gatedRead', () => {
  const never = () => new Promise<Response>(() => {})

  it('holds its place until the body has arrived, not only the headers', async () => {
    let finish!: () => void
    const body = new ReadableStream<Uint8Array>({ start(controller) { finish = () => controller.close() } })
    for (let i = 0; i < READ_GATE_WIDTH - 1; i++) void gatedRead('/api/x', null, never)
    void gatedRead('/api/x', null, () => Promise.resolve(new Response(body)))
    const started = vi.fn(never)
    void gatedRead('/api/x', null, started)
    await settle()
    expect(started).not.toHaveBeenCalled()
    finish()
    await settle()
    expect(started).toHaveBeenCalledTimes(1)
  })

  it('a read aborted while it waits is never sent', async () => {
    for (let i = 0; i < READ_GATE_WIDTH; i++) void gatedRead('/api/x', null, never)
    const controller = new AbortController()
    const started = vi.fn(never)
    const waiting = gatedRead('/api/x', controller.signal, started)
    controller.abort()
    await expect(waiting).rejects.toMatchObject({ name: 'AbortError' })
    expect(started).not.toHaveBeenCalled()
  })

  it('counts each origin on its own', () => {
    for (let i = 0; i < READ_GATE_WIDTH; i++) void gatedRead('/api/x', null, never)
    const other = vi.fn(never)
    void gatedRead('http://127.0.0.1:5999/api/x', null, other)
    expect(other).toHaveBeenCalledTimes(1)
  })

  it('a read whose start returns no promise rejects and gives its place back', async () => {
    let finish!: (r: Response) => void
    for (let i = 0; i < READ_GATE_WIDTH - 1; i++) void gatedRead('/api/x', null, never)
    void gatedRead('/api/x', null, () => new Promise<Response>(resolve => { finish = resolve }))
    const broken = gatedRead('/api/x', null, () => undefined as unknown as Promise<Response>)
    const started = vi.fn(never)
    void gatedRead('/api/x', null, started)
    finish(new Response(null))
    await expect(broken).rejects.toBeInstanceOf(TypeError)
    await settle()
    expect(started).toHaveBeenCalledTimes(1)
  })

  it('a front read takes the next free place, ahead of reads that queued before it', async () => {
    const finish: Array<(r: Response) => void> = []
    for (let i = 0; i < READ_GATE_WIDTH; i++) void gatedRead('/api/x', null, () => new Promise<Response>(resolve => { finish.push(resolve) }))
    const order: string[] = []
    const queue = (name: string) => () => { order.push(name); return never() }
    void gatedRead('/api/x', null, queue('ordinary-1'))
    void gatedRead('/api/x', null, queue('ordinary-2'))
    void asFrontRead(() => gatedRead('/api/x', null, queue('front-1')))
    void asFrontRead(() => gatedRead('/api/x', null, queue('front-2')))
    // A front read waits for a place like any other: nothing goes out past the width.
    expect(order).toEqual([])

    for (const answer of finish) answer(new Response(null))
    await settle()
    expect(order).toEqual(['front-1', 'front-2', 'ordinary-1', 'ordinary-2'])
  })

  it('a read started after asFrontRead has returned waits in the ordinary line', async () => {
    let finish!: (r: Response) => void
    for (let i = 0; i < READ_GATE_WIDTH - 1; i++) void gatedRead('/api/x', null, never)
    void gatedRead('/api/x', null, () => new Promise<Response>(resolve => { finish = resolve }))
    const order: string[] = []
    void gatedRead('/api/x', null, () => { order.push('ordinary'); return never() })
    const late = asFrontRead(() => Promise.resolve()).then(() => gatedRead('/api/x', null, () => { order.push('late'); return never() }))
    void late
    await settle()
    finish(new Response(null))
    await settle()
    expect(order).toEqual(['ordinary'])
  })

  it('a front read aborted while it waits is never sent, and the next one in line still goes', async () => {
    let finish!: (r: Response) => void
    for (let i = 0; i < READ_GATE_WIDTH - 1; i++) void gatedRead('/api/x', null, never)
    void gatedRead('/api/x', null, () => new Promise<Response>(resolve => { finish = resolve }))
    const controller = new AbortController()
    const dropped = vi.fn(never)
    const waiting = asFrontRead(() => gatedRead('/api/x', controller.signal, dropped))
    const next = vi.fn(never)
    void gatedRead('/api/x', null, next)
    controller.abort()
    await expect(waiting).rejects.toMatchObject({ name: 'AbortError' })
    finish(new Response(null))
    await settle()
    expect(dropped).not.toHaveBeenCalled()
    expect(next).toHaveBeenCalledTimes(1)
  })
})

describe('a read a person is waiting on', () => {
  /** Fill the gate and queue three ordinary reads behind it. */
  const fillAndQueue = () => {
    for (let i = 0; i < READ_GATE_WIDTH + 3; i++) void api.crewWorkers(`root-${i}`).catch(() => undefined)
    expect(reads()).toBe(READ_GATE_WIDTH)
  }

  it('opening a chat reads its page at the next free place, ahead of the reads queued before it', async () => {
    fillAndQueue()
    void createTestStore().dispatch(switchSlot('chat-1-100'))
    expect(reads()).toBe(READ_GATE_WIDTH)

    calls[0].answer(json({ workers: [] }))
    await settle()
    expect(reads()).toBe(READ_GATE_WIDTH + 1)
    expect(calls.at(-1)?.url).toContain('/api/chat/slots/chat-1-100?')
  })

  it('the app list reads at the next free place, ahead of the reads queued before it', async () => {
    // An app tab restored with the page mounts only once this list answers.
    fillAndQueue()
    void api.listApps().catch(() => undefined)
    // A front read still waits for a place: nothing goes out past the width.
    expect(reads()).toBe(READ_GATE_WIDTH)

    calls[0].answer(json({ workers: [] }))
    await vi.waitFor(() => expect(reads()).toBe(READ_GATE_WIDTH + 1))
    expect(calls.at(-1)?.url).toBe('/api/apps')
  })

  it('the session list keeps its place in the ordinary line, so the folders asked for before it still answer first', async () => {
    fillAndQueue()
    void createTestStore().dispatch(fetchSlots())

    calls[0].answer(json({ workers: [] }))
    await settle()
    expect(reads()).toBe(READ_GATE_WIDTH + 1)
    expect(calls.at(-1)?.url).toContain('root-4')
  })
})

describe('the chat the address names, on a start', () => {
  const KEY = 'chat-1-100'
  const PAGE = {
    messages: [{ role: 'user', content: 'hello', ts: '2026-12-01T10:00:00.000Z', meta: { mid: 'm-1' } }],
    running: false, stopping: false, turn: 3, turn_gen: 'g1', total: 1, has_more: false,
  }
  const row = (extra: Record<string, unknown> = {}) => ({
    key: KEY, title: 'Plan the week', messages: 1, running: false,
    last_ts: '2026-12-01T10:00:00.000Z', turn: 3, turn_gen: 'g1', ...extra,
  })
  const notFound = () => new Response(JSON.stringify({ error: 'not found' }), { status: 404, headers: { 'Content-Type': 'application/json' } })
  const pageReads = (key = KEY) => calls.filter(c => c.method === 'GET' && c.url.startsWith(`/api/chat/slots/${key}?`))
  /** The newest ask for the chat list. */
  const listRead = () => calls.filter(c => c.url === '/api/chat/slots?crew=all').at(-1)
  beforeEach(() => { __resetEarlyReadForTests() })
  /** A start: the chat list is asked, and the page of the chat the address names. */
  const start = async (urlSlot: string | null = KEY) => {
    const store = createTestStore()
    void store.dispatch(fetchSlots())
    readSwitchPageEarly(urlSlot, store.getState())
    await settle()
    return store
  }

  it('asks its first page at once, beside the chat list, not after it', async () => {
    await start()
    // Neither has answered: both are out together.
    expect(listRead()).toBeDefined()
    expect(pageReads()).toHaveLength(1)
  })

  it('asks nothing early with no chat in the address, a short name, or a list already in', async () => {
    await start(null)
    await start('chat-7') // a short name: the list says which session it means
    const loaded = createTestStore()
    void loaded.dispatch(fetchSlots())
    await settle()
    listRead()!.answer(json([row()]))
    await settle()
    readSwitchPageEarly(KEY, loaded.getState())
    await settle()
    expect(calls.filter(c => c.url.startsWith('/api/chat/slots/'))).toEqual([])
  })

  it('a page that lands before the list is the one the open shows, and is not read again', async () => {
    const store = await start()
    pageReads()[0].answer(json(PAGE))
    await settle()
    listRead()!.answer(json([row()]))
    await settle()

    await store.dispatch(switchSlot(KEY))

    expect(pageReads()).toHaveLength(1)
    const state = store.getState()
    expect(state.chat.activeSlot).toBe(KEY)
    expect(state.chat.messages.map(m => m.content)).toEqual(['hello'])
    // The title drawn for it is the list's row, which is in by then.
    expect(state.dashboard.slots.find(s => s.key === KEY)?.title).toBe('Plan the week')
  })

  it('a page the list shows to be older, or a running chat, is read again when it opens', async () => {
    for (const extra of [{ last_ts: '2026-12-01T10:05:00.000Z' }, { running: true }]) {
      calls = []
      __resetReadGateForTests()
      __resetEarlyReadForTests()
      const store = await start()
      pageReads()[0].answer(json(PAGE))
      listRead()!.answer(json([row(extra)]))
      await settle()
      const opening = store.dispatch(switchSlot(KEY))
      await settle()
      expect(pageReads()).toHaveLength(2)
      pageReads()[1].answer(json({ ...PAGE, ...('running' in extra ? { running: true } : {}) }))
      await opening
    }
  })

  it('a running chat does not wait for an early read still on its way: the open asks its own page at once', async () => {
    const store = await start()
    listRead()!.answer(json([row({ running: true })]))
    await settle()

    const opening = store.dispatch(switchSlot(KEY))
    await settle()
    // The early read has not answered, and the open has already asked its own page.
    expect(pageReads()).toHaveLength(2)
    pageReads()[1].answer(json({ ...PAGE, running: true }))
    await opening

    // The early read settles on its own, and nothing reads the page again.
    pageReads()[0].answer(json(PAGE))
    await settle()
    expect(pageReads()).toHaveLength(2)
  })

  it('an early read that answered not found is not taken: the open reads again, and a 404 takes today\'s path', async () => {
    const store = await start()
    pageReads()[0].answer(notFound())
    listRead()!.answer(json([row()]))
    await settle()

    const opening = store.dispatch(switchSlot(KEY))
    await settle()
    expect(pageReads()).toHaveLength(2)
    pageReads()[1].answer(notFound())
    const result = await opening

    expect(switchSlot.rejected.match(result)).toBe(true)
    expect((result.payload as { status?: number } | undefined)?.status).toBe(404)
  })

  it('an early read for one chat is not taken by an open of another', async () => {
    const store = await start('chat-2-200')
    const opening = store.dispatch(switchSlot(KEY))
    await settle()
    expect(pageReads()).toHaveLength(1)
    pageReads()[0].answer(json(PAGE))
    await opening
    expect(pageReads('chat-2-200')).toHaveLength(1)
  })

  it('the early read is a front read inside the width of four, and the app list stays one', async () => {
    for (let i = 0; i < READ_GATE_WIDTH + 3; i++) void api.crewWorkers(`root-${i}`).catch(() => undefined)
    expect(reads()).toBe(READ_GATE_WIDTH)
    readSwitchPageEarly(KEY, createTestStore().getState())
    void api.listApps().catch(() => undefined)
    // Front reads still wait for a place: nothing goes out past the width.
    expect(reads()).toBe(READ_GATE_WIDTH)

    calls[0].answer(json({ workers: [] }))
    await settle()
    expect(reads()).toBe(READ_GATE_WIDTH + 1)
    expect(calls.at(-1)?.url).toContain(`/api/chat/slots/${KEY}?`)
    calls[1].answer(json({ workers: [] }))
    await vi.waitFor(() => expect(reads()).toBe(READ_GATE_WIDTH + 2))
    expect(calls.at(-1)?.url).toBe('/api/apps')
  })
})
