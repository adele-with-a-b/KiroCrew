/**
 * The conductor mode Board's pure helpers: the goal line's "Done when", scope and
 * latest change, the story state rule, and the Workers tree's depth.
 */
import { describe, it, expect } from 'vitest'
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import type { CrewWorker } from '../../../types'
import type { WorkBoardItem } from '../../../api/crewBoard'
import { CONDUCTOR_WAIT_LOUD_MINUTES, boardMove, standingManager } from '../../../lib/boardMoves'
import { CREW_BOARD_EXPANDED_KEY, conductorWaitMinutes, crewAncestors, crewRowOpen, crewTree, doneWhen, goalDoneWhen, goalScope, goalSentence, latestChange, milestoneState, personAsks, readCrewBoardExpanded, visibleCrewRows, type CrewTreeNode } from './ConductorModeCrewPanel'

const item = (over: Partial<WorkBoardItem>): WorkBoardItem => ({
  schema: 1, item_id: 'it_1', title: 'Menu', acceptance: { kind: 'human_approval' }, state: 'open', verdict: null,
  decision: '', round: 1, fails: 0, status: null, summary: '', artifacts: {}, pr: null, last_report_at: null,
  created_at: '2026-10-30T00:00:00Z', closed_at: null, decided_at: null, orphaned: false, stale: false,
  acceptance_concrete: true, outstanding: false, terminal: false, alive: 'idle', events: [],
  // The conductor's current ask: without one a person-reason report stays the conductor's.
  ask: { what: 'Pick one', why: '', options: [], pick: '', pick_why: '', written_at: '2026-10-30T00:06:00Z' }, ...over,
})

const worker = (key: string, by: string): CrewWorker => ({
  key, title: key, agent: 'kirocrew-worker', status: 'idle', group: 'working', last_activity: '', ledger_item: '',
  created_by: by, dispatched_by: by,
})

/** The same cases the server's `conductor_wait_since_ms` test reads, so the browser's
 *  rule and the server's late count cannot drift apart. */
interface WaitCase {
  name: string
  status: WorkBoardItem['status']
  outstanding?: boolean
  decided_minutes_ago?: number
  events: { kind: 'report' | 'verdict' | 'decision' | 'steer'; minutes_ago: number }[]
  waits: boolean
}
const WAIT = JSON.parse(readFileSync(resolve(__dirname, '../../../../../test/fixtures/conductor_wait_cases.json'), 'utf8')) as {
  now: string; late_minutes: number; report_minutes_ago: number; cases: WaitCase[]
}

describe('Waits on its conductor, by the cases the server reads too', () => {
  const now = Date.parse(WAIT.now)
  const ago = (minutes: number) => new Date(now - minutes * 60_000).toISOString()
  it('turns a wait red at the shared rule', () => {
    expect(CONDUCTOR_WAIT_LOUD_MINUTES).toBe(WAIT.late_minutes)
  })
  it.each(WAIT.cases.map(c => [c.name, c] as const))('%s', (_name, c) => {
    const events = c.events.map((e, n) => ({ id: `e${n}`, ts: ago(e.minutes_ago), item_id: 'it_1', kind: e.kind, status: null, text: '' }))
    const read = item({
      status: c.status, outstanding: c.outstanding ?? false, last_report_at: ago(WAIT.report_minutes_ago),
      decided_at: c.decided_minutes_ago == null ? null : ago(c.decided_minutes_ago), events,
    })
    expect(conductorWaitMinutes(read, now)).toBe(c.waits ? WAIT.report_minutes_ago : null)
  })
})

