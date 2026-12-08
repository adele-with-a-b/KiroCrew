import { useCallback, useEffect, useRef, useState, type MutableRefObject } from 'react'

import { clearMessageJump, usePendingMessageJump } from '../../../lib/pendingMessageJump'
import { store, useAppSelector } from '../../../store'
import type { ChatMessage } from '../../../types'
import { resolveMsgIndex } from '../../../utils/shareUrl'
import type { MarkJump } from './jumpMark'
import { drawnSuccessorIdx } from './transcriptPins'
import { isTranscriptRow } from '../usePinnedPrompt'
import { onLinkPreviewNav, type JumpOutcome } from '../../../linkPreview/linkPreviewNav'
import type { MessageRef } from '../../../linkPreview/linkPreviewProtocol'

/** Where a link-preview card's or a session control's jump left from, for the Back pill. */
export interface BackSpot {
  /** The message the card's label sat in, or, for a session control, the last
   *  reply whose top was on screen (else the one filling it); the pill names its time. */
  from: MessageRef
  /** That message's row top, from the scroller's top, before the jump. */
  offset: number
  /** The jump went up the transcript, so Back goes down. */
  down: boolean
  /** The view rested at the chat's bottom: Back goes to the bottom, where
   *  replies follow again, not to a row offset the bottom band shifts. */
  bottom?: boolean
}

/** Whether *key* scrolls the transcript by hand. */
const scrollsByHand = (key: string) => key === 'ArrowDown' || key === 'PageDown' || key === 'End' || key === ' '
/** Whether *key* moves the transcript by hand, either way. */
const movesByHand = (key: string) => scrollsByHand(key) || key === 'ArrowUp' || key === 'PageUp' || key === 'Home'

/** The index of `ref` in `messages`: by `mid` when it has one, else by `ts`. */
function indexOf(messages: ChatMessage[], ref: MessageRef): number {
  return ref.id
    ? messages.findIndex(m => (m.meta as Record<string, unknown> | undefined)?.mid === ref.id)
    : messages.findIndex(m => m.ts === ref.ts)
}

/** `ts` is later than the oldest loaded message's (both read as dates). */
function newerThanWindow(messages: ChatMessage[], ts: string): boolean {
  const oldest = messages.find(m => m.ts)?.ts
  const t = Date.parse(ts)
  const o = oldest ? Date.parse(oldest) : NaN
  return Number.isFinite(t) && Number.isFinite(o) && t > o
}

/** The reply the view in `sc` shows now, as `{ message index, row }`: the last row
 *  whose top is on screen, else the row that fills the screen. */
function viewRow(sc: HTMLElement, toDisplay: Map<number, number>): { idx: number; row: HTMLElement } | null {
  const box = sc.getBoundingClientRect()
  const byDisplay = new Map<number, number>()
  for (const [mi, di] of toDisplay) if (!byDisplay.has(di)) byDisplay.set(di, mi)
  let topIn: { idx: number; row: HTMLElement; top: number } | null = null
  let spanning: { idx: number; row: HTMLElement } | null = null
  for (const row of sc.querySelectorAll<HTMLElement>('[data-display-index]')) {
    // Only the transcript's own row wrappers: message content may carry the attribute.
    if (!isTranscriptRow(row, sc)) continue
    const idx = byDisplay.get(Number(row.dataset.displayIndex))
    if (idx === undefined) continue
    const { top, bottom } = row.getBoundingClientRect()
    if (top >= box.top && top < box.bottom) { if (!topIn || top > topIn.top) topIn = { idx, row, top } }
    else if (top < box.top && bottom > box.top) spanning = { idx, row }
  }
  return topIn ?? spanning
}

