import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import type { ReactNode } from 'react'
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import type { RootState } from '../store'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'
import { configureStore } from '@reduxjs/toolkit'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { ThemeProvider } from '../hooks/useTheme'
import chatReducer from '../store/chatSlice'
import dashboardReducer from '../store/dashboardSlice'
import notificationsReducer from '../store/notificationsSlice'

/* A Bot's chat (ChatPane with `crewmate`, as the Members page mounts it) draws
 * every message another agent sent the Bot as ONE folded row: the sender, the
 * first line, its state and its time, opened in place one by one. The person's
 * own messages and the Bot's replies are drawn as before, and an ordinary chat
 * is unchanged. The pure rules (which row, which state) are pinned in
 * components/chat/agentRows.test.ts. Names here are made up. */

vi.mock('react-virtuoso', () => ({
  Virtuoso: ({ data, itemContent }: { data?: unknown[]; itemContent: (index: number, item: unknown) => ReactNode }) => (
    <div data-testid="virtuoso">{data?.map((d: unknown, i: number) => <div key={i}>{itemContent(i, d)}</div>)}</div>
  ),
}))
vi.mock('../api/client', () => ({
  api: {
    chatSlots: vi.fn().mockResolvedValue([]),
    chatSlotDetail: vi.fn().mockResolvedValue({ messages: [], running: false, has_more: false, total: 0 }),
    sendChat: vi.fn().mockResolvedValue({ ok: true, json: () => Promise.resolve({ ok: true }) }),
    chatHistory: vi.fn().mockResolvedValue({ sessions: [] }),
    models: vi.fn().mockResolvedValue([]),
    agents: vi.fn().mockResolvedValue([]),
    agentDetail: vi.fn().mockResolvedValue({}),
    workspaces: vi.fn().mockResolvedValue({ workspaces: [] }),
    spawnList: vi.fn().mockResolvedValue({ agents: [] }),
    uploadFiles: vi.fn().mockResolvedValue({ paths: [] }),
    screenshot: vi.fn().mockResolvedValue({ path: null }),
    fileSearch: vi.fn().mockResolvedValue({ root: '/repo', results: [] }),
  },
  SEARCH_MIN_CHARS: 2,
}))
vi.mock('../hooks/useVoiceInput', () => ({ useVoiceInput: () => ({ recording: false, transcribing: false, toggle: vi.fn() }), voiceInputSupported: false }))
vi.mock('../hooks/useBranding', () => ({ useBranding: () => ({ botName: 'Kiro Crew', avatar: '' }) }))
vi.mock('../hooks/useAgents', () => ({ useAgents: () => ({ agents: [], defaultAgent: 'default' }) }))
vi.mock('../components/MarkdownRenderer', () => ({ default: ({ content }: { content: string }) => <span>{content}</span> }))
vi.mock('../hooks/useWebSocket', () => ({ useWebSocket: () => ({ subscribeLogs: () => {} }) }))
vi.mock('../utils/clipboard', async (orig) => ({ ...(await orig<typeof import('../utils/clipboard')>()), copyToClipboard: vi.fn().mockResolvedValue(true) }))

Object.defineProperty(window, 'matchMedia', {
  writable: true,
  value: vi.fn().mockReturnValue({ matches: false, addEventListener: vi.fn(), removeEventListener: vi.fn() }),
})

import ChatPane from '../components/ChatPane'
import { api } from '../api/client'
import { copyToClipboard } from '../utils/clipboard'
import type { ThreadHooks } from '../app-sdk/messageRenderers'

const SLOT = 'member-bot'
const bot = { name: 'Bot' }

type Row = { role: string; content: string; cls?: string; ts: string; meta?: Record<string, unknown> }

/** A message another chat delivered: the gateway's provenance line first, its
 *  span and the sender's stamped title in `meta.relay`. */
