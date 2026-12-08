import { describe, it, expect } from 'vitest'
import { fireEvent, render, screen } from '@testing-library/react'
import { useContext, useState } from 'react'
import TurnBlock from '../pages/chat/TurnBlock'
import ThinkingBlock from '../pages/chat/ThinkingBlock'
import { RowDisclosureProvider } from '../pages/chat/rowDisclosure'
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

const REASONING = 'Which checks matter here?'
/** Draws a reasoning row as its text, and whether the block opens it (`data-open`). */
const ReasoningProbe = ({ text }: { text: string }) =>
  <div data-content data-probe data-open={String(useContext(ExpandStepsContext))}>{text}</div>
const withProbe = (it: TurnItem) =>
  it.kind === 'single' && it.msg.role === 'thinking' ? <ReasoningProbe text={it.msg.content} /> : renderItem(it)
const probeOpen = (root: HTMLElement) => root.querySelector<HTMLElement>('[data-probe]')?.dataset.open

describe('the reasoning a block a person\'s message opened shows, by the rows that draw words', () => {
  it.each([
    ['a quiet end row (a zero-width space)', String.fromCharCode(0x200b)],
    ['a steering-note-only end row', '[STEERING steer-c3d4: also update the notes]'],
  ])('shows the reasoning, open, above %s', (_label, end) => {
    const msgs = [typed(), row('thinking', REASONING), tool('git status'), tool('gh pr checks'), row('assistant', end, STATS)]
    const { container } = render(<TurnBlock turn={blockWith(msgs, REASONING)} renderItem={withProbe} collapseAll />)
    expect(folded(container, REASONING)).toBe(false)
    expect(probeOpen(container)).toBe('true')
    expect(folded(container, '🔧 Running: git status')).toBe(true)
  })

  it('does not show the reasoning of an interim region a person opened that holds the agent\'s text', () => {
    const msgs = [
      typed(), row('assistant', NOTE), row('thinking', REASONING), tool('spawn_run'),
      completion('a1b2c3d4'), row('assistant', 'The audit agent found nothing to fix.', STATS),
      row('inject', 'Synthesize the results.', { injectKind: 'synthesis' }), row('assistant', ANSWER, STATS),
    ]
    const turn = blockWith(msgs, REASONING)
    expect(turn.interim).toBe(true)
    expect(turn.byPerson).toBe(true)
    const { container } = render(<TurnBlock turn={turn} renderItem={withProbe} collapseAll />)
    expect(folded(container, NOTE)).toBe(false)
    expect(folded(container, REASONING)).toBe(true)
    expect(probeOpen(container)).toBe('false')
  })

  it('does not open the reasoning of a block automation opened when its fold is opened by hand', () => {
    const msgs = [checkIn(), row('thinking', REASONING), tool('git status'), tool('gh pr checks')]
    const { container } = render(<TurnBlock turn={blockWith(msgs, REASONING)} renderItem={withProbe} collapseAll />)
    expect(folded(container, REASONING)).toBe(true)
    fireEvent.click(screen.getByRole('button'))
    expect(folded(container, REASONING)).toBe(false)
    expect(probeOpen(container)).toBe('false')
  })

  it('opens the real reasoning box once the block settles, where the host keeps row disclosure', () => {
    // The host the Sessions chat page is: a RowDisclosureProvider holds each
    // row's open state, so the box follows the block's default until clicked.
    const msgs = [typed(), row('thinking', REASONING), tool('git status'), tool('gh pr checks')]
    const withBox = (it: TurnItem) => it.kind === 'single' && it.msg.role === 'thinking'
      ? <div data-box><ThinkingBlock content={it.msg.content} disclosureKey="thinking:person-block" /></div>
      : renderItem(it)
    const at = (running: boolean) => (
      <RowDisclosureProvider resetKey="slot">
        <TurnBlock turn={blockWith(msgs, REASONING, running)} renderItem={withBox} collapseAll />
      </RowDisclosureProvider>
    )
    const box = (root: HTMLElement) => root.querySelector('[data-box] button[aria-expanded]')
    const { container, rerender } = render(at(true))
    expect(box(container)?.getAttribute('aria-expanded')).toBe('false')
    rerender(at(false))
    expect(box(container)?.getAttribute('aria-expanded')).toBe('true')
  })
})

