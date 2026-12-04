/**
 * The "Only my messages" fold over the transcript's display rows
 * (`ownTurnsFold.ts`): what folds, what never does, and what a fold line keeps
 * while the transcript grows at either end.
 */
import { describe, expect, it } from 'vitest'
import type { ChatMessage } from '../../types'
import { createTurnGrouper, groupDisplayItems } from './groupDisplayItems'
import { createOwnTurnsFolder, foldableRows, foldMemberOf, hasTurnNobodyTyped, ownFoldKey, ownFoldTailKey, type FoldNeeds, type KeptReply } from './ownTurnsFold'
import type { DisplayItem, OwnTurnsFold } from './types'

let clock = 0
const row = (role: string, content = '', meta?: Record<string, unknown>): ChatMessage =>
  ({ role, content, cls: '', ts: `t${++clock}`, ...(meta ? { meta } : {}) } as ChatMessage)
const typed = (content = 'hello') => row('user', content, { human: true })
const reply = (content = 'done') => row('assistant', content)
const checkIn = (content = 'check in') => row('nudge', content)
const note = (content = 'a note') => row('user', content, { relay: { senderKey: 'chat-7', via: 'session_send' } })
/** A turn nobody typed that holds a tool call, so the grouper wraps its reply as one block. */
const workingCheckIn = () => [checkIn(), reply('looking'), row('tool', 'ran'), reply('nothing new')]

const msgKey = (m: ChatMessage) => m.ts as string
const NONE: ReadonlySet<string> = new Set()

function fold(messages: ChatMessage[], options: { open?: Iterable<string>; needs?: FoldNeeds | null; folder?: ReturnType<typeof createOwnTurnsFolder>; group?: typeof groupDisplayItems; keep?: KeptReply[] } = {}) {
  const items = (options.group ?? groupDisplayItems)(messages).turns
  const folder = options.folder ?? createOwnTurnsFolder()
  const out = folder(items, messages, { openIds: options.open ? new Set(options.open) : NONE, msgKey, needs: options.needs ?? null, keep: options.keep })
  return { items, out, lines: out.map(lineOf).filter((l): l is OwnTurnsFold => l !== null) }
}
const lineOf = (item: DisplayItem): OwnTurnsFold | null => (item.kind === 'turn' && item.ownFold) || null
/** The messages a list of display rows draws, fold lines included. */
function drawn(items: DisplayItem[]): ChatMessage[] {
  const out: ChatMessage[] = []
  const of = (t: DisplayItem) => {
    if (t.kind === 'single') out.push(t.msg)
    else if (t.kind === 'group') out.push(...t.msgs)
    else t.items.forEach(of)
  }
  items.forEach(of)
  return out
}
/** The messages drawn outside every closed fold line. */
const shown = (items: DisplayItem[]) => drawn(items.filter(item => !lineOf(item)))

describe('what folds', () => {
  it('each run of consecutive turns nobody typed becomes one line; the person\'s messages and replies stay as they were', () => {
    const one = [typed('one'), reply('r1')]
    const run = [checkIn(), reply(), ...workingCheckIn(), note(), reply()]
    const two = [typed('two'), reply('r2')]
    const tail = [checkIn(), reply()]
    const messages = [...one, ...run, ...two, ...tail]
    const { items, out, lines } = fold(messages)

    expect(lines).toHaveLength(1)
    expect(lines[0].count).toBe(3)
    expect(lines[0].open).toBe(false)
    expect(lines[0].needs).toBeNull()
    expect(shown(out)).toEqual([...one, ...two, ...tail])
    // The closed line holds every row of its run, in order.
    expect(drawn(out)).toEqual(messages)
    // Rows outside a fold are the grouper's own objects.
    expect(out.filter(item => !lineOf(item)).every(item => items.includes(item))).toBe(true)
  })

  it('two runs apart make two lines, each with its own count', () => {
    const { lines } = fold([checkIn(), reply(), typed(), reply(), checkIn(), reply(), note(), reply(), typed(), reply()])
    expect(lines.map(l => l.count)).toEqual([1, 2])
  })

  it('hands the rows back untouched when nothing folds', () => {
    const personOnly = fold([typed('one'), reply(), typed('two'), reply()])
    expect(personOnly.out).toBe(personOnly.items)
    const newestOnly = fold([typed('one'), reply(), checkIn(), reply()])
    expect(newestOnly.out).toBe(newestOnly.items)
  })

  it('says whether a chat has a turn nobody typed at all', () => {
    expect(hasTurnNobodyTyped([typed(), reply()])).toBe(false)
    expect(hasTurnNobodyTyped([typed(), reply(), checkIn()])).toBe(true)
  })
})

