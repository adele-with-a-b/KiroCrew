import { describe, it, expect } from 'vitest'
import { render } from '@testing-library/react'
import { useContext, useState } from 'react'
import TurnBlock from '../pages/chat/TurnBlock'
import { ExpandStepsContext } from '../hooks/useToolCallsStartExpanded'
import { applyRunningState, createTurnGrouper, groupDisplayItems } from '../pages/chat/groupDisplayItems'
import type { DisplayItem, TurnItem } from '../pages/chat/types'
import type { ChatMessage } from '../types'

/**
 * In a display block a person's message opened (a message they typed, or a
 * steer they sent into a running turn), the words the agent wrote to them are
 * never behind a click: with "Show Thinking Inline" off every agent text row of
 * the block stays in view, however short and whatever follows it, while the
 * turn runs, after it ends and after a reload. Tool rows still fold. A block
 * automation opened folds as before (TurnBlock.turnEndReplyVisible.test.tsx).
 */
const Q = 'Check the release branch and tell me whether it is ready.'
const NOTE = 'Reading the branch state first.'
const ANSWER = 'The release branch is ready: every check is green and nothing is waiting on review.'
const STATS = { turn_stats: { elapsed_ms: 4200 } }

let ts = 0
const row = (role: string, content: string, meta?: Record<string, unknown>): ChatMessage =>
  ({ role, content, ts: String(++ts), ...(meta ? { meta } : {}) }) as ChatMessage
const tool = (name: string) => row('tool', `🔧 Running: ${name}`)
const typed = () => row('user', Q)
const checkIn = () => row('nudge', '[auto-nudge cycle 2]')
const completion = (id: string) => row('subagent',
  ['[Subagent completion event]', `Agent \`${id}\` (kirocrew) completed ✅`, 'Task: audit', '', 'done'].join('\n'),
  { subagentCompletion: {} })

type Turn = Extract<DisplayItem, { kind: 'turn' }>

/** The display block that holds `text`. */
function blockWith(msgs: ChatMessage[], text: string, running = false): Turn {
  const items = applyRunningState(groupDisplayItems(msgs), running)
  const turn = items.find((d): d is Turn =>
    d.kind === 'turn' && d.items.some(it => it.kind === 'single' && it.msg.content === text))
  expect(turn).toBeDefined()
  return turn!
}

const renderItem = (it: TurnItem) => <div data-content>{it.kind === 'single' ? it.msg.content : 'group'}</div>

function folded(root: HTMLElement, text: string): boolean {
  const el = Array.from(root.querySelectorAll('[data-content]')).find(n => n.textContent === text)
  return el === undefined || el.closest('[data-collapsed="true"]') !== null
}

/** A turn: a short note before two tool calls, then the answer, ended as `endMeta` says. */
const noteThenTools = (opener: ChatMessage, endMeta?: Record<string, unknown>): ChatMessage[] => [
  opener, row('assistant', NOTE), tool('git status'), tool('gh pr checks'), row('assistant', ANSWER, endMeta),
]