describe('the envelopes and notices in a block a person\'s message opened fold as in any block', () => {
  const CLOSING = 'Recorded the result on the board; nothing else is waiting on me right now.'

  it('folds a long compaction notice and a long unparsed workflow result', () => {
    const notice = `Context compacted: ${'the earlier steps were summarised to free room for the rest of the turn. '.repeat(4)}`
    const envelope = `Workflow release-check finished. ${'All three checks passed on the release branch, and the notes need no change. '.repeat(3)}`
    const msgs = [
      typed(), row('assistant', notice, { kind: 'compaction' }), tool('git push'),
      row('assistant', envelope, { kind: 'workflow_result' }), tool('gh pr create'), row('assistant', CLOSING, STATS),
    ]
    const turn = blockWith(msgs, CLOSING)
    expect(turn.byPerson).toBe(true)
    const { container } = render(<TurnBlock turn={turn} renderItem={renderItem} collapseAll />)
    expect(folded(container, notice)).toBe(true)
    expect(folded(container, envelope)).toBe(true)
    expect(folded(container, CLOSING)).toBe(false)
  })

  it('folds the empty-end notice and the recovery row', () => {
    const emptyEnd = 'ℹ️ The turn ended without a closing reply — continuing once from what already ran.'
    const recovery = '[Empty response — automatic recovery]\nAnswer now from what is there.'
    const msgs = [
      typed(), row('assistant', NOTE), tool('gh pr checks'),
      row('notice', emptyEnd, { kind: 'empty_turn', notice: 'empty_turn_continuing_after_work' }),
      row('inject', recovery, { injectKind: 'recovery' }), row('assistant', CLOSING, STATS),
    ]
    const turn = blockWith(msgs, NOTE)
    expect(turn.byPerson).toBe(true)
    const { container } = render(<TurnBlock turn={turn} renderItem={renderItem} collapseAll />)
    expect(folded(container, NOTE)).toBe(false)
    expect(folded(container, emptyEnd)).toBe(true)
    expect(folded(container, recovery)).toBe(true)
  })
})

