/** The Needs-you number on a sidebar row opens the asks it counts: a card beside
 *  the row with one entry per ask (a conductor's ask record with its why, its
 *  answers and their outcomes, and the recommended answer; a reply's labelled
 *  questions), a line for what it cannot draw, and from each entry the way to
 *  act: an answer fills the chat's message box (never sends), "Open in chat"
 *  opens the chat. */
import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import { useRef } from 'react'
import { Provider } from 'react-redux'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { act, createEvent, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { ChatMessage, ChatSlot } from '../../types'
import type { WorkBoardItem, WorkItemAsk } from '../../api/crewBoard'

const sendTurn = vi.hoisted(() => vi.fn())
vi.mock('../../chat-core/transport/sendTurn', () => ({ sendTurn, mintSendId: () => 'send-1' }))
vi.mock('mermaid', () => ({ default: { initialize: vi.fn(), render: vi.fn() } }))

const api = vi.hoisted(() => ({
  sessionSummary: vi.fn(),
  chatSlotDetail: vi.fn(),
  crewBoard: vi.fn(),
  sendMessage: vi.fn(),
  decideApproval: vi.fn(),
}))
vi.mock('../../api/client', async importActual => {
  const actual = await importActual<typeof import('../../api/client')>()
  return { ...actual, api }
})

import NeedsMeHoverLayer from './NeedsMeHoverCard'
import { NeedsYouMarks } from './NeedsYouRow'
import { needsYouOf } from '../../lib/needsYou'
import { askReplyDraft } from '../../lib/askRecord'
import { store } from '../../store'
import { sseSlots } from '../../store/dashboardSlice'
import { stageToMainComposer } from '../../store/chatSlice'
import { CREW_BOARD_POLL_MS } from '../../api/crewBoard'

const NOW_S = Date.parse('2026-12-01T12:00:00Z') / 1000

const TEA: WorkItemAsk = {
  what: 'Pick the tea for the menu', why: 'Only you know the guests',
  options: [{ label: 'Oolong', outcome: 'ships today' }, { label: 'Green', outcome: 'needs a new supplier' }],
  pick: 'Oolong', pick_why: 'already stocked', written_at: '2026-12-01T11:10:00Z',
}
const CUPS: WorkItemAsk = {
  what: 'Choose the cups', why: 'It sets the table budget',
  options: [{ label: 'Glass', outcome: 'looks best' }, { label: 'Clay', outcome: 'keeps the heat' }],
  pick: 'Clay', pick_why: 'the tea is served hot', written_at: '2026-12-01T11:05:00Z',
}

const ITEM = (id: string, title: string, over: Partial<WorkBoardItem>): WorkBoardItem => ({
  schema: 1, item_id: id, title, acceptance: { kind: 'human_approval' }, state: 'open', verdict: null,
  decision: '', round: 1, fails: 0, status: 'question', summary: '', artifacts: {}, pr: null,
  last_report_at: '2026-12-01T11:00:00Z', created_at: '2026-12-01T10:00:00Z', closed_at: null, decided_at: null,
  orphaned: false, stale: false, acceptance_concrete: true, outstanding: true, terminal: false, alive: 'idle', events: [],
  reason: 'needs_human', awaits_person: true, ...over,
} as WorkBoardItem)

const BOARD = {
  conductor: { schema: 1, slot_key: 'lead', goal: 'Plan the launch.', round: 1, depth: 0, parent_item: null, created_at: '' },
  conductor_alive: 'idle', take_over_available: false,
  items: [
    ITEM('it_tea', 'Pick a tea', { ask: TEA }),
    ITEM('it_cups', 'Cups', { ask: CUPS }),
    // Answered: its record no longer stands, so it is not one of the asks.
    ITEM('it_done', 'Napkins', { awaits_person: false, ask: undefined }),
  ],
}

const needs = (count: number, ids: string[], kinds: string[]) => ({ count, oldest_ts: NOW_S - 600, first_words: 'Q1a Which tea?', row_id: 'm-1', kinds, ask_ids: ids })

const SLOTS = [
  // A Crew Mode root whose number counts its crew's two ask records.
  { key: 'lead', title: 'Launch crew', messages: 8, running: false, crew_mode_root: true, needs_you: needs(1, ['label:Q1a'], ['labelled']) },
  // A Crew Mode root whose number counts three: two records, and a crew member's approval.
  { key: 'lead3', title: 'Second crew', messages: 8, running: false, crew_mode_root: true, needs_you: needs(1, ['label:Q1a'], ['labelled']) },
  // A chat whose only asks are labelled questions in its newest reply.
  { key: 'labels', title: 'Tasting notes', messages: 4, running: false, needs_you: needs(2, ['label:Q1a', 'label:Q1b'], ['labelled']) },
  // Two labels the reply holds, one only an app's store holds.
  { key: 'store', title: 'Guest list', messages: 4, running: false, needs_you: needs(3, ['label:Q1a', 'label:Q1b', 'label:Q2a'], ['labelled']) },
  // A last reply that ends with an options line.
  { key: 'choice', title: 'Pick a plan', messages: 4, running: false, has_options: true, options: ['Upgrade both', 'Pin until next week'], last_message: 'Upgrade both now, or pin until next week?', needs_you: needs(1, ['options'], ['options']) },
  // A chat that waits on a tool approval.
  { key: 'gate', title: 'Fix login redirect', messages: 9, running: true, pending_approval: true, last_message: 'Ready to push.', needs_you: needs(1, ['approval:req-1'], ['approval']) },
  // A Crew Mode root with its own tool approval; its number of 2 is that plus ONE crew ask.
  { key: 'leadA', title: 'Third crew', messages: 8, running: true, crew_mode_root: true, pending_approval: true, needs_you: needs(1, ['approval:req-1'], ['approval']) },
] as unknown as ChatSlot[]

const CREW_ASKS_AT_START: Record<string, number> = { lead: 2, lead3: 3, leadA: 2 }
let CREW_ASKS: Record<string, number> = { ...CREW_ASKS_AT_START }

const PERMISSION = {
  role: 'permission', content: '🔧 Shell', cls: '',
  meta: { approval_id: 'req-1', mid: 'mid-1', tool_name: 'Shell', tool_purpose: 'Push the fix', full_command: 'git push' },
} as ChatMessage

// A connected crew's row: its number counts what its chat waits on, but the card is local only.
const PEER = { key: 'peer-1:gate', needs: needs(1, ['approval:req-1'], ['approval']) }
const openPeer = vi.fn()

const REPLY = [
  'Two things before I go on:',
  '',
  '[Q1a] Which tea goes on the menu?',
  '- [Q1b] Which cups do we use?',
  '> [Q9z] quoted, not an ask',
  '```',
  '[Q8z] in code, not an ask',
  '```',
].join('\n')

const rowClick = vi.fn()
const rowKey = vi.fn()
const onOpenChat = vi.fn()

function Sidebar({ hover = false }: { hover?: boolean }) {
  const ref = useRef<HTMLDivElement>(null)
  return (
    <div ref={ref}>
      {SLOTS.map(s => (
        <div key={s.key} data-slot-key={s.key}>
          {/* The row opens its chat on a click and on Enter, as SessionRow's does. */}
          <div data-session-row={s.key} role="button" tabIndex={0} data-testid={`row-${s.key}`}
            onClick={() => rowClick(s.key)} onKeyDown={e => { if (e.key === 'Enter' || e.key === ' ') rowKey(s.key) }}>
            {s.title}
            <NeedsYouMarks needs={needsYouOf(s)!} crewAsks={CREW_ASKS[s.key] ?? 0} />
          </div>
        </div>
      ))}
      {/* The peer row opens its chat in a window on a click and on Enter, as SessionRow's does. */}
      <div data-slot-key="gate">
        <div data-session-row={PEER.key} role="button" tabIndex={0} data-testid="row-peer" onClick={() => openPeer('peer-1', 'gate')}
          onKeyDown={e => { if (e.key === 'Enter' || e.key === ' ') openPeer('peer-1', 'gate') }}>
          Remote gate
          <NeedsYouMarks needs={PEER.needs} peer overActions={false} />
        </div>
      </div>
      <NeedsMeHoverLayer rootRef={ref} hover={hover} onOpenChat={onOpenChat} />
    </div>
  )
}

function mount() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const tree = () => <Provider store={store}><QueryClientProvider client={qc}><Sidebar /></QueryClientProvider></Provider>
  const utils = render(tree())
  /** Draw the rows again, as a new slots frame does: the numbers read `CREW_ASKS` anew. */
  const redraw = () => utils.rerender(tree())
  return { ...utils, redraw }
}