describe('a block a person\'s message opened keeps the agent\'s short text in view under collapse-all', () => {
  it.each([
    ['the store\'s live mark (the turn just ended)', { turnEnded: true }],
    ['the runner\'s stamp (a reload)', STATS],
    ['no mark and no stamp (an older chat)', undefined],
  ])('keeps the note before the tools in view, ended by %s, and folds the tools', (_label, endMeta) => {
    const msgs = noteThenTools(typed(), endMeta)
    // A reload rebuilds the rows from disk: fresh objects, same meta.
    const rows = msgs.map(m => ({ ...m, meta: m.meta ? { ...m.meta } : undefined }) as ChatMessage)
    const { container } = render(<TurnBlock turn={blockWith(rows, NOTE)} renderItem={renderItem} collapseAll />)
    expect(folded(container, NOTE)).toBe(false)
    expect(folded(container, ANSWER)).toBe(false)
    expect(folded(container, '🔧 Running: git status')).toBe(true)
    expect(folded(container, '🔧 Running: gh pr checks')).toBe(true)
  })

  it('keeps the note above a steer of theirs in view while the turn still runs', () => {
    // The steer closes the block above it, settled, while the turn goes on
    // below. The later note, of 50 or more visible characters, is that block's
    // conclusion, so the fold reaches the note above it.
    const progress = 'Two checks are green; the third one is still running on the docs job.'
    const msgs = [
      typed(), row('assistant', NOTE), tool('git status'), row('assistant', progress), tool('gh pr checks'),
      row('user', 'Stop after the checks.', { steer: true }), tool('git diff'),
    ]
    const turn = blockWith(msgs, NOTE, true)
    expect(turn.complete).toBe(true)
    const { container } = render(<TurnBlock turn={turn} renderItem={renderItem} collapseAll />)
    expect(folded(container, NOTE)).toBe(false)
    expect(folded(container, progress)).toBe(false)
    expect(folded(container, '🔧 Running: git status')).toBe(true)
  })

  it('keeps the note after a steer of theirs in view, in a turn a check-in opened', () => {
    const steer = row('user', 'Also look at the docs job.', { steer: true })
    const msgs = [checkIn(), tool('git status'), steer, row('assistant', NOTE), tool('read docs'), row('assistant', ANSWER, STATS)]
    const { container } = render(<TurnBlock turn={blockWith(msgs, NOTE)} renderItem={renderItem} collapseAll />)
    expect(folded(container, NOTE)).toBe(false)
    expect(folded(container, '🔧 Running: read docs')).toBe(true)
  })

  it('keeps the note and every per-completion reply of a fan-out in view, and folds the fan-out\'s other rows', () => {
    const first = 'The first agent found the retry fires before the timeout.'
    const second = 'The second agent found the same order on the other path.'
    const msgs = [
      typed(), row('assistant', NOTE), tool('spawn_run'),
      completion('a1b2c3d4'), row('assistant', first, STATS),
      completion('e5f6a7b8'), row('assistant', second, STATS),
      row('inject', 'Synthesize the results.', { injectKind: 'synthesis' }),
      row('assistant', ANSWER, STATS),
    ]
    const turn = blockWith(msgs, first)
    expect(turn.interim).toBe(true)
    const { container } = render(<TurnBlock turn={turn} renderItem={renderItem} collapseAll />)
    expect(folded(container, NOTE)).toBe(false)
    expect(folded(container, first)).toBe(false)
    expect(folded(container, second)).toBe(false)
    expect(folded(container, '🔧 Running: spawn_run')).toBe(true)
  })

  it('keeps a short reply in view above a steering-note-only end row that wrote a file', () => {
    // The end row that carries file changes keeps the turn's end to itself, so
    // nothing pins the reply above it; the block's opener keeps it in view.
    const end = row('assistant', '[STEERING steer-c3d4: also update the notes]', {
      ...STATS, file_changes: [{ path: '/notes.md', status: 'modified' }],
    })
    const msgs = [typed(), row('assistant', NOTE), tool('write notes'), end]
    const { container } = render(<TurnBlock turn={blockWith(msgs, NOTE)} renderItem={renderItem} collapseAll />)
    expect(folded(container, NOTE)).toBe(false)
    expect(folded(container, '🔧 Running: write notes')).toBe(true)
  })

  it('keeps the note in view in a chat whose loaded part begins mid-turn', () => {
    // Nothing loaded says who opened the turn, and an owner that cannot be told
    // counts as the person's.
    const msgs = [row('assistant', NOTE), tool('git status'), tool('gh pr checks'), row('assistant', ANSWER, STATS)]
    const { container } = render(<TurnBlock turn={blockWith(msgs, NOTE)} renderItem={renderItem} collapseAll />)
    expect(folded(container, NOTE)).toBe(false)
  })
})

describe('the grouping marks the block a person\'s message opened', () => {
  it.each([
    ['a message they typed', true, typed],
    ['a message the gateway marks as theirs', true, () => row('user', Q, { human: true })],
    ['a check-in', false, checkIn],
    ['a scheduled job\'s send', false, () => row('user', 'Run the nightly report.', { turnActor: 'cron' })],
    ['a note another chat delivered', false, () => row('user', 'Status?', { relay: { senderKey: 'peer-1' } })],
    ['a cron delivery', false, () => row('inject', '[Cron notification from "digest"] ping', { injectKind: 'cron' })],
  ])('opened by %s: %s', (_label, byPerson, opener) => {
    const turn = blockWith(noteThenTools(opener(), STATS), NOTE)
    expect(turn.byPerson === true).toBe(byPerson)
  })
})

