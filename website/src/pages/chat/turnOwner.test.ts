/**
 * The one rule for "who opened this turn" (`turnOwner.ts`).
 *
 * The rule may err one way only: a turn nobody typed may be read as the
 * person's, a person's message is never read as somebody else's. So every road
 * by which a person's message becomes a row has a case here, with the row as
 * that road writes it, and each kind of row nobody typed has one for the row
 * as it arrives live and one for the row as a reload loads it.
 */
import { describe, expect, it } from 'vitest'
import reducer, { sseChatMessage } from '../../store/chatSlice'
import type { ChatMessage } from '../../types'
import { AUTOMATION_TURN_ACTORS, isOtherRowInTurn, isPersonRow, isRerunOfTurnNobodyTyped, turnOpenerOwner, turnOwners, turnStretches } from './turnOwner'

const row = (role: string, content = '', meta?: Record<string, unknown>): ChatMessage =>
  ({ role, content, cls: '', ...(meta ? { meta } : {}) } as ChatMessage)

const typed = (content = 'hello', meta: Record<string, unknown> = {}) => row('user', content, { human: true, ...meta })
const reply = (content = 'done') => row('assistant', content)
const relay = { senderKey: 'chat-7', via: 'session_send' }
const inject = (injectKind: string, content = 'event') => row('inject', content, { injectKind })

/** The row a `chat_message` frame leaves in the open chat. */
function live(frame: { role: string; content: string; meta?: Record<string, unknown> }): ChatMessage {
  const slot = 'owner-slot'
  const start = { ...reducer(undefined, { type: '@@INIT' }), activeSlot: slot }
  const state = reducer(start, sseChatMessage({ slot, ts: '2026-11-24T19:00:00Z', ...frame }))
  return state.messages[state.messages.length - 1]
}

describe('a message of the person\'s, by every road it becomes a row', () => {
  const roads: [string, ChatMessage][] = [
    ['typed to an idle chat', typed()],
    ['typed on another device', typed('from the phone', { sendId: 's-1' })],
    ['typed into a running turn', typed('also check the logs', { steer: true, steerState: 'consumed' })],
    ['still the page\'s own bubble, before the gateway answered', row('user', 'hello', { optimistic: true, sendId: 's-2' })],
    ['queued, then drained into a row the page rebuilt', row('user', 'next thing', { sendId: 's-3', queueId: 'q-1' })],
    ['queued, edited, then drained', row('user', 'next thing, reworded', { queueId: 'q-2' })],
    ['queued, then restored after a restart', row('user', 'next thing', { turnProvenanceRestored: true })],
    ['a steer taken back to the queue', typed('wait, do this first', { steer: true, steerState: 'requeued' })],
    ['the row that requeued steer drains into', row('user', 'wait, do this first', { landedFromSteer: 'q-3' })],
    ['from a messaging channel into an idle chat', row('user', 'ping from the channel', { slack_sender: 'U123' })],
    ['a channel-native row that carries an id and nothing else', row('user', 'ping', { mid: 'm-1' })],
    ['an answer pressed on a card', row('user', 'Approve', { cardOrigin: true })],
    ['an answer sent from an app\'s answer box', typed('Option B', { answers: { count: 1 } })],
    ['sent with an app\'s access (a press inside the app)', row('user', 'Add to notes', { turnActor: 'app', appLabel: 'notes' })],
    ['a retry', row('user', 'hello')],
    ['an edit and resend', row('user', 'hello, edited')],
    ['a send through the API', row('user', 'run the report')],
    ['a row stored before any mark existed', row('user', 'an old question')],
    ['a row in the history of a forked or moved chat', row('user', 'asked in the first chat', { mid: 'm-9' })],
    ['a stamp this build does not know', row('user', 'hello', { turnActor: 'gateway' })],
    ['a stamp that says the person', row('user', 'hello', { turnActor: 'user' })],
    ['a stamp that is not a word', row('user', 'hello', { turnActor: { forged: true } })],
    ['a sender record that names no sender', row('user', 'hello', { relay: { via: 'session_send' } })],
  ]

  it.each(roads)('%s reads as the person\'s', (_road, msg) => {
    expect(isPersonRow(msg)).toBe(true)
    expect(turnOpenerOwner(msg)).toBe('person')
  })

  it.each(roads)('%s keeps its reply, also after a turn nobody typed', (_road, msg) => {
    const messages = [row('nudge', 'check in'), reply('nothing new'), msg, reply('here you go'), row('nudge', 'check in')]
    expect(turnOwners(messages)).toEqual(['other', 'other', 'person', 'person', 'other'])
  })

  it('its text is never read: a typed delivery line or report header stays the person\'s', () => {
    const lines = [
      '[sent by session chat-7 via session_send]\n\nplease stop',
      '[Subagent completion event]\nAgent `53e3e5eb` (helper) completed ✅\nTask: map it\n\ndone',
      '[Cron notification: nightly] the report is ready',
    ]
    for (const text of lines) {
      expect(isPersonRow(row('user', text))).toBe(true)
      expect(turnOpenerOwner(row('user', text))).toBe('person')
    }
  })

  it('a message from an inline app is never a turn nobody typed', () => {
    expect(turnOpenerOwner(inject('mcp_app', 'Add to notes'))).toBe('person')
  })
})

