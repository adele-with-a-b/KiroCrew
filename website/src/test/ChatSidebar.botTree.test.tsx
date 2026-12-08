/**
 * A Bot's folder in the folder list is that Bot's tree: the folder row is the
 * Bot's thread (the root), and every chat in the folder hangs under the chat that
 * opened it, at every depth. A row that holds chats folds by its arrow alone and
 * says how many it holds; as first seen only the root is unfolded. No chat leaves
 * the list, and only the thread's row says that something waits on the person.
 * Plain folders stay flat.
 */
import { describe, it, expect, afterEach, beforeEach, vi } from 'vitest'
import { act, fireEvent, render, waitFor, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { MemoryRouter, useLocation } from 'react-router-dom'
import { createTestStore } from './helpers'
import { ThemeProvider } from '../hooks/useTheme'

vi.mock('framer-motion', async () => {
  const React = await import('react')
  const FRAMER_PROPS = new Set([
    'layout', 'layoutId', 'layoutScroll', 'initial', 'animate', 'exit',
    'transition', 'variants', 'whileHover', 'whileTap', 'whileInView',
    'drag', 'dragConstraints', 'dragElastic', 'onAnimationComplete',
  ])
  const make = (tag: string) =>
    React.forwardRef((props: Record<string, unknown>, ref: React.Ref<unknown>) => {
      const clean: Record<string, unknown> = {}
      for (const k of Object.keys(props)) {
        if (k === 'children' || FRAMER_PROPS.has(k)) continue
        clean[k] = props[k]
      }
      return React.createElement(tag, { ...clean, ref }, props.children as React.ReactNode)
    })
  const byTag = new Map<string, ReturnType<typeof make>>()
  const motion = new Proxy({}, {
    get: (_t, tag: string) => {
      if (!byTag.has(tag)) byTag.set(tag, make(tag))
      return byTag.get(tag)
    },
  })
  return {
    motion,
    AnimatePresence: ({ children }: { children?: React.ReactNode }) => React.createElement(React.Fragment, null, children),
    LayoutGroup: ({ children }: { children?: React.ReactNode }) => React.createElement(React.Fragment, null, children),
  }
})

vi.mock('../components/ProjectPicker', () => ({ default: () => null }))
vi.mock('../pages/chat/ChatSettings', () => ({
  loadChatConfig: () => ({ tagColumnsEnabled: false, confirmCloseSession: false }),
  saveChatConfig: vi.fn(),
}))
const gatewayFolders = vi.hoisted(() => ({ current: [] as unknown[] }))
// The owner's "Show “Needs you” at the top of Sessions": on unless a test says off.
const config = vi.hoisted(() => ({ current: { dashboard: { needs_you_group: true } } as Record<string, unknown> }))
// `servedAfter` counts the folder lists served after a "Collapse all folders"
// write: the refetch that write's settle asks for (`invalidateFoldersWhenIdle`).
const collapseAll = vi.hoisted(() => ({ calls: 0, servedAfter: 0 }))
vi.mock('../api/client', () => ({
  SEARCH_MIN_CHARS: 2,
  api: new Proxy({} as Record<string, unknown>, {
    get: (_t, prop) => (prop === 'chatFolders' ? () => {
      if (collapseAll.calls > 0) collapseAll.servedAfter += 1
      return Promise.resolve(gatewayFolders.current)
    }
      : prop === 'kirocrewConfig' ? () => Promise.resolve(config.current)
        // As the gateway does, one write closes every folder, so the refetch after
        // it serves them closed rather than painting the old open tree back.
        : prop === 'collapseAllChatFolders' ? () => {
          collapseAll.calls += 1
          gatewayFolders.current = (gatewayFolders.current as Record<string, unknown>[]).map(f => ({ ...f, collapsed: true }))
          return Promise.resolve({})
        }
          : vi.fn().mockResolvedValue([])),
  }),
}))

Object.defineProperty(window, 'matchMedia', {
  writable: true,
  value: vi.fn().mockImplementation((q: string) => ({
    matches: false, media: q, onchange: null,
    addListener: vi.fn(), removeListener: vi.fn(),
    addEventListener: vi.fn(), removeEventListener: vi.fn(), dispatchEvent: vi.fn(),
  })),
})

import ChatSidebar from '../pages/ChatSidebar'
import type { RootState } from '../store'
import type { ChatSlot } from '../types'

const NOW = Date.parse('2026-12-08T12:00:00Z')
const at = (min: number) => new Date(NOW - min * 60_000).toISOString()

const BOT = 'member-wren'
const HOME = 'f-wren'
const GARDEN = 'f-garden'

type Extra = Record<string, unknown>
/** A chat in the Bot's folder, opened by `opener` (a key) or by nobody. */
const botChat = (key: string, title: string, mins: number, opener: string | null, extra: Extra = {}) => ({
  key, title, running: false, messages: 4, agent: 'Wren', last_ts: at(mins), last_turn_ts: at(mins), folder_id: HOME,
  ...(opener ? { parent: { slot: opener, key: opener }, created_by: opener, mate_root: BOT, mate_dispatched_by: opener } : {}),
  ...extra,
})
const thread = (extra: Extra = {}) => ({
  key: BOT, title: 'Wren', running: false, messages: 40, mode: 'member', surface: 'member', agent: 'Wren',
  bot_sessions_listed: true, last_ts: at(3), ...extra,
})

/** The scene, newest first inside every level. `waits` puts wait fields on chats by key. */
function scene(waits: Record<string, Extra> = {}, threadExtra: Extra = {}): ChatSlot[] {
  const w = (key: string) => waits[key] ?? {}
  return [
    thread(threadExtra),
    botChat('lead-harbor', 'Lead: Harbor', 1, BOT, w('lead-harbor')),
    botChat('atlas-build', 'Atlas: build the parser', 2, 'lead-atlas', w('atlas-build')),
    botChat('parser-helper', 'Parser: grammar check', 3, 'atlas-build', w('parser-helper')),
    botChat('harbor-fix', 'Harbor: fix the upload', 5, 'lead-harbor', w('harbor-fix')),
    botChat('inbox', 'Inbox sweep', 6, BOT, w('inbox')),
    botChat('lead-atlas', 'Lead: Atlas', 9, BOT, w('lead-atlas')),
    botChat('atlas-docs', 'Atlas: docs pass', 14, 'lead-atlas', w('atlas-docs')),
    // Its opener closed: the gateway placed it under the nearest open ancestor.
    { ...botChat('atlas-late', 'Atlas: late helper', 16, null, w('atlas-late')),
      parent: { slot: 'chat-closed', key: 'lead-atlas', ancestor: true }, mate_root: BOT },
    // Its opener closed with no open ancestor left: an orphan.
    { ...botChat('orphan', 'Orphaned helper', 20, null, w('orphan')), parent: { slot: 'chat-gone', key: null }, mate_root: BOT },
    // Opened by a chat outside this folder, which Lead: Atlas opened.
    botChat('via-outside', 'Opened from outside', 22, 'outside', w('via-outside')),
    // One the person made in the folder themselves.
    botChat('mine', 'My own note', 25, null, w('mine')),
    botChat('lead-cedar', 'Lead: Cedar', 60, BOT, w('lead-cedar')),
    // Outside the Bot's folder, unfiled.
    { key: 'outside', title: 'Outside chat', running: false, messages: 4, agent: 'kirocrew', last_ts: at(30),
      parent: { slot: 'lead-atlas', key: 'lead-atlas' } },
    // A plain folder whose chats have the same shape: one opened the other two.
    { key: 'garden-plan', title: 'Garden planner', running: false, messages: 4, agent: 'kirocrew', last_ts: at(11), folder_id: GARDEN },
    { key: 'garden-beds', title: 'Garden: raised beds', running: false, messages: 4, agent: 'kirocrew', last_ts: at(8), folder_id: GARDEN,
      parent: { slot: 'garden-plan', key: 'garden-plan' }, created_by: 'garden-plan' },
    { key: 'garden-seeds', title: 'Garden: seed order', running: false, messages: 4, agent: 'kirocrew', last_ts: at(35), folder_id: GARDEN,
      parent: { slot: 'garden-plan', key: 'garden-plan' }, created_by: 'garden-plan' },
  ] as unknown as ChatSlot[]
}
const BOT_CHATS = ['lead-harbor', 'atlas-build', 'parser-helper', 'harbor-fix', 'inbox', 'lead-atlas', 'atlas-docs',
  'atlas-late', 'orphan', 'via-outside', 'mine', 'lead-cedar']

const folders = (collapsed = false) => [
  { id: HOME, name: 'Wren', order: 0, mate_home: true, owner_app: 'member:default', collapsed },
  { id: GARDEN, name: 'Garden', order: 1, collapsed: false },
]

const where = { path: '' }
function LocationProbe() {
  const loc = useLocation()
  where.path = loc.pathname + loc.search
  return null
}

function renderSidebar(list: ChatSlot[], opts: { folders?: unknown[]; slotActivity?: Record<string, unknown> } = {}) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
  gatewayFolders.current = opts.folders ?? folders()
  qc.setQueryData(['chat-folders'], gatewayFolders.current)
  qc.setQueryData(['kirocrewConfig'], config.current)
  const store = createTestStore({
    dashboard: {
      status: {}, connected: true, slots: list, approvalMode: 'normal',
      channelTrusted: false, refreshTrigger: 0, unreadSlots: [], updateProgress: null,
      slotsLoaded: true,
      subagentRunning: {}, subagentDetails: {}, subagentText: {},
      sessionDefaultColor: null, sessionColorsMode: 'tint', sessionColorsPalette: 'horizon', sessionColorsIntensity: 'clear',
    } as unknown as RootState['dashboard'],
    chat: {
      activeSlot: null, slotStatusDetail: {}, workflowRuns: {}, subagents: {}, slotActivity: opts.slotActivity ?? {}, automations: {},
    } as unknown as RootState['chat'],
  })
  const onSelectSlot = vi.fn()
  const view = () => (
    <QueryClientProvider client={qc}>
      <Provider store={store}>
        <ThemeProvider>
          <MemoryRouter initialEntries={['/chat']}>
            <LocationProbe />
            <ChatSidebar
              slots={list as never} activeSlot={null} unreadSlots={[]} onSelectSlot={onSelectSlot}
              history={[]} historyHasMore={false} defaultAgent="" installedAgents={[]}
            />
          </MemoryRouter>
        </ThemeProvider>
      </Provider>
    </QueryClientProvider>
  )
  const utils = render(view())
  return { ...utils, store, qc, onSelectSlot }
}