describe('what does not change', () => {
  it('a block a check-in opened folds the short note as a step', () => {
    const turn = blockWith(noteThenTools(checkIn(), STATS), NOTE)
    expect(turn.byPerson).toBeUndefined()
    const { container } = render(<TurnBlock turn={turn} renderItem={renderItem} collapseAll />)
    expect(folded(container, NOTE)).toBe(true)
    expect(folded(container, ANSWER)).toBe(false)
  })

  it('a block a scheduled job\'s send opened folds the short note as a step', () => {
    const turn = blockWith(noteThenTools(row('user', 'Run the nightly report.', { turnActor: 'cron' }), STATS), NOTE)
    expect(turn.byPerson).toBeUndefined()
    const { container } = render(<TurnBlock turn={turn} renderItem={renderItem} collapseAll />)
    expect(folded(container, NOTE)).toBe(true)
  })

  it.each([
    ['a person', typed],
    ['a check-in', checkIn],
  ])('with "Show Thinking Inline" on, a block %s opened shows its text and folds its tools', (_label, opener) => {
    const { container } = render(<TurnBlock turn={blockWith(noteThenTools(opener(), STATS), NOTE)} renderItem={renderItem} collapseAll={false} />)
    expect(folded(container, NOTE)).toBe(false)
    expect(folded(container, ANSWER)).toBe(false)
    expect(folded(container, '🔧 Running: git status')).toBe(true)
  })

  it('a block a person\'s message opened that holds the agent\'s text still folds its reasoning', () => {
    const msgs = [typed(), row('thinking', 'Which checks matter here?'), tool('git status'), tool('gh pr checks'), row('assistant', ANSWER, STATS)]
    const { container } = render(<TurnBlock turn={blockWith(msgs, ANSWER)} renderItem={renderItem} collapseAll />)
    expect(folded(container, 'Which checks matter here?')).toBe(true)
    expect(folded(container, ANSWER)).toBe(false)
  })
})

describe('the reasoning a block a person\'s message opened shows', () => {
  it('opens once the block settles, and the row that gained its content while running is never remounted', () => {
    // The work above a steer: reasoning and tool calls, no text of the agent's.
    // The reasoning row arrives empty and fills while the turn runs.
    let mounts = 0
    const Probe = ({ text }: { text: string }) => {
      const open = useContext(ExpandStepsContext)
      const [id] = useState(() => ++mounts)
      return <div data-content data-probe={id} data-open={String(open)}>{text}</div>
    }
    const withProbe = (it: TurnItem) =>
      it.kind === 'single' && it.msg.role === 'thinking' ? <Probe text={it.msg.content} /> : renderItem(it)
    const thinking = row('thinking', '')
    const rest = [tool('git status'), tool('gh pr checks')]
    const opener = typed()
    const at = (content: string, running: boolean) =>
      blockWith([opener, { ...thinking, content }, ...rest], '🔧 Running: git status', running)
    const probe = (root: HTMLElement) => root.querySelector<HTMLElement>('[data-probe]')

    const { container, rerender } = render(<TurnBlock turn={at('', true)} renderItem={withProbe} collapseAll />)
    expect(probe(container)?.dataset.open).toBe('false')
    rerender(<TurnBlock turn={at('Which checks matter here?', true)} renderItem={withProbe} collapseAll />)
    expect(probe(container)?.dataset.open).toBe('false')
    rerender(<TurnBlock turn={at('Which checks matter here?', false)} renderItem={withProbe} collapseAll />)
    expect(probe(container)?.dataset.open).toBe('true')
    expect(folded(container, 'Which checks matter here?')).toBe(false)
    expect(mounts).toBe(1)
  })
})

describe('the grouping\'s reconcile reads the opener', () => {
  it('hands back a fresh block when the row that opened it changes owner', () => {
    // The turn's own rows are the same objects at the same places; only the
    // opener, which is not among them, now says a scheduled job sent it.
    const rest = [row('assistant', NOTE), tool('git status'), tool('gh pr checks'), row('assistant', ANSWER, STATS)]
    const prompt = row('user', 'Run the nightly report.')
    const group = createTurnGrouper()
    const before = group([prompt, ...rest]).turns.find((d): d is Turn => d.kind === 'turn')
    const after = group([{ ...prompt, meta: { turnActor: 'cron' } }, ...rest]).turns.find((d): d is Turn => d.kind === 'turn')
    expect(before?.byPerson).toBe(true)
    expect(after).not.toBe(before)
    expect(after?.byPerson).toBeUndefined()
  })
})