interface TranscriptJumpsOptions {
  messages: ChatMessage[]
  /** Changes when the rows on screen do: a target drawn late is looked for again. */
  messageToDisplayIdx: Map<number, number>
  /** Scroll to the row that draws a message; false when no row on screen draws it. */
  navToMessage: (msg: ChatMessage, opts?: { behavior?: ScrollBehavior; align?: ScrollLogicalPosition; offset?: number }) => boolean
  /** The display index of the row on screen that draws a message, or -1. */
  rowOfMessage: (msg: ChatMessage) => number
  activeSlot: string | null
  cursorIsForActiveSlot: boolean
  slotHasMore: boolean
  slotOldestIndex: number
  /** The session controller's mount-time `?msg=` / `?mid=` / `?sid=` capture. */
  initialMsgRef: MutableRefObject<string | null>
  initialMidRef: MutableRefObject<string | null>
  initialSidRef: MutableRefObject<string | null>
  /** The landing highlight of a row this hook was sent to (`landedTs`). */
  markJump: MarkJump
  /** Ends the last jump's highlight and target at once (`useJumpMark`). */
  clearJumpMark: () => void
  /** The pins' jump, which pages back for a message not yet loaded. */
  handleJumpToPinnedMessage: (messageTs: string, mid: string | undefined, opts: { origin: 'link'; onDone?: (o: JumpOutcome) => void }) => void
  /** The transcript scroller, for where a card's jump left from. */
  scrollerRef: MutableRefObject<HTMLElement | null>
  /** The transcript rests at its bottom: back there by hand, the Back pill goes. */
  isAtBottom?: boolean
  /** The chat's own scroll to its bottom (the jump-to-bottom pill's), for a Back
   *  to a spot that was the bottom. */
  scrollBottom?: (instant?: boolean) => void
  /** Split view draws other panes instead of this transcript: a card's jump is not taken. */
  splitView?: boolean
  /** Whether the loaded window is settled on `activeSlot`, read at the moment a
   *  deep link or a filed jump is decided. Default: the store's message cursor
   *  is the active chat's (the chat page). A Bot's thread pane reads its own. */
  windowSettled?: () => boolean
  /** Changes when a new `initialMsgRef` target is set after mount (a Bot's
   *  thread pane given a link while open), so the deep link runs again. */
  landing?: unknown
}

/** The chat page's own reading: the store's message cursor is the active chat's. */
const cursorOnActiveChat = () => {
  const liveChat = store.getState().chat
  return liveChat.slotCursorKey === liveChat.activeSlot
}

/**
 * Scroll intent that targets one message: the approval bar's "Show in chat", a
 * `?msg=` deep link on a cold load (which hands a target outside the loaded
 * window to the pins' paging jump), and a jump Search all chats filed.
 */