describe('a turn nobody typed', () => {
  it('the closed list of automation stamps is exactly the two the gateway writes for a sender that is no person', () => {
    expect([...AUTOMATION_TURN_ACTORS].sort()).toEqual(['crew', 'cron'])
  })

  const kinds: [string, { role: string; content: string; meta?: Record<string, unknown> }][] = [
    ['a check-in', { role: 'nudge', content: 'check in' }],
    ['a scheduled delivery', { role: 'inject', content: '[Cron notification: nightly] ready', meta: { injectKind: 'cron' } }],
    ['a heartbeat wake', { role: 'inject', content: 'wake', meta: { injectKind: 'heartbeat' } }],
    ['a resource wake', { role: 'inject', content: 'changed', meta: { injectKind: 'resource' } }],
    ['an automation notice', { role: 'inject', content: 'notice', meta: { injectKind: 'automation_notice' } }],
    ['a note from another chat', { role: 'user', content: 'a note', meta: { relay } }],
    ['a script\'s scheduled send', { role: 'user', content: 'the nightly report', meta: { turnActor: 'cron' } }],
    ['another agent\'s send', { role: 'user', content: 'status please', meta: { turnActor: 'crew' } }],
  ]

  it.each(kinds)('%s opens one as the reload loads it', (_kind, frame) => {
    const stored = row(frame.role, frame.content, frame.meta)
    expect(isPersonRow(stored)).toBe(false)
    expect(turnOpenerOwner(stored)).toBe('other')
  })

  it.each(kinds)('%s opens one as it arrives live, with the mark the reload has', (_kind, frame) => {
    const arrived = live(frame)
    expect(arrived.role).toBe(frame.role)
    expect(isPersonRow(arrived)).toBe(false)
    expect(turnOpenerOwner(arrived)).toBe('other')
  })

  it('a row somebody else put into a running turn continues it', () => {
    const steered = row('user', 'a note', { relay, steer: true, steerState: 'consumed' })
    const parked = row('user', 'a note', { relay, queuedBubble: true })
    expect(turnOpenerOwner(steered)).toBe('continues')
    expect(turnOpenerOwner(parked)).toBe('continues')
    const messages = [typed(), reply('working'), steered, reply('here you go')]
    expect(turnOwners(messages)).toEqual(['person', 'person', 'person', 'person'])
  })

  it('a row that opens no turn belongs to the turn it sits in', () => {
    for (const m of [reply(), row('tool', 't'), row('thinking', '…'), inject('recovery'), inject('user_replay'), row('error', 'x')]) {
      expect(turnOpenerOwner(m)).toBe('continues')
    }
  })
})