const rowOf = (c: HTMLElement, key: string) => c.querySelector<HTMLElement>(`[data-slot-key="${key}"] .session-row`)
/** Drawn and not inside a folded body. */
const shown = (el: Element | null) => !!el && el.closest('[aria-hidden="true"]') === null
const nodeOf = (c: HTMLElement, key: string) => c.querySelector<HTMLElement>(`[data-testid="bot-tree-node-${key}"]`)
/** The key of the tree row a row hangs under, or the root for a row under the thread. */
const placedUnder = (c: HTMLElement, key: string) => {
  const node = nodeOf(c, key)
  const parent = node?.parentElement?.closest<HTMLElement>('[data-bot-tree-node]')
  return node ? (parent?.dataset.botTreeNode ?? 'root') : null
}
const toggleOf = (c: HTMLElement, key: string) => c.querySelector<HTMLElement>(`[data-testid="bot-tree-toggle-${key}"]`)
const markOf = (c: HTMLElement) => c.querySelector<HTMLElement>(`[data-testid="bot-thread-mark-${HOME}"]`)
const ready = async (c: HTMLElement) => { await waitFor(() => expect(rowOf(c, 'lead-atlas')).not.toBeNull()) }

beforeEach(() => {
  vi.useFakeTimers({ toFake: ['Date'] })
  vi.setSystemTime(NOW)
  where.path = ''
  collapseAll.calls = 0
  collapseAll.servedAfter = 0
  config.current = { dashboard: { needs_you_group: true } }
})
afterEach(() => {
  vi.useRealTimers()
  localStorage.clear()
  vi.clearAllMocks()
})

