/**
 * A seat's answer the gateway copied into its front (a `notice` row of kind
 * `seat_answer`) draws as a reply in the front: the same markdown, its
 * `[OPTIONS:]` line left out, and one line under it naming the seat by its
 * current title. It offers nothing that would run the front's own agent and no
 * stats of a turn it did not run. The row stays a notice, so in an ordinary
 * front (the owner's line, the delivery notice, then the copy or a pointer
 * line) nothing folds.
 */
import { describe, it, expect } from 'vitest'
import { screen, within } from '@testing-library/react'
import type { ChatMessage } from '../types'
import { mergeRenderers, resolveRenderer, type MessageRenderContext } from '../app-sdk/messageRenderers'
import ChatMessageList from '../app-sdk/ChatMessageList'
import { createTranscriptRenderers } from '../pages/chat/transcriptRenderers'
import { renderWithProviders } from './helpers'

const SEAT = 'chat-2-a1b2c3'
const ANSWER = [
  'The export is ready. Two things to check first:',
  '',
  '1. **Task 3** has no owner yet.',
  '2. Two rows are empty.',
  '',
  '| Task | Rows | State |',
  '|---|---|---|',
  '| Task 3 | 41 | ready |',
  '| Task 4 | 0 | empty |',
  '',
  '```sh',
  'sample-export --task 3',
  '```',
  '',
  'Shall I send it?',
  '[OPTIONS: Send Task 3 today | Remove the empty rows first]',
].join('\n')

const copy = (content = ANSWER, seat: unknown = SEAT, ts = '2026-12-03T14:00:05Z'): ChatMessage => ({
  role: 'notice', content, cls: 'msg msg-info', ts, meta: { kind: 'seat_answer', seat, mid: `m-${ts}` },
})

const ctx = (messages: ChatMessage[], index: number): MessageRenderContext => ({
  index,
  messages,
  running: false,
  key: `k${index}`,
  hideCardOwnedOAuth: false,
  autoDeniedIds: new Set<string>(),
  wrapper: (children: React.ReactNode) => <div data-testid="reply-row">{children}</div>,
  row: (children: React.ReactNode) => <div data-testid="card-row">{children}</div>,
})

function draw(m: ChatMessage, titles: Map<string, string>) {
  const registry = mergeRenderers(createTranscriptRenderers({ slot: 'chat-1', sessions: titles, activeSession: 'chat-1', onSessionOpen: () => {} }))
  const entry = resolveRenderer(m, registry)
  return renderWithProviders(<>{entry?.render(m, ctx([m], 0))}</>)
}

