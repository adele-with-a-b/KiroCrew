/**
 * A peer's queued `session_send` keeps its sender (`meta.relay`) through the
 * `queue_pop` rebuild.
 *
 * No `chat_message` echo follows for a user row, so `removeQueuedMessage`'s
 * rebuild IS the row in every open tab until the next reload. Without the
 * gateway-set sender on it, the drained peer message draws as a raw
 * `[sent by session …]` user bubble instead of the incoming session-message
 * card a reload shows.
 */
import { describe, it, expect } from 'vitest'
import reducer, { removeQueuedMessage } from '../store/chatSlice'
import { agentRowSender } from '../components/chat/agentRows'

const initial = reducer(undefined, { type: '@@INIT' })
const WIRE = '[sent by session chat-1 via session_send]\n\nhello from chat-1'

function withQueued(slot: string) {
  return {
    ...initial,
    activeSlot: slot,
    messages: [{ role: 'queued', content: WIRE, cls: 'msg msg-queued', ts: 't1', meta: { queueId: 'q-1' } }],
  }
}

describe('removeQueuedMessage — a peer send keeps its sender through the queue_pop rebuild', () => {
  it('puts the frame relay on the rebuilt user row', () => {
    const state = reducer(withQueued('chat-2'), removeQueuedMessage({ slot: 'chat-2', content: WIRE, queue_id: 'q-1', meta: { relay: { senderKey: 'chat-1', via: 'session_send' } } }))
    const row = state.messages.find(m => m.role === 'user')
    expect(row?.meta).toEqual({ relay: { senderKey: 'chat-1', via: 'session_send' } })
  })

  it('drops a relay that is not a sender record', () => {
    const state = reducer(withQueued('chat-2'), removeQueuedMessage({ slot: 'chat-2', content: WIRE, queue_id: 'q-1', meta: { relay: { senderKey: '' } } }))
    const row = state.messages.find(m => m.role === 'user')
    expect(row?.meta?.relay).toBeUndefined()
  })

  it('keeps only the sender fields, never extra keys the frame carried', () => {
    const state = reducer(withQueued('chat-2'), removeQueuedMessage({ slot: 'chat-2', content: WIRE, queue_id: 'q-1', meta: { relay: { senderKey: 'chat-1', via: 'session_broadcast', extra: 'x' } } }))
    const row = state.messages.find(m => m.role === 'user')
    expect(row?.meta?.relay).toEqual({ senderKey: 'chat-1', via: 'session_broadcast' })
  })

  it("keeps the sender's stamped title, bounded, so a sender no roster lists is still named", () => {
    const state = reducer(withQueued('chat-2'), removeQueuedMessage({ slot: 'chat-2', content: WIRE, queue_id: 'q-1', meta: { relay: { senderKey: 'chat-gone', via: 'session_send', senderTitle: 'Atlas lead' } } }))
    const row = state.messages.find(m => m.role === 'user')!
    expect(row.meta?.relay).toEqual({ senderKey: 'chat-gone', via: 'session_send', senderTitle: 'Atlas lead' })
    expect(agentRowSender(row)).toBe('Atlas lead')
    const long = reducer(withQueued('chat-2'), removeQueuedMessage({ slot: 'chat-2', content: WIRE, queue_id: 'q-1', meta: { relay: { senderKey: 'chat-gone', via: 'session_send', senderTitle: 'H'.repeat(500) } } }))
    expect((long.messages.find(m => m.role === 'user')?.meta?.relay as { senderTitle?: string }).senderTitle).toHaveLength(120)
    const odd = reducer(withQueued('chat-2'), removeQueuedMessage({ slot: 'chat-2', content: WIRE, queue_id: 'q-1', meta: { relay: { senderKey: 'chat-gone', via: 'session_send', senderTitle: { x: 1 } } } }))
    expect(odd.messages.find(m => m.role === 'user')?.meta?.relay).toEqual({ senderKey: 'chat-gone', via: 'session_send' })
  })

  it('keeps the agent run the entry was taken in, so the run reads as one turn before a reload', () => {
    const state = reducer(withQueued('chat-2'), removeQueuedMessage({ slot: 'chat-2', content: WIRE, queue_id: 'q-1', meta: { relay: { senderKey: 'chat-1', via: 'session_send' }, agentRun: 'a1b2c3d4e5f6' } }))
    const row = state.messages.find(m => m.role === 'user')
    expect(row?.meta?.agentRun).toBe('a1b2c3d4e5f6')
    const odd = reducer(withQueued('chat-2'), removeQueuedMessage({ slot: 'chat-2', content: WIRE, queue_id: 'q-1', meta: { agentRun: { id: 'x' } } }))
    expect(odd.messages.find(m => m.role === 'user')?.meta?.agentRun).toBeUndefined()
  })
})