function relayed(ts: string, body: string, opts: { title?: string; key?: string; mid?: string } = {}): Row {
  const key = opts.key ?? 'chat-atlas'
  const env = `[sent by session ${key} via session_send] `
  const relay: Record<string, unknown> = { senderKey: key, via: 'session_send', envelope: [[0, env.length]] }
  if (opts.title) relay.senderTitle = opts.title
  return { role: 'user', content: env + body, cls: 'msg msg-u', ts, meta: { relay, ...(opts.mid ? { mid: opts.mid } : {}) } }
}
const his = (ts: string, text: string): Row => ({ role: 'user', content: text, cls: 'msg msg-u', ts, meta: { human: true } })
const reply = (ts: string, text: string, mid?: string): Row => ({ role: 'assistant', content: text, cls: 'msg msg-a', ts, ...(mid ? { meta: { mid } } : {}) })

const ATLAS_BODY = 'Atlas lead, report for the Bot.\nThe build passed and the PR is up.'

function makeStore(slotExtra: Record<string, unknown> = {}) {
  return configureStore({
    reducer: { dashboard: dashboardReducer, chat: chatReducer, notifications: notificationsReducer },
    preloadedState: {
      dashboard: {
        status: null, connected: true,
        slots: [{ key: SLOT, messages: 0, running: false, mode: '', pending_approval: false, waiting_for_input: false, last_activity_ts: undefined, ...slotExtra }],
        slotsLoaded: true,
        unreadSlots: [], refreshTrigger: 0, approvalMode: 'normal',
        subagentRunning: {}, subagentDetails: {}, subagentText: {},
      } as unknown as RootState['dashboard'],
    } as Partial<RootState>,
  })
}

async function renderPane(rows: Row[], opts: { crewmate?: boolean; running?: boolean; slotExtra?: Record<string, unknown>; detailExtra?: Record<string, unknown>; settled?: RegExp; threads?: ThreadHooks } = {}) {
  ;(api.chatSlotDetail as ReturnType<typeof vi.fn>).mockResolvedValue({
    messages: rows, running: !!opts.running, has_more: false, total: rows.length, ...opts.detailExtra,
  })
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  await act(async () => {
    render(
      <Provider store={makeStore({ running: !!opts.running, ...opts.slotExtra })}>
        <QueryClientProvider client={qc}>
          <ThemeProvider>
            <MemoryRouter>
              <ChatPane slotKey={SLOT} crewmate={opts.crewmate === false ? undefined : bot} threads={opts.threads} />
            </MemoryRouter>
          </ThemeProvider>
        </QueryClientProvider>
      </Provider>,
    )
  })
  await waitFor(() => expect(screen.getByText(opts.settled ?? /hello Bot/)).toBeTruthy())
}

const folded = () => screen.queryAllByTestId('agent-fold-row')
const header = (row: HTMLElement) => row.querySelector('button') as HTMLButtonElement

beforeEach(() => {
  vi.clearAllMocks()
  sessionStorage.clear()
  localStorage.clear()
})
afterEach(() => { cleanup() })

