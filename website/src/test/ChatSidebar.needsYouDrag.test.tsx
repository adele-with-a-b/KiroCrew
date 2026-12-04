/**
 * Chat sidebar: dragging a chat from the "Needs you" group on top of Sessions
 * (`dashboard.needs_you_group`, on by default). A row in the group drags as it
 * does from its own place: a drop into a folder files it, a drop on the chat
 * pane stages a reference to it. The group takes no manual order (oldest wait
 * first), and a drop over the group itself changes no folder.
 *
 * A pointer drag cannot be simulated in jsdom, so, as in
 * ChatSidebar.splitPaneDrop.test.tsx, the DndContext is stubbed to capture the
 * real lifecycle props, and `useDraggable` / `useDroppable` are stubbed to record
 * each one's id, data and whether it is on.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, render, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'
import { createTestStore } from './helpers'
import { ThemeProvider } from '../hooks/useTheme'
import type { RootState } from '../store'
import type { ChatFolder, ChatSlot } from '../types'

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

const dnd = vi.hoisted(() => ({
  onDragStart: undefined as ((e: unknown) => void) | undefined,
  onDragEnd: undefined as ((e: unknown) => void) | undefined,
  active: null as { id: string } | null,
  droppables: new Map<string, { data?: Record<string, unknown>; disabled?: boolean }>(),
  draggables: new Map<string, { data?: Record<string, unknown>; disabled?: boolean }>(),
}))
vi.mock('@dnd-kit/core', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@dnd-kit/core')>()
  return {
    ...actual,
    DndContext: (props: { children?: unknown; onDragStart?: (e: unknown) => void; onDragEnd?: (e: unknown) => void }) => {
      dnd.onDragStart = props.onDragStart
      dnd.onDragEnd = props.onDragEnd
      return props.children as never
    },
    useDndContext: () => ({ ...actual.useDndContext(), active: dnd.active }),
    useDroppable: ({ id, data, disabled }: { id: string; data?: Record<string, unknown>; disabled?: boolean }) => {
      dnd.droppables.set(id, { data, disabled })
      return { setNodeRef: () => {}, isOver: false, active: null, over: null, node: { current: null }, rect: { current: null } }
    },
    useDraggable: ({ id, data, disabled }: { id: string; data?: Record<string, unknown>; disabled?: boolean }) => {
      dnd.draggables.set(id, { data, disabled })
      return { setNodeRef: () => {}, listeners: {}, attributes: {}, isDragging: false, transform: null, node: { current: null }, active: null, over: null, activatorEvent: null, setActivatorNodeRef: () => {} }
    },
  }
})

const mocks = vi.hoisted(() => ({
  chatFolders: vi.fn(),
  kirocrewConfig: vi.fn(),
  setSlotFolder: vi.fn(),
  sessions: vi.fn(),
}))
vi.mock('../api/client', () => ({
  SEARCH_MIN_CHARS: 2,
  api: new Proxy(mocks as unknown as Record<string, unknown>, {
    get: (target, prop: string) => (prop in target ? target[prop] : vi.fn().mockResolvedValue([])),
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
globalThis.fetch = vi.fn().mockResolvedValue({ ok: true, json: () => Promise.resolve({}) }) as unknown as typeof fetch

import ChatSidebar from '../pages/ChatSidebar'

const NOW = Date.parse('2026-11-26T11:42:00Z')
const at = (min: number) => new Date(NOW - min * 60_000).toISOString()
// Made-up folders: Harbor holds a chat that waits and one that does not; Pebble is empty.
const FOLDERS: ChatFolder[] = [
  { id: 'f-harbor', name: 'Harbor', order: 0 },
  { id: 'f-pebble', name: 'Pebble', order: 1 },
] as ChatFolder[]
const SLOTS = [
  { key: 'h-docs', title: 'Harbor docs', running: false, messages: 4, agent: 'kirocrew', folder_id: 'f-harbor', last_ts: at(10),
    needs_you: { count: 1, oldest_ts: (NOW - 10 * 60_000) / 1000, first_words: 'Q5a Keep the old page?', row_id: 'm-h-docs', kinds: ['labelled'] } },
  { key: 'h-idle', title: 'Harbor idle', running: false, messages: 4, agent: 'kirocrew', folder_id: 'f-harbor', last_ts: at(30), needs_you: null },
  { key: 'loose', title: 'Loose chat', running: false, messages: 4, agent: 'kirocrew', last_ts: at(4), needs_you: null },
] as unknown as ChatSlot[]

let host: HTMLElement | null = null

async function renderSidebar(onDropSessionRef = vi.fn()) {
  host = document.createElement('div')
  document.body.appendChild(host)
  const defaults = createTestStore().getState()
  const store = createTestStore({
    dashboard: {
      ...defaults.dashboard,
      status: { platform: 'darwin' }, connected: true, slots: SLOTS, approvalMode: 'normal',
      channelTrusted: false, refreshTrigger: 0, unreadSlots: [], updateProgress: null, slotsLoaded: true,
      subagentRunning: {}, subagentDetails: {}, subagentText: {},
      sessionDefaultColor: null, sessionColorsMode: 'tint', sessionColorsPalette: 'horizon', sessionColorsIntensity: 'clear',
    } as unknown as RootState['dashboard'],
    chat: {
      ...defaults.chat,
      activeSlot: null, slotStatusDetail: {}, subagents: {}, slotActivity: {},
      automations: {}, workflowRuns: {}, subagentQueued: {}, slotHistory: [],
    } as unknown as RootState['chat'],
  })
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
  qc.setQueryData(['chat-folders'], FOLDERS)
  qc.setQueryData(['kirocrewConfig'], { dashboard: {} })
  const utils = render(
    <QueryClientProvider client={qc}>
      <Provider store={store}>
        <ThemeProvider>
          <MemoryRouter>
            <ChatSidebar
              slots={SLOTS as never} activeSlot={null} unreadSlots={[]}
              history={[]} historyHasMore={false} defaultAgent="" installedAgents={[]}
              chatDropTarget={host} onDropSessionRef={onDropSessionRef}
            />
          </MemoryRouter>
        </ThemeProvider>
      </Provider>
    </QueryClientProvider>,
  )
  await waitFor(() => expect(utils.container.querySelector('[data-testid="needs-you-group"] [data-slot-key="h-docs"]')).toBeTruthy())
  await waitFor(() => expect(dnd.onDragEnd).toBeTruthy())
  return utils
}

/** The drag the group's row starts, read from its own draggable. */
function pickUp(key: string) {
  const id = `session:${key}`
  const draggable = dnd.draggables.get(id)
  expect(draggable?.disabled).toBe(false)
  return { id, data: { current: draggable!.data } }
}

