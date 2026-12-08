/**
 * Which reply draws a turn's end, as every reader asks it (`drawsItsTurnEnd`,
 * pages/chat/turnEndReply.ts). A reply written wholly inside a thinking block
 * is drawn as its answer when it ends the turn, or when the row that ended it
 * holds only a steering note. Only such a row hands the end up: a turn that
 * ended quiet keeps its plan in a closed reasoning row, and no walk reaches
 * past a row that opens another turn. The bubble of a Bot's chat, search, the
 * option chips and the spoken tail all read the same rule.
 */
import { describe, it, expect, vi, afterEach } from 'vitest'
import { render, cleanup, renderHook } from '@testing-library/react'
import type { ChatMessage } from '../types'
import { defaultMessageRenderers, mergeRenderers, resolveRenderer, type MessageRenderContext } from '../app-sdk/messageRenderers'
import { deriveFollowUpOptions } from '../app-sdk/protocol'
import { createTranscriptRenderers } from '../pages/chat/transcriptRenderers'
import { filterCrewmateChat } from '../components/chat/crewmateBubbles'
import { searchableText } from '../utils/searchableText'
import { announcementTail, useTranscriptAnnouncement, type AnnouncementTail } from '../hooks/useTranscriptAnnouncement'
import { turnEndReplyIndex } from '../pages/chat/turnEndReply'

vi.mock('../components/MarkdownRenderer', () => ({
  default: ({ content }: { content: string }) => <div data-testid="md">{content}</div>,
}))
vi.mock('../hooks/useSmoothStream', () => ({ useSmoothStream: (content: string) => content }))

afterEach(() => cleanup())

const WHOLE = '<thinking>\nThe whole answer.\n</thinking>'
const PLAN = '<thinking>\nFirst I will read the logs, then fix the test.\n</thinking>'
const STATS = { turn_stats: { duration_ms: 1200 } }
const NOTE = '[STEERING steer-a1b2: also check the docs]'

const row = (role: string, content: string, ts: string, meta?: Record<string, unknown>) =>
  ({ role, content, cls: '', ts, ...(meta ? { meta } : {}) }) as unknown as ChatMessage

const ctxOf = (messages: ChatMessage[], index: number): MessageRenderContext => ({
  index, messages, running: false, key: `k${index}`, hideCardOwnedOAuth: false,
  autoDeniedIds: new Set<string>(), wrapper: children => children, row: children => children,
})

/** Draw row `index` of `rows` through the SDK's default list, as the SDK list and a split pane do. */
function drawDefault(rows: ChatMessage[], index: number) {
  const entry = resolveRenderer(rows[index], defaultMessageRenderers)
  return render(<>{entry!.render(rows[index], ctxOf(rows, index))}</>)
}

const ENDS = [
  ['a reloaded chat (the stamp)', STATS],
  ['a turn that ended live (the store\'s mark)', { turnEnded: true }],
] as const

describe('a turn that ended quiet hands nothing up', () => {
  it.each([
    ['the invisible character a quiet turn ends on', '\u200b'],
    ['an empty row', ''],
    ['a row of markdown marks only', '---'],
  ])('keeps a thinking-block step a closed reasoning row above %s', (_label, endText) => {
    const turn = [
      row('nudge', '[auto-nudge cycle 3]', '1'),
      row('assistant', PLAN, '2'),
      row('tool', '🔧 read_file', '3'),
      row('tool', '✅ read_file', '4'),
      row('assistant', endText, '5', STATS),
    ]
    const drawn = drawDefault(turn, 1)
    expect(drawn.getByTestId('md').textContent).toBe('')
    expect(drawn.getByRole('button', { name: 'Expand model reasoning' })).toBeInTheDocument()
    // The fold's pin reads the same rule: the end row keeps the end.
    expect(turnEndReplyIndex(turn, 4)).toBe(4)
  })

  it('stops at a row that opens a turn nobody typed: an earlier turn\'s step is not promoted by a later turn\'s end', () => {
    const rows = [
      row('user', 'go', '1'),
      row('assistant', PLAN, '2'),
      row('nudge', '[auto-nudge cycle 4]', '3'),
      row('tool', '🔧 check', '4'),
      row('assistant', NOTE, '5', STATS),
    ]
    const drawn = drawDefault(rows, 1)
    expect(drawn.getByTestId('md').textContent).toBe('')
    expect(drawn.getByRole('button', { name: 'Expand model reasoning' })).toBeInTheDocument()
    expect(turnEndReplyIndex(rows, 4)).toBe(-1)
  })
})

describe('in a Bot\'s chat, whose drawn list has no note-only row', () => {
  it.each(ENDS)('draws a whole-block answer above a steering-note-only end row as the reply: %s', (_label, endMeta) => {
    const transcript = [row('user', 'go', '1'), row('assistant', WHOLE, '2'), row('assistant', NOTE, '3', endMeta)]
    const drawnList = filterCrewmateChat(transcript)
    // The list this chat really gets: the note-only row is filtered out.
    expect(drawnList).toEqual([transcript[0], transcript[1]])
    const renderers = mergeRenderers(createTranscriptRenderers({ slot: 'member-radar', crewmate: { name: 'Radar' }, crewmateTranscript: () => transcript }))
    const entry = resolveRenderer(transcript[1], renderers)
    const drawn = render(<>{entry!.render(transcript[1], ctxOf(drawnList, 1))}</>)
    expect(drawn.getByTestId('md').textContent).toBe('The whole answer.')
    expect(drawn.queryByRole('button', { name: 'Expand model reasoning' })).toBeNull()
  })
})

describe('search, the option chips and the spoken tail read the answer the bubble draws', () => {
  const OFFER = '<thinking>\nThe whole answer.\n\n[OPTIONS: Ship it | Hold it]\n</thinking>'

  it.each(ENDS)('search finds the answer\'s words: %s', (_label, endMeta) => {
    const rows = [row('user', 'go', '1'), row('assistant', WHOLE, '2'), row('assistant', NOTE, '3', endMeta)]
    expect(searchableText(rows[1], rows, 1)).toBe('The whole answer.')
  })

  it.each(ENDS)('the chips offer the answer\'s options: %s', (_label, endMeta) => {
    const rows = [row('user', 'go', '1'), row('assistant', OFFER, '2'), row('assistant', NOTE, '3', endMeta)]
    expect(deriveFollowUpOptions(rows, false).followUpOptions).toEqual(['Ship it', 'Hold it'])
  })

  it('the spoken tail is the answer, once the note-only row ends the turn live', () => {
    const live: AnnouncementTail = { role: 'streaming', content: WHOLE, meta: { clientTs: 'c1' } }
    const { result, rerender } = renderHook(
      ({ msg, streaming }: { msg: AnnouncementTail | undefined; streaming: boolean }) =>
        useTranscriptAnnouncement(msg, streaming, undefined, 's1', undefined, 0, { speaker: 'You', own: true }, true).announcement,
      { initialProps: { msg: live, streaming: true } },
    )
    const rows = [
      row('user', 'go', '1'),
      { ...row('assistant', WHOLE, '2'), meta: { clientTs: 'c1' } } as ChatMessage,
      row('assistant', NOTE, '3', { turnEnded: true }),
    ]
    rerender({ msg: announcementTail(rows), streaming: false })
    expect(result.current).toBe('Kiro Crew: The whole answer.')
  })
})
