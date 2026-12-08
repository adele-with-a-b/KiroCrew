import { beforeEach, describe, expect, it, vi } from 'vitest'
import { act, cleanup, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { useLocation, useSearchParams } from 'react-router-dom'

import { createTestStore, renderWithProviders } from './helpers'
import NotificationDetailPanel from '../components/notifications/NotificationDetailPanel'
import { api } from '../api/client'
import { sseSlots } from '../store/dashboardSlice'
import { MEMBERS_ROSTER_QUERY_KEY } from '../api/membersQuery'
import { switchSlot } from '../store/chatSlice'
import { useThreadLinkLanding } from '../pages/members/threadLinkLanding'
import type { ChatSlot, Notification } from '../types'

vi.mock('../api/client', () => ({
  api: {
    resumeChatSlot: vi.fn(),
    members: vi.fn().mockResolvedValue({ members: [] }),
    ackNotification: vi.fn().mockResolvedValue({}),
  },
}))
vi.mock('../store/chatSlice', async importOriginal => {
  const actual = await importOriginal<typeof import('../store/chatSlice')>()
  return { ...actual, switchSlot: vi.fn(actual.switchSlot) }
})
vi.mock('../components/MarkdownRenderer', () => ({
  default: ({ content }: { content: string }) => <span>{content}</span>,
  Lightbox: () => null,
}))
vi.mock('../pages/chat', () => ({ CronAckBar: () => null }))

globalThis.ResizeObserver = class { observe() {} unobserve() {} disconnect() {} } as unknown as typeof ResizeObserver

const note = (overrides: Partial<Notification> = {}): Notification => ({
  kind: 'agent',
  ts: '2026-10-22T00:00:00Z',
  title: 'Review ready',
  body: 'Open the publishing chat',
  slot: 'chat-2-200',
  acked: true,
  ...overrides,
})

const slot = (overrides: Partial<ChatSlot> = {}): ChatSlot => ({
  key: 'chat-2-200',
  messages: 1,
  running: false,
  ...overrides,
})

function LocationProbe() {
  const location = useLocation()
  return <output data-testid="location">{location.pathname + location.search}</output>
}

function renderPanel(n: Notification, slots: ChatSlot[] = []) {
  const store = createTestStore()
  if (slots.length) store.dispatch(sseSlots(slots))
  return renderWithProviders(<><NotificationDetailPanel n={n} onClose={() => {}} /><LocationProbe /></>, {
    store,
    route: '/notifications',
  })
}

beforeEach(() => {
  vi.mocked(api.resumeChatSlot).mockReset().mockResolvedValue({
    ok: true, key: 'chat-2-200', mode: '', messages: [],
  })
  vi.mocked(api.members).mockClear()
  vi.mocked(switchSlot).mockClear()
})

describe('NotificationDetailPanel session-page navigation', () => {
  it('opens a chat its app keeps out of the session lists on that app\'s page', async () => {
    const { queryClient } = renderPanel(note({ slot: 'dj-1' }), [slot({ key: 'dj-1', mode: 'mood-music' })])
    queryClient.setQueryData(['apps'], [{
      name: 'mood-music', enabled: true, origin: 'registry',
      manifest: { ui: { pages: [{ route: '/mood-music', label: 'Mood Music' }] }, permissions: { hiddenSessions: true } },
    }])

    await userEvent.click(screen.getByRole('button', { name: /Go to chat/i }))

    await waitFor(() => expect(screen.getByTestId('location')).toHaveTextContent('/apps/mood-music'))
    expect(switchSlot).not.toHaveBeenCalled()
  })

  it('still opens /chat for an app mode whose app does not hide its chats', async () => {
    const { queryClient } = renderPanel(note({ slot: 'dj-2' }), [slot({ key: 'dj-2', mode: 'mood-music' })])
    queryClient.setQueryData(['apps'], [{
      name: 'mood-music', enabled: true, origin: 'registry',
      manifest: { ui: { pages: [{ route: '/mood-music', label: 'Mood Music' }] }, permissions: {} },
    }])

    await userEvent.click(screen.getByRole('button', { name: /Go to chat/i }))

    await waitFor(() => expect(screen.getByTestId('location')).toHaveTextContent('/chat'))
  })
  it('opens an active member thread on the Members page', async () => {
    renderPanel(note({ slot: 'member-alice' }), [slot({ key: 'member-alice', mode: 'member', agent: 'Alice' })])

    await userEvent.click(screen.getByRole('button', { name: /Go to chat/i }))

    await waitFor(() => expect(screen.getByTestId('location')).toHaveTextContent('/members?member=Alice'))
    expect(switchSlot).not.toHaveBeenCalled()
    expect(screen.getByTestId('location')).not.toHaveTextContent('/chat')
  })

  it('opens the Members page for an active member thread that names no mate', async () => {
    renderPanel(note({ slot: 'member-alice' }), [slot({ key: 'member-alice', mode: 'member' })])

    await userEvent.click(screen.getByRole('button', { name: /Go to chat/i }))

    await waitFor(() => expect(screen.getByTestId('location')).toHaveTextContent(/^\/members$/))
    expect(switchSlot).not.toHaveBeenCalled()
  })

  it('opens a closed member thread on the Members page without resuming history', async () => {
    renderPanel(note({
      slot: 'member-alice-smith',
      member: { slug: 'alice-smith', name: 'Alice Smith' },
    }))

    await userEvent.click(screen.getByRole('button', { name: /Resume chat/i }))

    await waitFor(() => expect(screen.getByTestId('location')).toHaveTextContent('/members?member=Alice%20Smith'))
    expect(api.resumeChatSlot).not.toHaveBeenCalled()
  })

  it('resumes a closed member thread from history when neither the note nor the roster names its Bot', async () => {
    const { queryClient } = renderPanel(note({ slot: 'member-alice-smith', history_key: 'dashboard:member-alice-smith' }))
    // The roster, as the shell's dock keeps it read, lists no such Bot: there is
    // no thread page to open.
    act(() => { queryClient.setQueryData(MEMBERS_ROSTER_QUERY_KEY, []) })

    await userEvent.click(screen.getByRole('button', { name: /Resume chat/i }))

    await waitFor(() => expect(api.resumeChatSlot).toHaveBeenCalledWith('dashboard:member-alice-smith', 'Review ready'))
    expect(screen.getByTestId('location')).not.toHaveTextContent('/members')
  })

  describe("a Bot's thread note whose link names the question", () => {
    const AT = '2026-12-01T00:00:00.000Z'
    const LINK = `/members?member=Alice&msg=${encodeURIComponent(AT)}&mid=m-q1`
    /** The Members page's own link reader, for the Bot the address names. */
    function LandingProbe() {
      const location = useLocation()
      const [, setSearchParams] = useSearchParams()
      const name = new URLSearchParams(location.search).get('member') ?? ''
      const { landAt } = useThreadLinkLanding({ search: location.search, memberParam: 'member', activeName: name, setSearchParams })
      return <output data-testid="landing">{landAt ? `${name} ${landAt.ts} ${landAt.id ?? ''}` : ''}</output>
    }
    function renderWithLanding(n: Notification, slots: ChatSlot[]) {
      const store = createTestStore()
      store.dispatch(sseSlots(slots))
      return renderWithProviders(<><NotificationDetailPanel n={n} onClose={() => {}} /><LocationProbe /><LandingProbe /></>, { store, route: '/notifications' })
    }

    it('Go to chat opens the thread at that question, as the note\'s link does', async () => {
      renderWithLanding(note({ slot: 'member-alice', url: LINK }), [slot({ key: 'member-alice', mode: 'member', agent: 'Alice' })])

      await userEvent.click(screen.getByRole('button', { name: /Go to chat/i }))

      await waitFor(() => expect(screen.getByTestId('landing')).toHaveTextContent(`Alice ${AT} m-q1`))
      // The thread's page, with that Bot, once the link's message was taken.
      await waitFor(() => expect(screen.getByTestId('location')).toHaveTextContent(/^\/members\?member=Alice$/))
      expect(switchSlot).not.toHaveBeenCalled()
    })

    it("Resume chat on a closed thread opens it at that question too, from the note its publisher sends", async () => {
      // The needs-you note as `needs_you_notes._publish` sends it: `meta={"slot": key}`
      // and its link, no `member`. The roster names the thread's Bot.
      // The roster, as the shell's dock keeps it read and as a read of it answers.
      const rows = [{ name: 'Alice', slug: 'alice', slot_key: '' }]
      vi.mocked(api.members).mockResolvedValue({ members: rows } as unknown as Awaited<ReturnType<typeof api.members>>)
      const { queryClient } = renderWithLanding(note({ slot: 'member-alice', url: LINK }), [])
      act(() => { queryClient.setQueryData(MEMBERS_ROSTER_QUERY_KEY, rows) })

      await userEvent.click(screen.getByRole('button', { name: /Resume chat/i }))

      await waitFor(() => expect(screen.getByTestId('landing')).toHaveTextContent(`Alice ${AT} m-q1`))
      expect(api.resumeChatSlot).not.toHaveBeenCalled()
    })

    it('a link naming another Bot, or no message, opens the thread as before', async () => {
      for (const url of ['/members?member=Bo&msg=t1&mid=m1', '/members?member=Alice', '/chat?sid=member-alice&msg=t1&mid=m1']) {
        cleanup()
        renderWithLanding(note({ slot: 'member-alice', url }), [slot({ key: 'member-alice', mode: 'member', agent: 'Alice' })])

        await userEvent.click(screen.getByRole('button', { name: /Go to chat/i }))

        await waitFor(() => expect(screen.getByTestId('location')).toHaveTextContent(/^\/members\?member=Alice$/))
        expect(screen.getByTestId('landing')).toHaveTextContent(/^$/)
      }
    })
  })

  it('keeps an active ordinary chat on the chat page', async () => {
    renderPanel(note(), [slot()])

    await userEvent.click(screen.getByRole('button', { name: /Go to chat/i }))

    await waitFor(() => expect(screen.getByTestId('location')).toHaveTextContent('/chat'))
    expect(switchSlot).toHaveBeenCalledWith({ key: 'chat-2-200', announceOnMissing: true, gesture: true })
  })

  // #23564: the bell's sheet closes on a pathname change only, so a jump to
  // /chat made from /chat must close it through onLeave, or the sheet stays
  // over the chat the gesture just opened and that open reads nothing.
  it.each([
    ['an ordinary chat link', note(), [slot()]],
    ['a cron run\'s Go to chat', note({ kind: 'cron', slot: 'chat-2-200', job_id: 'job-a' }), [slot()]],
  ] as const)('tells its host it is leaving on %s, also when the page is already /chat', async (_label, n, slots) => {
    const onLeave = vi.fn()
    const store = createTestStore()
    store.dispatch(sseSlots([...slots]))
    renderWithProviders(<><NotificationDetailPanel n={n} onClose={() => {}} onLeave={onLeave} /><LocationProbe /></>, { store, route: '/chat' })

    await userEvent.click(screen.getByRole('button', { name: /Go to chat/i }))

    await waitFor(() => expect(onLeave).toHaveBeenCalledTimes(1))
    expect(switchSlot).toHaveBeenCalledWith({ key: 'chat-2-200', announceOnMissing: true, gesture: true })
  })
})
