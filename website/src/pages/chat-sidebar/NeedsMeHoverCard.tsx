/** The sidebar's needs-me hover card: hovering a session row that owes the
 *  person something opens a card beside it with a recap, every ask in full, and
 *  a quick reply. Approval asks carry Approve and Deny.
 *
 *  One layer for the whole list, mounted once by `ChatSidebar`: it listens on the
 *  sidebar root and finds the row under the pointer by its `data-slot-key`, so
 *  `SessionRow` carries nothing for it. Desktop only: the card opens for a mouse
 *  on a device that matches `(hover: hover) and (pointer: fine)`, never for touch.
 *
 *  Nothing here is a new decision path. Approve and Deny post the STRICT form of
 *  the session's own approve route (`POST /api/chat/slots/{slot}/approve` with
 *  `origin: 'native'`, `request_id` and `request_mid`), which settles exactly the
 *  row shown or answers 404/409, and the reply goes through `sendTurn`, the
 *  composer's own send. There is no approve-all and no standing grant. */
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, type MutableRefObject, type PointerEvent as ReactPointerEvent, type RefObject } from 'react'
import { AnimatePresence, motion } from 'framer-motion'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { useTranslation } from 'react-i18next'
import { useImeGuard } from '../../hooks/useImeGuard'
import { ArrowUp, Check, FileText, MessageCircleQuestionMark, Reply, ShieldCheck, X } from 'lucide-react'
import { store, useAppDispatch, useAppSelector } from '../../store'
import { capturePendingAskId, resolveApprovalRow, stageToMainComposer } from '../../store/chatSlice'
import { resolveAskAfterSend } from '../../lib/resolveAskAfterSend'
import { api, ApiError } from '../../api/client'
import { OverlayPortal, useCloseWhenCrewHidden } from '../../components/overlayRoot'
import ErrorNotice from '../../components/ErrorNotice'
import StatusNotice from '../../components/StatusNotice'
import { Btn } from '../../components/ui'
import MarkdownRenderer from '../../components/MarkdownRenderer'
import { mintSendId, sendTurn } from '../../chat-core/transport/sendTurn'
import { announceSentIn } from '../../hooks/useTranscriptAnnouncement'
import { adoptSendRaceRevision, baseRevisionFor, isSendRaceConflict, sendIdempotencyKey } from '../../api/sendRace'
import { baseRevisionForPress } from '../../hooks/sharedCrew/sendRevisionSeed'
import { ROW_META_CLS, ROW_STATUS_CLS } from '../../components/listShell'
import { alreadyResolvedDecision, decisionVerdict, mintResponseId } from '../../components/chat-input/sharedDecision'
import { toApiDecision } from '../../utils/approvalDecision'
import { sessionDisplayTitle } from '../../utils/sessionDisplayTitle'
import { isPeerRow, sessionRowIdentity } from './rowIdentity'
import type { ChatSlot } from '../../types'
import { crewApprovalDecidableHere } from '../../lib/crewMode'
import { offeredReplyOptions } from '../chat/command-center/model'
import { parseOptions } from '../../app-sdk/protocol'
import { approvalKey, collectAsks, lastAssistantText, pickRecap, slotNeedsMe, type CardQuestion, type NeedsMeAsk } from './needsMeCard'
import { countedLabels, NEEDS_LIST_OPEN_EVENT, questionLabels, rowEntries, useDrawnCount, type DrawnCount, type NeedsListOpenDetail } from './needsList'
import { CrewAskEntry, ENTRY_BOX_CLS, LabelledEntry, MoreInChat, OpenInChat } from './NeedsListEntries'
import { needsYouOf } from '../../lib/needsYou'
import { askReplyDraft, standingAsks } from '../../lib/askRecord'
import { crewBoardQueryKey, CREW_BOARD_GC_MS, CREW_BOARD_POLL_MS, type WorkBoardItem } from '../../api/crewBoard'
import { usePollRule } from '../../lib/pollRule'

/** The pointer must rest this long on a row before the card opens. */
export const OPEN_DELAY_MS = 350
/** Moving from one needs-me row to the next swaps the open card this fast. */
const SWAP_DELAY_MS = 60
/** Leaving the row (or the card) closes it after this grace, so the pointer can cross the gap. */
export const CLOSE_GRACE_MS = 180
const CARD_WIDTH = 360
const GAP = 8
export const FINE_POINTER_QUERY = '(hover: hover) and (pointer: fine)'

function finePointer(): boolean {
  return typeof window !== 'undefined' && typeof window.matchMedia === 'function' && window.matchMedia(FINE_POINTER_QUERY).matches
}

const NO_QUESTIONS: readonly CardQuestion[] = []

/** What the quick reply shows. A send in flight resolves to the one it ends in. */
type ReplyState = { kind: 'idle' | 'sending' | 'sent' | 'queued' | 'unconfirmed' } | { kind: 'error'; reason?: string }

// `refused`: a press the server refused as no longer pending (404). It is
// status with the refusal sentence, unlike `expired`, which is an ask that
// ended with no press.
type Outcome = 'pending' | 'approved' | 'denied' | 'expired' | 'refused' | 'elsewhere_approved' | 'elsewhere_denied' | 'error'

/** The open card: the row it is beside, where focus goes in, and, when the row's
 *  Needs-you number opened it (`pinned`), the number to give focus back to and the
 *  count it showed at the press. A pinned card stays until a press outside it or
 *  Escape, not until the pointer leaves. `focusCard`: opened from the keyboard on
 *  the number, focus goes to the card itself, never to a control that decides. */
