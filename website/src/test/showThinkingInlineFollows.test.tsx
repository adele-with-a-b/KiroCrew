/**
 * Show Thinking Inline follows the workspace (`dashboard.show_thinking_inline`).
 * `useConfigShowThinkingInline`, which the app shell mounts in every window, brings
 * this browser's `collapseAllSteps` copy to the served value, and publishes a
 * stored ON once to a workspace that never chose. The gateway is a fake holding one
 * value; a "browser" is a fresh QueryClient over its own storage.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, renderHook, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider, focusManager, useQuery } from '@tanstack/react-query'
import type { ReactNode } from 'react'

const { gateway, readMock, writeMock } = vi.hoisted(() => ({
  gateway: { value: '' as string, failRead: false },
  readMock: vi.fn(),
  writeMock: vi.fn(),
}))
vi.mock('../api/dashboardConfigQuery', () => ({ fetchDashboardConfig: readMock }))
vi.mock('../api/client', async importOriginal => {
  const actual = await importOriginal<typeof import('../api/client')>()
  return { ...actual, api: { ...actual.api, updateDashboardConfig: writeMock } }
})

import { useConfigShowThinkingInline } from '../hooks/useConfigShowThinkingInline'
import { loadChatConfig, saveChatConfig } from '../pages/chat/ChatSettings'

const KEY = ['dashboardConfig']

/** One browser: its stored chat config (none = an empty profile) and the shell hook. */
function openBrowser(stored?: Record<string, unknown>) {
  if (stored) localStorage.setItem('mc-chat-config', JSON.stringify(stored))
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const wrapper = ({ children }: { children: ReactNode }) => <QueryClientProvider client={qc}>{children}</QueryClientProvider>
  // The second observer reads the same query in the same render, so `result.current`
  // shows the value the hook's effect was handed.
  const hook = renderHook(() => {
    useConfigShowThinkingInline()
    return useQuery<{ show_thinking_inline?: string }>({ queryKey: KEY, queryFn: readMock, staleTime: 30_000 }).data
  }, { wrapper })
  return { qc, ...hook }
}

/** Flush the effects of every render so far, so an assertion that nothing happened is not early. */
const settle = () => act(async () => {})
const folds = () => loadChatConfig().collapseAllSteps

beforeEach(() => {
  localStorage.clear()
  gateway.value = ''
  gateway.failRead = false
  readMock.mockReset()
  readMock.mockImplementation(() => gateway.failRead
    ? Promise.reject(new Error('down'))
    : Promise.resolve({ show_thinking_inline: gateway.value }))
  writeMock.mockReset()
  writeMock.mockImplementation((body: { show_thinking_inline: string }) => {
    gateway.value = body.show_thinking_inline
    return Promise.resolve({ ok: true })
  })
})

afterEach(() => {
  focusManager.setFocused(undefined)
  vi.useRealTimers()
})

