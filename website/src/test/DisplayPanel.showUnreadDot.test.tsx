import { describe, it, expect, vi, beforeEach } from 'vitest'
import { screen, waitFor, within } from '@testing-library/react'
import { renderWithProviders } from './helpers'

/**
 * Settings → Display → Sidebar: "Show unread dot on session cards" is a
 * pointer, not a switch. The dot's one control is the Unread dot row in
 * Notifications › Needs you; this row names the setting and links to it, and
 * writes nothing.
 */

const { patchConfigMock, kirocrewConfigMock } = vi.hoisted(() => ({
  patchConfigMock: vi.fn((_path: string, _value: unknown) => Promise.resolve({})),
  kirocrewConfigMock: vi.fn(() => Promise.resolve({})),
}))

vi.mock('../api/client', () => {
  class ApiError extends Error {
    status: number
    body: string
    constructor(status: number, message: string, body = '') {
      super(message)
      this.name = 'ApiError'
      this.status = status
      this.body = body
    }
  }
  return {
    api: {
      kirocrewConfig: kirocrewConfigMock,
      patchConfig: patchConfigMock,
      installTheme: vi.fn(() => Promise.resolve({ ok: true })),
    },
    ApiError,
  }
})

const zoomCtx = {
  zoom: 100,
  zoomSupported: true,
  zoomIn: vi.fn(),
  zoomOut: vi.fn(),
  reset: vi.fn(),
  family: 'sans',
  setFontFamily: vi.fn(),
  cycleFamily: vi.fn(),
}
vi.mock('../hooks/ZoomProvider', () => ({
  useZoomCtx: () => zoomCtx,
}))

vi.mock('../hooks/useTheme', () => ({
  useTheme: () => ({
    preference: 'dark',
    setTheme: vi.fn(),
    colorTheme: 'default',
    setColorTheme: vi.fn(),
    allThemes: [{ value: 'default', label: 'Default', custom: false }],
    theme: 'dark',
    themeVersion: 0,
    themeSwitching: false,
    addCustomTheme: vi.fn(),
    deleteCustomTheme: vi.fn(),
    loadCustomThemes: vi.fn(),
  }),
  ThemeProvider: ({ children }: { children: React.ReactNode }) => children,
  CUSTOM_THEMES_CHANGED_EVENT: 'custom-themes-changed',
}))

vi.mock('../hooks/useUIMode', () => ({
  useUIMode: () => ({
    uiMode: 'chat',
    setUIMode: vi.fn(),
    toggleUIMode: vi.fn(),
  }),
  UIModeProvider: ({ children }: { children: React.ReactNode }) => children,
}))

vi.mock('../hooks/useSessionPalette', () => ({
  useSessionPalette: () => ({
    paletteColors: ['#ff0000', '#00ff00', '#0000ff'],
    colorMode: 'tint' as const,
    paletteName: 'trailhead',
    intensity: 'clear',
    boost: {
      activePct: [60, 60, 60],
      idlePct: [30, 30, 30],
    },
  }),
}))

import { DisplayPanel } from '../pages/settings/DisplayPanel'

const ROUTE = '/settings?tab=display&sub=sidebar'
const LABEL = 'Show unread dot on session cards'

describe('DisplayPanel → Sidebar unread dot pointer', () => {
  beforeEach(() => {
    patchConfigMock.mockReset()
    patchConfigMock.mockImplementation(() => Promise.resolve({}))
    kirocrewConfigMock.mockImplementation(() => Promise.resolve({ dashboard: { show_unread_dot: false } }))
  })

  it('keeps the label and draws no switch for the dot', async () => {
    renderWithProviders(<DisplayPanel />, { route: ROUTE })
    const row = await screen.findByTestId('display-unread-dot-pointer')
    expect(row).toHaveTextContent(LABEL)
    await waitFor(() => expect(kirocrewConfigMock).toHaveBeenCalled())
    expect(screen.queryByRole('switch', { name: LABEL })).toBeNull()
  })

  it('names Notifications › Needs you as a link to the Unread dot row', async () => {
    renderWithProviders(<DisplayPanel />, { route: ROUTE })
    const row = await screen.findByTestId('display-unread-dot-pointer')
    const link = within(row).getByRole('link')
    expect(link.getAttribute('href')).toBe('/settings/notifications/needs-you?highlight=notifications.unread-dot')
    // Where the control lives, in words: the tab's name, then the block's title as
    // the link, each its own element; no config key.
    expect(link).toHaveTextContent(/^Needs you$/)
    const place = within(row).getByTestId('display-unread-dot-place')
    expect(place.firstElementChild).toHaveTextContent(/^Notifications$/)
    expect(place.lastElementChild).toBe(link)
    expect(row).not.toHaveTextContent('dashboard.show_unread_dot')
  })

  it('writes nothing', async () => {
    renderWithProviders(<DisplayPanel />, { route: ROUTE })
    await screen.findByTestId('display-unread-dot-pointer')
    await waitFor(() => expect(kirocrewConfigMock).toHaveBeenCalled())
    expect(patchConfigMock).not.toHaveBeenCalled()
  })
})