type CardTarget = { key: string; row: HTMLElement; focusReply: boolean; focusCard?: boolean; pinned?: boolean; from?: HTMLElement; count?: DrawnCount }

/** `hover`: whether hovering a row and → open its card (the Quick Reply Card on
 *  Hover setting); the row's Needs-you number opens it either way.
 *  `onOpenChat`: open a chat at its oldest ask, as a click on its row does; with
 *  it each entry offers "Open in chat" and an ask record's answers fill that
 *  chat's message box. */
export default function NeedsMeHoverLayer({ rootRef, hover = true, onOpenChat }: { rootRef: RefObject<HTMLElement | null>; hover?: boolean; onOpenChat?: (key: string) => void }) {
  const [target, setTarget] = useState<CardTarget | null>(null)
  // Unsent replies, per row: the card unmounts when its last ask settles or the
  // pointer leaves, and a reply the person was typing must come back with it.
  const drafts = useRef(new Map<string, string>())
  // A send in flight per row; a reply mounted mid-send waits on it to settle.
  const inFlight = useRef(new Map<string, Promise<ReplyState>>())
  const openTimer = useRef<ReturnType<typeof setTimeout> | null>(null)
  const closeTimer = useRef<ReturnType<typeof setTimeout> | null>(null)
  const cardRef = useRef<HTMLDivElement | null>(null)
  // The last press inside the card's React tree, which takes in what it portals
  // elsewhere (a diagram's full-screen viewer): those are not inside `cardRef`.
  const pressInCard = useRef<Event | null>(null)
  const targetRef = useRef(target)
  targetRef.current = target
  const draftRef = useRef('')

  const clearTimers = () => {
    if (openTimer.current) clearTimeout(openTimer.current)
    if (closeTimer.current) clearTimeout(closeTimer.current)
    openTimer.current = closeTimer.current = null
  }
  const close = useCallback((refocus = false) => {
    clearTimers()
    const was = targetRef.current
    setTarget(null)
    if (refocus && was) (was.from?.isConnected ? was.from : was.row).focus()
  }, [])
  const scheduleClose = useCallback(() => {
    if (openTimer.current) { clearTimeout(openTimer.current); openTimer.current = null }
    if (closeTimer.current) clearTimeout(closeTimer.current)
    closeTimer.current = setTimeout(() => {
      if (targetRef.current?.pinned) return
      // A half-typed reply keeps the card while focus is inside it.
      if (draftRef.current.trim() && cardRef.current?.contains(document.activeElement)) return
      close()
    }, CLOSE_GRACE_MS)
  }, [close])

  useEffect(() => {
    const root = rootRef.current
    if (!root) return
    const rowAt = (el: EventTarget | null): { key: string; row: HTMLElement } | null => {
      // The ORIGIN-QUALIFIED identity, never the raw slot key: a peer crew's row can
      // carry a key a local slot also has, and must not open the local card.
      const row = (el as HTMLElement | null)?.closest?.('[data-session-row]') as HTMLElement | null
      const key = row?.getAttribute('data-session-row')
      return row && key ? { key, row } : null
    }
    const onOver = (e: PointerEvent) => {
      if (!hover || targetRef.current?.pinned || e.pointerType === 'touch' || !finePointer()) return
      const hit = rowAt(e.target)
      if (!hit) {
        if (openTimer.current) { clearTimeout(openTimer.current); openTimer.current = null }
        if (targetRef.current) scheduleClose()
        return
      }
      if (targetRef.current?.key === hit.key) { if (closeTimer.current) { clearTimeout(closeTimer.current); closeTimer.current = null } return }
      if (closeTimer.current) { clearTimeout(closeTimer.current); closeTimer.current = null }
      if (openTimer.current) clearTimeout(openTimer.current)
      openTimer.current = setTimeout(() => setTarget({ ...hit, focusReply: false }), targetRef.current ? SWAP_DELAY_MS : OPEN_DELAY_MS)
    }
    const onLeave = (e: PointerEvent) => {
      if (e.pointerType === 'touch') return
      // Leaving the sidebar straight onto the card: React has already run the card's
      // own pointer-enter for this move, so a close scheduled here would never be cancelled.
      if (e.relatedTarget instanceof Node && cardRef.current?.contains(e.relatedTarget)) return
      scheduleClose()
    }
    // A click opens the session: the card has done its job.
    const onDown = () => { if (targetRef.current || openTimer.current) close() }
    const onKey = (e: KeyboardEvent) => {
      if (!hover || e.key !== 'ArrowRight' || e.altKey || e.metaKey || e.ctrlKey || e.shiftKey || !finePointer()) return
      const hit = rowAt(e.target)
      if (!hit || e.target !== hit.row) return
      e.preventDefault()
      clearTimers()
      setTarget({ ...hit, focusReply: true })
    }
    // The row's Needs-you number (`NeedsYouSide`): open on what it counts, by
    // mouse or keyboard, whatever the hover setting says.
    const onNumber = (e: Event) => {
      const hit = rowAt(e.target)
      if (!hit) return
      clearTimers()
      const detail = (e as CustomEvent<NeedsListOpenDetail>).detail
      setTarget({ ...hit, focusReply: false, focusCard: !!detail?.keyboard, pinned: true, from: e.target as HTMLElement, count: detail?.count })
    }
    const onScroll = () => { if (targetRef.current && !cardRef.current?.contains(document.activeElement)) close() }
    root.addEventListener('pointerover', onOver)
    root.addEventListener('pointerleave', onLeave)
    root.addEventListener('pointerdown', onDown)
    root.addEventListener('keydown', onKey)
    root.addEventListener(NEEDS_LIST_OPEN_EVENT, onNumber)
    root.addEventListener('scroll', onScroll, true)
    return () => {
      root.removeEventListener('pointerover', onOver)
      root.removeEventListener('pointerleave', onLeave)
      root.removeEventListener('pointerdown', onDown)
      root.removeEventListener('keydown', onKey)
      root.removeEventListener(NEEDS_LIST_OPEN_EVENT, onNumber)
      root.removeEventListener('scroll', onScroll, true)
      clearTimers()
    }
  }, [rootRef, close, scheduleClose, hover])
  // An entry's "Open in chat" and an answer: the card has done its job.
  const openChat = useMemo(() => (onOpenChat ? (key: string) => { close(); onOpenChat(key) } : undefined), [onOpenChat, close])

  // Stand down when the local Crew is hidden, as every overlay layer does.
  useCloseWhenCrewHidden(!!target, close)
  useEffect(() => {
    if (!target) return
    const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape' && !cardRef.current?.contains(document.activeElement)) close() }
    // A press anywhere outside the card closes it, even with a draft (the draft is kept
    // per row). A press on non-focusable space blurs to nothing, so `onBlur` never sees it.
    // Bubble phase: the card's capture handler has marked a press inside it by then.
    const onDown = (e: PointerEvent) => { if (e !== pressInCard.current) close() }
    window.addEventListener('keydown', onKey)
    window.addEventListener('pointerdown', onDown)
    return () => {
      window.removeEventListener('keydown', onKey)
      window.removeEventListener('pointerdown', onDown)
    }
  }, [target, close])

  return (
    <OverlayPortal>
      {/* `wait`: the exiting card unmounts before the next mounts, so only one holds `cardRef`. */}
      <AnimatePresence mode="wait">
        {target && (
          <NeedsMeCard
            key={target.key}
            identity={target.key}
            drafts={drafts.current}
            inFlight={inFlight.current}
            row={target.row}
            focusReply={target.focusReply}
            focusCard={!!target.focusCard}
            pinned={!!target.pinned}
            pressedCount={target.count}
            onOpenChat={openChat}
            cardRef={cardRef}
            draftRef={draftRef}
            // Resting on the card also cancels a swap armed by a row the pointer crossed on the way.
            onPointerEnter={clearTimers}
            onPointerLeave={scheduleClose}
            onPointerDownCapture={e => { pressInCard.current = e.nativeEvent }}
            onClose={close}
          />
        )}
      </AnimatePresence>
    </OverlayPortal>
  )
}