describe("a Bot's chat folds another agent's message", () => {
  it('draws it as one folded row: sender and first line, the full text only once opened, never a bubble; his bubble and the reply as before', async () => {
    await renderPane([
      his('2026-12-01T10:00:00Z', 'hello Bot'),
      reply('2026-12-01T10:00:05Z', 'Hi, on it.'),
      relayed('2026-12-01T10:05:00Z', ATLAS_BODY, { title: 'Atlas lead' }),
      reply('2026-12-01T10:05:09Z', 'Thanks, noted.'),
    ])
    const rows = folded()
    expect(rows).toHaveLength(1)
    const row = rows[0]
    expect(within(row).getByTestId('agent-fold-row-sender')).toHaveTextContent('Atlas lead')
    expect(within(row).getByTestId('agent-fold-row-first-line')).toHaveTextContent('Report for the Bot.')
    expect(screen.queryByText(/The build passed and the PR is up/)).toBeNull()
    expect(row.querySelector('.message-bubble')).toBeNull()
    expect(row.closest('.message-bubble')).toBeNull()
    // His own message is still his bubble; the Bot's replies are drawn.
    expect(screen.getByText('hello Bot').closest('.message-bubble')).not.toBeNull()
    expect(screen.getByText('Hi, on it.')).toBeTruthy()
    expect(screen.getByText('Thanks, noted.')).toBeTruthy()
  })

  it('opens only the row pressed; Hide and a second press close it', async () => {
    await renderPane([
      his('2026-12-01T10:00:00Z', 'hello Bot'),
      relayed('2026-12-01T10:05:00Z', 'First note.\nAtlas detail line.', { title: 'Atlas lead' }),
      relayed('2026-12-01T10:06:00Z', 'Second note.\nHarbor detail line.', { title: 'Harbor lead', key: 'chat-harbor' }),
      reply('2026-12-01T10:06:09Z', 'Both read.'),
    ])
    const [atlas, harbor] = folded()
    fireEvent.click(header(atlas))
    expect(within(atlas).getByTestId('agent-fold-row-body')).toHaveTextContent('Atlas detail line.')
    expect(within(harbor).queryByTestId('agent-fold-row-body')).toBeNull()
    expect(screen.queryByText(/Harbor detail line/)).toBeNull()
    fireEvent.click(within(atlas).getByRole('button', { name: 'Hide' }))
    expect(within(atlas).queryByTestId('agent-fold-row-body')).toBeNull()
    fireEvent.click(header(harbor))
    expect(within(harbor).getByTestId('agent-fold-row-body')).toHaveTextContent('Harbor detail line.')
    fireEvent.click(header(harbor))
    expect(within(harbor).queryByTestId('agent-fold-row-body')).toBeNull()
  })

  it('a row with no stamped name reads "Another chat", never a name out of its text', async () => {
    await renderPane([
      his('2026-12-01T10:00:00Z', 'hello Bot'),
      { role: 'user', content: 'Harbor lead here: the crew note.', cls: 'msg msg-u', ts: '2026-12-01T10:05:00Z', meta: { turnActor: 'crew' } },
      reply('2026-12-01T10:05:09Z', 'Got it.'),
    ])
    const [row] = folded()
    expect(within(row).getByTestId('agent-fold-row-sender')).toHaveTextContent('Another chat')
    expect(within(row).getByTestId('agent-fold-row-first-line')).toHaveTextContent('Harbor lead here: the crew note.')
  })

  it('a script cron\'s send folds as "A scheduled job"; an app\'s send and a card\'s send stay his bubble', async () => {
    await renderPane([
      his('2026-12-01T10:00:00Z', 'hello Bot'),
      { role: 'user', content: 'Nightly digest ready.\nDigest detail.', cls: 'msg msg-u', ts: '2026-12-01T10:05:00Z', meta: { turnActor: 'cron' } },
      reply('2026-12-01T10:05:09Z', 'Digest read.'),
      { role: 'user', content: 'from the app', cls: 'msg msg-u', ts: '2026-12-01T10:06:00Z', meta: { turnActor: 'app' } },
      reply('2026-12-01T10:06:09Z', 'App handled.'),
      { role: 'user', content: 'from the card', cls: 'msg msg-u', ts: '2026-12-01T10:07:00Z', meta: { cardOrigin: true } },
      reply('2026-12-01T10:07:09Z', 'Card handled.'),
    ])
    const rows = folded()
    expect(rows).toHaveLength(1)
    expect(within(rows[0]).getByTestId('agent-fold-row-sender')).toHaveTextContent('A scheduled job')
    expect(within(rows[0]).getByTestId('agent-fold-row-first-line')).toHaveTextContent('Nightly digest ready.')
    expect(rows[0].dataset.agentRowState).toBe('replied')
    expect(screen.queryByText(/Digest detail/)).toBeNull()
    expect(screen.getByText('from the app').closest('.message-bubble')).not.toBeNull()
    expect(screen.getByText('from the card').closest('.message-bubble')).not.toBeNull()
  })

  it('a queued agent message is drawn as the same folded row, with no state yet', async () => {
    await renderPane([
      his('2026-12-01T10:00:00Z', 'hello Bot'),
      reply('2026-12-01T10:00:05Z', 'Working.'),
    ], {
      running: true,
      detailExtra: { queue: [{ id: 'q-1', content: 'Harbor lead, queued report.\nQueued detail.', meta: { agentSent: { senderKey: 'chat-harbor', senderTitle: 'Harbor lead' } } }] },
    })
    await waitFor(() => expect(folded()).toHaveLength(1))
    const [row] = folded()
    expect(within(row).getByTestId('agent-fold-row-sender')).toHaveTextContent('Harbor lead')
    expect(within(row).getByTestId('agent-fold-row-first-line')).toHaveTextContent('Queued report.')
    expect(row.dataset.agentRowState).toBe('none')
    expect(screen.queryByText(/Queued detail/)).toBeNull()
  })
})

