/**
 * What the gateway copies into this chat from a linked chat (a `notice` row of
 * kind `seat_answer`, the answer, or `seat_pointer`, the line saying the linked
 * chat waits on a card, an approval or an error) is never folded away with the
 * rows around it: it is what the person reads here. Only a notice of those
 * kinds is kept out; a row of another role naming the same kind, and a notice
 * of another kind, fold as before.
 */
import { describe, it, expect } from 'vitest'
import { render, screen } from '@testing-library/react'
import type { ReactNode } from 'react'
import TurnBlock from '../pages/chat/TurnBlock'
import { groupDisplayItems, applyRunningState } from '../pages/chat/groupDisplayItems'
import type { TurnItem } from '../pages/chat/types'
import type { ChatMessage } from '../types'

const renderTurnItem = (it: TurnItem): ReactNode => (
  it.kind === 'single'
    ? <div key={`m${it.msg.ts}`} data-testid={`row-${it.msg.role}`}>{it.msg.content}</div>
    : <div key={`g${it.startIdx}`} data-testid="row-group" />
)

let seq = 0
const tool = (): ChatMessage => ({ role: 'tool', content: '🔧 Running: read_file', ts: `${++seq}` })
const answer = (): ChatMessage => ({
  role: 'assistant', content: 'Here is the summary of what the run found, with the next step at the end.', ts: `${++seq}`,
})
const row = (role: string, kind: string, content: string): ChatMessage => ({
  role, content, cls: 'msg msg-info', ts: `${++seq}`, meta: { kind },
})

function collapsed(middle: ChatMessage) {
  seq = 0
  const messages: ChatMessage[] = [
    { role: 'user', content: 'how did the run go?', ts: `${++seq}` },
    tool(), middle, tool(), answer(),
  ]
  const turn = applyRunningState(groupDisplayItems(messages), false).find(i => i.kind === 'turn')
  expect(turn).toBeTruthy()
  return render(<TurnBlock turn={turn as never} renderItem={renderTurnItem} collapseAll disclosureKey="t" />)
}

describe.each(['seat_answer', 'seat_pointer'])('a collapsed turn holding a %s notice', kind => {
  it('keeps the notice in view, outside the fold', () => {
    const { container } = collapsed(row('notice', kind, 'The copied line.'))
    const copy = screen.getByTestId('row-notice')
    expect(copy.textContent).toBe('The copied line.')
    expect(copy.closest('[data-collapsed="true"]')).toBeNull()
    // The two tool rows fold around it.
    expect(container.querySelectorAll('[data-collapsed="true"]')).toHaveLength(2)
    expect(screen.queryAllByTestId('row-tool')).toHaveLength(0)
  })

  it('does not take a row of another role that names the kind for a copy', () => {
    seq = 0
    // A user row opens its own turn in the grouping, so the turn is built by
    // hand to put one among the folded rows.
    const items: TurnItem[] = [
      { kind: 'single', msg: tool(), idx: 0 },
      { kind: 'single', msg: row('user', kind, 'not a copy'), idx: 1 },
      { kind: 'single', msg: tool(), idx: 2 },
      { kind: 'single', msg: answer(), idx: 3 },
    ]
    const { container } = render(
      <TurnBlock turn={{ kind: 'turn', items, complete: true } as never} renderItem={renderTurnItem} collapseAll disclosureKey="t" />,
    )
    // A folded row stays mounted, inside its folded wrapper.
    expect(screen.getByTestId('row-user').closest('[data-collapsed="true"]')).not.toBeNull()
    expect(container.querySelectorAll('[data-collapsed="true"]')).toHaveLength(3)
  })
})

describe('a collapsed turn holding a notice of another kind', () => {
  it('folds it as before', () => {
    const { container } = collapsed(row('notice', 'some_other_notice', 'Something happened.'))
    expect(screen.getByTestId('row-notice').closest('[data-collapsed="true"]')).not.toBeNull()
    expect(container.querySelectorAll('[data-collapsed="true"]')).toHaveLength(3)
  })
})