function NeedsMeCard({ identity, drafts, inFlight, row, focusReply, focusCard, pinned, pressedCount, onOpenChat, cardRef, draftRef, onPointerEnter, onPointerLeave, onPointerDownCapture, onClose }: {
  identity: string
  drafts: Map<string, string>
  inFlight: Map<string, Promise<ReplyState>>
  row: HTMLElement
  focusReply: boolean
  /** Opened from the keyboard on the row's number: focus the card itself. */
  focusCard: boolean
  /** Opened by the row's number: the card's frame shows at once, with a line
   *  saying its asks are being read until they are. */
  pinned: boolean
  /** The number as drawn at the press, until the row's own count is known. */
  pressedCount?: DrawnCount
  onOpenChat?: (key: string) => void
  cardRef: MutableRefObject<HTMLDivElement | null>
  draftRef: { current: string }
  onPointerEnter: () => void
  onPointerLeave: () => void
  onPointerDownCapture: (e: ReactPointerEvent) => void
  onClose: (refocus?: boolean) => void
}) {
  const { t } = useTranslation()
  const dispatch = useAppDispatch()
  const queryClient = useQueryClient()
  // Local slots only: a peer row's identity names no local slot, so it gets no card.
  const slot = useAppSelector(s => s.dashboard.slots.find(x => !isPeerRow(x as { peer_id?: string }) && sessionRowIdentity(x) === identity)) as ChatSlot | undefined
  const slotKey = slot?.key ?? ''
  const questions = useAppSelector(s => (slotKey ? s.chat.pendingQuestions?.[slotKey]?.questions : undefined)) ?? NO_QUESTIONS
  const needsMe = !!slot && slotNeedsMe(slot, questions.length > 0)
  const options = useMemo(() => (slot ? offeredReplyOptions(slot) : []), [slot])
  // What the row's Needs-you number counts (lib/needsYou, the gateway's ids), and
  // the number as the row draws it: a Crew Mode root's counts its crew's asks.
  const needs = needsYouOf(slot)
  const rawIds = slot?.needs_you?.ask_ids
  const askIds = useMemo(() => (Array.isArray(rawIds) ? rawIds.filter((id): id is string => typeof id === 'string') : undefined), [rawIds])
  // The row's number, kept current while the card is open (`useDrawnCount`, which
  // the number itself writes): never read off the page while rendering.
  const live = useDrawnCount(identity)
  const drawn = live !== undefined ? live : pressedCount ?? null
  const crew = !!drawn?.crew
  const waits = needsMe || !!needs || !!drawn
  const labelIds = crew ? [] : countedLabels(askIds)

  const summary = useQuery({
    queryKey: ['session-summary', slotKey],
    queryFn: () => api.sessionSummary(slotKey),
    enabled: waits, staleTime: 30_000, retry: false,
  })
  const detail = useQuery({
    queryKey: ['needs-me-asks', slotKey, slot?.messages ?? 0, !!slot?.pending_approval],
    queryFn: () => api.chatSlotDetail(slotKey, 80),
    // Also for an options reply or labelled questions: the row only carries a short preview of the reply.
    enabled: waits && (!!slot?.pending_approval || options.length > 0 || labelIds.length > 0), staleTime: 0, retry: false,
  })
  // A crew root's number counts its crew's asks: their records are the Board's
  // read, through its own key, read when the card opens and again at the Board's
  // own pace while it stays open, so an ask answered meanwhile leaves the card.
  // A closed card reads nothing.
  const boardInterval = usePollRule(`crew-board:${slotKey}`, CREW_BOARD_POLL_MS, crew && !!slotKey, crewBoardQueryKey(slotKey))
  const board = useQuery({
    queryKey: crewBoardQueryKey(slotKey),
    queryFn: () => api.crewBoard(slotKey),
    enabled: crew && !!slotKey, gcTime: CREW_BOARD_GC_MS, retry: false, refetchInterval: boardInterval,
  })

  const [outcomes, setOutcomes] = useState<Record<string, Outcome>>({})
  const settled = useMemo(() => new Set(Object.keys(outcomes)), [outcomes])
  // The options list is drawn under the text, so the marker line is stripped as the chat bubble strips it.
  const reply = useMemo(() => options.length ? { text: parseOptions(lastAssistantText(detail.data?.messages ?? [])).text, options } : undefined, [options, detail.data])
  // The one crew rule: a Crew Mode worker's approval is decided on its conductor's card only.
  const decidable = crewApprovalDecidableHere(slot, 'sidebar_hover_card')
  const ownAsks = useMemo(
    () => collectAsks(detail.data?.messages ?? [], questions, { settled, reply }),
    [detail.data, questions, settled, reply],
  )
  const labelled = useMemo(() => questionLabels(lastAssistantText(detail.data?.messages ?? [])), [detail.data])
  // On a crew root the number is its crew's: the root's own reply (which relays
  // those asks) is not in it, and is not listed.
  const { asks, labelled: labelledShown, counted } = useMemo(() => rowEntries(ownAsks, labelled, askIds, !crew), [ownAsks, labelled, askIds, crew])
  // Only a number the row draws is accounted for: a row hovered without one says nothing more.
  const total = drawn?.count ?? 0
  // A crew root's number holds its crew's asks plus ONE for whatever the root
  // itself holds (`rootOwes` in SessionRow); the rest (a crew member's tool
  // approval, decided in the root's chat) is the line that says how many more.
  // So the records get the number less the root's own share: never more entries
  // than the number.
  const ownShare = crew ? Math.min(1, counted) : 0
  const records = useMemo(() => (crew ? standingAsks(board.data?.items ?? []).slice(0, Math.max(0, total - ownShare)) : []), [crew, board.data, total, ownShare])
  // Until the reads that hold the entries answer, nothing is said to be missing.
  const read = crew ? !board.isLoading : !detail.isLoading
  const drawnHere = crew ? records.length + ownShare : counted
  const more = read ? Math.max(0, total - drawnHere) : 0
  const recap = pickRecap(summary.data, reply ? undefined : slot?.last_message)
  const openHere = onOpenChat && slotKey ? () => onOpenChat(slotKey) : undefined
  // An answer only fills the chat's message box with the Board's own draft; the person sends it.
  const answer = useCallback((item: WorkBoardItem, label: string) => {
    if (!onOpenChat || !slotKey) return
    dispatch(stageToMainComposer({ slot: slotKey, text: askReplyDraft(item, label) }))
    onOpenChat(slotKey)
  }, [dispatch, onOpenChat, slotKey])
  const openApproval = decidable && asks.some(a => a.kind === 'approval' && !outcomes[approvalKey(a.requestId, a.requestMid)] && !a.resolved)

  const decide = useCallback((a: Extract<NeedsMeAsk, { kind: 'approval' }>, approve: boolean) => {
    if (!a.requestMid) return
    const rowTarget = { origin: 'native' as const, id: a.requestId, slot: slotKey, mid: a.requestMid }
    const k = approvalKey(a.requestId, a.requestMid)
    setOutcomes(o => ({ ...o, [k]: 'pending' }))
    const set = (v: Outcome) => setOutcomes(o => ({ ...o, [k]: v }))
    const decision = approve ? 'approved' : 'rejected_once'
    api.decideApproval(rowTarget, toApiDecision(decision), mintResponseId()).then(() => {
      set(approve ? 'approved' : 'denied')
      dispatch(resolveApprovalRow({ target: rowTarget, decision }))
    }).catch((err: unknown) => {
      const elsewhere = alreadyResolvedDecision(err)
      if (elsewhere) {
        set(decisionVerdict(elsewhere) === 'approved' ? 'elsewhere_approved' : 'elsewhere_denied')
        dispatch(resolveApprovalRow({ target: rowTarget, decision: decisionVerdict(elsewhere) }))
      } else if (err instanceof ApiError && err.status === 404) {
        set('refused')
        dispatch(resolveApprovalRow({ target: rowTarget, decision: 'stale' }))
      } else {
        set('error')
      }
    }).finally(() => { void queryClient.invalidateQueries({ queryKey: ['needs-me-asks', slotKey] }) })
  }, [slotKey, dispatch, queryClient])

  // Placement: beside the row, clamped to the viewport.
  const [pos, setPos] = useState<{ left: number; top: number; nub: number } | null>(null)
  useLayoutEffect(() => {
    const place = () => {
      const r = row.getBoundingClientRect()
      const h = cardRef.current?.offsetHeight ?? 0
      const left = Math.min(r.right + GAP, window.innerWidth - CARD_WIDTH - GAP)
      const top = Math.max(GAP, Math.min(r.top - GAP, window.innerHeight - h - GAP))
      setPos({ left, top, nub: Math.max(12, Math.min(h - 20, r.top + r.height / 2 - top - 5)) })
    }
    place()
    window.addEventListener('resize', place)
    // The card grows as its reads land (a long reply, a notice): keep it on screen.
    const ro = typeof ResizeObserver === 'function' && cardRef.current ? new ResizeObserver(place) : null
    if (ro && cardRef.current) ro.observe(cardRef.current)
    return () => { window.removeEventListener('resize', place); ro?.disconnect() }
  }, [row, cardRef, asks.length, records.length, labelledShown.length, more, recap?.text, outcomes, detail.isError, summary.isError, board.isError])

  const replyRef = useRef<HTMLTextAreaElement | null>(null)
  const entries = asks.length + records.length + labelledShown.length + (more > 0 ? 1 : 0)
  const hasAsks = entries > 0
  useEffect(() => {
    if (focusReply && hasAsks) replyRef.current?.focus()
  }, [focusReply, hasAsks])
  // Opened from the keyboard on the number: onto the card itself, once, as it
  // opens. Never onto a control: a second Enter or a held key must decide nothing.
  const frameShown = !!slot && pinned
  useEffect(() => {
    if (focusCard && frameShown) cardRef.current?.focus({ preventScroll: true })
  }, [focusCard, frameShown, cardRef])

  // A draft keeps the card up after its last ask settles, so the text is not lost.
  const holdsDraft = !!drafts.get(identity)?.trim()
  if (!slot || (!waits && !holdsDraft) || (!hasAsks && !pinned && !detail.isError && !board.isError && !holdsDraft)) return null
  const title = sessionDisplayTitle(slot)
  // The number's press shows the frame at once; until the reads answer it says so.
  const loading = !read && !hasAsks

  return (
    <motion.div
      ref={cardRef}
      role="dialog"
      tabIndex={-1}
      aria-modal="false"
      aria-label={t('pages.chatSidebar.needsMeCard.card_label', { title })}
      data-testid="needs-me-card"
      className="fixed z-50 flex flex-col outline-none rounded-[10px] border border-border bg-card text-card-fg shadow-[var(--shadow-float,var(--shadow-lg))] max-h-[min(560px,calc(100vh-16px))]"
      style={{ width: CARD_WIDTH, left: pos?.left ?? -9999, top: pos?.top ?? 0 }}
      initial={{ opacity: 0, x: -4 }}
      animate={{ opacity: 1, x: 0 }}
      exit={{ opacity: 0, x: -4 }}
      transition={{ duration: 0.12 }}
      onPointerEnter={onPointerEnter}
      onPointerLeave={onPointerLeave}
      onPointerDownCapture={onPointerDownCapture}
      onKeyDown={e => { if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); onClose(true) } }}
      // Close only when focus lands on a real element elsewhere. A click on the card's
      // own text (no tabIndex) blurs to nothing, and must not throw away a half-typed reply.
      onBlur={e => { const to = e.relatedTarget as Node | null; if (to && !e.currentTarget.contains(to) && !row.contains(to)) onClose() }}
    >
      <span aria-hidden className="absolute -left-[6px] w-[10px] h-[10px] rotate-45 bg-card border-l border-b border-border" style={{ top: pos?.nub ?? 22 }} />
      <div className="px-3.5 pt-3 pb-2.5 border-b border-border shrink-0">
        <div className="text-[13px] leading-[18px] font-semibold text-text-strong truncate">{title}</div>
      </div>

      <section className="px-3.5 py-2.5 border-b border-border shrink-0" aria-labelledby="needs-me-recap">
        <div id="needs-me-recap" className={`${ROW_META_CLS} font-semibold uppercase tracking-[.06em] text-muted mb-1.5`}>{t('pages.chatSidebar.needsMeCard.recap')}</div>
        {/* No hand-off: the card's quick-reply draft sits below this notice. */}
        {summary.isError && <ErrorNotice variant="inline" message={t('pages.chatSidebar.needsMeCard.recap_failed')} className="mb-1" />}
        {recap
          ? <p className={`m-0 text-[12px] leading-[18px] line-clamp-3 ${recap.fromSummary ? 'text-text' : 'text-muted'}`} data-testid="needs-me-recap">{recap.text}</p>
          : <p className="m-0 text-[12px] leading-[18px] text-muted" data-testid="needs-me-recap">{t('pages.chatSidebar.needsMeCard.recap_none')}</p>}
      </section>

      <section className="px-3.5 py-2.5 border-b border-border min-h-0 flex flex-col" aria-labelledby="needs-me-asks">
        <div id="needs-me-asks" className={`${ROW_META_CLS} font-semibold uppercase tracking-[.06em] text-muted mb-1.5 shrink-0`}>{t('pages.chatSidebar.needsMeCard.needs_you')}</div>
        {openApproval && <p className={`m-0 mb-1.5 ${ROW_STATUS_CLS} text-muted shrink-0`} data-testid="needs-me-decision-hint">{t('pages.chatSidebar.needsMeCard.decision_hint')}</p>}
        {/* No hand-off: the card's quick-reply draft sits below this notice. */}
        {(detail.isError || board.isError) && <ErrorNotice variant="inline" message={t('pages.chatSidebar.needsMeCard.asks_failed')} className="mb-1.5" />}
        <ul className="list-none m-0 p-0 flex flex-col gap-1.5 overflow-y-auto min-h-0" data-testid="needs-me-asks" aria-busy={loading || undefined}>
          {loading && <li className={`${ROW_STATUS_CLS} text-muted`} data-testid="needs-list-loading">{t('pages.chatSidebar.needsList.loading')}</li>}
          {records.map(item => (
            <CrewAskEntry key={item.item_id} item={item} onAnswer={onOpenChat ? label => answer(item, label) : undefined} onOpen={openHere} />
          ))}
          {asks.map((a, i) => (
            <AskRow key={a.kind === 'approval' ? approvalKey(a.requestId, a.requestMid) : `${a.kind}-${i}`} ask={a}
              outcome={a.kind === 'approval' ? outcomes[approvalKey(a.requestId, a.requestMid)] : undefined}
              decidable={decidable} onDecide={decide} onOpen={openHere} />
          ))}
          {labelledShown.map(entry => <LabelledEntry key={entry.label} entry={entry} onOpen={openHere} />)}
          {more > 0 && <MoreInChat count={more} onOpen={openHere} />}
        </ul>
      </section>

      <QuickReply slotKey={slotKey} title={title} replyRef={replyRef} draftRef={draftRef} drafts={drafts} inFlight={inFlight} identity={identity} openApproval={openApproval} />
    </motion.div>
  )
}

