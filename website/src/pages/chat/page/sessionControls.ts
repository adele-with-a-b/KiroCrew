import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { useQuery, type QueryClient } from '@tanstack/react-query'

import { api } from '../../../api/client'
import { useAnchoredTriggerRect } from '../../../hooks/useAnchoredTriggerRect'
import { useFolderSortMode } from '../../../hooks/useFolderSortMode'
import { dashboardSessionKey, pickAppReplyChips, SESSION_CONTROL_STATUS_KEY, sessionControlChip, useSessionControls, useSessionControlStatuses, type ResolvedSessionControl } from '../../../hooks/useSessionControls'
import { memberThreadTitle } from '../../../lib/memberThreadTitle'
import type { SessionControlContext } from '../../../components/SessionControlHost'
import { useAppSessionKeys } from '../../../hooks/useAppSessionKeys'
import { isTerminalTarget, shortcutPlatform, SHORTCUTS_ENABLED_KEY } from '../../../hooks/useKeyboardShortcuts'
import { ariaKeys, matchAppKeyEvent, shownKeys, type ResolvedAppKey } from '../../../lib/appSessionKeys'
import { safeGetItem } from '../../../utils/safeStorage'
import { hasBlockingOverlay } from '../../../utils/blockingOverlay'
import type { ChatFolder, ChatSlot } from '../../../types'
import { onLinkPreviewNav } from '../../../linkPreview/linkPreviewNav'
import { clearSessionControlRequest, noteSessionControlAct, putSessionControlRequest, type ScopeComposerInsert, type SessionControlOpenVia } from '../../../app-sdk/sessionControlRequest'
import type { AppTextInsert } from '../../../components/chat-input/composerActions'
import { isTrustedEvent } from '../../../components/trustedClick'

/** One shared empty list, so an absent folder cache keeps a stable identity. */
const NO_CHAT_FOLDERS: ChatFolder[] = []

interface ComposerSessionControlsOptions {
  activeSlot: string | null
  currentSlot: ChatSlot | undefined
  queryClient: QueryClient
  /** The host page's own gate on its document-wide keys, off while its chat is
   *  covered or another chat on it holds focus: the app keys then open nothing.
   *  The chat page passes none (always on). */
  keysOff?: boolean
}

/**
 * App-contributed session controls for the composer bar: which exist, which one
 * is open (bound to the chat it was opened in), their status chips, and the
 * folder context each is handed -- the folder list and sort order the
 * folder-suggestion card also reads.
 */