describe('the folded row says where its turn stands', () => {
  it('running: the dot and "Bot is on it"', async () => {
    await renderPane([
      his('2026-12-01T10:00:00Z', 'hello Bot'),
      relayed('2026-12-01T10:05:00Z', ATLAS_BODY, { title: 'Atlas lead' }),
    ], { running: true })
    const [row] = folded()
    expect(row.dataset.agentRowState).toBe('running')
    expect(within(row).getByTestId('agent-fold-row-state')).toHaveTextContent('Bot is on it')
    expect(header(row).querySelector('.animate-pulse')).toHaveAttribute('aria-hidden', 'true')
  })

  it('read: only after the turn ended with no words for him', async () => {
    await renderPane([
      his('2026-12-01T10:00:00Z', 'hello Bot'),
      relayed('2026-12-01T10:05:00Z', ATLAS_BODY, { title: 'Atlas lead' }),
      // The quiet end: the say-nothing row carries the turn's stats.
      { role: 'assistant', content: '\u200b', cls: 'msg msg-a', ts: '2026-12-01T10:05:09Z', meta: { turn_stats: { duration_ms: 900 } } },
    ])
    const [row] = folded()
    expect(row.dataset.agentRowState).toBe('read')
    const state = within(row).getByTestId('agent-fold-row-state')
    expect(state).toHaveTextContent('Read · nothing for you')
  })

  it('never "Read" before the turn is over, and no state text once a reply followed', async () => {
    await renderPane([
      his('2026-12-01T10:00:00Z', 'hello Bot'),
      relayed('2026-12-01T10:05:00Z', 'Replied note.', { title: 'Atlas lead' }),
      reply('2026-12-01T10:05:09Z', 'Answered.'),
      relayed('2026-12-01T10:06:00Z', 'Newest note.', { title: 'Harbor lead', key: 'chat-harbor' }),
    ])
    const [replied, newest] = folded()
    expect(replied.dataset.agentRowState).toBe('replied')
    expect(within(replied).queryByTestId('agent-fold-row-state')).toBeNull()
    expect(newest.dataset.agentRowState).toBe('none')
    expect(within(newest).queryByTestId('agent-fold-row-state')).toBeNull()
  })

  it("the Bot's question reply is drawn open, and the reply_ask marks both ends", async () => {
    await renderPane([
      his('2026-12-01T10:00:00Z', 'hello Bot'),
      relayed('2026-12-01T10:05:00Z', ATLAS_BODY, { title: 'Atlas lead', mid: 'u-atlas' }),
      reply('2026-12-01T10:05:09Z', 'Atlas asks which branch to ship. Ship main or the fix branch?', 'm-ask'),
    ], { slotExtra: { reply_ask: { row_id: 'm-ask', first_words: 'Atlas asks which', set_aside: false } } })
    expect(screen.getByText(/Ship main or the fix branch\?/)).toBeTruthy()
    const [row] = folded()
    expect(within(row).getByTestId('agent-fold-row-asked')).toHaveTextContent('Asked you')
    expect(screen.getByTestId('agent-reply-waits')).toHaveTextContent('Waits on you')
  })
})