/** An agent-written ask body, drawn by the chat's own markdown renderer so a
 *  table, bold text or a link reads as it does in the session. `softBreaks`
 *  keeps a single line break, as the plain text this replaced did. */
function AskMarkdown({ text, className = '' }: { text: string; className?: string }) {
  return <div className={`text-text-strong break-words min-w-0 ${className}`} data-testid="needs-me-ask-body"><MarkdownRenderer content={text} softBreaks /></div>
}

const PILL_CLS = 'inline-flex items-center gap-1 shrink-0 rounded-full px-1.5 text-[10px] leading-[14px] font-semibold'

function KindPill({ kind, muted = false }: { kind: NeedsMeAsk['kind']; muted?: boolean }) {
  const { t } = useTranslation()
  if (kind === 'approval') return <span className={`${PILL_CLS} ${muted ? 'text-muted bg-bg' : 'text-warn-text bg-warn-subtle'}`}><ShieldCheck size={10} aria-hidden />{t('pages.chatSidebar.needsMeCard.kind_approval')}</span>
  if (kind === 'question') return <span className={`${PILL_CLS} text-info-text bg-info-subtle`}><MessageCircleQuestionMark size={10} aria-hidden />{t('pages.chatSidebar.needsMeCard.kind_question')}</span>
  if (kind === 'form') return <span className={`${PILL_CLS} text-info-text bg-info-subtle`}><FileText size={10} aria-hidden />{t('pages.chatSidebar.needsMeCard.kind_form')}</span>
  return <span className={`${PILL_CLS} text-accent bg-accent-subtle`}><Reply size={10} aria-hidden />{t('pages.chatSidebar.needsMeCard.kind_reply')}</span>
}