const numberOf = (key: string) => within(screen.getByTestId(`row-${key}`)).getByTestId('session-needs-you-count')
const entries = (card: HTMLElement) => within(card).getAllByTestId('needs-me-ask')

beforeEach(() => {
  CREW_ASKS = { ...CREW_ASKS_AT_START }
  store.dispatch(sseSlots(SLOTS))
  store.dispatch(stageToMainComposer(null))
  api.sessionSummary.mockResolvedValue({ enabled: false, stale: false, intents: [], constraints: [], generated_at: null, user_turns: null, last_activity: null })
  api.crewBoard.mockResolvedValue(BOARD)
  api.decideApproval.mockResolvedValue({ ok: true })
  api.chatSlotDetail.mockImplementation(async (slot: string) => ({
    key: slot, running: false, total: 1, has_more: false, next_before: 0,
    messages: slot === 'choice'
      ? [{ role: 'assistant', content: 'Upgrade both now, or pin until next week?', cls: '' } as ChatMessage]
      : slot === 'gate' || slot === 'leadA' ? [PERMISSION]
      : [{ role: 'assistant', content: REPLY, cls: '' } as ChatMessage],
  }))
})
afterEach(() => {
  vi.useRealTimers()
  vi.clearAllMocks()
})

describe('the Needs-you number opens what it counts', () => {
  it('is a button named for what it does; a click opens the card and not the chat', async () => {
    mount()
    const number = numberOf('choice')
    expect(number.tagName).toBe('BUTTON')
    expect(number.getAttribute('aria-label')).toBe('1 open ask, show it')
    expect(numberOf('labels').getAttribute('aria-label')).toBe('2 open asks, show them')
    await userEvent.click(number)
    const card = await screen.findByTestId('needs-me-card')
    expect(within(card).getByText('Pick a plan')).toBeTruthy()
    expect(rowClick).not.toHaveBeenCalled()
    expect(onOpenChat).not.toHaveBeenCalled()
  })

  it('opens from the keyboard (Enter and Space) and takes focus into the card, still not opening the chat', async () => {
    mount()
    numberOf('labels').focus()
    await userEvent.keyboard('{Enter}')
    const card = await screen.findByTestId('needs-me-card')
    await waitFor(() => expect(card.contains(document.activeElement)).toBe(true))
    await userEvent.keyboard('{Escape}')
    await waitFor(() => expect(screen.queryByTestId('needs-me-card')).toBeNull())
    expect(document.activeElement).toBe(numberOf('labels'))
    await userEvent.keyboard(' ')
    expect(await screen.findByTestId('needs-me-card')).toBeTruthy()
    expect(rowClick).not.toHaveBeenCalled()
    expect(rowKey).not.toHaveBeenCalled()
    expect(onOpenChat).not.toHaveBeenCalled()
  })

  // The row's actions (More options, Fork chat, Close session) sit at its top right, over
  // the number, and show on hover, on touch screens and on focus: in a browser a press
  // aimed at the number then lands on Close session. In each state that shows them, the
  // number moves down, clear of them, and the age under it steps aside, letting presses through.
  it('moves clear of the row actions in every state that shows them', () => {
    const row = readFileSync(join(__dirname, 'SessionRow.tsx'), 'utf-8')
    const actions = row.split('\n').find(l => l.includes('<IconButtonGroup className={`absolute top-1.5 right-1.5'))
    expect(actions).toBeTruthy()
    // `has-[[data-state=open]]` is the actions' own menu, open under the pointer; the
    // guide's `!opacity-100` points at the actions.
    const shows = [...actions!.matchAll(/(\S+):opacity-100/g)].map(m => m[1]).filter(v => !v.startsWith('has-['))
    expect(shows).toEqual(['group-hover', '[@media(hover:none)]', 'group-focus-visible', 'group-has-[:focus-visible]'])
    mount()
    const number = numberOf('choice')
    const age = within(screen.getByTestId('row-choice')).getByTestId('session-needs-you-age')
    for (const v of shows) {
      expect(number.className.split(' ')).toContain(`${v}:translate-y-4`)
      expect(age.className.split(' ')).toContain(`${v}:opacity-0`)
      // Faded, the age still lies over the moved number: it lets the press through to it.
      expect(age.className.split(' ')).toContain(`${v}:pointer-events-none`)
    }
  })
})

