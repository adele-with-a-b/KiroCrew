/**
 * A page that restores an app-contributed side-panel tab starts that tab's bundle
 * import from the last visit's row (hooks/panelTabKeptApps.ts) while `GET /api/apps`
 * is still out, and the fresh list wins as soon as it answers. The app itself mounts
 * only from the fresh row; nothing else reads the kept rows.
 *
 * Each case sets storage, then loads the modules fresh, as a page load does (the
 * neighbouring usePanelTabs.registryAtBoot.test.ts does the same for the registry
 * chunk). `GET /api/apps` is a fetch the test answers itself, or never. Every case
 * fails on the base: there no row is kept, so the import waits for the list and no
 * answer writes a kept copy.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, render, screen, waitFor } from '@testing-library/react'
import { createElement } from 'react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { withBase } from '../lib/basePath'

const spies = vi.hoisted(() => ({
  // Never settles: what is asserted is that the import STARTED, and from which row.
  importAppBundle: vi.fn((_path: string, _opts?: { demanded?: boolean }) => new Promise<never>(() => {})),
}))
vi.mock('../components/appBundleImport', () => ({ importAppBundle: spies.importAppBundle }))
vi.mock('../components/appRegistryPrefetch', () => ({
  loadAppRegistry: () => Promise.resolve(),
  appRegistryPrefetchHandlers: {},
  isSpeculativeAppRegistryChunkError: () => false,
}))
// The host and its placeholder render markers, so a case can say which row drew the tab.
vi.mock('../components/AppHost', () => ({
  default: ({ app, entry }: { app: { name: string }; entry?: string }) =>
    createElement('div', { 'data-testid': 'app-host', 'data-app': app.name, 'data-entry': entry }),
}))
vi.mock('../components/AppLoadingFallback', () => ({
  default: ({ appName }: { appName: string }) => createElement('div', { 'data-testid': 'app-loading', 'data-name': appName }),
}))
vi.mock('../lib/safeReload', () => ({ isSafeReload: () => false }))
vi.mock('../lib/embedded', () => ({ isEmbeddedPane: () => false }))
// Heavy bodies the module imports and these cases never render.
vi.mock('../components/DiffPanel', () => ({ default: () => null }))
vi.mock('../components/DetailPanel', () => ({ default: () => null }))
vi.mock('../components/MarkdownPanel', () => ({ default: () => null }))
vi.mock('../components/ArtifactPanel', () => ({ default: () => null }))
vi.mock('../pages/chat/FolderPanel', () => ({ default: () => null }))
vi.mock('../components/WebPreviewPanel', () => ({ default: () => null }))
vi.mock('../components/McpAppFrame', () => ({ default: () => null }))
vi.mock('../components/LazyCliPanel', () => ({ default: () => null }))

const KEY = 'kc-panel-tab-apps'
const SLOT = 'chat-1'
const KIND = 'app:pippin:browser'
const TAB = { id: 'browser', title: 'Pippin', menuLabel: 'Open Pippin', icon: 'BookOpen', entry: 'panel.mjs' }
const KEPT = { v: 1, apps: [{ name: 'pippin', enabled: true, panelTabs: [TAB] }] }

/** The open tab a page before the reload left in the strip, and any *extra* app tab kinds. */
function storeOpenTab(extra: string[] = []): void {
  const tab = (kind: string) => ({ id: kind, kind, title: 'Pippin', appName: kind.split(':')[1], appTabId: 'browser', slot: SLOT })
  localStorage.setItem(`mc-panel-tabs:${SLOT}`, JSON.stringify({ activeId: KIND, tabs: [KIND, ...extra].map(tab) }))
}

function keepRow(value: unknown = KEPT): void {
  localStorage.setItem(KEY, typeof value === 'string' ? value : JSON.stringify(value))
}

/** One fresh `GET /api/apps` row for the app. */
function freshRow(over: Record<string, unknown> = {}): Record<string, unknown> {
  return { name: 'pippin', version: '2.0.0', enabled: true, manifest: { contributes: { panelTabs: [TAB] } }, ...over }
}

let answerApps: ((rows: unknown[]) => void) | null = null
const fetchMock = vi.fn((input: RequestInfo | URL): Promise<Response> => {
  if (String(input).endsWith('/api/apps')) {
    return new Promise<Response>(resolve => {
      answerApps = rows => resolve(new Response(JSON.stringify(rows), { status: 200, headers: { 'content-type': 'application/json' } }))
    })
  }
  return Promise.resolve(new Response('{}', { status: 404, headers: { 'content-type': 'application/json' } }))
})