describe('useConfigShowThinkingInline', () => {
  it('publishes a stored ON once to an empty workspace, and a second browser with empty storage then reads ON', async () => {
    const first = openBrowser({ collapseAllSteps: false })
    await waitFor(() => expect(first.result.current?.show_thinking_inline).toBe('on'))
    await settle()
    expect(writeMock).toHaveBeenCalledTimes(1)
    expect(writeMock).toHaveBeenCalledWith({ show_thinking_inline: 'on' })
    first.unmount()

    localStorage.clear()
    expect(folds()).toBe(true)
    const second = openBrowser()
    await waitFor(() => expect(second.result.current?.show_thinking_inline).toBe('on'))
    await waitFor(() => expect(folds()).toBe(false))
    expect(writeMock).toHaveBeenCalledTimes(1)
  })

  it('writes nothing for an empty profile on an empty workspace, which stays empty and folds as by default', async () => {
    const b = openBrowser()
    await waitFor(() => expect(b.result.current?.show_thinking_inline).toBe(''))
    await settle()
    expect(writeMock).not.toHaveBeenCalled()
    expect(gateway.value).toBe('')
    expect(folds()).toBe(true)
    expect(localStorage.getItem('mc-chat-config')).toBeNull()
  })

  it('turns a browser storing OFF to ON when the workspace says on, and writes nothing up', async () => {
    gateway.value = 'on'
    const changed = vi.fn()
    window.addEventListener('mc-config-changed', changed)
    const b = openBrowser({ collapseAllSteps: true })
    await waitFor(() => expect(b.result.current?.show_thinking_inline).toBe('on'))
    await waitFor(() => expect(folds()).toBe(false))
    window.removeEventListener('mc-config-changed', changed)
    expect(changed).toHaveBeenCalled()
    await settle()
    expect(writeMock).not.toHaveBeenCalled()
    expect(gateway.value).toBe('on')
  })

  it('writes nothing for a stored OFF on an empty workspace', async () => {
    const b = openBrowser({ collapseAllSteps: true })
    await waitFor(() => expect(b.result.current?.show_thinking_inline).toBe(''))
    await settle()
    expect(writeMock).not.toHaveBeenCalled()
    expect(folds()).toBe(true)
  })

  it('writes nothing for a default-filled copy whose stored object has no collapse key', async () => {
    const b = openBrowser({ showTimestamps: false, contentWidth: 'full' })
    // What `loadChatConfig()` answers here is the default, not a stored choice.
    expect(folds()).toBe(true)
    await waitFor(() => expect(b.result.current?.show_thinking_inline).toBe(''))
    await settle()
    expect(writeMock).not.toHaveBeenCalled()
    expect(gateway.value).toBe('')
  })

  it('does not undo a flip just made in this tab when a refetch serves the same value', async () => {
    gateway.value = 'on'
    const b = openBrowser()
    await waitFor(() => expect(folds()).toBe(false))
    // Turned off here; the switch's own send has not landed, so the workspace still says on.
    saveChatConfig({ ...loadChatConfig(), collapseAllSteps: true })
    await act(() => b.qc.refetchQueries({ queryKey: KEY }))
    b.rerender()
    await settle()
    expect(readMock).toHaveBeenCalledTimes(2)
    expect(folds()).toBe(true)
    expect(writeMock).not.toHaveBeenCalled()
  })

  it('updates an open tab with no reload when a focus refetch serves a new value', async () => {
    vi.useFakeTimers({ toFake: ['Date'] })
    vi.setSystemTime(new Date('2026-12-07T12:00:00Z'))
    gateway.value = 'off'
    const b = openBrowser()
    await waitFor(() => expect(b.result.current?.show_thinking_inline).toBe('off'))
    expect(folds()).toBe(true)
    // Another browser turns it on; this tab is focused again after its copy went stale.
    gateway.value = 'on'
    vi.setSystemTime(new Date('2026-12-07T12:00:31Z'))
    act(() => {
      focusManager.setFocused(false)
      focusManager.setFocused(true)
    })
    await waitFor(() => expect(b.result.current?.show_thinking_inline).toBe('on'))
    await waitFor(() => expect(folds()).toBe(false))
    expect(readMock).toHaveBeenCalledTimes(2)
    expect(writeMock).not.toHaveBeenCalled()
  })

  it('follows on a window focus event once the read is 30 s old, for a window that stayed visible', async () => {
    vi.useFakeTimers({ toFake: ['Date'] })
    vi.setSystemTime(new Date('2026-12-07T12:00:00Z'))
    gateway.value = 'off'
    const b = openBrowser()
    await waitFor(() => expect(b.result.current?.show_thinking_inline).toBe('off'))
    // Clicked into before the read is 30 s old: nothing is read.
    vi.setSystemTime(new Date('2026-12-07T12:00:29Z'))
    act(() => { window.dispatchEvent(new Event('focus')) })
    await settle()
    expect(readMock).toHaveBeenCalledTimes(1)
    // Another browser turns it on; no `visibilitychange` fires, only `focus`.
    gateway.value = 'on'
    vi.setSystemTime(new Date('2026-12-07T12:00:31Z'))
    act(() => { window.dispatchEvent(new Event('focus')) })
    await waitFor(() => expect(folds()).toBe(false))
    expect(readMock).toHaveBeenCalledTimes(2)
    expect(writeMock).not.toHaveBeenCalled()
  })

  it('keeps this browser\'s copy when a read fails', async () => {
    gateway.failRead = true
    const b = openBrowser({ collapseAllSteps: false })
    await waitFor(() => expect(b.qc.getQueryState(KEY)?.status).toBe('error'))
    await settle()
    expect(folds()).toBe(false)
    expect(writeMock).not.toHaveBeenCalled()

    // And a failed refetch after a good read keeps the value that read brought.
    gateway.failRead = false
    gateway.value = 'off'
    await act(() => b.qc.refetchQueries({ queryKey: KEY }))
    await waitFor(() => expect(folds()).toBe(true))
    gateway.failRead = true
    await act(() => b.qc.refetchQueries({ queryKey: KEY }))
    await settle()
    expect(b.qc.getQueryState(KEY)?.status).toBe('error')
    expect(folds()).toBe(true)
    expect(writeMock).not.toHaveBeenCalled()
  })
})