export function useComposerSessionControls({ activeSlot, currentSlot, queryClient, keysOff = false }: ComposerSessionControlsOptions) {
  // App-contributed session controls (contributes.sessionControls). Discovered once;
  // openSessionControl holds the composite `${app}:${id}` key of the open one
  // plus the slot it was opened in, so at most one control popover is mounted
  // at a time, and only against the chat it was opened for.
  const { controls: sessionControls, error: sessionControlsError } = useSessionControls()
  const [openSessionControl, setOpenSessionControl] =
    useState<{ key: string; slot: string } | null>(null)
  const { rect: sessionControlRect, anchorTo: anchorSessionControl } = useAnchoredTriggerRect(
    !!openSessionControl && openSessionControl.slot === activeSlot,
  )
  // Re-poll a control's status when its popover closes: that is when the user
  // has most likely just changed the thing the chip reports. A finished turn
  // re-polls too, from the socket layer (refreshSessionControlStatusesAfterTurn).
  // React Query owns the cache, so this is an invalidation rather than a token
  // the hook watches.
  const refreshSessionControlStatuses = useCallback(() => {
    queryClient.invalidateQueries({ queryKey: [SESSION_CONTROL_STATUS_KEY] })
  }, [queryClient])
  // Drop the open-control state when the chat changes. Correctness does not
  // depend on this effect: the host render is gated on the captured opening
  // slot matching activeSlot, so the committed render after a chat switch
  // mounts nothing against the new session. This only resets the state so the
  // control does not reappear if the user switches back to the original chat.
  // An open captured for the chat now on screen (an app's open request that
  // landed with the switch) is kept.
  useEffect(() => {
    setOpenSessionControl(o => (o && o.slot !== activeSlot ? null : o))
  }, [activeSlot])
  // The request an app opened the popover with lives while it is open: closing
  // it, or opening another control, drops it, so the chip opened by hand next
  // reads null (`useSessionControlRequest`).
  useEffect(() => {
    const open = openSessionControl
    return () => { if (open) clearSessionControlRequest(dashboardSessionKey(open.slot), open.key) }
  }, [openSessionControl])
  // An app opening its OWN control (`card.openSessionControl`, a status go's
  // `sessionControl`): only in the chat on screen, only a control this chat's
  // composer draws (else `not_declared`), anchored on its chip (else
  // `not_on_screen`). Opening the one already open keeps it open and hands it
  // the new payload.
  // The app keys (a control's `keys`), resolved against Crew's own keys.
  const appKeys = useAppSessionKeys(sessionControls)
  // Which key opened the box now open, so the same key again closes it (a
  // `keepOpen` key never does). Any other open of that box (a click, a card, a
  // status go) clears it.
  const keyOpen = useRef<{ control: string; keyId: string } | null>(null)
  useEffect(() => {
    if (!openSessionControl || openSessionControl.key !== keyOpen.current?.control) keyOpen.current = null
  }, [openSessionControl])
  const latestOpen = useRef({ activeSlot, sessionControls, anchorSessionControl, appKeys, openSessionControl, refreshSessionControlStatuses, keysOff })
  latestOpen.current = { activeSlot, sessionControls, anchorSessionControl, appKeys, openSessionControl, refreshSessionControlStatuses, keysOff }
  // Open control `sc` on its chip in chat `slot`, handing it `payload`.
  const openOnChip = useCallback((sc: ResolvedSessionControl, slot: string, chip: HTMLElement, payload: unknown, via: SessionControlOpenVia) => {
    putSessionControlRequest(dashboardSessionKey(slot), sc.key, payload, via)
    latestOpen.current.anchorSessionControl(chip.getBoundingClientRect(), chip)
    setOpenSessionControl(o => (o?.key === sc.key && o.slot === slot ? o : { key: sc.key, slot }))
  }, [])
  useEffect(() => onLinkPreviewNav(req => {
    if (req.kind !== 'open' || req.target.kind !== 'sessionControl') return false
    const { activeSlot: slot, sessionControls: list } = latestOpen.current
    if (!slot || req.slot !== slot) return false
    const id = req.target.id
    const sc = list.find(c => c.appName === req.appName && c.id === id)
    if (!sc) return 'not_declared'
    const chip = sessionControlChip(sc.key)
    if (!chip) return 'not_on_screen'
    keyOpen.current = null
    openOnChip(sc, slot, chip, req.payload, req.via)
    return true
  }), [openOnChip])
  // An app key: in the chat on screen, on a chip it draws. Capture phase on the
  // document, so it runs before the popover stops a key typed inside it and
  // before the message box's own handlers (so it is heard while the person
  // types there), and after Settings' recorders (capture on the window), which
  // stop the key they record. A terminal keeps its keys, an open modal dialog
  // keeps the keyboard, and "Enable shortcuts" off turns these off.
  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      // Only the person's own key: a key event a script dispatches (an app
      // module can dispatch its own chord) opens nothing, hands nothing over and
      // starts no insert window.
      if (e.defaultPrevented || e.isComposing || !isTrustedEvent(e) || latestOpen.current.keysOff) return
      const { activeSlot: slot, appKeys: keys, openSessionControl: open, refreshSessionControlStatuses: refresh } = latestOpen.current
      const hit = keys.length > 0 ? matchAppKeyEvent(e, keys, shortcutPlatform()) : null
      if (!hit || !slot || isTerminalTarget(e.target) || safeGetItem(SHORTCUTS_ENABLED_KEY) === '0') return
      const chip = sessionControlChip(hit.control.key)
      if (!chip || chip.getClientRects().length === 0 || hasBlockingOverlay()) return
      e.preventDefault()
      e.stopPropagation()
      // A held key's repeats are claimed too (⌥⇧Q would type Œ into the draft)
      // but do nothing: one press, one open or close.
      if (e.repeat) return
      // A `keepOpen` key falls through: the open box is handed its arg again, as
      // a new request (`seq` rises), and stays mounted.
      if (!hit.key.keepOpen && open?.key === hit.control.key && open.slot === slot && keyOpen.current?.keyId === hit.key.id) {
        // A docked box closed by its key from inside hands focus back to its
        // chip, as its close button does; focus in a popover is left as before.
        const inDock = !!(document.activeElement as Element | null)?.closest?.('[data-session-control-dock]')
        keyOpen.current = null
        setOpenSessionControl(null)
        refresh()
        if (inDock) chip.focus()
        return
      }
      keyOpen.current = { control: hit.control.key, keyId: hit.key.id }
      noteSessionControlAct(dashboardSessionKey(slot), hit.control.key)
      openOnChip(hit.control, slot, chip, hit.key.arg, 'key')
    }
    document.addEventListener('keydown', onKeyDown, true)
    return () => document.removeEventListener('keydown', onKeyDown, true)
  }, [openOnChip])
  // Folder names for the session-control context. Shares the sidebar's own
  // ['chat-folders'] cache, so this costs no extra request.
  const { data: chatFoldersRaw, error: chatFoldersError } = useQuery<ChatFolder[]>({
    queryKey: ['chat-folders'],
    // Guard the call, not just its rejection: a partially-mocked `api` (tests,
    // or any future trimmed surface) would throw synchronously here and take
    // the whole chat page down. A folder name is a label — never worth that.
    queryFn: () =>
      typeof api?.chatFolders === 'function' ? api.chatFolders() : Promise.resolve([]),
  })
  // Normalize the shape, not just the absence: a generic fetch mock (or a
  // future payload change) can resolve to a non-array, and `= []` only covers
  // undefined — which crashed the whole chat page on `.find`.
  const chatFolders: ChatFolder[] = Array.isArray(chatFoldersRaw) ? chatFoldersRaw : NO_CHAT_FOLDERS
  // Folder data is usable whenever the cache holds it: a failed background
  // refetch sets `error` but keeps the last good `data`, and the mobile
  // new-chat button must keep resolving against that data.
  const chatFoldersLoaded = chatFoldersRaw !== undefined
  // One create at a time from the mobile new-chat button: the ref blocks a
  // second tap synchronously, the state disables the button until it settles.
  const mobileNewSessionInFlightRef = useRef(false)
  const [mobileNewSessionBusy, setMobileNewSessionBusy] = useState(false)
  // The sidebar's folder sort mode, for the folder-suggestion card's option list:
  // the card draws the same tree the sidebar draws and must list it in the same
  // order. Read here (shared kirocrewConfig query) so the card stays pure. The
  // read's failure travels too, for the one case the sidebar's banner cannot
  // cover: this screen with no sidebar on it (see `sidebarOnScreen` below).
  const { mode: folderSortMode, error: folderSortError } = useFolderSortMode()
  const activeFolderName =
    chatFolders.find(f => f.id === currentSlot?.folder_id)?.name || ''
  // The session IDENTITY, not the display slot. `activeSlot` is the slot id
  // (`chat-2`); the key the rest of the system stores session-scoped state under
  // is `dashboard:<slot>` — the same derivation MobileConnectModal, ChatInput's
  // skill slot and workflows/runModel use. Handing an app the bare slot would
  // key its per-session state on a string nothing else uses, which is precisely
  // the mis-binding this feature exists to remove.
  const sessionControlKey = dashboardSessionKey(activeSlot)
  const { statuses: sessionControlStatuses, replyChips, replyChipsAt, error: sessionControlStatusError } =
    useSessionControlStatuses(
      sessionControls,
      sessionControlKey,
      currentSlot?.folder_id || '',
      activeFolderName,
    )
  // The one app list of reply-chip strings for this chat (see `pickAppReplyChips`).
  const appReplyChips = useMemo(
    () => pickAppReplyChips(sessionControls, replyChips, replyChipsAt),
    [sessionControls, replyChips, replyChipsAt],
  )
  return {
    sessionControls, sessionControlsError, appKeys, appReplyChips,
    openSessionControl, setOpenSessionControl, sessionControlRect, anchorSessionControl,
    refreshSessionControlStatuses,
    chatFolders, chatFoldersError, chatFoldersLoaded, folderSortMode, folderSortError, activeFolderName,
    mobileNewSessionInFlightRef, mobileNewSessionBusy, setMobileNewSessionBusy,
    sessionControlKey, sessionControlStatuses, sessionControlStatusError,
  }
}

