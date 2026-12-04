import { describe, it, expect } from 'vitest'
import reducer, { sseChatMessage, settleStopNotRunning } from './chatSlice'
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
