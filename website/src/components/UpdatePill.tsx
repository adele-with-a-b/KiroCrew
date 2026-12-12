import { useQuery } from '@tanstack/react-query'
import { useNavigate } from 'react-router-dom'
import { Download, RefreshCw } from 'lucide-react'

import { useAppDispatch, useAppSelector, type RootState } from '../store'
import { setActiveId } from '../store/instancesSlice'
import { i18nT } from '../i18n/t'
import { settingsPath } from './settingsPath'
import type { UpdateState } from '../hooks/useUpdateSubscription'
import { DropdownMenuItem } from './ui/dropdown-menu'
import { useGuardedLeave } from './NavigationLeaveGuard'
import HoverTip from './HoverTip'

/**
 * Update entry: a passive home for update state, in two forms. The one that
 * is mounted is `variant="menu-item"`, the first row of the phone chat page's
 * overflow menu (pages/chat/page/MobileTopBar.tsx). The top bar mounts neither
 * form; the `pill` form is mounted only by a dev capture harness
 * (website/capture/update-found-popup.tsx).
 *
 * Absent while there is nothing to say — it renders only when an update
 * exists (the same combined desktop-or-gateway fact the nav dot uses), so its
 * mere presence is the signal. It then carries the lifecycle so the modal
 * does not have to stay open for it: "Update available" while one is
 * available, live percent while the desktop build downloads, "Update ready"
 * once it is staged, "Installing update…" while the gateway builds one and
 * "Update when I restart" once one is armed.
 *
 * Clicking always deep-links to Settings → About — the one surface with every
 * update action — rather than performing anything itself: a control that
 * installs software on a single click is a misclick hazard.
 *
 * Deliberately NOT muted by a snooze or skip: those silence the proactive
 * interruption, and a user who skipped a version still deserves a quiet,
 * visible way back in.
 */
/**
 * Is the gateway installing an update right now? An install pushes update
 * progress; its last frame is `done`, `failed` or `error`, and `restarting`
 * belongs to a restart, not an install. Shared with the About card, which drops
 * its "available" line for the installing step, so the two cannot disagree.
 */
export function selectUpdateInstalling(s: RootState): boolean {
  const step = s.dashboard.updateProgress?.step
  return !!step && !['done', 'failed', 'error', 'restarting'].includes(step)
}

/**
 * `variant="menu-item"`: the update lifecycle (available → downloading N%
 * → ready) as a row inside a DropdownMenu, the first item of the phone chat
 * page's overflow menu. Same label source, same destination (Settings ›
 * About) as the pill form, so the two forms cannot drift.
 */
/**
 * `showLabel` (pill form): keep the text at every width, so a bare download
 * glyph is never all there is to say it is an update. No caller sets it.
 */
