import { describe, it, expect, vi } from 'vitest'
import { render, screen, fireEvent, act } from '@testing-library/react'
import AssistantMessage from '../pages/chat/AssistantMessage'
import { extractInlineThinking } from '../app-sdk/protocol/inlineThinking'
import { deriveFollowUpOptions, type ChatMessage } from '../app-sdk/protocol'
import { assistantSpokenSource } from '../hooks/useTranscriptAnnouncement'
import { defaultMessageRenderers, resolveRenderer, type MessageRenderContext } from '../app-sdk/messageRenderers'
import { searchableText } from '../utils/searchableText'
import { createTestStore, renderWithProviders } from './helpers'

vi.mock('../components/MarkdownRenderer', () => ({
  default: ({ content }: { content: string }) => <div data-testid="md">{content}</div>,
}))
vi.mock('../hooks/useSmoothStream', () => ({ useSmoothStream: (content: string) => content }))
vi.mock('../utils/clipboard', () => ({
  copyToClipboard: vi.fn().mockResolvedValue(true),
  copyRichToClipboard: vi.fn().mockResolvedValue(true),
}))
import { copyToClipboard } from '../utils/clipboard'

const SCRATCH = 'The user wants <ul><li>one</li></ul> and **two**.'
const REPLY = `<thinking>\n${SCRATCH}\n</thinking>\n\nHere is the answer.`

// A model with no separate reasoning stream writes `<thinking>` into the reply
// text itself (#30567). The bubble must show the answer, and the reasoning only
// behind the collapsed row the streamed kind uses.
describe('AssistantMessage inline <thinking>', () => {
  it('draws the reasoning row and keeps the block out of the bubble', () => {
    render(<AssistantMessage content={REPLY} isStreaming={false} slotRunning={false} />)
    expect(screen.getByTestId('md').textContent).toBe('Here is the answer.')
    const toggle = screen.getByRole('button', { name: 'Expand model reasoning' })
    expect(toggle).toHaveAttribute('aria-expanded', 'false')
    fireEvent.click(toggle)
    expect(screen.getByTestId('thinking-body').textContent).toBe(SCRATCH)
  })

  it('copies the answer without the scratchpad', async () => {
    render(<AssistantMessage content={REPLY} isStreaming={false} slotRunning={false} onQuoteMessage={() => {}} />)
    fireEvent.click(screen.getByRole('button', { name: 'Copy' }))
    await act(async () => {})
    expect(copyToClipboard).toHaveBeenCalledWith('Here is the answer.')
  })

  it('hides a block still streaming, before its closer arrives', () => {
    render(<AssistantMessage content={'<thinking>\nhalf a tho'} isStreaming slotRunning />)
    expect(screen.getByTestId('md').textContent).toBe('')
  })

  it('reads the answer aloud without the scratchpad', () => {
    const onSpeak = vi.fn()
    renderWithProviders(
      <AssistantMessage content={REPLY} isStreaming={false} slotRunning={false} onSpeak={onSpeak} />,
      { store: createTestStore() },
    )
    fireEvent.pointerDown(screen.getByTitle('More actions'), { button: 0, ctrlKey: false, pointerType: 'mouse' })
    fireEvent.click(screen.getByTestId('speak-message'))
    expect(onSpeak).toHaveBeenCalledWith('Here is the answer.')
  })

  it('offers no chips for a marker that sits inside the block', () => {
    const msgs = [
      { role: 'user', content: 'go', ts: 1 },
      { role: 'assistant', content: '<thinking>\nI could end with [OPTIONS: A | B]\n</thinking>\nDone.', ts: 2 },
    ] as ChatMessage[]
    expect(deriveFollowUpOptions(msgs, false).followUpOptions).toEqual([])
  })

  it('draws no row for a reply without one', () => {
    render(<AssistantMessage content="Plain answer." isStreaming={false} slotRunning={false} />)
    expect(screen.queryByRole('button', { name: 'Expand model reasoning' })).toBeNull()
    expect(screen.getByTestId('md').textContent).toBe('Plain answer.')
  })
})

