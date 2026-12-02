/**
 * A page that restores an app-contributed side-panel tab starts the app registry
 * chunk while it boots. The tab's entry import waits for that chunk
 * (components/appBundleImport.ts); without this it would start only once the app
 * list had answered and the tab's AppHost had mounted.
 */
import { afterEach, describe, expect, it, vi } from 'vitest'

const registry = vi.hoisted(() => ({
  loadAppRegistry: vi.fn((_opts?: { demanded?: boolean }) => Promise.resolve()),
  appRegistryPrefetchHandlers: {},
  isSpeculativeAppRegistryChunkError: () => false,
}))
vi.mock('../components/appRegistryPrefetch', () => registry)

/** Store one tab of `kind` for `slot`, as a page before the reload left it. */
function storeTab(slot: string, kind: string): void {
  localStorage.setItem(`mc-panel-tabs:${slot}`, JSON.stringify({ activeId: 't1', tabs: [{ id: 't1', kind, title: 'Pippin' }] }))
}

/** Load the panel-tab store the way a page load does: fresh, after storage is set. */
async function boot(): Promise<void> {
  vi.resetModules()
  await import('../hooks/usePanelTabs')
}

afterEach(() => {
  registry.loadAppRegistry.mockClear()
})

describe('the app registry at boot', () => {
  it('starts, without a page reload on failure, when a stored tab is an app-contributed tab', async () => {
    storeTab('chat-1', 'app:pippin:browser')
    await boot()
    expect(registry.loadAppRegistry).toHaveBeenCalledTimes(1)
    expect(registry.loadAppRegistry).toHaveBeenCalledWith({ demanded: false })
  })

  it('does not start when no stored tab is app-contributed', async () => {
    storeTab('chat-1', 'files')
    await boot()
    expect(registry.loadAppRegistry).not.toHaveBeenCalled()
  })

  it('a malformed stored tab does not stop the store from loading', async () => {
    localStorage.setItem('mc-panel-tabs:chat-1', JSON.stringify({ activeId: null, tabs: [null] }))
    await expect(boot()).resolves.toBeUndefined()
    expect(registry.loadAppRegistry).not.toHaveBeenCalled()
  })
})
