import { describe, it, expect } from 'vitest'
import { render } from '@testing-library/react'
import TurnBlock from '../pages/chat/TurnBlock'
import { applyRunningState, groupDisplayItems } from '../pages/chat/groupDisplayItems'
import type { DisplayItem, TurnItem } from '../pages/chat/types'
import type { ChatMessage } from '../types'

/**
 * A turn's last reply is the answer the person reads, so the collapse-all fold
 * never hides it under "Worked through N steps", whatever follows it in the
 * same display block. The runner stamps `meta.turn_stats` on that reply however
 * the turn ended (`_attach_turn_stats`), live after the `chat_done` refresh and
 * in the saved row alike.
 *
 * These orders put more text after it in one block, which makes the later text
 * the block's conclusion:
 *  - a turn the agent started on its own (claude: a background command exits
 *    and Claude Code answers the task notification) writes no opener row, so
 *    its rows join the block of the turn before it;
 *  - a finished workflow appends its result (an assistant-role envelope) after
 *    the reply of the turn that launched it, before the follow-up turn opens;
 *  - the slot-detail rebuild serves a cron row without its `injectKind`, so in
 *    a live tab it opens no block.
 *
 * The blocks here open on a check-in (`checkIn`), so these pin the fold of a
 * block automation opened: there a short text row folds as a step. One block
 * opens on a person's steer ("the answer after it closes its own block") and
 * holds only a tool row and the answer, which a block of either kind keeps in
 * view. In a block a person's message opened every text row of the agent's
 * stays in view (TurnBlock.personOpened.test.tsx).
 */
const Q = 'Open the release PR and tell me when CI is green.'
const STEP_NOTE = 'Pushing the branch first, then I will open the pull request against main.'
const ANSWER = 'PR 64 is open and CI is green. Should I merge it now, or wait for the review?'
const LATER = 'The background build I started earlier also finished cleanly; nothing else to do here.'
// An answer the agent writes before a tool call: 200 or more visible characters.
const REPORT = [
  'PR 64 is open and CI is green on all four jobs. The lint job took two minutes and the unit tests took six.',
  'The browser tests passed on the second shard. Nothing in the diff touches the release scripts, so the notes need no change.',
  'Should I merge it now, or wait for the review?',
].join('\n\n')
const STATS = { turn_stats: { elapsed_ms: 4200 } }

let ts = 0
const row = (role: string, content: string, meta?: Record<string, unknown>): ChatMessage =>
  ({ role, content, ts: String(++ts), ...(meta ? { meta } : {}) }) as ChatMessage
const tool = (name: string) => row('tool', `🔧 Running: ${name}`)
/** The prompt of a turn nobody typed: an auto-nudge cycle. */
const checkIn = () => row('nudge', '[auto-nudge cycle 2]')

const WORKFLOW_RESULT =
  '[Workflow completion event]\nWorkflow `release-check` (wf_abc123) → **completed**\n\nResult: all three checks passed on the release branch.'

/** The display block that holds `text`, folded by collapse-all. */
function blockWith(msgs: ChatMessage[], text: string, running = false): Extract<DisplayItem, { kind: 'turn' }> {
  const items = applyRunningState(groupDisplayItems(msgs), running)
  const turn = items.find((d): d is Extract<DisplayItem, { kind: 'turn' }> =>
    d.kind === 'turn' && d.items.some(it => it.kind === 'single' && it.msg.content === text))
  expect(turn).toBeDefined()
  return turn!
}

const renderItem = (it: TurnItem) => <div data-content>{it.kind === 'single' ? it.msg.content : 'group'}</div>

function folded(root: HTMLElement, text: string): boolean {
  const el = Array.from(root.querySelectorAll('[data-content]')).find(n => n.textContent === text)
  return el === undefined || el.closest('[data-collapsed="true"]') !== null
}

/** A check-in's turn, ended on its answer. `answerMeta` is what the backend stamped. */
const askedTurn = (answerMeta: Record<string, unknown> = STATS): ChatMessage[] => [
  checkIn(),
  row('assistant', STEP_NOTE),
  tool('git push'),
  tool('gh pr create'),
  row('assistant', ANSWER, answerMeta),
]

/** A turn the agent started on its own: no opener row, a tool row, its own reply. */
const agentStartedTurn = (): ChatMessage[] => [
  tool('read background output'),
  row('assistant', LATER, { origin: { kind: 'agent' }, ...STATS }),
]