// A model that writes its WHOLE answer inside the block leaves nothing outside
// it. Split as reasoning, the bubble is empty and the answer sits in a row that
// starts closed, so the row that ENDED the turn draws the block as the reply.
// A step row (the text flushed before a tool call) is the model's plan, not
// its answer, so it keeps the split.
describe('AssistantMessage, an answer written wholly inside <thinking>', () => {
  const WHOLE = '<thinking>\nThe whole answer.\n</thinking>'
  const STATS = { turn_stats: { duration_ms: 1200 } }

  it('draws the block as the reply on the turn-end row, with no reasoning row', () => {
    render(<AssistantMessage content={WHOLE} isStreaming={false} slotRunning={false} turnEnd />)
    expect(screen.getByTestId('md').textContent).toBe('The whole answer.')
    expect(screen.queryByRole('button', { name: 'Expand model reasoning' })).toBeNull()
  })

  it('draws it as the reply when only a marker sits outside the block', () => {
    render(<AssistantMessage content={`${WHOLE}\n[OPTIONS: Yes | No]`} isStreaming={false} slotRunning={false} turnEnd />)
    expect(screen.getByTestId('md').textContent).toBe('The whole answer.')
    expect(screen.queryByRole('button', { name: 'Expand model reasoning' })).toBeNull()
  })

  it('keeps the row on a row that did not end the turn', () => {
    render(<AssistantMessage content={WHOLE} isStreaming={false} slotRunning={false} />)
    expect(screen.getByTestId('md').textContent).toBe('')
    expect(screen.getByRole('button', { name: 'Expand model reasoning' })).toBeInTheDocument()
  })

  it('keeps the row while the reply is still streaming', () => {
    render(<AssistantMessage content={WHOLE} isStreaming slotRunning turnEnd />)
    expect(screen.getByTestId('md').textContent).toBe('')
    expect(screen.getByRole('button', { name: 'Expand model reasoning' })).toBeInTheDocument()
  })

  it('in one turn with a tool row between, draws only the turn-end row\'s block as the reply', () => {
    const turn = [
      { role: 'user', content: 'go', cls: '', ts: '1' },
      { role: 'assistant', content: '<thinking>\nI will read the file first.\n</thinking>', cls: '', ts: '2' },
      { role: 'tool', content: 'Read notes.md', cls: '', ts: '3' },
      { role: 'assistant', content: WHOLE, cls: '', ts: '4', meta: STATS },
    ] as unknown as ChatMessage[]
    const ctx: MessageRenderContext = {
      index: 0, messages: turn, running: false, key: 'k', hideCardOwnedOAuth: false,
      autoDeniedIds: new Set<string>(), wrapper: children => children, row: children => children,
    }
    const drawRow = (i: number) => {
      const entry = resolveRenderer(turn[i], defaultMessageRenderers)
      expect(entry?.id).toBe('assistant')
      return render(<>{entry!.render(turn[i], { ...ctx, index: i })}</>)
    }
    const step = drawRow(1)
    expect(step.getByTestId('md').textContent).toBe('')
    expect(step.getByRole('button', { name: 'Expand model reasoning' })).toBeInTheDocument()
    step.unmount()
    const end = drawRow(3)
    expect(end.getByTestId('md').textContent).toBe('The whole answer.')
    expect(end.queryByRole('button', { name: 'Expand model reasoning' })).toBeNull()
  })

  it('offers the chips of a marker the turn-end answer ends on, and none from a step row', () => {
    const body = '<thinking>\nPick one.\n[OPTIONS: A | B]\n</thinking>'
    const msgs = [
      { role: 'user', content: 'go', ts: 1 },
      { role: 'assistant', content: body, ts: 2, meta: STATS },
    ] as ChatMessage[]
    expect(deriveFollowUpOptions(msgs, false).followUpOptions).toEqual(['A', 'B'])
    const step = [msgs[0], { role: 'assistant', content: body, ts: 2 }] as ChatMessage[]
    expect(deriveFollowUpOptions(step, false).followUpOptions).toEqual([])
  })

  it('draws the row a live turn ended on as the reply before the refresh brings its stats', () => {
    // The store marks it when the turn ends (`meta.turnEnded`); the server's
    // `turn_stats` come only with the slot refresh.
    const LIVE = { turnEnded: true }
    const turn = [
      { role: 'user', content: 'go', cls: '', ts: '1' },
      { role: 'assistant', content: WHOLE, cls: '', meta: LIVE },
    ] as unknown as ChatMessage[]
    const ctx: MessageRenderContext = {
      index: 1, messages: turn, running: false, key: 'k', hideCardOwnedOAuth: false,
      autoDeniedIds: new Set<string>(), wrapper: children => children, row: children => children,
    }
    const entry = resolveRenderer(turn[1], defaultMessageRenderers)
    const drawn = render(<>{entry!.render(turn[1], ctx)}</>)
    expect(drawn.getByTestId('md').textContent).toBe('The whole answer.')
    expect(drawn.queryByRole('button', { name: 'Expand model reasoning' })).toBeNull()
    expect(searchableText(turn[1])).toBe('The whole answer.')
    const offer = [turn[0], { role: 'assistant', content: '<thinking>\nPick one.\n[OPTIONS: A | B]\n</thinking>', meta: LIVE }] as unknown as ChatMessage[]
    expect(deriveFollowUpOptions(offer, false).followUpOptions).toEqual(['A', 'B'])
  })

  // The runner stamps the turn's last reply, and the store marks it live, so a
  // reply that is only a steering note takes the end and draws no words: the
  // whole-block answer above it is what the turn ended on.
  it.each([
    ['a reloaded chat (the stamp)', STATS],
    ['a turn that ended live (the store\'s mark)', { turnEnded: true }],
  ])('draws a whole-block answer as the reply above a turn-end row that holds only a steering note: %s', (_label, endMeta) => {
    const turn = [
      { role: 'user', content: 'go', cls: '', ts: '1' },
      { role: 'assistant', content: WHOLE, cls: '', ts: '2' },
      { role: 'assistant', content: '[STEERING steer-a1b2: also check the docs]', cls: '', ts: '3', meta: endMeta },
    ] as unknown as ChatMessage[]
    const ctx: MessageRenderContext = {
      index: 1, messages: turn, running: false, key: 'k', hideCardOwnedOAuth: false,
      autoDeniedIds: new Set<string>(), wrapper: children => children, row: children => children,
    }
    const entry = resolveRenderer(turn[1], defaultMessageRenderers)
    const drawn = render(<>{entry!.render(turn[1], ctx)}</>)
    expect(drawn.getByTestId('md').textContent).toBe('The whole answer.')
    expect(drawn.queryByRole('button', { name: 'Expand model reasoning' })).toBeNull()
  })

  it('keeps the block in its reasoning row when the row the turn ended on has words of its own', () => {
    const turn = [
      { role: 'user', content: 'go', cls: '', ts: '1' },
      { role: 'assistant', content: WHOLE, cls: '', ts: '2' },
      { role: 'assistant', content: 'Done: the docs are checked too.', cls: '', ts: '3', meta: STATS },
    ] as unknown as ChatMessage[]
    const ctx: MessageRenderContext = {
      index: 1, messages: turn, running: false, key: 'k', hideCardOwnedOAuth: false,
      autoDeniedIds: new Set<string>(), wrapper: children => children, row: children => children,
    }
    const drawn = render(<>{resolveRenderer(turn[1], defaultMessageRenderers)!.render(turn[1], ctx)}</>)
    expect(drawn.getByTestId('md').textContent).toBe('')
    expect(drawn.getByRole('button', { name: 'Expand model reasoning' })).toBeInTheDocument()
  })

  it('searches the drawn answer of the turn-end row, and not a step row\'s plan', () => {
    expect(searchableText({ role: 'assistant', content: WHOLE, cls: '', meta: STATS } as unknown as ChatMessage)).toBe('The whole answer.')
    expect(searchableText({ role: 'assistant', content: WHOLE, cls: '' } as unknown as ChatMessage)).toBe('')
  })
})

