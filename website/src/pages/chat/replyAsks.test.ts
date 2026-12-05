/**
 * The one rule for "does this reply carry something to find again"
 * (`replyAsks.ts`): a label opening a line, outside code and quotes, or the
 * choices of an `[OPTIONS:]` line.
 */
import { describe, expect, it } from 'vitest'
import type { ChatMessage } from '../../types'
import { carriesFindableAsk, hasLabelLine } from './replyAsks'

const said = (content: string, role = 'assistant', meta?: Record<string, unknown>): ChatMessage =>
  ({ role, content, cls: '', ts: 't', ...(meta ? { meta } : {}) } as ChatMessage)

describe('a label line', () => {
  it.each([
    '[R4] The plan',
    '[Q12c] Ship it?',
    '   [R1] three spaces in',
    '- [Q5a] in a list',
    '3. [R7] in a numbered list',
    '## [R2] a heading',
    '**[Q1a] bold**',
    '- **[R3]** list and bold',
    'first line\n\n[R8] a later line',
  ])('opens a line: %j', (text) => {
    expect(hasLabelLine(text)).toBe(true)
  })

  it.each([
    'mentions [R4] mid-line',
    '    [R4] four spaces is code',
    '[R4](https://example.invalid) a link',
    '> [Q1a] a quote',
    '```\n[R4] inside a fence\n```',
    '~~~~\n[Q2a] inside\n~~~\n[R5] still inside: the fence closes on four or more\n',
    '[Q1] a question label needs its letter',
    '[r4] lower case',
    '[RX] no number',
  ])('does not: %j', (text) => {
    expect(hasLabelLine(text)).toBe(false)
  })

  it('a label after a fence that closed counts', () => {
    expect(hasLabelLine('```\ncode\n```\n[R6] after it')).toBe(true)
  })
})

describe('a reply that carries an ask', () => {
  it('an agent reply with a label, or whose [OPTIONS:] line draws choices', () => {
    expect(carriesFindableAsk(said('[Q3a] Restart the job?'))).toBe(true)
    expect(carriesFindableAsk(said('Which one?\n[OPTIONS: Ship it | Wait]'))).toBe(true)
    expect(carriesFindableAsk(said('Nothing to choose.\n[OPTIONS:]'))).toBe(false)
    expect(carriesFindableAsk(said('All quiet.'))).toBe(false)
  })

  it('never a row that is not the agent\'s reply, nor a system notice', () => {
    expect(carriesFindableAsk(said('[R4] typed by the person', 'user'))).toBe(false)
    expect(carriesFindableAsk(said('[R4] a wake', 'nudge'))).toBe(false)
    expect(carriesFindableAsk(said('[R4] compacted', 'assistant', { kind: 'compaction' }))).toBe(false)
  })
})

describe('the gateway\'s fence rules, rule for rule', () => {
  it.each([
    ['a fence indented with a tab closes', '```\ncode\n\t```\n[Q1a] Pick?', true],
    ['a fence line with words after it does not close', '```\n``` python\n[Q1a] still code\n', false],
    ['a fence after a list marker leaves the rest unread', '- ```\n[Q1a] unread\n', false],
    ['a fence after a quote marker leaves the rest unread', '> ```\n[R2] unread\n', false],
    ['a carriage return breaks a line', 'first\r[R3] second', true],
    ['a line separator breaks a line', 'first\u2028[R3] second', true],
  ])('%s', (_name, text, found) => {
    expect(hasLabelLine(text)).toBe(found)
  })

  it('a workflow result or a sub-agent\'s report is not a reply', () => {
    expect(carriesFindableAsk(said('[R1] the run\'s report', 'assistant', { kind: 'workflow_result' }))).toBe(false)
    const report = ['[Subagent completion event]', 'Agent `0a1b2c3d` (lorem) completed ✅', 'Task: Add the ipsum line', '', '[R1] The dolor change'].join('\n')
    expect(carriesFindableAsk(said(report))).toBe(false)
  })

  it('a fence after four or more spaces leaves the rest unread', () => {
    expect(hasLabelLine('    ```\n[Q1a] unread\n')).toBe(false)
  })
})
