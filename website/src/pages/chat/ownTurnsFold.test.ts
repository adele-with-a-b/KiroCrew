/**
 * The "Only my messages" fold over the transcript's display rows
 * (`ownTurnsFold.ts`): what folds, what never does, and what a fold line keeps
 * while the transcript grows at either end.
 */
import { describe, expect, it } from 'vitest'
import type { ChatMessage } from '../../types'
import { createTurnGrouper, groupDisplayItems } from './groupDisplayItems'
import { createOwnTurnsFolder, foldableRows, foldMemberOf, hasTurnNobodyTyped, heldTurnKey, ownFoldKey, ownFoldTailKey, type FoldNeeds, type KeptReply } from './ownTurnsFold'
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

function fold(messages: ChatMessage[], options: { open?: Iterable<string>; needs?: FoldNeeds | null; folder?: ReturnType<typeof createOwnTurnsFolder>; group?: typeof groupDisplayItems; keep?: KeptReply[]; running?: boolean; held?: string | null } = {}) {
  const items = (options.group ?? groupDisplayItems)(messages).turns
  const folder = options.folder ?? createOwnTurnsFolder()
  const out = folder(items, messages, { openIds: options.open ? new Set(options.open) : NONE, msgKey, needs: options.needs ?? null, keep: options.keep, running: options.running, held: options.held })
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
    const { items, out, lines } = fold(messages, { running: true })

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
    const newestOnly = fold([typed('one'), reply(), checkIn(), reply()], { running: true })
    expect(newestOnly.out).toBe(newestOnly.items)
  })

  it('says whether a chat has a turn nobody typed at all', () => {
    expect(hasTurnNobodyTyped([typed(), reply()])).toBe(false)
    expect(hasTurnNobodyTyped([typed(), reply(), checkIn()])).toBe(true)
  })
})

