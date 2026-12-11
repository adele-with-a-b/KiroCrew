/**
 * The phone chat page's overflow menu leads with the update row while an
 * update is available: the shell's top bar carries no update pill, and this
 * row, the Settings nav dot and Settings › About are where the update shows.
 * The row's labels and its leave guard are pinned in UpdatePill.test.tsx.
 */
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { screen, fireEvent, cleanup, within } from '@testing-library/react'
import type { ComponentProps } from 'react'

vi.mock('../pages/chat/ChatHeaderMenu', () => ({ ChatHeaderMenu: () => <div data-testid="header-menu" /> }))
vi.mock('../pages/chat/SessionTitleControl', () => ({ default: () => <div data-testid="title-editor" /> }))
vi.mock('../components/ConcurrencyCutChip', () => ({
  ConcurrencyCutLiveRegion: () => null,
  ConcurrencyCutDot: () => null,
  ConcurrencyCutMenuItem: () => null,
}))
vi.mock('../components/milestones/MilestonesIndicator', () => ({ default: () => null }))
vi.mock('../components/milestones/MilestonesMenuItem', () => ({ default: () => null }))

import MobileTopBar from '../pages/chat/page/MobileTopBar'
import { createTestStore, renderWithProviders } from './helpers'
import { sseStatus } from '../store/dashboardSlice'
import { i18nT } from '../i18n/t'
import type { ChatSlot, StatusData } from '../types'

type Props = ComponentProps<typeof MobileTopBar>

let slot: HTMLElement
let trail: HTMLElement

function props(): Props {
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
  }
}

beforeEach(() => {
  slot = document.createElement('div')
  trail = document.createElement('div')
  document.body.append(slot, trail)
})
afterEach(() => {
  cleanup()
  slot.remove()
  trail.remove()
})

describe('the phone chat page overflow menu while an update is available', () => {
  it('leads with the update row, which names its status and where it goes', async () => {
    const store = createTestStore()
    store.dispatch(sseStatus({ update_available: true } as StatusData))
    renderWithProviders(<MobileTopBar {...props()} />, { store })
    const more = await screen.findByTestId('mobile-topbar-more')
    fireEvent.pointerDown(more, { button: 0, ctrlKey: false })
    fireEvent.click(more)
    const menu = await screen.findByRole('menu')
    const row = await within(menu).findByTestId('update-menu-item')
    expect(within(menu).getAllByRole('menuitem')[0]).toBe(row)
    expect(row).toHaveTextContent(i18nT('components.updatePill.update_available'))
    expect(row).toHaveTextContent(i18nT('components.updatePill.open_update_settings'))
  })
})
