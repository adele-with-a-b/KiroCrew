/**
 * Which reply draws a turn's end, as every reader asks it (`drawsItsTurnEnd`,
 * pages/chat/turnEndReply.ts). A reply written wholly inside a thinking block
 * is drawn as its answer when it ends the turn, or when the row that ended it
 * holds only a steering note. Only such a row hands the end up: a turn that
 * ended quiet keeps its plan in a closed reasoning row, and no walk reaches
 * past a row that opens another turn, and an end row that carries file changes
 * hands nothing up on any surface. The bubble of a Bot's chat, search and the
 * spoken tail read the same rule; the option chips read the row's own end.
 */
import { describe, it, expect, vi, afterEach } from 'vitest'
import { render, cleanup, renderHook } from '@testing-library/react'
import type { ChatMessage } from '../types'
import { defaultMessageRenderers, mergeRenderers, resolveRenderer, type MessageRenderContext } from '../app-sdk/messageRenderers'
import { deriveFollowUpOptions } from '../app-sdk/protocol'
import { createTranscriptRenderers } from '../pages/chat/transcriptRenderers'
import { filterCrewmateChat, isHiddenCrewmateReply } from '../components/chat/crewmateBubbles'
import { searchableText } from '../utils/searchableText'
import { announcementTail, useTranscriptAnnouncement, type AnnouncementTail } from '../hooks/useTranscriptAnnouncement'
import { drawsItsTurnEnd, turnEndReplyIndex } from '../pages/chat/turnEndReply'
import { replyTurnStats } from '../pages/chat/replyFooter'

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

describe('an end row that carries file changes hands nothing up, on every surface', () => {
  const CHANGES = { file_changes: [{ path: '/notes.md', status: 'modified' }] }
  const drawBot = (transcript: ChatMessage[], answer: ChatMessage) => {
    const drawnList = filterCrewmateChat(transcript)
    const renderers = mergeRenderers(createTranscriptRenderers({ slot: 'member-radar', crewmate: { name: 'Radar' }, crewmateTranscript: () => transcript }))
    return render(<>{resolveRenderer(answer, renderers)!.render(answer, ctxOf(drawnList, drawnList.indexOf(answer)))}</>)
  }

  it('in a Bot\'s chat, a quiet end row that wrote a file keeps a thinking-block plan a closed reasoning row, and the plan is not spoken', () => {
    const transcript = [
      row('nudge', '[auto-nudge cycle 3]', '1'),
      row('assistant', PLAN, '2'),
      row('tool', '🔧 write_file', '3'),
      row('assistant', '\u200b', '4', { ...STATS, ...CHANGES }),
    ]
    const drawn = drawBot(transcript, transcript[1])
    expect(drawn.getByTestId('md').textContent).toBe('')
    expect(drawn.getByRole('button', { name: 'Expand model reasoning' })).toBeInTheDocument()
    const tail = announcementTail(filterCrewmateChat(transcript), transcript, isHiddenCrewmateReply)
    expect(tail?.turnEnd).not.toBe(true)
  })

  it('a steering-note-only end row that wrote a file hands nothing up, on the Sessions chat\'s rule and in a Bot\'s chat', () => {
    // Known gap: a steered turn that changed files keeps its answer in the closed reasoning row, as on the base.
    const rows = [
      row('user', 'go', '1'),
      row('assistant', WHOLE, '2'),
      row('tool', '🔧 write_file', '3'),
      row('assistant', NOTE, '4', { ...STATS, ...CHANGES }),
    ]
    expect(drawsItsTurnEnd(rows[1], rows, 1)).toBe(false)
    const sessions = drawDefault(rows, 1)
    expect(sessions.getByTestId('md').textContent).toBe('')
    cleanup()
    const bot = drawBot(rows, rows[1])
    expect(bot.getByTestId('md').textContent).toBe('')
    expect(bot.getByRole('button', { name: 'Expand model reasoning' })).toBeInTheDocument()
  })
})

describe('the cut leaves the footer alone', () => {
  it('in a Bot\'s chat, a quiet end row that wrote a file still gives the reply above it the footer\'s stats, and that reply is not the turn\'s end', () => {
    const transcript = [
      row('user', 'go', '1'),
      row('assistant', 'Wrote the notes.', '2'),
      row('tool', '🔧 write_file', '3'),
      row('assistant', '\u200b', '4', { ...STATS, file_changes: [{ path: '/notes.md', status: 'modified' }] }),
    ]
    expect(replyTurnStats(transcript[1], transcript, 1, isHiddenCrewmateReply)).toEqual(STATS.turn_stats)
    expect(drawsItsTurnEnd(transcript[1], transcript, 1, isHiddenCrewmateReply)).toBe(false)
  })
})

describe('a Bot\'s chat asks the rule at the answer\'s place in its unfiltered transcript', () => {
  it('draws the answer when its index in the drawn list differs from its index in the transcript', () => {
    // The tool row is filtered out of the drawn list: the answer is row 1 there and row 2 in the transcript.
    const transcript = [row('user', 'go', '1'), row('tool', '🔧 check', '2'), row('assistant', WHOLE, '3'), row('assistant', NOTE, '4', STATS)]
    const drawnList = filterCrewmateChat(transcript)
    expect(drawnList.indexOf(transcript[2])).toBe(1)
    const renderers = mergeRenderers(createTranscriptRenderers({ slot: 'member-radar', crewmate: { name: 'Radar' }, crewmateTranscript: () => transcript }))
    const drawn = render(<>{resolveRenderer(transcript[2], renderers)!.render(transcript[2], ctxOf(drawnList, 1))}</>)
    expect(drawn.getByTestId('md').textContent).toBe('The whole answer.')
  })
})

describe('search and the spoken tail read the answer the bubble draws', () => {
  const OFFER = '<thinking>\nThe whole answer.\n\n[OPTIONS: Ship it | Hold it]\n</thinking>'

  it.each(ENDS)('search finds the answer\'s words: %s', (_label, endMeta) => {
    const rows = [row('user', 'go', '1'), row('assistant', WHOLE, '2'), row('assistant', NOTE, '3', endMeta)]
    expect(searchableText(rows[1], rows, 1)).toBe('The whole answer.')
  })

  it.each(ENDS)('the chips still read the row that carries the end, so a handed-up answer offers none: %s', (_label, endMeta) => {
    const rows = [row('user', 'go', '1'), row('assistant', OFFER, '2'), row('assistant', NOTE, '3', endMeta)]
    // Known gap: app-sdk/protocol/ imports no display layer, so the chips do not ask the hand-up rule.
    expect(deriveFollowUpOptions(rows, false).followUpOptions).toEqual([])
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