describe('a Bot folder is its tree', () => {
  it('keeps every chat of the folder, the root counting what the folder counts, each placed under its nearest open opener', async () => {
    const { container } = renderSidebar(scene())
    await ready(container)
    // The root's number is the folder's number today: every chat filed there.
    expect(container.querySelector(`[data-folder-row="${HOME}"]`)?.textContent).toContain(String(BOT_CHATS.length))
    for (const key of BOT_CHATS) expect(nodeOf(container, key), key).not.toBeNull()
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

  it('opens the thread from the root row; the arrow on the Bot face folds the root', async () => {
    const { container } = renderSidebar(scene())
    await ready(container)
    fireEvent.click(container.querySelector(`[data-testid="bot-thread-open-${HOME}"]`)!)
    expect(where.path).toBe('/members?member=Wren')
    const face = container.querySelector<HTMLElement>(`[data-testid="folder-collapse-${HOME}"]`)!.closest('button')!
    expect(face.getAttribute('aria-expanded')).toBe('true')
  })

  it('"Collapse all folders" folds each root and leaves every fold below it as it was', async () => {
    const { container, findByTestId } = renderSidebar(scene())
    await ready(container)
    fireEvent.click(toggleOf(container, 'lead-atlas')!)
    const stored = Object.fromEntries(Object.keys(localStorage).map(k => [k, localStorage.getItem(k)]))
    fireEvent.keyDown(container.querySelector('[data-ui-location="sessions.list-menu"]')!, { key: 'Enter' })
    fireEvent.click(await findByTestId('collapse-all-folders'))
    await waitFor(() => expect(collapseAll.calls).toBe(1))
    // The root's fold is the folder's saved flag, so it has landed once the folder
    // list refetched after the write; the row is read only after that.
    await waitFor(() => expect(collapseAll.servedAfter).toBeGreaterThan(0))
    await waitFor(() => expect(container.querySelector(`[data-testid="folder-collapse-${HOME}"]`)!.closest('button')!.getAttribute('aria-expanded')).toBe('false'))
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
    expect(markOf(container)?.textContent).toContain('Needs your answer · in Lead: Atlas')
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

  it('counts two waiting chats, naming the lead only when both sit under it', async () => {
    const one = renderSidebar(scene({ 'parser-helper': { needs_input: true }, 'atlas-docs': { needs_input: true } }))
    await ready(one.container)
    expect(markOf(one.container)?.textContent).toContain('2 need your answer · in Lead: Atlas')
    one.unmount()
    const two = renderSidebar(scene({ 'parser-helper': { needs_input: true }, 'harbor-fix': { needs_input: true } }))
    await ready(two.container)
    const text = markOf(two.container)?.textContent ?? ''
    expect(text).toContain('2 need your answer')
    expect(text).not.toContain(' · in ')
  })

  it('counts the thread once on the Needs you chip, never the chats below it', async () => {
    config.current = { dashboard: { needs_you_group: false } }
    const { container, findByTestId } = renderSidebar(scene({ 'parser-helper': { needs_input: true }, 'harbor-fix': { pending_approval: true } }))
    await ready(container)
    expect((await findByTestId('needs-you-off-chip')).textContent).toContain('1')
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
  const answeredInThread: [string, Extra][] = [
    ['a tool approval', { pending_approval: true }],
    ['a question card', { needs_input: true }],
  ]
  const answeredInChat: [string, Extra, Record<string, unknown>?][] = [
    ['an options reply', { has_options: true, options: ['Ship it', 'Hold it'], options_ts: at(4) }],
    ['a labelled ask', { needs_you: { count: 1, oldest_ts: (NOW - 4 * 60_000) / 1000, first_words: 'Q1a Ship tonight?', row_id: 'm-1', kinds: ['labelled'] } }],
    ['a sub-agent approval', {}, { 'atlas-docs': { subagents: { s1: { status: 'pending', approval_id: 'ap-1' } } } }],
  ]
  for (const [kind, extra] of answeredInThread) {
    it(`opens the thread for ${kind}, with the hint "Answer it here"`, async () => {
      const { container, onSelectSlot } = renderSidebar(scene({ 'atlas-docs': extra }))
      await ready(container)
      const mark = markOf(container)!
      expect(mark.getAttribute('title')).toBe('Answer it here')
      fireEvent.click(mark)
      expect(where.path).toBe('/members?member=Wren')
      expect(onSelectSlot).not.toHaveBeenCalled()
    })
  }
  for (const [kind, extra, slotActivity] of answeredInChat) {
    it(`opens that chat at its ask for ${kind}; the row's name still opens the thread`, async () => {
      const { container, onSelectSlot } = renderSidebar(scene({ 'atlas-docs': extra }), { slotActivity })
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

  it('counts two waits of different kinds and opens the thread, picking neither', async () => {
    const { container, onSelectSlot } = renderSidebar(scene({
      'atlas-docs': { has_options: true, options: ['Ship it', 'Hold it'], options_ts: at(4) },
      'harbor-fix': { pending_approval: true },
    }))
    await ready(container)
    const mark = markOf(container)!
    expect(mark.textContent).toContain('2 need your answer')
    expect(mark.getAttribute('title')).toBe('Answer it here')
    act(() => { fireEvent.click(mark) })
    expect(where.path).toBe('/members?member=Wren')
    expect(onSelectSlot).not.toHaveBeenCalled()
  })
})
