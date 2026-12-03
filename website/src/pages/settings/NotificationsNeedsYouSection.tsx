import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Lock } from 'lucide-react'
import { api } from '../../api/client'
import { SettingsSection, SettingsCard, SettingsToggle, SettingsButtonGroup } from '../../components/settings'
import ErrorNotice from '../../components/ErrorNotice'
import { saveChatCompleteNotify, useChatCompleteNotify } from '../../hooks/chatCompleteNotify'
import { i18nT } from '../../i18n/t'
import { useOptimisticConfigPaths, setConfigPathValue } from './useOptimisticConfigPaths'

/**
 * Settings › Notifications › Needs you: the owner's switches over the chats
 * that wait on them, one row per stored setting.
 *
 * Rows 1-8 are `dashboard.*` keys in config.json, written through the owner's
 * own `PATCH /api/config/kirocrew`. Row 9 is the per-device browser setting the
 * Desktop alerts page also draws (`chatCompleteNotify`), so its reach stays
 * this browser.
 *
 * Only the unread dot names a `configKey`. The other keys have no curated rule
 * in the config route's table, so the route writes them by the schema-derived
 * rule, which refuses a key the settings registry maps to a control; a
 * `configKey` here would make every save of them fail.
 *
 * Its own file so the settings registry maps it to the `needs-you` rail page
 * (settingsExtract FILE map) instead of the bare Notifications tab.
 */

type NeedsYouCfg = {
  dashboard?: {
    needs_you_group?: boolean
    tab_title_count?: string
    show_unread_dot?: boolean
    unread_dot_style?: string
    needs_you_count_labelled?: boolean
    needs_you_note?: boolean
    needs_you_banner?: boolean
    needs_you_push?: boolean
    needs_you_push_hide_words?: boolean
  }
}

type SwitchKey =
  | 'needs_you_group'
  | 'needs_you_count_labelled'
  | 'needs_you_note'
  | 'needs_you_banner'
  | 'needs_you_push'
  | 'needs_you_push_hide_words'

/** The defaults the config loader reads for an absent key. */
const SWITCH_DEFAULTS: Record<SwitchKey, boolean> = {
  needs_you_group: true,
  needs_you_count_labelled: true,
  needs_you_note: true,
  needs_you_banner: true,
  needs_you_push: true,
  needs_you_push_hide_words: false,
}

const TAB_COUNT_MODES = ['needs_you', 'unread', 'off'] as const
type DotChoice = 'quiet' | 'off' | 'bright'

/** The dot's one choice from its two keys: `show_unread_dot` false is Off;
 *  otherwise the style, where anything but `bright` reads as quiet (the loader's rule). */
function dotChoiceOf(d: NeedsYouCfg['dashboard']): DotChoice {
  if (d?.show_unread_dot === false) return 'off'
  return d?.unread_dot_style === 'bright' ? 'bright' : 'quiet'
}

const DOT_PATH = 'dashboard.unread_dot'