/**
 * The `session` prop a mounted control is handed. `member` names the Bot when
 * the chat is that Bot's own thread -- its display name, read the same way the
 * thread's sidebar row reads it -- so a control can say who the user is talking
 * to rather than guess from the slot slug. Absent in every other chat.
 */
export function sessionControlContext({ sessionKey, currentSlot, folderName, agents }: {
  sessionKey: string
  currentSlot: ChatSlot | undefined
  folderName: string
  agents: readonly { name: string; display_name?: string; selection_kind?: string }[]
}): SessionControlContext {
  const memberName = currentSlot ? memberThreadTitle(currentSlot, agents) : null
  return {
    sessionKey,
    folderId: currentSlot?.folder_id || '',
    folderName,
    cwd: currentSlot?.project || '',
    ...(memberName ? { member: { name: memberName } } : {}),
  }
}

/**
 * The open app session control, only while the chat it was opened in is `slot`,
 * the chat this composer serves; null otherwise. Only the open one is mounted,
 * so an app's control costs nothing while closed. The gate on the opening slot
 * is the correctness guard of a chat switch: the committed render where the chat
 * has already moved would otherwise mount a fresh control (the host keys on
 * session) bound to the NEW chat, and a control that writes per-session state on
 * mount would write to the wrong chat. The clearing effect in
 * `useComposerSessionControls` runs too late to prevent that render. The chat
 * page's composer and a Bot's thread on the Members page both read it.
 */