async function drop(active: { id: string; data: { current: unknown } }, overId: string) {
  await act(async () => {
    dnd.active = { id: active.id }
    dnd.onDragStart?.({ active })
  })
  const target = dnd.droppables.get(overId)
  expect(target).toBeTruthy()
  await act(async () => {
    dnd.active = null
    dnd.onDragEnd?.({ active, over: { id: overId, data: { current: target!.data } } })
  })
}

const folderDropOf = (folderId: string) =>
  [...dnd.droppables.entries()].find(([, d]) => d.data?.type === 'folder-drop' && d.data.folderId === folderId && !d.disabled)?.[0] ?? ''

beforeEach(() => {
  vi.useFakeTimers({ toFake: ['Date'] })
  vi.setSystemTime(NOW)
  localStorage.setItem('mc-session-stale-collapse-ms', '0')
  dnd.onDragStart = undefined
  dnd.onDragEnd = undefined
  dnd.active = null
  dnd.droppables.clear()
  dnd.draggables.clear()
  for (const m of Object.values(mocks)) m.mockReset()
  mocks.chatFolders.mockResolvedValue(FOLDERS)
  mocks.kirocrewConfig.mockResolvedValue({ dashboard: {} })
  mocks.setSlotFolder.mockResolvedValue({ ok: true })
  mocks.sessions.mockResolvedValue({ sessions: [], has_more: false })
})
afterEach(() => {
  vi.useRealTimers()
  localStorage.clear()
  vi.clearAllMocks()
  host?.remove()
  host = null
})

describe('dragging chats with the Needs you group on top', () => {
  it('drags with the list\'s own drag, not the browser\'s, and takes no manual order', async () => {
    const { container } = await renderSidebar()
    const row = container.querySelector<HTMLElement>('[data-testid="needs-you-group"] [data-slot-key="h-docs"] .session-row')!
    expect(row.getAttribute('draggable')).toBe('false')
    expect(dnd.draggables.get('session:h-docs')?.disabled).toBe(false)
    // Oldest wait first: the group's rows are no place in the manual order.
    const ownTarget = [...dnd.droppables.entries()].find(([id]) => id.endsWith(':needs:h-docs'))
    expect(ownTarget?.[1].disabled).toBe(true)
  })

  it('files the chat into the folder it is dropped on', async () => {
    await renderSidebar()
    await drop(pickUp('h-docs'), folderDropOf('f-pebble'))
    await waitFor(() => expect(mocks.setSlotFolder).toHaveBeenCalledWith('h-docs', 'f-pebble'))
  })

  it('stages a reference to the chat when dropped on the chat pane', async () => {
    const onDropSessionRef = vi.fn()
    await renderSidebar(onDropSessionRef)
    await drop(pickUp('h-docs'), 'chat-pane-ref')
    expect(onDropSessionRef).toHaveBeenCalledTimes(1)
    expect(onDropSessionRef.mock.calls[0][0]).toMatchObject({ key: 'h-docs', title: 'Harbor docs' })
    expect(mocks.setSlotFolder).not.toHaveBeenCalled()
  })

  it('changes no folder when a filed chat from the list is dropped over the group', async () => {
    await renderSidebar()
    // The group is its own target, inside the root lane's.
    const groupTarget = dnd.droppables.get('needs-you-group')
    expect(groupTarget?.data?.type).toBe('needs-you-group')
    await drop(pickUp('h-idle'), 'needs-you-group')
    // A drop that does file the chat, after it: the only move the gateway is told of.
    await drop(pickUp('h-idle'), folderDropOf('f-pebble'))
    await waitFor(() => expect(mocks.setSlotFolder).toHaveBeenCalledWith('h-idle', 'f-pebble'))
    expect(mocks.setSlotFolder).toHaveBeenCalledTimes(1)
  })
})