describe('TurnBlock — a turn-ending reply never folds under collapse-all', () => {
  it('keeps the answer open when a turn the agent started follows it (claude background task)', () => {
    const msgs = [...askedTurn(), ...agentStartedTurn()]
    const { container } = render(<TurnBlock turn={blockWith(msgs, ANSWER)} renderItem={renderItem} collapseAll />)
    expect(folded(container, ANSWER)).toBe(false)
    expect(folded(container, LATER)).toBe(false)
    expect(folded(container, STEP_NOTE)).toBe(true)
  })

  it('keeps it open after a reload, when the rows come back from history', () => {
    const msgs = [...askedTurn(), ...agentStartedTurn()]
    // A reload rebuilds the same rows from disk: fresh objects, same meta.
    const reloaded = msgs.map(m => ({ ...m, meta: m.meta ? { ...m.meta } : undefined }) as ChatMessage)
    const { container } = render(<TurnBlock turn={blockWith(reloaded, ANSWER)} renderItem={renderItem} collapseAll />)
    expect(folded(container, ANSWER)).toBe(false)
  })

  it('keeps it open live, across the agent-started turn settling', () => {
    const msgs = [...askedTurn(), ...agentStartedTurn()]
    const { container, rerender } = render(
      <TurnBlock turn={blockWith(msgs, ANSWER, true)} renderItem={renderItem} collapseAll />)
    expect(folded(container, ANSWER)).toBe(false)
    rerender(<TurnBlock turn={blockWith(msgs, ANSWER, false)} renderItem={renderItem} collapseAll />)
    expect(folded(container, ANSWER)).toBe(false)
  })

  it('keeps the answer open when a workflow result lands after it', () => {
    const msgs = [
      ...askedTurn(),
      row('assistant', WORKFLOW_RESULT, { kind: 'workflow_result' }),
      row('inject', 'The workflow finished; answer the request that started it.', { injectKind: 'workflow' }),
      tool('workflow_result'),
      row('assistant', LATER, STATS),
    ]
    const { container } = render(<TurnBlock turn={blockWith(msgs, ANSWER)} renderItem={renderItem} collapseAll />)
    expect(folded(container, ANSWER)).toBe(false)
    expect(folded(container, WORKFLOW_RESULT)).toBe(false)
    expect(folded(container, STEP_NOTE)).toBe(true)
  })

  it('keeps the answer open when a cron row arrives without its kind (the live slot refresh)', () => {
    // The slot-detail rebuild replaces a cron row's meta with its JSON cls, so
    // the live tab gets no injectKind and the row opens no block.
    const msgs = [
      ...askedTurn(),
      row('inject', '[Cron notification from "digest"] ping', { cronLabel: 'digest' }),
      row('assistant', LATER, STATS),
    ]
    const { container } = render(<TurnBlock turn={blockWith(msgs, ANSWER)} renderItem={renderItem} collapseAll />)
    expect(folded(container, ANSWER)).toBe(false)
  })

  it('keeps every answer open across several turns in one block', () => {
    const third = 'A second background command finished too; its log shows no warnings at all.'
    const msgs = [
      ...askedTurn(), ...agentStartedTurn(),
      tool('read second output'), row('assistant', third, { origin: { kind: 'agent' }, ...STATS }),
    ]
    const { container } = render(<TurnBlock turn={blockWith(msgs, ANSWER)} renderItem={renderItem} collapseAll />)
    expect(folded(container, ANSWER)).toBe(false)
    expect(folded(container, LATER)).toBe(false)
    expect(folded(container, third)).toBe(false)
  })

  it('keeps the visible answer open when the stamped row is only a steering note', () => {
    // The runner stamps the turn's last reply; a reply that is only a steering
    // note draws nothing, and the footer moves up to the answer above it.
    const msgs = [
      checkIn(), row('assistant', STEP_NOTE), tool('git push'),
      row('assistant', ANSWER),
      row('assistant', '[STEERING steer-a1b2: also check the docs]', STATS),
      ...agentStartedTurn(),
    ]
    const { container } = render(<TurnBlock turn={blockWith(msgs, ANSWER)} renderItem={renderItem} collapseAll />)
    expect(folded(container, ANSWER)).toBe(false)
    expect(folded(container, STEP_NOTE)).toBe(true)
  })

  it('keeps the answer open when the workflow follow-up turn recovers before its first text', () => {
    const msgs = [
      ...askedTurn(),
      row('assistant', WORKFLOW_RESULT, { kind: 'workflow_result' }),
      row('inject', 'The workflow finished; answer the request that started it.', { injectKind: 'workflow' }),
      tool('workflow_result'),
      row('error', '⟳ Tool appeared stalled — recovering…', { kind: 'transient_retry' }),
      row('inject', '[Interrupted turn — automatic recovery]\nContinue from where it stopped.', { injectKind: 'recovery' }),
      row('assistant', LATER, STATS),
    ]
    const { container } = render(<TurnBlock turn={blockWith(msgs, ANSWER)} renderItem={renderItem} collapseAll />)
    expect(folded(container, ANSWER)).toBe(false)
  })

  it('keeps the answer open when a later turn a kindless inject started recovers before its first text', () => {
    // A cron row the slot-detail rebuild served without its kind opens no
    // block, so the later turn's rows, its recovery included, share this one.
    const msgs = [
      ...askedTurn(),
      row('inject', '[Cron notification from "digest"] ping', { cronLabel: 'digest' }),
      tool('read digest'),
      row('error', '⟳ Tool appeared stalled — recovering…', { kind: 'transient_retry' }),
      row('inject', '[Interrupted turn — automatic recovery]\nContinue from where it stopped.', { injectKind: 'recovery' }),
      row('assistant', LATER, STATS),
    ]
    const { container } = render(<TurnBlock turn={blockWith(msgs, ANSWER)} renderItem={renderItem} collapseAll />)
    expect(folded(container, ANSWER)).toBe(false)
    expect(folded(container, LATER)).toBe(false)
  })

  // Rows carry no turn id, so a cut turn's stamped narration looks the same as
  // an answer a later turn followed: it stays in view, one row per cut.
  it('keeps stamped narration a user_replay continued in view, and folds the tool row', () => {
    const msgs = [
      checkIn(),
      row('assistant', STEP_NOTE, STATS),
      tool('git push'),
      row('inject', Q, { injectKind: 'user_replay' }),
      row('assistant', ANSWER, STATS),
    ]
    const { container } = render(<TurnBlock turn={blockWith(msgs, ANSWER)} renderItem={renderItem} collapseAll />)
    expect(folded(container, STEP_NOTE)).toBe(false)
    expect(folded(container, ANSWER)).toBe(false)
    expect(folded(container, '🔧 Running: git push')).toBe(true)
  })

  it('keeps stamped narration a recovery resumed in view, and folds the tool and recovery rows', () => {
    const recovery = '[Interrupted turn — automatic recovery]\nContinue from where it stopped.'
    const msgs = [
      checkIn(),
      row('assistant', STEP_NOTE, STATS),
      tool('git push'),
      row('error', '⟳ Tool appeared stalled — recovering…', { kind: 'transient_retry' }),
      row('inject', recovery, { injectKind: 'recovery' }),
      row('assistant', ANSWER, STATS),
    ]
    const { container } = render(<TurnBlock turn={blockWith(msgs, ANSWER)} renderItem={renderItem} collapseAll />)
    expect(folded(container, STEP_NOTE)).toBe(false)
    expect(folded(container, ANSWER)).toBe(false)
    expect(folded(container, '🔧 Running: git push')).toBe(true)
    expect(folded(container, recovery)).toBe(true)
  })

  it('still folds the progress note of the same turn, and every tool row', () => {
    const msgs = [...askedTurn(), ...agentStartedTurn()]
    const { container } = render(<TurnBlock turn={blockWith(msgs, ANSWER)} renderItem={renderItem} collapseAll />)
    expect(folded(container, STEP_NOTE)).toBe(true)
    expect(folded(container, '🔧 Running: git push')).toBe(true)
    expect(folded(container, '🔧 Running: read background output')).toBe(true)
  })

  it('leaves an interim fan-out region folded whole: the synthesis restates it', () => {
    const msgs = [
      checkIn(),
      tool('spawn_run'),
      row('assistant', ANSWER, STATS),
      row('inject', 'Synthesize the results.', { injectKind: 'synthesis' }),
      row('assistant', LATER, STATS),
    ]
    const { container } = render(<TurnBlock turn={blockWith(msgs, ANSWER)} renderItem={renderItem} collapseAll />)
    expect(folded(container, ANSWER)).toBe(true)
  })

  it('folds both stamped per-completion summaries in an interim fan-out region', () => {
    // Each reply to a sub-agent completion ends its own run turn, so the
    // runner stamps it; the synthesis restates them all, so none stays pinned.
    const completion = (id: string) => row('subagent',
      ['[Subagent completion event]', `Agent \`${id}\` (kirocrew) completed ✅`, 'Task: audit', '', 'done'].join('\n'),
      { subagentCompletion: {} })
    const first = 'The first agent found the retry fires before the timeout on the release path.'
    const second = 'The second agent found the same retry order on the hotfix path as well.'
    const msgs = [
      checkIn(), tool('spawn_run'),
      completion('a1b2c3d4'), row('assistant', first, STATS),
      completion('e5f6a7b8'), row('assistant', second, STATS),
      row('inject', 'Synthesize the results.', { injectKind: 'synthesis' }),
      row('assistant', LATER, STATS),
    ]
    const turn = blockWith(msgs, first)
    expect(turn.interim).toBe(true)
    expect(turn.items.some(it => it.kind === 'single' && it.msg.content === second)).toBe(true)
    const { container } = render(<TurnBlock turn={turn} renderItem={renderItem} collapseAll />)
    expect(folded(container, first)).toBe(true)
    expect(folded(container, second)).toBe(true)
  })
})

