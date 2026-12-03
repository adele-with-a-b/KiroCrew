/**
 * User Timing marks for one page load's path to an open side-panel app tab.
 *
 * Each is set once per load, the first time its moment comes, so a before-and-after
 * measure reads it with `performance.getEntriesByName(name)[0].startTime` (the time
 * since the navigation started) or in the browser's Performance panel. Nothing is
 * sent anywhere: like `dashboardTiming.ts`, this is a probe, not a telemetry channel.
 *
 * - `kc:apps-list:asked` / `kc:apps-list:answered`: the first `GET /api/apps` is sent /
 *   its list is in (`api/client/apps.ts`).
 * - `kc:app-tab:import`: a side-panel app tab's bundle import starts, from the last
 *   visit's row or from the fresh one (`SidePanelTabBodies.tsx`, `AppHost.tsx`).
 * - `kc:app-tab:drawn`: that tab's app has made its first commit (`AppHost.tsx`).
 */
export type LoadMark =
  | 'kc:apps-list:asked'
  | 'kc:apps-list:answered'
  | 'kc:app-tab:import'
  | 'kc:app-tab:drawn'

const marked = new Set<LoadMark>()

/** Set *name* unless this load already set it. Never throws into the page it measures. */
export function markOnce(name: LoadMark): void {
  if (marked.has(name)) return
  marked.add(name)
  try {
    performance.mark?.(name)
  } catch {
    /* a timing probe must never throw into the page */
  }
}

/** Test seam: forget which marks this load set. */
export function __resetLoadMarksForTests(): void {
  marked.clear()
}
