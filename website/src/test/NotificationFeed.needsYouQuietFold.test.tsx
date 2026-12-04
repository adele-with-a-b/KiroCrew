import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import type { ReactNode } from 'react'
import { screen, fireEvent, within, waitFor } from '@testing-library/react'
import { renderWithProviders, createTestStore } from './helpers'
import NotificationFeed from '../components/notifications/NotificationFeed'
import { noteText } from '../components/notifications/notifMeta'
import { NavigationLeaveGuardProvider, useRegisterNavigationLeaveGuard } from '../components/NavigationLeaveGuard'
import { CHAT_COMPLETE_NOTIFY_KEY } from '../hooks/chatCompleteNotify'
import { api } from '../api/client'
import type { RootState } from '../store'
import type { Notification } from '../types'

vi.mock('../api/client', () => ({
  api: {
    notifications: vi.fn().mockResolvedValue({ notifications: [] }),
    ackNotification: vi.fn().mockResolvedValue({}),
    deleteNotification: vi.fn().mockResolvedValue({}),
    clearNotifications: vi.fn().mockResolvedValue({}),
    updateNotificationChannelSettings: vi.fn().mockResolvedValue({}),
  },
}))

vi.mock('../lib/disintegrate', () => ({ disintegrate: () => Promise.resolve() }))

globalThis.ResizeObserver = class { observe() {} unobserve() {} disconnect() {} } as unknown as typeof ResizeObserver

// Every note lands in the "Today" group: the clock sits 30 s after the latest.
const NOW = '2026-07-24T11:00:30Z'
const mkN = (over: Partial<Notification>): Notification => ({
  kind: 'cron', ts: '2026-07-24T11:00:00Z', title: 'Note', body: 'body', acked: false, ...over,
})

function renderFeed(notifs: Notification[], variant: 'panel' | 'mac' = 'panel') {
  const store = createTestStore({ notifications: { items: notifs, clearSeq: 0 } as RootState['notifications'] })
  return renderWithProviders(<NotificationFeed selectedTs={null} onSelect={() => {}} variant={variant} />, { store })
}

const waiting = (over: Partial<Notification> = {}) => mkN({
  kind: 'needs_you', channel: 'system.needs_you', source: 'needs-you', ts: '2026-07-24T10:59:00Z',
  title: 'Plan needs you', body: 'Ship tonight?', group_key: 'chat-1', ...over,
})
const approval = (over: Partial<Notification> = {}) => mkN({
  kind: 'approval', channel: 'system.approval', priority: 'critical', ts: '2026-07-24T10:58:00Z',
  title: 'Approve rm -rf build', body: 'A tool waits', ...over,
})

beforeEach(() => {
  vi.useFakeTimers({ toFake: ['Date'] })
  vi.setSystemTime(new Date(NOW))
  localStorage.clear()
})

afterEach(() => {
  vi.useRealTimers()
})

