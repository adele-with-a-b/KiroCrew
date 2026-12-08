/**
 * The crew chat window marks the blocks a person's message opened by the
 * Sessions chat's own rule. Under the default Show Thinking Inline (off), the
 * agent's text in such a block stays in view while its tool calls fold, and a
 * block with no text of the agent's shows its reasoning. A block a check-in
 * opened folds its note as a step.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, act, within } from '@testing-library/react'
import { Provider } from 'react-redux'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { createTestStore } from './helpers'
import type { RootState } from '../store'
import { i18nT } from '../i18n/t'

const mocks = vi.hoisted(() => ({
  crewPeerGet: vi.fn(), crewPeerPost: vi.fn(), listInstances: vi.fn(), instancesCapabilities: vi.fn(), instancesApprovalState: vi.fn(),
}))
// Every other client call (the shared composer's own reads) answers empty.
vi.mock('../api/client', async () => ({
  ApiError: (await vi.importActual<typeof import('../api/client')>('../api/client')).ApiError,
  api: new Proxy(mocks as Record<string | symbol, unknown>, {
    get: (t, prop) => {
      if (!(prop in t)) t[prop] = vi.fn().mockResolvedValue(prop === 'slashCommands' ? [] : {})
      return t[prop]
    },
  }),
  SEARCH_MIN_CHARS: 2,
}))

import CrewChatWindow from '../pages/chat/crew-window/CrewChatWindow'
import { openCrewWindow, closeCrewWindow, useCrewWindow, writeCrewDraft } from '../pages/chat/crew-window/crewWindowStore'

class QuietEventSource {
  static CLOSED = 2
  readyState = 0
  close = vi.fn()
  addEventListener() {}
}

function Host() {
  const target = useCrewWindow()
  return target ? <CrewChatWindow target={target} /> : null
}

const Q = 'Check the release branch and tell me whether it is ready.'
const NOTE = 'Reading the branch state first.'
const ANSWER = 'The release branch is ready: every check is green and nothing is waiting on review.'
const REASONING = 'Which checks matter for this release?'
const TWO_STEPS = i18nT('pages.chat.turnBlock.worked_through_step', { count: 2 })
const twoTools = [
  { role: 'tool', content: '🔧 Running: git status', cls: '', ts: 't2', meta: { tool_call_id: 'c1', tool_input: 'git status' } },
  { role: 'tool', content: '🔧 Running: gh pr checks', cls: '', ts: 't3', meta: { tool_call_id: 'c2', tool_input: 'gh pr checks' } },
]
let detail: Record<string, unknown>

function renderWindow() {
  const store = createTestStore({
    instances: { warm: { 'cd-1': { local_port: 1, token: 't' } } } as unknown as RootState['instances'],
  })
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
  return render(
    <QueryClientProvider client={qc}><Provider store={store}><MemoryRouter><Host /></MemoryRouter></Provider></QueryClientProvider>,
  )
}

/** A peer row lands only after two chained queries (capabilities, then the slot detail). */
const PEER_ROW_WAIT = { timeout: 5000 }

/** Every copy of `text` in the window is drawn and none sits in a closed fold. */
function inView(text: string): boolean {
  const hits = within(screen.getByTestId('crew-chat-window')).queryAllByText(text)
  return hits.length > 0 && hits.every(el => el.closest('[data-collapsed="true"]') === null)
}

beforeEach(() => {
  vi.stubGlobal('EventSource', QuietEventSource)
  sessionStorage.clear()
  writeCrewDraft({ instanceId: 'cd-1', key: 'k1' }, '')
  mocks.listInstances.mockResolvedValue({ instances: [{ id: 'cd-1', name: 'devbox' }] })
  mocks.crewPeerGet.mockImplementation((_id: string, path: string) =>
    Promise.resolve(path === 'api/chat/slots?crew=all' ? [{ key: 'k1', title: 'Release', running: false, interrupted: false }] : detail))
  mocks.crewPeerPost.mockResolvedValue({ ok: true })
  mocks.instancesCapabilities.mockResolvedValue({ version_match: true, version: '0.9.0', local_version: '0.9.0' })
  mocks.instancesApprovalState.mockResolvedValue({ yolo: false })
  openCrewWindow({ instanceId: 'cd-1', key: 'k1' })
})

afterEach(() => {
  act(() => { closeCrewWindow() })
  vi.unstubAllGlobals()
  vi.clearAllMocks()
})

describe('the crew chat window keeps the agent\'s words in view in a block a person\'s message opened', () => {
  it('keeps the note before the tools in view and folds the two tool calls', async () => {
    detail = {
      running: false,
      messages: [
        { role: 'user', content: Q, ts: 't0', meta: { mid: 'm0' } },
        { role: 'assistant', content: NOTE, ts: 't1', meta: { mid: 'm1' } },
        ...twoTools,
        { role: 'assistant', content: ANSWER, ts: 't4', meta: { mid: 'm4' } },
      ],
    }
    renderWindow()
    await screen.findAllByText(NOTE, {}, PEER_ROW_WAIT)
    expect(inView(NOTE)).toBe(true)
    expect(screen.getByTestId('crew-chat-window').textContent).toContain(TWO_STEPS)
  })

  it('shows the reasoning of a block that holds no text of the agent\'s, open', async () => {
    detail = {
      running: false,
      messages: [
        { role: 'user', content: Q, ts: 't0', meta: { mid: 'm0' } },
        { role: 'thinking', content: REASONING, ts: 't1' },
        ...twoTools,
      ],
    }
    renderWindow()
    await screen.findAllByText(Q, {}, PEER_ROW_WAIT)
    const bodies = within(screen.getByTestId('crew-chat-window')).queryAllByTestId('thinking-body')
    expect(bodies.map(b => b.textContent)).toEqual([REASONING])
    expect(inView(REASONING)).toBe(true)
  })

  it('folds the note of a block a check-in opened, as automation\'s', async () => {
    detail = {
      running: false,
      messages: [
        { role: 'nudge', content: '[auto-nudge cycle 2]', ts: 't0', meta: { mid: 'm0' } },
        { role: 'assistant', content: NOTE, ts: 't1', meta: { mid: 'm1' } },
        ...twoTools,
        { role: 'assistant', content: ANSWER, ts: 't4', meta: { mid: 'm4', turn_stats: { elapsed_ms: 4200 } } },
      ],
    }
    renderWindow()
    await screen.findAllByText(ANSWER, {}, PEER_ROW_WAIT)
    expect(inView(ANSWER)).toBe(true)
    expect(inView(NOTE)).toBe(false)
  })
})
