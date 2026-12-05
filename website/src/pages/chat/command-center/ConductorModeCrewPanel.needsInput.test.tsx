/**
 * Conductor mode Board > Status > Needs your input: each ledger item a worker said
 * waits on the PERSON and carries the conductor's current ask record shows what is
 * needed, why, the answers and the pick. A worker question with no current record
 * is the conductor's: it is not listed and not counted. A button fills the chat box and never sends.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'
import { createTestStore } from '../../../test/helpers'
import { sseSlots } from '../../../store/dashboardSlice'
import { crewBoardQueryKey, type WorkBoardResponse } from '../../../api/crewBoard'
import { mergeReplyIntoDraft } from '../../../utils/chatDrafts'

const api = vi.hoisted(() => ({ crewWorkers: vi.fn(), resumeChatSlot: vi.fn(), crewBoard: vi.fn(), crewBoardAction: vi.fn(), sessionSummary: vi.fn(), sendMessage: vi.fn() }))
vi.mock('../../../api/client', () => ({ api }))
vi.mock('../../../hooks/usePanelTabs', () => ({ openPanelView: vi.fn() }))

import ConductorModeCrewPanel, { personAsks } from './ConductorModeCrewPanel'
import { CrewWorkersTab, crewWorkersQueryKey } from './CrewWorkerList'
import type { WorkBoardItem } from '../../../api/crewBoard'
import { i18next } from '../../../i18n/all'
import zh from '../../../i18n/locales/zh-CN.json'

const ASK = { what: 'Pick the tea for the menu', why: 'Only you know the guests', options: [{ label: 'Oolong', outcome: 'ships today' }, { label: 'Green', outcome: '' }], pick: 'Oolong', pick_why: 'already stocked', written_at: '2026-10-30T00:06:00Z' }

/** A question the conductor vetted: it carries a current ask record. */
const ITEM = (over: Partial<WorkBoardItem>): WorkBoardItem => ({
  schema: 1, item_id: 'it_q', title: 'Pick a tea', acceptance: { kind: 'human_approval' }, state: 'open', verdict: null,
  decision: '', round: 1, fails: 0, status: 'question', summary: 'Which tea goes on the menu: oolong or green?', artifacts: {}, pr: null,
  last_report_at: '2026-10-30T00:05:00Z', created_at: '2026-10-30T00:00:00Z', closed_at: null, decided_at: null,
  orphaned: false, stale: false, acceptance_concrete: true, outstanding: true, terminal: false, alive: 'idle', events: [],
  reason: 'needs_human', awaits_person: true, ask: ASK, ...over,
} as WorkBoardItem)

const BOARD = { conductor: { schema: 1, slot_key: 'root-1', goal: 'Plan the launch.', round: 1, depth: 0, parent_item: null, created_at: '' }, conductor_alive: 'idle', items: [] as WorkBoardItem[], take_over_available: false }

/** A Radix menu trigger opens on a mouse pointerdown. */
function openMenu(el: HTMLElement) {
  fireEvent.pointerDown(el, { pointerType: 'mouse', button: 0, ctrlKey: false })
}

function renderWith(ui: React.ReactElement, slots: unknown[] = []) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const store = createTestStore({ dashboard: { slots } } as never)
  const view = render(<QueryClientProvider client={qc}><Provider store={store}>{ui}</Provider></QueryClientProvider>)
  return { store, qc, view }
}