describe('Waits on its conductor', () => {
  const now = Date.parse('2026-11-25T12:00:00Z')
  const at = '2026-11-25T11:10:00Z'
  it('times a done, blocked or question report nobody decided on, from the ledger', () => {
    expect(conductorWaitMinutes(item({ status: 'done', last_report_at: at }), now)).toBe(50)
    expect(conductorWaitMinutes(item({ status: 'blocked', last_report_at: at }), now)).toBe(50)
    expect(conductorWaitMinutes(item({ status: 'question', outstanding: true, last_report_at: at }), now)).toBe(50)
  })
  it('ends at a decision after the report, and never times progress, a closed item or the person\'s ask', () => {
    expect(conductorWaitMinutes(item({ status: 'done', last_report_at: at, decided_at: '2026-11-25T11:20:00Z' }), now)).toBeNull()
    expect(conductorWaitMinutes(item({ status: 'done', last_report_at: at, decided_at: '2026-11-25T11:00:00Z' }), now)).toBe(50)
    expect(conductorWaitMinutes(item({ status: 'progress', last_report_at: at }), now)).toBeNull()
    expect(conductorWaitMinutes(item({ status: 'done', last_report_at: at, state: 'accepted', terminal: true }), now)).toBeNull()
    expect(conductorWaitMinutes(item({ status: 'question', outstanding: true, awaits_person: true, last_report_at: at }), now)).toBeNull()
  })
  it('ends at a verdict after the report (pending or fail), and while the worker\'s turn runs again', () => {
    const report = { id: 'e1', ts: at, item_id: 'it_1', kind: 'report' as const, status: 'done' as const, text: '' }
    const verdict = { id: 'e2', ts: '2026-11-25T11:12:00Z', item_id: 'it_1', kind: 'verdict' as const, status: null, text: '' }
    expect(conductorWaitMinutes(item({ status: 'done', last_report_at: at, verdict: 'pending', events: [report, verdict] }), now)).toBeNull()
    // A verdict from before the newest report answers nothing.
    expect(conductorWaitMinutes(item({ status: 'done', last_report_at: at, verdict: 'fail', events: [{ ...verdict, ts: '2026-11-25T11:00:00Z' }, report] }), now)).toBe(50)
    // An event tail cut before the report still dates the verdict.
    expect(conductorWaitMinutes(item({ status: 'done', last_report_at: at, events: [verdict] }), now)).toBeNull()
    expect(conductorWaitMinutes(item({ status: 'blocked', last_report_at: at, alive: 'running' }), now)).toBeNull()
  })
})

describe('Goal line', () => {
  it('takes the first sentence of the goal and drops parentheticals', () => {
    expect(goalSentence('Plan a small tea shop launch (UI review demo). Then more.')).toBe('Plan a small tea shop launch.')
  })

  it('keeps a long goal whole: the Overview wraps it', () => {
    const long = 'Plan a small tea shop launch for next month with a drinks menu and an opening poem and a price list and a sign for the door.'
    expect(goalSentence(`${long} Then more.`)).toBe(long)
  })

  it('reads the goal\'s own Done when to its sentence end, not to a dot inside a number', () => {
    expect(goalDoneWhen('Speed up replies. Done when: a reply takes 0.63 s or less on Linux. Plan: profile.')).toEqual({ at: 18, what: 'a reply takes 0.63 s or less on Linux' })
    expect(goalDoneWhen('Speed up replies. Done when the bench is green Plan: profile')?.what).toBe('the bench is green')
    expect(goalDoneWhen('Speed up replies.')).toBeNull()
  })

  it('reads the goal\'s latest Changed entry and its date', () => {
    const goal = 'Ship it. Done when: merged. Plan: a; b. Changed: 2026-11-12 09:00 first plan; 2026-11-14 10:20Z the owner added three tasks; one merged.'
    expect(latestChange(goal)).toEqual({ text: '2026-11-14 10:20Z the owner added three tasks; one merged', stamp: '2026-11-14 10:20Z', at: Date.parse('2026-11-14T10:20:00Z') })
    // Seconds and an offset keep the instant: a UTC stamp never reads as local time.
    expect(latestChange('Ship it. Changed: 2026-11-14T10:20:30Z review completed.')?.at).toBe(Date.parse('2026-11-14T10:20:30Z'))
    expect(latestChange('Ship it. Changed: 2026-11-14 18:20+08:00 review completed.')).toMatchObject({ stamp: '2026-11-14 18:20+08:00', at: Date.parse('2026-11-14T10:20:00Z') })
    expect(latestChange('Ship it. Changed: 2026-11-14T10:20:00.000Z review completed.')).toMatchObject({ stamp: '2026-11-14T10:20:00.000Z', at: Date.parse('2026-11-14T10:20:00Z') })
    expect(latestChange('Ship it. Changed: 2026-11-14 18:20:00.5+0800 review completed.')?.at).toBe(Date.parse('2026-11-14T10:20:00.500Z'))
    // A zone it cannot read gives no age rather than a wrong one.
    expect(latestChange('Ship it. Changed: 2026-11-14 10:20PST review completed.')).toMatchObject({ stamp: '', at: null })
    expect(latestChange('Ship it. Changed: 2026-11-14T10:20:30,5Z review completed.')).toMatchObject({ stamp: '', at: null })
    // A bare time carries no date, so no age is drawn from it.
    expect(latestChange('Ship it. Changed: 10:20 re-planned.')).toEqual({ text: '10:20 re-planned', stamp: '', at: null })
    expect(latestChange('Ship it. Changed: re-planned after the review.')?.text).toBe('re-planned after the review')
    // No Changed entry yet: nothing to show.
    expect(latestChange('Ship it. Done when: merged.')).toBeNull()
    expect(latestChange('Ship it. Changed: ')).toBeNull()
  })

  it('reads a stated scope and nothing else', () => {
    expect(goalScope('Fix the login. Scope: backend only, no test deletions.')).toBe('backend only, no test deletions')
    expect(goalScope('Fix the login.')).toBe('')
  })

  it('merges one checkable acceptance kind into one sentence', () => {
    expect(doneWhen([item({ acceptance: { kind: 'pr_merged' } }), item({ acceptance: { kind: 'pr_merged' } })])).toBe('Done when all 2 PRs are merged.')
    expect(doneWhen([item({ acceptance: { kind: 'file' } }), item({})])).toBe('Done when 1 file check passes and you approve the rest.')
  })

  it('falls back to the approval sentence when nothing can be merged', () => {
    expect(doneWhen([item({})])).toBe('Done when you approve the result.')
    expect(doneWhen([item({ acceptance: { kind: 'file' } }), item({ acceptance: { kind: 'pr_checks' } })])).toBe('Done when you approve the result.')
    expect(doneWhen([])).toBe('Done when you approve the result.')
  })
})

