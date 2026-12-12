import { afterEach, describe, expect, it, vi } from 'vitest'
import React from 'react'
import { renderHook, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { Provider } from 'react-redux'
import { createTestStore } from './helpers'
import { useKiroUsageReadout } from '../shell/topbar/kiroUsageReadout'

/**
 * The readout hands the top bar and the phone menus no "Sign in to Kiro"
 * shortcut: on a harness with no balance here it reports the hidden credits
 * segment and nothing else, and it never reads Crew's own sign-in status. The
 * sign-in itself stays on Settings > Kiro account.
 */

vi.mock('../api/client', () => ({
  api: {
    sessionsUsage: vi.fn(),
    kirocrewConfig: vi.fn(),
    kasLoginStatus: vi.fn(),
  },
}))

vi.mock('../pages/developer/useKiroSignInOffered', () => ({
  useKiroSignInOffered: () => true,
}))

async function mount(acp_backend: string) {
  const { api } = await import('../api/client')
  vi.mocked(api).kirocrewConfig.mockResolvedValue({ agent: { acp_backend } } as never)
  // Off KAS the usage read is refused (503 before kiro-cli is ready).
  vi.mocked(api).sessionsUsage.mockRejectedValue(new Error('kiro_prerequisite_required'))
  vi.mocked(api).kasLoginStatus.mockResolvedValue({ authenticated: false } as never)
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const store = createTestStore()
  function Wrapper({ children }: { children: React.ReactNode }) {
    return <Provider store={store}><QueryClientProvider client={queryClient}><MemoryRouter>{children}</MemoryRouter></QueryClientProvider></Provider>
  }
  const view = renderHook(() => useKiroUsageReadout(), { wrapper: Wrapper })
  await waitFor(() => expect(queryClient.getQueryState(['kirocrewConfig'])?.status).toBe('success'))
  await waitFor(() => expect(queryClient.getQueryState(['kiro-usage'])?.status).toBe('error'))
  return { api, queryClient, ...view }
}

describe('the readout offers no Kiro sign-in shortcut', () => {
  afterEach(() => {
    vi.clearAllMocks()
  })

  it('on a non-Kiro harness with no Kiro sign-in stored, hides the credits segment and offers nothing in its place', async () => {
    const { result, api, queryClient } = await mount('claude')
    expect(result.current.usageSegmentHidden).toBe(true)
    expect(Object.keys(result.current).sort()).toEqual(
      ['kiroAccountEntry', 'kiroUsageOpen', 'kiroUsageState', 'setKiroUsageOpen', 'usageSegmentHidden'],
    )
    expect(vi.mocked(api).kasLoginStatus).not.toHaveBeenCalled()
    expect(queryClient.getQueryState(['kas-login'])).toBeUndefined()
  })

  it('leaves a Kiro harness to its own credits segment', async () => {
    const { result, api } = await mount('kiro')
    expect(result.current.usageSegmentHidden).toBe(false)
    expect(vi.mocked(api).kasLoginStatus).not.toHaveBeenCalled()
  })
})
