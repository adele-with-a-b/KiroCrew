/** A crew's tab on a dashboard address that cannot embed its pane (the phone,
 *  a tunnel or proxy origin): that crew's open chats instead of its dashboard.
 *  The rows are the Sessions list's own (`SessionRow`, read through
 *  `useInstanceSessions`, so the same `['instance-slots', id]` read the
 *  sidebar's crew group makes); a tap opens the chat in the crew window through
 *  the dashboard address (`crewAddressPath`), and "New chat" starts one on the
 *  crew (`createRemoteChatMutation`). Not gated on the "Chat on a crew"
 *  preview: the preview gates the sidebar's way in, and without this list the
 *  tab would be a dead end here. Spec: docs/system-specs/modules/instances.md,
 *  "Non-loopback dashboard origin". */
import { useCallback, useMemo, useRef, useState, type ComponentProps } from 'react'
import { useNavigate } from 'react-router-dom'
import { Plus } from 'lucide-react'
import type { InstanceView } from '../api/client'
import { crewBadge, useInstanceSessions } from '../hooks/useInstanceSessions'
import { useChatSetting } from '../hooks/useChatSetting'
import { useConnected } from '../hooks/useConnected'
import { useIsMobile } from '../hooks/useIsMobile'
import { useSessionPalette } from '../hooks/useSessionPalette'
import { i18nT } from '../i18n/t'
import { fmtList } from '../i18n/format'
import { crewAddressPath } from '../lib/crewDeepLink'
import { useAppDispatch } from '../store'
import { setActiveId } from '../store/instancesSlice'
import { isTouchDevice } from '../utils/isTouchDevice'
import { compareBySort } from '../pages/chat/sessionOrder'
import { useCrewWindow } from '../pages/chat/crew-window/crewWindowStore'
import { useSessionCreate } from '../pages/chat-sidebar/create'
import { CrewOfflineContext, crewBadgeLabel } from '../pages/chat-sidebar/CrewGroups'
import { peerRowView, type RowShell } from '../pages/chat-sidebar/rows'
import { SessionRow } from '../pages/chat-sidebar/SessionRow'
import type { Slot } from '../pages/chat-sidebar/types'
import ErrorNotice from './ErrorNotice'
import { useAskingNavigate, useMayLeaveForNavigation, useNavigationStakeNow } from './NavigationLeaveGuard'
import { Btn } from './ui'

type RowActions = ComponentProps<typeof SessionRow>['actions']

const ignore = () => {}