describe('what never folds', () => {
  it('the newest turn, finished or not: it folds once the next turn starts', () => {
    const first = [typed('one'), reply()]
    const newest = [checkIn(), reply('nothing new')]
    expect(fold([...first, ...newest]).lines).toHaveLength(0)
    expect(fold([...first, ...newest, row('streaming', 'still writing')]).lines).toHaveLength(0)

    const next = [checkIn('again')]
    const after = fold([...first, ...newest, ...next])
    expect(after.lines.map(l => l.count)).toEqual([1])
    expect(shown(after.out)).toEqual([...first, ...next])
  })

  it('a message typed into a turn nobody typed, and what was written after it', () => {
    const steer = row('user', 'stop', { human: true, steer: true, steerState: 'consumed' })
    const messages = [checkIn(), reply('looking'), steer, reply('stopped'), typed('next'), reply()]
    const { out, lines } = fold(messages)
    expect(lines.map(l => l.count)).toEqual([1])
    expect(shown(out)).toEqual(messages.slice(2))
  })

  it('a turn that holds an approval or a form still waiting for an answer', () => {
    for (const role of ['permission', 'elicitation']) {
      const waiting = [checkIn('needs a yes'), reply('asking'), row(role, 'Allow?', { approval_id: 'a1' })]
      const messages = [checkIn(), reply(), ...waiting, checkIn('later'), reply(), typed(), reply()]
      const { foldable } = foldableRows(messages)
      expect(foldable).toEqual([true, true, false, false, false, true, true, false, false])
      // The turns around it still fold, as two lines with the waiting turn open between them.
      const { out, lines } = fold(messages)
      expect(lines.map(l => l.count)).toEqual([1, 1])
      expect(shown(out)).toEqual(expect.arrayContaining(waiting.filter(m => m.role !== 'permission')))
    }
  })

  it('folds a turn whose approval or form was answered', () => {
    const messages = [checkIn(), reply('asking'), row('permission', 'Allow?', { resolved: 'allow' }), row('elicitation', 'Which?', { resolved: true }), reply('done'), typed(), reply()]
    expect(foldableRows(messages).foldable).toEqual([true, true, true, true, true, false, false])
  })

  it('a turn that ended in an error nothing recovered', () => {
    const failed = [checkIn(), reply('trying'), row('error', 'the model call failed')]
    const messages = [...failed, typed(), reply()]
    expect(foldableRows(messages).foldable).toEqual([false, false, false, false, false])
    const { out, lines } = fold(messages)
    expect(lines).toHaveLength(0)
    expect(shown(out)).toEqual(messages)
  })

  it('folds a turn whose error a recovery followed', () => {
    const messages = [checkIn(), row('error', 'dropped'), row('inject', 'resuming', { injectKind: 'recovery' }), reply('done'), typed(), reply()]
    expect(foldableRows(messages).foldable).toEqual([true, true, true, true, false, false])
  })

  it('rows whose owner cannot be told', () => {
    const messages = [reply('the tail of a turn whose prompt is not loaded'), checkIn(), reply(), row('subagent', 'a report'), reply('noted'), typed(), reply()]
    expect(foldableRows(messages).foldable).toEqual([false, true, true, false, false, false, false])
  })
})