describe('NotificationFeed: the Needs you section', () => {
  it('puts the unread waiting chats and approvals above the date groups, with their count', () => {
    renderFeed([waiting(), approval(), mkN({ title: 'Nightly ok', priority: 'default' })])
    const section = screen.getByTestId('notification-feed-needs-you')
    expect(within(section).getByText('Needs you (2)')).toBeTruthy()
    expect(within(section).getByText('Plan needs you')).toBeTruthy()
    expect(within(section).getByText('Approve rm -rf build')).toBeTruthy()
    expect(within(section).queryByText('Nightly ok')).toBeNull()
    // Above the first date group.
    const today = screen.getByText('Today')
    expect(section.compareDocumentPosition(today) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
  })

  it('does not repeat a note of the section below it', () => {
    renderFeed([waiting(), approval(), mkN({ title: 'Nightly ok', priority: 'default' })])
    expect(screen.getAllByText('Plan needs you')).toHaveLength(1)
    expect(screen.getAllByText('Approve rm -rf build')).toHaveLength(1)
  })

  it('leaves out a read note and a settled (passive) one, which stay in their date group', () => {
    renderFeed([
      waiting({ acked: true, title: 'Read needs you', group_key: 'chat-2' }),
      waiting({ title: 'Settled needs you', priority: 'passive', needs_you_settled: true, group_key: 'chat-3' }),
      mkN({ title: 'Nightly ok', priority: 'default' }),
    ])
    expect(screen.queryByTestId('notification-feed-needs-you')).toBeNull()
    expect(screen.getByText('Read needs you')).toBeTruthy()
  })

  describe('a chat whose only ask is an approval card', () => {
    // Its producer sends the note passive and quiet, since the card alerts on
    // its own; the chat still waits on the person.
    const approvalChat = () => waiting({
      title: 'Deploy needs you', body: '', priority: 'passive', quiet: true, no_banner: true,
      group_key: 'chat-2', ts: '2026-07-24T10:58:30Z',
    })
    beforeEach(() => { vi.mocked(api.deleteNotification).mockClear() })

    it('sits in the Needs you group and is counted there', () => {
      renderFeed([waiting(), approvalChat(), mkN({ title: 'Nightly ok', priority: 'default' })])
      const section = screen.getByTestId('notification-feed-needs-you')
      expect(within(section).getByText('Needs you (2)')).toBeTruthy()
      expect(within(section).getByText('Deploy needs you')).toBeTruthy()
      expect(screen.getAllByText('Deploy needs you')).toHaveLength(1)
    })

    it('is left out of the quiet fold and its count', () => {
      renderFeed([approvalChat(), mkN({ ts: '2026-07-24T10:50:00Z', title: 'Quiet one', priority: 'passive', job_id: 'q' })])
      expect(screen.getByRole('button', { name: '1 quiet note' })).toBeTruthy()
      expect(within(screen.getByTestId('notification-feed-needs-you')).getByText('Deploy needs you')).toBeTruthy()
    })

    it('is a group row for the arrow keys', () => {
      renderFeed([approvalChat(), mkN({ ts: '2026-07-24T10:50:00Z', title: 'Loud today', priority: 'default', job_id: 'a' })])
      screen.getByRole('button', { name: 'Open notification: Deploy needs you' }).focus()
      expect(!fireEvent.keyDown(document.activeElement!, { key: 'ArrowDown' })).toBe(true)
      expect(document.activeElement).toBe(screen.getByRole('button', { name: 'Open notification: Loud today' }))
    })

    it('is kept by a day\'s clear, as an approval is', async () => {
      renderFeed([approvalChat(), mkN({ ts: '2026-07-24T10:50:00Z', title: 'Loud today', priority: 'default', job_id: 'a' })])
      const clear = screen.getByRole('button', { name: 'Clear Today' })
      fireEvent.click(clear)
      fireEvent.click(clear)
      await waitFor(() => expect(api.deleteNotification).toHaveBeenCalledTimes(1))
      expect(api.deleteNotification).toHaveBeenCalledWith('2026-07-24T10:50:00Z')
      expect(screen.getByText('Deploy needs you')).toBeTruthy()
    })

    it('leaves the group once its chat settles, as a question chat\'s note does', () => {
      renderFeed([
        waiting({ ...approvalChat(), quiet: true, needs_you_settled: true }),
        mkN({ ts: '2026-07-24T10:50:00Z', title: 'Loud today', priority: 'default', job_id: 'a' }),
      ])
      expect(screen.queryByTestId('notification-feed-needs-you')).toBeNull()
      expect(screen.getByRole('button', { name: '1 quiet note' })).toBeTruthy()
    })
  })
})

describe('NotificationFeed: quiet notes fold into one row per date group', () => {
  it('holds the passive notes behind one row that expands and collapses', () => {
    renderFeed([
      mkN({ ts: '2026-07-24T10:57:00Z', title: 'Quiet one', priority: 'passive', job_id: 'a' }),
      mkN({ ts: '2026-07-24T10:56:00Z', title: 'Quiet two', priority: 'passive', job_id: 'b' }),
      mkN({ ts: '2026-07-24T10:55:00Z', title: 'Loud one', priority: 'default', job_id: 'c' }),
    ])
    const fold = screen.getByRole('button', { name: '2 quiet notes' })
    expect(fold.getAttribute('aria-expanded')).toBe('false')
    expect(screen.queryByText('Quiet one')).toBeNull()
    expect(screen.queryByText('Quiet two')).toBeNull()
    expect(screen.getByText('Loud one')).toBeTruthy()

    fireEvent.click(fold)
    expect(fold.getAttribute('aria-expanded')).toBe('true')
    expect(screen.getByText('Quiet one')).toBeTruthy()
    expect(screen.getByText('Quiet two')).toBeTruthy()

    fireEvent.click(fold)
    expect(fold.getAttribute('aria-expanded')).toBe('false')
    expect(screen.queryByText('Quiet one')).toBeNull()
  })

  it('names one quiet note in the singular', () => {
    renderFeed([mkN({ title: 'Quiet one', priority: 'passive' }), mkN({ ts: '2026-07-24T10:50:00Z', title: 'Loud one' })])
    expect(screen.getByRole('button', { name: '1 quiet note' })).toBeTruthy()
  })

  it('folds nothing when no note is quiet', () => {
    renderFeed([mkN({ title: 'Loud one', priority: 'default' })])
    expect(screen.queryByRole('button', { name: /quiet note/ })).toBeNull()
  })

  it('keeps muted notes behind their own disclosure, out of the fold', () => {
    renderFeed([
      mkN({ ts: '2026-07-24T10:57:00Z', title: 'Quiet one', priority: 'passive', job_id: 'a' }),
      mkN({ ts: '2026-07-24T10:56:00Z', title: 'Muted one', priority: 'passive', silenced: true, job_id: 'b' }),
    ])
    expect(screen.getByRole('button', { name: '1 quiet note' })).toBeTruthy()
    expect(screen.queryByText('Muted one')).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: /Show muted/ }))
    // Shown by its own disclosure, with the fold still closed.
    expect(screen.getByText('Muted one')).toBeTruthy()
    expect(screen.queryByText('Quiet one')).toBeNull()
  })

  describe('a day clear', () => {
    const day = () => [
      mkN({ ts: '2026-07-24T10:58:00Z', title: 'Loud one', priority: 'default', job_id: 'a' }),
      mkN({ ts: '2026-07-24T10:57:00Z', title: 'Quiet one', priority: 'passive', job_id: 'b' }),
    ]
    beforeEach(() => { vi.mocked(api.deleteNotification).mockClear() })

    it('leaves the notes of a closed fold, which were never drawn', async () => {
      renderFeed(day())
      const clear = screen.getByRole('button', { name: 'Clear Today' })
      fireEvent.click(clear)
      fireEvent.click(clear)
      await waitFor(() => expect(api.deleteNotification).toHaveBeenCalledTimes(1))
      expect(api.deleteNotification).toHaveBeenCalledWith('2026-07-24T10:58:00Z')
    })

    it('takes the notes of an open fold, which are on screen', async () => {
      renderFeed(day())
      fireEvent.click(screen.getByRole('button', { name: '1 quiet note' }))
      const clear = screen.getByRole('button', { name: 'Clear Today' })
      fireEvent.click(clear)
      fireEvent.click(clear)
      await waitFor(() => expect(api.deleteNotification).toHaveBeenCalledTimes(2))
      expect(api.deleteNotification).toHaveBeenCalledWith('2026-07-24T10:57:00Z')
    })
  })
})