describe('options in a Bot chat', () => {
  const ASK = reply('2026-12-01T10:00:05Z', 'Ready to ship.\n\n[OPTIONS: Alpha | Beta]')

  it("an agent's later message keeps the Bot's buttons", async () => {
    await renderPane([his('2026-12-01T10:00:00Z', 'hello Bot'), ASK, relayed('2026-12-01T10:05:00Z', ATLAS_BODY, { title: 'Atlas lead' })])
    await waitFor(() => expect(screen.getByRole('button', { name: 'Alpha' })).toBeTruthy())
    expect(screen.getByRole('button', { name: 'Beta' })).toBeTruthy()
  })

  it('his own later message still drops them', async () => {
    await renderPane([his('2026-12-01T10:00:00Z', 'hello Bot'), ASK, his('2026-12-01T10:05:00Z', 'never mind')])
    expect(screen.queryByRole('button', { name: 'Alpha' })).toBeNull()
  })

  const failed = (ts: string): Row => ({ role: 'error', content: 'The turn failed.', cls: 'msg msg-err', ts })

  it("an agent turn that fails after he answered never brings the answered question's buttons back", async () => {
    await renderPane([
      his('2026-12-01T10:00:00Z', 'hello Bot'), ASK,
      his('2026-12-01T10:01:00Z', 'Alpha'),
      reply('2026-12-01T10:01:09Z', 'Shipping Alpha.'),
      relayed('2026-12-01T10:05:00Z', ATLAS_BODY, { title: 'Atlas lead' }),
      failed('2026-12-01T10:05:09Z'),
    ])
    expect(screen.getByText('Shipping Alpha.')).toBeTruthy()
    expect(screen.queryByRole('button', { name: 'Alpha' })).toBeNull()
    expect(screen.queryByRole('button', { name: 'Beta' })).toBeNull()
  })

  it("an agent turn that fails under an open question keeps the question's buttons", async () => {
    await renderPane([
      his('2026-12-01T10:00:00Z', 'hello Bot'), ASK,
      relayed('2026-12-01T10:05:00Z', ATLAS_BODY, { title: 'Atlas lead' }),
      failed('2026-12-01T10:05:09Z'),
    ])
    await waitFor(() => expect(screen.getByRole('button', { name: 'Alpha' })).toBeTruthy())
    expect(screen.getByRole('button', { name: 'Beta' })).toBeTruthy()
  })

  const steered = (ts: string, body: string): Row => {
    const row = relayed(ts, body, { title: 'Harbor lead', key: 'chat-harbor' })
    return { ...row, meta: { ...row.meta, steer: true } }
  }

  it("a steered agent message in a failed agent turn under an open question keeps the question's buttons", async () => {
    await renderPane([
      his('2026-12-01T10:00:00Z', 'hello Bot'), ASK,
      relayed('2026-12-01T10:05:00Z', ATLAS_BODY, { title: 'Atlas lead' }),
      steered('2026-12-01T10:05:03Z', 'Harbor note.'),
      failed('2026-12-01T10:05:09Z'),
    ])
    await waitFor(() => expect(screen.getByRole('button', { name: 'Alpha' })).toBeTruthy())
    expect(screen.getByRole('button', { name: 'Beta' })).toBeTruthy()
  })

  it("a steered agent message in the person's failed answer turn offers the question's buttons again, as with none steered in", async () => {
    await renderPane([
      his('2026-12-01T10:00:00Z', 'hello Bot'), ASK,
      his('2026-12-01T10:01:00Z', 'Alpha'),
      steered('2026-12-01T10:01:03Z', 'Harbor note.'),
      failed('2026-12-01T10:01:09Z'),
    ])
    await waitFor(() => expect(screen.getByRole('button', { name: 'Alpha' })).toBeTruthy())
    expect(screen.getByRole('button', { name: 'Beta' })).toBeTruthy()
  })

  it('in an ordinary chat a later agent message drops them, as before', async () => {
    await renderPane([his('2026-12-01T10:00:00Z', 'hello Bot'), ASK, relayed('2026-12-01T10:05:00Z', ATLAS_BODY, { title: 'Atlas lead' })], { crewmate: false })
    expect(screen.queryByRole('button', { name: 'Alpha' })).toBeNull()
  })
})

describe('an ordinary chat', () => {
  it('draws the same agent message unfolded, as before', async () => {
    await renderPane([
      his('2026-12-01T10:00:00Z', 'hello Bot'),
      relayed('2026-12-01T10:05:00Z', ATLAS_BODY, { title: 'Atlas lead' }),
      reply('2026-12-01T10:05:09Z', 'Thanks, noted.'),
    ], { crewmate: false })
    expect(folded()).toHaveLength(0)
    expect(screen.getByText(/The build passed and the PR is up/)).toBeTruthy()
    expect(screen.queryByTestId('agent-reply-link')).toBeNull()
  })
})

