/**
 * An installed app's session controls for one `ChatPane`, the pane of a Bot's
 * thread on the Members page: the chips under its composer (with their status
 * and the app's reply chips), the open box (`SessionControlHost`, from a chip,
 * a card's open request or an app key), and the chat's answers page, so a
 * card's answering mode can send into it.
 *
 * Every rule is the chat page's own: `useComposerSessionControls`,
 * `useSessionControlChips`, `openControlIn`, `pressSessionControlChip`,
 * `useOpenControlInsert`, `useAppChipSent` and `useAnswersPage` are called
 * here exactly as `ChatPage` / `ComposerDockView` call them, never copied.
 *
 * Opt-in: the page that owns the pane calls `usePaneSessionControls` and hands
 * the result to the pane's `appControls`. A pane without it (the split view and
 * session grid, `SessionGridView`; the Members side panel's session pane,
 * `BotSessionsPanelTab`) draws no chip,
 * mounts no box and registers no answers page, so the split view keeps its "no
 * answers page" rule. Only one answers page is live at a time: the chat page and
 * the Members page are separate routes, and the registry holds one.
 *
 * @module components/paneSessionControls
 */
import { useCallback, useEffect, useRef, useState } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { useAppSelector } from '../store'
import { slotRowByKey } from '../store/slotIndex'
import { selectSlotTurnRunning } from '../store/chatSlice'
import { refreshSessionControlStatusesAfterTurn } from '../hooks/useWebSocket'
import SessionControlHost, { SessionControlDockSlot } from './SessionControlHost'
import type { ChatInputProps } from './chat-input/props'
import {
  openControlIn, pressSessionControlChip, sessionControlContext, useComposerSessionControls,
  useOpenControlInsert, useSessionControlChips,
} from '../pages/chat/page/sessionControls'
import { isAppChipSend, useAppChipSent } from '../pages/chat/page/followUpChips'
import { useAnswersPage, type AnswersPageInputs } from '../pages/chat/page/useAnswersPage'
import { SessionControlsUnavailable } from '../pages/chat/page/sessionControlsUnavailable'

// The pane's follow-up bar reads the app's reply chips the chat page's way.
// Handed on from here so this module stays the pane's one route into the chat
// page's owners (`ChatPage.pageOwners.test.ts`).
export { deriveChips } from '../pages/chat/page/followUpChips'

const SETTLE_NOTHING = (_sent: boolean) => {}

/**
 * The session controls of chat `slot`, built by the page that owns its pane.
 * The app's reply chips go to the pane's follow-up bar (`deriveChips`), and a
 * send of one of them turns that list off until the app answers again
 * (`noteSend`, the pane's send hook). `keysOff`: the host page's own gate on
 * its document-wide keys (see `useComposerSessionControls`).
 */
export function usePaneSessionControls(slot: string, { keysOff = false }: { keysOff?: boolean } = {}) {
  const queryClient = useQueryClient()
  const activeSlot = slot || null
  const currentSlot = useAppSelector(s => slotRowByKey(s.dashboard.slots, activeSlot))
  const state = useComposerSessionControls({ activeSlot, currentSlot, queryClient, keysOff })
  const chips = useSessionControlChips({
    sessionControls: state.sessionControls, openSessionControl: state.openSessionControl,
    activeSlot, sessionControlStatuses: state.sessionControlStatuses, appKeys: state.appKeys,
  })
  const app = state.appReplyChips ?? null
  const { suppressed, markSent } = useAppChipSent(app, activeSlot)
  // A finished turn re-asks the chat's statuses, as the chat page's active chat
  // is re-asked at its turn's end (`turnCompletion`, which re-asks only the
  // chat page's active slot): the end of this thread's own turn is what asks
  // here, focused window or not, through the same function.
  const turnRunning = useAppSelector(s => !!activeSlot && selectSlotTurnRunning(s, activeSlot))
  const ranIn = useRef<string | null>(null)
  useEffect(() => {
    if (turnRunning) { ranIn.current = activeSlot; return }
    if (activeSlot && ranIn.current === activeSlot) refreshSessionControlStatusesAfterTurn(queryClient, activeSlot, true)
    ranIn.current = null
  }, [turnRunning, activeSlot, queryClient])
  const noteSend = useCallback((text: string | undefined, box: string) => {
    if (!app || suppressed || !isAppChipSend(app, text, text ? '' : box)) return SETTLE_NOTHING
    const unmark = markSent(activeSlot, app.key)
    return (sent: boolean) => { if (!sent) unmark() }
  }, [app, suppressed, markSent, activeSlot])
  return { ...state, slot, currentSlot, chips, appChipsSuppressed: suppressed, noteSend, keysOff }
}

