/**
 * The scene and the render the Bot tree tests share (ChatSidebar.botTree*.test.tsx).
 * Each test file mocks `../api/client`, `../hooks/useIsMobile` and `framer-motion`
 * from ./botTreeRigState before importing this module, and calls `setUpBotTreeRig()`.
 *
 * The scene: the Bot Wren's thread, its home folder holding a tree of chats (two
 * leads with chats below them, a chat whose opener closed, an orphan, one opened
 * from outside the folder, one the person made), a chat outside it, and a plain
 * folder whose chats have the same shape.
 */
import { afterEach, beforeEach, vi } from 'vitest'
import { act, fireEvent, render, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { MemoryRouter, useLocation } from 'react-router-dom'
import { createTestStore } from './helpers'
import { resetBotTreeRig, rig } from './botTreeRigState'
import { ThemeProvider } from '../hooks/useTheme'
import ChatSidebar from '../pages/ChatSidebar'
import { sseSlots } from '../store/dashboardSlice'
import { isChatPageSurface } from '../utils/channelOrigin'
import type { RootState } from '../store'
import type { ChatSlot } from '../types'

export const NOW = Date.parse('2026-12-08T12:00:00Z')
export const at = (min: number) => new Date(NOW - min * 60_000).toISOString()

export const BOT = 'member-wren'
export const HOME = 'f-wren'
export const GARDEN = 'f-garden'

export type Extra = Record<string, unknown>
/** A chat in the Bot's folder, opened by `opener` (a key) or by nobody. */
export const botChat = (key: string, title: string, mins: number, opener: string | null, extra: Extra = {}) => ({
  key, title, running: false, messages: 4, agent: 'Wren', last_ts: at(mins), last_turn_ts: at(mins), folder_id: HOME,
  ...(opener ? { parent: { slot: opener, key: opener }, created_by: opener, mate_root: BOT, mate_dispatched_by: opener } : {}),
  ...extra,
})
export const thread = (extra: Extra = {}) => ({
  key: BOT, title: 'Wren', running: false, messages: 40, mode: 'member', surface: 'member', agent: 'Wren',
  bot_sessions_listed: true, last_ts: at(3), ...extra,
})

/** The scene, newest first inside every level. `waits` puts wait fields on chats by key. */
export function scene(waits: Record<string, Extra> = {}, threadExtra: Extra = {}): ChatSlot[] {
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
export const BOT_CHATS = ['lead-harbor', 'atlas-build', 'parser-helper', 'harbor-fix', 'inbox', 'lead-atlas', 'atlas-docs',
  'atlas-late', 'orphan', 'via-outside', 'mine', 'lead-cedar']

export const folders = (collapsed = false) => [
  { id: HOME, name: 'Wren', order: 0, mate_home: true, owner_app: 'member:default', collapsed },
  { id: GARDEN, name: 'Garden', order: 1, collapsed: false },
]

/** Wren's roster row: the Bot whose memory store owns the home (`member:default`). */
export const WREN_ROSTER_ROW = { name: 'Wren', slug: 'wren', memory_store: 'default', slot_key: BOT }

/** The rows the chat page hands the list: a Bot's thread lives on the Bots page, so
 *  it is in the store's slots and no row here (`chatPageSlots`). */
const listed = (rows: ChatSlot[]) => rows.filter(s => isChatPageSurface(s.surface ?? s.mode))

export const where = { path: '' }
function LocationProbe() {
  const loc = useLocation()
  where.path = loc.pathname + loc.search
  return null
}

export interface RenderOpts {
  folders?: Record<string, unknown>[]
  slotActivity?: Record<string, unknown>
  /** The chats the person has not read. */
  unread?: string[]
  /** The question cards the chat store holds, by slot. */
  pendingQuestions?: Record<string, unknown>
}

export function renderSidebar(list: ChatSlot[], opts: RenderOpts = {}) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
  rig.folders = opts.folders ?? folders()
  qc.setQueryData(['chat-folders'], rig.folders)
  qc.setQueryData(['kirocrewConfig'], rig.config)
  const unread = opts.unread ?? []
  const store = createTestStore({
    dashboard: {
      status: {}, connected: true, slots: list, approvalMode: 'normal',
      channelTrusted: false, refreshTrigger: 0, unreadSlots: unread, updateProgress: null,
      slotsLoaded: true,
      subagentRunning: {}, subagentDetails: {}, subagentText: {},
      sessionDefaultColor: null, sessionColorsMode: 'tint', sessionColorsPalette: 'horizon', sessionColorsIntensity: 'clear',
    } as unknown as RootState['dashboard'],
    chat: {
      activeSlot: null, slotStatusDetail: {}, workflowRuns: {}, subagents: {}, slotActivity: opts.slotActivity ?? {}, automations: {},
      pendingQuestions: opts.pendingQuestions ?? {}, restoredQuestionNotices: {},
    } as unknown as RootState['chat'],
  })
  const onSelectSlot = vi.fn()
  const view = (rows: ChatSlot[]) => (
    <QueryClientProvider client={qc}>
      <Provider store={store}>
        <ThemeProvider>
          <MemoryRouter initialEntries={['/chat']}>
            <LocationProbe />
            <ChatSidebar
              slots={listed(rows) as never} activeSlot={null} unreadSlots={unread} onSelectSlot={onSelectSlot}
              history={[]} historyHasMore={false} defaultAgent="" installedAgents={[]}
            />
          </MemoryRouter>
        </ThemeProvider>
      </Provider>
    </QueryClientProvider>
  )
  const utils = render(view(list))
  /** A new frame from the gateway: the store and the list's props both move. */
  const rerenderSlots = (rows: ChatSlot[]) => {
    act(() => { store.dispatch(sseSlots(rows)) })
    utils.rerender(view(rows))
  }
  return { ...utils, store, qc, onSelectSlot, rerenderSlots }
}

/** Every drawn row of a chat, so a test can say it is drawn once. */
export const rowsOf = (c: HTMLElement, key: string) => [...c.querySelectorAll<HTMLElement>(`[data-slot-key="${key}"] .session-row`)]
export const rowOf = (c: HTMLElement, key: string) => c.querySelector<HTMLElement>(`[data-slot-key="${key}"] .session-row`)
/** Drawn and not inside a folded body. */
export const shown = (el: Element | null) => !!el && el.closest('[aria-hidden="true"]') === null
export const nodeOf = (c: HTMLElement, key: string) => c.querySelector<HTMLElement>(`[data-testid="bot-tree-node-${key}"]`)
/** The key of the tree row a row hangs under, or the root for a row under the thread. */
export const placedUnder = (c: HTMLElement, key: string) => {
  const node = nodeOf(c, key)
  const parent = node?.parentElement?.closest<HTMLElement>('[data-bot-tree-node]')
  return node ? (parent?.dataset.botTreeNode ?? 'root') : null
}
export const toggleOf = (c: HTMLElement, key: string) => c.querySelector<HTMLElement>(`[data-testid="bot-tree-toggle-${key}"]`)
export const markOf = (c: HTMLElement) => c.querySelector<HTMLElement>(`[data-testid="bot-thread-mark-${HOME}"]`)
/** The root's face, the control that folds the whole tree. */
export const faceOf = (c: HTMLElement) => c.querySelector<HTMLElement>(`[data-testid="folder-collapse-${HOME}"]`)?.closest('button') ?? null
export const chipOf = (c: HTMLElement) => c.querySelector<HTMLElement>('[data-testid="needs-you-off-chip"]')
export const groupKeys = (c: HTMLElement) =>
  [...c.querySelectorAll('[data-testid="needs-you-group"] [data-slot-key]')].map(n => n.getAttribute('data-slot-key'))
export const isLoud = (c: HTMLElement, key: string) => rowOf(c, key)?.classList.contains('session-needs-you') ?? false
export const ready = async (c: HTMLElement, key = 'lead-atlas') => {
  await waitFor(() => { if (!rowOf(c, key)) throw new Error(`no row for ${key} yet`) })
}
/** The pointer comes onto the list over `key`'s row, and leaves it. */
export const hover = (c: HTMLElement, key: string) => fireEvent.pointerOver(rowOf(c, key)!, { pointerType: 'mouse', bubbles: true })
export const leave = (c: HTMLElement) => fireEvent.pointerLeave(c.querySelector('.sidebar-inner')!, { pointerType: 'mouse' })

/** The clock and the rig, fresh for every test of the calling file. */
export function setUpBotTreeRig() {
  beforeEach(() => {
    vi.useFakeTimers({ toFake: ['Date'] })
    vi.setSystemTime(NOW)
    where.path = ''
    resetBotTreeRig()
  })
  afterEach(() => {
    vi.useRealTimers()
    localStorage.clear()
    vi.clearAllMocks()
  })
}