describe("the reply's footer names the row its turn started", () => {
  it('a press opens and outlines that row only', async () => {
    await renderPane([
      his('2026-12-01T10:00:00Z', 'hello Bot'),
      relayed('2026-12-01T10:04:00Z', 'Harbor note.\nHarbor detail line.', { title: 'Harbor lead', key: 'chat-harbor', mid: 'u-harbor' }),
      reply('2026-12-01T10:04:09Z', 'Harbor handled.', 'm-harbor'),
      relayed('2026-12-01T10:05:00Z', ATLAS_BODY, { title: 'Atlas lead', mid: 'u-atlas' }),
      reply('2026-12-01T10:05:09Z', 'Atlas handled.', 'm-atlas'),
    ])
    const links = screen.getAllByTestId('agent-reply-link')
    expect(links.map(l => l.textContent)).toEqual(['Harbor lead’s report', 'Atlas lead’s report'])
    const [harbor, atlas] = folded()
    fireEvent.click(links[1])
    await waitFor(() => expect(within(atlas).getByTestId('agent-fold-row-body')).toHaveTextContent('The build passed and the PR is up.'))
    expect(atlas.dataset.landed).toBe('')
    expect(harbor.dataset.landed).toBeUndefined()
    expect(within(harbor).queryByTestId('agent-fold-row-body')).toBeNull()
  })

  it('his own turn names no row', async () => {
    await renderPane([his('2026-12-01T10:00:00Z', 'hello Bot'), reply('2026-12-01T10:00:05Z', 'Hi there.', 'm-1')])
    expect(screen.queryByTestId('agent-reply-link')).toBeNull()
  })

  it('an asking reply in his own turn draws no "Waits on you"', async () => {
    await renderPane([
      his('2026-12-01T10:00:00Z', 'hello Bot'),
      relayed('2026-12-01T10:04:00Z', 'Harbor note.', { title: 'Harbor lead', key: 'chat-harbor' }),
      reply('2026-12-01T10:04:09Z', 'Harbor handled.', 'm-harbor'),
      his('2026-12-01T10:05:00Z', 'ship it?'),
      reply('2026-12-01T10:05:09Z', 'Main or the fix branch?', 'm-mine'),
    ], { slotExtra: { reply_ask: { row_id: 'm-mine', first_words: 'Main or the', set_aside: false } } })
    expect(screen.getByText(/Main or the fix branch\?/)).toBeTruthy()
    expect(screen.queryByTestId('agent-reply-waits')).toBeNull()
    expect(screen.getAllByTestId('agent-reply-link')).toHaveLength(1)
  })
})

describe("the folded row keeps the bubble's offers", () => {
  const threadOn = (mid: string): ThreadHooks & { onOpen: ReturnType<typeof vi.fn> } => ({
    summaryOf: (m: string) => (m === mid ? { count: 2, last_reply_ts: '2026-12-01T10:07:00Z', participants: ['user', 'assistant'] } : undefined),
    onOpen: vi.fn(),
    crewmateName: 'Bot',
  })

  it("draws the row's thread footer whether the row is closed or open", async () => {
    await renderPane([
      his('2026-12-01T10:00:00Z', 'hello Bot'),
      relayed('2026-12-01T10:05:00Z', ATLAS_BODY, { title: 'Atlas lead', mid: 'u-atlas' }),
      reply('2026-12-01T10:05:09Z', 'Thanks, noted.'),
    ], { threads: threadOn('u-atlas') })
    const [row] = folded()
    expect(within(row).queryByTestId('agent-fold-row-body')).toBeNull()
    expect(screen.getAllByTestId('thread-footer')).toHaveLength(1)
    expect(screen.getByTestId('thread-footer')).toHaveTextContent('2 replies')
    fireEvent.click(header(row))
    expect(within(row).getByTestId('agent-fold-row-body')).toBeTruthy()
    expect(screen.getAllByTestId('thread-footer')).toHaveLength(1)
  })

  it('the opened row offers Reply in thread, Quote and Copy; Copy takes the text without the delivery line', async () => {
    const threads = threadOn('u-other')
    await renderPane([
      his('2026-12-01T10:00:00Z', 'hello Bot'),
      relayed('2026-12-01T10:05:00Z', ATLAS_BODY, { title: 'Atlas lead', mid: 'u-atlas' }),
      reply('2026-12-01T10:05:09Z', 'Thanks, noted.'),
    ], { threads })
    const [row] = folded()
    // Closed, the row offers none of them.
    expect(within(row).queryByTestId('copy-message')).toBeNull()
    fireEvent.click(header(row))
    const actions = within(row).getByTestId('agent-fold-row-actions')
    expect(within(actions).getByTestId('reply-in-thread')).toHaveAccessibleName('Reply in thread')
    expect(within(actions).getByTestId('quote-message')).toHaveAccessibleName('Quote message')
    expect(within(actions).getByTestId('copy-message')).toHaveAccessibleName('Copy')
    fireEvent.click(within(actions).getByTestId('reply-in-thread'))
    expect(threads.onOpen).toHaveBeenCalledWith('u-atlas')
    await act(async () => { fireEvent.click(within(actions).getByTestId('copy-message')) })
    expect(copyToClipboard).toHaveBeenCalledWith(ATLAS_BODY)
    fireEvent.click(within(actions).getByTestId('quote-message'))
    expect(within(actions).getByTestId('quote-message')).toHaveTextContent('Quoted')
  })
})

