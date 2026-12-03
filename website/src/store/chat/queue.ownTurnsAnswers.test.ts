/**
 * The person's answer from a card's answering line never folds under "Only my
 * messages", live or after a reload.
 *
 * Two roads: an answer that steers a turn already running (a turn nobody typed,
 * whose reply holds the card), and one that is queued and drained into a turn of
 * its own. The live steer row is built from the `steer_push` frame in
 * `hooks/websocket/chatStream.ts` (covered in `test/UseWebSocketCoverage.test.tsx`);
 * the queued one is rebuilt here by the `queue_pop` reducer. The reload rows are
 * the shapes the server stores for each.
 */
import { describe, expect, it } from 'vitest'
import reducer, { appendQueuedMessage, removeQueuedMessage } from '../chatSlice'
import { foldableRows } from '../../pages/chat/ownTurnsFold'
import { isPersonRow, turnOpenerOwner } from '../../pages/chat/turnOwner'
import type { ChatMessage } from '../../types'

const slot = 'answers-slot'
const answers = { count: 2, app: 'Answer Cards' }
const cold = () => reducer(undefined, { type: '@@INIT' })
const row = (role: string, ts: string, meta?: Record<string, unknown>) =>
  ({ role, content: `${role} ${ts}`, ts, cls: '', ...(meta ? { meta } : {}) }) as ChatMessage

/** A check-in turn nobody typed whose reply holds the card, the answer, the
 *  reply after it, and a turn that starts later (so everything before it may fold). */
function chatWith(answer: ChatMessage): ChatMessage[] {
  return [
    row('user', 't0', { human: true }), row('assistant', 't1'),
    row('nudge', 't2'), row('assistant', 't3', { mid: 'm-card' }),
    answer, row('assistant', 't5'),
    row('nudge', 't6'), row('assistant', 't7'),
  ]
}
function neverFolds(answer: ChatMessage) {
  expect(isPersonRow(answer)).toBe(true)
  expect(turnOpenerOwner(answer)).toBe('person')
  const all = chatWith(answer)
  const { foldable } = foldableRows(all)
  expect(foldable[all.indexOf(answer)]).toBe(false)
  // ...and nor does the reply written after it.
  expect(foldable[all.indexOf(answer) + 1]).toBe(false)
}

describe('an answer sent from a card\'s answering line', () => {
  it('queued, live: the row the drain rebuilds is the person\'s from the moment it is drawn', () => {
    let state = reducer(cold(), appendQueuedMessage({ slot, content: 'Q1a go.\nQ4a go.', ts: 't4', queue_id: 'q1', meta: { sendId: 's1', answers } }))
    state = reducer(state, removeQueuedMessage({ slot, content: 'Q1a go.\nQ4a go.', queue_id: 'q1', meta: { sendId: 's1', answers } }))
    const drained = state.slotMessages[slot]?.at(-1) as ChatMessage
    expect(drained.role).toBe('user')
    expect(drained.meta?.answers).toEqual(answers)
    neverFolds(drained)
  })

  it('queued, after a reload: the stored row, stamped as the person\'s send, never folds', () => {
    neverFolds(row('user', 't4', { answers, sendId: 's1', turnActor: 'user', mid: 'm-answer' }))
  })

  it('steered into the running turn, after a reload: the stored steer row never folds', () => {
    neverFolds(row('user', 't4', { steer: true, steerState: 'consumed', answers, mid: 'm-answer' }))
  })

  it('steered, live: the row the steer echo draws never folds', () => {
    // The frame's row as `chatStream.ts` builds it (no `human`, no `turnActor`).
    neverFolds(row('user', 't4', { steer: true, sendId: 's1', steerState: 'consumed', mid: 'm-answer', answers }))
  })
})