describe('Done when, the rest', () => {
  it('drops "you approve the rest" once the other items are finished', () => {
    expect(doneWhen([item({ acceptance: { kind: 'file' } }), item({ state: 'accepted' })])).toBe('Done when 1 file check passes.')
  })
})

describe('Done when, file kinds', () => {
  it('names a file check without saying written, so an absent-file bar is not inverted', () => {
    const line = doneWhen([item({ acceptance: { kind: 'file', path: 'obsolete.txt', exists: false } as never })])
    expect(line).toBe('Done when 1 file check passes.')
  })
})

describe('milestoneState', () => {
  const R = { last_report_at: '2026-10-30T01:00:00Z' }
  const ANSWERED = { decided_at: '2026-10-30T01:05:00Z', last_report_at: '2026-10-30T01:00:00Z' }

  it('needs you: a pending approval, even above an earlier done report', () => {
    expect(milestoneState(item({ status: 'done' }), true)).toBe('needs_you')
    expect(milestoneState(item({ status: 'blocked', reason: 'needs_human', alive: 'running', awaits_person: false }), true)).toBe('needs_you')
  })

  it('needs you: a blocked or question report whose reason names a person', () => {
    expect(milestoneState(item({ status: 'blocked', reason: 'needs_human', ...R }), false)).toBe('needs_you')
    expect(milestoneState(item({ status: 'question', reason: 'approval', outstanding: true, ...R }), false)).toBe('needs_you')
    // Once the conductor answered, it is no longer on the person.
    expect(milestoneState(item({ status: 'blocked', reason: 'needs_human', ...ANSWERED }), false)).toBe('waiting')
  })

  it('compares stamps as instants, so an older decision in another offset does not answer a newer report', () => {
    // 06:00-07:00 is 13:00Z, an hour AFTER the 12:00Z decision; as strings it sorts before.
    expect(milestoneState(item({ status: 'blocked', reason: 'needs_human', decided_at: '2026-11-02T12:00:00+00:00', last_report_at: '2026-11-02T06:00:00-07:00' }), false)).toBe('needs_you')
    expect(milestoneState(item({ status: 'blocked', reason: 'needs_human', decided_at: '2026-11-02T14:00:00+00:00', last_report_at: '2026-11-02T06:00:00-07:00' }), false)).toBe('waiting')
    // A decision stamp that does not parse answers nothing.
    expect(milestoneState(item({ status: 'blocked', reason: 'needs_human', decided_at: 'not a date', last_report_at: '2026-11-02T06:00:00Z' }), false)).toBe('needs_you')
  })

  it('needs you ends once the person answered through the composer (a steer)', () => {
    const report = { id: 'e1', ts: '2026-10-30T01:00:00Z', item_id: 'it_1', kind: 'report' as const, status: 'blocked' as const, text: '' }
    const steer = { id: 'e2', ts: '2026-10-30T01:02:00Z', item_id: 'it_1', kind: 'steer' as const, status: null, text: '' }
    // A question: the board's `outstanding` already counts the steer.
    expect(milestoneState(item({ status: 'question', reason: 'needs_human', outstanding: false, ...R }), false)).toBe('waiting')
    expect(milestoneState(item({ status: 'question', reason: 'needs_human', outstanding: false, alive: 'running', ...R }), false)).toBe('running')
    // A blocked report: a steer after the newest report answers it.
    expect(milestoneState(item({ status: 'blocked', reason: 'needs_human', events: [report, steer], ...R }), false)).toBe('waiting')
    expect(milestoneState(item({ status: 'blocked', reason: 'needs_human', events: [steer, { ...report, ts: '2026-10-30T01:03:00Z' }], ...R }), false)).toBe('needs_you')
  })

  it('waiting: a question or blocked report the conductor still owns is not needs you', () => {
    expect(milestoneState(item({ status: 'question', outstanding: true, ...R }), false)).toBe('waiting')
    expect(milestoneState(item({ status: 'blocked', ...R }), false)).toBe('waiting')
  })

  it('waiting: an idle session after progress or an answered report', () => {
    expect(milestoneState(item({ status: 'progress', ...R }), false)).toBe('waiting')
  })

  it('running: background work on a current board keeps a stale-looking worker moving', () => {
    // The board's `alive` counts sub-agents, workflows and the turn alike.
    expect(milestoneState(item({ status: 'progress', alive: 'running', awaits_person: false, ...R }), false)).toBe('running')
  })

  it("needs you: a current board's awaits_person decides the report, whatever alive says", () => {
    const asks = { status: 'blocked' as const, reason: 'needs_human', ...R }
    // Background work: `alive` running, but no model turn, so the board still asks the person.
    expect(milestoneState(item({ ...asks, alive: 'running', awaits_person: true }), false)).toBe('needs_you')
    expect(milestoneState(item({ ...asks, status: 'question', outstanding: true, alive: 'running', awaits_person: true }), false)).toBe('needs_you')
    // A real model turn: the board read it and stopped asking.
    expect(milestoneState(item({ ...asks, alive: 'running', awaits_person: false }), false)).toBe('running')
    // Answered on the board: the conductor owns it again.
    expect(milestoneState(item({ ...asks, ...ANSWERED, awaits_person: false }), false)).toBe('waiting')
    // A tool approval of the item's member outranks the board.
    expect(milestoneState(item({ ...asks, alive: 'running', awaits_person: false }), true)).toBe('needs_you')
  })

  it('needs you: an older board without awaits_person falls back to alive as the turn', () => {
    const asks = { status: 'blocked' as const, reason: 'needs_human', ...R }
    expect(milestoneState(item(asks), false)).toBe('needs_you')
    expect(milestoneState(item({ ...asks, alive: 'running' }), false)).toBe('running')
  })

  it('running: an idle worker whose own loop will wake it (waiting on CI)', () => {
    expect(milestoneState(item({ status: 'progress', looping: true, ...R }), false)).toBe('running')
    // A report the conductor still owes an answer, or one on the person, keeps its state.
    expect(milestoneState(item({ status: 'blocked', looping: true, ...R }), false)).toBe('waiting')
    expect(milestoneState(item({ status: 'blocked', reason: 'needs_human', looping: true, ...R }), false)).toBe('needs_you')
    expect(milestoneState(item({ status: 'progress', looping: true }), true)).toBe('needs_you')
  })

  it('quiet: the board stale flag on a chat that is still there, not stuck', () => {
    expect(milestoneState(item({ status: 'progress', stale: true, ...R }), false)).toBe('quiet')
    expect(milestoneState(item({ status: 'progress', stale: true, alive: 'closed' }), false)).toBe('stuck')
    // No report yet, even past the window and with no worker bound (the board
    // reads that as closed): Not started, never stuck.
    expect(milestoneState(item({ status: null, stale: true }), false)).toBe('next')
    expect(milestoneState(item({ status: null, stale: true, alive: 'closed' }), false)).toBe('next')
    expect(milestoneState(item({ status: 'blocked', ...ANSWERED }), false)).toBe('waiting')
    expect(milestoneState(item({ status: 'question', outstanding: false, ...ANSWERED }), false)).toBe('waiting')
  })

  it('standing by: a standing manager idle between jobs is never quiet or stuck', () => {
    const seat = (title: string, over: Partial<WorkBoardItem>) => {
      const it0 = item(over)
      const state = milestoneState(it0, false, standingManager(it0, [{ ...worker('w-1', 'root'), title, ledger_item: it0.item_id }]))
      return { state, move: boardMove(it0, state, conductorWaitMinutes(it0, Date.parse('2026-10-30T03:00:00Z'))) }
    }
    // Idle and open, gone past the stale window: its normal rest, filed under Working.
    expect(seat('Manager: Lantern builds', { status: 'progress', stale: true, ...R })).toEqual({ state: 'standing_by', move: 'working' })
    expect(seat('Manager: Lantern builds', { status: 'progress', ...R })).toEqual({ state: 'standing_by', move: 'working' })
    expect(seat('Manager: Lantern builds', { status: 'done', stale: true, ...ANSWERED })).toEqual({ state: 'standing_by', move: 'working' })
    expect(seat('Manager: Lantern builds', { status: null, stale: true })).toEqual({ state: 'standing_by', move: 'working' })
    // An ordinary worker with nothing to wake it still reads Quiet, and Stuck in Moves.
    expect(seat('Fix the lantern', { status: 'progress', stale: true, ...R })).toEqual({ state: 'quiet', move: 'stuck' })
    expect(seat('Lantern Manager: notes', { status: 'progress', stale: true, ...R })).toEqual({ state: 'quiet', move: 'stuck' })
    // Its chat closed is a real fault; its turn running reads as any running task.
    expect(seat('Manager: Lantern builds', { status: 'progress', stale: true, alive: 'closed', ...R })).toEqual({ state: 'stuck', move: 'stuck' })
    expect(seat('Manager: Lantern builds', { status: 'progress', alive: 'running', ...R }).state).toBe('running')
    // A report its Conductor still owes keeps the Conductor's move.
    expect(seat('Manager: Lantern builds', { status: 'question', outstanding: true, ...R })).toEqual({ state: 'waiting', move: 'conductor' })
    expect(seat('Manager: Lantern builds', { status: 'done', ...R })).toEqual({ state: 'done', move: 'conductor' })
    // Not bound to this item: the mark of another task's chat does not count.
    expect(standingManager(item({}), [{ ...worker('w-2', 'root'), title: 'Manager: other', ledger_item: 'it_2' }])).toBe(false)
  })

  it('stage done: a done report its Conductor decided on, kept open, its chat closed, waits for its next seat', () => {
    const now = Date.parse('2026-10-30T03:00:00Z')
    const read = (over: Partial<WorkBoardItem>, manager = false) => {
      const it0 = item(over)
      const state = milestoneState(it0, false, manager)
      return { state, move: boardMove(it0, state, conductorWaitMinutes(it0, now)) }
    }
    // Decided after the report, the stage's chat closed by design: the Conductor's
    // move (it seats the next stage), never Stuck, stale or not.
    expect(read({ status: 'done', alive: 'closed', ...ANSWERED })).toEqual({ state: 'stage_done', move: 'conductor' })
    expect(read({ status: 'done', alive: 'closed', stale: true, ...ANSWERED })).toEqual({ state: 'stage_done', move: 'conductor' })
    // It never turns late: nothing is timed as owed.
    expect(conductorWaitMinutes(item({ status: 'done', alive: 'closed', ...ANSWERED }), now)).toBeNull()
    // A decision on the event tail after the report decides it as `decided_at` does.
    const report = { id: 'e1', ts: R.last_report_at, item_id: 'it_1', kind: 'report' as const, status: 'done' as const, text: '' }
    const decision = { id: 'e2', ts: '2026-10-30T01:04:00Z', item_id: 'it_1', kind: 'decision' as const, status: null, text: '' }
    expect(read({ status: 'done', alive: 'closed', events: [report, decision], ...R }).state).toBe('stage_done')
    // Not decided yet, or decided only before the report: still the Conductor's move to judge, timed.
    expect(read({ status: 'done', alive: 'closed', ...R })).toEqual({ state: 'done', move: 'conductor' })
    expect(read({ status: 'done', alive: 'closed', decided_at: '2026-10-30T00:55:00Z', ...R })).toEqual({ state: 'done', move: 'conductor' })
    expect(conductorWaitMinutes(item({ status: 'done', alive: 'closed', ...R }), now)).toBe(120)
    // Closed with no done report (progress, or nothing yet): unchanged.
    expect(read({ status: 'progress', alive: 'closed', ...ANSWERED })).toEqual({ state: 'stuck', move: 'stuck' })
    expect(read({ status: 'progress', alive: 'closed', stale: true, ...R })).toEqual({ state: 'stuck', move: 'stuck' })
    expect(read({ status: null, alive: 'closed' }).state).toBe('next')
    // Blocked and question keep theirs, answered or not.
    expect(read({ status: 'blocked', alive: 'closed', ...ANSWERED })).toEqual({ state: 'stuck', move: 'stuck' })
    expect(read({ status: 'question', alive: 'closed', outstanding: true, ...R })).toEqual({ state: 'stuck', move: 'stuck' })
    expect(read({ status: 'blocked', ...R })).toEqual({ state: 'waiting', move: 'conductor' })
    // An orphaned board has no Conductor to seat the next stage: stuck.
    expect(read({ status: 'done', alive: 'closed', orphaned: true, ...ANSWERED })).toEqual({ state: 'stuck', move: 'stuck' })
    // Its chat still open or running: as before.
    expect(read({ status: 'done', ...ANSWERED })).toEqual({ state: 'done', move: 'working' })
    expect(read({ status: 'done', alive: 'running', ...ANSWERED }).state).toBe('running')
    // A standing manager keeps its own reading while its chat is open.
    expect(read({ status: 'done', stale: true, ...ANSWERED }, true)).toEqual({ state: 'standing_by', move: 'working' })
  })

  describe('stage done only when nothing after the done report gave its chat new work', () => {
    const now = Date.parse('2026-10-30T03:00:00Z')
    const STUCK = { state: 'stuck', move: 'stuck' }
    const MANAGERS = [{ ...worker('w-1', 'root'), title: 'Manager: kettle', ledger_item: 'it_1' }]
    const read = (over: Partial<WorkBoardItem>, workers: CrewWorker[] = []) => {
      const it0 = item(over)
      const state = milestoneState(it0, false, standingManager(it0, workers))
      return { state, move: boardMove(it0, state, conductorWaitMinutes(it0, now)) }
    }
    const ev = (id: string, kind: 'report' | 'decision' | 'steer', ts: string) =>
      ({ id, ts, item_id: 'it_1', kind, status: kind === 'report' ? 'done' as const : null, text: '' })
    const report = ev('e1', 'report', R.last_report_at)
    const decision = ev('e2', 'decision', '2026-10-30T01:04:00Z')
    const steer = ev('e3', 'steer', '2026-10-30T01:02:00Z')

    it('a standing manager whose chat closed on a decided done is stuck: nobody wakes it', () => {
      expect(read({ status: 'done', alive: 'closed', ...ANSWERED }, MANAGERS)).toEqual(STUCK)
      expect(read({ status: 'done', alive: 'closed', stale: true, events: [report, decision], ...R }, MANAGERS)).toEqual(STUCK)
    })

    it('a steer after the done report, then its chat closed, is stuck: the work typed to it is unseen', () => {
      expect(read({ status: 'done', alive: 'closed', events: [report, steer], ...R })).toEqual(STUCK)
      // A Conductor's decide too, before or after the steer, does not take the steer back.
      expect(read({ status: 'done', alive: 'closed', events: [report, steer], ...ANSWERED })).toEqual(STUCK)
      expect(read({ status: 'done', alive: 'closed', events: [report, decision, { ...steer, ts: '2026-10-30T01:06:00Z' }], ...R })).toEqual(STUCK)
      // The report off the tail: a steer not provably older than the report counts.
      expect(read({ status: 'done', alive: 'closed', events: [steer], ...ANSWERED })).toEqual(STUCK)
      expect(read({ status: 'done', alive: 'closed', events: [{ ...steer, ts: 'not a time' }], ...ANSWERED })).toEqual(STUCK)
    })

    it('the plain case still reads stage done: decided after, no steer, no manager, chat closed', () => {
      expect(read({ status: 'done', alive: 'closed', ...ANSWERED })).toEqual({ state: 'stage_done', move: 'conductor' })
      expect(read({ status: 'done', alive: 'closed', events: [report, decision], ...R })).toEqual({ state: 'stage_done', move: 'conductor' })
      // A steer the newest report already answered is no new work.
      expect(read({ status: 'done', alive: 'closed', events: [steer, report, decision], ...R })).toEqual({ state: 'stage_done', move: 'conductor' })
      expect(read({ status: 'done', alive: 'closed', events: [{ ...steer, ts: '2026-10-30T00:50:00Z' }], ...ANSWERED })).toEqual({ state: 'stage_done', move: 'conductor' })
    })

    it('an open idle manager on a decided done still stands by', () => {
      expect(read({ status: 'done', alive: 'idle', ...ANSWERED }, MANAGERS)).toEqual({ state: 'standing_by', move: 'working' })
      expect(read({ status: 'done', alive: 'idle', stale: true, events: [report, decision], ...R }, MANAGERS)).toEqual({ state: 'standing_by', move: 'working' })
    })
  })

  it('stuck: a closed session on an open report, or an orphaned board', () => {
    expect(milestoneState(item({ status: 'progress', alive: 'closed' }), false)).toBe('stuck')
    expect(milestoneState(item({ status: 'blocked', alive: 'closed', ...R }), false)).toBe('stuck')
    expect(milestoneState(item({ status: 'progress', orphaned: true, ...R }), false)).toBe('stuck')
    // An orphaned board (conductor tab closed) flags every open item: a done
    // report or an unstarted item is not stuck.
    expect(milestoneState(item({ status: 'done', orphaned: true, ...R }), false)).toBe('done')
    expect(milestoneState(item({ status: null, orphaned: true }), false)).toBe('next')
    expect(milestoneState(item({ status: 'done', stale: true, ...R }), false)).toBe('done')
  })

  it('running: a live turn, even after a done report or an answered one', () => {
    expect(milestoneState(item({ status: 'done', alive: 'running' }), false)).toBe('running')
    expect(milestoneState(item({ status: 'progress', alive: 'running' }), false)).toBe('running')
    expect(milestoneState(item({ status: 'blocked', alive: 'running', ...ANSWERED }), false)).toBe('running')
  })

  it('done and next: as before', () => {
    expect(milestoneState(item({ state: 'accepted' }), false)).toBe('done')
    expect(milestoneState(item({ status: 'done' }), false)).toBe('done')
    expect(milestoneState(item({ status: null }), false)).toBe('next')
    expect(milestoneState(item({ status: null, alive: 'closed' }), false)).toBe('next')
  })

  it('an accepted milestone whose session works again reads as running until it stops', () => {
    // A comment on a doc the milestone made wakes its session after the accept.
    const accepted = { state: 'accepted' as const, terminal: true, status: 'done' as const }
    expect(milestoneState(item({ ...accepted, alive: 'running' }), false)).toBe('running')
    expect(milestoneState(item({ ...accepted, alive: 'idle' }), true)).toBe('needs_you')
    expect(milestoneState(item({ ...accepted, alive: 'idle' }), false)).toBe('done')
    expect(milestoneState(item({ ...accepted, alive: 'closed' }), false)).toBe('done')
  })

  it('a rejected or abandoned item is not done, whatever its last report said', () => {
    expect(milestoneState(item({ status: 'question', outstanding: false, terminal: true, state: 'abandoned' }), false)).toBe('not_done')
    expect(milestoneState(item({ status: 'done', terminal: true, state: 'rejected' }), true)).toBe('not_done')
  })

  it('discussing: an open item whose worker hosts a discussion and is still there', () => {
    const talk = { status: 'progress' as const, discussion: { phase: 'talking' as const, round: 1 }, ...R }
    expect(milestoneState(item({ ...talk, alive: 'running' }), false)).toBe('discussing')
    expect(milestoneState(item({ ...talk, alive: 'idle' }), false)).toBe('discussing')
    // The person comes first.
    expect(milestoneState(item(talk), true)).toBe('needs_you')
  })

  it('discussing ends when the item closes, and a stalled host falls back to its plain state', () => {
    const talk = { status: 'progress' as const, discussion: { phase: 'talking' as const, round: 3 }, ...R }
    expect(milestoneState(item({ ...talk, state: 'accepted', terminal: true, alive: 'closed' }), false)).toBe('done')
    expect(milestoneState(item({ ...talk, state: 'abandoned', terminal: true }), false)).toBe('not_done')
    expect(milestoneState(item({ ...talk, stale: true }), false)).toBe('quiet')
    expect(milestoneState(item({ ...talk, alive: 'closed' }), false)).toBe('stuck')
    expect(milestoneState(item({ ...talk, orphaned: true }), false)).toBe('stuck')
    // No phase is no discussion.
    expect(milestoneState(item({ ...talk, discussion: { phase: '' } as never }), false)).toBe('waiting')
  })
})

