/**
 * The "Only my messages" view of one chat: whether the switch is on, which
 * fold lines the reader opened, and the reading place held across each change.
 *
 * The switch is per chat and remembered in this browser. It exists only where
 * the title row draws it (`shown`), so a view that has no switch can never be
 * left folded with no way back. Open fold lines are not remembered: they reset
 * with the chat, and opening one does not turn the switch off.
 */
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, type MutableRefObject, type RefObject } from 'react'
import { needsYouOf, type NeedsYouRow } from '../../../lib/needsYou'
import { OWN_TURNS_TOGGLE_EVENT } from '../../../lib/ownTurnsToggle'
import type { ChatMessage } from '../../../types'
import { safeGetItem, safeRemoveItem, safeSetItem } from '../../../utils/safeStorage'
import { hasTurnNobodyTyped, type FoldNeeds } from '../ownTurnsFold'
import { isPersonRow } from '../turnOwner'
import type { DisplayItem, OwnTurnsFold } from '../types'

const STORAGE_PREFIX = 'mc-own-turns:'
const NO_OPEN_LINES: ReadonlySet<string> = new Set()

function storedOn(slot: string | null): boolean {
  return !!slot && safeGetItem(STORAGE_PREFIX + slot) === '1'
}

/** Which row the reading place is held by across a change. */
export type OwnTurnsHold = { kind: 'person' } | { kind: 'fold'; id: string }

export interface OwnTurnsView {
  /** The title row's switch, or null where there is none to draw. */
  chip: { on: boolean; onToggle: () => void } | null
  /** What the transcript's rows take; undefined leaves them as they are. */
  rows: { on: boolean; openIds: ReadonlySet<string>; needs: FoldNeeds | null } | undefined
  /** Open or close one fold line. */
  toggleFold: (fold: OwnTurnsFold) => void
  /** Filled by `useOwnTurnsPlaceHold`; called right before a change. */
  beforeChangeRef: MutableRefObject<((hold: OwnTurnsHold) => void) | null>
}

export function useOwnTurnsView({ activeSlot, messages, shown, slot }: {
  /** The open chat; null while none is. */
  activeSlot: string | null
  messages: readonly ChatMessage[]
  /** The title row with the switch is drawn for this chat. */
  shown: boolean
  /** The chat's row in the sessions list: where "Needs you" is read from. */
  slot: NeedsYouRow | null | undefined
}): OwnTurnsView {
  const [state, setState] = useState(() => ({ slot: activeSlot, on: storedOn(activeSlot), openIds: NO_OPEN_LINES }))
  // Another chat: its own remembered switch, and no line open.
  const current = state.slot === activeSlot ? state : { slot: activeSlot, on: storedOn(activeSlot), openIds: NO_OPEN_LINES }
  if (current !== state) setState(current)

  const available = useMemo(() => shown && !!activeSlot && hasTurnNobodyTyped(messages), [shown, activeSlot, messages])
  const beforeChangeRef = useRef<((hold: OwnTurnsHold) => void) | null>(null)

  const wasOn = current.on
  const toggle = useCallback(() => {
    if (!activeSlot) return
    beforeChangeRef.current?.({ kind: 'person' })
    const on = !wasOn
    // Off leaves nothing behind: a chat never switched on has no entry.
    if (on) safeSetItem(STORAGE_PREFIX + activeSlot, '1')
    else safeRemoveItem(STORAGE_PREFIX + activeSlot)
    setState(s => (s.slot === activeSlot ? { ...s, on } : s))
  }, [activeSlot, wasOn])

  const toggleFold = useCallback((fold: OwnTurnsFold) => {
    beforeChangeRef.current?.({ kind: 'fold', id: fold.id })
    setState(s => {
      if (s.slot !== activeSlot) return s
      const openIds = new Set(s.openIds)
      // Every turn of the run, so the line stays open while turns join the
      // run at either end, and closes whichever of them opened it.
      for (const id of fold.members) { if (fold.open) openIds.delete(id); else openIds.add(id) }
      return { ...s, openIds }
    })
  }, [activeSlot])

  // The key, where the switch is on screen.
  useEffect(() => {
    if (!available) return
    window.addEventListener(OWN_TURNS_TOGGLE_EVENT, toggle)
    return () => window.removeEventListener(OWN_TURNS_TOGGLE_EVENT, toggle)
  }, [available, toggle])

  // The sessions list's own answer for this chat: no second count, no parse.
  const waits = needsYouOf(slot)
  const needsRow = waits ? waits.row_id : undefined
  const needsWords = waits ? waits.first_words : ''
  const needsCount = waits ? waits.count : 0
  const needs = useMemo<FoldNeeds | null>(
    () => (needsRow === undefined ? null : { rowId: needsRow, words: needsWords, count: needsCount }),
    [needsRow, needsWords, needsCount],
  )

  const on = available && current.on
  const openIds = current.openIds
  const chip = useMemo(() => (available ? { on, onToggle: toggle } : null), [available, on, toggle])
  const rows = useMemo(() => (on ? { on, openIds, needs } : undefined), [on, openIds, needs])
  return { chip, rows, toggleFold, beforeChangeRef }
}