export function openControlIn(
  open: { key: string; slot: string } | null,
  slot: string | null,
  controls: readonly ResolvedSessionControl[],
): ResolvedSessionControl | null {
  return open && open.slot === slot ? controls.find(c => c.key === open.key) ?? null : null
}

/**
 * A press on a control's chip in chat `slot`: the open one closes and its status
 * is polled again; any other opens, bound to `slot` (the host render is gated on
 * it still being the chat on screen, so a chat switch can never mount the control
 * against the next session). The person's own press starts the box's insert
 * window; a script's click on the chip opens it and starts none. Two independent
 * setState calls, not one updater with a side effect: React may run an updater
 * twice (StrictMode does in dev), which would fire a redundant status poll.
 */
export function pressSessionControlChip({ key, rect, trigger, byPerson, slot, open, setOpen, anchor, refresh }: {
  key: string
  rect: DOMRect
  trigger?: HTMLElement
  byPerson?: boolean
  slot: string
  open: { key: string; slot: string } | null
  setOpen: (next: { key: string; slot: string } | null) => void
  anchor: (rect: DOMRect, trigger?: HTMLElement | null) => void
  refresh: () => void
}): void {
  anchor(rect, trigger)
  if (open?.key === key) {
    setOpen(null)
    refresh()
  } else {
    setOpen({ key, slot })
    if (byPerson) noteSessionControlAct(dashboardSessionKey(slot), key)
  }
}

/**
 * The message box an open box may write into. The composer fills `appInsertRef`
 * with its insert at the caret; the box reaches the message box of the chat it
 * was opened in (`openSlot`) through `insertIntoComposer`, and only that one: the
 * composer answers `stale` once it holds another chat.
 */
export function useOpenControlInsert(openSlot: string | null) {
  const appInsertRef = useRef<AppTextInsert | null>(null)
  const insertIntoComposer = useCallback<ScopeComposerInsert>(
    text => (appInsertRef.current ? appInsertRef.current(openSlot, text) : 'stale'),
    [openSlot],
  )
  return { appInsertRef, insertIntoComposer }
}

/** The composer bar's chip model for each control. */
export function useSessionControlChips({ sessionControls, openSessionControl, activeSlot, sessionControlStatuses, appKeys }: {
  sessionControls: ReturnType<typeof useSessionControls>['controls']
  openSessionControl: { key: string; slot: string } | null
  activeSlot: string | null
  sessionControlStatuses: ReturnType<typeof useSessionControlStatuses>['statuses']
  appKeys: readonly ResolvedAppKey[]
}) {
  return useMemo(() => sessionControls.map(sc => {
    // The hover names the control's first live key.
    const chord = appKeys.find(k => k.control.key === sc.key && k.chord)?.chord
    const platform = shortcutPlatform()
    return {
      key: sc.key,
      label: sc.label,
      icon: sc.icon,
      active: openSessionControl?.key === sc.key && openSessionControl.slot === activeSlot,
      state: sessionControlStatuses[sc.key]?.state,
      statusTooltip: sessionControlStatuses[sc.key]?.tooltip,
      detail: sessionControlStatuses[sc.key]?.detail,
      shortcut: chord ? { shown: shownKeys(chord, platform), aria: ariaKeys(chord, platform) } : undefined,
    }
  }), [sessionControls, openSessionControl, activeSlot, sessionControlStatuses, appKeys])
}