describe('a question that waits on the person', () => {
  const ask = () => row('assistant', '[Q3a] Should I restart the job?', { mid: 'm-ask' })
  const messages = () => [checkIn(), reply(), typed(), reply(), checkIn('report'), ask(), typed('later'), reply()]
  const one = (rowId: string | null, words = 'Q3a · Should I restart the job?'): FoldNeeds => ({ rowId, words, count: 1 })

  it('keeps the turn that holds it drawn, and the turns around it fold', () => {
    const all = messages()
    const { out, lines } = fold(all, { needs: one('m-ask') })
    expect(lines.map(l => [l.count, l.needs, l.asks ?? 0])).toEqual([[1, null, 0]])
    expect(shown(out)).toEqual(all.slice(2))
  })

  it('one ask whose row is loaded, or nothing waiting: the lines are drawn as before', () => {
    const typedAsk = row('assistant', '[Q4a] Ship it?', { mid: 'm-typed' })
    const all = [checkIn(), reply(), typed(), typedAsk, checkIn('report'), reply(), typed('later'), reply()]
    const asked = fold(all, { needs: one('m-typed', 'Q4a · Ship it?') })
    const idle = fold(all, { needs: null })
    for (const { out, lines } of [asked, idle]) {
      expect(lines.map(l => [l.count, l.needs])).toEqual([[1, null], [1, null]])
      expect(shown(out)).toEqual([all[2], typedAsk, all[6], all[7]])
    }
  })

  it('more than one waiting and the named row loaded: its turn stays drawn, and the last line after it says the count with no words', () => {
    const oldest = ask()
    const all = [checkIn('early'), reply(), typed(), reply(), checkIn('report'), oldest, typed('later'), reply(), checkIn('again'), reply(), typed('last'), reply()]
    const { out, lines } = fold(all, { needs: { rowId: 'm-ask', words: 'Q3a · Should I restart the job?', count: 2 } })
    expect(lines.map(l => [l.count, l.needs, l.asks ?? 0])).toEqual([[1, null, 0], [1, '', 2]])
    expect(shown(out)).toEqual([...all.slice(2, 8), ...all.slice(10)])
  })

  // A chat an installed app's store of waiting asks knows: the record counts
  // every waiting record and names the OLDEST one's reply, so a newer ask can
  // sit in a later reply that folds.
  it('the named row loaded in a turn the person typed, a second label in a later turn nobody typed: the last line says the count with no words', () => {
    const named = row('assistant', '[Q1a] Which region?', { mid: 'm-ask' })
    const newer = row('assistant', '[Q2a] Which size?', { mid: 'm-later' })
    const all = [checkIn('early'), reply(), typed('pick'), named, checkIn('later'), reply('looking'), row('tool', 'ran'), newer, typed('newest'), reply()]
    const { out, lines } = fold(all, { needs: { rowId: 'm-ask', words: 'Q1a · Which region?', count: 2 } })
    expect(lines.map(l => [l.count, l.needs, l.asks ?? 0])).toEqual([[1, null, 0], [1, '', 2]])
    expect(shown(out)).toEqual([all[2], named, ...all.slice(-2)])
  })

  // The named row as the FIRST row of its run (a note from another chat that
  // asks) and as a row in the MIDDLE of it: its turn stays drawn whether one
  // or more wait, and the turns of the run before and after it fold as lines
  // of their own.
  for (const [where, build] of [
    ['first', () => {
      const asks = note('[Q3a] Should I restart the job?')
      asks.meta = { ...asks.meta, mid: 'm-ask' }
      return { before: [] as ChatMessage[], turn: [asks, reply('ok')], after: [checkIn('c'), reply('c')], asks }
    }],
    ['middle', () => {
      const asks = ask()
      return { before: [checkIn('a'), reply('a')], turn: [checkIn('b'), asks], after: [checkIn('c'), reply('c')], asks }
    }],
  ] as const) {
    it(`the named row ${where} in its run: its turn stays drawn, one waiting or two, the run around it folds, and only with two the line after it counts`, () => {
      const { before, turn, after } = build()
      const all = [typed(), reply(), ...before, ...turn, ...after, typed('later'), reply()]
      const head = before.length ? [[1, null, 0]] : []
      for (const count of [1, 2]) {
        const { out, lines } = fold(all, { needs: { rowId: 'm-ask', words: 'Q3a · Should I restart the job?', count } })
        expect(lines.map(l => [l.count, l.needs, l.asks ?? 0])).toEqual([...head, count > 1 ? [1, '', 2] : [1, null, 0]])
        expect(shown(out)).toEqual([all[0], all[1], ...turn, ...all.slice(-2)])
      }
    })
  }

  it('the oldest ask\'s row is not loaded: the runs fold, and the line nearest the composer says it waits', () => {
    const all = messages()
    const { out, lines } = fold(all, { needs: one('m-on-an-older-page') })
    expect(lines.map(l => [l.count, l.needs, l.asks ?? 0])).toEqual([[1, null, 0], [1, 'Q3a · Should I restart the job?', 1]])
    expect(shown(out)).toEqual([all[2], all[3], all[6], all[7]])
  })

  it('the record names no row: the runs fold, and the line nearest the composer says it waits', () => {
    const all = messages()
    const { lines } = fold(all, { needs: one(null, 'Approve the deploy') })
    expect(lines.map(l => [l.count, l.needs, l.asks ?? 0])).toEqual([[1, null, 0], [1, 'Approve the deploy', 1]])
  })
})