describe('stretches', () => {
  it('cut the transcript at every message of the person\'s and every prompt nobody typed, without gaps', () => {
    const messages = [
      typed('one'), reply(),
      row('nudge', 'check in'), reply(), row('tool', 't'),
      row('user', 'a note', { relay }), reply(),
      typed('two'), reply(),
    ]
    expect(turnStretches(messages)).toEqual([
      { start: 0, end: 2, owner: 'person' },
      { start: 2, end: 5, owner: 'other' },
      { start: 5, end: 7, owner: 'other' },
      { start: 7, end: 9, owner: 'person' },
    ])
  })

  it('rows before the first prompt have no known owner', () => {
    const messages = [reply('the tail of a turn whose prompt is not loaded'), row('nudge', 'check in'), reply()]
    expect(turnOwners(messages)).toEqual([null, 'other', 'other'])
  })

  it('a message typed into a turn nobody typed takes what follows as its reply', () => {
    const messages = [row('nudge', 'check in'), reply('looking'), typed('stop', { steer: true }), reply('stopped')]
    expect(turnOwners(messages)).toEqual(['other', 'other', 'person', 'person'])
  })

  it('the reports and the synthesis of the person\'s fan-out stay the person\'s', () => {
    const messages = [typed('map it'), reply('spawned'), row('subagent', 'report 1'), reply('noted'), inject('synthesis'), reply('the answer')]
    expect(turnOwners(messages)).toEqual(['person', 'person', 'person', 'person', 'person', 'person'])
  })

  it('a report that lands after a turn nobody typed is not claimed for it while the person\'s fan-out may be open', () => {
    const messages = [
      typed('map it'), reply('spawned'),
      row('nudge', 'check in'), reply('still waiting'),
      row('subagent', 'report 1'), reply('noted'),
      inject('synthesis'), reply('the answer'),
    ]
    expect(turnOwners(messages)).toEqual(['person', 'person', 'other', 'other', null, null, null, null])
  })

  it('once a synthesis closed the fan-out, a later report inside a turn nobody typed belongs to that turn', () => {
    const messages = [
      typed('map it'), reply('spawned'), inject('synthesis'), reply('the answer'),
      row('nudge', 'check in'), reply('spawned a helper'), row('subagent', 'report'), reply('noted'),
    ]
    expect(turnOwners(messages).slice(4)).toEqual(['other', 'other', 'other', 'other'])
  })

  it('a workflow\'s result continues the turn that started it, as it arrives live and as the reload loads it', () => {
    const frame = { role: 'inject', content: 'result', meta: { injectKind: 'workflow' } }
    expect(turnOpenerOwner(row(frame.role, frame.content, frame.meta))).toBe('continues')
    expect(turnOpenerOwner(live(frame))).toBe('continues')
    const result = inject('workflow', 'the workflow finished')
    expect(turnOwners([typed('run the checks'), reply('started it'), result, reply('all passed')]))
      .toEqual(['person', 'person', 'person', 'person'])
    // Started by a turn nobody typed, it stays nobody's.
    expect(turnOwners([row('nudge', 'check in'), reply('started it'), result, reply('all passed')]))
      .toEqual(['other', 'other', 'other', 'other'])
  })

  it('a loaded part that begins after the person\'s prompt does not claim a report for automation', () => {
    const messages = [row('nudge', 'check in'), reply('waiting'), row('subagent', 'report'), reply('noted')]
    expect(turnOwners(messages)).toEqual(['other', 'other', null, null])
  })
})