/** How many frames after a change the held row is put back: rows that entered
 *  the window unmeasured settle their height within them. */
const SETTLE_FRAMES = 4
/** How many frames a held row outside the drawn ones is waited for, once the
 *  list was sent to where it estimates the row: the window follows the scroll
 *  a frame or two later, and the settle frames count from when the row is drawn. */
const MOUNT_FRAMES = 8

/**
 * Holds the reading place across a press of the switch or of a fold line.
 *
 * A press of the switch keeps the nearest message the person typed where it
 * was on screen; a press of a fold line keeps that line where it was, so
 * nothing above it moves. The row is noted before the change and put back
 * after the rows are drawn again, by its own identity, since every index after
 * a fold shifts. A fold can shorten the list so far that the row is no longer
 * among the drawn ones: the list's own estimate of where the row sits brings
 * it back into the window, and the frames after it correct against the row.
 *
 * Call after the virtual list's hook: its own place-keeping runs first, and
 * this corrects what is left to the row the reader was looking at.
 */
export function useOwnTurnsPlaceHold({ view, scrollerRef, displayItemsRef, estimateRowTopRef, renderedDisplayItems, rowKey }: {
  view: OwnTurnsView
  scrollerRef: RefObject<HTMLElement | null>
  displayItemsRef: MutableRefObject<DisplayItem[]>
  /** The virtual list's estimate of a row's top inside the scrolled content. */
  estimateRowTopRef: MutableRefObject<(index: number) => number | null>
  renderedDisplayItems: DisplayItem[]
  /** A row's identity across a re-fold (`useStableRowKeys`' `virtualKey`). */
  rowKey: (item: DisplayItem, index: number) => string
}): void {
  const heldRef = useRef<{ key: string; top: number; frames: number; waits: number } | null>(null)

  const beforeChange = useCallback((hold: OwnTurnsHold) => {
    const scroller = scrollerRef.current
    const items = displayItemsRef.current
    if (!scroller) return
    const box = scroller.getBoundingClientRect()
    let best: { key: string; top: number; away: number } | null = null
    for (const el of scroller.querySelectorAll<HTMLElement>('[data-display-index]')) {
      const index = Number(el.dataset.displayIndex)
      const item = items[index]
      if (!item) continue
      const wanted = hold.kind === 'fold'
        ? item.kind === 'turn' && item.ownFold?.id === hold.id
        : item.kind === 'single' && isPersonRow(item.msg)
      if (!wanted) continue
      const rect = el.getBoundingClientRect()
      // How far the row's first line is from the visible part: 0 for a row that
      // starts on screen. One cut by the top edge loses to the next whole one.
      const away = rect.top < box.top ? box.top - rect.top : rect.top > box.bottom ? rect.top - box.bottom : 0
      if (!best || away < best.away) best = { key: rowKey(item, index), top: rect.top - box.top, away }
    }
    heldRef.current = best ? { key: best.key, top: best.top, frames: SETTLE_FRAMES, waits: MOUNT_FRAMES } : null
  }, [scrollerRef, displayItemsRef, rowKey])

  const beforeChangeRef = view.beforeChangeRef
  useEffect(() => {
    beforeChangeRef.current = beforeChange
    return () => { beforeChangeRef.current = null }
  }, [beforeChangeRef, beforeChange])

  const putBack = useCallback((): boolean => {
    const held = heldRef.current
    const scroller = scrollerRef.current
    if (!held || !scroller) return false
    const items = displayItemsRef.current
    const index = items.findIndex((item, i) => rowKey(item, i) === held.key)
    if (index < 0) return false
    const el = scroller.querySelector<HTMLElement>(`[data-display-index="${index}"]`)
    if (!el) {
      // Not among the drawn rows: go to where the list says the row is, read
      // again each frame (the estimate sharpens as rows above it are measured).
      const top = estimateRowTopRef.current(index)
      if (top == null) return false
      scroller.scrollTop = Math.max(0, top - held.top)
      if (held.waits > 0) { held.waits -= 1; held.frames = SETTLE_FRAMES + 1 }
      return true
    }
    const drift = el.getBoundingClientRect().top - scroller.getBoundingClientRect().top - held.top
    if (Math.abs(drift) >= 1) scroller.scrollTop += drift
    return true
  }, [scrollerRef, displayItemsRef, estimateRowTopRef, rowKey])

  useLayoutEffect(() => {
    if (!heldRef.current) return
    putBack()
    let frame = 0
    const step = () => {
      const held = heldRef.current
      if (!held) return
      putBack()
      held.frames -= 1
      if (held.frames <= 0) { heldRef.current = null; return }
      frame = requestAnimationFrame(step)
    }
    frame = requestAnimationFrame(step)
    return () => cancelAnimationFrame(frame)
  }, [renderedDisplayItems, putBack])
}