/**
 * The chats the switch is for: almost every turn is one nobody typed (a
 * check-in with its replies and tool calls, a note from another chat, some
 * steered into the turn running), the person types a few times a day, and
 * several labelled questions wait on them, the oldest far above the loaded
 * rows. Built from the shape of two such chats, marks only.
 */
describe('a chat where nearly every turn is one nobody typed and several asks wait', () => {
  const wake = (n: number) => [checkIn(`wake ${n}`), reply('looking'), row('tool', 'ran'), row('tool', 'ran again'), reply('nothing new')]
  const steeredNote = () => row('user', 'a note steered in', { relay: { senderKey: 'chat-9', via: 'session_send' }, steer: true, steerState: 'consumed' })
  const wakeWithANote = (n: number) => [checkIn(`wake ${n}`), reply('looking'), steeredNote(), row('tool', 'ran'), reply('noted')]
  const noteTurn = () => [note('a report'), reply('read'), row('tool', 'filed'), reply('filed it')]
  const many = (from: number, n: number) => Array.from({ length: n }, (_, k) => wake(from + k)).flat()
  const shape = (middle: ChatMessage[] = []) => {
    const first = [typed('one'), reply('r1')]
    const runA = [...wake(1), ...wakeWithANote(2), ...noteTurn(), ...wake(3)]
    const second = [typed('two'), reply('r2')]
    const runB = [...many(4, 6), ...noteTurn(), ...wakeWithANote(10), ...middle, ...many(11, 6)]
    const newest = [checkIn('newest'), reply('still here')]
    return { first, second, newest, all: [...first, ...runA, ...second, ...runB, ...newest] }
  }
  const WORDS = 'Q1a · Which region?'

  it('five asks wait, the oldest not loaded: every finished turn nobody typed folds, and the line nearest the composer says how many wait', () => {
    const { first, second, newest, all } = shape()
    const { out, lines } = fold(all, { needs: { rowId: 'm-on-an-older-page', words: WORDS, count: 5 } })
    expect(lines.map(l => [l.count, l.needs, l.asks ?? 0])).toEqual([[4, null, 0], [14, WORDS, 5]])
    expect(shown(out)).toEqual([...first, ...second, ...newest])
    expect(drawn(out)).toEqual(all)
  })

  it('three wait and the named row is loaded: its turn stays drawn, the turns before and after it fold as lines of their own, and only the last line, after it, counts the asks', () => {
    const asks = row('assistant', '[Q1a] Which region?', { mid: 'm-ask' })
    const askTurn = [checkIn('asks'), reply('looking'), row('tool', 'ran'), asks]
    const { first, second, newest, all } = shape(askTurn)
    const { out, lines } = fold(all, { needs: { rowId: 'm-ask', words: WORDS, count: 3 } })
    expect(lines.map(l => [l.count, l.needs, l.asks ?? 0])).toEqual([[4, null, 0], [8, null, 0], [6, '', 3]])
    expect(shown(out)).toEqual([...first, ...second, ...askTurn, ...newest])
  })

  // For a chat no app's store of waiting asks knows, the gateway reads labelled
  // questions from the newest reply only, of a turn the person started: every
  // ask the record counts sits in that drawn reply, so a line above it that
  // counted them would point at nothing. (A chat a store knows can hold newer
  // asks in later replies; see the case of a second label in a later turn.)
  it('the newest reply holds two labelled asks: the line above it says nothing of them', () => {
    const { first, all } = shape()
    const runA = all.slice(first.length, all.findIndex(m => m.content === 'two'))
    const asking = row('assistant', '[Q1a] Which region?\n[Q1b] Which size?', { mid: 'm-newest' })
    const tail = [typed('two'), asking]
    const { out, lines } = fold([...first, ...runA, ...tail], { needs: { rowId: 'm-newest', words: WORDS, count: 2 } })
    expect(lines.map(l => [l.count, l.needs, l.asks ?? 0])).toEqual([[4, null, 0]])
    expect(shown(out)).toEqual([...first, ...tail])
  })

  it('a turn still running at the tail after a long stretch: every earlier turn of the stretch folds, and only the running one stays', () => {
    const first = [typed('one'), reply('r1')]
    const running = [checkIn('newest'), reply('looking'), row('tool', 'ran'), row('streaming', 'still writ')]
    const { out, lines } = fold([...first, ...many(1, 20), ...running])
    expect(lines.map(l => [l.count, l.needs, l.asks ?? 0])).toEqual([[20, null, 0]])
    expect(shown(out)).toEqual([...first, ...running])
  })

  it('one error nothing recovered in the middle of a long stretch: only its turn stays drawn, and the turns on both sides fold as two lines', () => {
    const first = [typed('one'), reply('r1')]
    const failed = [checkIn('fails'), reply('trying'), row('tool', 'ran'), row('error', 'the model call failed')]
    const last = [typed('two'), reply('r2')]
    const { out, lines } = fold([...first, ...many(1, 8), ...failed, ...many(20, 7), ...last])
    expect(lines.map(l => [l.count, l.needs, l.asks ?? 0])).toEqual([[8, null, 0], [7, null, 0]])
    expect(shown(out)).toEqual([...first, ...failed, ...last])
  })

  it('an open card block in the middle of a long run keeps its own turn drawn, and the turns around it fold', () => {
    const card = row('assistant', 'Pick one: [Q2a] staging or [Q2b] prod', { mid: 'm-card' })
    const cardTurn = [checkIn('picks'), reply('looking'), row('tool', 'ran'), card]
    const { first, second, newest, all } = shape(cardTurn)
    const { out, lines } = fold(all, { keep: [{ ts: card.ts as string, id: 'm-card' }] })
    expect(lines.map(l => [l.count, l.needs, l.asks ?? 0])).toEqual([[4, null, 0], [8, null, 0], [6, null, 0]])
    expect(shown(out)).toEqual([...first, ...second, ...cardTurn, ...newest])
  })
})