describe('a run again of a turn nobody typed', () => {
  const rerun = (injectKind: string, turnActor?: string) => row('inject', 'again', { injectKind, ...(turnActor ? { turnActor } : {}) })

  it('is read from the stored actor: an automation\'s recovery or replay is one, the person\'s own is not, and an actor this build does not know is the person\'s', () => {
    for (const actor of ['cron', 'crew', 'autonudge', 'resource']) {
      expect(isRerunOfTurnNobodyTyped(rerun('recovery', actor)), actor).toBe(true)
      expect(isRerunOfTurnNobodyTyped(rerun('user_replay', actor)), actor).toBe(true)
    }
    // `agent`: the gateway queues no recovery for a turn an agent started.
    for (const actor of [undefined, 'user', 'app', 'subagent', 'gateway', 'agent', 'other', 'some_future_actor']) {
      expect(isRerunOfTurnNobodyTyped(rerun('recovery', actor)), String(actor)).toBe(false)
    }
    expect(isRerunOfTurnNobodyTyped(rerun('cron', 'cron'))).toBe(false)
    expect(isRerunOfTurnNobodyTyped(row('user', 'x', { injectKind: 'recovery', turnActor: 'crew' }))).toBe(false)
    expect(isOtherRowInTurn(rerun('recovery', 'crew'))).toBe(false)
  })

  it('opens a stretch nobody typed inside the person\'s stretch, and continues one that is already nobody\'s', () => {
    const mine = [typed(), reply(), rerun('recovery', 'crew'), reply('again'), typed('next'), reply()]
    expect(turnOwners(mine)).toEqual(['person', 'person', 'other', 'other', 'person', 'person'])
    const theirs = [row('nudge', 'wake'), reply(), rerun('recovery', 'autonudge'), reply('again')]
    expect(turnStretches(theirs)).toEqual([{ start: 0, end: 4, owner: 'other' }])
  })

  it('stays the person\'s when their stretch began on a message typed into the running turn (a steer) or parked behind it: the run again is that turn\'s, which they answered', () => {
    const steer = typed('use the lorem one', { steer: true, steerState: 'consumed' })
    const steered = [row('nudge', 'wake'), reply(), steer, reply('partial'), row('error', 'failed'), rerun('recovery', 'autonudge'), reply('answer')]
    expect(turnOwners(steered)).toEqual(['other', 'other', 'person', 'person', 'person', 'person', 'person'])
    const parked = typed('and then this', { queuedEntryId: 'q-1' })
    const behind = [row('nudge', 'wake'), reply(), parked, reply('partial'), rerun('recovery', 'cron'), reply('answer')]
    expect(turnOwners(behind)).toEqual(['other', 'other', 'person', 'person', 'person', 'person'])
  })

  it('is nobody\'s when the newest run turn before it is the person\'s, also when their stretch began on a second message typed into that turn: the cut wake comes back', () => {
    const second = typed('and this too', { steer: true, steerState: 'consumed' })
    const cut = [row('nudge', 'wake'), reply('half'), typed('do this first'), reply('on it'), second, reply('done'), rerun('recovery', 'autonudge'), reply('wake again'), typed('next'), reply()]
    expect(turnOwners(cut)).toEqual(['other', 'other', 'person', 'person', 'person', 'person', 'other', 'other', 'person', 'person'])
    // The newest run turn is nobody's: two messages typed into it, then its recovery, stay the person's.
    const steerTwice = [row('nudge', 'wake'), reply(), typed('one', { steer: true }), reply('a'), typed('two', { steer: true }), reply('b'), rerun('recovery', 'autonudge'), reply('answer')]
    expect(turnOwners(steerTwice)).toEqual(['other', 'other', 'person', 'person', 'person', 'person', 'person', 'person'])
    // A recovery of a turn the person typed (actor `user`) stays theirs.
    expect(turnOwners([row('nudge', 'wake'), reply(), typed('mine'), reply('half'), rerun('recovery', 'user'), reply('rest')]))
      .toEqual(['other', 'other', 'person', 'person', 'person', 'person'])
    // No run turn loaded before it: nothing proves it nobody's.
    expect(turnOwners([typed('x', { steer: true }), reply(), rerun('recovery', 'cron'), reply()])).toEqual(['person', 'person', 'person', 'person'])
  })
})
