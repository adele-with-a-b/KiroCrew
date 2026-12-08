/**
 * A reply a pane draws names its chat on the message root, as the chat page's
 * reply does, so an app's link card approved for `sessionKey` is told which chat
 * and message a label is in.
 *
 * `MarkdownRenderer` writes `data-link-preview-session` (and the message's `ts`
 * and `mid`) only when its host passes the LOCAL slot as `previewSlot`. The chat
 * page hands `AssistantMessage` its `slotKey`, which feeds it. A pane, a Bot's
 * thread included, draws its replies through the SDK's `renderAssistantBubble`,
 * which takes the slot as `previewSlot` alone: the other readers of `slotKey`
 * (the copy-link action, the grill card, file chips) stay as they were there.
 */
import { describe, it, expect, afterEach } from 'vitest'
import { render, screen, cleanup } from '@testing-library/react'
import type { ChatMessage } from '../types'
import { mergeRenderers, resolveRenderer, type MessageRenderContext } from '../app-sdk/messageRenderers'
import { createTranscriptRenderers } from '../pages/chat/transcriptRenderers'
import AssistantMessage from '../pages/chat/AssistantMessage'

afterEach(() => cleanup())

const SLOT = 'chat-7-1789049480'
const TS = '2026-11-05T09:00:00Z'
const MID = 'm-reply-1'

const REPLY: ChatMessage = {
  role: 'assistant',
  content: 'Two choices: [R4] or [R5].',
  cls: '',
  ts: TS,
  meta: { mid: MID },
} as ChatMessage

/** Identity `row`/`wrapper` so the entry returns the bubble itself. */
const ctx = (messages: ChatMessage[]): MessageRenderContext => ({
  index: 0,
  messages,
  running: false,
  key: 'k0',
  hideCardOwnedOAuth: false,
  autoDeniedIds: new Set<string>(),
  wrapper: (children) => children,
  row: (children) => children,
})

/** The message root's preview attributes, as `LinkPreviewLayer` reads them. */
function rootOf(container: HTMLElement) {
  const root = container.querySelector('[data-message-body]')
  expect(root).not.toBeNull()
  return {
    scope: root!.hasAttribute('data-link-preview-scope'),
    session: root!.getAttribute('data-link-preview-session'),
    ts: root!.getAttribute('data-link-preview-ts'),
    mid: root!.getAttribute('data-link-preview-mid'),
  }
}

function drawPane(opts: Parameters<typeof createTranscriptRenderers>[0]) {
  const entry = resolveRenderer(REPLY, mergeRenderers(createTranscriptRenderers(opts)))
  expect(entry?.id).toBe('assistant')
  return render(<>{entry!.render(REPLY, ctx([REPLY]))}</>)
}

const CARRIES = { scope: true, session: `dashboard:${SLOT}`, ts: TS, mid: MID }

describe("a reply's message root names its chat", () => {
  it("in a Bot's thread, as the thread's own user rows do", () => {
    // ChatPane hands both `slot` and `revealSlot` its own slot key.
    const { container } = drawPane({ slot: SLOT, revealSlot: SLOT, crewmate: { name: 'Radar' }, crewmateTranscript: () => [REPLY] })
    expect(rootOf(container)).toEqual(CARRIES)
    // Only the preview reads it: the reply still offers no copy-link action,
    // which names a message the chat page opens.
    expect(screen.queryByLabelText('Copy link to message')).toBeNull()
  })

  it('in a split pane showing an ordinary chat', () => {
    const { container } = drawPane({ slot: SLOT, revealSlot: SLOT })
    expect(rootOf(container)).toEqual(CARRIES)
    expect(screen.queryByLabelText('Copy link to message')).toBeNull()
  })

  it('on the chat page, unchanged: its slot feeds the chat and the copy link', () => {
    const { container } = render(
      <AssistantMessage content={REPLY.content} isStreaming={false} messageTs={TS} messageMid={MID} slotKey={SLOT} />,
    )
    expect(rootOf(container)).toEqual(CARRIES)
    expect(screen.getByLabelText('Copy link to message')).toBeTruthy()
  })

  it("draws a Bot's reply to an agent row in a host with no store: the reply, no mark, no throw", () => {
    // The reply's turn was opened by a message another chat delivered, so the
    // reply's footer asks for its marks. The ask they read lives in the dashboard
    // store; a host with none (this render mounts no Provider) draws no mark.
    const agentRow = {
      role: 'user',
      content: '[sent by session chat-2-1789049000 via session_send]\n\nReport ready.',
      cls: '',
      ts: '2026-11-05T08:59:00Z',
      meta: { mid: 'm-agent-1', relay: { senderKey: 'chat-2-1789049000', via: 'session_send' } },
    } as unknown as ChatMessage
    const transcript = [agentRow, REPLY]
    const entry = resolveRenderer(REPLY, mergeRenderers(createTranscriptRenderers({
      slot: SLOT, revealSlot: SLOT, crewmate: { name: 'Radar' }, crewmateTranscript: () => transcript,
    })))
    expect(entry?.id).toBe('assistant')
    const { container } = render(<>{entry!.render(REPLY, { ...ctx(transcript), index: 1 })}</>)
    expect(container.textContent).toContain('Two choices:')
    expect(screen.queryByTestId('agent-reply-waits')).toBeNull()
    expect(screen.queryByTestId('agent-reply-link')).toBeNull()
  })

  it("names no chat on the SDK's own row, whose host passed no local slot", () => {
    // No `revealSlot`: the SDK default draws the reply, as for another gateway's rows.
    const { container } = drawPane({ slot: 'peer-chat-1' })
    expect(rootOf(container)).toEqual({ scope: true, session: null, ts: null, mid: null })
  })
})