describe('an opened line', () => {
  const first = () => [typed('one'), reply()]
  const runA = checkIn('a')
  const runB = checkIn('b')
  const base = () => [...first(), runA, reply('ra'), runB, reply('rb'), typed('two'), reply()]

  it('is a header followed by its rows as rows of their own', () => {
    const messages = base()
    const closed = fold(messages)
    const member = closed.lines[0].members[1]
    const open = fold(messages, { open: [member] })
    expect(open.lines).toHaveLength(1)
    expect(open.lines[0].open).toBe(true)
    expect(open.lines[0].count).toBe(2)
    const header = open.out.find(lineOf) as DisplayItem & { kind: 'turn' }
    expect(header.items).toEqual([])
    // Every row is drawn, in order, and the rows of the run are the grouper's own.
    expect(drawn(open.out)).toEqual(messages)
    expect(open.out.filter(item => !lineOf(item))).toEqual(open.items)
  })

  it('has one member per turn, so it stays open while turns join the run at either end', () => {
    const messages = base()
    const { lines: [line] } = fold(messages)
    expect(line.members).toHaveLength(2)
    const opened = [line.members[0]]

    // A turn joins at the end: the turn after the run was nobody's too.
    const grownAtTail = [...first(), runA, reply('ra'), runB, reply('rb'), checkIn('c'), reply('rc'), typed('two'), reply()]
    const tail = fold(grownAtTail, { open: opened })
    expect(tail.lines[0].open).toBe(true)
    expect(tail.lines[0].count).toBe(3)

    // An older page lands in front: the run's head grows.
    const grownAtHead = [typed('zero'), reply(), checkIn('older'), reply('ro'), runA, reply('ra'), runB, reply('rb'), typed('two'), reply()]
    const head = fold(grownAtHead, { open: opened })
    expect(head.lines[0].open).toBe(true)
    expect(head.lines[0].count).toBe(3)
  })

  it('opening one line leaves the others closed', () => {
    const messages = [checkIn('a'), reply(), typed(), reply(), checkIn('b'), reply(), typed(), reply()]
    const closed = fold(messages)
    const { lines } = fold(messages, { open: closed.lines[1].members })
    expect(lines.map(l => l.open)).toEqual([false, true])
  })
})

