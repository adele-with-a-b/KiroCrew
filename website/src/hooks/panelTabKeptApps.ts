/**
 * The last visit's rows for the chat side panel's app tabs.
 *
 * A side-panel app tab is restored with the page (`mc-panel-tabs:<slot>`), but its
 * descriptor (title, icon, entry) comes from `GET /api/apps`, so on a reload the tab
 * could not start loading its bundle until that list answered. These rows let it: while
 * the shared `['apps']` query has no answer, `usePanelTabDescriptors` resolves the
 * panel tabs from them, and the tab body starts its bundle import at once
 * (`SidePanelTabBodies.tsx`). They never feed the `['apps']` cache, so every other
 * reader of the list (the rail, link previews, message actions, grant readers, startup
 * modules) still waits for the fresh answer, and so does the app's own mount: AppHost
 * gets only a fresh row.
 *
 * Written from every fresh answer (`api.listApps`, `api/client/apps.ts`, which every
 * `['apps']` read goes through), and removed when the gateway refuses this caller the
 * list. Kept like the panel-tab buckets: per origin, in this browser only, never
 * mirrored to the host (`lib/uiPrefs.ts` decision 3: no ephemeral state).
 *
 * WHAT IS KEPT is a projection, field by field, of what the panel tab needs to start
 * its import, all of it copied from the app's own manifest as the list sends it: per
 * enabled app that declares panel tabs, `name`, `enabled` and each
 * `contributes.panelTabs[]` entry's `id`, `title`, `menuLabel`, `menuDescription`,
 * `icon` and `entry`. Nothing else: no grant, no trust or startup field, no token,
 * nothing about the person. An app's code runs in this document, so every app can
 * read this key, and can write it too. That is why the rows are re-projected on every
 * read, a name or entry that is not a plain path inside the app's own `ui/` directory
 * is dropped (the rule of `docs/decisions/2026-11-23-an-apps-loading-logo-is-its-own-opt-in-field.md`),
 * and a row only ever starts an import of a file the gateway serves to this page
 * anyway. It decides no admission: a startup module reads the fresh list alone.
 */
import type { AppPanelTabDecl, PanelTabAppRecord } from './panelTabRegistry'
import { safeGetItem, safeRemoveItem, safeSetItem } from '../utils/safeStorage'

/** The localStorage key. A storage identifier, never rendered. */
export const KEPT_PANEL_TAB_APPS_KEY = 'kc-panel-tab-apps'
/** The stored shape's version. A value of another version is ignored, never migrated. */
const KEPT_VERSION = 1

interface KeptApp {
  name: string
  enabled: true
  panelTabs: AppPanelTabDecl[]
}

const isText = (v: unknown): v is string => typeof v === 'string' && v !== ''

/** A relative path the app's UI file route serves: no `..` segment, no leading `/`,
 *  no `\` and no `:`. */
function servablePath(p: unknown): p is string {
  return isText(p) && !p.startsWith('/') && !p.includes('\\') && !p.includes(':')
    && !p.split('/').includes('..')
}

function keptTab(raw: unknown): AppPanelTabDecl | null {
  if (!raw || typeof raw !== 'object') return null
  const t = raw as Record<string, unknown>
  if (!isText(t.id) || !isText(t.title) || !isText(t.menuLabel) || !servablePath(t.entry)) return null
  const tab: AppPanelTabDecl = { id: t.id, title: t.title, menuLabel: t.menuLabel, entry: t.entry }
  if (isText(t.menuDescription)) tab.menuDescription = t.menuDescription
  if (isText(t.icon)) tab.icon = t.icon
  return tab
}

/** One app's kept row, or null when it has no usable tab. The name is one path segment. */
function keptApp(name: unknown, tabs: unknown): KeptApp | null {
  if (!servablePath(name) || name.includes('/') || !Array.isArray(tabs)) return null
  const panelTabs = tabs.map(keptTab).filter((t): t is AppPanelTabDecl => t !== null)
  return panelTabs.length ? { name, enabled: true, panelTabs } : null
}

/**
 * Rewrite the kept rows from a fresh `GET /api/apps` answer. Only an enabled app that
 * is live (not skipped at boot) and declares a panel tab is kept, since only those
 * contribute one (`resolvePanelTabs`). An answer naming none removes the key.
 */
export function keepPanelTabApps(fresh: unknown): void {
  const apps: KeptApp[] = []
  for (const raw of Array.isArray(fresh) ? fresh : []) {
    if (!raw || typeof raw !== 'object') continue
    const app = raw as { name?: unknown; enabled?: unknown; unavailable?: unknown; manifest?: { contributes?: { panelTabs?: unknown } } }
    if (app.enabled !== true || app.unavailable) continue
    const kept = keptApp(app.name, app.manifest?.contributes?.panelTabs)
    if (kept) apps.push(kept)
  }
  if (apps.length === 0) safeRemoveItem(KEPT_PANEL_TAB_APPS_KEY)
  else safeSetItem(KEPT_PANEL_TAB_APPS_KEY, JSON.stringify({ v: KEPT_VERSION, apps }))
}

/** Remove the kept rows (the gateway refused this caller the app list). */
export function forgetKeptPanelTabApps(): void {
  safeRemoveItem(KEPT_PANEL_TAB_APPS_KEY)
}

/** The last stored value read, and its rows: every panel-tab reader asks on each
 *  render until the list answers, so a stored value is parsed once. */
let lastRead: { raw: string | null; rows: PanelTabAppRecord[] } = { raw: null, rows: [] }

/**
 * The kept rows as the panel-tab resolver reads `GET /api/apps` records. A value that
 * does not parse, or is of another shape or version, reads as none; a row of the wrong
 * shape is dropped and the rest are kept.
 */
export function readKeptPanelTabApps(): PanelTabAppRecord[] {
  const raw = safeGetItem(KEPT_PANEL_TAB_APPS_KEY)
  if (raw !== lastRead.raw) lastRead = { raw, rows: parseKept(raw) }
  return lastRead.rows
}

function parseKept(raw: string | null): PanelTabAppRecord[] {
  if (raw === null) return []
  let parsed: unknown
  try {
    parsed = JSON.parse(raw)
  } catch {
    return []
  }
  if (!parsed || typeof parsed !== 'object') return []
  const { v, apps } = parsed as { v?: unknown; apps?: unknown }
  if (v !== KEPT_VERSION || !Array.isArray(apps)) return []
  const out: PanelTabAppRecord[] = []
  for (const row of apps) {
    if (!row || typeof row !== 'object') continue
    const { name, enabled, panelTabs } = row as { name?: unknown; enabled?: unknown; panelTabs?: unknown }
    if (enabled !== true) continue
    const kept = keptApp(name, panelTabs)
    if (kept) out.push({ name: kept.name, enabled: true, manifest: { contributes: { panelTabs: kept.panelTabs } } })
  }
  return out
}
