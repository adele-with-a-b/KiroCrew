import { useCallback, useEffect, useMemo, useRef, useState, type MutableRefObject } from 'react'

import type { VirtualTranscriptHandle } from '../app-sdk/ChatMessageList'
import type { JumpReveal } from '../hooks/JumpRevealContext'
import type { JumpOutcome } from '../linkPreview/linkPreviewNav'
import { buildMessageToDisplayIdx } from '../pages/chat/groupDisplayItems'
import { useJumpMark } from '../pages/chat/page/jumpMark'
import { useTranscriptJumps } from '../pages/chat/page/transcriptJumps'
import { loadedJumpIndex } from '../pages/chat/page/transcriptPins'
import type { DisplayItem } from '../pages/chat/types'
import { useNavToDisplayIndex, type NavToDisplayIndexOptions } from '../pages/chat/useNavToDisplayIndex'
import { scrollToDisplayIndexIn } from '../pages/chat/useScrollManager'
import type { ChatMessage } from '../types'

/** A message a link asks the pane to land on (`?msg=` / `?mid=`), with a number
 *  that changes for each new link, so the same message asked for again lands again. */
export interface PaneLanding {
  ts: string
  id?: string
  seq: number
}

const NO_MESSAGES: ChatMessage[] = []
const NO_ROWS: Map<number, number> = new Map()

interface ChatPaneJumpsOptions {
  /** The host opted this pane in (`ChatPaneProps.messageJumps`): off, it takes no
   *  jump, lands on no link and marks nothing. */
  on: boolean
  slotKey: string
  /** The messages the pane's list draws, in the order its rows index them. */
  messages: ChatMessage[]
  scrollerRef: MutableRefObject<HTMLDivElement | null>
  listRef: MutableRefObject<VirtualTranscriptHandle | null>
  /** The pane's authoritative page for `slotKey` has landed. */
  settled: boolean
  /** Older history exists that this pane has not loaded. */
  hasMore: boolean
  isAtBottom: boolean
  scrollBottom: () => void
  /** A link's message to land on once the thread's rows draw it. */
  landAt?: PaneLanding
  /** Hears a landing's `seq` once the pane has taken it (its slot's page
   *  landed), so the host drops it and a pane mounted later is not handed it. */
  onLandingTaken?: (seq: number) => void
}

/**
 * The chat page's message jumps, for a Bot's thread pane (`ChatPane` on the
 * Members page): a link's `?msg=`/`?mid=`, a filed jump (Search all chats), and a
 * `jump` request for this pane's own slot (an installed app's box, a card's step
 * to a label out of view, show-card). It mounts the chat page's own owners
 * (`useTranscriptJumps`, `useNavToDisplayIndex`, `useJumpMark`), fed from the
 * pane's own list, so both surfaces read one set of rules. The landed row wears
 * the list's existing jump ring through `reveal`.
 *
 * Two differences from the chat page, both deliberate: no Back pill is drawn
 * (`backSpot` is not read), and nothing pages back, so a message older than
 * the loaded page is refused `not_on_screen`, as it was before this pane took
 * jumps (upgrade when the pane gets the pins' paging jump).
 *
 * Like the pins' jump on the chat page, which waits for its cursor, nothing is
 * decided before the slot's page has landed: a link's landing is taken then
 * (and only then reported to the host as taken), and a jump asked for earlier
 * is held until then.
 */
