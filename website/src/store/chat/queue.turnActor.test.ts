/**
 * A drained queue entry keeps its sender stamp on the row the pop rebuilds.
 *
 * No `chat_message` echo follows a drained user row, so the rebuilt row is the
 * live row. The stored row carries `meta.turnActor`; without it on the rebuilt
 * one, a turn an automation queued would read as the person's until a reload.
 */
import { describe, expect, it } from 'vitest'
import reducer, { appendQueuedMessage, removeQueuedMessage } from '../chatSlice'
import { isPersonRow } from '../../pages/chat/turnOwner'

const slot = 'actor-slot'
const ts = '2026-11-24T19:00:00Z'
const cold = () => reducer(undefined, { type: '@@INIT' })
const rows = (state: ReturnType<typeof cold>) => state.slotMessages[slot] ?? []

function drained(meta: Record<string, unknown>) {
  let state = reducer(cold(), appendQueuedMessage({ slot, content: 'the nightly report is ready', ts, queue_id: 'q1', meta: { sendId: 's1' } }))
  state = reducer(state, removeQueuedMessage({ slot, content: 'the nightly report is ready', queue_id: 'q1', meta: { sendId: 's1', ...meta } }))
  const [row] = rows(state)
  return row
}

describe('queue_pop sender stamp', () => {
  it.each(['cron', 'crew'])('a %s entry rebuilds a row that reads as nobody\'s typing', (actor) => {
    const row = drained({ turnActor: actor })
    expect(row.role).toBe('user')
    expect(row.meta?.turnActor).toBe(actor)
    expect(isPersonRow(row)).toBe(false)
  })

  it('an app entry rebuilds a row that carries the stamp and still reads as the person\'s', () => {
    const row = drained({ turnActor: 'app' })
    expect(row.meta?.turnActor).toBe('app')
    expect(isPersonRow(row)).toBe(true)
  })

  it('an entry with no stamp, or a stamp that is not a short word, rebuilds a row with none', () => {
    expect('turnActor' in (drained({}).meta ?? {})).toBe(false)
    expect('turnActor' in (drained({ turnActor: { forged: true } }).meta ?? {})).toBe(false)
    expect('turnActor' in (drained({ turnActor: 'x'.repeat(33) }).meta ?? {})).toBe(false)
  })

  it('the page\'s own queued row cannot name a sender', () => {
    let state = reducer(cold(), appendQueuedMessage({ slot, content: 'hello', ts, queue_id: 'q2', meta: { sendId: 's2', turnActor: 'cron' } }))
    state = reducer(state, removeQueuedMessage({ slot, content: 'hello', queue_id: 'q2', meta: { sendId: 's2' } }))
    expect('turnActor' in (rows(state)[0].meta ?? {})).toBe(false)
  })
})