/**
 * A reply the runner stamped as its turn's end (`turn_stats`) that draws text
 * never folds under collapse-all, not even under a recovery that follows it.
 */
const STALLED = () => row('error', '⟳ Tool appeared stalled — recovering…', { kind: 'transient_retry' })
const RECOVERY = () => row('inject', '[Interrupted turn — automatic recovery]\nContinue from where it stopped.', { injectKind: 'recovery' })

describe('TurnBlock — a stamped reply with text never folds under collapse-all', () => {
  it('keeps the answer open when a turn the agent started stalls before its first text and recovers', () => {
    const msgs = [
      ...askedTurn(),
      tool('read background output'), STALLED(), RECOVERY(),
      row('assistant', LATER, { origin: { kind: 'agent' }, ...STATS }),
    ]
    const { container } = render(<TurnBlock turn={blockWith(msgs, ANSWER)} renderItem={renderItem} collapseAll />)
    expect(folded(container, ANSWER)).toBe(false)
    expect(folded(container, LATER)).toBe(false)
    expect(folded(container, '🔧 Running: read background output')).toBe(true)
  })

  it('hands the pin of a stamped steering-note-only row to the visible reply above it when a later turn stalls and recovers', () => {
    const msgs = [
      checkIn(), row('assistant', ANSWER),
      row('assistant', '[STEERING steer-a1b2: also check the docs]', STATS),
      tool('read background output'), STALLED(), RECOVERY(),
      row('assistant', LATER, { origin: { kind: 'agent' }, ...STATS }),
    ]
    const turn = blockWith(msgs, ANSWER)
    expect(turn.interim).toBeFalsy()
    const { container } = render(<TurnBlock turn={turn} renderItem={renderItem} collapseAll />)
    expect(folded(container, ANSWER)).toBe(false)
    expect(folded(container, LATER)).toBe(false)
  })
})

