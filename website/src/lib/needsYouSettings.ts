/** The owner's Needs you choices that change how the dashboard draws, read from
 *  the shared `['kirocrewConfig']` query (Settings › Notifications › Needs you).
 *  A config change reaches every open dashboard through the server's `config`
 *  refresh frame, so every reader follows a save without a reload.
 *
 *  Each reader applies the config loader's rule for an absent or hand-edited
 *  value: the default, never a third look. */
import { useQuery } from '@tanstack/react-query'
import { api } from '../api/client'

/** What the number in the browser tab counts. */
export type TabTitleCount = 'needs_you' | 'unread' | 'off'
/** How a session card draws unread. */
export type UnreadDotLook = 'quiet' | 'bright' | 'off'

export interface NeedsYouSettings {
  /** `dashboard.needs_you_group`. */
  group: boolean
  /** `dashboard.tab_title_count`. */
  tabTitleCount: TabTitleCount
  /** `dashboard.show_unread_dot` false is off; else `dashboard.unread_dot_style`. */
  unreadDot: UnreadDotLook
}

type NeedsYouDashboardCfg = {
  needs_you_group?: unknown
  tab_title_count?: unknown
  show_unread_dot?: unknown
  unread_dot_style?: unknown
}

/** The choices from a config body's `dashboard` section. Only a literal `false`
 *  turns the group or the dot off; only a known mode or style is taken. */
export function needsYouSettingsOf(d: NeedsYouDashboardCfg | undefined): NeedsYouSettings {
  const mode = d?.tab_title_count
  return {
    group: d?.needs_you_group !== false,
    tabTitleCount: mode === 'unread' || mode === 'off' ? mode : 'needs_you',
    unreadDot: d?.show_unread_dot === false ? 'off' : d?.unread_dot_style === 'bright' ? 'bright' : 'quiet',
  }
}

/** The choices for this render. Before the config arrives, the defaults. */
export function useNeedsYouSettings(): NeedsYouSettings {
  const { data } = useQuery<{ dashboard?: NeedsYouDashboardCfg }>({ queryKey: ['kirocrewConfig'], queryFn: () => api.kirocrewConfig() })
  return needsYouSettingsOf(data?.dashboard)
}