/** Load the modules fresh after storage is set, and mount the strip, the panel's app
 *  tab bodies (as `SidePanel` mounts them, from every stored app tab) and the
 *  startup modules. */
async function boot(): Promise<void> {
  vi.resetModules()
  const { usePanelTabs, useAllAppTabs } = await import('../hooks/usePanelTabs')
  const { usePanelTabDescriptors } = await import('../hooks/panelTabRegistry')
  const { AppPanelTabBody } = await import('../pages/chat/SidePanelTabBodies')
  const { default: StartupModules } = await import('../components/StartupModules')
  function Panel() {
    const { tabs } = usePanelTabs(SLOT, usePanelTabDescriptors())
    const bodies = useAllAppTabs()
    return createElement('div', null,
      tabs.map(t => createElement('span', { key: t.id, role: 'tab', 'aria-label': t.title })),
      bodies.map(t => createElement(AppPanelTabBody, { key: t.id, kind: t.kind, active: true, slot: SLOT })),
    )
  }
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(createElement(QueryClientProvider, { client },
    createElement(MemoryRouter, null, createElement(Panel), createElement(StartupModules))))
  // The list was asked for (and is now held open by the test).
  await waitFor(() => expect(answerApps).not.toBeNull())
}

async function answer(rows: unknown[]): Promise<void> {
  await act(async () => { answerApps?.(rows) })
}

const importedPaths = () => spies.importAppBundle.mock.calls.map(([path]) => path)
const chip = () => screen.queryByRole('tab', { name: 'Pippin' })

beforeEach(() => {
  answerApps = null
  spies.importAppBundle.mockClear()
  fetchMock.mockClear()
  vi.stubGlobal('fetch', fetchMock)
})