describe("the folded row's header", () => {
  it('a long sender name takes a bounded share and ends in an ellipsis, its full name in its title; the asked mark and the time keep their place', async () => {
    const long = 'Atlas lead of the nightly integration and release coordination project for the whole crew'
    await renderPane([
      his('2026-12-01T10:00:00Z', 'hello Bot'),
      relayed('2026-12-01T10:05:00Z', 'Ship main or the fix branch?', { title: long, mid: 'u-atlas' }),
      reply('2026-12-01T10:05:09Z', 'Atlas asks which branch to ship. Main or the fix branch?', 'm-ask'),
    ], { slotExtra: { reply_ask: { row_id: 'm-ask', first_words: 'Atlas asks which', set_aside: false } } })
    const [row] = folded()
    const sender = within(row).getByTestId('agent-fold-row-sender')
    expect(sender).toHaveTextContent(long)
    expect(sender).toHaveAttribute('title', long)
    expect(sender.className).toMatch(/\btruncate\b/)
    expect(sender.className).toMatch(/\bmax-w-\[40%\]/)
    expect(sender.className).toMatch(/\bmin-w-0\b/)
    expect(sender.className).not.toMatch(/\bshrink-0\b/)
    expect(within(row).getByTestId('agent-fold-row-asked').className).toMatch(/\bshrink-0\b/)
    const time = header(row).querySelector('span.tabular-nums') as HTMLElement
    expect(time).toHaveAttribute('title')
    expect(time.className).toMatch(/\bshrink-0\b/)
  })

  it('names itself by what it shows: no aria-label, the sender, first line and state in its accessible name', async () => {
    await renderPane([
      his('2026-12-01T10:00:00Z', 'hello Bot'),
      relayed('2026-12-01T10:05:00Z', ATLAS_BODY, { title: 'Atlas lead' }),
      { role: 'assistant', content: '\u200b', cls: 'msg msg-a', ts: '2026-12-01T10:05:09Z', meta: { turn_stats: { duration_ms: 900 } } },
    ])
    const [row] = folded()
    const button = header(row)
    expect(button).not.toHaveAttribute('aria-label')
    expect(button).toHaveAccessibleName(/Atlas lead\s*Report for the Bot\.\s*Read · nothing for you/)
    expect(within(row).getByRole('button', { name: /Atlas lead/ })).toBe(button)
  })

  it('running: the accessible name says "Bot is on it" once', async () => {
    await renderPane([
      his('2026-12-01T10:00:00Z', 'hello Bot'),
      relayed('2026-12-01T10:05:00Z', ATLAS_BODY, { title: 'Atlas lead' }),
    ], { running: true })
    const button = header(folded()[0])
    expect(button).not.toHaveAttribute('aria-label')
    expect(button).toHaveAccessibleName(/^Atlas lead\s*Report for the Bot\.\s*Bot is on it/)
    expect(button).not.toHaveAccessibleName(/Bot is on it[^]*Bot is on it/)
  })
})
