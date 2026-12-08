/** Which rows a Bot's chat folds, what they are called and where their turn
 *  stands (agentRows.ts). Names here are made up. */
import { describe, expect, it } from 'vitest'

import type { ChatMessage } from '../../types'
import { agentRowAnswered, agentRowFirstLine, agentRowSender, agentRowText, agentRowTurn, isAgentSentRow, withoutAgentRows } from './agentRows'

const ENV = '[sent by session chat-atlas via session_send] '
const relayed = (ts: string, body: string, title?: string): ChatMessage => ({
  role: 'user', content: ENV + body, cls: 'msg msg-u', ts,
  meta: { relay: { senderKey: 'chat-atlas', via: 'session_send', envelope: [[0, ENV.length]], ...(title ? { senderTitle: title } : {}) } },
})
const his = (ts: string, text: string): ChatMessage => ({ role: 'user', content: text, cls: 'msg msg-u', ts, meta: { human: true } })
const reply = (ts: string, text: string): ChatMessage => ({ role: 'assistant', content: text, cls: 'msg msg-a', ts })
const quiet = (ts: string): ChatMessage => ({ role: 'assistant', content: '\u200b', cls: 'msg msg-a', ts })

describe('isAgentSentRow', () => {
  it('is a crew actor, a delivered relay or a queued entry marked agent-sent', () => {
    expect(isAgentSentRow(relayed('t1', 'x'))).toBe(true)
    expect(isAgentSentRow({ role: 'user', content: 'x', ts: 't', meta: { turnActor: 'crew' } })).toBe(true)
    expect(isAgentSentRow({ role: 'user', content: 'x', ts: 't', meta: { agentSent: {}, queuedBubble: true } })).toBe(true)
  })

  it('is never his own message, whatever its text says', () => {
    expect(isAgentSentRow(his('t', '[sent by session chat-atlas via session_send] x'))).toBe(false)
    expect(isAgentSentRow({ role: 'user', content: 'x', ts: 't' })).toBe(false)
    expect(isAgentSentRow({ role: 'user', content: 'x', ts: 't', meta: { human: true, turnActor: 'crew' } })).toBe(false)
    expect(isAgentSentRow(reply('t', 'x'))).toBe(false)
  })
})

describe('agentRowSender', () => {
  it('the stamped title first, then the live title, else null', () => {
    const live = new Map([['chat-atlas', 'Atlas lead (renamed)']])
    expect(agentRowSender(relayed('t', 'x', 'Atlas lead'), live)).toBe('Atlas lead')
    expect(agentRowSender(relayed('t', 'x'), live)).toBe('Atlas lead (renamed)')
    expect(agentRowSender(relayed('t', 'x'))).toBeNull()
    expect(agentRowSender({ role: 'user', content: 'Harbor lead: x', ts: 't', meta: { turnActor: 'crew' } })).toBeNull()
    expect(agentRowSender({ role: 'user', content: 'x', ts: 't', meta: { agentSent: { senderTitle: 'Harbor lead' } } })).toBe('Harbor lead')
  })
})

describe('agentRowText and agentRowFirstLine', () => {
  it("drops the delivery line, then the sender's own name from the first line", () => {
    const text = agentRowText(relayed('t', '\nAtlas lead, report for the Bot.\nMore.'))
    expect(text).toBe('Atlas lead, report for the Bot.\nMore.')
    expect(agentRowFirstLine(text, 'Atlas lead')).toBe('Report for the Bot.')
    expect(agentRowFirstLine(text, null)).toBe('Atlas lead, report for the Bot.')
    expect(agentRowFirstLine('Atlas leader notes', 'Atlas lead')).toBe('Atlas leader notes')
  })
})

describe('agentRowTurn', () => {
  const row = relayed('t2', 'note')
  it('replied: the Bot spoke in the turn (that reply is returned)', () => {
    const r = reply('t3', 'Answered.')
    expect(agentRowTurn([his('t1', 'hi'), row, r], row, false)).toEqual({ state: 'replied', reply: r })
  })
  it('running: the turn is still going', () => {
    expect(agentRowTurn([his('t1', 'hi'), row], row, true).state).toBe('running')
  })
  it('read: the turn ended with no words for him', () => {
    expect(agentRowTurn([row, quiet('t3')], row, false).state).toBe('read')
    expect(agentRowTurn([row, his('t3', 'next')], row, false).state).toBe('read')
  })
  it('none: no sign the turn ran yet, so never "Read" early', () => {
    expect(agentRowTurn([his('t1', 'hi'), row], row, false).state).toBe('none')
    expect(agentRowTurn([row], { ...row, meta: { ...row.meta, queuedBubble: true } }, false).state).toBe('none')
  })
})

describe('agentRowAnswered', () => {
  it("names the agent row that opened the reply's turn, and none in his turn", () => {
    const row = relayed('t2', 'note')
    const a = reply('t3', 'A.')
    const b = reply('t5', 'B.')
    const all = [his('t1', 'hi'), row, a, his('t4', 'mine'), b]
    expect(agentRowAnswered(all, a)).toBe(row)
    expect(agentRowAnswered(all, b)).toBeNull()
  })
})

describe('withoutAgentRows', () => {
  it('drops agent rows and agent-sent queued rows, keeps his, and keeps identity when nothing drops', () => {
    const mine = his('t1', 'hi')
    const ask = reply('t2', '[OPTIONS: A | B]')
    const queuedAgent: ChatMessage = { role: 'queued', content: 'x', ts: 't4', meta: { agentSent: {} } }
    const queuedMine: ChatMessage = { role: 'queued', content: 'y', ts: 't5' }
    const all = [mine, ask, relayed('t3', 'note'), queuedAgent, queuedMine]
    expect(withoutAgentRows(all)).toEqual([mine, ask, queuedMine])
    const plain = [mine, ask]
    expect(withoutAgentRows(plain)).toBe(plain)
  })
})
