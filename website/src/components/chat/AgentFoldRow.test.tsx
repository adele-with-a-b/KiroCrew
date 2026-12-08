/** Nothing is lost inside a closed folded agent row: a jump that lands on it (a
 *  pin, a quote, a `?msg=` link, Search all chats: one `JumpRevealContext`)
 *  opens it and outlines it, and the chat's history search draws the hit's row
 *  whole. Names here are made up. */
import { afterEach, describe, expect, it, vi } from 'vitest'
import { cleanup, render, screen, waitFor, within } from '@testing-library/react'

import JumpRevealContext, { NO_JUMP_REVEAL, type JumpReveal } from '../../hooks/JumpRevealContext'
import type { ChatMessage } from '../../types'
import AgentFoldRow from './AgentFoldRow'

const mocks = vi.hoisted(() => ({ chatHistoryAround: vi.fn() }))
vi.mock('../../api/client', async (importOriginal) => {
  const real = await importOriginal<typeof import('../../api/client')>()
  return {
    ...real,
    api: new Proxy(real.api, {
      get(target, prop, receiver) {
        if (prop === 'chatHistoryAround') return mocks.chatHistoryAround
        return Reflect.get(target, prop, receiver)
      },
    }),
  }
})

import { renderWithProviders } from '../../test/helpers'
import ChatHistoryPreview from '../chatHistorySearch/ChatHistoryPreview'

afterEach(() => { cleanup() })

const ENV = '[sent by session chat-atlas via session_send] '
const row = (ts: string, mid: string): ChatMessage => ({
  role: 'user', content: `${ENV}Report for the Bot.\nHidden detail.`, cls: 'msg msg-u', ts,
  meta: { mid, relay: { senderKey: 'chat-atlas', via: 'session_send', senderTitle: 'Atlas lead', envelope: [[0, ENV.length]] } },
})

function Folded({ m, reveal }: { m: ChatMessage; reveal: JumpReveal }) {
  return (
    <JumpRevealContext.Provider value={reveal}>
      <AgentFoldRow message={m} sender="Atlas lead" firstLine="Report for the Bot." state="replied" botName="Bot" disclosureKey={`k-${m.ts}`} renderBody={() => <p>Hidden detail.</p>} />
    </JumpRevealContext.Provider>
  )
}

describe('a jump into a closed agent row', () => {
  it('opens and outlines the row it lands on, and only that row', () => {
    const a = row('2026-12-01T10:05:00Z', 'u-a')
    const b = row('2026-12-01T10:06:00Z', 'u-b')
    const reveal: JumpReveal = { ...NO_JUMP_REVEAL, ts: b.ts!, mid: 'u-b', seq: 1 }
    render(<><Folded m={a} reveal={reveal} /><Folded m={b} reveal={reveal} /></>)
    const [ra, rb] = screen.getAllByTestId('agent-fold-row')
    expect(within(rb).getByTestId('agent-fold-row-body')).toHaveTextContent('Hidden detail.')
    expect(rb.dataset.landed).toBe('')
    expect(within(ra).queryByTestId('agent-fold-row-body')).toBeNull()
    expect(ra.dataset.landed).toBeUndefined()
  })

  it('stays closed with no jump', () => {
    render(<Folded m={row('2026-12-01T10:05:00Z', 'u-a')} reveal={NO_JUMP_REVEAL} />)
    expect(screen.queryByTestId('agent-fold-row-body')).toBeNull()
    expect(screen.queryByText('Hidden detail.')).toBeNull()
  })
})

describe("the chat's history search", () => {
  it("draws a hit inside an agent's message whole, never folded", async () => {
    const m = row('2026-12-01T10:05:00Z', 'u-a')
    mocks.chatHistoryAround.mockResolvedValue({ messages: [m], start: 0, end: 1, total: 1, has_earlier: false, row_layout: 'x' })
    renderWithProviders(
      <ChatHistoryPreview slotKey="member-bot" hit={{ index: 0, role: 'user', ts: m.ts, mid: 'u-a', snippet: '' }} query="Hidden" onBack={vi.fn()} onHandoff={vi.fn()} />,
    )
    await waitFor(() => expect(screen.getByText(/Hidden detail\./)).toBeTruthy())
    expect(screen.queryByTestId('agent-fold-row')).toBeNull()
  })
})