/**
 * The agent answers, makes one more tool call, and the model stops. The runner
 * reads that as a turn with no closing reply: it stamps nothing on the answer
 * (`_turn_persist_and_settle` skips the footer while `_retrying_empty`), writes
 * the continuing notice and queues one continuation, stored as a `recovery`
 * inject. The continuation's short wrap-up is its own turn's stamped reply, so
 * it is the block's conclusion.
 */
const EMPTY_END_NOTICE = 'ℹ️ The turn ended without a closing reply — continuing once from what already ran.'
const CONTINUE = '[Empty response — automatic recovery]\nYour previous turn did work — it streamed text, called tools, or reasoned — but ended without a closing reply, so the request looks unanswered. Everything above already happened and its results are in the conversation: answer now from what is there. Do NOT restart the request, and do NOT re-run any tool or step that already completed.'
// 50 or more visible characters: that is what makes the wrap-up the block's
// conclusion, so without the pin the answer above it folds in cases (a) to (c).
const WRAP_UP = 'Checked once more: the PR is still green and nothing else is waiting on me.'

/** The tool rows after the answer, then the runner's notice, its continuation and the wrap-up. */
const emptyEnd = (...tools: ChatMessage[]): ChatMessage[] => [
  ...tools,
  row('notice', EMPTY_END_NOTICE, { kind: 'empty_turn', notice: 'empty_turn_continuing_after_work' }),
  row('inject', CONTINUE, { injectKind: 'recovery' }),
  row('assistant', WRAP_UP, STATS),
]