describe('a seat_answer notice in the dashboard row set', () => {
  it('draws as a reply with its markdown, the table and the code block, and no OPTIONS line', async () => {
    const { container } = draw(copy(), new Map([[SEAT, 'Release board']]))
    const reply = container.querySelector('[data-role="assistant"]')
    expect(reply).not.toBeNull()
    expect(screen.queryByTestId('notice-card')).toBeNull()
    expect(screen.getByTestId('reply-row')).toContainElement(reply as HTMLElement)
    const table = within(reply as HTMLElement).getByRole('table')
    expect(within(table).getByText('Task 4')).toBeInTheDocument()
    expect(reply!.querySelector('ol li strong')?.textContent).toBe('Task 3')
    expect(await within(reply as HTMLElement).findByText('sample-export --task 3', { exact: false })).toBeInTheDocument()
    expect(reply!.textContent).not.toContain('[OPTIONS:')
    expect(reply!.textContent).not.toContain('Send Task 3 today')
  })

  it('names the seat by its title in the footer line, and in the offscreen heading', () => {
    draw(copy(), new Map([[SEAT, 'Release board']]))
    const mark = screen.getByTestId('copied-from')
    expect(mark.textContent).toBe('From the chat "Release board"')
    expect(mark).toHaveAttribute('title', 'From the chat "Release board"')
    expect(mark.querySelector('svg')).toHaveAttribute('aria-hidden', 'true')
    expect(mark.querySelector('a, button')).toBeNull()
    expect(screen.getByRole('heading', { level: 2 }).textContent).toBe('Release board')
  })

  it('reads the title at draw time, so a renamed seat shows its new name', () => {
    const m = copy()
    draw(m, new Map([[SEAT, 'Release board']])).unmount()
    draw(m, new Map([[SEAT, 'Release board (renamed)']]))
    expect(screen.getByTestId('copied-from').textContent).toBe('From the chat "Release board (renamed)"')
  })

  it.each([
    ['a seat no longer listed', SEAT],
    ['no seat key on the row', undefined],
  ])('falls back to the existing words for %s', (_name, seat) => {
    draw(copy(ANSWER, seat), new Map([['chat-9', 'Other']]))
    expect(screen.getByTestId('copied-from').textContent).toBe('From another chat')
  })

  it('offers no Regenerate, fork, versions or thread, and no turn stats', () => {
    draw(copy(), new Map([[SEAT, 'Release board']]))
    expect(screen.queryByRole('button', { name: 'Regenerate response' })).toBeNull()
    expect(screen.queryByTestId('fork-from-here')).toBeNull()
    expect(screen.queryByTestId('reply-in-thread')).toBeNull()
    expect(screen.queryByRole('button', { name: 'Previous version' })).toBeNull()
    expect(screen.queryByTestId('turn-stats')).toBeNull()
    expect(screen.getByRole('button', { name: 'Copy' })).toBeInTheDocument()
  })

  it('keeps a long title on one line: cut by the line, whole in the title', () => {
    const long = 'Release board for the spring catalogue export and the two empty rows found in it on Tuesday'
    draw(copy(), new Map([[SEAT, long]]))
    const mark = screen.getByTestId('copied-from')
    expect(mark).toHaveClass('min-w-0')
    const words = mark.querySelector('span')
    expect(words).toHaveClass('truncate', 'min-w-0')
    expect(words?.textContent).toBe(`From the chat "${long}"`)
    expect(mark).toHaveAttribute('title', `From the chat "${long}"`)
  })
})

describe('an ordinary front: the owner\'s line, the delivery notice, then the copy or a pointer line', () => {
  const t = (s: number) => `2026-12-03T14:00:${String(s).padStart(2, '0')}Z`
  const line = (content: string, s: number): ChatMessage => ({ role: 'user', content, cls: '', ts: t(s) })
  const notice = (content: string, s: number, kind?: string): ChatMessage => ({
    role: 'notice', content, cls: 'msg msg-info', ts: t(s), ...(kind ? { meta: { kind, seat: SEAT } } : {}),
  })
  const rows: ChatMessage[] = [
    line('How many rows does Task 3 have?', 1),
    notice('Sent to the chat "Release board". A turn started there for it.', 2),
    copy('Task 3 has 41 rows, all ready to send.', SEAT, t(3)),
    line('Run the sample export for Task 3 again, into a new file.', 4),
    notice('Sent to the chat "Release board". A turn started there for it.', 5),
    notice('The chat "Release board" waits on a tool approval. Open that chat to decide it.', 6, 'seat_pointer'),
  ]

  it('folds nothing, and draws the copy as a reply between two notice cards', () => {
    const renderers = createTranscriptRenderers({ sessions: new Map([[SEAT, 'Release board']]) })
    const { container } = renderWithProviders(<ChatMessageList messages={rows} running={false} renderers={renderers} collapseAllSteps />)
    expect(container.querySelector('[data-collapsed="true"]')).toBeNull()
    const cards = screen.getAllByTestId('notice-card-text').map(n => n.textContent)
    expect(cards).toEqual([
      'Sent to the chat "Release board". A turn started there for it.',
      'Sent to the chat "Release board". A turn started there for it.',
      'The chat "Release board" waits on a tool approval. Open that chat to decide it.',
    ])
    const replies = container.querySelectorAll('[data-role="assistant"]')
    expect(replies).toHaveLength(1)
    expect(replies[0].textContent).toContain('Task 3 has 41 rows, all ready to send.')
    expect(within(replies[0] as HTMLElement).getByTestId('copied-from').textContent).toBe('From the chat "Release board"')
  })
})