export default function UpdatePill({ variant = 'pill', showLabel = false }: { variant?: 'pill' | 'menu-item'; showLabel?: boolean } = {}) {
  const navigate = useNavigate()
  // Settings › About unmounts the page on screen, so ask it first: a tap on
  // the entry must not drop an unsaved draft (a New crewmate card, a Schedules
  // form) without the same confirm every other leave gets.
  const guardedLeave = useGuardedLeave()
  const target = settingsPath({ tab: 'about' })
  // Settings is the local Crew's page, which a relay Crew tab in front covers:
  // bring the local Crew forward first, as a rail row does (shell/nav/navRow.tsx),
  // so the click is not a navigation nobody sees. The menu row cannot be chosen
  // while a relay tab is in front: its menu belongs to the local page, which is
  // off screen then (App.tsx's OffScreenOverlayScope), and closes.
  const dispatch = useAppDispatch()
  const relayCovered = useAppSelector(s => s.instances?.relayActive != null)
  const openAbout = () => guardedLeave(() => {
    if (relayCovered) dispatch(setActiveId(null))
    navigate(target)
  }, target)
  // `update_restart_ready`: an update is installed, or the served bundle is gone,
  // and only a restart a person chooses is left (the gateway never restarts
  // itself). It lights the pill even when no newer build is on offer.
  const restartReady = useAppSelector(s => s.dashboard.status?.update_restart_ready === true)
  // The person armed an update: it applies at the next start, never while the
  // gateway runs (`update_armed_version`).
  const armed = useAppSelector(s => !!s.dashboard.status?.update_armed_version)
  const installing = useAppSelector(selectUpdateInstalling)
  const updateAvailable = useAppSelector(
    s => s.dashboard.status?.update_available === true || s.dashboard.desktopUpdateAvailable
  ) || restartReady || armed
  const { data: desktop } = useQuery<UpdateState | null>({
    queryKey: ['update-state'],
    queryFn: () => null,
    enabled: false, // populated by useUpdateSubscription (shell/appShell.tsx)
    staleTime: Infinity,
  })

  if (!updateAvailable) return null

  // Status labels, not action labels: the pill only NAVIGATES (to Settings ›
  // About), so a label like "Restart to update" would promise an action the
  // click does not perform — a platform-convention trap Chrome/VS Code users
  // fall into once per release.
  let label = i18nT('components.updatePill.update_available')
  let Icon = Download
  if (desktop?.state === 'downloading') {
    const pct = typeof desktop.percent === 'number' ? Math.round(desktop.percent) : null
    label = pct === null
      ? i18nT('components.updatePill.downloading')
      : i18nT('components.updatePill.downloading_percent', { percent: pct })
  } else if (desktop?.state === 'downloaded' || restartReady) {
    label = i18nT('components.updatePill.update_ready')
    Icon = RefreshCw
  } else if (installing) {
    // The gateway is building the update beside the running one (a one-click or
    // approved install): one status line, until it is installed or fails.
    label = i18nT('components.updatePill.installing')
    Icon = RefreshCw
  } else if (armed) {
    label = i18nT('components.updatePill.update_when_i_restart')
    Icon = RefreshCw
  }

  if (variant === 'menu-item') {
    // A menu row reads as an ACTION, and "Update available" alone promised a
    // download or a restart mid-conversation to first-time readers. The row
    // only navigates, so it names that outcome after the status, in the
    // pill's own hover/aria wording -- one key, two forms.
    return (
      <DropdownMenuItem
        data-testid="update-menu-item"
        className="[@media(hover:none)]:min-h-10"
        onSelect={openAbout}
      >
        {/* Accent on the row's own content, not on the DropdownMenuItem
            primitive (restyle ratchet): the primitive keeps its palette. */}
        <span className="flex items-center gap-2 text-accent">
          <Icon size={14} className="shrink-0" />
          <span>{label}</span>
          <span aria-hidden="true" className="text-muted">—</span>
          <span className="text-muted">{i18nT('components.updatePill.open_update_settings')}</span>
        </span>
      </DropdownMenuItem>
    )
  }

  return (
    // An in-page hint, not a native `title`: in the desktop window's drag
    // band a `title` never paints.
    <HoverTip label={showLabel ? label : i18nT('components.updatePill.open_update_settings')}>
    <button
      type="button"
      data-testid="update-pill"
      // `showLabel` caps the pill at 88px (icon plus about one word) so a
      // long label or locale truncates instead of taking the room of the
      // controls beside it, even on a 320px bar.
      className={`flex items-center gap-1.5 h-7 px-2.5 rounded-xl shrink-0 cursor-pointer text-[12px] whitespace-nowrap border border-accent/30 bg-accent-subtle text-accent hover:opacity-90 transition-opacity${showLabel ? ' min-w-0 max-w-[88px]' : ''}`}
      onClick={openAbout}
      aria-label={i18nT('components.updatePill.open_update_settings')}
    >
      <Icon size={13} className="lucide-inline shrink-0" />
      {/* The text label yields at narrow widths (the icon + aria-label carry
          the meaning) so the pill cannot push a neighbour out of a 320px bar.
          The desktop actions group's last collapse rung hides
          `tb-drop-update-label` too (styles/shell-chrome.css). With
          `showLabel` it stays, truncated to the capped pill. */}
      <span className={showLabel ? 'min-w-0 truncate' : 'tb-drop-update-label hidden sm:inline'}>{label}</span>
    </button>
    </HoverTip>
  )
}