describe('TurnBlock — an answer a tool call and the runner continuation follow', () => {
  it('keeps the answer open after one tool call, and folds the steps around it', () => {
    const msgs = [...askedTurn({}), ...emptyEnd(tool('gh pr checks'))]
    const { container } = render(<TurnBlock turn={blockWith(msgs, ANSWER)} renderItem={renderItem} collapseAll />)
    expect(folded(container, ANSWER)).toBe(false)
    expect(folded(container, WRAP_UP)).toBe(false)
    expect(folded(container, STEP_NOTE)).toBe(true)
    expect(folded(container, '🔧 Running: gh pr checks')).toBe(true)
    expect(folded(container, EMPTY_END_NOTICE)).toBe(true)
    expect(folded(container, CONTINUE)).toBe(true)
  })

  it('keeps the answer open after two tool calls', () => {
    const msgs = [...askedTurn({}), ...emptyEnd(tool('gh pr checks'), tool('gh pr view'))]
    const { container } = render(<TurnBlock turn={blockWith(msgs, ANSWER)} renderItem={renderItem} collapseAll />)
    expect(folded(container, ANSWER)).toBe(false)
    expect(folded(container, '🔧 Running: gh pr checks')).toBe(true)
    expect(folded(container, '🔧 Running: gh pr view')).toBe(true)
    expect(folded(container, STEP_NOTE)).toBe(true)
  })

  it('keeps it open after a reload, when the rows come back from history', () => {
    const msgs = [...askedTurn({}), ...emptyEnd(tool('gh pr checks'))]
    const reloaded = msgs.map(m => ({ ...m, meta: m.meta ? { ...m.meta } : undefined }) as ChatMessage)
    const { container } = render(<TurnBlock turn={blockWith(reloaded, ANSWER)} renderItem={renderItem} collapseAll />)
    expect(folded(container, ANSWER)).toBe(false)
    expect(folded(container, EMPTY_END_NOTICE)).toBe(true)
  })

  it('pins nothing new when no text came before the tool call', () => {
    const msgs = [checkIn(), ...emptyEnd(tool('git push'))]
    const { container } = render(<TurnBlock turn={blockWith(msgs, WRAP_UP)} renderItem={renderItem} collapseAll />)
    expect(folded(container, '🔧 Running: git push')).toBe(true)
    expect(folded(container, EMPTY_END_NOTICE)).toBe(true)
    expect(folded(container, CONTINUE)).toBe(true)
    expect(folded(container, WRAP_UP)).toBe(false)
  })

  it('keeps stamped narration a stall recovery resumed before the empty end in view, and folds its tool row', () => {
    const msgs = [
      checkIn(),
      row('assistant', STEP_NOTE, STATS),
      tool('git push'),
      row('error', '⟳ Tool appeared stalled — recovering…', { kind: 'transient_retry' }),
      row('inject', '[Interrupted turn — automatic recovery]\nContinue from where it stopped.', { injectKind: 'recovery' }),
      ...emptyEnd(tool('gh pr create')),
    ]
    const { container } = render(<TurnBlock turn={blockWith(msgs, WRAP_UP)} renderItem={renderItem} collapseAll />)
    expect(folded(container, STEP_NOTE)).toBe(false)
    expect(folded(container, WRAP_UP)).toBe(false)
    expect(folded(container, '🔧 Running: git push')).toBe(true)
  })

  it('keeps the answer open past a row with no visible text before the tool call', () => {
    const steerOnly = '[STEERING steer-a1b2: also check the docs]'
    const msgs = [...askedTurn({}), row('assistant', steerOnly), ...emptyEnd(tool('gh pr checks'))]
    const { container } = render(<TurnBlock turn={blockWith(msgs, ANSWER)} renderItem={renderItem} collapseAll />)
    expect(folded(container, ANSWER)).toBe(false)
    expect(folded(container, WRAP_UP)).toBe(false)
    expect(folded(container, STEP_NOTE)).toBe(true)
    expect(folded(container, '🔧 Running: gh pr checks')).toBe(true)
  })

  it('keeps the narration the walk reaches open, and folds the answer above it', () => {
    // Known limit: the walk keeps the agent text it reaches first, here the narration, not an answer under 200 visible characters.
    const narration = 'The checks are still running, so I will read the PR page once more before answering.'
    const msgs = [...askedTurn({}), tool('gh pr checks'), row('assistant', narration), ...emptyEnd(tool('gh pr view'))]
    const { container } = render(<TurnBlock turn={blockWith(msgs, ANSWER)} renderItem={renderItem} collapseAll />)
    expect(folded(container, narration)).toBe(false)
    expect(folded(container, ANSWER)).toBe(true)
    expect(folded(container, WRAP_UP)).toBe(false)
  })

  it('keeps an answer of 200 or more visible characters open when the walk pins the narration after it', () => {
    const narration = 'The checks are still running, so I will read the PR page once more before answering.'
    const msgs = [
      checkIn(), row('assistant', STEP_NOTE), tool('git push'),
      row('assistant', REPORT), tool('gh pr checks'), row('assistant', narration),
      ...emptyEnd(tool('gh pr view')),
    ]
    const { container } = render(<TurnBlock turn={blockWith(msgs, REPORT)} renderItem={renderItem} collapseAll />)
    expect(folded(container, REPORT)).toBe(false)
    expect(folded(container, narration)).toBe(false)
    expect(folded(container, WRAP_UP)).toBe(false)
    expect(folded(container, STEP_NOTE)).toBe(true)
    expect(folded(container, '🔧 Running: gh pr checks')).toBe(true)
    expect(folded(container, EMPTY_END_NOTICE)).toBe(true)
    expect(folded(container, CONTINUE)).toBe(true)
  })

  it('reads an older notice row with no token by its text', () => {
    const msgs = [
      ...askedTurn({}), tool('gh pr checks'),
      row('notice', EMPTY_END_NOTICE),
      row('inject', CONTINUE, { injectKind: 'recovery' }),
      row('assistant', WRAP_UP, STATS),
    ]
    const { container } = render(<TurnBlock turn={blockWith(msgs, ANSWER)} renderItem={renderItem} collapseAll />)
    expect(folded(container, ANSWER)).toBe(false)
    expect(folded(container, WRAP_UP)).toBe(false)
    expect(folded(container, STEP_NOTE)).toBe(true)
    expect(folded(container, EMPTY_END_NOTICE)).toBe(true)
    expect(folded(container, CONTINUE)).toBe(true)
  })

  it('reads the counted notice written when more than one continuation is allowed', () => {
    const counted = 'ℹ️ The turn ended without a closing reply — continuing from what already ran (recovery 2 of 3).'
    const msgs = [
      ...askedTurn({}), tool('gh pr checks'),
      row('notice', counted, { kind: 'empty_turn', notice: 'empty_turn_continuing_after_work', notice_args: { n: 2, max: 3 } }),
      row('inject', CONTINUE, { injectKind: 'recovery' }),
      row('assistant', WRAP_UP, STATS),
    ]
    const { container } = render(<TurnBlock turn={blockWith(msgs, ANSWER)} renderItem={renderItem} collapseAll />)
    expect(folded(container, ANSWER)).toBe(false)
    expect(folded(container, WRAP_UP)).toBe(false)
    expect(folded(container, STEP_NOTE)).toBe(true)
    expect(folded(container, counted)).toBe(true)
    expect(folded(container, CONTINUE)).toBe(true)
  })

  it('keeps the answer as the conclusion when the wrap-up has under 50 visible characters', () => {
    const short = 'Done; nothing else to do.'
    const msgs = [
      ...askedTurn({}), tool('gh pr checks'),
      row('notice', EMPTY_END_NOTICE, { kind: 'empty_turn', notice: 'empty_turn_continuing_after_work' }),
      row('inject', CONTINUE, { injectKind: 'recovery' }),
      row('assistant', short, STATS),
    ]
    const { container } = render(<TurnBlock turn={blockWith(msgs, ANSWER)} renderItem={renderItem} collapseAll />)
    expect(folded(container, ANSWER)).toBe(false)
    expect(folded(container, short)).toBe(false)
    expect(folded(container, STEP_NOTE)).toBe(true)
  })
})

