/** How a session row stays one element when it moves: the layout id namespace it
 *  shares across places, and the keyboard focus it keeps across a move to another
 *  parent. */
import { useLayoutEffect } from 'react'

/** The layout id namespace of a row drawn under `scope`.
 *
 *  Flat view shares the tree's layoutId namespace so Framer Motion treats a row
 *  as the SAME element across the view toggle and animates it from its tree
 *  position into the flat lane (and back). Safe: the two views are ternary
 *  branches — never mounted simultaneously — so IDs can't collide. The "Needs
 *  you" list on top shares it too, so a row that starts or stops waiting moves
 *  between its place and the list as one element. Its place leaves it out while
 *  the list draws it (./needsGroup). The one second copy is the Conductor lane's
 *  waiting conductor that a worker still hangs from: the lane draws that copy
 *  under its own scope (`conductor-anchor`), never mapped here, so no two mounted
 *  rows share an id. Behavior stays keyed on the real scope. */
export function rowLayoutScope(scope: string): string {
  return scope === 'flat' || scope === 'conductor' || scope === 'needs' ? 'list' : scope
}

/** The identity of a row that held focus as it unmounted, for the same commit
 *  only: a row that moves to another parent (into the "Needs you" list on top,
 *  or back to its place) unmounts there and mounts here, and its new element
 *  takes the focus back. */
let rowFocusLeaving: string | null = null

/** Keeps keyboard focus on a row across a move to another parent. React runs a
 *  removed row's layout cleanup before its element leaves the DOM, and the moved
 *  row's mount after, in one commit; the mark is cleared after that commit, so a
 *  later mount of the same chat never takes the focus. */
export function useKeepRowFocus(rowIdentity: string): void {
  useLayoutEffect(() => {
    if (rowFocusLeaving === rowIdentity && (document.activeElement === null || document.activeElement === document.body)) {
      document.querySelector<HTMLElement>(`.session-row[data-session-row="${CSS.escape(rowIdentity)}"]`)?.focus()
      rowFocusLeaving = null
    }
    return () => {
      const focused = document.activeElement instanceof HTMLElement ? document.activeElement.closest<HTMLElement>('.session-row[data-session-row]') : null
      if (focused?.dataset.sessionRow !== rowIdentity) return
      rowFocusLeaving = rowIdentity
      queueMicrotask(() => { if (rowFocusLeaving === rowIdentity) rowFocusLeaving = null })
    }
  }, [rowIdentity])
}
