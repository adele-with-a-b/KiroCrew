import { describe, it, expect, vi, beforeEach } from 'vitest'
import { screen, fireEvent, waitFor, within } from '@testing-library/react'
import { renderWithProviders } from './helpers'

/**
 * Settings › Notifications › Needs you: each row draws the stored value (the
 * loader's default when the key is absent), a press writes its one key through
 * `PATCH /api/config/kirocrew`, and a failed save shows the error notice while
 * the control returns to the stored value.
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
      notificationChannels: vi.fn(() => Promise.resolve({ channels: [] })),
    },
    ApiError,
  }
})

import { NotificationsPanel } from '../pages/settings/NotificationsPanel'
import { CHAT_COMPLETE_NOTIFY_KEY } from '../hooks/chatCompleteNotify'

const ROUTE = '/settings?tab=notifications&sub=needs-you'
const SAVE_FAILED = "Couldn't save this setting. Nothing changed. Try again."

const SWITCHES = {
  group: 'Show “Needs you” at the top of Sessions',
  labelled: 'Count labelled questions like [Q7a]',
  note: 'Bell note when a chat starts to need you',
  banner: 'Desktop banner',
  push: 'Phone push',
  hideWords: 'Hide question words on the lock screen',
  turnDone: 'Also tell me when an ordinary turn finishes',
} as const

function seed(dashboard: Record<string, unknown> | undefined) {
  kirocrewConfigMock.mockImplementation(() => Promise.resolve(dashboard === undefined ? {} : { dashboard }))
}

const sw = (name: string) => screen.findByRole('switch', { name })
const group = (name: string) => screen.findByRole('radiogroup', { name })
async function chosen(groupName: string) {
  const radios = within(await group(groupName)).getAllByRole('radio')
  return radios.filter(r => r.getAttribute('aria-checked') === 'true').map(r => r.textContent)
}
async function ready(el: HTMLElement) {
  await waitFor(() => expect(el).not.toHaveAttribute('aria-disabled'))
  await waitFor(() => expect(el).not.toBeDisabled())
  return el
}

describe('Notifications › Needs you', () => {
  beforeEach(() => {
    localStorage.clear()
    patchConfigMock.mockReset()
    patchConfigMock.mockImplementation(() => Promise.resolve({}))
    seed(undefined)
  })

  it('is the page Notifications opens on, with the nine rows and the footer', async () => {
    renderWithProviders(<NotificationsPanel />, { route: '/settings?tab=notifications' })
    expect((await screen.findAllByRole('heading', { name: 'Needs you' })).length).toBeGreaterThan(0)
    for (const name of Object.values(SWITCHES)) expect(await sw(name)).toBeInTheDocument()
    expect(await group('Tab title count')).toBeInTheDocument()
    expect(await group('Unread dot')).toBeInTheDocument()
    expect(screen.getByTestId('needs-you-footer')).toHaveTextContent('Only you can change these.')
  })

  it('draws the loader defaults when no key is stored', async () => {
    renderWithProviders(<NotificationsPanel />, { route: ROUTE })
    for (const name of [SWITCHES.group, SWITCHES.labelled, SWITCHES.note, SWITCHES.banner, SWITCHES.push]) {
      await waitFor(async () => expect(await sw(name)).toHaveAttribute('aria-checked', 'true'))
    }
    await waitFor(async () => expect(await sw(SWITCHES.hideWords)).toHaveAttribute('aria-checked', 'false'))
    expect(await sw(SWITCHES.turnDone)).toHaveAttribute('aria-checked', 'false')
    expect(await chosen('Tab title count')).toEqual(['Chats that need you'])
    expect(await chosen('Unread dot')).toEqual(['Quiet'])
  })

  it('draws the stored values', async () => {
    seed({
      needs_you_group: false,
      needs_you_count_labelled: false,
      needs_you_note: false,
      needs_you_banner: false,
      needs_you_push: false,
      needs_you_push_hide_words: true,
      tab_title_count: 'unread',
      show_unread_dot: true,
      unread_dot_style: 'bright',
    })
    localStorage.setItem(CHAT_COMPLETE_NOTIFY_KEY, '1')
    renderWithProviders(<NotificationsPanel />, { route: ROUTE })
    for (const name of [SWITCHES.group, SWITCHES.labelled, SWITCHES.note, SWITCHES.banner, SWITCHES.push]) {
      await waitFor(async () => expect(await sw(name)).toHaveAttribute('aria-checked', 'false'))
    }
    expect(await sw(SWITCHES.hideWords)).toHaveAttribute('aria-checked', 'true')
    expect(await sw(SWITCHES.turnDone)).toHaveAttribute('aria-checked', 'true')
    await waitFor(async () => expect(await chosen('Tab title count')).toEqual(['Unread chats']))
    expect(await chosen('Unread dot')).toEqual(['Bright'])
  })

  it('reads a hidden dot as Off whatever its style', async () => {
    seed({ show_unread_dot: false, unread_dot_style: 'bright' })
    renderWithProviders(<NotificationsPanel />, { route: ROUTE })
    await waitFor(async () => expect(await chosen('Unread dot')).toEqual(['Off']))
  })

  it.each([
    ['group', 'dashboard.needs_you_group', false],
    ['labelled', 'dashboard.needs_you_count_labelled', false],
    ['note', 'dashboard.needs_you_note', false],
    ['banner', 'dashboard.needs_you_banner', false],
    ['push', 'dashboard.needs_you_push', false],
    ['hideWords', 'dashboard.needs_you_push_hide_words', true],
  ] as const)('a press on %s writes %s', async (row, key, value) => {
    patchConfigMock.mockImplementation(() => new Promise(() => {}))
    renderWithProviders(<NotificationsPanel />, { route: ROUTE })
    const el = await ready(await sw(SWITCHES[row]))
    fireEvent.click(el)
    await waitFor(() => expect(patchConfigMock).toHaveBeenCalledWith(key, value))
    expect(patchConfigMock).toHaveBeenCalledTimes(1)
    await waitFor(() => expect(el).toHaveAttribute('aria-checked', String(value)))
  })

  it('a press on a tab count choice writes that mode', async () => {
    renderWithProviders(<NotificationsPanel />, { route: ROUTE })
    const off = await ready(within(await group('Tab title count')).getByRole('radio', { name: 'Off' }))
    fireEvent.click(off)
    await waitFor(() => expect(patchConfigMock).toHaveBeenCalledWith('dashboard.tab_title_count', 'off'))
    expect(patchConfigMock).toHaveBeenCalledTimes(1)
  })

  it('the dot: Off writes show_unread_dot false only', async () => {
    renderWithProviders(<NotificationsPanel />, { route: ROUTE })
    fireEvent.click(await ready(within(await group('Unread dot')).getByRole('radio', { name: 'Off' })))
    await waitFor(() => expect(patchConfigMock).toHaveBeenCalledWith('dashboard.show_unread_dot', false))
    expect(patchConfigMock).toHaveBeenCalledTimes(1)
  })

  it('the dot: Bright from Off writes the style before showing the dot', async () => {
    seed({ show_unread_dot: false })
    renderWithProviders(<NotificationsPanel />, { route: ROUTE })
    await waitFor(async () => expect(await chosen('Unread dot')).toEqual(['Off']))
    fireEvent.click(await ready(within(await group('Unread dot')).getByRole('radio', { name: 'Bright' })))
    await waitFor(() => expect(patchConfigMock).toHaveBeenCalledTimes(2))
    expect(patchConfigMock.mock.calls).toEqual([
      ['dashboard.unread_dot_style', 'bright'],
      ['dashboard.show_unread_dot', true],
    ])
  })

  it('the dot: Quiet to Bright while the dot is shown writes the style only', async () => {
    seed({ show_unread_dot: true })
    renderWithProviders(<NotificationsPanel />, { route: ROUTE })
    await waitFor(async () => expect(await chosen('Unread dot')).toEqual(['Quiet']))
    fireEvent.click(await ready(within(await group('Unread dot')).getByRole('radio', { name: 'Bright' })))
    await waitFor(() => expect(patchConfigMock).toHaveBeenCalledWith('dashboard.unread_dot_style', 'bright'))
    // The save has settled once the choices take presses again.
    await ready(within(await group('Unread dot')).getByRole('radio', { name: 'Off' }))
    expect(patchConfigMock).toHaveBeenCalledTimes(1)
  })

  it('the dot: Quiet from Off writes the style, then shows the dot', async () => {
    seed({ show_unread_dot: false })
    renderWithProviders(<NotificationsPanel />, { route: ROUTE })
    await waitFor(async () => expect(await chosen('Unread dot')).toEqual(['Off']))
    fireEvent.click(await ready(within(await group('Unread dot')).getByRole('radio', { name: 'Quiet' })))
    await waitFor(() => expect(patchConfigMock).toHaveBeenCalledTimes(2))
    expect(patchConfigMock.mock.calls).toEqual([
      ['dashboard.unread_dot_style', 'quiet'],
      ['dashboard.show_unread_dot', true],
    ])
  })

  it('the dot: when the second write fails, the row reads what is stored', async () => {
    // A config that keeps what each accepted write stored, as the route does.
    const stored: Record<string, unknown> = { show_unread_dot: false }
    kirocrewConfigMock.mockImplementation(() => Promise.resolve({ dashboard: { ...stored } }))
    patchConfigMock.mockImplementation((path: string, value: unknown) => {
      if (path === 'dashboard.show_unread_dot') return Promise.reject(new Error('boom'))
      stored[path.replace('dashboard.', '')] = value
      return Promise.resolve({})
    })
    renderWithProviders(<NotificationsPanel />, { route: ROUTE })
    await waitFor(async () => expect(await chosen('Unread dot')).toEqual(['Off']))
    fireEvent.click(await ready(within(await group('Unread dot')).getByRole('radio', { name: 'Bright' })))
    await waitFor(() => expect(screen.getByText(SAVE_FAILED)).toBeInTheDocument())
    expect(patchConfigMock.mock.calls).toEqual([
      ['dashboard.unread_dot_style', 'bright'],
      ['dashboard.show_unread_dot', true],
    ])
    // The dot is still hidden on the server, so the row reads Off.
    await waitFor(async () => expect(await chosen('Unread dot')).toEqual(['Off']))
    expect(stored).toEqual({ show_unread_dot: false, unread_dot_style: 'bright' })
  })

  it('a failed save shows the error notice and the switch stays where it was', async () => {
    patchConfigMock.mockImplementation(() => Promise.reject(new Error('boom')))
    renderWithProviders(<NotificationsPanel />, { route: ROUTE })
    const el = await ready(await sw(SWITCHES.push))
    fireEvent.click(el)
    await waitFor(() => expect(screen.getByText(SAVE_FAILED)).toBeInTheDocument())
    await waitFor(() => expect(el).toHaveAttribute('aria-checked', 'true'))
  })

  it('a failed save leaves the three-way choice where it was', async () => {
    patchConfigMock.mockImplementation(() => Promise.reject(new Error('boom')))
    renderWithProviders(<NotificationsPanel />, { route: ROUTE })
    fireEvent.click(await ready(within(await group('Tab title count')).getByRole('radio', { name: 'Unread chats' })))
    await waitFor(() => expect(screen.getByText(SAVE_FAILED)).toBeInTheDocument())
    await waitFor(async () => expect(await chosen('Tab title count')).toEqual(['Chats that need you']))
  })

  it('the turn-done row keeps its per-device reach: this browser, no config write', async () => {
    renderWithProviders(<NotificationsPanel />, { route: ROUTE })
    const el = await sw(SWITCHES.turnDone)
    fireEvent.click(el)
    await waitFor(() => expect(el).toHaveAttribute('aria-checked', 'true'))
    expect(localStorage.getItem(CHAT_COMPLETE_NOTIFY_KEY)).toBe('1')
    expect(patchConfigMock).not.toHaveBeenCalled()
  })
})