describe('extractInlineThinking', () => {
  it('returns text with no block unchanged', () => {
    const t = 'Hello\n\n  world  '
    expect(extractInlineThinking(t)).toEqual({ cleaned: t, thinking: '' })
  })

  it('splits a leading block and the namespaced spelling', () => {
    expect(extractInlineThinking('<thinking>plan</thinking>\nAnswer')).toEqual({ cleaned: 'Answer', thinking: 'plan' })
    const ns = ['antml', 'thinking'].join(':')
    expect(extractInlineThinking(`<${ns}>plan</${ns}>\nAnswer`)).toEqual({ cleaned: 'Answer', thinking: 'plan' })
  })

  it('joins several blocks and closes the gap each leaves', () => {
    const r = extractInlineThinking('<thinking>a</thinking>\n\nOne.\n\n<thinking>b</thinking>\n\nTwo.')
    expect(r.thinking).toBe('a\n\nb')
    expect(r.cleaned).toBe('One.\n\nTwo.')
    expect(extractInlineThinking('<thinking>a</thinking>\n<thinking>b</thinking>\nThree.')).toEqual({ cleaned: 'Three.', thinking: 'a\n\nb' })
  })

  it('leaves a tag mentioned in prose or inline code', () => {
    const t = 'Wrap it in `<thinking>x</thinking>` tags, or write <thinking>y</thinking> inline.'
    expect(extractInlineThinking(t)).toEqual({ cleaned: t, thinking: '' })
  })

  it('leaves an example inside a fenced code block', () => {
    const t = 'Example:\n\n```xml\n<thinking>\nstep one\n</thinking>\n```\n'
    expect(extractInlineThinking(t)).toEqual({ cleaned: t, thinking: '' })
  })

  it('still splits a real block after a closed fence', () => {
    const t = '```\ncode\n```\n<thinking>why</thinking>\nDone.'
    expect(extractInlineThinking(t)).toEqual({ cleaned: '```\ncode\n```\nDone.', thinking: 'why' })
  })

  it('keeps the answer\'s own blank lines and indentation byte for byte', () => {
    const code = '```python\nimport os\n\n\ndef f():\n    pass\n```'
    expect(extractInlineThinking(`<thinking>plan</thinking>\n${code}`).cleaned).toBe(code)
    expect(extractInlineThinking('<thinking>plan</thinking>\n\n    indented code\nprose').cleaned).toBe('    indented code\nprose')
  })

  it('leaves an opener indented four spaces, which is code', () => {
    const t = '- Example:\n    ```xml\n    <thinking>\n    x\n    </thinking>\n    ```'
    expect(extractInlineThinking(t)).toEqual({ cleaned: t, thinking: '' })
    const four = 'Intro\n\n    <thinking>x</thinking>\nafter'
    expect(extractInlineThinking(four)).toEqual({ cleaned: four, thinking: '' })
  })

  it('splits an opener after up to three spaces, and leaves one after a tab', () => {
    expect(extractInlineThinking('   <thinking>x</thinking>\nAnswer')).toEqual({ cleaned: 'Answer', thinking: 'x' })
    const tab = '\t<thinking>x</thinking>\nAnswer'
    expect(extractInlineThinking(tab)).toEqual({ cleaned: tab, thinking: '' })
  })

  it('reads text after a closer on its line as answer, not as a new line start', () => {
    const r = extractInlineThinking('<thinking>a</thinking> then <thinking>b</thinking>\nEnd')
    expect(r).toEqual({ cleaned: ' then <thinking>b</thinking>\nEnd', thinking: 'a' })
  })

  it('ignores a fence-like line inside the block when tracking later fences', () => {
    const t = '<thinking>\n```\n</thinking>\nAnswer\n<thinking>z</thinking>\nEnd'
    expect(extractInlineThinking(t)).toEqual({ cleaned: 'Answer\nEnd', thinking: '```\n\nz' })
  })

  it('keeps an unclosed opener in a finished reply, and hides it while streaming', () => {
    const t = 'Answer first.\n<thinking>never closed'
    expect(extractInlineThinking(t)).toEqual({ cleaned: t, thinking: '' })
    expect(extractInlineThinking(t, { hidePartial: true })).toEqual({ cleaned: 'Answer first.\n', thinking: 'never closed' })
  })

  it('gives a turn-end reply with nothing outside its blocks the blocks as the answer', () => {
    const whole = { wholeIsAnswer: true }
    expect(extractInlineThinking('<thinking>\nThe answer.\n</thinking>\n\n', whole)).toEqual({ cleaned: 'The answer.', thinking: '' })
    expect(extractInlineThinking('<thinking>a</thinking>\n<thinking>b</thinking>', whole)).toEqual({ cleaned: 'a\n\nb', thinking: '' })
  })

  it('never promotes the block by default, which is how a step row is read', () => {
    expect(extractInlineThinking('<thinking>\nThe plan.\n</thinking>\n\n')).toEqual({ cleaned: '', thinking: 'The plan.' })
    expect(extractInlineThinking('<thinking>plan</thinking>\n[OPTIONS: A | B]')).toEqual({ cleaned: '[OPTIONS: A | B]', thinking: 'plan' })
  })

  it('counts a lone marker outside the blocks as nothing, and keeps it after the answer', () => {
    const whole = { wholeIsAnswer: true }
    expect(extractInlineThinking('<thinking>ans</thinking>\n[OPTIONS: A | B]', whole)).toEqual({ cleaned: 'ans\n\n[OPTIONS: A | B]', thinking: '' })
    expect(extractInlineThinking('<thinking>ans</thinking>\n<!-- keep-visible -->', whole)).toEqual({ cleaned: 'ans\n\n<!-- keep-visible -->', thinking: '' })
  })

  it('keeps the split while streaming, and for an empty block', () => {
    expect(extractInlineThinking('<thinking>plan</thinking>', { hidePartial: true, wholeIsAnswer: true })).toEqual({ cleaned: '', thinking: 'plan' })
    expect(extractInlineThinking('<thinking></thinking>', { wholeIsAnswer: true })).toEqual({ cleaned: '', thinking: '' })
  })

  it('speaks the answer of a turn-end reply written wholly inside the block, and nothing of a step row', () => {
    expect(assistantSpokenSource('<thinking>\nThe answer.\n</thinking>', true)).toBe('The answer.')
    expect(assistantSpokenSource('<thinking>\nThe plan.\n</thinking>')).toBe('')
  })
})