export function NeedsYouSection() {
  const qc = useQueryClient()
  const cfgQ = useQuery<NeedsYouCfg>({ queryKey: ['kirocrewConfig'], queryFn: () => api.kirocrewConfig() })
  const overlay = useOptimisticConfigPaths(qc)
  const [failed, setFailed] = useState(false)
  const notifyTurnDone = useChatCompleteNotify()
  const d = cfgQ.data?.dashboard
  const ready = cfgQ.isSuccess

  const valueMut = useMutation(overlay.mutationOpts<{ path: string; value: unknown }>({
    queryKey: ['kirocrewConfig'],
    mutationFn: ({ path, value }) => api.patchConfig(path, value),
    path: v => v.path,
    displayValue: v => v.value,
    applyToCache: (cached, v) => setConfigPathValue(cached as NeedsYouCfg, v.path, v.value),
    onFailure: () => setFailed(true),
    onSupersede: () => setFailed(false),
  }))

  // The style is written first: when the second write fails, `show_unread_dot`
  // still holds the old choice, so the row reads as it did before the press.
  const dotMut = useMutation(overlay.mutationOpts<{ choice: DotChoice; from: DotChoice }>({
    queryKey: ['kirocrewConfig'],
    mutationFn: async ({ choice, from }) => {
      if (choice === 'off') return api.patchConfig('dashboard.show_unread_dot', false)
      await api.patchConfig('dashboard.unread_dot_style', choice)
      if (from === 'off') await api.patchConfig('dashboard.show_unread_dot', true)
    },
    path: () => DOT_PATH,
    displayValue: v => v.choice,
    applyToCache: (cached, { choice }) => {
      const shown = setConfigPathValue(cached as NeedsYouCfg, 'dashboard.show_unread_dot', choice !== 'off')
      return choice === 'off' ? shown : setConfigPathValue(shown, 'dashboard.unread_dot_style', choice)
    },
    onFailure: () => setFailed(true),
    onSupersede: () => setFailed(false),
  }))

  // The props a stored switch shares; each row keeps its own literal label so
  // the settings extractor indexes it.
  const switchProps = (key: SwitchKey) => {
    const path = `dashboard.${key}`
    const stored = d?.[key]
    const server = typeof stored === 'boolean' ? stored : SWITCH_DEFAULTS[key]
    return {
      checked: overlay.shown(path, server),
      onChange: (value: boolean) => valueMut.mutate({ path, value }),
      disabled: !ready,
    }
  }

  const storedCount = d?.tab_title_count
  const tabCount = overlay.shown(
    'dashboard.tab_title_count',
    (TAB_COUNT_MODES as readonly string[]).includes(storedCount ?? '') ? (storedCount as string) : 'needs_you',
  )
  const storedDot = dotChoiceOf(d)
  const dot = overlay.shown<DotChoice>(DOT_PATH, storedDot)

  return (
    <SettingsSection
      title={i18nT('pages.settings.notificationsPanel.needs_you_title')}
      description={i18nT('pages.settings.notificationsPanel.needs_you_sub')}
    >
      <SettingsCard>
        <SettingsToggle
          label={i18nT('pages.settings.notificationsPanel.needs_you_group_label')}
          description={i18nT('pages.settings.notificationsPanel.needs_you_group_help')}
          {...switchProps('needs_you_group')}
        />
        <SettingsButtonGroup
          label={i18nT('pages.settings.notificationsPanel.needs_you_tab_count_label')}
          description={i18nT('pages.settings.notificationsPanel.needs_you_tab_count_help')}
          value={tabCount}
          options={[
            { value: 'needs_you', label: i18nT('pages.settings.notificationsPanel.needs_you_tab_count_needs_you') },
            { value: 'unread', label: i18nT('pages.settings.notificationsPanel.needs_you_tab_count_unread') },
            { value: 'off', label: i18nT('pages.settings.notificationsPanel.needs_you_tab_count_off') },
          ]}
          onChange={value => valueMut.mutate({ path: 'dashboard.tab_title_count', value })}
          disabled={!ready}
        />
        <SettingsButtonGroup
          label={i18nT('pages.settings.notificationsPanel.needs_you_unread_dot_label')}
          description={i18nT('pages.settings.notificationsPanel.needs_you_unread_dot_help')}
          value={dot}
          options={[
            { value: 'quiet', label: i18nT('pages.settings.notificationsPanel.needs_you_unread_dot_quiet') },
            { value: 'off', label: i18nT('pages.settings.notificationsPanel.needs_you_unread_dot_off') },
            { value: 'bright', label: i18nT('pages.settings.notificationsPanel.needs_you_unread_dot_bright') },
          ]}
          onChange={choice => { if (choice !== storedDot) dotMut.mutate({ choice: choice as DotChoice, from: storedDot }) }}
          disabled={!ready || dotMut.isPending}
          configKey="dashboard.show_unread_dot"
        />
        <SettingsToggle
          label={i18nT('pages.settings.notificationsPanel.needs_you_labelled_label')}
          description={i18nT('pages.settings.notificationsPanel.needs_you_labelled_help')}
          {...switchProps('needs_you_count_labelled')}
        />
        <SettingsToggle
          label={i18nT('pages.settings.notificationsPanel.needs_you_note_label')}
          description={i18nT('pages.settings.notificationsPanel.needs_you_note_help')}
          {...switchProps('needs_you_note')}
        />
        <SettingsToggle
          label={i18nT('pages.settings.notificationsPanel.needs_you_banner_label')}
          description={i18nT('pages.settings.notificationsPanel.needs_you_banner_help')}
          {...switchProps('needs_you_banner')}
        />
        <SettingsToggle
          label={i18nT('pages.settings.notificationsPanel.needs_you_push_label')}
          description={i18nT('pages.settings.notificationsPanel.needs_you_push_help')}
          {...switchProps('needs_you_push')}
        />
        <SettingsToggle
          label={i18nT('pages.settings.notificationsPanel.needs_you_hide_words_label')}
          description={i18nT('pages.settings.notificationsPanel.needs_you_hide_words_help')}
          {...switchProps('needs_you_push_hide_words')}
        />
        <SettingsToggle
          label={i18nT('pages.settings.notificationsPanel.needs_you_turn_done_label')}
          description={i18nT('pages.settings.notificationsPanel.needs_you_turn_done_help')}
          checked={notifyTurnDone}
          onChange={saveChatCompleteNotify}
        />
        <ErrorNotice message={failed ? i18nT('pages.settings.notificationsPanel.needs_you_save_failed') : null} variant="inline" />
        <div className="flex items-start gap-1.5 pt-2 mt-1 border-t border-border text-[12px] text-muted" data-testid="needs-you-footer">
          <Lock size={12} className="shrink-0 mt-[3px]" aria-hidden="true" />
          <span>{i18nT('pages.settings.notificationsPanel.needs_you_footer')}</span>
        </div>
      </SettingsCard>
    </SettingsSection>
  )
}