/**
 * The agent writes its answer, makes a tool call (records it on a board, runs
 * one more check), then writes a closing paragraph. The model message the
 * answer came from went on to that tool call, so it carries no `reply_end`,
 * and the runner stamps only the closing paragraph, which is the turn's
 * conclusion. An agent text row of 200 or more visible characters is an
 * answer, not a progress note, and never folds with "Show Thinking Inline" off.
 */
const CLOSING = 'Recorded the result on the board; nothing else is waiting on me right now.'
const SYNTHESIS = () => row('inject', 'Synthesize the results.', { injectKind: 'synthesis' })

describe('TurnBlock — an agent text row of 200 or more visible characters never folds under collapse-all', () => {
  it('keeps the answer open above a tool call and a stamped closing paragraph, and folds the tool row', () => {
    expect(CLOSING.length).toBeGreaterThanOrEqual(50)
    const msgs = [
      checkIn(), row('assistant', STEP_NOTE), tool('git push'),
      row('assistant', REPORT), tool('work_report'),
      row('assistant', CLOSING, STATS),
    ]
    const { container } = render(<TurnBlock turn={blockWith(msgs, REPORT)} renderItem={renderItem} collapseAll />)
    expect(folded(container, REPORT)).toBe(false)
    expect(folded(container, CLOSING)).toBe(false)
    expect(folded(container, '🔧 Running: work_report')).toBe(true)
    expect(folded(container, '🔧 Running: git push')).toBe(true)
    expect(folded(container, STEP_NOTE)).toBe(true)
  })

  it.each([
    [199, true],
    [200, false],
  ])('a row of %i visible characters before a tool call folds: %s', (n, folds) => {
    const text = 'x'.repeat(n)
    const msgs = [checkIn(), row('assistant', text), tool('git push'), row('assistant', CLOSING, STATS)]
    const { container } = render(<TurnBlock turn={blockWith(msgs, text)} renderItem={renderItem} collapseAll />)
    expect(folded(container, text)).toBe(folds)
    expect(folded(container, '🔧 Running: git push')).toBe(true)
  })

  it('measures a row by the visible text the conclusion rule counts, not by its raw length', () => {
    // Pins which measure the rule uses: substantiveLength, which strips a
    // table's bars and dashes, as findConclusionIdx counts. This note is 200
    // or more characters as a string and under 200 visible ones, so it folds.
    const note = [
      'Checking the four jobs before I record the result on the board:',
      '',
      '| Job | State |',
      '|-------------------------|-------------------------|',
      '| lint | green |',
      '| unit | green |',
      '| browser | running |',
      '| docs | queued |',
    ].join('\n')
    expect(note.length).toBeGreaterThanOrEqual(200)
    expect(note.replace(/[#*_`>\-|]/g, '').trim().length).toBeLessThan(200)
    const msgs = [
      checkIn(), row('assistant', STEP_NOTE), tool('git push'),
      row('assistant', note), tool('work_report'),
      row('assistant', CLOSING, STATS),
    ]
    const { container } = render(<TurnBlock turn={blockWith(msgs, note)} renderItem={renderItem} collapseAll />)
    expect(folded(container, note)).toBe(true)
    expect(folded(container, CLOSING)).toBe(false)
  })

  it('does not keep another writer\'s envelope open by its length', () => {
    // A workflow result row whose body does not parse as a completion card
    // draws as plain text, so no card rule keeps it; it is not the agent's
    // answer, so the long-text rule does not keep it either.
    const envelope = `Workflow release-check finished. ${'All three checks passed on the release branch, and the notes need no change. '.repeat(3)}`
    expect(envelope.length).toBeGreaterThanOrEqual(200)
    const msgs = [
      checkIn(), tool('git push'),
      row('assistant', envelope, { kind: 'workflow_result' }), tool('gh pr create'),
      row('assistant', CLOSING, STATS),
    ]
    const turn = blockWith(msgs, CLOSING)
    expect(turn.items.some(it => it.kind === 'single' && it.msg.content === envelope)).toBe(true)
    const { container } = render(<TurnBlock turn={turn} renderItem={renderItem} collapseAll />)
    expect(folded(container, envelope)).toBe(true)
    expect(folded(container, CLOSING)).toBe(false)
  })

  it('still folds an interim fan-out region whole when it holds a long agent text row', () => {
    // The rule does not reach an interim region: its long rows are the
    // per-completion summaries the synthesis restates.
    const msgs = [
      checkIn(), row('assistant', STEP_NOTE), tool('git push'),
      row('assistant', REPORT), tool('spawn_run'), SYNTHESIS(), row('assistant', LATER, STATS),
    ]
    const turn = blockWith(msgs, REPORT)
    expect(turn.interim).toBe(true)
    expect(REPORT.length).toBeGreaterThanOrEqual(200)
    const { container } = render(<TurnBlock turn={turn} renderItem={renderItem} collapseAll />)
    expect(folded(container, REPORT)).toBe(true)
    expect(folded(container, STEP_NOTE)).toBe(true)
    expect(folded(container, '🔧 Running: git push')).toBe(true)
    expect(folded(container, '🔧 Running: spawn_run')).toBe(true)
  })

  it('does not keep a system notice of 200 or more characters open by its length', () => {
    const notice = `Context compacted: ${'the earlier steps were summarised to free room for the rest of the turn. '.repeat(4)}`
    expect(notice.trim().length).toBeGreaterThanOrEqual(200)
    const msgs = [
      checkIn(), row('assistant', notice, { kind: 'compaction' }), tool('git push'),
      row('assistant', CLOSING, STATS),
    ]
    const turn = blockWith(msgs, CLOSING)
    expect(turn.items.some(it => it.kind === 'single' && it.msg.content === notice)).toBe(true)
    const { container } = render(<TurnBlock turn={turn} renderItem={renderItem} collapseAll />)
    expect(folded(container, notice)).toBe(true)
    expect(folded(container, CLOSING)).toBe(false)
  })

  it('with Show Thinking Inline on, keeps the answer in view and folds the tool row as before', () => {
    const msgs = [checkIn(), row('assistant', REPORT), tool('work_report'), row('assistant', CLOSING, STATS)]
    const { container } = render(<TurnBlock turn={blockWith(msgs, REPORT)} renderItem={renderItem} />)
    expect(folded(container, REPORT)).toBe(false)
    expect(folded(container, CLOSING)).toBe(false)
    expect(folded(container, '🔧 Running: work_report')).toBe(true)
  })
})

describe('TurnBlock — the cases that already kept the answer open', () => {
  it.each([
    ['a work-ledger wake (nudge row)', row('nudge', '[work-ledger wake] item=it_1 status=done')],
    ['a peer session send (user row)', row('user', '[sent by session peer-1 via session_send]\n\nStatus?', { relay: { sender: 'peer-1' } })],
    ['a steer typed mid-turn', row('user', 'Also check the docs.', { steer: true })],
    ['a cron delivery', row('inject', '[Cron notification from "job"] ping', { injectKind: 'cron' })],
  ])('the next turn opened by %s gets its own block', (_label, opener) => {
    const msgs = [...askedTurn(), opener, tool('next step'), row('assistant', LATER, STATS)]
    const { container } = render(<TurnBlock turn={blockWith(msgs, ANSWER)} renderItem={renderItem} collapseAll />)
    expect(folded(container, ANSWER)).toBe(false)
  })

  it('a steer typed mid-turn: the answer after it closes its own block', () => {
    const msgs = [
      checkIn(), row('assistant', STEP_NOTE), tool('git push'),
      row('user', 'Also check the docs.', { steer: true }), tool('read docs'),
      row('assistant', ANSWER, STATS),
    ]
    const { container } = render(<TurnBlock turn={blockWith(msgs, ANSWER)} renderItem={renderItem} collapseAll />)
    expect(folded(container, ANSWER)).toBe(false)
  })

  it('a reply a restart cut, carried on by the adopted turn, draws as one open bubble', () => {
    const msgs = [
      checkIn(), row('assistant', STEP_NOTE), tool('git push'),
      row('assistant', 'PR 64 is open and CI is', { carries_on: true, ...STATS }),
      row('assistant', ' green. Should I merge it now, or wait for the review?', { origin: { kind: 'agent' }, ...STATS }),
    ]
    const turn = blockWith(msgs, STEP_NOTE)
    const { container } = render(<TurnBlock turn={turn} renderItem={renderItem} collapseAll />)
    const bubble = Array.from(container.querySelectorAll('[data-content]')).find(n => n.textContent?.includes('PR 64 is open'))
    expect(bubble?.closest('[data-collapsed="true"]') ?? null).toBeNull()
  })

  it('a claude reply stamped reply_end stays open with a turn after it', () => {
    const msgs = [...askedTurn({ ...STATS, reply_end: true }), ...agentStartedTurn()]
    const { container } = render(<TurnBlock turn={blockWith(msgs, ANSWER)} renderItem={renderItem} collapseAll />)
    expect(folded(container, ANSWER)).toBe(false)
  })
})
