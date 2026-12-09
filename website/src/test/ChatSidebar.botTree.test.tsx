/**
 * A Bot's folder in the folder list is that Bot's tree: the folder row is the
 * Bot's thread (the root), and every chat in the folder hangs under the chat that
 * opened it, at every depth. A row that holds chats folds by its arrow alone and
 * says how many it holds; as first seen only the root is unfolded. No chat leaves
 * the list, and only the thread's row says that something waits on the person.
 * Plain folders stay flat.
 */
import { describe, it, expect, vi } from 'vitest'
import { act, fireEvent, waitFor, within } from '@testing-library/react'
import { rig } from './botTreeRigState'

vi.mock('framer-motion', async () => (await import('./botTreeRigState')).framerMotionMock())
vi.mock('../components/ProjectPicker', () => ({ default: () => null }))
vi.mock('../pages/chat/ChatSettings', () => ({
  loadChatConfig: () => ({ tagColumnsEnabled: false, confirmCloseSession: false }),
  saveChatConfig: vi.fn(),
}))
vi.mock('../api/client', async () => (await import('./botTreeRigState')).apiClientMock())
vi.mock('../hooks/useIsMobile', async () => (await import('./botTreeRigState')).isMobileMock())

Object.defineProperty(window, 'matchMedia', {
  writable: true,
  value: vi.fn().mockImplementation((q: string) => ({
    matches: false, media: q, onchange: null,
    addListener: vi.fn(), removeListener: vi.fn(),
    addEventListener: vi.fn(), removeEventListener: vi.fn(), dispatchEvent: vi.fn(),
  })),
})

import {
  BOT_CHATS, GARDEN, HOME, NOW, at, chipOf, faceOf, folders, groupKeys, markOf, nodeOf, placedUnder, ready, renderSidebar,
  rowOf, rowsOf, scene, setUpBotTreeRig, shown, toggleOf, where, type Extra, type RenderOpts,
} from './botTreeRig'

setUpBotTreeRig()