describe('a line\'s identity', () => {
  const runA = checkIn('a')
  const runB = checkIn('b')

  it('is named by the run\'s first turn, so a turn joining at the end keeps the row', () => {
    const before = fold([typed(), reply(), runA, reply(), typed('x'), reply()])
    const after = fold([typed(), reply(), runA, reply(), runB, reply(), typed('x'), reply()])
    const key = (r: typeof before) => ownFoldKey(r.out.find(lineOf)!)
    expect(key(before)).toBe(`own-fold:${runA.ts}`)
    expect(key(after)).toBe(key(before))
  })

  it('has a second name by the run\'s last turn, which holds when an older page feeds its head', () => {
    const before = fold([typed(), reply(), runB, reply(), typed('x'), reply()])
    const after = fold([typed(), reply(), runA, reply(), runB, reply(), typed('x'), reply()])
    const tailKey = (r: typeof before) => ownFoldTailKey(r.out.find(lineOf)!)
    expect(tailKey(before)).toBe(`own-fold:${runB.ts}`)
    expect(tailKey(after)).toBe(tailKey(before))
  })

  it('names no other row', () => {
    const { items } = fold([typed(), reply(), ...workingCheckIn()])
    expect(items.map(ownFoldKey)).toEqual(items.map(() => undefined))
    expect(items.map(ownFoldTailKey)).toEqual(items.map(() => undefined))
  })

  it('is the same object while its run does not change, whatever else is written', () => {
    // The page's grouper hands settled rows back as the same objects; so does the folder.
    const folder = createOwnTurnsFolder()
    const group = createTurnGrouper()
    const settled = [typed(), reply(), checkIn(), reply(), typed('x')]
    const first = fold([...settled, row('streaming', 'ans')], { folder, group })
    const second = fold([...settled, row('streaming', 'answer')], { folder, group })
    expect(second.out).not.toBe(first.out)
    expect(second.out.find(lineOf)).toBe(first.out.find(lineOf))
  })
})

