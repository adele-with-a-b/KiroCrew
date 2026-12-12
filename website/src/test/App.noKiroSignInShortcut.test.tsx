/**
 * The shell draws no "Sign in to Kiro" shortcut on any page.
 *
 * The state it used to show in: a non-Kiro harness (no Kiro balance in the
 * readout), a build that offers the Kiro sign-in, and no Kiro sign-in stored.
 * In that state the desktop readout capsule holds the connection dot and the
 * system-metrics segment only, the phone nav drawer goes from Agent
 * capabilities straight to Account & Settings, and the phone side rail on the
 * chat and Crewmates pages ends its secondary group with Agent capabilities.
 * The sign-in itself stays on Settings > Kiro account.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react'
import type { QueryClient } from '@tanstack/react-query'
import { renderWithProviders } from './helpers'
import App from '../App'
import { i18nT } from '../i18n/t'
import { useMobileNavRail } from '../components/MobileNavRailContext'

function ChatPageStub() {
  const rail = useMobileNavRail()
  return <div data-testid="chat-page">{rail ? rail({ onActivate: () => {} }) : null}</div>
}
function MembersPageStub() {
  const rail = useMobileNavRail()
  return <div data-testid="members-page-stub">{rail ? rail({ onActivate: () => {} }) : null}</div>
}
vi.mock('../pages/ChatPage', () => ({ default: ChatPageStub }))
vi.mock('../pages/members/MembersPage', () => ({ default: MembersPageStub }))
vi.mock('../pages/SettingsPage', () => ({ default: () => <div data-testid="settings-page">SettingsPage</div> }))
vi.mock('../hooks/useWebSocket', () => ({ useWebSocket: () => ({ subscribeLogs: () => {} }) }))
vi.mock('../hooks/useAgents', () => ({ useAgents: vi.fn(() => ({ agents: [{ name: 'kirocrew' }], defaultAgent: 'kirocrew' })) }))
vi.mock('../providers/context', () => ({ useProvider: () => ({ id: 'acp' }) }))
vi.mock('../components/MarkdownRenderer', () => ({ default: ({ content }: { content: string }) => <span>{content}</span>, Lightbox: () => null }))
// The build offers the Kiro sign-in.
vi.mock('../pages/developer/useKiroSignInOffered', () => ({
  useKiroSignInOffered: () => true,
  useKiroSignInOfferedQuery: () => ({ offered: true, error: null }),
}))
vi.mock('../api/client', () => ({
  api: {
    chatSlots: vi.fn().mockResolvedValue([]),
    notifications: vi.fn().mockResolvedValue({ notifications: [] }),
    status: vi.fn().mockResolvedValue({ uptime: '1h', sessions: 0, messages: 0, cron_jobs: 0, subagents: 0, lessons: 0 }),
    // Off a Kiro harness the usage read is refused (503 before kiro-cli is
    // ready), which settles the credits segment as hidden.
    sessionsUsage: vi.fn().mockRejectedValue(new Error('kiro_prerequisite_required')),
    viewerOwnerOk: vi.fn().mockResolvedValue(true),
    listApps: vi.fn().mockResolvedValue([]),
    kirocrewConfig: vi.fn().mockResolvedValue({ agent: { acp_backend: 'claude' }, dashboard: { command_bar_enabled: false } }),
    // No Kiro sign-in is stored.
    kasLoginStatus: vi.fn().mockResolvedValue({ authenticated: false }),
    system: vi.fn().mockResolvedValue({ mem_used_gb: 4.0, mem_total_gb: 16.0, cpu_pct: 25.0, disk_total_gb: 100.0, disk_free_gb: 60.0 }),
    chatSlotAgent: vi.fn().mockResolvedValue({}),
    chatSlotReasoningEffort: vi.fn().mockResolvedValue({}),
    chatSlotModel: vi.fn().mockResolvedValue({}),
    chatMode: vi.fn().mockResolvedValue({}),
    listInstances: vi.fn().mockResolvedValue({ instances: [], warm_set_cap: 5 }),
    themes: vi.fn().mockResolvedValue({ themes: [] }),
    themeDetail: vi.fn().mockResolvedValue({}),
    themeBoot: vi.fn().mockResolvedValue({ mode: '', color: '', onboarded: true, import_onboarded: true }),
    updateThemeConfig: vi.fn().mockResolvedValue({}),
    onboardingImportScan: vi.fn().mockResolvedValue({ sources: [], skipped: [], merge_only: true }),
    onboardingImportState: vi.fn().mockResolvedValue({}),
    patchConfig: vi.fn().mockResolvedValue({}),
  },
  isAuthBannerShown: vi.fn(() => false),
  ApiError: class ApiError extends Error {
    status: number
    constructor(status: number, message: string) { super(message); this.status = status }
  },
}))

globalThis.ResizeObserver = class { observe() {} unobserve() {} disconnect() {} } as typeof ResizeObserver

/** A fresh `matchMedia`: useIsMobile caches on the function's identity. */
function setLayout(phone: boolean) {
  Object.defineProperty(window, 'innerWidth', { writable: true, configurable: true, value: phone ? 390 : 1400 })
  Object.defineProperty(window, 'matchMedia', {
    writable: true,
    configurable: true,
    value: vi.fn().mockImplementation((query: string) => ({
      matches: phone && query === '(max-width: 767px)',
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
    })),
  })
}

