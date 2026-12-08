/**
 * ChatMessageList marks the blocks a person's message opened only when its
 * host passes `personBlocks` (the dashboard's own hosts do), by the same
 * marker the Sessions chat's grouping uses; an app's list, passing nothing,
 * marks none. The reconcile hands back a fresh block when the mark flips.
 */
import { render, screen } from '@testing-library/react'
import type { ChatMessage } from '../types'
import type { TurnItem } from '../pages/chat/types'

// Draws none of the turn's rows, only its mark and its first row's text.
vi.mock('../pages/chat/TurnBlock', () => ({
  default: (props: { turn: { byPerson?: boolean; items: TurnItem[] } }) => {
    const first = props.turn.items[0]
    return <div data-testid="turn" data-by-person={String(props.turn.byPerson === true)} data-first={first?.kind === 'single' ? first.msg.content : 'group'} />
  },
}))
vi.mock('../components/MarkdownRenderer', () => ({
  default: ({ content }: { content: string }) => <span>{content}</span>,
}))

import ChatMessageList from '../app-sdk/ChatMessageList'

let n = 0
const row = (role: string, content: string, meta?: Record<string, unknown>): ChatMessage =>
  ({ role, content, cls: '', ts: `2026-01-01T00:00:${String(++n).padStart(2, '0')}Z`, ...(meta ? { meta } : {}) })
const NOTE = 'Reading the branch state first.'
const AFTER = 'The audit agent found nothing to fix.'
const prompt = row('user', 'Check the release branch.')
const turnRows = [row('assistant', NOTE), row('tool', '🔧 Running: git status'), row('assistant', 'The release branch is ready: every check is green.')]
const completion = () => row('subagent',
  ['[Subagent completion event]', 'Agent `a1b2c3d4` (kirocrew) completed ✅', 'Task: audit', '', 'done'].join('\n'),
  { subagentCompletion: {} })

/** The mark of the block whose first row is `text`. */
const markOf = (text: string) =>
  screen.getAllByTestId('turn').find(t => t.dataset.first === text)?.dataset.byPerson

describe('ChatMessageList personBlocks', () => {
  it('marks no block when the host passes nothing', () => {
    render(<ChatMessageList messages={[prompt, ...turnRows]} running={false} collapseAllSteps />)
    expect(markOf(NOTE)).toBe('false')
  })

  it('marks the block a person\'s message opened, and not one a check-in opened', () => {
    const checkIn = row('nudge', '[auto-nudge cycle 2]')
    const later = [row('assistant', AFTER), row('tool', '🔧 Running: gh pr checks'), row('assistant', 'Every check is still green on the branch.')]
    render(<ChatMessageList messages={[prompt, ...turnRows, checkIn, ...later]} running={false} collapseAllSteps personBlocks />)
    expect(markOf(NOTE)).toBe('true')
    expect(markOf(AFTER)).toBe('false')
  })

  it('marks the block under a check-in\'s sub-agent completion as the check-in\'s', () => {
    const msgs = [row('nudge', '[auto-nudge cycle 2]'), row('tool', '🔧 Running: spawn_run'), completion(),
      row('assistant', AFTER), row('tool', '🔧 Running: git log'), row('assistant', 'Nothing in the log needs a follow-up from the audit.')]
    render(<ChatMessageList messages={msgs} running={false} collapseAllSteps personBlocks />)
    expect(markOf(AFTER)).toBe('false')
  })

  it('hands back a fresh block when the row that opened it changes owner', () => {
    const { rerender } = render(<ChatMessageList messages={[prompt, ...turnRows]} running={false} collapseAllSteps personBlocks />)
    expect(markOf(NOTE)).toBe('true')
    rerender(<ChatMessageList messages={[{ ...prompt, meta: { turnActor: 'cron' } }, ...turnRows]} running={false} collapseAllSteps personBlocks />)
    expect(markOf(NOTE)).toBe('false')
  })
})