describe('a Bot folder is its tree', () => {
  it('keeps every chat of the folder, each drawn once, the root counting what the folder counts, each placed under its nearest open opener', async () => {
    const { container } = renderSidebar(scene())
    await ready(container)
    // The root's number is the folder's number today: every chat filed there.
    expect(container.querySelector(`[data-folder-row="${HOME}"]`)?.textContent).toContain(String(BOT_CHATS.length))
    // Every chat is one tree row holding one session row: none dropped, none drawn twice.
    for (const key of BOT_CHATS) {
      expect(container.querySelectorAll(`[data-testid="bot-tree-node-${key}"]`), key).toHaveLength(1)
      expect(rowsOf(container, key), key).toHaveLength(1)
    }
    // Every level, by the chat that opened it.
    expect(placedUnder(container, 'lead-atlas')).toBe('root')
    expect(placedUnder(container, 'atlas-build')).toBe('lead-atlas')
    expect(placedUnder(container, 'parser-helper')).toBe('atlas-build')
    // An opener that closed: under the nearest open ancestor the gateway named.
    expect(placedUnder(container, 'atlas-late')).toBe('lead-atlas')
    // An opener outside the folder: under its nearest ancestor in the folder.
    expect(placedUnder(container, 'via-outside')).toBe('lead-atlas')
    // An orphan and a chat the person made: directly under the thread.
    expect(placedUnder(container, 'orphan')).toBe('root')
    expect(placedUnder(container, 'mine')).toBe('root')
    // A row's number is every chat below it, at every level.
    expect(container.querySelector('[data-testid="bot-tree-count-lead-atlas"]')?.textContent).toBe('5')
    expect(container.querySelector('[data-testid="bot-tree-count-atlas-build"]')?.textContent).toBe('1')
    // A lead with no chats has no arrow and no number: it reads as a lead by its title.
    expect(toggleOf(container, 'lead-cedar')).toBeNull()
    expect(container.querySelector('[data-testid="bot-tree-count-lead-cedar"]')).toBeNull()
  })

  it('shows the root and its direct children as first seen, nothing deeper', async () => {
    const { container } = renderSidebar(scene())
    await ready(container)
    for (const key of ['lead-harbor', 'inbox', 'lead-atlas', 'orphan', 'mine', 'lead-cedar']) expect(shown(nodeOf(container, key)), key).toBe(true)
    for (const key of ['atlas-build', 'parser-helper', 'harbor-fix', 'atlas-docs']) {
      expect(nodeOf(container, key), key).not.toBeNull()
      expect(shown(nodeOf(container, key)), key).toBe(false)
    }
    expect(toggleOf(container, 'lead-atlas')?.getAttribute('aria-expanded')).toBe('false')
  })

  it('folds a chat by its arrow alone; a click elsewhere on the row opens the chat; the fold survives a reload', async () => {
    const first = renderSidebar(scene())
    await ready(first.container)
    const arrow = toggleOf(first.container, 'lead-atlas')!
    expect(arrow.getAttribute('title')).toBe('Unfold Lead: Atlas (5 chats inside)')
    fireEvent.click(arrow)
    expect(arrow.getAttribute('aria-expanded')).toBe('true')
    expect(arrow.getAttribute('title')).toBe('Fold Lead: Atlas (5 chats inside)')
    expect(shown(nodeOf(first.container, 'atlas-build'))).toBe(true)
    expect(first.onSelectSlot).not.toHaveBeenCalled()
    // The row's own click opens the chat and folds nothing.
    fireEvent.click(rowOf(first.container, 'lead-atlas')!)
    expect(first.onSelectSlot).toHaveBeenCalledWith('lead-atlas')
    expect(arrow.getAttribute('aria-expanded')).toBe('true')
    first.unmount()
    const second = renderSidebar(scene())
    await ready(second.container)
    expect(toggleOf(second.container, 'lead-atlas')?.getAttribute('aria-expanded')).toBe('true')
    expect(shown(nodeOf(second.container, 'atlas-build'))).toBe(true)
  })

  it('names the arrow by what a press does and how many chats the row holds, folded and unfolded', async () => {
    const { container } = renderSidebar(scene())
    await ready(container)
    const node = nodeOf(container, 'lead-atlas')!
    const arrow = toggleOf(container, 'lead-atlas')!
    expect(within(node).getByRole('button', { name: 'Unfold Lead: Atlas (5 chats inside)' })).toBe(arrow)
    fireEvent.click(arrow)
    expect(within(node).getByRole('button', { name: 'Fold Lead: Atlas (5 chats inside)' })).toBe(arrow)
  })

  it('opens the thread from the root row; the arrow on the Bot face folds the root', async () => {
    const { container } = renderSidebar(scene())
    await ready(container)
    fireEvent.click(container.querySelector(`[data-testid="bot-thread-open-${HOME}"]`)!)
    expect(where.path).toBe('/members?member=Wren')
    expect(faceOf(container)?.getAttribute('aria-expanded')).toBe('true')
    expect(shown(nodeOf(container, 'lead-atlas'))).toBe(true)
    // Pressing the face folds the whole tree, the folder's own saved fold.
    fireEvent.click(faceOf(container)!)
    await waitFor(() => expect(faceOf(container)?.getAttribute('aria-expanded')).toBe('false'))
    expect(rig.folders.find(f => f.id === HOME)?.collapsed).toBe(true)
    await waitFor(() => expect(shown(nodeOf(container, 'lead-atlas'))).toBe(false))
    // Pressing it again unfolds it.
    fireEvent.click(faceOf(container)!)
    await waitFor(() => expect(shown(nodeOf(container, 'lead-atlas'))).toBe(true))
  })

  it('"Collapse all folders" folds each root and leaves every fold below it as it was', async () => {
    const { container, findByTestId } = renderSidebar(scene())
    await ready(container)
    fireEvent.click(toggleOf(container, 'lead-atlas')!)
    const stored = Object.fromEntries(Object.keys(localStorage).map(k => [k, localStorage.getItem(k)]))
    fireEvent.keyDown(container.querySelector('[data-ui-location="sessions.list-menu"]')!, { key: 'Enter' })
    fireEvent.click(await findByTestId('collapse-all-folders'))
    await waitFor(() => expect(rig.collapseAll.calls).toBe(1))
    // The root's fold is the folder's saved flag, so it has landed once the folder
    // list refetched after the write; the row is read only after that.
    await waitFor(() => expect(rig.collapseAll.servedAfter).toBeGreaterThan(0))
    await waitFor(() => expect(faceOf(container)?.getAttribute('aria-expanded')).toBe('false'))
    expect(Object.fromEntries(Object.keys(localStorage).map(k => [k, localStorage.getItem(k)]))).toEqual(stored)
    expect(toggleOf(container, 'lead-atlas')?.getAttribute('aria-expanded')).toBe('true')
  })

  it('nests by opener inside a Bot folder, while a plain folder with the same shape stays flat', async () => {
    const { container } = renderSidebar(scene())
    await ready(container)
    expect(placedUnder(container, 'atlas-docs')).toBe('lead-atlas')
    for (const key of ['garden-plan', 'garden-beds', 'garden-seeds']) {
      expect(rowOf(container, key), key).not.toBeNull()
      expect(shown(rowOf(container, key)), key).toBe(true)
      expect(nodeOf(container, key), key).toBeNull()
      expect(toggleOf(container, key), key).toBeNull()
    }
  })
})

