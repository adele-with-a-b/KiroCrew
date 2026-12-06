/**
 * The server's `meta.personSent` mark (the entry is the person's own send) rides
 * the queued row on both doors, the live `queue_push` frame and the slot-detail
 * queue a refresh rebuilds from, and the server's `queue_edit` frame resets it.
 * The card offers Edit, and its cancel refills the composer, only on that mark.
 */
import { describe, expect, it } from 'vitest'
import reducer, { appendQueuedMessage, editQueuedMessage } from '../chatSlice'
import { hydrateQueuedBubbles } from './queue'
import { normalizeQueueEntries } from './wire'

const slot = 'person-sent-slot'
const ts = '2026-12-06T09:00:00Z'
const cold = () => reducer(undefined, { type: '@@INIT' })

describe('queued row personSent mark', () => {
  it('rides a pushed card only when the server marks it', () => {
    let state = reducer(cold(), appendQueuedMessage({ slot, content: 'mine', ts, queue_id: 'q1', meta: { personSent: true } }))
    state = reducer(state, appendQueuedMessage({ slot, content: 'a peer note', ts, queue_id: 'q2', meta: { relay: { senderKey: 'peer' } } }))
    state = reducer(state, appendQueuedMessage({ slot, content: 'forged', ts, queue_id: 'q3', meta: { personSent: 'yes' } }))
    const rows = state.slotMessages[slot] ?? []
    expect(rows.map(r => r.meta?.personSent)).toEqual([true, undefined, undefined])
  })

  it('rides a card rebuilt from the slot-detail queue only when the listing marks it', () => {
    const queue = normalizeQueueEntries([
      { id: 'q1', content: 'mine', meta: { personSent: true } },
      { id: 'q2', content: 'restored', meta: { restored: true, held: true } },
    ])
    expect(hydrateQueuedBubbles([], queue).map(r => r.meta?.personSent)).toEqual([true, undefined])
  })

  it('names the mark on a rebuilt card itself: only `true` rides, never through the attachment lists', () => {
    const queue = [
      { content: 'mine', queueId: 'q1', ts, personSent: true as const },
      { content: 'forged', queueId: 'q2', ts, personSent: 'yes' as unknown as true },
    ]
    const out = hydrateQueuedBubbles([], queue)
    expect(out.map(r => r.meta?.personSent)).toEqual([true, undefined])
  })

  it('moves a pinned crewmate card to the refreshed mark, both ways, in place', () => {
    const row = (id: string, personSent?: true) => ({ role: 'queued' as const, content: id, ts, meta: { queueId: id, responsiveSend: true, ...(personSent ? { personSent } : {}) } })
    const list = [row('a', true), { role: 'assistant' as const, content: 'reply', ts }, row('b')]
    const queue = normalizeQueueEntries([{ id: 'a', content: 'a' }, { id: 'b', content: 'b', meta: { personSent: true } }])
    const out = hydrateQueuedBubbles(list, queue)
    expect(out.map(r => r.content)).toEqual(['a', 'reply', 'b'])
    expect(out.map(r => r.meta?.personSent)).toEqual([undefined, undefined, true])
  })

  it('takes the server edit frame\'s word on it, and an optimistic edit leaves it', () => {
    let state = reducer(cold(), appendQueuedMessage({ slot, content: 'mine', ts, queue_id: 'q1', meta: { personSent: true } }))
    state = reducer(state, editQueuedMessage({ slot, queue_id: 'q1', content: 'typed here' }))
    expect(state.slotMessages[slot]?.[0].meta?.personSent).toBe(true)
    // An app's edit: the server's frame no longer marks the entry.
    state = reducer(state, editQueuedMessage({ slot, queue_id: 'q1', content: 'the app rewrote it', attachments: {}, personSent: false }))
    expect(state.slotMessages[slot]?.[0].meta?.personSent).toBeUndefined()
    state = reducer(state, editQueuedMessage({ slot, queue_id: 'q1', content: 'mine again', attachments: {}, personSent: true }))
    expect(state.slotMessages[slot]?.[0].meta?.personSent).toBe(true)
  })
})