describe('a reply with a label\'s card block open on it', () => {
  it('keeps its own turn drawn while the block is open, the turn before it folds, and its turn folds once the block closes', () => {
    const card = row('assistant', 'Pick one: [Q2a] staging or [Q2b] prod', { mid: 'm-card' })
    const run = [checkIn('a'), reply('a'), checkIn('b'), card]
    const all = [typed(), reply(), ...run, typed('next'), reply()]
    const open = fold(all, { keep: [{ ts: card.ts as string, id: 'm-card' }] })
    expect(open.lines.map(l => l.count)).toEqual([1])
    expect(shown(open.out)).toEqual([all[0], all[1], run[2], card, ...all.slice(-2)])
    const closed = fold(all)
    expect(closed.lines.map(l => l.count)).toEqual([2])
    expect(shown(closed.out)).not.toContain(card)
  })

  it('names the reply by its time and, when the block knows it, its id; another run folds as before', () => {
    const card = row('assistant', 'Pick one', { mid: 'm-card' })
    const all = [checkIn('a'), reply('a'), typed(), reply(), checkIn('b'), card, typed('next'), reply()]
    const byTime = fold(all, { keep: [{ ts: card.ts as string }] })
    expect(byTime.lines.map(l => l.count)).toEqual([1])
    expect(shown(byTime.out)).toContain(card)
    const otherId = fold(all, { keep: [{ ts: card.ts as string, id: 'm-other' }] })
    expect(otherId.lines.map(l => l.count)).toEqual([1, 1])
  })
})

describe('the reading place a chat is restored to', () => {
  const ids = (m: ChatMessage) => ({ key: `a-${msgKey(m)}`, alt: `l-${msgKey(m)}` })

  it('inside a turn nobody typed: names that turn\'s member, by the row\'s last or first message', () => {
    const prompt = checkIn('a')
    const answer = reply('a')
    const all = [typed(), reply(), prompt, answer, typed('next'), reply()]
    expect(foldMemberOf(all, { key: ids(answer).key }, msgKey)).toBe(msgKey(prompt))
    expect(foldMemberOf(all, { key: 'a-gone', alt: ids(prompt).alt }, msgKey)).toBe(msgKey(prompt))
    // The member is the one the fold line opens by.
    const { lines } = fold(all)
    expect(lines[0].members).toEqual([msgKey(prompt)])
  })

  it('on the person\'s own row, a fold line\'s own name or a row not loaded: names nothing', () => {
    const own = typed()
    const all = [own, reply(), checkIn(), reply(), typed('next'), reply()]
    expect(foldMemberOf(all, ids(own), msgKey)).toBeNull()
    expect(foldMemberOf(all, { key: 'a-own-fold:t1', alt: 'l-own-fold:t1' }, msgKey)).toBeNull()
    expect(foldMemberOf(all, { key: 'a-older-page' }, msgKey)).toBeNull()
  })

  it('in a turn nobody typed that is drawn in full (the newest, one still waiting, an unrecovered error): names nothing', () => {
    const newest = reply('the newest report')
    expect(foldMemberOf([typed(), reply(), checkIn(), reply(), checkIn(), newest], ids(newest), msgKey)).toBeNull()
    for (const role of ['permission', 'elicitation']) {
      const asking = reply('asking')
      const all = [typed(), reply(), checkIn(), asking, row(role, 'Allow?', { approval_id: 'a1' }), typed('next'), reply()]
      expect(foldMemberOf(all, ids(asking), msgKey)).toBeNull()
    }
    const trying = reply('trying')
    expect(foldMemberOf([typed(), reply(), checkIn(), trying, row('error', 'the call failed'), typed('next'), reply()], ids(trying), msgKey)).toBeNull()
  })

  it('in a turn the named ask or a card block keeps drawn: still names its member, so that turn opens once it would fold', () => {
    const prompt = checkIn('a')
    const card = row('assistant', '[Q3a] Restart it?', { mid: 'm-ask' })
    const all = [typed(), reply(), prompt, card, typed('next'), reply()]
    expect(fold(all, { needs: { rowId: 'm-ask', words: 'Q3a', count: 2 } }).lines).toEqual([])
    expect(fold(all, { keep: [{ ts: card.ts as string, id: 'm-ask' }] }).lines).toEqual([])
    expect(foldMemberOf(all, ids(prompt), msgKey)).toBe(msgKey(prompt))
    expect(fold(all, { open: [msgKey(prompt)] }).lines.map(l => l.open)).toEqual([true])
  })
})