describe('only the thread row says something waits', () => {
  it('marks the root alone; no chat under it is marked, folded or unfolded', async () => {
    const { container } = renderSidebar(scene({ 'parser-helper': { needs_input: true } }))
    await ready(container)
    expect(markOf(container)?.textContent).toContain('Needs your answer · in Atlas')
    const unmarked = () => {
      for (const key of BOT_CHATS) {
        const row = rowOf(container, key)
        expect(row, key).not.toBeNull()
        expect(row!.classList.contains('session-needs-you'), key).toBe(false)
        expect(within(row!).queryByTestId('session-needs-you'), key).toBeNull()
      }
    }
    unmarked()
    fireEvent.click(toggleOf(container, 'lead-atlas')!)
    fireEvent.click(toggleOf(container, 'atlas-build')!)
    expect(shown(rowOf(container, 'parser-helper'))).toBe(true)
    unmarked()
  })

  it('names the lead in the mark without the "Lead: " its title carries; the lead\'s row and arrow keep the whole title', async () => {
    const { container } = renderSidebar(scene({ 'parser-helper': { needs_input: true } }))
    await ready(container)
    expect(markOf(container)?.textContent).toContain('Needs your answer · in Atlas')
    expect(markOf(container)?.textContent).not.toContain('Lead:')
    expect(rowOf(container, 'lead-atlas')?.querySelector('[data-session-title]')?.textContent).toBe('Lead: Atlas')
    expect(toggleOf(container, 'lead-atlas')?.getAttribute('title')).toBe('Unfold Lead: Atlas (5 chats inside)')
  })

  it('names a top-level row whose title does not start with "Lead: " by its whole title in the mark', async () => {
    const { container } = renderSidebar(scene({ mine: { needs_input: true, title: 'Leadership notes' } }))
    await ready(container)
    expect(markOf(container)?.textContent).toContain('Needs your answer · in Leadership notes')
  })

  it('counts two waiting chats, naming the lead only when both sit under it', async () => {
    const one = renderSidebar(scene({ 'parser-helper': { needs_input: true }, 'atlas-docs': { needs_input: true } }))
    await ready(one.container)
    expect(markOf(one.container)?.textContent).toContain('2 need your answer · in Atlas')
    one.unmount()
    const two = renderSidebar(scene({ 'parser-helper': { needs_input: true }, 'harbor-fix': { needs_input: true } }))
    await ready(two.container)
    const text = markOf(two.container)?.textContent ?? ''
    expect(text).toContain('2 need your answer')
    expect(text).not.toContain(' · in ')
  })

  it('counts the thread once on the Needs you chip, never the chats below it', async () => {
    rig.config = { dashboard: { needs_you_group: false } }
    const { container } = renderSidebar(scene({ 'parser-helper': { needs_input: true }, 'harbor-fix': { pending_approval: true } }))
    await ready(container)
    await waitFor(() => expect(chipOf(container)?.textContent).toBe('Needs you1'))
  })

  it('counts the thread once when it waits itself and chats below it wait too', async () => {
    rig.config = { dashboard: { needs_you_group: false } }
    const { container } = renderSidebar(scene({ 'parser-helper': { needs_input: true }, 'harbor-fix': { pending_approval: true } }, { needs_input: true }))
    await ready(container)
    await waitFor(() => expect(chipOf(container)?.textContent).toBe('Needs you1'))
    expect(markOf(container)?.textContent).toContain('3 need your answer')
  })

  it('lifts no chat of the tree into a collapsed folder\'s strip, and keeps the mark on the folded root', async () => {
    rig.config = { dashboard: { needs_you_group: false } }
    const { container } = renderSidebar(scene({ 'parser-helper': { needs_input: true } }), { folders: folders(true) })
    await ready(container)
    await waitFor(() => expect(markOf(container)?.textContent).toContain('Needs your answer · in Atlas'))
    expect(faceOf(container)?.getAttribute('aria-expanded')).toBe('false')
    expect(container.querySelector(`[data-testid="folder-waits-${HOME}"]`)).toBeNull()
    // Still once, in the root's closed body.
    expect(rowsOf(container, 'parser-helper')).toHaveLength(1)
    expect(shown(rowOf(container, 'parser-helper'))).toBe(false)
  })

  it('lists no chat of the tree while the Needs you filter narrows the list: the thread\'s row stands for them', async () => {
    localStorage.setItem('mc-session-needs-you-only', '1')
    const { container } = renderSidebar(scene({ 'parser-helper': { needs_input: true }, 'atlas-docs': { needs_input: true } }))
    await waitFor(() => expect(markOf(container)?.textContent).toContain('2 need your answer · in Atlas'))
    expect(groupKeys(container).filter(k => BOT_CHATS.includes(k ?? ''))).toEqual([])
    for (const key of BOT_CHATS) expect(rowsOf(container, key), key).toHaveLength(0)
  })

  it('lifts nothing under a Bot thread into the Needs you group, and keeps the thread row in its place', async () => {
    const { container } = renderSidebar(scene({ 'parser-helper': { needs_input: true } }))
    await ready(container)
    expect(container.querySelector('[data-testid="needs-you-group"] [data-slot-key="parser-helper"]')).toBeNull()
    expect(nodeOf(container, 'parser-helper')).not.toBeNull()
    // The thread row stays the Bot folder's own row, ahead of the plain folder.
    const homeRow = container.querySelector(`[data-folder-row="${HOME}"]`)!
    const gardenRow = container.querySelector(`[data-folder-row="${GARDEN}"]`)!
    expect(homeRow.compareDocumentPosition(gardenRow) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    expect(container.querySelector('[data-testid="needs-you-group"]')?.contains(homeRow) ?? false).toBe(false)
  })
})

describe('the mark line goes where the person can answer', () => {
  /** Atlas: docs pass's question card, as the chat store holds it. */
  const docsCard = { 'atlas-docs': { slot: 'atlas-docs', questions: [{ question: 'Keep the old page?', options: [{ label: 'Keep' }, { label: 'Drop' }] }] } }
  const approval = { pending_approval: true, pending_approval_info: { request_id: 'req-docs' } }
  const answeredInThread: [string, Extra, RenderOpts?][] = [
    ['a tool approval', approval],
    ['a question card', { needs_input: true }, { pendingQuestions: docsCard }],
  ]
  const answeredInChat: [string, Extra, RenderOpts?][] = [
    ['an options reply', { has_options: true, options: ['Ship it', 'Hold it'], options_ts: at(4) }],
    ['a labelled ask', { needs_you: { count: 1, oldest_ts: (NOW - 4 * 60_000) / 1000, first_words: 'Q1a Ship tonight?', row_id: 'm-1', kinds: ['labelled'] } }],
    ['a sub-agent approval', {}, { slotActivity: { 'atlas-docs': { subagents: { s1: { status: 'pending', approval_id: 'ap-1' } } } } }],
    // The thread's pane has no card for these, so the line does not send the person there.
    ['a tool approval the server named no request for', { pending_approval: true }],
    ['a question with no card in the store', { needs_input: true }],
    ['an approval on a chat stamped with another thread', { ...approval, mate_root: 'member-other' }],
  ]
  for (const [kind, extra, opts] of answeredInThread) {
    it(`opens the thread for ${kind}, with the hint "Answer it here"`, async () => {
      const { container, onSelectSlot } = renderSidebar(scene({ 'atlas-docs': extra }), opts)
      await ready(container)
      const mark = markOf(container)!
      expect(mark.getAttribute('title')).toBe('Answer it here')
      fireEvent.click(mark)
      expect(where.path).toBe('/members?member=Wren')
      expect(onSelectSlot).not.toHaveBeenCalled()
    })
  }
  for (const [kind, extra, opts] of answeredInChat) {
    it(`opens that chat at its ask for ${kind}; the row's name still opens the thread`, async () => {
      const { container, onSelectSlot } = renderSidebar(scene({ 'atlas-docs': extra }), opts)
      await ready(container)
      const mark = markOf(container)!
      expect(mark.getAttribute('title')).toBe('Open Atlas: docs pass at the question')
      fireEvent.click(mark)
      expect(onSelectSlot).toHaveBeenCalledWith('atlas-docs')
      expect(where.path).toBe('/chat')
      fireEvent.click(container.querySelector(`[data-testid="bot-thread-open-${HOME}"]`)!)
      expect(where.path).toBe('/members?member=Wren')
    })
  }

  it('opens a chat the person made at its ask when its tool approval waits', async () => {
    const { container, onSelectSlot } = renderSidebar(scene({ mine: approval }))
    await ready(container)
    const mark = markOf(container)!
    expect(mark.getAttribute('title')).toBe('Open My own note at the question')
    fireEvent.click(mark)
    expect(onSelectSlot).toHaveBeenCalledWith('mine')
    expect(where.path).toBe('/chat')
  })

  it('counts two waits of different kinds and opens the thread, picking neither, under the thread\'s open label', async () => {
    const { container, onSelectSlot } = renderSidebar(scene({
      'atlas-docs': { has_options: true, options: ['Ship it', 'Hold it'], options_ts: at(4) },
      'harbor-fix': approval,
    }))
    await ready(container)
    const mark = markOf(container)!
    expect(mark.textContent).toContain('2 need your answer')
    // The thread cannot answer the options reply, so the hint promises no answer there.
    expect(mark.getAttribute('title')).toBe('Open the thread with Wren')
    act(() => { fireEvent.click(mark) })
    expect(where.path).toBe('/members?member=Wren')
    expect(onSelectSlot).not.toHaveBeenCalled()
  })

  it('says "Answer it here" for two waits when the thread\'s pane shows both', async () => {
    const { container } = renderSidebar(scene({ 'atlas-docs': { needs_input: true }, 'harbor-fix': approval }), { pendingQuestions: docsCard })
    await ready(container)
    const mark = markOf(container)!
    expect(mark.textContent).toContain('2 need your answer')
    expect(mark.getAttribute('title')).toBe('Answer it here')
  })
})