// F1: a press on the number from the keyboard opens the card and focuses the card
// itself. A second Enter, or a held key, must decide nothing.
describe('a keyboard press on the number decides nothing', () => {
  it('Enter on the number of a chat with a pending approval focuses the card, and a second Enter calls no decision', async () => {
    mount()
    numberOf('gate').focus()
    await userEvent.keyboard('{Enter}')
    const card = await screen.findByTestId('needs-me-card')
    await waitFor(() => expect(document.activeElement).toBe(card))
    // The approval is drawn, with its Deny and Approve, and focus is on neither.
    await within(card).findByRole('button', { name: /Deny/ })
    expect(document.activeElement).toBe(card)
    await userEvent.keyboard('{Enter}')
    await userEvent.keyboard('{Enter}')
    expect(api.decideApproval).not.toHaveBeenCalled()
    expect(document.activeElement?.tagName).not.toBe('BUTTON')
  })

  it("Enter on a Crew Mode root's number focuses the card, and a second Enter stages no answer", async () => {
    mount()
    numberOf('lead').focus()
    await userEvent.keyboard('{Enter}')
    const card = await screen.findByTestId('needs-me-card')
    await waitFor(() => expect(within(card).getAllByTestId('ask-record')).toHaveLength(2))
    expect(document.activeElement).toBe(card)
    await userEvent.keyboard('{Enter}')
    expect(store.getState().chat.mainComposerAppend).toBeNull()
    expect(onOpenChat).not.toHaveBeenCalled()
  })

  it('a held key repeats nothing: a repeated Enter on the number is refused', () => {
    mount()
    const number = numberOf('gate')
    const repeat = createEvent.keyDown(number, { key: 'Enter', repeat: true })
    fireEvent(number, repeat)
    expect(repeat.defaultPrevented).toBe(true)
    const first = createEvent.keyDown(number, { key: 'Enter' })
    fireEvent(number, first)
    expect(first.defaultPrevented).toBe(false)
  })

  it('the press shows the card at once, saying it is reading, before the asks are read', async () => {
    api.chatSlotDetail.mockImplementation(() => new Promise(() => {}))
    mount()
    await userEvent.click(numberOf('gate'))
    const card = await screen.findByTestId('needs-me-card')
    expect(within(card).getByTestId('needs-list-loading').textContent).toBe('Reading what waits…')
  })
})

