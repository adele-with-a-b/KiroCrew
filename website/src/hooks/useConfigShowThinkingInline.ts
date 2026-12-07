import { useEffect, useRef } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { api } from '../api/client'
import { fetchDashboardConfig } from '../api/dashboardConfigQuery'
import { loadChatConfig, saveChatConfig, storedChatConfigField, type DashboardConfig } from '../pages/chat/ChatSettings'

/**
 * Bring this browser's Show Thinking Inline copy (`collapseAllSteps` in
 * `mc-chat-config`) to the workspace's `dashboard.show_thinking_inline`, from the
 * app shell, so every window of every browser, port, desktop app and phone follows
 * the switch. The copy stays the render cache: `saveChatConfig` fires
 * `mc-config-changed`, and every reader re-renders.
 *
 * - A served `'on'` / `'off'` that is new to this hook (its first read included)
 *   and differs from the copy is saved into the copy. The copy is never written up.
 * - A refetch serving the value it last read changes nothing, so a stale answer
 *   cannot undo a flip just made in this tab.
 * - On `''` (never chosen) it publishes `'on'` once, and only when the RAW stored
 *   object holds `collapseAllSteps: false`. A stored `true` proves no choice: an
 *   earlier `saveChatConfig` wrote the whole default-filled object, so an old
 *   profile can hold one nobody chose, and publishing it would undo an ON
 *   everywhere. Only the Settings switch writes anything else.
 * - While loading, after a failed read and from a gateway that does not know the
 *   key, the copy holds.
 */
export function useConfigShowThinkingInline(): void {
  const qc = useQueryClient()
  const { data } = useQuery<Pick<DashboardConfig, 'show_thinking_inline'>>({
    queryKey: ['dashboardConfig'],
    queryFn: fetchDashboardConfig,
    staleTime: 30_000,
  })
  const served = data?.show_thinking_inline
  const lastRead = useRef<string | undefined>(undefined)
  const published = useRef(false)
  useEffect(() => {
    if (served === undefined || served === lastRead.current) return
    lastRead.current = served
    if (served === 'on' || served === 'off') {
      const cfg = loadChatConfig()
      const collapse = served === 'off'
      if (cfg.collapseAllSteps !== collapse) saveChatConfig({ ...cfg, collapseAllSteps: collapse })
      return
    }
    if (served !== '' || published.current || storedChatConfigField('collapseAllSteps') !== false) return
    published.current = true
    api.updateDashboardConfig({ show_thinking_inline: 'on' })
      .then(() => qc.invalidateQueries({ queryKey: ['dashboardConfig'] }))
      // Best-effort: the copy holds, and the next flip of the switch publishes.
      .catch(() => {})
  }, [served, qc])
}