describe('personAsks', () => {
  const ask = item({ status: 'blocked', reason: 'needs_human', awaits_person: true })

  it("is the board's awaits_person alone, whatever the worker's alive", () => {
    const other = item({ ...ask, item_id: 'it_other', awaits_person: false, alive: 'running' })
    expect(personAsks([{ ...ask, alive: 'running' }, other])).toEqual([{ ...ask, alive: 'running' }])
    // An older board carries no awaits_person: no card, the milestone still says Needs you.
    expect(personAsks([item({ ...ask, awaits_person: undefined })])).toEqual([])
  })

  it('keeps report asks out of the actual tool approval card stack', () => {
    expect(personAsks([ask], new Set([ask.item_id]))).toEqual([])
  })
})

describe('crewTree', () => {
  const root = 'root'
  const g = (w: CrewWorker, group: CrewWorker['group']): CrewWorker => ({ ...w, group })
  const flat = (nodes: CrewTreeNode[]) => visibleCrewRows(nodes, () => true).map(n => `${n.w.key}@${n.depth}`)

  it('indents a member under its lead only when the lead is in the same list', () => {
    expect(flat(crewTree([worker('lead', root), worker('child', 'lead')], root))).toEqual(['lead@0', 'child@1'])
    expect(flat(crewTree([worker('child', 'lead')], root))).toEqual(['child@0'])
  })

  it('keeps ONE tree: a finished lead keeps its unfinished crew under it, and the reverse', () => {
    const nodes = crewTree([g(worker('lead', root), 'done'), worker('kid', 'lead'), worker('sub', root), g(worker('old', 'sub'), 'done')], root)
    expect(flat(nodes)).toEqual(['lead@0', 'kid@1', 'sub@0', 'old@1'])
    expect(nodes.map(n => n.allDone)).toEqual([false, false])
    expect(crewTree([g(worker('a', root), 'done'), g(worker('b', 'a'), 'done')], root)[0]).toMatchObject({ allDone: true, size: 2 })
  })

  it('counts each subtree: children, waiting on an approval, running', () => {
    const [lead] = crewTree([
      worker('lead', root), worker('sub', 'lead'), g(worker('ask', 'sub'), 'approval'), worker('run', 'sub'), g(worker('wait', 'lead'), 'waiting'),
    ], root)
    expect(lead.kids.map(k => k.w.key)).toEqual(['sub', 'wait'])
    expect(lead).toMatchObject({ needsYou: 1, running: 2, size: 5 })
    expect(lead.kids[0]).toMatchObject({ needsYou: 1, running: 1, size: 3 })
  })

  it('is cycle safe', () => {
    expect(flat(crewTree([worker('a', 'b'), worker('b', 'a')], root))).toEqual(['a@0', 'b@1'])
  })

  it('hides the crew of a folded row, and opens top-level rows by default', () => {
    const nodes = crewTree([worker('lead', root), worker('sub', 'lead'), worker('deep', 'sub')], root)
    expect(visibleCrewRows(nodes, n => crewRowOpen({}, n)).map(n => n.w.key)).toEqual(['lead', 'sub'])
    expect(visibleCrewRows(nodes, n => crewRowOpen({ sub: true }, n)).map(n => n.w.key)).toEqual(['lead', 'sub', 'deep'])
    expect(visibleCrewRows(nodes, n => crewRowOpen({ lead: false, sub: true }, n)).map(n => n.w.key)).toEqual(['lead'])
    // A lead on the way to the member on screen defaults to open; a stored choice still wins.
    expect(crewRowOpen({}, nodes[0].kids[0], true)).toBe(true)
    expect(crewRowOpen({ sub: false }, nodes[0].kids[0], true)).toBe(false)
  })

  it('names the leads above a member', () => {
    const nodes = crewTree([worker('lead', root), worker('sub', 'lead'), worker('deep', 'sub'), worker('other', root)], root)
    expect([...crewAncestors(nodes, 'deep')]).toEqual(['lead', 'sub'])
    expect([...crewAncestors(nodes, 'nobody')]).toEqual([])
    expect([...crewAncestors(nodes, null)]).toEqual([])
  })
})

describe('readCrewBoardExpanded', () => {
  it('reads its own key and drops what it cannot use', () => {
    localStorage.setItem(CREW_BOARD_EXPANDED_KEY, JSON.stringify({ a: true, b: false, c: 'yes', '': true }))
    expect(readCrewBoardExpanded()).toEqual({ a: true, b: false })
    localStorage.setItem(CREW_BOARD_EXPANDED_KEY, '[1]')
    expect(readCrewBoardExpanded()).toEqual({})
    localStorage.setItem(CREW_BOARD_EXPANDED_KEY, '{oops')
    expect(readCrewBoardExpanded()).toEqual({})
    localStorage.removeItem(CREW_BOARD_EXPANDED_KEY)
    expect(readCrewBoardExpanded()).toEqual({})
    expect(CREW_BOARD_EXPANDED_KEY).not.toBe('mc-sidebar-conductor-expanded')
  })
})