export type PaneSessionControls = ReturnType<typeof usePaneSessionControls>

/** How a pane's send ended: the answers page's two undelivered kinds, or sent
 *  (`useChatPaneSend`'s outcome, which the pane hands in; not imported, so this
 *  module is no ChatPane owner and its host may import it directly). */
type Undelivered = Parameters<NonNullable<Parameters<AnswersPageInputs['send']>[5]>>[0]
type PaneDoSend = (optionText?: string, steerNow?: boolean | 'auto', onOutcome?: (outcome: 'sent' | Undelivered, reason?: string) => void, ownFiles?: readonly string[], queueOnly?: boolean, rowMeta?: Record<string, unknown>) => void

/**
 * The pane's side: the composer props that draw the chips, the chat page's
 * "controls unavailable" notice, the dock slot a docked box is drawn into, the
 * open box, and the answers page. All empty for a
 * pane without `controls`, or one whose `controls` serve another chat.
 */
export function usePaneAppControlsView({ controls, slotKey, agents, chatTitle, messages, canSend, steerFlag, doSend }: {
  controls: PaneSessionControls | undefined
  slotKey: string
  agents: readonly { name: string; display_name?: string; selection_kind?: string }[]
  chatTitle: string
  messages: AnswersPageInputs['messages']
  canSend: () => boolean
  steerFlag: () => boolean | 'auto' | undefined
  doSend: PaneDoSend
}) {
  const on = !!controls && !!slotKey && controls.slot === slotKey
  const [dockSlot, setDockSlot] = useState<HTMLDivElement | null>(null)
  const open = on ? openControlIn(controls.openSessionControl, slotKey, controls.sessionControls) : null
  const { appInsertRef, insertIntoComposer } = useOpenControlInsert(open ? controls?.openSessionControl?.slot ?? null : null)
  // The answering mode's one send: an isolated option send, through this pane's
  // own `doSend`, its row carrying the mode's `answers` fold (`rowMeta`).
  useAnswersPage({
    slot: on ? slotKey : null,
    chatTitle,
    messages,
    canSend: slot => slot === slotKey && canSend(),
    steerFlag: () => steerFlag(),
    send: (text, _target, steer, _isolated, _now, onUndelivered, _confirmed, _files, rowMeta) => new Promise<boolean>(resolve => {
      doSend(text, steer, (outcome, reason) => {
        if (outcome !== 'sent') onUndelivered?.(outcome, reason)
        resolve(outcome === 'sent')
      }, [], false, rowMeta)
    }),
  })
  if (!on || !controls) return { composer: {}, notice: null, dock: null, host: null }
  const composer: Pick<ChatInputProps, 'sessionControls' | 'onSessionControlClick' | 'appInsertRef'> = {
    sessionControls: controls.chips,
    onSessionControlClick: (key, rect, trigger, byPerson) => pressSessionControlChip({
      key, rect, trigger, byPerson, slot: slotKey, open: controls.openSessionControl,
      setOpen: controls.setOpenSessionControl, anchor: controls.anchorSessionControl, refresh: controls.refreshSessionControlStatuses,
    }),
    appInsertRef,
  }
  // Where a docked box is drawn, as on the chat page: below Crew's bars, above
  // the queue. Empty, and no height, while no docked box is open.
  const dock = <SessionControlDockSlot ref={setDockSlot} />
  const host = open && (
    <SessionControlHost
      // Keyed on the control, as on the chat page (`ComposerDockView`): the
      // host's error boundary resets only on a remount.
      key={open.key}
      control={open}
      anchorRect={controls.sessionControlRect}
      dockSlot={dockSlot}
      insertIntoComposer={insertIntoComposer}
      onClose={() => {
        controls.setOpenSessionControl(null)
        controls.refreshSessionControlStatuses()
      }}
      session={sessionControlContext({
        sessionKey: controls.sessionControlKey,
        currentSlot: controls.currentSlot,
        folderName: controls.activeFolderName,
        agents,
      })}
    />
  )
  // A failed app list or status probe says so, as on the chat page, in the
  // column the status stack's other bars keep.
  const notice = <SessionControlsUnavailable controls={controls} controlCount={controls.sessionControls.length} inColumn />
  return { composer, notice, dock, host }
}