describe('NotificationFeed: Up/Down walk past a quiet fold', () => {
  // The store holds oldest first and the feed draws newest first, so Today is
  // drawn above Yesterday (as in NotificationFeed.arrowKeys.test.tsx).
  const notes = () => [
    mkN({ ts: '2026-07-23T10:00:00Z', title: 'Loud yesterday', priority: 'default', job_id: 'c' }),
    mkN({ ts: '2026-07-24T10:57:00Z', title: 'Quiet today', priority: 'passive', job_id: 'b' }),
    mkN({ ts: '2026-07-24T10:58:00Z', title: 'Loud today', priority: 'default', job_id: 'a' }),
  ]
  const opener = (title: string) => screen.getByRole('button', { name: `Open notification: ${title}` })
  /** Presses `key` where focus is; true when the feed claimed the keystroke. */
  const press = (key: string) => !fireEvent.keyDown(document.activeElement!, { key })

  it('steps over a closed fold to the next day and back', () => {
    renderFeed(notes())
    opener('Loud today').focus()
    expect(press('ArrowDown')).toBe(true)
    expect(document.activeElement).toBe(opener('Loud yesterday'))
    expect(press('ArrowUp')).toBe(true)
    expect(document.activeElement).toBe(opener('Loud today'))
  })

  it('steps into an open fold\'s notes and out of it', () => {
    renderFeed(notes())
    fireEvent.click(screen.getByRole('button', { name: '1 quiet note' }))
    opener('Loud today').focus()
    expect(press('ArrowDown')).toBe(true)
    expect(document.activeElement).toBe(opener('Quiet today'))
    expect(press('ArrowDown')).toBe(true)
    expect(document.activeElement).toBe(opener('Loud yesterday'))
    expect(press('ArrowUp')).toBe(true)
    expect(document.activeElement).toBe(opener('Quiet today'))
  })
})