// F2: a connected crew's row has no card here; its number stays the plain mark it
// was on the base, and a press on it reaches the row, which opens the peer chat.
describe("a peer row's number", () => {
  it('is no button, and a click on it opens the peer chat as the row does', async () => {
    mount()
    const number = within(screen.getByTestId('row-peer')).getByTestId('session-needs-you-count')
    expect(number.tagName).toBe('SPAN')
    expect(within(screen.getByTestId('row-peer')).queryByRole('button', { name: /open ask/ })).toBeNull()
    await userEvent.click(number)
    expect(openPeer).toHaveBeenCalledWith('peer-1', 'gate')
    expect(screen.queryByTestId('needs-me-card')).toBeNull()
  })
})

// F3: the open card follows its number, and the Board's records, while it stays open.
describe('the open card stays in step with its number', () => {
  it('the number goes from 3 to 2 with the card open, and the card follows', async () => {
    const view = mount()
    await userEvent.click(numberOf('lead3'))
    const card = await screen.findByTestId('needs-me-card')
    await waitFor(() => expect(within(card).getByTestId('needs-list-more').textContent).toContain('1 more waits in the chat'))
    CREW_ASKS = { ...CREW_ASKS, lead3: 2 }
    view.redraw()
    expect(numberOf('lead3').textContent).toBe('2')
    await waitFor(() => expect(within(screen.getByTestId('needs-me-card')).queryByTestId('needs-list-more')).toBeNull())
    expect(entries(screen.getByTestId('needs-me-card'))).toHaveLength(2)
  })

  it("a root with its own approval and 2 board records under a number of 2 shows 2 entries", async () => {
    mount()
    expect(numberOf('leadA').textContent).toBe('2')
    await userEvent.click(numberOf('leadA'))
    const card = await screen.findByTestId('needs-me-card')
    await within(card).findByRole('button', { name: /Deny/ })
    await waitFor(() => expect(within(card).getAllByTestId('ask-record')).toHaveLength(1))
    expect(entries(card)).toHaveLength(2)
    expect(within(card).queryByTestId('needs-list-more')).toBeNull()
  })

  it('a record answered while the card is open leaves it, with its answers', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime })
    mount()
    await user.click(numberOf('lead'))
    const card = await screen.findByTestId('needs-me-card')
    await waitFor(() => expect(within(card).getAllByTestId('ask-record')).toHaveLength(2))
    // The tea is answered elsewhere: the Board's next read no longer holds it.
    api.crewBoard.mockResolvedValue({ ...BOARD, items: BOARD.items.map(i => (i.item_id === 'it_tea' ? { ...i, awaits_person: false, ask: undefined } : i)) })
    await act(async () => { vi.advanceTimersByTime(CREW_BOARD_POLL_MS + 50) })
    await waitFor(() => expect(within(screen.getByTestId('needs-me-card')).getAllByTestId('ask-record')).toHaveLength(1))
    expect(within(screen.getByTestId('needs-me-card')).queryByRole('button', { name: /Oolong/ })).toBeNull()
    expect(api.crewBoard.mock.calls.length).toBeGreaterThan(1)
  })
})

