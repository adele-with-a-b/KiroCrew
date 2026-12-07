/**
 * Chat sidebar under the owner's Needs you settings: the group on top of
 * Sessions (`dashboard.needs_you_group`, on by default) and the unread dot's
 * look (`dashboard.show_unread_dot` with `dashboard.unread_dot_style`: quiet by
 * default, bright, or off). With the group off the list is the one
 * ChatSidebar.needsYouGroup pins.
 */
import { describe, it, expect, afterEach, beforeEach, vi } from 'vitest'
import { act, fireEvent, render, waitFor, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'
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
        if (k === 'children') continue
        // The shared-element id is kept, so a test can read that a row is one
        // element across a move.
        if (k === 'layoutId') { clean['data-layout-id'] = props[k]; continue }
        if (FRAMER_PROPS.has(k)) continue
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
// The gateway's folders and the owner's settings are the test's own.
const served = vi.hoisted(() => ({ folders: [] as unknown[], dashboard: {} as Record<string, unknown> }))
vi.mock('../api/client', () => ({
  SEARCH_MIN_CHARS: 2,
  api: new Proxy({} as Record<string, unknown>, {
    get: (_t, prop) => (prop === 'chatFolders' ? () => Promise.resolve(served.folders)
      : prop === 'kirocrewConfig' ? () => Promise.resolve({ dashboard: served.dashboard }) : vi.fn().mockResolvedValue([])),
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
import { chatPageSlots } from '../pages/chat/page/pageEnvironment'
import { sseSlots } from '../store/dashboardSlice'
import type { RootState } from '../store'
import type { ChatSlot } from '../types'

const NOW = Date.parse('2026-11-26T11:42:00Z')
const at = (min: number) => new Date(NOW - min * 60_000).toISOString()

const asks = (key: string, title: string, min: number, words: string, folder?: string) =>
  ({ key, title, running: false, messages: 4, agent: 'kirocrew', ...(folder ? { folder_id: folder } : {}), last_ts: at(min),
    needs_you: { count: 1, oldest_ts: (NOW - min * 60_000) / 1000, first_words: words, row_id: `m-${key}`, kinds: ['labelled'] } })
const quiet = (key: string, title: string, min: number, folder?: string) =>
  ({ key, title, running: false, messages: 4, agent: 'kirocrew', ...(folder ? { folder_id: folder } : {}), last_message: 'Done', last_ts: at(min), needs_you: null })

// Three waits (34, 12 and 2 minutes old) among three quiet chats, one pinned, one unread.
const slots = [
  asks('train', 'Release train', 34, 'Q4a Ship 0.13.2 tonight?'),
  quiet('digest', 'Morning digest', 5),
  asks('flaky', 'Flaky test sweep', 12, 'Q2a Skip the flaky one?'),
  quiet('trip', 'Trip planner', 8),
  asks('docs', 'Docs site refresh', 2, 'Q1a Keep the old page?'),
  { ...quiet('pinned', 'Pinned notes', 20), pinned: true },
] as unknown as ChatSlot[]

function renderSidebar(list: ChatSlot[] = slots, opts: { folders?: unknown[]; unread?: string[]; dashboard?: Record<string, unknown> } = {}) {
  const unread = opts.unread ?? ['trip']
  served.folders = opts.folders ?? []
  served.dashboard = opts.dashboard ?? {}
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
  qc.setQueryData(['chat-folders'], served.folders)
  qc.setQueryData(['kirocrewConfig'], { dashboard: served.dashboard })
  const store = createTestStore({
    dashboard: {
      status: {}, connected: true, slots: list, approvalMode: 'normal',
      channelTrusted: false, refreshTrigger: 0, unreadSlots: unread, updateProgress: null,
      slotsLoaded: true,
      subagentRunning: {}, subagentDetails: {}, subagentText: {},
      sessionDefaultColor: null, sessionColorsMode: 'tint', sessionColorsPalette: 'horizon', sessionColorsIntensity: 'clear',
    } as unknown as RootState['dashboard'],
    chat: {
      activeSlot: null, slotStatusDetail: {}, workflowRuns: {}, subagents: {}, slotActivity: {}, automations: {},
    } as unknown as RootState['chat'],
  })
  const view = (rows: ChatSlot[]) => (
    <QueryClientProvider client={qc}>
      <Provider store={store}>
        <ThemeProvider>
          <MemoryRouter>
            {/* The chat page's rows, as the page passes them: a Bot's thread stays in the store only. */}
            <ChatSidebar
              slots={chatPageSlots(rows) as never} activeSlot={null} unreadSlots={unread}
              history={[]} historyHasMore={false} defaultAgent="" installedAgents={[]}
            />
          </MemoryRouter>
        </ThemeProvider>
      </Provider>
    </QueryClientProvider>
  )
  const utils = render(view(list))
  const rerenderSlots = (rows: ChatSlot[]) => {
    act(() => { store.dispatch(sseSlots(rows)) })
    utils.rerender(view(rows))
  }
  return { ...utils, rerenderSlots, qc }
}

const rowOf = (c: HTMLElement, key: string) => c.querySelectorAll<HTMLElement>(`[data-slot-key="${key}"] .session-row`)
const groupKeys = (c: HTMLElement) =>
  [...c.querySelectorAll('[data-testid="needs-you-group"] [data-slot-key]')].map(n => n.getAttribute('data-slot-key'))
const rowsOutsideGroup = (c: HTMLElement) =>
  [...c.querySelectorAll('[data-slot-key] .session-row')].filter(r => !r.closest('[data-testid="needs-you-group"]'))
const hover = (c: HTMLElement, key: string) => fireEvent.pointerOver(rowOf(c, key)[0], { pointerType: 'mouse', bubbles: true })
const leave = (c: HTMLElement) => fireEvent.pointerLeave(c.querySelector('.sidebar-inner')!, { pointerType: 'mouse' })

beforeEach(() => {
  vi.useFakeTimers({ toFake: ['Date'] })
  vi.setSystemTime(NOW)
})
afterEach(() => {
  vi.useRealTimers()
  localStorage.clear()
  vi.clearAllMocks()
})

describe('the Needs you group on top of Sessions, on by default', () => {
  it('draws the waiting chats on top, oldest first, under a header whose count is its rows', async () => {
    const { container } = renderSidebar()
    await waitFor(() => expect(groupKeys(container)).toEqual(['train', 'flaky', 'docs']))
    const header = container.querySelector<HTMLElement>('[data-testid="needs-you-group-header"]')!
    expect(header.textContent).toBe('Needs you3Oldest first')
    expect(within(header).getByTestId('needs-you-group-count').textContent).toBe(String(groupKeys(container).length))
    const group = container.querySelector<HTMLElement>('[data-testid="needs-you-group"]')!
    expect(group.getAttribute('role')).toBe('group')
    expect(group.getAttribute('aria-label')).toBe('Needs you: 3 chats wait on you')
    // The chip under the search field says the same number.
    expect(container.querySelector('[data-testid="needs-you-off-chip"]')?.textContent).toBe('Needs you3')
  })

  it('names the rest under Everything else, its count the rows drawn below', async () => {
    const { container } = renderSidebar()
    await waitFor(() => expect(container.querySelector('[data-testid="needs-you-rest-header"]')).toBeTruthy())
    expect(container.querySelector('[data-testid="needs-you-rest-header"]')!.textContent).toBe('Everything else3')
    expect(rowsOutsideGroup(container)).toHaveLength(3)
  })

  it('draws each waiting chat exactly once, and never in its usual place too', async () => {
    const { container } = renderSidebar()
    await waitFor(() => expect(groupKeys(container)).toHaveLength(3))
    for (const key of ['train', 'flaky', 'docs', 'digest', 'trip', 'pinned']) expect(rowOf(container, key)).toHaveLength(1)
    for (const key of ['train', 'flaky', 'docs']) expect(rowOf(container, key)[0].closest('[data-testid="needs-you-group"]')).toBeTruthy()
  })

  it('draws no group and no header while nothing waits', async () => {
    const { container } = renderSidebar(slots.map(s => ({ ...s, needs_you: null })) as ChatSlot[])
    await waitFor(() => expect(rowOf(container, 'train')).toHaveLength(1))
    expect(container.querySelector('[data-testid="needs-you-group"]')).toBeNull()
    expect(container.querySelector('[data-testid="needs-you-rest-header"]')).toBeNull()
  })

  it('turned off, leaves every waiting chat in its place, loud, with no group and no header', async () => {
    const { container } = renderSidebar(slots, { dashboard: { needs_you_group: false } })
    await waitFor(() => expect(rowOf(container, 'train')).toHaveLength(1))
    expect(container.querySelector('[data-testid="needs-you-group"]')).toBeNull()
    expect(container.querySelector('[data-testid="needs-you-group-header"]')).toBeNull()
    expect(container.querySelector('[data-testid="needs-you-rest-header"]')).toBeNull()
    for (const key of ['train', 'flaky', 'docs']) expect(rowOf(container, key)[0].classList.contains('session-needs-you')).toBe(true)
  })

  it('while the Needs you filter narrows, shows the filter\'s own list with no group headers', async () => {
    localStorage.setItem('mc-session-needs-you-only', '1')
    const { container } = renderSidebar()
    await waitFor(() => expect(container.querySelector('[data-testid="needs-you-hidden-note"]')).toBeTruthy())
    expect(groupKeys(container)).toEqual(['train', 'flaky', 'docs'])
    expect(container.querySelector('[data-testid="needs-you-group-header"]')).toBeNull()
    expect(container.querySelector('[data-testid="needs-you-rest-header"]')).toBeNull()
    expect(container.querySelector('[data-testid="filter-chip-needs_you"]')?.textContent).toContain('Needs you · 3')
  })

  it('keeps a chat that stops waiting under the pointer in its place, no longer waiting, until the pointer leaves', async () => {
    const view = renderSidebar()
    await waitFor(() => expect(groupKeys(view.container)).toHaveLength(3))
    hover(view.container, 'digest')
    view.rerenderSlots(slots.map(s => (s.key === 'flaky' ? { ...s, needs_you: null } : s)) as ChatSlot[])
    // Its look and the header's count follow at once; its place does not move.
    await waitFor(() => expect(rowOf(view.container, 'flaky')[0].classList.contains('session-needs-you')).toBe(false))
    expect(groupKeys(view.container)).toEqual(['train', 'flaky', 'docs'])
    expect(view.container.querySelector('[data-testid="needs-you-group-count"]')?.textContent).toBe('2')
    expect(view.container.querySelector('[data-testid="needs-you-group"]')!.getAttribute('aria-label')).toBe('Needs you: 2 chats wait on you')
    expect(rowOf(view.container, 'flaky')).toHaveLength(1)
    leave(view.container)
    await waitFor(() => expect(groupKeys(view.container)).toEqual(['train', 'docs']))
    expect(rowOf(view.container, 'flaky')).toHaveLength(1)
    expect(rowOf(view.container, 'flaky')[0].closest('[data-testid="needs-you-group"]')).toBeNull()
  })

  it('takes a chat that stops waiting out of the group at once while the pointer is elsewhere', async () => {
    const view = renderSidebar()
    await waitFor(() => expect(groupKeys(view.container)).toHaveLength(3))
    view.rerenderSlots(slots.map(s => (s.key === 'flaky' ? { ...s, needs_you: null } : s)) as ChatSlot[])
    await waitFor(() => expect(groupKeys(view.container)).toEqual(['train', 'docs']))
    expect(rowOf(view.container, 'flaky')).toHaveLength(1)
    expect(view.container.querySelector('[data-testid="needs-you-group-count"]')?.textContent).toBe('2')
  })

  it('moves a row between its place and the group as one element: one layout id in both', async () => {
    const view = renderSidebar()
    await waitFor(() => expect(groupKeys(view.container)).toHaveLength(3))
    const layoutIdOf = (key: string) => view.container.querySelector(`[data-slot-key="${key}"]`)!.getAttribute('data-layout-id')
    const inGroup = layoutIdOf('flaky')
    expect(inGroup).toBeTruthy()
    // The same id as a row in the list, so the two places share one namespace.
    expect(inGroup).toBe(layoutIdOf('digest')!.replace('digest', 'flaky'))
    view.rerenderSlots(slots.map(s => (s.key === 'flaky' ? { ...s, needs_you: null } : s)) as ChatSlot[])
    await waitFor(() => expect(groupKeys(view.container)).toEqual(['train', 'docs']))
    expect(layoutIdOf('flaky')).toBe(inGroup)
  })

  it('keeps keyboard focus on a row as it joins the group and as it leaves it', async () => {
    const view = renderSidebar()
    await waitFor(() => expect(groupKeys(view.container)).toHaveLength(3))
    act(() => { rowOf(view.container, 'trip')[0].focus() })
    expect(document.activeElement).toBe(rowOf(view.container, 'trip')[0])
    const waiting = slots.map(s => (s.key === 'trip' ? asks('trip', 'Trip planner', 1, 'Q8a Book it?') : s)) as unknown as ChatSlot[]
    view.rerenderSlots(waiting)
    await waitFor(() => expect(groupKeys(view.container)).toEqual(['train', 'flaky', 'docs', 'trip']))
    expect(document.activeElement).toBe(rowOf(view.container, 'trip')[0])
    view.rerenderSlots(slots)
    await waitFor(() => expect(groupKeys(view.container)).toEqual(['train', 'flaky', 'docs']))
    expect(document.activeElement).toBe(rowOf(view.container, 'trip')[0])
  })

  it('holds a chat that starts waiting in its place until the pointer leaves the list', async () => {
    const view = renderSidebar()
    await waitFor(() => expect(groupKeys(view.container)).toHaveLength(3))
    hover(view.container, 'digest')
    view.rerenderSlots(slots.map(s => (s.key === 'trip' ? asks('trip', 'Trip planner', 1, 'Q8a Book it?') : s)) as unknown as ChatSlot[])
    await waitFor(() => expect(view.container.querySelector('[data-testid="needs-you-off-chip"]')?.textContent).toBe('Needs you4'))
    // Nothing moves under the pointer: it is drawn once, where it was.
    expect(groupKeys(view.container)).toEqual(['train', 'flaky', 'docs'])
    expect(rowOf(view.container, 'trip')).toHaveLength(1)
    leave(view.container)
    await waitFor(() => expect(groupKeys(view.container)).toEqual(['train', 'flaky', 'docs', 'trip']))
    expect(rowOf(view.container, 'trip')).toHaveLength(1)
  })
})

describe("a Bot's thread, which has no row in this list, on the Needs you numbers", () => {
  // A Bot's thread (the Bots page's `member` slot) asking a labelled question, the
  // same thread with nothing open, and a session that Bot dispatched, waiting on a
  // tool approval. The page passes none of the thread's rows to the list.
  const pebble = { ...asks('member-pebble', 'Pebble', 30, 'Q1a Seal the pebble path before the rain?'), mode: 'member', agent: 'pebble', agent_kind: 'member' }
  const pebbleQuiet = { ...pebble, needs_you: null }
  const pebbleWorker = { ...asks('pebble-work', 'Path survey', 4, 'Bash · list the path'), mate_root: 'member-pebble', pending_approval: true }
  const fern = asks('fern', 'Fern bed', 11, 'Q1a Water the ferns before the frost?')
  const chip = (c: HTMLElement) => c.querySelector('[data-testid="needs-you-off-chip"]')?.textContent
  const header = (c: HTMLElement) => c.querySelector('[data-testid="needs-you-group-count"]')?.textContent
  // Each place that draws a number of waiting chats, as the number reads.
  const PLACES: [string, (c: HTMLElement) => string | undefined, (n: number) => string][] = [
    ['the chip under the search field', chip, n => `Needs you${n}`],
    ["the group's header", header, n => String(n)],
  ]
  const shown = async (list: unknown[], waiting: string[]) => {
    const view = renderSidebar(list as ChatSlot[])
    await waitFor(() => expect(groupKeys(view.container)).toEqual(waiting))
    return view.container
  }

  it.each(PLACES)("counts a Bot's thread whose row says it waits, on %s", async (_place, read, says) => {
    const c = await shown([fern, quiet('trip', 'Trip planner', 8), pebble], ['fern'])
    expect(read(c)).toBe(says(2))
    // The number counts the thread; the list draws no row for it.
    expect(rowOf(c, 'member-pebble')).toHaveLength(0)
  })

  it.each(PLACES)("does not count a Bot's thread that does not wait, on %s", async (_place, read, says) => {
    const c = await shown([fern, quiet('trip', 'Trip planner', 8), pebbleQuiet], ['fern'])
    expect(read(c)).toBe(says(1))
  })

  it.each(PLACES)("with no Bot's thread waiting, reads what it reads today, on %s", async (_place, read, says) => {
    // A quiet Bot whose session waits: that session is no row of the list, so it
    // counts on neither number, as before.
    const c = await shown([...slots, pebbleQuiet, pebbleWorker], ['train', 'flaky', 'docs'])
    expect(read(c)).toBe(says(3))
    expect(rowOf(c, 'pebble-work')).toHaveLength(0)
  })

  it.each(PLACES)("counts a Bot's thread that waits, and whose session waits too, as one chat, on %s", async (_place, read, says) => {
    const c = await shown([fern, pebble, pebbleWorker], ['fern'])
    expect(read(c)).toBe(says(2))
  })

  it("lands a click on the chip, with only a Bot's thread waiting, on the filter's empty list", async () => {
    const view = renderSidebar([quiet('trip', 'Trip planner', 8), pebble] as unknown as ChatSlot[])
    await waitFor(() => expect(chip(view.container)).toBe('Needs you1'))
    fireEvent.click(view.getByTestId('needs-you-off-chip'))
    await waitFor(() => expect(view.container.querySelector('[data-testid="filter-chip-needs_you"]')?.textContent).toContain('Needs you · 1'))
    expect(groupKeys(view.container)).toEqual([])
    expect(view.getByText('No sessions match')).toBeTruthy()
  })
})

describe('the Needs you group with folders', () => {
  // Made-up folders: Harbor open with two waits, Quill collapsed with one,
  // Pebble open whose only chat waits.
  const folders = [
    { id: 'f-harbor', name: 'Harbor', collapsed: false, order: 0 },
    { id: 'f-quill', name: 'Quill', collapsed: true, order: 1 },
    { id: 'f-pebble', name: 'Pebble', collapsed: false, order: 2 },
  ]
  const filed = [
    asks('h-cond', 'Harbor conductor', 40, 'Q2a Merge the dock fix?', 'f-harbor'),
    asks('h-docs', 'Harbor docs', 10, 'Q5a Keep the old page?', 'f-harbor'),
    quiet('h-idle', 'Harbor idle', 30, 'f-harbor'),
    asks('q-import', 'Import parser', 25, 'Q1a Drop the CSV path?', 'f-quill'),
    quiet('q-two', 'Quill two', 50, 'f-quill'),
    quiet('q-three', 'Quill three', 60, 'f-quill'),
    asks('p-lone', 'Pebble lone', 5, 'Q3a Ship it?', 'f-pebble'),
    asks('loose', 'Loose ask', 15, 'Q7a Rename it?'),
    quiet('loose-quiet', 'Loose quiet', 45),
  ] as unknown as ChatSlot[]

  it('gathers the waits of every folder oldest first, each naming its folder, and leaves no folder strip', async () => {
    const { container } = renderSidebar(filed, { folders, unread: [] })
    await waitFor(() => expect(groupKeys(container)).toEqual(['h-cond', 'q-import', 'loose', 'h-docs', 'p-lone']))
    const crumb = (key: string) => rowOf(container, key)[0].querySelector('[data-testid="session-row-folder-crumb"]')?.textContent ?? null
    expect(crumb('h-cond')).toBe('Harbor')
    expect(crumb('q-import')).toBe('Quill')
    expect(crumb('p-lone')).toBe('Pebble')
    expect(crumb('loose')).toBeNull()
    for (const key of ['h-cond', 'h-docs', 'q-import', 'p-lone', 'loose']) expect(rowOf(container, key)).toHaveLength(1)
    // A collapsed folder's wait is in the group, so the folder draws no strip of its own.
    expect(container.querySelector('[data-testid^="folder-waits-"]')).toBeNull()
    expect(container.querySelector('[data-testid="needs-you-rest-header"]')!.textContent).toBe('Everything else4')
  })

  it('keeps the header, count and new-chat row of a folder whose only chats wait', async () => {
    const { container } = renderSidebar(filed, { folders, unread: [] })
    await waitFor(() => expect(groupKeys(container)).toHaveLength(5))
    const pebble = container.querySelector<HTMLElement>('[data-folder-row="f-pebble"]')
    expect(pebble).toBeTruthy()
    expect(pebble!.textContent).toContain('Pebble')
    // Its body draws no row, so it offers a new chat there as an empty folder does.
    expect(container.querySelector('[data-testid="folder-empty-new-chat-f-pebble"]')).toBeTruthy()
    expect(container.querySelector<HTMLElement>('[data-folder-row="f-quill"]')!.textContent).toContain('3')
  })
})

describe('the Needs you group in the Conductor lane', () => {
  // A collapsed conductor with a running worker and a worker that waits on the owner.
  const crew = [
    { ...quiet('k-conductor', 'Conductor', 40), modified: 4000 },
    { ...quiet('k-worker-a', 'Worker A', 30), running: true, modified: 3000, parent: { slot: 'k-conductor', key: 'k-conductor' } },
    { ...asks('k-waits', 'Waiting worker', 20, 'Q3a Merge it?'), modified: 2000, parent: { slot: 'k-conductor', key: 'k-conductor' } },
  ] as unknown as ChatSlot[]
  const laneKeys = (c: HTMLElement) => [...c.querySelectorAll('[data-testid="conductor-view-lane"] [data-slot-key]')]
    .filter(n => !n.closest('[data-testid="needs-you-group"]')).map(n => n.getAttribute('data-slot-key'))

  beforeEach(() => {
    localStorage.setItem('mc-sidebar-lane', 'conductor')
    localStorage.setItem('mc-sidebar-conductor-expanded', JSON.stringify([]))
  })

  it('draws a waiting worker once, in the group, and its collapsed conductor counts no second wait', async () => {
    const { container, getByTestId, queryByTestId } = renderSidebar(crew, { unread: [] })
    await waitFor(() => expect(groupKeys(container)).toEqual(['k-waits']))
    expect(getByTestId('needs-you-group-header').textContent).toBe('Needs you1Oldest first')
    expect(laneKeys(container)).toEqual(['k-conductor'])
    expect(container.querySelectorAll('[data-slot-key="k-waits"]')).toHaveLength(1)
    expect(queryByTestId('conductor-needs-you-k-conductor')).toBeNull()
    expect(getByTestId('conductor-running-k-conductor').textContent).toBe('1')
  })

  it('with the group off, the collapsed conductor carries the wait, as today', async () => {
    const { container, getByTestId } = renderSidebar(crew, { unread: [], dashboard: { needs_you_group: false } })
    await waitFor(() => expect(getByTestId('conductor-needs-you-k-conductor').textContent).toBe('1'))
    expect(container.querySelector('[data-testid="needs-you-group"]')).toBeNull()
    expect(laneKeys(container)).toEqual(['k-conductor'])
  })
})

describe('no two rows on screen share a layout id, in any lane', () => {
  // A waiting conductor with a worker that does not wait: the Conductor lane hangs
  // the worker from a copy of the conductor while the group draws the conductor.
  // Beside it, a folder with a wait and a chat that does not wait, and loose chats.
  const folders = [{ id: 'f-harbor', name: 'Harbor', collapsed: false, order: 0 }]
  const mixed = [
    { ...asks('k-lead', 'Waiting conductor', 40, 'Q6a Take the plan?'), modified: 4000 },
    { ...quiet('k-busy', 'Busy worker', 30), running: true, modified: 3000, parent: { slot: 'k-lead', key: 'k-lead' } },
    asks('h-docs', 'Harbor docs', 10, 'Q5a Keep the old page?', 'f-harbor'),
    quiet('h-idle', 'Harbor idle', 20, 'f-harbor'),
    asks('loose', 'Loose ask', 15, 'Q7a Rename it?'),
    quiet('loose-quiet', 'Loose quiet', 45),
  ] as unknown as ChatSlot[]
  const layoutIds = (c: HTMLElement) => [...c.querySelectorAll<HTMLElement>('[data-layout-id]')].map(n => n.dataset.layoutId!)

  it('holds in the folder tree, the flat list and the Conductor lane', async () => {
    for (const lane of ['tree', 'flat', 'conductor']) {
      localStorage.setItem('mc-sidebar-lane', lane)
      localStorage.setItem('mc-sidebar-conductor-expanded', JSON.stringify(['k-lead']))
      const { container, unmount } = renderSidebar(mixed, { folders, unread: [] })
      await waitFor(() => expect(groupKeys(container)).toEqual(['k-lead', 'loose', 'h-docs']))
      await waitFor(() => expect(container.querySelector('[data-slot-key="k-busy"]')).toBeTruthy())
      if (lane === 'conductor') {
        // The lane does draw the conductor a second time, for its worker to hang
        // from; the group's copy keeps the list's id, so it still moves as one.
        expect(container.querySelectorAll('[data-slot-key="k-lead"]')).toHaveLength(2)
        const inGroup = container.querySelector<HTMLElement>('[data-testid="needs-you-group"] [data-slot-key="k-lead"]')!
        const loose = container.querySelector<HTMLElement>('[data-testid="needs-you-group"] [data-slot-key="loose"]')!
        expect(inGroup.dataset.layoutId).toBe(loose.dataset.layoutId!.replace(/loose$/, 'k-lead'))
      }
      const ids = layoutIds(container)
      expect(ids.length, lane).toBeGreaterThanOrEqual(mixed.length)
      expect(ids.filter((id, i) => ids.indexOf(id) !== i), lane).toEqual([])
      unmount()
      localStorage.clear()
    }
  })
})

describe('the unread dot follows the owner\'s look', () => {
  const dotOf = (c: HTMLElement, key: string) => rowOf(c, key)[0]?.querySelector<HTMLElement>('[data-testid="session-unread-dot"]') ?? null

  it('is quiet with no choice: today\'s small grey dot', async () => {
    const { container } = renderSidebar()
    await waitFor(() => expect(dotOf(container, 'trip')).toBeTruthy())
    expect(dotOf(container, 'trip')!.getAttribute('data-look')).toBe('quiet')
    expect(dotOf(container, 'trip')!.className).toContain('bg-muted')
  })

  it('is the larger green dot when the owner chose Bright, in the same slot', async () => {
    const { container } = renderSidebar(slots, { dashboard: { unread_dot_style: 'bright' } })
    await waitFor(() => expect(dotOf(container, 'trip')?.getAttribute('data-look')).toBe('bright'))
    const dot = dotOf(container, 'trip')!
    expect(dot.className).toContain('bg-ok')
    expect(dot.className).toContain('w-2')
    expect(dot.getAttribute('aria-label')).toBe('Agent finished — your turn')
    // Still the first mark of the tail line, before the last message.
    expect(dot.nextElementSibling?.hasAttribute('data-session-preview')).toBe(true)
  })

  it('is gone when the owner turned it off, whatever the style says', async () => {
    const { container } = renderSidebar(slots, { dashboard: { show_unread_dot: false, unread_dot_style: 'bright' } })
    await waitFor(() => expect(rowOf(container, 'trip')).toHaveLength(1))
    expect(dotOf(container, 'trip')).toBeNull()
  })

  const folders = [{ id: 'f-sundial', name: 'Sundial', collapsed: true, order: 0 }]
  const sundial = [quiet('s-one', 'Sundial one', 20, 'f-sundial'), quiet('loose', 'Loose chat', 4)] as unknown as ChatSlot[]
  const folderDot = (c: HTMLElement) =>
    c.querySelector<HTMLElement>('[data-folder-row="f-sundial"]')?.querySelector<HTMLElement>('[role="img"][aria-label="Agent finished — your turn"]') ?? null

  for (const [look, dashboard, cls] of [
    ['quiet', {}, 'bg-muted'],
    ['bright', { unread_dot_style: 'bright' }, 'bg-ok'],
  ] as const) {
    it(`draws a collapsed folder's rolled-up dot in the ${look} look`, async () => {
      const { container } = renderSidebar(sundial, { folders, unread: ['s-one'], dashboard })
      await waitFor(() => expect(folderDot(container)).toBeTruthy())
      expect(folderDot(container)!.className).toContain(cls)
    })
  }

  it('draws no rolled-up dot on a collapsed folder when the dot is off', async () => {
    const { container } = renderSidebar(sundial, { folders, unread: ['s-one'], dashboard: { show_unread_dot: false } })
    await waitFor(() => expect(container.querySelector('[data-folder-row="f-sundial"]')).toBeTruthy())
    expect(folderDot(container)).toBeNull()
  })

  const compactMark = (c: HTMLElement, key: string) => rowOf(c, key)[0]?.querySelector<HTMLElement>('[data-testid="session-compact-attention"]') ?? null
  for (const [look, dashboard] of [['quiet', {}], ['bright', { unread_dot_style: 'bright' }]] as const) {
    it(`gives a title-only card the ${look} dot`, async () => {
      localStorage.setItem('mc-chat-config', JSON.stringify({ compactSessionCards: true }))
      const { container } = renderSidebar(slots, { dashboard })
      await waitFor(() => expect(compactMark(container, 'trip')?.getAttribute('data-state')).toBe('unread'))
      expect(compactMark(container, 'trip')!.querySelector('[data-look]')?.getAttribute('data-look')).toBe(look)
    })
  }

  it('gives a title-only card no unread mark when the dot is off', async () => {
    localStorage.setItem('mc-chat-config', JSON.stringify({ compactSessionCards: true }))
    const { container } = renderSidebar(slots, { dashboard: { show_unread_dot: false } })
    await waitFor(() => expect(rowOf(container, 'trip')).toHaveLength(1))
    expect(compactMark(container, 'trip')).toBeNull()
  })

  // A code-channel conductor whose folded worker is unread: the crew line's unread want.
  const channel = { channel_name: 'audit', status: 'active', web_url: '' }
  const crew = [
    { key: 'cond', title: 'Audit lead', running: true, messages: 4, agent: 'kirocrew-conductor', last_ts: at(3), needs_you: null, code_channel: channel },
    { key: 'w1', title: 'Audit worker', running: false, messages: 4, agent: 'kirocrew-worker', last_ts: at(6), needs_you: null,
      parent: { slot: 'cond', key: 'cond' } },
  ] as unknown as ChatSlot[]
  const crewMark = (c: HTMLElement) => rowOf(c, 'cond')[0]?.querySelector<HTMLElement>('[data-testid="code-channel-crew-attention"]') ?? null

  it('draws a folded worker\'s unread want in the owner\'s look', async () => {
    const { container } = renderSidebar(crew, { unread: ['w1'], dashboard: { unread_dot_style: 'bright' } })
    await waitFor(() => expect(crewMark(container)?.getAttribute('data-crew-attention')).toBe('unread'))
    expect(crewMark(container)!.className).toContain('bg-ok')
  })

  it('draws no folded worker\'s unread want when the dot is off', async () => {
    const { container } = renderSidebar(crew, { unread: ['w1'], dashboard: { show_unread_dot: false } })
    await waitFor(() => expect(rowOf(container, 'cond')).toHaveLength(1))
    expect(crewMark(container)).toBeNull()
  })
})
