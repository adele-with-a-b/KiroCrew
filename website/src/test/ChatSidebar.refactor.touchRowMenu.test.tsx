/**
 * A session row on ANY touch screen — an iPad as much as a phone — offers the single ⋯
 * menu, not the hover-revealed Fork / Close cluster: a hover-only control sits
 * permanently over the row's timestamp and pin where nothing can hover. The touch flag
 * reaches the row through the row scene (`isMobile: isMobile || isTouchDevice`), so the
 * case that matters is a touch device that is NOT phone-width.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, within, cleanup } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'
import { createTestStore } from './helpers'
import { ThemeProvider } from '../hooks/useTheme'
import type { RootState } from '../store'
import type { ChatSlot } from '../types'

const { device } = vi.hoisted(() => ({ device: { phoneWidth: false, touch: false } }))
vi.mock('../hooks/useIsMobile', () => ({ useIsMobile: () => device.phoneWidth }))
vi.mock('../hooks/useIsTouchDevice', () => ({ useIsTouchDevice: () => device.touch }))

vi.mock('framer-motion', async () => {
  const React = await import('react')
  const FRAMER_PROPS = new Set([
    'layout', 'layoutId', 'layoutScroll', 'initial', 'animate', 'exit',
    'transition', 'variants', 'whileHover', 'whileTap', 'whileInView',
    'drag', 'dragConstraints', 'dragElastic', 'onAnimationComplete',
  ])
  type MockProps = Record<string, unknown> & { children?: React.ReactNode }
  const make = (tag: string) =>
    React.forwardRef((props: MockProps, ref: React.Ref<unknown>) => {
      const clean: Record<string, unknown> = {}
      for (const k of Object.keys(props)) {
        if (k === 'children' || FRAMER_PROPS.has(k)) continue
        clean[k] = props[k]
      }
      return React.createElement(tag, { ...clean, ref }, props.children)
    })
  const cache = new Map<string, unknown>()
  const motion = new Proxy({}, {
    get: (_t, tag: string) => {
      if (!cache.has(tag)) cache.set(tag, make(tag))
      return cache.get(tag)
    },
  })
  return {
    motion,
    AnimatePresence: ({ children }: MockProps) => React.createElement(React.Fragment, null, children),
    LayoutGroup: ({ children }: MockProps) => React.createElement(React.Fragment, null, children),
  }
})
vi.mock('../components/ProjectPicker', () => ({ default: () => null }))
vi.mock('../pages/chat/ChatSettings', () => ({
  loadChatConfig: () => ({ tagColumnsEnabled: false, confirmCloseSession: false }),
  saveChatConfig: vi.fn(),
}))
vi.mock('../api/client', () => ({
  SEARCH_MIN_CHARS: 2,
  api: new Proxy({} as Record<string, unknown>, { get: () => vi.fn().mockResolvedValue([]) }),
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

let SLOTS = [{ key: 'k1', title: 'Only session', running: false, messages: 2 }] as unknown as ChatSlot[]

function rowControls() {
  const defaults = createTestStore().getState()
  const store = createTestStore({
    dashboard: {
      ...defaults.dashboard,
      status: {}, connected: true, slots: SLOTS, approvalMode: 'normal', unreadSlots: [], slotsLoaded: true,
    } as unknown as RootState['dashboard'],
    chat: { ...defaults.chat, activeSlot: null, slotStatusDetail: {} } as unknown as RootState['chat'],
  })
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
  qc.setQueryData(['chat-folders'], [])
  render(
    <QueryClientProvider client={qc}>
      <Provider store={store}>
        <ThemeProvider>
          <MemoryRouter>
            <ChatSidebar slots={SLOTS} activeSlot={null} unreadSlots={[]} history={[]} historyHasMore={false} defaultAgent="" installedAgents={[]} />
          </MemoryRouter>
        </ThemeProvider>
      </Provider>
    </QueryClientProvider>,
  )
  const row = document.querySelector('[data-slot-key="k1"]') as HTMLElement
  expect(row, 'session row not rendered').not.toBeNull()
  return {
    more: within(row).queryAllByRole('button', { name: 'More options' }).length,
    close: within(row).queryAllByRole('button', { name: 'Close session' }).length,
    fork: within(row).queryAllByRole('button', { name: 'Fork chat' }).length,
    row,
  }
}

const PLAIN = [{ key: 'k1', title: 'Only session', running: false, messages: 2 }] as unknown as ChatSlot[]
// A chat that has waited on one ask since a fixed time in the past (2025-11-24, set, not
// read from the clock): its row draws the Needs-you number and the age.
const WAITED_SINCE_S = 1_764_000_000
const WAITING = [{
  key: 'k1', title: 'Only session', running: false, messages: 2, pending_approval: true,
  needs_you: { count: 1, oldest_ts: WAITED_SINCE_S, first_words: 'Push?', row_id: 'm-1', kinds: ['approval'], ask_ids: ['approval:req-1'] },
}] as unknown as ChatSlot[]

beforeEach(() => { localStorage.clear(); device.phoneWidth = false; device.touch = false; SLOTS = PLAIN })
afterEach(() => { cleanup(); vi.clearAllMocks() })

describe('the session row menu on a touch screen', () => {
  it('a touch screen that is not phone-width gets the single ⋯ menu', () => {
    device.touch = true
    expect(rowControls()).toMatchObject({ more: 1, close: 0, fork: 0 })
  })

  it('a phone-width viewport gets it too', () => {
    device.phoneWidth = true
    expect(rowControls()).toMatchObject({ more: 1, close: 0, fork: 0 })
  })

  it('a pointer device keeps the hover cluster beside the ⋯ menu', () => {
    expect(rowControls()).toMatchObject({ more: 1, close: 1, fork: 1 })
  })
})

// F5: nothing is drawn over the Needs-you number on a phone or a touch screen (the row's
// menu is in flow there), so the number keeps its place and the age stays drawn.
describe('the Needs-you number where no actions are drawn over it', () => {
  const marks = (row: HTMLElement) => ({
    number: within(row).getByTestId('session-needs-you-count').className.split(' '),
    age: within(row).getByTestId('session-needs-you-age').className.split(' '),
  })

  it.each([['a phone-width viewport', 'phoneWidth'], ['a touch screen', 'touch']] as const)('on %s the number does not move and the age is drawn', (_name, flag) => {
    SLOTS = WAITING
    device[flag] = true
    const { number, age } = marks(rowControls().row)
    expect(number.filter(c => c.includes('translate-y'))).toEqual([])
    expect(age.filter(c => c.includes('opacity-0') || c.includes('pointer-events-none'))).toEqual([])
  })

  it('on a pointer device the number does not move and the age is drawn on hover and on focus', () => {
    SLOTS = WAITING
    const { number, age } = marks(rowControls().row)
    expect(number.filter(c => c.includes('translate'))).toEqual([])
    expect(age.filter(c => c.includes('opacity-0') || c.includes('pointer-events-none'))).toEqual([])
  })
})

// Hover is a hover (hoverNoScale.guard): instead of the number moving out of the way, the
// row lays its hover actions out clear of the number from the start.
describe("the row's hover actions and the Needs-you number", () => {
  const groupOf = (row: HTMLElement) => within(row).getByRole('button', { name: 'Close session' }).closest('[class*="group-hover:opacity-100"]') as HTMLElement
  const rowBox = (row: HTMLElement) => (row.classList.contains('session-row') ? row : row.querySelector('.session-row'))

  it('with a number drawn, on a pointer device, the actions sit left of the number, outside its box', () => {
    SLOTS = WAITING
    const { row } = rowControls()
    const side = within(row).getByTestId('session-needs-you-side')
    const group = groupOf(row)
    // Placed against the number's column, ending where it starts: `right-full` of a
    // positioned column whose left padding keeps 8px between the two.
    expect(group.parentElement).toBe(side)
    expect(side.className.split(' ')).toEqual(expect.arrayContaining(['relative', 'pl-2']))
    expect(group.className.split(' ')).toEqual(expect.arrayContaining(['absolute', 'right-full']))
    expect(group.className.split(' ')).not.toContain('right-1.5')
    expect(side.contains(within(row).getByTestId('session-needs-you-count'))).toBe(true)
  })

  it("with no number drawn, the actions keep the base's place and classes", () => {
    const { row } = rowControls()
    const group = groupOf(row)
    expect(within(row).queryByTestId('session-needs-you-side')).toBeNull()
    expect(group.parentElement).toBe(rowBox(row))
    expect(group.className.split(' ')).toEqual(expect.arrayContaining([
      'absolute', 'top-1.5', 'right-1.5', 'opacity-0', 'group-hover:opacity-100', '[@media(hover:none)]:opacity-100',
      'group-focus-visible:opacity-100', 'group-has-[:focus-visible]:opacity-100', 'has-[[data-state=open]]:opacity-100',
    ]))
  })
})