describe("a Crew Mode root's card", () => {
  it('lists its two ask records, oldest first, each whole; the entries are the number', async () => {
    mount()
    await userEvent.click(numberOf('lead'))
    const card = await screen.findByTestId('needs-me-card')
    await waitFor(() => expect(within(card).getAllByTestId('ask-record')).toHaveLength(2))
    const [cups, tea] = within(card).getAllByTestId('ask-record')
    expect(within(cups).getByTestId('ask-record-what').textContent).toBe('Choose the cups')
    expect(within(tea).getByTestId('ask-record-what').textContent).toBe('Pick the tea for the menu')
    expect(within(tea).getByTestId('ask-record-why').textContent).toBe('Why it needs you: Only you know the guests')
    expect(within(tea).getAllByTestId('ask-record-outcome').map(o => o.textContent)).toEqual(['Leads to: ships today', 'Leads to: needs a new supplier'])
    const picked = within(tea).getAllByTestId('ask-record-option').filter(o => o.getAttribute('data-pick') === 'true')
    expect(picked).toHaveLength(1)
    expect(within(picked[0]).getByTestId('ask-record-recommended').textContent).toBe('Recommended')
    expect(within(picked[0]).getByRole('button', { name: /Oolong/ })).toBeTruthy()
    expect(within(tea).getByTestId('ask-record-pick-why').textContent).toBe('Why this one: already stocked')
    // The number is 2: two entries, and nothing said to wait elsewhere.
    expect(numberOf('lead').textContent).toBe('2')
    expect(entries(card)).toHaveLength(2)
    expect(within(card).queryByTestId('needs-list-more')).toBeNull()
    // Read through the Board's own read, once, with no poll of its own.
    expect(api.crewBoard).toHaveBeenCalledWith('lead')
  })

  it('says how many more wait in the chat when the number counts more than it can draw', async () => {
    mount()
    await userEvent.click(numberOf('lead3'))
    const card = await screen.findByTestId('needs-me-card')
    await waitFor(() => expect(within(card).getAllByTestId('ask-record')).toHaveLength(2))
    const more = within(card).getByTestId('needs-list-more')
    expect(more.textContent).toContain('1 more waits in the chat')
    expect(within(card).getAllByTestId('ask-record').length + Number(more.getAttribute('data-more'))).toBe(3)
  })

  it("an answer opens the chat and fills its box with the Board's draft; nothing is sent", async () => {
    mount()
    await userEvent.click(numberOf('lead'))
    const card = await screen.findByTestId('needs-me-card')
    const tea = (await within(card).findAllByTestId('ask-record'))[1]
    await userEvent.click(within(tea).getByRole('button', { name: /Oolong/ }))
    const draft = 'About "Pick a tea" (it_tea): Oolong'
    expect(askReplyDraft({ title: 'Pick a tea', item_id: 'it_tea' }, 'Oolong')).toBe(draft)
    expect(store.getState().chat.mainComposerAppend).toEqual({ slot: 'lead', text: draft })
    expect(onOpenChat).toHaveBeenCalledWith('lead')
    expect(sendTurn).not.toHaveBeenCalled()
    expect(api.sendMessage).not.toHaveBeenCalled()
    await waitFor(() => expect(screen.queryByTestId('needs-me-card')).toBeNull())
  })

  it('"Open in chat" opens the chat it belongs to', async () => {
    mount()
    await userEvent.click(numberOf('lead'))
    const card = await screen.findByTestId('needs-me-card')
    await waitFor(() => expect(within(card).getAllByTestId('needs-list-open-chat')).toHaveLength(2))
    await userEvent.click(within(card).getAllByTestId('needs-list-open-chat')[0])
    expect(onOpenChat).toHaveBeenCalledWith('lead')
    expect(store.getState().chat.mainComposerAppend).toBeNull()
  })
})