const SIGN_IN = i18nT('components.kasLogin.sign_in_to_kiro')
const LAZY_ROUTE = { timeout: 5000 }
const header = () => document.querySelector('header.topbar') as HTMLElement

/** Wait until the readout has settled on "non-Kiro harness, no balance", and
 *  hold the sign-in status at "none stored" in the cache, so a shortcut keyed
 *  on that state would be on screen by now. */
async function settleSignedOut(queryClient: QueryClient) {
  await waitFor(() => expect(queryClient.getQueryState(['kirocrewConfig'])?.status).toBe('success'))
  await waitFor(() => expect(queryClient.getQueryState(['kiro-usage'])?.status).toBe('error'))
  act(() => { queryClient.setQueryData(['kas-login'], { authenticated: false }) })
}

const navIds = (el: HTMLElement) => [...el.querySelectorAll('[data-onboarding-nav]')].map(n => n.getAttribute('data-onboarding-nav'))

describe('no "Sign in to Kiro" shortcut in the shell', () => {
  beforeEach(() => {
    localStorage.clear()
    localStorage.setItem('mc-onboarded', '1')
  })

  it('desktop top bar: the readout capsule holds the connection dot and the metrics segment only', async () => {
    setLayout(false)
    const { queryClient } = renderWithProviders(<App />, { route: '/chat' })
    await screen.findByTestId('chat-page')
    await settleSignedOut(queryClient)
    const capsule = header().querySelector('.tb-capsule') as HTMLElement
    expect(capsule).toBeTruthy()
    expect(within(header()).queryByRole('button', { name: SIGN_IN })).toBeNull()
    expect(within(header()).queryByText(SIGN_IN)).toBeNull()
    const segments = [...capsule.querySelectorAll('button')]
    expect(segments).toHaveLength(2)
    expect(segments[0]).toHaveAttribute('aria-expanded', 'true')
    expect(segments[1]).toHaveAccessibleName(/System metrics/)
  })

  it('phone nav drawer: no sign-in row; Agent capabilities is followed by Account & Settings', async () => {
    setLayout(true)
    const { queryClient } = renderWithProviders(<App />, { route: '/settings' })
    await screen.findByTestId('settings-page')
    await settleSignedOut(queryClient)
    fireEvent.click(within(header()).getByRole('button', { name: 'Open menu' }))
    const nav = await screen.findByRole('navigation', { name: 'Main navigation' })
    expect(within(nav).queryByRole('button', { name: SIGN_IN })).toBeNull()
    expect(within(nav).queryByText(SIGN_IN)).toBeNull()
    expect(navIds(nav)).not.toContain('kiro-sign-in')
    // The Search row and the account row are where they were.
    expect(within(nav).getByRole('button', { name: 'Search sessions, files, and commands' })).toBeInTheDocument()
    const account = within(nav).getByRole('button', { name: 'Account & Settings' })
    expect(account.previousElementSibling?.querySelector('[data-onboarding-nav="capabilities"]')).not.toBeNull()
  })

  it('phone side rail on the chat page: no sign-in row; the secondary group ends with Agent capabilities', async () => {
    setLayout(true)
    const { queryClient } = renderWithProviders(<App />, { route: '/chat' })
    const rail = await screen.findByTestId('mobile-nav-rail')
    await settleSignedOut(queryClient)
    expect(within(rail).queryByRole('button', { name: SIGN_IN })).toBeNull()
    expect(within(rail).queryByText(SIGN_IN)).toBeNull()
    expect(navIds(within(rail).getByTestId('mobile-nav-rail-secondary')).at(-1)).toBe('capabilities')
    expect(within(rail).getByRole('button', { name: 'Account & Settings' })).toBeInTheDocument()
  })

  it('phone side rail on the Crewmates page: no sign-in row either', async () => {
    setLayout(true)
    const { queryClient } = renderWithProviders(<App />, { route: '/members?member=alpha' })
    const rail = await screen.findByTestId('mobile-nav-rail', undefined, LAZY_ROUTE)
    await settleSignedOut(queryClient)
    expect(within(rail).queryByRole('button', { name: SIGN_IN })).toBeNull()
    expect(within(rail).queryByText(SIGN_IN)).toBeNull()
    expect(navIds(within(rail).getByTestId('mobile-nav-rail-secondary')).at(-1)).toBe('capabilities')
  })
})