export function useTranscriptJumps({
  messages,
  messageToDisplayIdx,
  navToMessage,
  rowOfMessage,
  activeSlot,
  cursorIsForActiveSlot,
  slotHasMore,
  slotOldestIndex,
  initialMsgRef,
  initialMidRef,
  initialSidRef,
  markJump,
  clearJumpMark,
  handleJumpToPinnedMessage,
  scrollerRef,
  isAtBottom = false,
  scrollBottom,
  splitView = false,
  windowSettled = cursorOnActiveChat,
  landing,
}: TranscriptJumpsOptions) {
  // "Show in chat" button on the approval bar dispatches openActivityToTool,
  // which sets `focusToolCallId`. Pulling a virtualised pill back into the DOM
  // requires Virtuoso's own scrollToIndex — direct DOM scrollIntoView fails
  // because the element doesn't exist. ToolCallLine's own effect then takes
  // over once it mounts: refines the scroll position and clears the focus.
  const focusToolCallId = useAppSelector(s => s.chat.focusToolCallId)
  useEffect(() => {
    if (!focusToolCallId) return
    const target = messages.find(m =>
      m.role === 'tool' && m.meta?.tool_call_id === focusToolCallId
    )
    // `messageToDisplayIdx` runs this again once the rows on screen draw it.
    if (target) navToMessage(target, { behavior: 'smooth', align: 'center' })
  }, [focusToolCallId, messages, messageToDisplayIdx, navToMessage])

  // Deep-link: scroll to ?msg= timestamp on cold load.
  // When ?mid= is also present (copied from a pinned-message link), resolve by
  // mid first (stable per-message identity) and fall back to ts for legacy links.
  // The scroll-to-bottom effect above is suppressed while initialMsgRef is set.
  // Safety net: clear both refs after 5s to restore scroll-to-bottom if deep-link fails.
  useEffect(() => {
    if (!initialMsgRef.current) return
    const timer = setTimeout(() => { initialMsgRef.current = null; initialMidRef.current = null }, 5000)
    return () => clearTimeout(timer)
  }, [initialMsgRef, initialMidRef, landing])
  useEffect(() => {
    const targetTs = initialMsgRef.current
    const targetMid = initialMidRef.current
    if (!targetTs || messages.length === 0) return
    // `messages` can still be the chat being left while a ?sid= switch settles,
    // so decide only once this window is known to belong to the target chat.
    if (initialSidRef.current && initialSidRef.current !== activeSlot) return
    if (!cursorIsForActiveSlot) return
    // The captured pair predates the mount effect that dispatches `switchSlot`, whose
    // `pending` nulls the cursor key even on a same-key switch -- so read it live.
    if (!windowSettled()) return
    const resolved = resolveMsgIndex(messages, targetTs, targetMid)
    // A mid that is merely OFF-PAGE falls back to ts in the helper, and that is a
    // DIFFERENT row of the same tick -- treat it as unresolved so the hand-off runs.
    const exactIdx = targetMid && messages[resolved]?.meta?.mid !== targetMid ? -1 : resolved
    // A link to a superseded steer lands on the row drawn in its place.
    const msgIdx = exactIdx < 0 ? exactIdx : drawnSuccessorIdx(messages, exactIdx)
    if (msgIdx < 0) {
      // A bounded first page need not contain the target; the jump path already
      // gates on the cursor and reports a dead link, so the decision lives there.
      initialMsgRef.current = null
      // Carries `targetMid`: paging back re-resolves, and ts alone would pick the
      // wrong message of a same-ts pair that the mid exists to disambiguate.
      handleJumpToPinnedMessage(targetTs, targetMid ?? undefined, { origin: 'link' })
      return
    }
    // Its row is looked for in the rows on screen, and the jump aims at the
    // message: a page that lands in the next 500ms renumbers the rows.
    const target = messages[msgIdx]
    if (rowOfMessage(target) < 0) return
    initialMsgRef.current = null
    initialMidRef.current = null
    setTimeout(() => {
      navToMessage(target, { behavior: 'auto', align: 'center' })
      const markedMid = (target.meta as Record<string, unknown> | undefined)?.mid
      markJump(target.ts ?? targetTs, true, typeof markedMid === 'string' ? markedMid : undefined)
    }, 500)
  }, [messages, messageToDisplayIdx, slotHasMore, slotOldestIndex, handleJumpToPinnedMessage, activeSlot, cursorIsForActiveSlot, landing]) // eslint-disable-line react-hooks/exhaustive-deps

  // A jump another surface asked for (Search all chats), taken once its chat is
  // the active one and the loaded window belongs to it. It goes through the pins'
  // jump, which scrolls to a loaded message or pages back to an older one, and
  // reports a message that is gone as the dead link it is.
  const pendingJump = usePendingMessageJump()
  useEffect(() => {
    if (!pendingJump || pendingJump.slotKey !== activeSlot || !cursorIsForActiveSlot) return
    if (!windowSettled()) return
    clearMessageJump(pendingJump)
    handleJumpToPinnedMessage(pendingJump.ts, pendingJump.mid, { origin: 'link' })
  }, [pendingJump, activeSlot, cursorIsForActiveSlot, handleJumpToPinnedMessage, windowSettled])

  // A link-preview card's "jump to it": only in the chat on screen. The spot it
  // leaves from is kept, so the Back pill can return there; a newer jump
  // replaces it, another chat drops it, and so does scrolling to the bottom by
  // hand.
  const messagesRef = useRef(messages)
  messagesRef.current = messages
  const moreRef = useRef(slotHasMore && cursorIsForActiveSlot)
  moreRef.current = slotHasMore && cursorIsForActiveSlot
  const settledRef = useRef(cursorIsForActiveSlot)
  settledRef.current = cursorIsForActiveSlot
  // The rows on screen through a ref, so a rebuilt map does not re-run the effect below.
  const toDisplayRef = useRef(messageToDisplayIdx)
  toDisplayRef.current = messageToDisplayIdx
  const [backSpot, setBackSpot] = useState<BackSpot | null>(null)
  useEffect(() => { setBackSpot(null) }, [activeSlot])
  // Only the person's own scroll counts: a jump that lands in the last screenful
  // reaches the bottom too, and keeps its pill.
  const byHandRef = useRef(false)
  // The view was moved by hand, either way, since the spot was set: a session
  // control's next jump then leaves from where the person is. Narrower than
  // `byHandRef`: a click scrolls nothing, and keys count only where they scroll
  // the transcript (focus on the page or in it, never in a field).
  const movedRef = useRef(false)
  useEffect(() => {
    byHandRef.current = false
    movedRef.current = false
    const sc = scrollerRef.current
    if (!backSpot || !sc) return
    const mark = () => { byHandRef.current = true }
    const moved = () => { byHandRef.current = true; movedRef.current = true }
    const onKey = (e: KeyboardEvent) => {
      if (scrollsByHand(e.key)) mark()
      const t = e.target
      if (movesByHand(e.key) && (t === document.body || (t instanceof Node && sc.contains(t) && !(t instanceof HTMLElement && (t.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(t.tagName)))))) movedRef.current = true
    }
    sc.addEventListener('wheel', moved, { passive: true })
    sc.addEventListener('touchmove', moved, { passive: true })
    sc.addEventListener('pointerdown', mark)
    window.addEventListener('keydown', onKey)
    return () => {
      sc.removeEventListener('wheel', moved)
      sc.removeEventListener('touchmove', moved)
      sc.removeEventListener('pointerdown', mark)
      window.removeEventListener('keydown', onKey)
    }
  }, [backSpot, scrollerRef])
  useEffect(() => {
    if (backSpot && isAtBottom && byHandRef.current) setBackSpot(null)
  }, [backSpot, isAtBottom])
  const splitRef = useRef(splitView)
  splitRef.current = splitView
  const backSpotRef = useRef(backSpot)
  backSpotRef.current = backSpot
  const atBottomRef = useRef(isAtBottom)
  atBottomRef.current = isAtBottom
  const scrollBottomRef = useRef(scrollBottom)
  scrollBottomRef.current = scrollBottom
  /** The chat back at `spot`: its bottom, or the reply the spot names at the
   *  height it had. By the message, whose row is found in the rows on screen. */
  const returnTo = useCallback((spot: BackSpot, behavior: ScrollBehavior) => {
    if (spot.bottom && scrollBottomRef.current) { scrollBottomRef.current(behavior === 'auto'); return }
    const idx = indexOf(messagesRef.current, spot.from)
    if (idx >= 0) navToMessage(messagesRef.current[idx], { behavior, align: 'start', offset: -spot.offset })
  }, [navToMessage])
  useEffect(() => onLinkPreviewNav((req) => {
    if (req.kind !== 'jump' || !activeSlot || req.slot !== activeSlot || splitRef.current) return false
    const list = messagesRef.current
    const sc = scrollerRef.current
    // A session control's jump leaves from the view on screen: the reply in it.
    const seen = req.from === 'view' && sc ? viewRow(sc, toDisplayRef.current) : null
    const fromIdx = seen ? seen.idx : req.from && req.from !== 'view' ? indexOf(list, req.from) : -1
    const fromMsg = fromIdx < 0 ? undefined : list[fromIdx]
    const from: MessageRef | undefined = req.from === 'view'
      ? fromMsg?.ts ? { ts: fromMsg.ts, ...(typeof fromMsg.meta?.mid === 'string' ? { id: fromMsg.meta.mid } : {}) } : undefined
      : req.from
    const di = fromMsg ? rowOfMessage(fromMsg) : -1
    const row = seen ? seen.row : di < 0 || !sc ? null
      : [...sc.querySelectorAll<HTMLElement>(`[data-display-index="${di}"]`)].find(n => isTranscriptRow(n, sc)) ?? null
    const toIdx = indexOf(list, req.target)
    // A target neither loaded nor older than the window is not there: the jump
    // only says so, and leaves no way back to offer.
    const there = toIdx >= 0 || moreRef.current
    const fresh: BackSpot | null = from && sc && row ? {
      from,
      offset: row.getBoundingClientRect().top - sc.getBoundingClientRect().top,
      // A target not loaded yet is older than the whole window.
      down: toIdx < 0 || toIdx < fromIdx,
      ...(atBottomRef.current ? { bottom: true } : {}),
    } : null
    if (req.from === 'view') {
      // A session control's refusal is an answer, not a wait: the loaded rows run
      // unbroken to the newest, so a target newer than the oldest of them that is
      // not among them is in no page still to load. Only once the cursor is this
      // chat's: during a switch the rows can still be the chat left, and the pins'
      // jump waits for it to settle.
      if (toIdx < 0 && settledRef.current && (!moreRef.current || newerThanWindow(list, req.target.ts))) { req.onDone?.('not_found'); return true }
      // Its jumps run from one box, so a second one keeps the spot the first left
      // from (Back returns to where the person was before they began) unless the
      // person has moved the view by hand since. The spot is measured now, before
      // the scroll, and kept only if the jump lands: one that does not moves
      // nothing and leaves the pill as it was.
      const before = backSpotRef.current
      const kept = movedRef.current ? null : before
      const spot = kept ? { ...kept, down: toIdx < 0 || toIdx < indexOf(list, kept.from) } : fresh
      const answer = req.onDone
      // A jump that landed can be taken back by its caller (a card's step whose
      // label is not in the message after all): the chat returns at once to the
      // spot measured above, the Back pill to what it was, and the highlight goes.
      const putBack = fresh ? () => {
        returnTo(fresh, 'auto')
        setBackSpot(before)
        clearJumpMark()
      } : undefined
      handleJumpToPinnedMessage(req.target.ts, req.target.id, {
        origin: 'link',
        onDone: (o) => {
          if (o !== true) { answer?.(o); return }
          setBackSpot(spot)
          if (putBack) answer?.(o, putBack)
          else answer?.(o)
        },
      })
      return true
    }
    setBackSpot(fresh && there ? fresh : null)
    handleJumpToPinnedMessage(req.target.ts, req.target.id, { origin: 'link', ...(req.onDone ? { onDone: req.onDone } : {}) })
    return true
  }), [activeSlot, handleJumpToPinnedMessage, rowOfMessage, returnTo, scrollerRef, clearJumpMark])
  /** Back to where the chat was before the card's jump; the pill goes. */
  const goBack = useCallback(() => {
    const spot = backSpot
    setBackSpot(null)
    if (spot) returnTo(spot, 'smooth')
  }, [backSpot, returnTo])
  return { backSpot, goBack }
}