describe('a block opened on a sub-agent completion or a synthesis row takes its region\'s mark', () => {
  const SPAWN_NOTE = 'Starting the audit agent on the release branch.'
  const AFTER_NOTE = 'Checking what the audit agent flagged.'
  const AFTER_ANSWER = 'The audit agent flagged nothing on the release branch; it is ready to tag.'
  const SECOND_NOTE = 'Reading the second audit.'
  const SECOND_ANSWER = 'The second audit agrees: no file on the release branch needs a change.'
  const SYN_NOTE = 'Reading both reports together.'
  const FINAL = 'Both audits agree: nothing on the release branch needs a fix before the tag goes out.'
  const fanOut = (opener: ChatMessage): ChatMessage[] => [
    opener, row('assistant', SPAWN_NOTE), tool('spawn_run'),
    completion('a1b2c3d4'), row('assistant', AFTER_NOTE), tool('git log'), row('assistant', AFTER_ANSWER, STATS),
  ]
  const synthesisTurn = (): ChatMessage[] => [
    row('inject', 'Synthesize the results.', { injectKind: 'synthesis' }),
    row('assistant', SYN_NOTE), tool('read reports'), row('assistant', FINAL, STATS),
  ]
  const before: [string, () => ChatMessage[]][] = [
    ['after a message the person typed', () => [typed(), row('assistant', ANSWER, STATS)]],
    ['in a list that holds no message of the person\'s', () => []],
  ]

  it.each(before)('a check-in\'s fan-out %s: the note under the completion folds', (_label, earlier) => {
    const turn = blockWith([...earlier(), ...fanOut(checkIn())], AFTER_NOTE)
    expect(turn.byPerson).toBeUndefined()
    const { container } = render(<TurnBlock turn={turn} renderItem={renderItem} collapseAll />)
    expect(folded(container, AFTER_NOTE)).toBe(true)
    expect(folded(container, AFTER_ANSWER)).toBe(false)
  })

  it.each(before)('a check-in\'s fan-out %s: the synthesis answer\'s block folds its short note, as the region folds', (_label, earlier) => {
    const msgs = [...earlier(), ...fanOut(checkIn()), ...synthesisTurn()]
    const region = blockWith(msgs, AFTER_NOTE)
    expect(region.interim).toBe(true)
    expect(region.byPerson).toBeUndefined()
    const turn = blockWith(msgs, SYN_NOTE)
    expect(turn.byPerson).toBeUndefined()
    const { container } = render(<TurnBlock turn={turn} renderItem={renderItem} collapseAll />)
    expect(folded(container, SYN_NOTE)).toBe(true)
    expect(folded(container, FINAL)).toBe(false)
  })

  it('a person\'s fan-out keeps every agent text row in view under each completion, in the region and under the synthesis', () => {
    const wave = [
      ...fanOut(typed()),
      completion('e5f6a7b8'), row('assistant', SECOND_NOTE), tool('git diff'), row('assistant', SECOND_ANSWER, STATS),
    ]
    for (const [text, others] of [[SPAWN_NOTE, []], [AFTER_NOTE, [AFTER_ANSWER]], [SECOND_NOTE, [SECOND_ANSWER]]] as const) {
      const { container, unmount } = render(<TurnBlock turn={blockWith(wave, text)} renderItem={renderItem} collapseAll />)
      for (const t of [text, ...others]) expect(folded(container, t)).toBe(false)
      unmount()
    }
    const msgs = [...wave, ...synthesisTurn()]
    const region = blockWith(msgs, AFTER_NOTE)
    expect(region.interim).toBe(true)
    const shown = render(<TurnBlock turn={region} renderItem={renderItem} collapseAll />)
    for (const t of [SPAWN_NOTE, AFTER_NOTE, AFTER_ANSWER, SECOND_NOTE, SECOND_ANSWER]) expect(folded(shown.container, t)).toBe(false)
    expect(folded(shown.container, '🔧 Running: spawn_run')).toBe(true)
    shown.unmount()
    const { container } = render(<TurnBlock turn={blockWith(msgs, SYN_NOTE)} renderItem={renderItem} collapseAll />)
    expect(folded(container, SYN_NOTE)).toBe(false)
  })

  const cron = () => row('inject', '[Cron notification from "digest"] ping', { injectKind: 'cron' })
  const appPress = () => row('inject', '[MCP app message from "board"]\nMove the card to done.\n[End of MCP app message]', { injectKind: 'mcp_app' })
  const PERSON_REPLY = 'The first audit agent found nothing to fix.'

  it.each([
    ['after a person\'s fan-out its synthesis closed', () => [
      typed(), row('assistant', NOTE), tool('spawn_run'), completion('c9d8e7f6'), row('assistant', PERSON_REPLY, STATS),
      row('inject', 'Synthesize the results.', { injectKind: 'synthesis' }), row('assistant', ANSWER, STATS),
    ]],
    ['in a list whose loaded part begins mid-turn', () => [
      row('assistant', 'Still reading the nightly logs.'), tool('read logs'), row('assistant', 'The nightly logs are read.', STATS),
    ]],
  ])('a scheduled delivery\'s fan-out %s: the blocks under its completion and its synthesis fold their short notes', (_label, earlier) => {
    const msgs = [...earlier(), ...fanOut(cron()), ...synthesisTurn()]
    const under = blockWith(msgs, AFTER_NOTE)
    expect(under.byPerson).toBeUndefined()
    const shown = render(<TurnBlock turn={under} renderItem={renderItem} collapseAll />)
    expect(folded(shown.container, AFTER_NOTE)).toBe(true)
    expect(folded(shown.container, AFTER_ANSWER)).toBe(false)
    shown.unmount()
    const syn = blockWith(msgs, SYN_NOTE)
    expect(syn.byPerson).toBeUndefined()
    const { container } = render(<TurnBlock turn={syn} renderItem={renderItem} collapseAll />)
    expect(folded(container, SYN_NOTE)).toBe(true)
    expect(folded(container, FINAL)).toBe(false)
  })

  it('the region of a person\'s closed fan-out keeps its mark when a scheduled delivery follows it', () => {
    const msgs = [
      typed(), row('assistant', NOTE), tool('spawn_run'), completion('c9d8e7f6'), row('assistant', PERSON_REPLY, STATS),
      row('inject', 'Synthesize the results.', { injectKind: 'synthesis' }), row('assistant', ANSWER, STATS),
      ...fanOut(cron()),
    ]
    const region = blockWith(msgs, NOTE)
    expect(region.interim).toBe(true)
    expect(region.byPerson).toBe(true)
  })

  it('a fan-out a person\'s press in an app started after a check-in: the note under the completion stays in view', () => {
    const msgs = [checkIn(), row('assistant', ANSWER, STATS), ...fanOut(appPress())]
    const turn = blockWith(msgs, AFTER_NOTE)
    expect(turn.byPerson).toBe(true)
    const { container } = render(<TurnBlock turn={turn} renderItem={renderItem} collapseAll />)
    expect(folded(container, AFTER_NOTE)).toBe(false)
    expect(folded(container, '🔧 Running: git log')).toBe(true)
  })

  it('a steer of theirs into a scheduled delivery\'s turn keeps its own block, and the completion after it folds as the delivery\'s', () => {
    // The steer opens a display block but not a run turn: the completion
    // belongs to the turn the delivery opened.
    const STEER_NOTE = 'Adding the docs job to the audit.'
    const msgs = [
      cron(), tool('spawn_run'),
      row('user', 'Also look at the docs job.', { steer: true }), row('assistant', STEER_NOTE), tool('read docs'),
      completion('a1b2c3d4'), row('assistant', AFTER_NOTE), tool('git log'), row('assistant', AFTER_ANSWER, STATS),
    ]
    const steered = blockWith(msgs, STEER_NOTE)
    expect(steered.byPerson).toBe(true)
    const shownSteer = render(<TurnBlock turn={steered} renderItem={renderItem} collapseAll />)
    expect(folded(shownSteer.container, STEER_NOTE)).toBe(false)
    shownSteer.unmount()
    const under = blockWith(msgs, AFTER_NOTE)
    expect(under.byPerson).toBeUndefined()
    const { container } = render(<TurnBlock turn={under} renderItem={renderItem} collapseAll />)
    expect(folded(container, AFTER_NOTE)).toBe(true)
    expect(folded(container, AFTER_ANSWER)).toBe(false)
  })

  it('before any prompt is loaded the first loaded row is the reference only until a scheduled delivery opens a turn', () => {
    // The loaded part begins on a completion: nothing says whose it is, so its
    // block counts as the person's. The completion after the delivery belongs
    // to the delivery's turn.
    const EARLY = 'Reading what the earlier agent left.'
    const msgs = [
      completion('a0b1c2d3'), row('assistant', EARLY), tool('git status'), row('assistant', 'The earlier agent left nothing.', STATS),
      ...fanOut(cron()),
    ]
    expect(blockWith(msgs, EARLY).byPerson).toBe(true)
    expect(blockWith(msgs, AFTER_NOTE).byPerson).toBeUndefined()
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
