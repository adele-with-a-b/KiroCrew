/**
 * "Only my messages" on the phone top bar: one row in the More actions menu,
 * directly under Search, and a small dot on the More actions button while the
 * switch is on. The concurrency dot, when due, wins over it (its own drawing is
 * pinned in components/ConcurrencyCutChip.test.tsx).
 */
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { render, screen, fireEvent, cleanup } from '@testing-library/react'
import type { ComponentProps, ReactNode } from 'react'

const cut = vi.hoisted(() => ({ due: false }))

vi.mock('../pages/chat/ChatHeaderMenu', () => ({ ChatHeaderMenu: () => <div data-testid="header-menu" /> }))
vi.mock('../pages/chat/SessionTitleControl', () => ({ default: () => <div data-testid="title-editor" /> }))
vi.mock('../components/UpdatePill', () => ({ default: () => null }))
vi.mock('../components/ConcurrencyCutChip', () => ({
  ConcurrencyCutLiveRegion: () => null,
  ConcurrencyCutDot: ({ fallback = null }: { fallback?: ReactNode }) => (cut.due ? <span data-testid="concurrency-cut-dot" /> : <>{fallback}</>),
  ConcurrencyCutMenuItem: () => null,
}))
vi.mock('../components/milestones/MilestonesIndicator', () => ({ default: () => null }))
vi.mock('../components/milestones/MilestonesMenuItem', () => ({ default: () => null }))

import MobileTopBar from '../pages/chat/page/MobileTopBar'
import { i18nT } from '../i18n/t'
import type { ChatSlot } from '../types'

type Props = ComponentProps<typeof MobileTopBar>

let slot: HTMLElement
let trail: HTMLElement

function props(over: Partial<Props> = {}): Props {
  return {
    topbarSlot: slot,
    topbarTrailSlot: trail,
    embedMode: undefined,
    topbarSessionsToggle: <button type="button">toggle</button>,
    activeSlot: 'slot-a',
    splitMode: false,
    splitFeatureEnabled: true,
    title: 'Release notes',
    editingTitle: false,
    setEditingTitleSlot: vi.fn(),
    showActionError: vi.fn(),
    setActionError: vi.fn(),
    currentSlot: { key: 'slot-a', title: 'Release notes' } as ChatSlot,
    sidebarAutoHidden: { current: true },
    openSidebar: vi.fn(),
    effectiveMode: 'normal',
    sidebarOnScreen: false,
    activePoppedOut: false,
    focusActivePopout: vi.fn(),
    openActivePopout: vi.fn(),
    activityOpen: false,
    toggleAct: vi.fn(),
    splitAnchorForActive: null,
    activeIsSplitAnchor: false,
    enterSplit: vi.fn(),
    mobileNewSessionItem: undefined,
    dispatch: vi.fn() as never,
    personSlots: [],
    onOpenSearch: vi.fn(),
    ...over,
  }
}

async function openMore() {
  const more = await screen.findByTestId('mobile-topbar-more')
  fireEvent.pointerDown(more, { button: 0, ctrlKey: false })
  fireEvent.click(more)
  return screen.findByRole('menu')
}
const dot = () => screen.queryByTestId('mobile-topbar-own-turns-dot')
const row = () => screen.queryByRole('menuitemcheckbox', { name: i18nT('pages.chat.ownTurns.label') })

beforeEach(() => {
  cut.due = false
  slot = document.createElement('div')
  trail = document.createElement('div')
  document.body.append(slot, trail)
})
afterEach(() => {
  cleanup()
  slot.remove()
  trail.remove()
})

describe('"Only my messages" on the phone top bar', () => {
  it('not offered (a chat with nothing to fold): no row and no dot, the menu as before', async () => {
    render(<MobileTopBar {...props()} />)
    expect(dot()).toBeNull()
    const menu = await openMore()
    expect(row()).toBeNull()
    expect(screen.queryByTestId('mobile-topbar-own-turns')).toBeNull()
    expect(menu.querySelector('[role="menuitemcheckbox"]')).toBeNull()
  })

  it('off: the row sits directly under Search, unchecked, with no dot; choosing it presses the switch', async () => {
    const onToggle = vi.fn()
    render(<MobileTopBar {...props({ ownTurns: { on: false, onToggle } })} />)
    expect(dot()).toBeNull()
    const menu = await openMore()
    const item = row()
    expect(item).not.toBeNull()
    expect(item!.getAttribute('aria-checked')).toBe('false')
    expect(item!.querySelector('.lucide-check')).toBeNull()
    expect(item!.querySelector('.lucide-list-filter')).not.toBeNull()
    const items = Array.from(menu.querySelectorAll('[role^="menuitem"]'))
    expect(items[items.indexOf(screen.getByTestId('mobile-topbar-search')) + 1]).toBe(item)
    fireEvent.click(item!)
    expect(onToggle).toHaveBeenCalledTimes(1)
  })

  it('on: the row is checked, with the check at its right, and the dot shows on the closed menu\'s button', async () => {
    render(<MobileTopBar {...props({ ownTurns: { on: true, onToggle: vi.fn() } })} />)
    const mark = dot()
    expect(mark).not.toBeNull()
    expect(screen.getByTestId('mobile-topbar-more').contains(mark)).toBe(true)
    expect(mark!.className).toContain('bg-accent')
    await openMore()
    expect(row()!.getAttribute('aria-checked')).toBe('true')
    expect(row()!.querySelector('.lucide-check')).not.toBeNull()
  })

  it('on with the concurrency dot due: only the concurrency dot shows', () => {
    cut.due = true
    render(<MobileTopBar {...props({ ownTurns: { on: true, onToggle: vi.fn() } })} />)
    expect(screen.getByTestId('concurrency-cut-dot')).toBeTruthy()
    expect(dot()).toBeNull()
  })
})