describe('NotificationFeed: the last line', () => {
  it('says a finished turn makes no note here, and where its desktop pop-up is turned on', () => {
    renderFeed([mkN({ title: 'Loud one' })])
    const line = screen.getByTestId('notification-feed-finished-turn-line')
    expect(line.textContent).toBe(
      'An ordinary finished turn makes no note here. For a desktop pop-up while you are away, turn it on in Settings.',
    )
    expect(within(line).getByRole('link', { name: 'Settings' }).getAttribute('href')).toBe(
      '/settings/notifications/needs-you',
    )
  })

  it('asks the leave guard before its Settings link leaves the page', () => {
    const guard = vi.fn(() => false)
    function Guarded({ children }: { children: ReactNode }) {
      useRegisterNavigationLeaveGuard(guard)
      return <>{children}</>
    }
    const store = createTestStore({ notifications: { items: [mkN({ title: 'Loud one' })], clearSeq: 0 } as RootState['notifications'] })
    renderWithProviders(
      <NavigationLeaveGuardProvider>
        <Guarded><NotificationFeed selectedTs={null} onSelect={() => {}} variant="panel" /></Guarded>
      </NavigationLeaveGuardProvider>,
      { store },
    )
    const line = screen.getByTestId('notification-feed-finished-turn-line')
    fireEvent.click(within(line).getByRole('link', { name: 'Settings' }))
    expect(guard).toHaveBeenCalled()
  })

  it('is gone once the person turned that note on', () => {
    localStorage.setItem(CHAT_COMPLETE_NOTIFY_KEY, '1')
    renderFeed([mkN({ title: 'Loud one' })])
    expect(screen.queryByTestId('notification-feed-finished-turn-line')).toBeNull()
  })
})

describe('noteText: a needs-you note reads its words from the catalog', () => {
  const stamped = (id: string, params: Record<string, string | number>) =>
    waiting({ title: 'stored title', body: 'stored body', i18n: { id, params } })

  it('names the chat in the title of every kind', () => {
    expect(noteText(stamped('needs_you_answered', { chat: 'Plan' })).title).toBe('Plan needs you')
  })

  it('says Answered for a note that settled on the person\'s reply', () => {
    expect(noteText(stamped('needs_you_answered', { chat: 'Plan' })).body).toBe('Answered · note settled on its own')
  })

  it('says No longer waiting for any other settled note', () => {
    expect(noteText(stamped('needs_you_no_longer_waiting', { chat: 'Plan' })).body).toBe(
      'No longer waiting · note settled on its own',
    )
  })

  it('counts the other waiting asks after the first ask\'s words', () => {
    expect(noteText(stamped('needs_you_waiting_more', { chat: 'Plan', words: 'Ship tonight?', count: 2 })).body).toBe(
      'Ship tonight? · and 2 more',
    )
    expect(noteText(stamped('needs_you_waiting_more', { chat: 'Plan', words: 'Ship tonight?', count: 1 })).body).toBe(
      'Ship tonight? · and 1 more',
    )
  })

  it('counts the waiting asks when the first has no words', () => {
    expect(noteText(stamped('needs_you_more', { chat: 'Plan', count: 3 })).body).toBe('3 more are waiting')
    expect(noteText(stamped('needs_you_more', { chat: 'Plan', count: 1 })).body).toBe('1 more is waiting')
  })

  it('keeps the person\'s own words as stored for a single waiting ask', () => {
    const text = noteText(stamped('needs_you_waiting', { chat: 'Plan' }))
    expect(text.title).toBe('Plan needs you')
    expect(text.body).toBe('stored body')
  })
})
