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
/** A quiet turn end: the say-nothing row carrying the turn's stats (`_attach_turn_stats`). */
const quiet = (ts: string): ChatMessage => ({ role: 'assistant', content: '\u200b', cls: 'msg msg-a', ts, meta: { turn_stats: { duration_ms: 900 } } })

describe('isAgentSentRow', () => {
  it('is a crew actor, a delivered relay or a queued entry marked agent-sent', () => {
    expect(isAgentSentRow(relayed('t1', 'x'))).toBe(true)
    expect(isAgentSentRow({ role: 'user', content: 'x', ts: 't', meta: { turnActor: 'crew' } })).toBe(true)
    expect(isAgentSentRow({ role: 'user', content: 'x', ts: 't', meta: { agentSent: {}, queuedBubble: true } })).toBe(true)
  })

  it("is a script cron's send, never an app's send and never a card's send", () => {
    const cron: ChatMessage = { role: 'user', content: 'digest', ts: 't', meta: { turnActor: 'cron' } }
    expect(isAgentSentRow(cron)).toBe(true)
    expect(agentRowSender(cron)).toBe('A scheduled job')
    expect(isAgentSentRow({ role: 'user', content: 'x', ts: 't', meta: { turnActor: 'app' } })).toBe(false)
    expect(isAgentSentRow({ role: 'user', content: 'x', ts: 't', meta: { cardOrigin: true } })).toBe(false)
    expect(isAgentSentRow({ role: 'user', content: 'x', ts: 't', meta: { cardOrigin: true, turnActor: 'cron' } })).toBe(false)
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
  it('read: the turn ended with no words for him, on its end-of-turn stamp', () => {
    expect(agentRowTurn([row, quiet('t3')], row, false).state).toBe('read')
    expect(agentRowTurn([row, quiet('t3'), his('t4', 'next')], row, false).state).toBe('read')
  })
  it('no "Read" for a turn a restart cut: his next message is no end-of-turn stamp', () => {
    const cut: ChatMessage = { role: 'notice', content: 'The turn was interrupted by a restart.', cls: 'msg msg-notice', ts: 't3', meta: { kind: 'turn_interrupted' } }
    const tool: ChatMessage = { role: 'tool', content: '🔧 Run Command', cls: 'msg msg-tool', ts: 't3a', meta: { tool_call_id: 'a' } }
    expect(agentRowTurn([row, tool, cut, his('t4', 'next')], row, false).state).toBe('none')
    expect(agentRowTurn([row, his('t4', 'next')], row, false).state).toBe('none')
    // A say-nothing row with no stamp is no end either.
    const bare: ChatMessage = { role: 'assistant', content: '\u200b', cls: 'msg msg-a', ts: 't3' }
    expect(agentRowTurn([row, bare, his('t4', 'next')], row, false).state).toBe('none')
  })
  it('read on the applied quiet-end tool row (no reply row); none when the call was refused', () => {
    const applied: ChatMessage = { role: 'tool', content: '🔧 @kirocrew-core/nothing_to_do', cls: 'msg msg-tool', ts: 't3', meta: { tool_call_id: 'b', tool_name: 'nothing_to_do', mcp_server: 'kirocrew-core', ends_turn: true } }
    expect(agentRowTurn([row, applied], row, false).state).toBe('read')
    const refused: ChatMessage = { ...applied, meta: { tool_call_id: 'b', tool_name: 'nothing_to_do', mcp_server: 'kirocrew-core' } }
    expect(agentRowTurn([row, refused], row, false).state).toBe('none')
    expect(agentRowTurn([row, refused, his('t4', 'next')], row, false).state).toBe('none')
  })
  it('never "Read" while the turn still works past its say-nothing call: a later tool row', () => {
    const applied: ChatMessage = { role: 'tool', content: '🔧 @kirocrew-core/nothing_to_do', cls: 'msg msg-tool', ts: 't3', meta: { tool_call_id: 'b', tool_name: 'nothing_to_do', mcp_server: 'kirocrew-core', ends_turn: true } }
    const later: ChatMessage = { role: 'tool', content: '🔧 Run Command', cls: 'msg msg-tool', ts: 't3b', meta: { tool_call_id: 'c' } }
    expect(agentRowTurn([row, applied, later], row, true).state).toBe('running')
    expect(agentRowTurn([row, applied, later], row, false).state).toBe('none')
  })
  it("a steered agent row claims nothing: no state, no reply", () => {
    const steered: ChatMessage = { ...row, meta: { ...row.meta, steer: true } }
    const r = reply('t3', 'Your answer.')
    expect(agentRowTurn([his('t1', 'mine'), steered, r], steered, false)).toEqual({ state: 'none', reply: null })
    expect(agentRowTurn([his('t1', 'mine'), steered], steered, true)).toEqual({ state: 'none', reply: null })
    expect(agentRowAnswered([his('t1', 'mine'), steered, r], r)).toBeNull()
  })
  it('none: no sign the turn ran yet, so never "Read" early', () => {
    expect(agentRowTurn([his('t1', 'hi'), row], row, false).state).toBe('none')
    expect(agentRowTurn([row], { ...row, meta: { ...row.meta, queuedBubble: true } }, false).state).toBe('none')
  })
})

describe('an agent run is one turn (meta.agentRun)', () => {
  const inRun = (ts: string, body: string, run = 'a1b2c3d4e5f6'): ChatMessage => {
    const m = relayed(ts, body)
    return { ...m, meta: { ...m.meta, agentRun: run } }
  }
  const wake = (ts: string, run = 'a1b2c3d4e5f6'): ChatMessage => ({ role: 'nudge', content: '[work-ledger wake]', cls: 'msg msg-nudge', ts, meta: { agentRun: run, nudge: { cycle: 1, loop_id: 'l1' } } })

  it('two rows of one run, no reply yet, while it runs: both running', () => {
    const a = inRun('t2', 'first')
    const b = inRun('t3', 'second')
    const all = [his('t1', 'hi'), a, b]
    expect(agentRowTurn(all, a, true).state).toBe('running')
    expect(agentRowTurn(all, b, true).state).toBe('running')
  })

  it('two rows of one run and one reply: neither says "Read"; the reply hangs on the last row', () => {
    const a = inRun('t2', 'first')
    const b = inRun('t3', 'second')
    const r = reply('t4', 'Both handled.')
    const all = [a, b, r]
    expect(agentRowTurn(all, a, false)).toEqual({ state: 'replied', reply: null })
    expect(agentRowTurn(all, b, false)).toEqual({ state: 'replied', reply: r })
    expect(agentRowAnswered(all, r)).toBe(b)
  })

  it('a wake row inside the run does not end the walk', () => {
    const a = inRun('t2', 'first')
    const w = wake('t3')
    const r = reply('t4', 'Done.')
    const all = [a, w, r]
    expect(agentRowTurn(all, a, false)).toEqual({ state: 'replied', reply: r })
    expect(agentRowAnswered(all, r)).toBe(a)
  })

  it('two rows NOT of one run keep today\'s turns', () => {
    const a = relayed('t2', 'first')
    const b = relayed('t3', 'second')
    const r = reply('t4', 'Second handled.')
    const all = [a, b, r]
    expect(agentRowTurn(all, a, false).state).not.toBe('replied')
    expect(agentRowTurn(all, b, false)).toEqual({ state: 'replied', reply: r })
    expect(agentRowAnswered(all, r)).toBe(b)
    const c = inRun('t2', 'first', 'run-one')
    const d = inRun('t3', 'second', 'run-two')
    expect(agentRowTurn([c, d, r], c, false).state).not.toBe('replied')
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