function AskRow({ ask, outcome, decidable, onDecide, onOpen }: {
  ask: NeedsMeAsk
  decidable: boolean
  outcome: Outcome | undefined
  onDecide: (a: Extract<NeedsMeAsk, { kind: 'approval' }>, approve: boolean) => void
  /** "Open in chat", when the layer can open one. */
  onOpen?: () => void
}) {
  const { t } = useTranslation()
  const box = ENTRY_BOX_CLS
  const open = onOpen ? <div className="mt-1.5 flex justify-end"><OpenInChat onOpen={onOpen} /></div> : null
  if (ask.kind === 'approval') {
    const tool = ask.tool || t('pages.chatSidebar.needsMeCard.unknown_tool')
    const done = outcome && outcome !== 'pending' && outcome !== 'error' ? outcome
      : ask.resolved ? (ask.resolved === 'stale' ? 'expired' : ask.resolved.startsWith('approved') ? 'elsewhere_approved' : 'elsewhere_denied') : undefined
    return (
      <li className={box} data-testid="needs-me-ask" data-kind="approval">
        <div className="flex items-center gap-2 min-w-0"><KindPill kind="approval" muted={!!done} /><span className="font-medium text-text-strong truncate">{tool}</span></div>
        {ask.purpose && <div className="mt-1.5 text-text whitespace-pre-wrap break-words" data-testid="needs-me-purpose">{ask.purpose}</div>}
        <pre className={`mt-1.5 mb-0 px-2 py-1.5 rounded-md border border-border bg-bg font-mono ${ROW_STATUS_CLS} text-text-strong whitespace-pre-wrap break-all`} data-testid="needs-me-command">{ask.command || t('pages.chatSidebar.needsMeCard.no_arguments')}</pre>
        <div className="mt-1.5 flex flex-wrap items-center justify-end gap-1.5 min-h-6" aria-live="polite">
          {done === 'approved' && <span className="inline-flex items-center gap-1 text-[11px] font-semibold text-ok-text"><Check size={12} aria-hidden />{t('pages.chatSidebar.needsMeCard.approved')}</span>}
          {done === 'denied' && <span className="inline-flex items-center gap-1 text-[11px] font-semibold text-danger-text"><X size={12} aria-hidden />{t('pages.chatSidebar.needsMeCard.denied')}</span>}
          {done === 'expired' && <span className="text-[11px] font-semibold text-muted">{t('pages.chatSidebar.needsMeCard.expired')}</span>}
          {/* A gone approval is status: nothing the user did failed. */}
          {done === 'refused' && <StatusNotice tone="info" message={t('components.approvalCard.approval_no_longer_pending')} className="basis-full min-w-0" />}
          {done === 'elsewhere_approved' && <span className="text-[11px] font-semibold text-muted">{t('pages.chatSidebar.needsMeCard.approved_elsewhere')}</span>}
          {done === 'elsewhere_denied' && <span className="text-[11px] font-semibold text-muted">{t('pages.chatSidebar.needsMeCard.denied_elsewhere')}</span>}
          {!done && ask.requestMid && decidable && (
            <>
              {/* No hand-off: the card's quick-reply draft sits below this notice. */}
              {outcome === 'error' && <ErrorNotice variant="inline" message={t('pages.chatSidebar.needsMeCard.decision_failed')} className="basis-full min-w-0" />}
              <Btn danger type="button" disabled={outcome === 'pending'} className="px-2.5 py-0.5 text-[11px] font-semibold"
                aria-label={t('pages.chatSidebar.needsMeCard.deny_aria', { tool })}
                onClick={() => onDecide(ask, false)}>{t('pages.chatSidebar.needsMeCard.deny')}</Btn>
              <Btn type="button" disabled={outcome === 'pending'} className="px-2.5 py-0.5 text-[11px] font-semibold bg-ok text-ok-fg border-ok hover:bg-ok hover:brightness-110"
                aria-label={t('pages.chatSidebar.needsMeCard.approve_aria', { tool })}
                onClick={() => onDecide(ask, true)}><Check size={12} aria-hidden />{t('pages.chatSidebar.needsMeCard.approve')}</Btn>
            </>
          )}
          {!done && (!ask.requestMid || !decidable) && <span className="text-[11px] text-muted">{t(decidable ? 'pages.chatSidebar.needsMeCard.answer_in_session' : 'pages.chatSidebar.needsMeCard.decide_on_conductor')}</span>}
        </div>
        {open}
      </li>
    )
  }
  if (ask.kind === 'question') {
    return (
      <li className={box} data-testid="needs-me-ask" data-kind="question">
        <KindPill kind="question" />
        {ask.questions.map((q, i) => (
          <div key={i} className="mt-1.5">
            <AskMarkdown text={q.question} />
            {q.options.length > 0 && (
              <ul className="mt-1 mb-0 pl-4 text-[11px] text-muted list-disc">
                {q.options.map((o, j) => <li key={j}>{o.label}{o.description ? ` · ${o.description}` : ''}</li>)}
              </ul>
            )}
          </div>
        ))}
        <div className="mt-1.5 text-[11px] text-muted">{t('pages.chatSidebar.needsMeCard.answer_in_session')}</div>
        {open}
      </li>
    )
  }
  if (ask.kind === 'form') {
    return (
      <li className={box} data-testid="needs-me-ask" data-kind="form">
        <div className="flex items-center gap-2 min-w-0"><KindPill kind="form" />{ask.asker && <span className="font-medium text-text-strong truncate">{ask.asker}</span>}</div>
        {ask.message && <AskMarkdown text={ask.message} className="mt-1.5" />}
        {ask.fields.length > 0 && (
          <ul className="mt-1 mb-0 pl-4 text-[11px] text-muted list-disc">
            {ask.fields.map(f => (
              <li key={f.name}>
                <span className="text-text">{f.title || f.name}</span>
                {f.required ? ` (${t('pages.chatSidebar.needsMeCard.required')})` : ''}
                {f.description ? ` · ${f.description}` : ''}
                {f.options?.length ? ` · ${f.options.map(o => o.label).join(' / ')}` : ''}
              </li>
            ))}
          </ul>
        )}
        <div className="mt-1.5 text-[11px] text-muted">{t('pages.chatSidebar.needsMeCard.answer_in_session')}</div>
        {open}
      </li>
    )
  }
  return (
    <li className={box} data-testid="needs-me-ask" data-kind="reply">
      <KindPill kind="reply" />
      {ask.text && <AskMarkdown text={ask.text} className="mt-1.5" />}
      {ask.options.length > 0 && (
        <ul className="mt-1 mb-0 pl-4 text-[11px] text-muted list-disc">
          {ask.options.map((o, j) => <li key={j}>{o}</li>)}
        </ul>
      )}
      {open}
    </li>
  )
}