export function useChatPaneJumps({ on, slotKey, messages, scrollerRef, listRef, settled, hasMore, isAtBottom, scrollBottom, landAt, onLandingTaken }: ChatPaneJumpsOptions) {
  // The list draws one ring for a marked row (`JumpReveal`), so the two kinds
  // of highlight `useJumpMark` keeps are read only through its target.
  const [, setHighlightTs] = useState<string | null>(null)
  const [, setLandedTs] = useState<string | null>(null)
  const { markJump, clearJump, jumpSeq, jumpTarget } = useJumpMark(setHighlightTs, setLandedTs)
  const itemsRef = useRef<readonly DisplayItem[]>([])
  const [toDisplay, setToDisplay] = useState<Map<number, number>>(NO_ROWS)
  /** The list's `onDisplayItems`: the rows on screen, for the navigator and the map. */
  const onDisplayItems = useCallback((items: DisplayItem[]) => {
    itemsRef.current = items
    if (on) setToDisplay(buildMessageToDisplayIdx(items))
  }, [on])
  const mountIndex = useCallback(
    (index: number, opts?: { unionOnly?: boolean }) => listRef.current?.mountIndex(index, opts) ?? false,
    [listRef],
  )
  const scrollToDisplayIndex = useCallback(
    (index: number, opts?: NavToDisplayIndexOptions) => scrollToDisplayIndexIn(scrollerRef.current, index, opts),
    [scrollerRef],
  )
  const { navToMessage, rowOfMessage, cancelNavScroll } = useNavToDisplayIndex({ scrollerRef, displayItemsRef: itemsRef, mountIndex, scrollToDisplayIndex })
  const list = on ? messages : NO_MESSAGES
  const live = useRef({ list, hasMore, settled, slotKey })
  live.current = { list, hasMore, settled, slotKey }
  /** A jump asked for before the slot's page landed, taken once it has. */
  const early = useRef<{ slot: string; ts: string; mid?: string; onDone?: (o: JumpOutcome) => void } | null>(null)
  /** The pins' jump in the chat page's terms, over the rows this pane holds. */
  const jumpToMessage = useCallback((ts: string, mid: string | undefined, { onDone }: { origin: 'link'; onDone?: (o: JumpOutcome) => void }) => {
    if (!live.current.settled) {
      early.current?.onDone?.('replaced')
      early.current = { slot: live.current.slotKey, ts, mid, onDone }
      return
    }
    const { list: held, hasMore: more } = live.current
    const at = loadedJumpIndex(held, ts, mid)
    if (at >= 0 && navToMessage(held[at], { behavior: 'smooth', align: 'center' })) {
      const markedMid = held[at].meta?.mid
      markJump(held[at].ts ?? ts, true, typeof markedMid === 'string' ? markedMid : undefined)
      onDone?.(true)
      return
    }
    onDone?.(at < 0 && !more ? 'not_found' : 'not_on_screen')
  }, [navToMessage, markJump])
  // The rows on screen are this slot's by now: the list reports them in its own
  // layout effect, which runs before this one.
  useEffect(() => {
    const e = early.current
    if (!e) return
    if (e.slot !== slotKey) { early.current = null; e.onDone?.('not_on_screen'); return }
    if (!settled) return
    early.current = null
    jumpToMessage(e.ts, e.mid, { origin: 'link', ...(e.onDone ? { onDone: e.onDone } : {}) })
  }, [slotKey, settled, jumpToMessage])
  useEffect(() => () => {
    const e = early.current
    early.current = null
    e?.onDone?.('not_on_screen')
  }, [])
  const initialMsgRef = useRef<string | null>(null)
  const initialMidRef = useRef<string | null>(null)
  const initialSidRef = useRef<string | null>(null)
  // A new link is its own landing, taken once the slot's page has landed (so
  // the deep link's 5 s safety timer runs from there, not from the pane's
  // mount): set before the jumps' effects read it below.
  const landedSeq = useRef<number | null>(null)
  if (on && settled && landAt && landedSeq.current !== landAt.seq) {
    landedSeq.current = landAt.seq
    initialMsgRef.current = landAt.ts
    initialMidRef.current = landAt.id ?? null
    initialSidRef.current = slotKey
  }
  const takenSeq = on && settled ? landAt?.seq : undefined
  const onTakenRef = useRef(onLandingTaken)
  onTakenRef.current = onLandingTaken
  useEffect(() => {
    if (takenSeq !== undefined) onTakenRef.current?.(takenSeq)
  }, [takenSeq])
  const settledRef = useRef(settled)
  settledRef.current = settled
  const windowSettled = useCallback(() => settledRef.current, [])
  useTranscriptJumps({
    messages: list,
    messageToDisplayIdx: toDisplay,
    navToMessage,
    rowOfMessage,
    activeSlot: on ? slotKey : null,
    cursorIsForActiveSlot: settled,
    slotHasMore: hasMore,
    slotOldestIndex: 0,
    initialMsgRef,
    initialMidRef,
    initialSidRef,
    markJump,
    clearJumpMark: clearJump,
    handleJumpToPinnedMessage: jumpToMessage,
    scrollerRef,
    isAtBottom,
    scrollBottom,
    windowSettled,
    landing: takenSeq,
  })
  const scrollerEl = useCallback(() => scrollerRef.current, [scrollerRef])
  // Null while no jump of this pane is marked, so the host's own reveal (a quote's) shows.
  const reveal = useMemo<JumpReveal | null>(
    () => (jumpTarget ? { ts: jumpTarget.ts, mid: jumpTarget.mid, seq: jumpSeq, claimScroll: cancelNavScroll, scrollerEl } : null),
    [jumpTarget, jumpSeq, cancelNavScroll, scrollerEl],
  )
  return { onDisplayItems, reveal }
}
