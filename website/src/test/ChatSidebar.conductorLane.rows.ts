/** How `ChatSidebar.conductorLane.test.tsx` reads the conductor lane's rows: the lane's tree
 *  and the "Needs you" list drawn on top of it. Plain DOM reads, no mocks. */

/** The "Needs you" list drawn on top of the lane while its filter narrows (../pages/chat-sidebar/needsGroup). */
export const NEEDS_GROUP = '[data-testid="needs-you-group"]'

/** The lane's tree rows (every row outside the "Needs you" list), optionally of one key. */
export function treeRowEls(lane: HTMLElement, key?: string): Element[] {
  return Array.from(lane.querySelectorAll(key ? `[data-slot-key="${key}"]` : '[data-slot-key]'))
    .filter(el => !el.closest(NEEDS_GROUP))
}

/** Row keys in the conductor lane's tree, in render order. While the Needs you
 *  filter narrows, a waiting chat is drawn in the list on top instead; `needsGroupRows`
 *  reads that list, which is empty with the filter off. */
export function laneRows(lane: HTMLElement): string[] {
  return treeRowEls(lane).map(el => el.getAttribute('data-slot-key') ?? '')
}

/** The row of `key` where the tree draws it. */
export function treeRow(lane: HTMLElement, key: string): Element | null {
  return treeRowEls(lane, key)[0] ?? null
}

/** Row keys in the "Needs you" list on top of the lane, oldest wait first. */
export function needsGroupRows(lane: HTMLElement): string[] {
  const group = lane.querySelector(NEEDS_GROUP)
  return group ? Array.from(group.querySelectorAll('[data-slot-key]')).map(el => el.getAttribute('data-slot-key') ?? '') : []
}