describe('what never folds', () => {
  it('a turn the reader saw run (`held`, its prompt\'s key): it stays drawn once ended while it is the newest, and folds once the next turn\'s prompt arrives, all but the reply it ended on', () => {
    const first = [typed('one'), reply()]
    const wake = checkIn()
    const answer = row('assistant', 'nothing new', { turnEnded: true })
    const watched = [...first, wake, answer]
    expect(fold(watched, { held: msgKey(wake) }).lines).toHaveLength(0)
    expect(fold(watched, { held: null }).lines.map(l => l.count)).toEqual([1])
    const next = [...watched, checkIn('again'), row('assistant', 'still nothing', { turnEnded: true })]
    const after = fold(next, { held: msgKey(wake) })
    expect(after.lines.map(l => l.count)).toEqual([1, 1])
    expect(shown(after.out)).toEqual([...first, answer, next[5]])
    expect(heldTurnKey(watched.slice(0, 3), msgKey)).toBe(msgKey(wake))
    expect(heldTurnKey(watched, msgKey)).toBeNull()
  })

  it('the newest turn while the transcript is running: it folds once it has ended', () => {
    const first = [typed('one'), reply()]
    const newest = [checkIn(), reply('nothing new')]
    expect(fold([...first, ...newest], { running: true }).lines).toHaveLength(0)
    expect(fold([...first, ...newest, row('streaming', 'still writing')], { running: true }).lines).toHaveLength(0)

    const next = [checkIn('again')]
    const after = fold([...first, ...newest, ...next], { running: true })
    expect(after.lines.map(l => l.count)).toEqual([1])
    expect(shown(after.out)).toEqual([...first, ...next])
    const ended = fold([...first, ...newest])
    expect(ended.lines.map(l => l.count)).toEqual([1])
    expect(shown(ended.out)).toEqual(first)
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

  it('folds a turn nobody typed that ended in an error nothing recovered, the error with it', () => {
    const failed = [checkIn(), reply('trying'), row('error', 'the model call failed')]
    const messages = [...failed, typed(), reply()]
    expect(foldableRows(messages).foldable).toEqual([true, true, true, false, false])
    const { out, lines } = fold(messages)
    expect(lines.map(l => l.count)).toEqual([1])
    expect(shown(out)).toEqual(messages.slice(3))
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

  it('keeps the row that holds it drawn; its prompt and the turns around it fold', () => {
    const all = messages()
    const { out, lines } = fold(all, { needs: one('m-ask') })
    expect(lines.map(l => [l.count, l.needs, l.asks ?? 0])).toEqual([[1, null, 0], [1, null, 0]])
    expect(shown(out)).toEqual([all[2], all[3], all[5], all[6], all[7]])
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

  it('more than one waiting and the named row loaded: that row stays drawn, and the last line after it says the count with no words', () => {
    const oldest = ask()
    const all = [checkIn('early'), reply(), typed(), reply(), checkIn('report'), oldest, typed('later'), reply(), checkIn('again'), reply(), typed('last'), reply()]
    const { out, lines } = fold(all, { needs: { rowId: 'm-ask', words: 'Q3a · Should I restart the job?', count: 2 } })
    expect(lines.map(l => [l.count, l.needs, l.asks ?? 0])).toEqual([[1, null, 0], [1, null, 0], [1, '', 2]])
    expect(shown(out)).toEqual([all[2], all[3], ...all.slice(5, 8), ...all.slice(10)])
  })

  // A chat an installed app's store of waiting asks knows: the record counts
  // every waiting record and names the OLDEST one's reply. A newer ask in a
  // later reply with its label stays drawn by the label rule; its prompt folds.
  it('the named row loaded in a turn the person typed, a second label in a later turn nobody typed: that reply stays drawn, and the last line says the count with no words', () => {
    const named = row('assistant', '[Q1a] Which region?', { mid: 'm-ask' })
    const newer = row('assistant', '[Q2a] Which size?', { mid: 'm-later' })
    const all = [checkIn('early'), reply(), typed('pick'), named, checkIn('later'), reply('looking'), row('tool', 'ran'), newer, typed('newest'), reply()]
    const { out, lines } = fold(all, { needs: { rowId: 'm-ask', words: 'Q1a · Which region?', count: 2 } })
    expect(lines.map(l => [l.count, l.needs, l.asks ?? 0])).toEqual([[1, null, 0], [1, '', 2]])
    expect(shown(out)).toEqual([all[2], named, newer, ...all.slice(-2)])
  })

  // The named row as the FIRST row of its run (a note from another chat that
  // asks) and as a row in the MIDDLE of it: that row stays drawn whether one
  // or more wait, and the rest of its turn and the run around it fold as lines
  // before and after it.
  for (const [where, build] of [
    ['first', () => {
      const asks = note('[Q3a] Should I restart the job?')
      asks.meta = { ...asks.meta, mid: 'm-ask' }
      return { before: [] as ChatMessage[], turn: [asks, reply('ok')], after: [checkIn('c'), reply('c')], asks, head: [] as number[][] }
    }],
    ['middle', () => {
      const asks = ask()
      return { before: [checkIn('a'), reply('a')], turn: [checkIn('b'), asks], after: [checkIn('c'), reply('c')], asks, head: [[2, null, 0]] }
    }],
  ] as const) {
    it(`the named row ${where} in its run: that row stays drawn, one waiting or two, the rest of the run folds, and only with two the line after it counts`, () => {
      const { before, turn, after, asks, head } = build()
      const all = [typed(), reply(), ...before, ...turn, ...after, typed('later'), reply()]
      for (const count of [1, 2]) {
        const { out, lines } = fold(all, { needs: { rowId: 'm-ask', words: 'Q3a · Should I restart the job?', count } })
        expect(lines.map(l => [l.count, l.needs, l.asks ?? 0])).toEqual([...head, count > 1 ? [1, '', 2] : [1, null, 0]])
        expect(shown(out)).toEqual([all[0], all[1], asks, ...all.slice(-2)])
      }
    })
  }

  it('the oldest ask\'s row is not loaded: the runs fold, and the line nearest the composer says it waits', () => {
    const all = messages()
    const { out, lines } = fold(all, { needs: one('m-on-an-older-page') })
    expect(lines.map(l => [l.count, l.needs, l.asks ?? 0])).toEqual([[1, null, 0], [1, 'Q3a · Should I restart the job?', 1]])
    // The loaded reply with a label stays drawn by the label rule.
    expect(shown(out)).toEqual([all[2], all[3], all[5], all[6], all[7]])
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
    const { first, second, all } = shape()
    const { out, lines } = fold(all, { needs: { rowId: 'm-on-an-older-page', words: WORDS, count: 5 } })
    expect(lines.map(l => [l.count, l.needs, l.asks ?? 0])).toEqual([[4, null, 0], [15, WORDS, 5]])
    expect(shown(out)).toEqual([...first, ...second])
    expect(drawn(out)).toEqual(all)
  })

  it('three wait and the named row is loaded: that row stays drawn, the turns before and after it fold as lines of their own, and only the last line, after it, counts the asks', () => {
    const asks = row('assistant', '[Q1a] Which region?', { mid: 'm-ask' })
    const askTurn = [checkIn('asks'), reply('looking'), row('tool', 'ran'), asks]
    const { first, second, all } = shape(askTurn)
    const { out, lines } = fold(all, { needs: { rowId: 'm-ask', words: WORDS, count: 3 } })
    expect(lines.map(l => [l.count, l.needs, l.asks ?? 0])).toEqual([[4, null, 0], [9, null, 0], [7, '', 3]])
    expect(shown(out)).toEqual([...first, ...second, asks])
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
    const { out, lines } = fold([...first, ...many(1, 20), ...running], { running: true })
    expect(lines.map(l => [l.count, l.needs, l.asks ?? 0])).toEqual([[20, null, 0]])
    expect(shown(out)).toEqual([...first, ...running])
  })

  it('one error nothing recovered in the middle of a long stretch: its turn folds with the turns on both sides, as one line', () => {
    const first = [typed('one'), reply('r1')]
    const failed = [checkIn('fails'), reply('trying'), row('tool', 'ran'), row('error', 'the model call failed')]
    const last = [typed('two'), reply('r2')]
    const { out, lines } = fold([...first, ...many(1, 8), ...failed, ...many(20, 7), ...last])
    expect(lines.map(l => [l.count, l.needs, l.asks ?? 0])).toEqual([[16, null, 0]])
    expect(shown(out)).toEqual([...first, ...last])
  })

  it('an open card block in the middle of a long run keeps its reply drawn, and the rows around it fold', () => {
    const card = row('assistant', 'Pick one: [Q2a] staging or [Q2b] prod', { mid: 'm-card' })
    const cardTurn = [checkIn('picks'), reply('looking'), row('tool', 'ran'), card]
    const { first, second, all } = shape(cardTurn)
    const { out, lines } = fold(all, { keep: [{ ts: card.ts as string, id: 'm-card' }] })
    expect(lines.map(l => [l.count, l.needs, l.asks ?? 0])).toEqual([[4, null, 0], [9, null, 0], [7, null, 0]])
    expect(shown(out)).toEqual([...first, ...second, card])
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
  it('keeps the reply drawn while the block is open, its prompt and the turn before it fold, and it folds once the block closes', () => {
    const card = row('assistant', 'Pick one: [Q2a] staging or [Q2b] prod', { mid: 'm-card' })
    const run = [checkIn('a'), reply('a'), checkIn('b'), card]
    const all = [typed(), reply(), ...run, typed('next'), reply()]
    const open = fold(all, { keep: [{ ts: card.ts as string, id: 'm-card' }] })
    expect(open.lines.map(l => l.count)).toEqual([2])
    expect(shown(open.out)).toEqual([all[0], all[1], card, ...all.slice(-2)])
    const closed = fold(all)
    expect(closed.lines.map(l => l.count)).toEqual([2])
    expect(shown(closed.out)).not.toContain(card)
  })

  it('names the reply by its time and, when the block knows it, its id; another run folds as before', () => {
    const card = row('assistant', 'Pick one', { mid: 'm-card' })
    const all = [checkIn('a'), reply('a'), typed(), reply(), checkIn('b'), card, typed('next'), reply()]
    const byTime = fold(all, { keep: [{ ts: card.ts as string }] })
    expect(byTime.lines.map(l => l.count)).toEqual([1, 1])
    expect(shown(byTime.out)).toContain(card)
    expect(shown(byTime.out)).not.toContain(all[4])
    const otherId = fold(all, { keep: [{ ts: card.ts as string, id: 'm-other' }] })
    expect(otherId.lines.map(l => l.count)).toEqual([1, 1])
    expect(shown(otherId.out)).not.toContain(card)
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

  it('on a row that is drawn (a reply with a label, a turn still waiting): names nothing', () => {
    const labelled = row('assistant', '[R2] the newest report')
    expect(foldMemberOf([typed(), reply(), checkIn(), reply(), checkIn(), labelled], ids(labelled), msgKey)).toBeNull()
    for (const role of ['permission', 'elicitation']) {
      const asking = reply('asking')
      const all = [typed(), reply(), checkIn(), asking, row(role, 'Allow?', { approval_id: 'a1' }), typed('next'), reply()]
      expect(foldMemberOf(all, ids(asking), msgKey)).toBeNull()
    }
  })

  it('in the newest turn, or a turn that ended in an error: names its prompt, read as if no turn were running', () => {
    const last = checkIn()
    const newest = reply('the newest report')
    expect(foldMemberOf([typed(), reply(), checkIn(), reply(), last, newest], ids(newest), msgKey)).toBe(msgKey(last))
    const failing = checkIn()
    const trying = reply('trying')
    expect(foldMemberOf([typed(), reply(), failing, trying, row('error', 'the call failed'), typed('next'), reply()], ids(trying), msgKey)).toBe(msgKey(failing))
  })

  it('on the prompt of a turn whose reply stays drawn: names that prompt, whose line opens by it', () => {
    const prompt = checkIn('a')
    const card = row('assistant', 'Restart it?', { mid: 'm-ask' })
    const all = [typed(), reply(), prompt, card, typed('next'), reply()]
    expect(shown(fold(all, { needs: { rowId: 'm-ask', words: 'Q3a', count: 2 } }).out)).toContain(card)
    expect(shown(fold(all, { keep: [{ ts: card.ts as string, id: 'm-ask' }] }).out)).toContain(card)
    expect(foldMemberOf(all, ids(prompt), msgKey)).toBe(msgKey(prompt))
    expect(fold(all, { open: [msgKey(prompt)], keep: [{ ts: card.ts as string, id: 'm-ask' }] }).lines.map(l => l.open)).toEqual([true])
  })
})

describe('what the person finds again, and what folds away', () => {
  const steeredNote = () => row('user', 'a note', { relay: { senderKey: 'chat-7', via: 'session_send' }, steer: true, steerState: 'consumed' })
  const steeredWake = () => row('nudge', 'a wake', { steer: true, steerState: 'consumed' })
  const labelled = (content: string) => row('assistant', content)

  it('S2: a reply with a reference label, in a turn nobody typed, stays drawn on its own; its prompt and steps fold', () => {
    const prompt = note('please look')
    const steps = [reply('looking'), row('tool', 'ran')]
    const ref = labelled('Found it.\n\n[R4] The lorem ipsum, in two parts')
    const messages = [typed('one'), reply('r1'), checkIn(), reply('nothing'), prompt, ...steps, ref, typed('two'), reply('r2')]
    const { out, lines } = fold(messages)
    expect(shown(out)).toEqual([messages[0], messages[1], ref, messages[8], messages[9]])
    // The line before it holds both turns nobody typed and counts them.
    expect(lines.map(l => l.count)).toEqual([2])
    expect(drawn(out.filter(item => lineOf(item)))).toEqual(messages.slice(2, 7))
  })

  it('S2: a question label after a list marker, heading or bold, and a last [OPTIONS:] line, keep their reply; a label in code or a quote does not', () => {
    const kept = [
      labelled('Two things.\n- [Q5a] Should I ship it?'),
      labelled('## [R12] The dolor sit plan'),
      labelled('**[Q7b] Restart the job?** I would.'),
      labelled('Pick one.\n[OPTIONS: Ship it | Wait]'),
    ]
    const folded = [labelled('```\n[Q5a] inside code\n```'), labelled('> [R3] a quote'), labelled('[R4](https://example.invalid) is a link'), labelled('it mentions [Q2a] mid-line')]
    const messages: ChatMessage[] = [typed('start'), reply()]
    for (const m of [...kept, ...folded]) messages.push(checkIn(), m)
    messages.push(typed('end'), reply())
    expect(shown(fold(messages).out)).toEqual([messages[0], messages[1], ...kept, ...messages.slice(-2)])
  })

  it('S2: the rows after the reply in its own turn fold in a line of their own, which opens apart', () => {
    const ref = labelled('[R9] lorem ipsum')
    const after = [row('tool', 'report'), reply('reported')]
    const messages = [typed('one'), reply(), checkIn(), reply('looking'), row('tool', 'ran'), ref, ...after, checkIn('next'), reply('quiet'), typed('two'), reply()]
    const { out, lines } = fold(messages)
    expect(shown(out)).toEqual([messages[0], messages[1], ref, ...messages.slice(-2)])
    expect(lines.map(l => l.count)).toEqual([1, 1])
    expect(new Set(lines.map(l => l.id)).size).toBe(2)
    const opened = fold(messages, { open: lines[1].members })
    expect(opened.lines.map(l => l.open)).toEqual([false, true])
  })

  it('F1: the newest turn nobody typed folds once it ended; while it runs it stays drawn', () => {
    const first = [typed('one'), reply()]
    const newest = [note('from another chat'), reply('looked, nothing new')]
    const ended = fold([...first, ...newest])
    expect(ended.lines.map(l => l.count)).toEqual([1])
    expect(shown(ended.out)).toEqual(first)
    const items = groupDisplayItems([...first, ...newest]).turns
    const running = createOwnTurnsFolder()(items, [...first, ...newest], { openIds: NONE, msgKey, needs: null, running: true })
    expect(running).toBe(items)
  })

  it('F1: a note or a wake steered into the person\'s own turn folds on its own; the rest of the answer stays', () => {
    const ask = typed('please do it')
    const noteIn = steeredNote()
    const wakeIn = steeredWake()
    const messages = [ask, reply('on it'), noteIn, reply('still on it'), wakeIn, reply('done'), typed('next'), reply()]
    const { out, lines } = fold(messages)
    expect(shown(out)).toEqual([ask, messages[1], messages[3], messages[5], messages[6], messages[7]])
    expect(lines.map(l => l.count)).toEqual([1, 1])
    expect(hasTurnNobodyTyped([ask, reply(), noteIn, reply()])).toBe(true)
  })

  it('F1 and F2: an automatic recovery, the error and the retry notice of a turn nobody typed fold with it', () => {
    const failed = [checkIn(), reply('trying'), row('notice', 'retrying', { notice: 'harness_api_retry' }), row('error', 'the model call failed'), row('inject', 'resuming', { injectKind: 'recovery', turnActor: 'autonudge' }), reply('done')]
    const stopped = [note('look'), reply('trying'), row('error', 'cut short')]
    const messages = [typed('one'), reply(), ...failed, ...stopped, typed('two'), reply()]
    const { out, lines } = fold(messages)
    expect(shown(out)).toEqual([messages[0], messages[1], ...messages.slice(-2)])
    expect(lines.map(l => l.count)).toEqual([2])
  })

  it('F2: an error inside the answer to the person\'s own message stays', () => {
    const mine = [typed('run it'), reply('running'), row('error', 'the call failed'), row('notice', 'retrying', { notice: 'harness_api_retry' })]
    const messages = [...mine, checkIn(), reply(), typed('next'), reply()]
    expect(shown(fold(messages).out)).toEqual([...mine, ...messages.slice(-2)])
  })
})

describe('a workflow\'s result and the reply to it', () => {
  /** A turn's workflow, its result row and the follow-up that answers the request. */
  const workflowRun = () => [
    row('tool', '🔧 Running: workflow_run'), reply('The release checks are running.'),
    row('assistant', '[Workflow completion event]\nWorkflow `release-check` (wf_abc123) → **completed**', { kind: 'workflow_result' }),
    row('inject', 'The workflow finished; answer the request that started it.', { injectKind: 'workflow' }),
    reply('All three release checks passed.'),
  ]

  it('W1: in a turn the person typed, the reply to the workflow\'s result is drawn, not folded', () => {
    const messages = [typed('run the release checks'), ...workflowRun(), typed('next'), reply()]
    const { out, lines } = fold(messages)
    expect(lines).toHaveLength(0)
    expect(shown(out)).toEqual(messages)
  })

  it('W1: the same rows under a turn nobody typed fold, the result and its reply with them, as one turn', () => {
    const messages = [checkIn(), ...workflowRun(), typed('next'), reply()]
    const { out, lines } = fold(messages)
    expect(lines.map(l => l.count)).toEqual([1])
    expect(shown(out)).toEqual(messages.slice(-2))
  })
})

describe('rows nobody typed inside the person\'s turn, a turn that ended, and a cut turn', () => {
  const terminalNote = () => row('inject', 'a note from a terminal', { noteSession: 's-1' })

  it('F1: a note from a terminal, a hook\'s notice and an automatic recovery in the person\'s turn fold on their own; a replay of their request stays', () => {
    const ask = typed('please do it')
    const hookNotice = row('inject', 'a hook stopped the turn')
    const recovery = row('inject', 'resuming', { injectKind: 'recovery', turnActor: 'user' })
    const replay = row('inject', 'please do it', { injectKind: 'user_replay' })
    const messages = [ask, reply('on it'), terminalNote(), reply('noted'), hookNotice, recovery, replay, reply('done'), typed('next'), reply()]
    const { out, lines } = fold(messages)
    expect(shown(out)).toEqual([ask, messages[1], messages[3], replay, messages[7], messages[8], messages[9]])
    expect(lines.map(l => l.count)).toEqual([1, 2])
    expect(hasTurnNobodyTyped([ask, reply(), terminalNote(), reply()])).toBe(true)
  })

  it('F1: a turn whose reply says it ended is not drawn again by a running flag that comes before the next prompt: it folds, all but that reply', () => {
    const first = [typed('one'), reply()]
    const ended = [checkIn(), reply('looking'), row('assistant', 'nothing new', { turn_stats: { ms: 1 } })]
    const after = fold([...first, ...ended], { running: true })
    expect(after.lines.map(l => l.count)).toEqual([1])
    expect(shown(after.out)).toEqual([...first, ended[2]])
    // A recovery that resumes it makes it run again: drawn while it runs.
    const resumed = fold([...first, ...ended, row('inject', 'resuming', { injectKind: 'recovery' })], { running: true })
    expect(resumed.lines).toHaveLength(0)
  })

  it('S2: an opened line draws the steps of a cut turn as a block, the way the switch off draws them, and a cut block keeps its object', () => {
    const steps = [reply('looking'), row('tool', 'ran'), row('tool', 'ran again')]
    const ref = row('assistant', '[R1] lorem')
    const messages = [typed(), reply(), checkIn(), ...steps, ref, typed('next'), reply()]
    const folder = createOwnTurnsFolder()
    // The page's grouper keeps its rows' objects from one flush to the next.
    const group = createTurnGrouper()
    const closed = fold(messages, { folder, group })
    const member = closed.lines[0].members[0]
    const opened = fold(messages, { open: [member], folder, group })
    const blocks = opened.out.filter(item => item.kind === 'turn' && !item.ownFold)
    expect(blocks.some(b => b.kind === 'turn' && drawn([b]).includes(steps[1]))).toBe(true)
    const again = fold(messages, { open: [member], folder, group })
    expect(again.out.filter(item => item.kind === 'turn' && !item.ownFold)).toEqual(blocks)
    expect(again.out.find(item => item.kind === 'turn' && !item.ownFold && drawn([item]).includes(steps[1]))).toBe(blocks.find(b => drawn([b]).includes(steps[1])))
  })
})

describe('a turn nobody typed that the person\'s message cut, run again behind it', () => {
  it('F1: the run again (a recovery or a replay with an automation\'s actor) folds as one turn, its steps and reply with it; a labelled reply in it stays', () => {
    const ask = typed('stop, do this first')
    const rerun = row('inject', 'resuming', { injectKind: 'recovery', turnActor: 'crew' })
    const steps = [reply('looking again'), row('tool', 'ran'), row('error', 'the call failed')]
    const ref = row('assistant', '[R2] The sed do plan')
    const messages = [ask, reply('done first'), rerun, ...steps, ref, reply('after the plan'), typed('next'), reply()]
    const { out, lines } = fold(messages)
    expect(shown(out)).toEqual([ask, messages[1], ref, messages[8], messages[9]])
    expect(lines.map(l => l.count)).toEqual([1, 1])
    const replayed = [typed(), reply(), row('inject', 'check in', { injectKind: 'user_replay', turnActor: 'cron' }), reply('nothing new'), typed('next'), reply()]
    expect(shown(fold(replayed).out)).toEqual([replayed[0], replayed[1], replayed[4], replayed[5]])
    expect(hasTurnNobodyTyped([typed(), reply(), rerun, reply()])).toBe(true)
  })

  it('S1: the person typed into a running turn nobody typed (a steer), it stalled and was recovered: the recovery and the answer to their words stay drawn', () => {
    const steer = row('user', 'use the lorem one', { human: true, steer: true, steerState: 'consumed' })
    const messages = [checkIn(), reply(), steer, reply('partial'), row('error', 'the call failed'), row('inject', 'resuming', { injectKind: 'recovery', turnActor: 'autonudge' }), reply('answer'), typed(), reply()]
    const { out, lines } = fold(messages)
    expect(shown(out)).toEqual(messages.slice(2))
    expect(lines.map(l => l.count)).toEqual([1])
  })

  it('F1: the person cut a wake, then typed a second message into their own running turn: the cut wake\'s run again folds, their two messages and answers stay drawn', () => {
    const second = row('user', 'and this too', { human: true, steer: true, steerState: 'consumed' })
    const rerun = row('inject', 'resuming', { injectKind: 'recovery', turnActor: 'autonudge' })
    const mine = [typed('do this first'), reply('on it'), second, reply('done')]
    const messages = [checkIn(), reply('half'), ...mine, rerun, reply('looking again'), row('tool', 'ran'), reply('nothing new'), typed('next'), reply()]
    const { out, lines } = fold(messages)
    expect(shown(out)).toEqual([...mine, messages[10], messages[11]])
    expect(lines.map(l => l.count)).toEqual([1, 1])
  })

  it('S1: the person\'s own recovery and replay, and an actor this build does not know, stay in their answer', () => {
    const messages = [typed(), reply(), row('inject', 'resuming', { injectKind: 'recovery', turnActor: 'user' }), row('inject', 'again', { injectKind: 'user_replay', turnActor: 'gateway' }), reply('done')]
    const { out, lines } = fold(messages)
    expect(shown(out)).toEqual([messages[0], messages[1], messages[3], messages[4]])
    expect(lines.map(l => l.count)).toEqual([1])
  })
})

/**
 * The reply a turn nobody typed ended on (`endsItsTurn`: the runner's stamp,
 * or the store's live mark before the refresh brings it) stays drawn on its
 * own, as a reply with a label does: in a chat where nearly every turn is
 * opened by a report or a note, those replies are the answers.
 */
describe('the reply a turn nobody typed ended on', () => {
  const STATS = { elapsed_ms: 1200 }
  const ended = (content: string) => row('assistant', content, { turn_stats: STATS })
  const endedLive = (content: string) => row('assistant', content, { turnEnded: true })
  const agentSend = (content = 'from a crew mate') => row('user', content, { turnActor: 'crew' })
  const tool = () => row('tool', 'ran')

  it('E1: three consecutive turns nobody typed (a note, a check-in, another agent\'s send), each with a tool row and a plain reply that carries the end: each reply is drawn, each prompt and its tool row are in a fold line', () => {
    const first = [typed('one'), reply('r1')]
    const turns = [
      [note('a report'), tool(), ended('Read the report.\nNothing to do.')],
      [checkIn(), tool(), ended('Checked CI.\nAll green.')],
      [agentSend(), tool(), ended('Answered the crew mate.\nNo change.')],
    ]
    const last = [typed('two'), reply('r2')]
    const messages = [...first, ...turns.flat(), ...last]
    const { out, lines } = fold(messages)
    expect(shown(out)).toEqual([...first, ...turns.map(t => t[2]), ...last])
    expect(lines.map(l => l.count)).toEqual([1, 1, 1])
    const held = out.filter(item => lineOf(item)).map(line => drawn([line]))
    expect(held).toEqual(turns.map(t => [t[0], t[1]]))
  })

  it('E2: a short reply that carries the end is drawn', () => {
    const short = ended('Merged, installed.')
    const messages = [typed(), reply(), note('merge it'), tool(), short, typed('next'), reply()]
    const { out, lines } = fold(messages)
    expect(shown(out)).toContain(short)
    expect(lines.map(l => l.count)).toEqual([1])
  })

  it('E3: two consecutive turns that ended quiet (tool rows, no reply text) are one fold line whose count is 2', () => {
    // The second ends on a say-nothing reply: an end with no text is quiet.
    const quiet = [checkIn('a'), tool(), checkIn('b'), tool(), row('assistant', String.fromCharCode(0x200b), { turn_stats: STATS })]
    const messages = [typed(), reply(), ...quiet, typed('next'), reply()]
    const { out, lines } = fold(messages)
    expect(lines.map(l => l.count)).toEqual([2])
    expect(drawn(out.filter(item => lineOf(item)))).toEqual(quiet)
  })

  it('E4: a visible reply, then a row that carries the end and draws no text (a steering note only): the visible reply is drawn', () => {
    for (const end of [ended, endedLive]) {
      const answer = reply('Merged the fix.')
      const steerOnly = end('[STEERING steer-a1: read the second note]')
      const messages = [typed(), reply(), note('merge it'), tool(), answer, steerOnly, typed('next'), reply()]
      const { out } = fold(messages)
      expect(shown(out)).toContain(answer)
      expect(shown(out)).not.toContain(steerOnly)
    }
  })

  it('E5: a progress note with no end on it, before a tool row, folds; the reply the turn ended on does not', () => {
    const progress = reply('Checking the PR.')
    const answer = ended('The PR is green.')
    const messages = [typed(), reply(), note('look at the PR'), progress, tool(), answer, typed('next'), reply()]
    const { out } = fold(messages)
    expect(shown(out)).not.toContain(progress)
    expect(drawn(out.filter(item => lineOf(item)))).toContain(progress)
    expect(shown(out)).toContain(answer)
  })

  it('E6: live equals reloaded: the stamp and the live mark alone fold the same way once the next turn\'s prompt has arrived', () => {
    const build = (end: (content: string) => ChatMessage) => {
      const prompt = note('a report')
      const answer = end('Read it. Filed the follow-up.')
      const messages = [typed(), reply(), prompt, tool(), answer, checkIn('next')]
      const { out, lines } = fold(messages, { running: true, held: msgKey(prompt) })
      return { shown: shown(out).map(m => m.content), counts: lines.map(l => l.count), answer: shown(out).includes(answer) }
    }
    const reloaded = build(ended)
    const live = build(endedLive)
    expect(live).toEqual(reloaded)
    expect(reloaded.answer).toBe(true)
  })

  it('E7: the reading place: names nothing for the ended reply, and its turn for the prompt above it', () => {
    const prompt = note('a report')
    const answer = ended('Read it.')
    const all = [typed(), reply(), prompt, tool(), answer, typed('next'), reply()]
    const ids = (m: ChatMessage) => ({ key: `a-${msgKey(m)}`, alt: `l-${msgKey(m)}` })
    expect(foldMemberOf(all, ids(answer), msgKey)).toBeNull()
    expect(foldMemberOf(all, ids(prompt), msgKey)).toBe(msgKey(prompt))
  })

  it('E8: with no turn nobody typed, the folder hands back the array it was given', () => {
    const { items, out } = fold([typed('one'), ended('r1'), typed('two'), endedLive('r2')])
    expect(out).toBe(items)
  })
})

describe('a line that holds the rest of a turn', () => {
  it('opens with the line that holds the turn\'s prompt, so a card block opened on a reply inside an open line closes nothing below it', () => {
    const cited = row('assistant', 'the lorem fix [R4] is done')
    const messages = [typed(), reply(), checkIn(), reply('looking'), cited, row('tool', 'ran'), reply('nothing new'), typed('next'), reply()]
    const folder = createOwnTurnsFolder()
    const group = createTurnGrouper()
    const member = fold(messages, { folder, group }).lines[0].members[0]
    const kept = fold(messages, { open: [member], folder, group, keep: [{ ts: cited.ts as string }] })
    expect(kept.lines.every(l => l.open)).toBe(true)
    expect(shown(kept.out)).toEqual(messages)
    const closed = fold(messages, { folder, group, keep: [{ ts: cited.ts as string }] })
    expect(closed.lines.map(l => l.open)).toEqual([false, false])
  })
})