describe('Conductor mode Needs your input', () => {
  beforeEach(() => {
    api.crewWorkers.mockResolvedValue({ root: 'root-1', workers: [] })
    api.sessionSummary.mockResolvedValue({ enabled: false, stale: false, intents: [], constraints: [], generated_at: null, user_turns: null, last_activity: null })
  })
  afterEach(() => vi.clearAllMocks())

  it('a worker question with no current ask record is the conductor\'s: not listed, not counted', async () => {
    api.crewBoard.mockResolvedValue({ ...BOARD, items: [ITEM({ ask: undefined, awaits_person: false })], asks: { it_q: ['Oolong'] } })
    renderWith(<ConductorModeCrewPanel root="root-1" viewing="root-1" active onAct={vi.fn()} />)
    expect(await screen.findByTestId('conductor-mode-milestone')).toBeInTheDocument()
    expect(screen.queryByTestId('conductor-mode-person-ask')).toBeNull()
    expect(screen.getByTestId('conductor-mode-needs-you')).toHaveAttribute('data-count', '0')
    expect(screen.queryByText('Which tea goes on the menu: oolong or green?', { selector: '[data-testid="conductor-mode-needs-you"] *' })).toBeNull()
    // Its milestone is not the person's.
    expect(screen.getByTestId('conductor-mode-milestone')).not.toHaveAttribute('data-state', 'needs_you')
  })

  it("with an ask record: the story's own row in Needs you quotes what it asks, not the worker's words", async () => {
    api.crewBoard.mockResolvedValue({ ...BOARD, items: [ITEM({})] })
    renderWith(<ConductorModeCrewPanel root="root-1" viewing="root-1" active onAct={vi.fn()} />)
    const row = await screen.findByTestId('conductor-mode-person-ask')
    expect(row).toHaveTextContent('Pick a tea')
    expect(within(row).getByTestId('conductor-mode-person-ask-text')).toHaveTextContent('Asks: Pick the tea for the menu')
    expect(row).not.toHaveTextContent('Which tea goes on the menu')
    // The ask is the story's own row, once, in Needs you, yellow.
    const needsYou = screen.getByTestId('conductor-mode-needs-you')
    expect(needsYou).toHaveAttribute('data-count', '1')
    expect(within(needsYou).getByTestId('conductor-mode-person-ask')).toBe(row)
    expect(row).toHaveAttribute('data-tone', 'warn')
    expect(screen.queryByTestId('board-story')).toBeNull()
  })

  it("the row shows the record's why, each answer's outcome and the recommendation, drawn as the sidebar's card draws it", async () => {
    api.crewBoard.mockResolvedValue({ ...BOARD, items: [ITEM({})] })
    renderWith(<ConductorModeCrewPanel root="root-1" viewing="root-1" active onAct={vi.fn()} />)
    const row = await screen.findByTestId('conductor-mode-person-ask')
    const record = within(row).getByTestId('ask-record')
    // The row's "Asks:" line already says what it asks.
    expect(within(record).queryByTestId('ask-record-what')).toBeNull()
    expect(within(record).getByTestId('ask-record-why')).toHaveTextContent('Why it needs you: Only you know the guests')
    expect(within(record).getAllByTestId('ask-record-outcome').map(o => o.textContent)).toEqual(['Leads to: ships today'])
    const picked = within(record).getAllByTestId('ask-record-option').filter(o => o.getAttribute('data-pick') === 'true')
    expect(picked).toHaveLength(1)
    expect(picked[0]).toHaveTextContent('Oolong')
    expect(within(picked[0]).getByTestId('ask-record-recommended')).toHaveTextContent('Recommended')
    expect(within(record).getByTestId('ask-record-pick-why')).toHaveTextContent('Why this one: already stocked')
    // Read-only on the Board: its Reply menu is where an answer is chosen.
    expect(within(record).queryByTestId('ask-record-answer')).toBeNull()
  })

  it('shows one small Reply; the rest unfolds under it, nothing lost', async () => {
    const report = { id: 'r1', ts: '2026-10-30T00:05:00Z', item_id: 'it_q', kind: 'report', status: 'question', text: '' }
    api.crewBoard.mockResolvedValue({ ...BOARD, items: [ITEM({ events: [report] as never })], asks: { it_q: ['Oolong', 'Green'] } })
    const onAct = vi.fn()
    renderWith(<ConductorModeCrewPanel root="root-1" viewing="root-1" active onAct={onAct} />)
    const row = await screen.findByTestId('conductor-mode-person-ask')
    // Folded: one Reply button, as in the mock.
    expect(within(row).queryByTestId('conductor-mode-person-ask-actions')).toBeNull()
    const reply = within(row).getByTestId('conductor-mode-person-ask-unfold')
    expect(reply).toHaveTextContent(/^Reply$/)
    expect(reply).toHaveAttribute('aria-expanded', 'false')
    expect(within(row).queryByTestId('conductor-mode-person-ask-answers')).toBeNull()
    expect(within(row).queryByTestId('conductor-mode-person-ask-hint')).toBeNull()
    expect(within(row).queryByTestId('conductor-mode-person-ask-dismiss')).toBeNull()
    fireEvent.click(reply)
    // Unfolded, and nothing written: the Board's own controls, the line that says
    // nothing is sent, and Skip.
    expect(onAct).not.toHaveBeenCalled()
    expect(reply).toHaveAttribute('aria-expanded', 'true')
    const actions = within(row).getByTestId('conductor-mode-person-ask-actions')
    expect(within(actions).getAllByRole('button')).toHaveLength(2)
    expect(within(actions).getByTestId('conductor-mode-person-ask-reply')).toHaveTextContent('Write a reply')
    expect(within(row).getByTestId('conductor-mode-person-ask-hint')).toHaveTextContent('Pick an answer to draft it in your chat box.')
    expect(within(row).getByTestId('conductor-mode-person-ask-dismiss')).toBeInTheDocument()
    openMenu(within(row).getByTestId('conductor-mode-person-ask-answers'))
    expect((await screen.findAllByTestId('conductor-mode-person-ask-option')).map(b => b.textContent)).toEqual(['Oolong', 'Green'])
    // Pressed again, Reply folds it.
    fireEvent.click(reply)
    expect(reply).toHaveAttribute('aria-expanded', 'false')
    expect(within(row).queryByTestId('conductor-mode-person-ask-actions')).toBeNull()
  })

  it('a button fills the chat box with the item reference and never sends', async () => {
    api.crewBoard.mockResolvedValue({ ...BOARD, items: [ITEM({})] })
    const onAct = vi.fn()
    renderWith(<ConductorModeCrewPanel root="root-1" viewing="root-1" active onAct={onAct} />)
    fireEvent.click(await screen.findByTestId('conductor-mode-person-ask-unfold'))
    openMenu(await screen.findByTestId('conductor-mode-person-ask-answers'))
    fireEvent.click(await screen.findByRole('menuitem', { name: 'Oolong' }))
    expect(onAct).toHaveBeenLastCalledWith('About "Pick a tea" (it_q): Oolong')
    fireEvent.click(screen.getByTestId('conductor-mode-person-ask-reply'))
    expect(onAct).toHaveBeenLastCalledWith('About "Pick a tea" (it_q): ')
    expect(api.sendMessage).not.toHaveBeenCalled()
  })

  /** The chat box, filled exactly as the chat page fills it (`insertDashboardReply`). */
  function mountWithChatBox() {
    let box = ''
    const report = { id: 'r1', ts: '2026-10-30T00:05:00Z', item_id: 'it_q', kind: 'report', status: 'question', text: '' }
    api.crewBoard.mockResolvedValue({ ...BOARD, items: [ITEM({ events: [report] as never })], asks: { it_q: ['Oolong'] } })
    api.crewBoardAction.mockResolvedValue({ ok: true, action: 'dismiss', item_id: 'it_q' })
    renderWith(<ConductorModeCrewPanel root="root-1" viewing="root-1" active onAct={text => { box = mergeReplyIntoDraft(box, text) }} />)
    return () => box
  }

  it('Reply, then a suggested answer, puts one paragraph in the chat box', async () => {
    const box = mountWithChatBox()
    fireEvent.click(await screen.findByRole('button', { name: 'Reply' }))
    openMenu(await screen.findByTestId('conductor-mode-person-ask-answers'))
    fireEvent.click(await screen.findByRole('menuitem', { name: 'Oolong' }))
    expect(box()).toBe('About "Pick a tea" (it_q): Oolong')
  })

  it('Reply, then Skip question, leaves the chat box empty', async () => {
    const box = mountWithChatBox()
    fireEvent.click(await screen.findByRole('button', { name: 'Reply' }))
    fireEvent.click(await screen.findByTestId('conductor-mode-person-ask-dismiss'))
    await waitFor(() => expect(api.crewBoardAction).toHaveBeenCalledWith('root-1', 'it_q', 'dismiss', 'r1'))
    expect(box()).toBe('')
  })

  it('no offered answers: Write a reply alone, no menu', async () => {
    api.crewBoard.mockResolvedValue({ ...BOARD, items: [ITEM({ ask: { ...ASK, options: [], pick: '', pick_why: '' } })] })
    renderWith(<ConductorModeCrewPanel root="root-1" viewing="root-1" active onAct={vi.fn()} />)
    fireEvent.click(await screen.findByTestId('conductor-mode-person-ask-unfold'))
    expect(screen.getByTestId('conductor-mode-person-ask-reply')).toBeInTheDocument()
    expect(screen.queryByTestId('conductor-mode-person-ask-answers')).toBeNull()
  })

  it("a record with no options borrows goal-board's offered labels", async () => {
    api.crewBoard.mockResolvedValue({ ...BOARD, items: [ITEM({ ask: { ...ASK, options: [], pick: '', pick_why: '' } })], asks: { it_q: ['Oolong', 'Green'] } })
    renderWith(<ConductorModeCrewPanel root="root-1" viewing="root-1" active onAct={vi.fn()} />)
    fireEvent.click(await screen.findByTestId('conductor-mode-person-ask-unfold'))
    openMenu(await screen.findByTestId('conductor-mode-person-ask-answers'))
    expect((await screen.findAllByTestId('conductor-mode-person-ask-option')).map(b => b.textContent)).toEqual(['Oolong', 'Green'])
  })

  // Skipped: the fork's Board shows an ask record's answers in its Reply menu, not the Status view's why, outcome and pick.
  it.skip('options without a pick: no answer is marked', async () => {
    api.crewBoard.mockResolvedValue({ ...BOARD, items: [ITEM({ ask: { ...ASK, pick: '', pick_why: '' } })] })
    renderWith(<ConductorModeCrewPanel root="root-1" viewing="root-1" active onAct={vi.fn()} />)
    expect(await screen.findAllByTestId('conductor-mode-person-ask-option')).toHaveLength(2)
    expect(screen.queryByTestId('conductor-mode-person-ask-pick')).toBeNull()
    expect(screen.queryByTestId('conductor-mode-person-ask-pick-why')).toBeNull()
  })

  // Skipped: the fork's Board shows an ask record's answers in its Reply menu, not the Status view's why, outcome and pick.
  it.skip('reads in Chinese: the ask record labels', async () => {
    await i18next.changeLanguage('zh-CN')
    try {
      api.crewBoard.mockResolvedValue({ ...BOARD, items: [ITEM({})] })
      renderWith(<ConductorModeCrewPanel root="root-1" viewing="root-1" active onAct={vi.fn()} />)
      const crew = zh.components.crewMode
      expect(await screen.findByTestId('conductor-mode-person-ask-why')).toHaveTextContent(crew.conductor_mode_ask_why.replace('{{why}}', 'Only you know the guests'))
      expect(screen.getByTestId('conductor-mode-person-ask-pick')).toHaveTextContent(crew.conductor_mode_ask_pick)
      expect(screen.getByTestId('conductor-mode-person-ask-pick-why')).toHaveTextContent(crew.conductor_mode_ask_pick_why.replace('{{why}}', 'already stocked'))
    } finally {
      await i18next.changeLanguage('en')
    }
  })

  it('a newer report (the board drops the stale record) takes the item off the list', async () => {
    api.crewBoard.mockResolvedValue({ ...BOARD, items: [ITEM({})] })
    const { qc } = renderWith(<ConductorModeCrewPanel root="root-1" viewing="root-1" active onAct={vi.fn()} />)
    await screen.findByTestId('conductor-mode-person-ask')
    api.crewBoard.mockResolvedValue({ ...BOARD, items: [ITEM({ ask: undefined, awaits_person: false, summary: 'Also the cups?' })] })
    await qc.invalidateQueries()
    await waitFor(() => expect(screen.queryByTestId('conductor-mode-person-ask')).toBeNull())
    expect(screen.getByTestId('conductor-mode-needs-you')).toHaveAttribute('data-count', '0')
  })

  it('says nothing waits when nothing does', async () => {
    api.crewBoard.mockResolvedValue({ ...BOARD, items: [ITEM({ status: 'progress', reason: null, outstanding: false, awaits_person: false })] })
    renderWith(<ConductorModeCrewPanel root="root-1" viewing="root-1" active onAct={vi.fn()} />)
    expect(await screen.findByTestId('conductor-mode-milestone')).toBeInTheDocument()
    // An empty section stays as one quiet line.
    expect(within(screen.getByTestId('conductor-mode-needs-you')).getByTestId('board-section-none')).toHaveTextContent('none')
    expect(screen.queryByTestId('conductor-mode-person-ask')).toBeNull()
    expect(screen.getByTestId('conductor-mode-needs-you')).toHaveAttribute('data-count', '0')
  })

  it('an item leaves once answered', async () => {
    api.crewBoard.mockResolvedValue({ ...BOARD, items: [ITEM({})] })
    const { qc } = renderWith(<ConductorModeCrewPanel root="root-1" viewing="root-1" active onAct={vi.fn()} />)
    await screen.findByTestId('conductor-mode-person-ask')
    // Answered (a decision, or the person's steer): the board read stops flagging it.
    api.crewBoard.mockResolvedValue({ ...BOARD, items: [ITEM({ decided_at: '2026-10-30T00:06:00Z', outstanding: false, awaits_person: false })] })
    await qc.invalidateQueries()
    await waitFor(() => expect(screen.getByTestId('conductor-mode-needs-you')).toHaveAttribute('data-empty', 'true'))
    expect(screen.queryByTestId('conductor-mode-person-ask')).toBeNull()
  })

  it('with a crew member on screen the item shows its answers read-only and offers to open the main chat', async () => {
    api.crewBoard.mockResolvedValue({ ...BOARD, items: [ITEM({})] })
    const { store } = renderWith(<ConductorModeCrewPanel root="root-1" viewing="w-1" active onAct={vi.fn()} />, [{ key: 'root-1', title: 'Root', crew_mode_root: true, messages: 2 }, { key: 'w-1', title: 'Worker', crew_root: 'root-1' }])
    const row = await screen.findByTestId('conductor-mode-person-ask')
    expect(row).toHaveTextContent('Pick a tea')
    expect(within(row).queryByTestId('conductor-mode-person-ask-reply')).toBeNull()
    // The record's answers are drawn once, by the record itself, as text: none is a button.
    expect(within(row).getAllByTestId('ask-record-label').map(o => o.tagName)).toEqual(['SPAN', 'SPAN'])
    expect(within(row).queryAllByRole('button', { name: /Oolong|Green/ })).toEqual([])
    expect(within(row).getByTestId('conductor-mode-person-ask-open-main')).toHaveTextContent('Back to main chat')
    fireEvent.click(within(row).getByTestId('conductor-mode-person-ask-open-main'))
    expect(store.getState().chat.activeSlot).toBe('root-1')
  })

  // F6: the read-only branch draws each answer once.
  it('with a crew member on screen each answer label appears once', async () => {
    api.crewBoard.mockResolvedValue({ ...BOARD, items: [ITEM({})] })
    renderWith(<ConductorModeCrewPanel root="root-1" viewing="w-1" active onAct={vi.fn()} />, [{ key: 'root-1', title: 'Root', crew_mode_root: true, messages: 2 }, { key: 'w-1', title: 'Worker', crew_root: 'root-1' }])
    const row = await screen.findByTestId('conductor-mode-person-ask')
    expect(within(row).getAllByText('Oolong')).toHaveLength(1)
    expect(within(row).getAllByText('Green')).toHaveLength(1)
  })

  it("read-only, a record with no answers of its own lists goal-board's offered labels once", async () => {
    api.crewBoard.mockResolvedValue({ ...BOARD, items: [ITEM({ ask: { ...ASK, options: [], pick: '', pick_why: '' } })], asks: { it_q: ['Oolong', 'Green'] } })
    renderWith(<ConductorModeCrewPanel root="root-1" viewing="w-1" active onAct={vi.fn()} />, [{ key: 'root-1', title: 'Root', crew_mode_root: true, messages: 2 }, { key: 'w-1', title: 'Worker', crew_root: 'root-1' }])
    const row = await screen.findByTestId('conductor-mode-person-ask')
    expect(within(row).getAllByTestId('conductor-mode-person-ask-option').map(o => o.textContent)).toEqual(['Oolong', 'Green'])
  })

  it('with the main chat closed, the row reopens it from its saved transcript', async () => {
    api.crewBoard.mockResolvedValue({ ...BOARD, items: [ITEM({})] })
    api.resumeChatSlot.mockResolvedValue({ ok: false })
    renderWith(<ConductorModeCrewPanel root="root-1" viewing="w-1" active onAct={vi.fn()} />, [{ key: 'w-1', title: 'Worker', crew_root: 'root-1' }])
    const row = await screen.findByTestId('conductor-mode-person-ask')
    expect(within(row).getByTestId('conductor-mode-person-ask-open-main')).toHaveTextContent('Open main chat')
    fireEvent.click(within(row).getByTestId('conductor-mode-person-ask-open-main'))
    expect(api.resumeChatSlot).toHaveBeenCalled()
  })

  it('a refused skip (a newer ask arrived) says so on the card and keeps it', async () => {
    const report = { id: 'r1', ts: '2026-10-30T00:05:00Z', item_id: 'it_q', kind: 'report', status: 'question', text: '' }
    api.crewBoard.mockResolvedValue({ ...BOARD, items: [ITEM({ events: [report] as never })] })
    api.crewBoardAction.mockRejectedValue(new Error('Nothing was skipped: this ask changed or was answered since the page loaded.'))
    renderWith(<ConductorModeCrewPanel root="root-1" viewing="root-1" active onAct={vi.fn()} />)
    fireEvent.click(await screen.findByTestId('conductor-mode-person-ask-unfold'))
    fireEvent.click(await screen.findByTestId('conductor-mode-person-ask-dismiss'))
    expect(await screen.findByRole('alert')).toHaveTextContent('Nothing was skipped: this ask changed or was answered since the page loaded.')
    expect(screen.getByTestId('conductor-mode-person-ask')).toBeInTheDocument()
  })

  it('"Skip question" dismisses the ask it shows on the server and the card leaves', async () => {
    const report = { id: 'r1', ts: '2026-10-30T00:05:00Z', item_id: 'it_q', kind: 'report', status: 'question', text: '' }
    api.crewBoard.mockResolvedValue({ ...BOARD, items: [ITEM({ events: [report] as never })] })
    api.crewBoardAction.mockImplementation(async () => {
      // The server wrote the person's steer: the next read no longer flags it.
      api.crewBoard.mockResolvedValue({ ...BOARD, items: [ITEM({ awaits_person: false, outstanding: false, events: [{ id: 'e1', ts: '2026-10-30T00:06:00Z', item_id: 'it_q', kind: 'steer', status: null, text: '' }] as never })] })
      return { ok: true, action: 'dismiss', item_id: 'it_q' }
    })
    renderWith(<ConductorModeCrewPanel root="root-1" viewing="root-1" active onAct={vi.fn()} />)
    fireEvent.click(await screen.findByTestId('conductor-mode-person-ask-unfold'))
    const close = await screen.findByRole('button', { name: 'Skip "Pick a tea" without replying' })
    expect(close).toHaveTextContent('Skip question')
    // What skipping does is on the card, not only in a tooltip.
    expect(screen.getByTestId('conductor-mode-person-ask-dismiss-note')).toHaveTextContent('It comes back only if it asks again.')
    fireEvent.click(close)
    await waitFor(() => expect(api.crewBoardAction).toHaveBeenCalledWith('root-1', 'it_q', 'dismiss', 'r1'))
    await waitFor(() => expect(screen.getByTestId('conductor-mode-needs-you')).toHaveAttribute('data-empty', 'true'))
    expect(screen.queryByTestId('conductor-mode-person-ask')).toBeNull()
    expect(screen.getByTestId('conductor-mode-needs-you')).toHaveAttribute('data-count', '0')
  })

  it('a worker running again is working, not waiting on you', async () => {
    api.crewBoard.mockResolvedValue({ ...BOARD, items: [ITEM({ alive: 'running', awaits_person: false })] })
    renderWith(<ConductorModeCrewPanel root="root-1" viewing="root-1" active onAct={vi.fn()} />)
    const line = await screen.findByTestId('conductor-mode-milestone')
    expect(line).toHaveAttribute('data-state', 'running')
    expect(line.closest('[data-section]')).toHaveAttribute('data-section', 'working')
    expect(screen.getByTestId('conductor-mode-needs-you')).toHaveAttribute('data-count', '0')
  })

  /** One root, mounted with the board read and the slot row given; then every board
   *  re-read is held back, so a slot push moves only the live slot row. Its crew list
   *  binds worker `w-tool` to the story (`bound`), answers without it because it was
   *  read before the bind (`late`), never answers (`loading`) or fails (`failed`).
   *  `flagged` stories carry a stray `approval_waiting`, which no board read sends and
   *  no Board may read. Each test takes its own root: a push re-read another test left
   *  pending for its root would swallow this one's. */
  async function mountHeld(rootKey: string, { asks, list = 'bound', flagged = [] }: { asks: boolean; list?: 'bound' | 'late' | 'loading' | 'failed'; flagged?: string[] }) {
    const quiet = { status: 'progress', reason: null, awaits_person: false, outstanding: false, alive: 'running' } as const
    const stories = [ITEM(quiet), ...(flagged.includes('it_old') ? [ITEM({ ...quiet, item_id: 'it_old', title: 'Old ask' })] : [])]
    const tool = { key: 'w-tool', title: 'Tool worker', agent: 'kirocrew-worker', status: 'working', group: 'working', last_activity: '', ledger_item: 'it_q', created_by: rootKey }
    if (list === 'bound') api.crewWorkers.mockResolvedValue({ root: rootKey, workers: [tool] })
    else if (list === 'late') api.crewWorkers.mockResolvedValue({ root: rootKey, workers: [] })
    else if (list === 'loading') api.crewWorkers.mockImplementation(() => new Promise(() => {}))
    else api.crewWorkers.mockRejectedValue(Object.assign(new Error('crew list down'), { status: 500 }))
    api.crewBoard.mockResolvedValue({ ...BOARD, items: stories.map(s => (flagged.includes(s.item_id) ? { ...s, approval_waiting: true } : s)) })
    const root = { key: rootKey, title: 'Root', crew_mode_root: true, messages: 1 }
    const idle = { key: 'w-tool', title: 'Tool worker', crew_root: rootKey, running: true, pending_approval: false, messages: 1 }
    const asking = { ...idle, pending_approval: true, pending_approval_info: { origin: 'native', tool: 'shell', tool_input: 'ls', request_id: 'req-1', request_mid: 'm1' } }
    const { store, qc } = renderWith(<ConductorModeCrewPanel root={rootKey} viewing={rootKey} active onAct={vi.fn()} />, [root, asks ? asking : idle])
    await screen.findByTestId('board-moves')
    await waitFor(() => expect(qc.getQueryData(crewBoardQueryKey(rootKey)) as WorkBoardResponse).toBeTruthy())
    if (list === 'bound' || list === 'late') await waitFor(() => expect(qc.getQueryData(crewWorkersQueryKey(rootKey))).toBeTruthy())
    else if (list === 'failed') await waitFor(() => expect(qc.getQueryState(crewWorkersQueryKey(rootKey))?.status).toBe('error'))
    else await waitFor(() => expect(api.crewWorkers).toHaveBeenCalled())
    const held: unknown[] = []
    api.crewBoard.mockImplementation(() => new Promise(resolve => { held.push(resolve) }))
    return { push: (slot: typeof idle) => act(() => { store.dispatch(sseSlots([root, slot] as never)) }), idle, asking, held }
  }
  const working = () => screen.getByTestId('board-section-working')
  const needsYou = () => screen.getByTestId('conductor-mode-needs-you')
  const inWorking = (title: string) => within(working()).queryByText(title)

  it('with the crew list still loading, a story stays in Working beside its card, and stays there at the decision, as on the base', async () => {
    const { push, idle } = await mountHeld('root-loading', { asks: true, list: 'loading', flagged: ['it_q'] })
    await waitFor(() => expect(within(needsYou()).getAllByTestId('crew-approval-card')).toHaveLength(1))
    expect(needsYou()).toHaveAttribute('data-count', '1')
    expect(inWorking('Pick a tea')).not.toBeNull()
    push(idle)
    await waitFor(() => expect(needsYou()).toHaveAttribute('data-count', '0'))
    expect(screen.queryByTestId('crew-approval-card')).toBeNull()
    expect(inWorking('Pick a tea')).not.toBeNull()
    expect(working()).toHaveAttribute('data-count', '1')
  })

  it('with the crew list failed and no card on screen, a story stays in Working, as on the base', async () => {
    await mountHeld('root-failed', { asks: false, list: 'failed', flagged: ['it_q'] })
    expect(screen.queryByTestId('crew-approval-card')).toBeNull()
    expect(inWorking('Pick a tea')).not.toBeNull()
    expect(needsYou()).toHaveAttribute('data-count', '0')
  })

  it('one card stands for one story: a second flagged story nobody is bound to stays in Working, as on the base', async () => {
    await mountHeld('root-two', { asks: true, flagged: ['it_q', 'it_old'] })
    await waitFor(() => expect(inWorking('Pick a tea')).toBeNull())
    expect(needsYou()).toHaveAttribute('data-count', '1')
    expect(inWorking('Old ask')).not.toBeNull()
    expect(working()).toHaveAttribute('data-count', '1')
  })

  it('with the crew list read before the worker was bound, a story stays in Working beside its card, as on the base', async () => {
    await mountHeld('root-late', { asks: true, list: 'late', flagged: ['it_q'] })
    await waitFor(() => expect(within(needsYou()).getAllByTestId('crew-approval-card')).toHaveLength(1))
    expect(needsYou()).toHaveAttribute('data-count', '1')
    expect(inWorking('Pick a tea')).not.toBeNull()
  })

  it('an ask moves the story into its card at once, before the board re-read', async () => {
    const { push, asking, held } = await mountHeld('root-ask', { asks: false })
    expect(within(working()).getByText('Pick a tea')).toBeTruthy()
    push(asking)
    await waitFor(() => expect(within(working()).queryByText('Pick a tea')).toBeNull())
    expect(needsYou()).toHaveAttribute('data-count', '1')
    expect(within(needsYou()).getAllByTestId('crew-approval-card')).toHaveLength(1)
    expect(screen.queryByTestId('board-story')).toBeNull()
    // The board has not answered since the push.
    await waitFor(() => expect(held).toHaveLength(1))
  })

  it('a decision puts the story back in Working at once, before the board re-read', async () => {
    const { push, idle, held } = await mountHeld('root-decide', { asks: true, flagged: ['it_q'] })
    await waitFor(() => expect(within(needsYou()).getAllByTestId('crew-approval-card')).toHaveLength(1))
    expect(within(working()).queryByText('Pick a tea')).toBeNull()
    push(idle)
    await waitFor(() => expect(within(working()).getByText('Pick a tea')).toBeTruthy())
    expect(needsYou()).toHaveAttribute('data-count', '0')
    expect(screen.queryByTestId('crew-approval-card')).toBeNull()
    await waitFor(() => expect(held).toHaveLength(1))
  })

  it('keeps the All projects link under Moves, Steps and Workers alike', async () => {
    api.crewBoard.mockResolvedValue({ ...BOARD, items: [ITEM({})] })
    renderWith(<MemoryRouter><ConductorModeCrewPanel root="root-1" viewing="root-1" active onAct={vi.fn()} /></MemoryRouter>)
    await screen.findByTestId('board-moves')
    for (const view of ['moves', 'steps', 'workers']) {
      fireEvent.click(screen.getByTestId(`conductor-mode-view-${view}`))
      await waitFor(() => expect(screen.getByTestId('conductor-mode-crew-panel')).toHaveAttribute('data-view', view))
      expect(screen.getByTestId('board-all-projects-link')).toHaveAttribute('href', '/crew-board')
    }
    expect(screen.getByTestId('conductor-mode-list')).toContainElement(screen.getByTestId('board-all-projects-link'))
  })

  it('the Board tab hands its composer insert to the panel', async () => {
    api.crewBoard.mockResolvedValue({ ...BOARD, items: [ITEM({})] })
    const onAct = vi.fn()
    renderWith(<CrewWorkersTab slot="root-1" active onAct={onAct} />, [{ key: 'root-1', title: 'Root' }])
    fireEvent.click(await screen.findByTestId('conductor-mode-person-ask-unfold'))
    fireEvent.click(screen.getByTestId('conductor-mode-person-ask-reply'))
    expect(onAct).toHaveBeenCalledWith('About "Pick a tea" (it_q): ')
  })
})

describe('personAsks', () => {
  it("reads the board's own awaits_person flag", () => {
    expect(personAsks([ITEM({})])).toHaveLength(1)
    expect(personAsks([ITEM({ awaits_person: false })])).toHaveLength(0)
    // An older gateway sends no flag: nothing is listed rather than guessed.
    expect(personAsks([ITEM({ awaits_person: undefined })])).toHaveLength(0)
    // A worker question the conductor has not vetted is not the person's.
    expect(personAsks([ITEM({ ask: undefined })])).toHaveLength(0)
  })

  it('leaves an item whose tool approval already has its own card', () => {
    expect(personAsks([ITEM({ reason: 'approval', status: 'blocked' })], new Set(['it_q']))).toHaveLength(0)
  })
})