describe('a chat whose asks are labelled questions', () => {
  it('opens the card with one entry per label, its label and its line', async () => {
    mount()
    await userEvent.click(numberOf('labels'))
    const card = await screen.findByTestId('needs-me-card')
    await waitFor(() => expect(entries(card)).toHaveLength(2))
    expect(within(card).getAllByTestId('needs-list-label').map(l => l.textContent)).toEqual(['Q1a', 'Q1b'])
    expect(entries(card)[0].textContent).toContain('Which tea goes on the menu?')
    expect(entries(card)[1].textContent).toContain('Which cups do we use?')
    expect(within(card).queryByTestId('needs-list-more')).toBeNull()
  })

  it('a counted label the reply does not hold is the line that says it waits in the chat', async () => {
    mount()
    await userEvent.click(numberOf('store'))
    const card = await screen.findByTestId('needs-me-card')
    await waitFor(() => expect(within(card).getByTestId('needs-list-more').textContent).toContain('1 more waits in the chat'))
    expect(entries(card)).toHaveLength(2)
  })

  it('an options line is its one entry', async () => {
    mount()
    await userEvent.click(numberOf('choice'))
    const card = await screen.findByTestId('needs-me-card')
    await waitFor(() => expect(entries(card)).toHaveLength(1))
    expect(entries(card)[0].getAttribute('data-kind')).toBe('reply')
    expect(within(card).queryByTestId('needs-list-more')).toBeNull()
  })
})
