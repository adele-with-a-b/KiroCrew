import { describe, it, expect } from 'vitest'
import reducer, { appendQueuedMessage, sseChatMessage, settleStopNotRunning } from './chatSlice'
import '../test/mockApiClient'

/**
 * A watched turn ends live, before the slot refresh brings the server's copy
 * with its `turn_stats`. The row the turn ended on is marked then
 * (`meta.turnEnded`), on every live end path, so a reply written wholly inside
 * a thinking block is drawn and spoken as its answer at once. A step row (the
 * text flushed before a tool call) is never the one marked.
 */

const SLOT = 'chat-live-end'
const OTHER = 'chat-other'
const WHOLE = '<thinking>\nThe whole answer.\n</thinking>'
const init = () => ({ ...reducer(undefined, { type: '@@INIT' }), activeSlot: SLOT })

const apply = (frames: Array<Parameters<typeof sseChatMessage>[0]>, start = init()) => {
  let state = start
  for (const f of frames) state = reducer(state, sseChatMessage(f))
  return state
}

describe('the row a live turn ends on', () => {
  it('is marked as the turn\'s end when chat_done arrives', () => {
    const state = apply([
      { slot: SLOT, role: 'chunk', content: '<thinking>\nThe whole', seq: 1 },
      { slot: SLOT, role: 'chunk', content: ' answer.\n</thinking>', seq: 2 },
      { slot: SLOT, role: '_done', content: '' },
    ])
    const last = state.messages.at(-1)
    expect(last).toMatchObject({ role: 'assistant', content: WHOLE })
    expect(last?.meta?.turnEnded).toBe(true)
  })

  it('leaves a step row unmarked when the turn ends right after a tool call', () => {
    const state = apply([
      { slot: SLOT, role: 'chunk', content: '<thinking>\nI will read it.\n</thinking>', seq: 1 },
      { slot: SLOT, role: '_segment', content: '' },
      { slot: SLOT, role: 'tool', content: 'Read notes.md', meta: { tool_call_id: 'tc-1' } },
      { slot: SLOT, role: '_done', content: '' },
    ])
    const step = state.messages.find(m => m.role === 'assistant')
    expect(step?.content).toContain('I will read it.')
    expect(step?.meta?.turnEnded).toBeUndefined()
  })

  it('marks only the final row of a turn with a tool call between', () => {
    const state = apply([
      { slot: SLOT, role: 'chunk', content: '<thinking>\nplan\n</thinking>', seq: 1 },
      { slot: SLOT, role: '_segment', content: '' },
      { slot: SLOT, role: 'tool', content: 'Read notes.md', meta: { tool_call_id: 'tc-1' } },
      { slot: SLOT, role: 'chunk', content: WHOLE, seq: 2 },
      { slot: SLOT, role: '_done', content: '' },
    ])
    const replies = state.messages.filter(m => m.role === 'assistant')
    expect(replies.map(m => m.meta?.turnEnded === true)).toEqual([false, true])
  })

  it('is marked the same way in a background slot, and by a "not running" Stop answer', () => {
    const background = apply([
      { slot: OTHER, role: 'chunk', content: WHOLE, seq: 1 },
      { slot: OTHER, role: '_done', content: '' },
    ])
    expect(background.slotMessages[OTHER]?.at(-1)?.meta?.turnEnded).toBe(true)
    const stopped = reducer(apply([{ slot: SLOT, role: 'chunk', content: WHOLE, seq: 1 }]), settleStopNotRunning({ slot: SLOT }))
    expect(stopped.messages.at(-1)?.meta?.turnEnded).toBe(true)
  })
})

/**
 * A row that is not a reply of the turn can sit below its last reply when the
 * turn ends. The server still stamps that reply (`turn_stats`), so it is the
 * one marked live too; the row below it is left as it is.
 */
describe('the last reply of a live turn, with a later row below it', () => {
  const replyOf = (state: ReturnType<typeof init>) => state.messages.find(m => m.role === 'assistant')
  const streamed = () => apply([{ slot: SLOT, role: 'chunk', content: WHOLE, seq: 1 }])

  it('is marked when a message the person queued during the turn sits below it', () => {
    const queued = reducer(streamed(), appendQueuedMessage({ slot: SLOT, content: 'Next question.', ts: 't-q', queue_id: 'q-1' }))
    const state = apply([{ slot: SLOT, role: '_done', content: '' }], queued)
    expect(state.messages.at(-1)?.role).toBe('queued')
    expect(replyOf(state)?.meta?.turnEnded).toBe(true)
  })

  it('is marked when the stop card sits below it', () => {
    const state = apply([
      { slot: SLOT, role: 'system', content: 'stopping', kind: 'stop_event', meta: { kind: 'stop_event', id: 'stop-1', state: 'stopping' } },
      { slot: SLOT, role: '_done', content: '' },
    ], streamed())
    expect(state.messages.at(-1)?.kind).toBe('stop_event')
    expect(replyOf(state)?.meta?.turnEnded).toBe(true)
  })

  it('is marked when a steer the turn never read sits below it', () => {
    const state = apply([
      { slot: SLOT, role: 'user', content: 'Also check the notes.', meta: { steer: true, mid: 'm-steer', steerState: 'written' } },
      { slot: SLOT, role: '_done', content: '' },
    ], streamed())
    expect(state.messages.at(-1)?.meta?.steer).toBe(true)
    expect(replyOf(state)?.meta?.turnEnded).toBe(true)
  })

  it('is marked when a crewmate send written while the turn ran sits below it', () => {
    const state = apply([
      { slot: SLOT, role: '_segment', content: '' },
      { slot: SLOT, role: 'user', content: 'One more thing.', meta: { queuedEntryId: 'q-2', mid: 'm-send' } },
      { slot: SLOT, role: '_done', content: '' },
    ], streamed())
    expect(state.messages.at(-1)?.meta?.queuedEntryId).toBe('q-2')
    expect(replyOf(state)?.meta?.turnEnded).toBe(true)
  })

  it('is marked when an error card sits below it', () => {
    const state = apply([
      { slot: SLOT, role: 'error', content: 'The model stopped answering.' },
      { slot: SLOT, role: '_done', content: '' },
    ], streamed())
    expect(state.messages.at(-1)?.role).toBe('error')
    expect(replyOf(state)?.meta?.turnEnded).toBe(true)
  })

  it('is never a reply of an earlier turn: the walk stops at the turn that ended', () => {
    const earlier = { role: 'assistant', content: WHOLE, cls: 'msg msg-a' }
    const start = { ...init(), messages: [{ role: 'user', content: 'First.', cls: 'msg msg-u' }, earlier, { role: 'user', content: 'Second.', cls: 'msg msg-u' }] }
    const queued = reducer(start, appendQueuedMessage({ slot: SLOT, content: 'Third.', ts: 't-q', queue_id: 'q-3' }))
    const state = apply([{ slot: SLOT, role: '_done', content: '' }], queued)
    expect(replyOf(state)?.meta?.turnEnded).toBeUndefined()
  })
})