export default function RemoteCrewChatList({ instance, id, name }: {
  /** The crew's row in the `['instances']` list; undefined while that list loads. */
  instance: InstanceView | undefined
  id: string
  name: string
}) {
  const navigate = useNavigate()
  const askingNavigate = useAskingNavigate()
  const mayLeave = useMayLeaveForNavigation()
  const stakeNow = useNavigationStakeNow()
  const dispatch = useAppDispatch()
  const instances = useMemo(() => (instance ? [instance] : []), [instance])
  // The list draws no folders, so the crew's folder tree is not read.
  const sessions = useInstanceSessions(true, instances, !instance, { folders: false })
  const rows = useMemo(
    () => (sessions.rows as unknown as Slot[]).slice().sort((a, b) => compareBySort(a, b, 'date-desc')),
    [sessions.rows],
  )
  const connected = instance?.status?.state === 'connected'
  const badge = instance?.disabled ? 'disabled' : crewBadge(instance?.status?.state)

  // A tap, and a chat just made here, open through the dashboard address: it
  // brings the local chat page forward and opens the crew window over it. That
  // leaves the local page under this tab (hidden, still mounted), so the page
  // is asked first. A refusal brings Local forward, as the native link does:
  // the draft, and the prompt its page raised, are in the hidden local pane.
  const openChat = useCallback((crewId: string, key: string) => {
    if (!askingNavigate(crewAddressPath(crewId, key))) dispatch(setActiveId(null))
  }, [askingNavigate, dispatch])
  const [createError, setCreateError] = useState('')
  // New chat asks before it creates, so "keep my draft" creates nothing on the
  // crew. A yes with work at stake covers the open after the create
  // (`useNavigationStakeNow`), which then carries `leaveGranted`; with nothing
  // at stake nobody was asked, and the open asks the live guard, since a draft
  // can start while the create runs.
  const leaveAgreed = useRef(false)
  const openCreated = useCallback((crewId: string, key: string) => {
    if (leaveAgreed.current) navigate(crewAddressPath(crewId, key), { state: { leaveGranted: true } })
    else openChat(crewId, key)
  }, [navigate, openChat])
  const { createRemoteChatMutation } = useSessionCreate({
    setNewChatError: ignore, dispatch, mode: undefined, onOpenSlotInNewTab: undefined, onSelectSlot: undefined,
    setRemoteCrewError: setCreateError, setNewChatMenuOpen: ignore, onOpenPeerSession: openCreated,
  })
  const startNewChat = () => {
    if (createRemoteChatMutation.isPending) return
    // The stake is read before the ask, and kept only once the ask allows.
    const atStake = stakeNow()
    if (!mayLeave()) { dispatch(setActiveId(null)); return }
    leaveAgreed.current = atStake
    createRemoteChatMutation.mutate(id)
  }

  // A peer row offers no rename, close, pin, drag or menu (SessionRow withholds
  // them for `peerId`), so only its open is wired.
  const renameInputRef = useRef<HTMLTextAreaElement | null>(null)
  const slotRenameEnterRef = useRef(false)
  const actions: RowActions = useMemo(() => ({
    renameInputRef, slotRenameEnterRef, renameOfflineSlot: null, renameOfflineScope: null,
    onRenameStart: ignore, onRenameChange: ignore, onRenameCommit: ignore, onRenameCancel: ignore, onAutoTitle: ignore,
    onDuplicate: ignore, onCloseSession: ignore, onMenuCloseAutoFocus: ignore,
    onOpenPeerSession: openChat,
    onNativeDragStart: ignore, onNativeDragEnd: ignore, onPinnedKeyboardReorder: ignore, onManualKeyboardReorder: ignore,
    openElsewhere: ignore, toggleConductor: ignore,
  }), [openChat])

  const gatewayConnected = useConnected()
  const isMobile = useIsMobile()
  const compactSessionCards = useChatSetting('compactSessionCards')
  const { paletteColors, boost, boostFor, colorMode } = useSessionPalette()
  // No local default agent: a peer row names its own agent, as New chat on crew
  // leaves the agent to the peer.
  const shell: RowShell = useMemo(() => ({
    connected: gatewayConnected, mode: undefined, isMobile: isMobile || isTouchDevice(), compactSessionCards, colorMode,
    defaultAgent: '', installedAgents: [], memoryRows: [], tagById: {}, paletteColors, boost, boostFor,
    recentTintCount: 0, showUnreadDot: false, manualReorderOff: true,
    dragInFlight: false, activeDraggedKey: null, activeDraggedPinnedIndex: -1, activeDraggedDrawnIndex: -1,
    manualSort: false, guideOnRowControl: undefined,
  }), [gatewayConnected, isMobile, compactSessionCards, colorMode, paletteColors, boost, boostFor])
  const crewWindow = useCrewWindow()
  const scope = `crew:${id}`

  const readFailed = sessions.failed.length > 0 && rows.length === 0
  const status = !connected && badge
    ? crewBadgeLabel(badge)
    : sessions.loading && rows.length === 0
      ? i18nT('pages.chatSidebar.checking')
      : readFailed ? '' : i18nT('pages.chatSidebar.crew_group_chats', { count: rows.length })

  return (
    <div className="flex-1 min-h-0 overflow-y-auto" data-testid="remote-crew-chat-list">
      {/* The heading and the notice line up with the rows' text (`ROW_BOX_CLS`'s
          inset); the New chat box spans the column, as the rows' hover box does. */}
      <div className="mx-auto w-full max-w-[640px] px-2 py-4 flex flex-col gap-3">
        <div className="px-3.5">
          <h2 className="text-[15px] font-semibold text-text-strong">
            {i18nT('components.instancesViewport.crew_chats_title', { name })}
          </h2>
          <div className="text-[13px] text-muted" data-testid="remote-crew-chat-status">{status}</div>
        </div>
        <Btn
          className="w-full justify-start gap-3 px-3 py-3 rounded-xl text-[14px]"
          disabled={!connected}
          busy={createRemoteChatMutation.isPending}
          onClick={startNewChat}
          data-testid="remote-crew-new-chat"
        >
          <span aria-hidden className="inline-flex items-center justify-center w-6 h-6 rounded-md bg-accent text-accent-fg">
            <Plus size={14} />
          </span>
          {i18nT('pages.chatSidebar.new_chat')}
        </Btn>
        {createError && (
          <ErrorNotice message={createError} askAgent onDismiss={() => setCreateError('')} testId="remote-crew-new-chat-error" />
        )}
        {sessions.failed.length > 0 && (
          <ErrorNotice
            title={i18nT('pages.chatSidebar.sessions_from_instance_unavailable', { names: fmtList(sessions.failed, { style: 'narrow' }) })}
            message={sessions.failure}
            askAgent
          />
        )}
        {rows.length > 0 && (
          <CrewOfflineContext.Provider value={!connected}>
            <div className="flex flex-col">
              {rows.map((slot, i) => {
                const view = peerRowView(slot, {
                  scope, navScope: scope, holdContainer: scope, dividerNext: null, orderStamp: i,
                  rowAnimEnabled: false, rowMotionHeld: false,
                }, crewWindow, shell)
                return <SessionRow key={view.identity} view={view} actions={actions} />
              })}
            </div>
          </CrewOfflineContext.Provider>
        )}
        <p className="mx-3.5 border-t border-border pt-4 text-[13px] text-muted">
          {i18nT('components.instancesViewport.crew_chats_only_here', { name })}
        </p>
      </div>
    </div>
  )
}