function QuickReply({ slotKey, title, replyRef, draftRef, drafts, inFlight, identity, openApproval }: {
  slotKey: string
  drafts: Map<string, string>
  inFlight: Map<string, Promise<ReplyState>>
  identity: string
  title: string
  replyRef: MutableRefObject<HTMLTextAreaElement | null>
  draftRef: { current: string }
  openApproval: boolean
}) {
  const { t } = useTranslation()
  const ime = useImeGuard()
  const dispatch = useAppDispatch()
  const [text, setTextState] = useState(() => drafts.get(identity) ?? '')
  const setText = (v: string) => { setTextState(v); if (v) drafts.set(identity, v); else drafts.delete(identity) }
  // A send outlives the card: reopening mid-send must not allow a second submit.
  const [state, setState] = useState<ReplyState>(() => (inFlight.has(identity) ? { kind: 'sending' } : { kind: 'idle' }))
  draftRef.current = text
  // Mounted mid-send (the card was closed and reopened): settle when that send does.
  useEffect(() => {
    const pending = inFlight.get(identity)
    if (!pending) return
    let live = true
    // The outcome travels with the promise, so a refusal or an unconfirmed
    // delivery shows here too, not only in the card that sent it.
    void pending.then(outcome => {
      if (!live) return
      setTextState(drafts.get(identity) ?? '')
      setState(outcome)
    })
    return () => { live = false }
  }, [inFlight, drafts, identity])
  const send = async () => {
    const message = text.trim()
    if (!message || state.kind === 'sending' || inFlight.has(identity)) return
    setState({ kind: 'sending' })
    let settle: (outcome: ReplyState) => void = () => {}
    inFlight.set(identity, new Promise<ReplyState>(r => { settle = r }))
    const outcome = await deliver(message)
    inFlight.delete(identity)
    settle(outcome)
    setState(outcome)
  }
  const deliver = async (message: string): Promise<ReplyState> => {
    // As the composer does: a reply answers the open question card, so capture it now.
    const askAtSend = capturePendingAskId(store.getState().chat.pendingQuestions, slotKey)
    // First submit wins, as in the composer: the revision is read at the press.
    const baseAtPress = baseRevisionFor(slotKey)
    const baseRevision = await baseRevisionForPress(slotKey, baseAtPress)
    // Spoken at the send, as the composer's own send is.
    announceSentIn(slotKey, message)
    const receipt = await sendTurn({ message, slot: slotKey, race: { baseRevision, idempotencyKey: sendIdempotencyKey(mintSendId()) } })
      .then(r => {
        // An accepted send clears its own text from the shared draft before a
        // remounted reply reads it.
        if ((r.status === 'dispatched' || r.status === 'queued' || r.status === 'unknown') && drafts.get(identity)?.trim() === message) drafts.delete(identity)
        return r
      })
    if (receipt.status === 'refused' && isSendRaceConflict(receipt.body)) {
      // Adopt the gateway's revision so the next send is current. No composer
      // notice: its retry would send the composer's draft, not this reply.
      adoptSendRaceRevision(slotKey, receipt.body)
      return { kind: 'error', reason: t('pages.chatSidebar.needsMeCard.send_race') }
    }
    if (receipt.status === 'refused' || receipt.status === 'transport-error') {
      return { kind: 'error', reason: receipt.status === 'refused' ? receipt.reason : undefined }
    }
    // No receipt in time: delivery is unknown, so the text stays for the person to check.
    if (receipt.status === 'response-late') return { kind: 'unconfirmed' }
    if (askAtSend) void resolveAskAfterSend(receipt.body, askAtSend, dispatch, slotKey)
    // Clear only what was sent: text typed while the send was in flight stays.
    // The shared draft was settled above, so it is cleared even when the card
    // closed before the receipt arrived.
    setTextState(prev => (prev.trim() === message ? '' : prev))
    return { kind: receipt.status === 'queued' ? 'queued' : 'sent' }
  }
  return (
    <div className="px-3.5 py-2.5 shrink-0">
      <div className="flex items-end gap-1.5 rounded-lg border border-border bg-bg pl-2.5 pr-1.5 py-1.5 focus-within:border-ring">
        <textarea
          ref={replyRef}
          rows={1}
          value={text}
          onChange={e => { setText(e.target.value); if (state.kind !== 'sending') setState({ kind: 'idle' }) }}
          {...ime.bindComposition()}
          onKeyDown={e => {
            if (e.key === 'Enter' && !e.shiftKey) { if (ime.claimEnter(e)) void send() }
          }}
          placeholder={t('pages.chatSidebar.needsMeCard.reply_placeholder')}
          aria-label={t('pages.chatSidebar.needsMeCard.reply_aria', { title })}
          aria-keyshortcuts="Enter Shift+Enter Escape"
          data-testid="needs-me-reply"
          className="flex-1 min-w-0 resize-none border-0 outline-none bg-transparent text-text-strong text-[12px] leading-[18px] py-0.5 max-h-[72px] placeholder:text-muted font-body"
        />
        <Btn primary type="button" onClick={() => void send()} disabled={!text.trim() || state.kind === 'sending'}
          aria-label={t('pages.chatSidebar.needsMeCard.send')} data-testid="needs-me-send"
          className="w-[26px] h-[26px] shrink-0 p-0 justify-center">
          <ArrowUp size={14} aria-hidden />
        </Btn>
      </div>
      <div className="mt-1.5 text-[10px] leading-[14px] text-muted" aria-live="polite">
        {state.kind === 'sent' && <span className="text-ok-text">{t('pages.chatSidebar.needsMeCard.sent')}</span>}
        {state.kind === 'queued' && <span className="text-ok-text">{t('pages.chatSidebar.needsMeCard.queued')}</span>}
        {state.kind === 'unconfirmed' && <span className="text-warn-text">{t('pages.chatSidebar.needsMeCard.unconfirmed')}</span>}
        {(state.kind === 'idle' || state.kind === 'sending') && (openApproval ? t('pages.chatSidebar.needsMeCard.reply_not_approval') : t('pages.chatSidebar.needsMeCard.reply_keys'))}
      </div>
      {state.kind === 'error' && (
        /* No hand-off: the unsent reply is still in the box above. */
        <ErrorNotice variant="inline" message={state.reason || t('pages.chatSidebar.needsMeCard.send_failed')} className="mt-1" />
      )}
    </div>
  )
}