afterEach(() => {
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

describe('an open app tab on a reload, with the last visit’s row kept', () => {
  it('starts its bundle import while /api/apps has not answered, and the app waits for the fresh row', async () => {
    storeOpenTab()
    keepRow()
    await boot()
    await waitFor(() => expect(importedPaths()).toEqual([withBase('/apps/pippin/ui/panel.mjs')]))
    // A speculative load must never reload the page.
    expect(spies.importAppBundle.mock.calls[0][1]).toEqual({ demanded: false })
    // The tab is in the strip and shows the loading placeholder, named by its title.
    expect(chip()).not.toBeNull()
    expect(screen.getByTestId('app-loading').getAttribute('data-name')).toBe('Pippin')
    // The host, which hands the app its API paths and grants, has no row yet.
    expect(screen.queryByTestId('app-host')).toBeNull()
  })

  it('closes when the fresh list arrives without the app, and the kept row goes too', async () => {
    storeOpenTab()
    keepRow()
    await boot()
    await waitFor(() => expect(importedPaths()).toHaveLength(1))
    await answer([])
    await waitFor(() => expect(chip()).toBeNull())
    expect(screen.queryByTestId('app-loading')).toBeNull()
    expect(screen.queryByTestId('app-host')).toBeNull()
    expect(localStorage.getItem(KEY)).toBeNull()
  })

  it('closes when the fresh list has the app disabled', async () => {
    storeOpenTab()
    keepRow()
    await boot()
    await waitFor(() => expect(importedPaths()).toHaveLength(1))
    await answer([freshRow({ enabled: false })])
    await waitFor(() => expect(chip()).toBeNull())
    expect(screen.queryByTestId('app-loading')).toBeNull()
    expect(screen.queryByTestId('app-host')).toBeNull()
    expect(localStorage.getItem(KEY)).toBeNull()
  })

  it('mounts the host from the fresh row, with the entry an update since gave it', async () => {
    storeOpenTab()
    keepRow()
    await boot()
    await waitFor(() => expect(importedPaths()).toHaveLength(1))
    const updated = [{ ...TAB, entry: 'panel-v2.mjs' }]
    await answer([freshRow({ manifest: { contributes: { panelTabs: updated } } })])
    const host = await screen.findByTestId('app-host')
    expect(host.getAttribute('data-app')).toBe('pippin')
    expect(host.getAttribute('data-entry')).toBe('panel-v2.mjs')
    expect(screen.queryByTestId('app-loading')).toBeNull()
    expect(JSON.parse(localStorage.getItem(KEY) ?? 'null')).toEqual({ v: 1, apps: [{ name: 'pippin', enabled: true, panelTabs: updated }] })
  })

  it('never admits a startup module from a kept row', async () => {
    storeOpenTab()
    // A row that also names an admitted startup module, as a planted or older copy could.
    keepRow({ v: 1, apps: [{ ...KEPT.apps[0], startup: { state: 'admitted', entry: 'startup.mjs', digest: 'abc' }, manifest: { ui: { entry: 'page.mjs' } } }] })
    await boot()
    await waitFor(() => expect(importedPaths()).toEqual([withBase('/apps/pippin/ui/panel.mjs')]))
    // No host mounted at all: neither a startup module nor the tab's app.
    expect(screen.queryByTestId('app-host')).toBeNull()
    expect(importedPaths().filter(path => path.includes('startup'))).toEqual([])
  })

  it('sets the list and import marks once each', async () => {
    const mark = vi.spyOn(performance, 'mark')
    storeOpenTab()
    keepRow()
    await boot()
    await waitFor(() => expect(importedPaths()).toHaveLength(1))
    await answer([freshRow()])
    await screen.findByTestId('app-host')
    // Sorted: the import and the ask start in the same commit's effects.
    const ours = mark.mock.calls.map(([name]) => String(name)).filter(name => name.startsWith('kc:')).sort()
    expect(ours).toEqual(['kc:app-tab:import', 'kc:apps-list:answered', 'kc:apps-list:asked'])
  })
})

describe('an open app tab on a reload, with no usable kept row', () => {
  it('waits for the list exactly as before, then keeps the row from its answer', async () => {
    storeOpenTab()
    await boot()
    expect(chip()).toBeNull()
    expect(screen.queryByTestId('app-loading')).toBeNull()
    expect(importedPaths()).toEqual([])
    await answer([freshRow()])
    expect((await screen.findByTestId('app-host')).getAttribute('data-entry')).toBe('panel.mjs')
    expect(chip()).not.toBeNull()
    expect(JSON.parse(localStorage.getItem(KEY) ?? 'null')).toEqual(KEPT)
  })

  it.each<[string, unknown, string[]]>([
    ['does not parse', '{not json', []],
    ['is of another version', { ...KEPT, v: 2 }, []],
    ['holds no list', { v: 1, apps: { pippin: KEPT.apps[0] } }, []],
    ['has a tab with no entry', { v: 1, apps: [{ name: 'pippin', enabled: true, panelTabs: [{ id: 'browser', title: 'Pippin', menuLabel: 'Open Pippin' }] }] }, []],
    ['has an entry outside the app', { v: 1, apps: [{ name: 'pippin', enabled: true, panelTabs: [{ ...TAB, entry: '../../api/apps' }] }] }, []],
    // A stored tab of the matching kind too, so only the name rule stops the import.
    ['has a name that is not a path segment', { v: 1, apps: [{ name: '..', enabled: true, panelTabs: [TAB] }] }, ['app:..:browser']],
    ['is not enabled', { v: 1, apps: [{ name: 'pippin', enabled: 'yes', panelTabs: [TAB] }] }, []],
  ])('ignores a kept value that %s, and the answer replaces it', async (_what, value, extraTabs) => {
    storeOpenTab(extraTabs)
    keepRow(value)
    await boot()
    expect(chip()).toBeNull()
    expect(importedPaths()).toEqual([])
    await answer([freshRow()])
    await screen.findByTestId('app-host')
    expect(JSON.parse(localStorage.getItem(KEY) ?? 'null')).toEqual(KEPT)
  })

  it('keeps no grant, trust or startup field from the answer', async () => {
    storeOpenTab()
    await boot()
    await answer([freshRow({
      origin: 'builtin',
      approvedGrants: [{ scope: 'files:read' }],
      trustRepository: 'https://example.invalid/pippin',
      startup: { state: 'admitted', entry: 'startup.mjs', digest: 'abc' },
      browserGrant: { approved: ['read'] },
      openFilesGrant: { approved: true },
      frameSourcesGrant: { approved: ['https://example.invalid'], staged: [] },
      update: { available: true, version: '3.0.0' },
      manifest: { permissions: { api: ['/api/files'] }, contributes: { panelTabs: [TAB] } },
    })])
    await waitFor(() => expect(localStorage.getItem(KEY)).not.toBeNull())
    const raw = localStorage.getItem(KEY) ?? ''
    for (const field of ['approvedGrants', 'trustRepository', 'startup', 'Grant', 'origin', 'permissions', 'update', 'version', 'invalid']) {
      expect(raw).not.toContain(field)
    }
    const kept = JSON.parse(raw) as typeof KEPT
    expect(Object.keys(kept.apps[0]).sort()).toEqual(['enabled', 'name', 'panelTabs'])
    expect(Object.keys(kept.apps[0].panelTabs[0]).sort()).toEqual(['entry', 'icon', 'id', 'menuLabel', 'title'])
  })
})
