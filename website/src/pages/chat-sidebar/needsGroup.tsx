/** Where a chat that waits on the person (`needsYouOf`) is drawn: exactly once, and
 *  with no second mark for the same wait. This module is that one rule; every lane
 *  reads it.
 *
 *  - With the owner's "Show “Needs you” at the top of Sessions" on (the stored
 *    default, `dashboard.needs_you_group`), in the group on top of a list lane:
 *    a "Needs you" header with the count and "Oldest first", the waiting rows
 *    oldest wait first, each naming its folder on its agent line, then the rest
 *    under "Everything else" with its count. Its usual place leaves it out; a
 *    folder whose every row is in the group keeps its header, its count and
 *    its new-chat row. A row moving in or out is one element (the list's
 *    layout id, `SessionRow.tsx`) and keeps keyboard focus; it drags into a
 *    folder or onto the chat pane as from its place, and the group takes no
 *    manual order and no drop.
 *  - With it off, in its own place, drawn loud: its folder, the unfiled rows, the
 *    flat or the Conductor lane. Nothing moves to the top and no folder moves.
 *    Under a COLLAPSED folder, the outermost collapsed one that holds it: the
 *    folder shows only its waiting rows below its header, then "N more in
 *    <folder>". Its copy in the closed body is not drawn, and the folder's unread
 *    dot does not count it.
 *  - While the "Needs you" filter narrows the list, either way, in the list on
 *    top, oldest wait first, each row naming its folder on its agent line, and
 *    nowhere else: no folder is drawn around it, and no header.
 *
 *  No group on the board, whose columns are the grouping, nor while a search
 *  ranks the list. The filter chip carries the wait count (`NeedsYouOffChip`), so
 *  the funnel's badge does not; the group's header counts the rows it draws
 *  that wait, plus each waiting chat the list has no row for (a Bot's thread),
 *  as the chip does.
 *
 *  A chat in a Bot's tree in the folder list (./botTree) is none of the above: it
 *  stays in its tree, drawn quiet, and its thread's row carries the one mark for
 *  every chat below it, so the group, the filter's list and a collapsed folder's
 *  strip lift none of them and the header counts each waiting tree once. */
import { useMemo, useRef } from 'react'
import { Hand } from 'lucide-react'
import type { ChatFolder, NeedsYou } from '../../types'
import { oldestWaitFirst } from '../../lib/needsYou'
import { fmtNumber } from '../../i18n/format'
import { i18nT } from '../../i18n/t'
import { DndDroppable } from '../../components/dnd'
import type { Slot } from './types'
import { isPeerRow, sessionRowIdentity } from './rowIdentity'
import type { LaneRows } from './laneRows'
import type { SidebarScope } from './scope'

/** The rule's answer for one shell render. */
export interface NeedsGroup {
  /** The oldest-first list the "Needs you" filter shows. Empty while the filter does
   *  not narrow, while a search ranks the list (the ranking is the answer) and on
   *  the board. */
  rows: Slot[]
  /** How many of `rows` wait now, plus the waiting chats with no row in the list
   *  (`offListWaiting`): a row that stopped waiting under the pointer keeps its
   *  place until the pointer leaves, and is not counted. */
  waitingCount: number
  /** Chats the "Needs you" filter keeps off the list, or 0 while it does not narrow. */
  hiddenByFilter: number
  /** True while `rows` is the owner's group (headers drawn), false while it is the
   *  filter's list or empty. */
  grouped: boolean
  /** The lane's rows not in the group, for the "Everything else" header. */
  restCount: number
  /** The waiting rows each collapsed folder shows under its header, by folder id. */
  underCollapsed: ReadonlyMap<string, Slot[]>
  /** Identities drawn by the list on top or under a collapsed folder, so their
   *  usual place leaves them out. */
  drawnElsewhere: ReadonlySet<string>
}

/** The "Needs you" list's drop target id and type: a drop over it does nothing. */
export const NEEDS_GROUP_DROP_ID = 'needs-you-group'

const NO_ROWS: Slot[] = []
const sameRows = (a: Slot[], b: Slot[]): boolean => a.length === b.length && a.every((s, i) => s === b[i])

/**
 * Holds a drawn set still while the pointer is over the list or a drag runs, so no
 * row moves out from under the pointer, either way; the set catches up when the
 * pointer leaves.
 * - A row that STARTS waiting does not join yet: it stays in its place.
 * - A row that STOPS waiting keeps its place in the set, drawn from its live slot,
 *   so it loses the waiting look at once and the header stops counting it
 *   (`waitingCount`); nothing shows a chat as waiting that is not.
 * Only a change of wait is held: a row that was already waiting joins at once, so
 * collapsing a folder (the pointer is on its header) shows its waiting rows under
 * it right away. A row that leaves the lane (closed, filtered out) leaves at once.
 */
function useJoinHold(live: Slot[], frozen: boolean, waitingNow: ReadonlySet<string>, laneRows: Slot[]): Slot[] {
  const waitingRef = useRef(waitingNow)
  if (!frozen) waitingRef.current = waitingNow
  const before = waitingRef.current
  const drawnRef = useRef<Slot[]>(live)
  const drawn = useMemo(() => {
    // Not held, or the set is not drawn at all (the group turned off, the folder
    // tree left): the live answer.
    if (!frozen || live === NO_ROWS) return live
    const joined = live.filter(s => before.has(sessionRowIdentity(s)))
    const kept = new Set(joined.map(sessionRowIdentity))
    const byId = new Map(laneRows.map(s => [sessionRowIdentity(s), s] as const))
    // The rows drawn before that stopped waiting since stay in their place; the
    // waiting ones keep the live order around them.
    const out: Slot[] = []
    let next = 0
    for (const prev of drawnRef.current) {
      const id = sessionRowIdentity(prev)
      if (kept.has(id)) { if (next < joined.length) out.push(joined[next++]); continue }
      const now = byId.get(id)
      if (now && !waitingNow.has(id)) out.push(now)
    }
    return next < joined.length ? [...out, ...joined.slice(next)] : out
  }, [live, frozen, before, waitingNow, laneRows])
  drawnRef.current = drawn
  return drawn
}

/** The outermost collapsed folder on `folderId`'s chain to the root, itself
 *  included, or null when every folder on it is open. */
export function outermostCollapsed(folderId: string, byId: ReadonlyMap<string, ChatFolder>): string | null {
  let found: string | null = null
  const seen = new Set<string>()
  for (let f = byId.get(folderId); f && !seen.has(f.id); f = f.parent_id ? byId.get(f.parent_id) : undefined) {
    seen.add(f.id)
    if (f.collapsed) found = f.id
  }
  return found
}

/** The rule for this render. `listRows` are the lane's rows in lane order,
 *  `folderOf` names a local row's folder; `listOnTop` is true while a list lane
 *  draws the waiting rows on top (the owner's group, or the "Needs you" filter
 *  narrowing it), `grouped` while that is the owner's group and the filter does
 *  not narrow, `folderTree` while the folder tree is the lane shown.
 *  `offListWaiting` is how many waiting chats have no row in any lane (the Bot
 *  threads that wait, `selectBotThreadsWaitingOnYou`): the header counts them,
 *  and no row is drawn for them. */
export function useNeedsGroup({ listRows, needsOf, folders, folderOf, inBotTree, listOnTop, grouped, folderTree, frozen, hiddenByFilter, offListWaiting = 0 }: {
  listRows: Slot[]
  needsOf: (slot: Slot) => NeedsYou | null
  folders: readonly ChatFolder[]
  folderOf: Readonly<Record<string, string>>
  /** Whether a row sits in a Bot's tree (./botTree): it is lifted nowhere, since
   *  its thread's row says it waits, and the tree counts in `offListWaiting`. */
  inBotTree?: (slot: Slot) => boolean
  listOnTop: boolean
  grouped: boolean
  folderTree: boolean
  frozen: boolean
  hiddenByFilter: number
  offListWaiting?: number
}): NeedsGroup & { holding: boolean } {
  const liveList = useMemo(
    () => (listOnTop ? oldestWaitFirst(listRows.filter(s => needsOf(s) !== null && !inBotTree?.(s)), needsOf) : NO_ROWS),
    [listRows, needsOf, listOnTop, inBotTree],
  )
  const liveUnder = useMemo(() => {
    if (listOnTop || !folderTree) return NO_ROWS
    const byId = new Map(folders.map(f => [f.id, f] as const))
    return listRows.filter(s => {
      const folderId = isPeerRow(s) ? undefined : folderOf[s.key]
      return !!folderId && needsOf(s) !== null && !inBotTree?.(s) && outermostCollapsed(folderId, byId) !== null
    })
  }, [listRows, needsOf, folders, folderOf, listOnTop, folderTree, inBotTree])
  const waitingNow = useMemo(
    () => new Set(listRows.filter(s => needsOf(s) !== null && !inBotTree?.(s)).map(sessionRowIdentity)),
    [listRows, needsOf, inBotTree],
  )
  const rows = useJoinHold(liveList, frozen, waitingNow, listRows)
  const under = useJoinHold(liveUnder, frozen, waitingNow, listRows)
  return useMemo(() => {
    const byId = new Map(folders.map(f => [f.id, f] as const))
    const underCollapsed = new Map<string, Slot[]>()
    for (const s of under) {
      const holder = outermostCollapsed(folderOf[s.key], byId)
      if (holder === null) continue
      const list = underCollapsed.get(holder)
      if (list) list.push(s)
      else underCollapsed.set(holder, [s])
    }
    const drawnElsewhere = new Set([...rows, ...under].map(sessionRowIdentity))
    // True while the hold keeps a row back or in place: the list root re-renders
    // on the pointer's leave only then.
    const holding = !sameRows(rows, liveList) || !sameRows(under, liveUnder)
    const inGroup = grouped && rows.length > 0
    const waitingCount = rows.filter(s => waitingNow.has(sessionRowIdentity(s))).length + offListWaiting
    return { rows, waitingCount, hiddenByFilter, underCollapsed, drawnElsewhere, holding, grouped: inGroup, restCount: inGroup ? listRows.length - rows.length : 0 }
  }, [rows, under, liveList, liveUnder, waitingNow, folders, folderOf, hiddenByFilter, grouped, listRows.length, offListWaiting])
}

/** The "Needs you" chip while the filter is off: how many chats wait, one click
 *  from the oldest-first list. Absent while nothing waits; the filter's own chip
 *  takes its place while the filter is on. */
export function NeedsYouOffChip({ count, onShow }: { count: number; onShow: () => void }) {
  if (count === 0) return null
  return (
    <div className="px-3 pb-1">
      <button
        type="button"
        data-testid="needs-you-off-chip"
        onClick={onShow}
        aria-label={i18nT('pages.chatSidebar.needs_you_group_count', { count })}
        title={i18nT('pages.chatSidebar.filter_needs_you_description')}
        className="inline-flex items-center gap-1 pl-2 pr-1.5 py-0.5 rounded-full text-[11px] font-semibold cursor-pointer transition-colors bg-transparent border border-border text-muted hover:text-text"
      >
        <Hand size={11} className="shrink-0" aria-hidden="true" />
        <span aria-hidden="true">{i18nT('pages.chatSidebar.filter_needs_you')}</span>
        <span aria-hidden="true" className="rounded-full px-1.5 leading-[15px] text-[10px] font-bold bg-needs text-needs-fg tabular-nums">{fmtNumber(count)}</span>
      </button>
    </div>
  )
}

/** The group's two headers, as the design draws them: small capitals, the
 *  list's own inset. */
const GROUP_HEADER_CLS = 'flex items-center gap-1.5 px-3.5 pt-2 pb-1 text-[10px] font-bold uppercase tracking-[.07em] select-none'

/** The list on top for one shell render. */
export function createNeedsGroup(shell: SidebarScope & LaneRows) {
  const { needsGroup, heldLane, renderSessionRow, folders, slotFolders } = shell
  const byId = new Map(folders.map(f => [f.id, f] as const))
  /** The oldest-first list, drawn while the "Needs you" filter narrows the lane;
   *  null otherwise. */
  const renderNeedsGroup = (): React.ReactNode => {
    const { rows: groupRows, waitingCount, hiddenByFilter, grouped, restCount } = needsGroup
    if (groupRows.length === 0) return null
    const { rows, navScope, container } = heldLane(groupRows, 'needs', 'needs')
    // Its own drop target, of a type no drop handler acts on: the list sits inside
    // the root lane's target, and a chat released over it must not be taken out of
    // its folder. Rows dragged from it still drop into a folder or onto the pane.
    return (
      <DndDroppable id={NEEDS_GROUP_DROP_ID} data={{ type: NEEDS_GROUP_DROP_ID }}>
        {({ setNodeRef }) => (
      <div ref={setNodeRef} data-testid="needs-you-group" data-grouped={grouped ? 'true' : undefined} className="flex flex-col"
        role={grouped ? 'group' : undefined} aria-label={grouped ? i18nT('pages.chatSidebar.needs_you_group_count', { count: waitingCount }) : undefined}>
        {grouped && (
          <div className={`${GROUP_HEADER_CLS} text-needs`} data-testid="needs-you-group-header" aria-hidden="true">
            <Hand size={11} className="shrink-0" />
            <span>{i18nT('pages.chatSidebar.filter_needs_you')}</span>
            <span className="rounded-full px-1.5 leading-[15px] text-[10px] bg-needs text-needs-fg tabular-nums" data-testid="needs-you-group-count">{fmtNumber(waitingCount)}</span>
            <span className="ml-auto font-medium normal-case tracking-[.02em] text-muted">{i18nT('pages.sessionStorage.sort_oldest')}</span>
          </div>
        )}
        {rows.map((s, i) => renderSessionRow(s, 0, rows[i + 1] ?? null, 'needs', navScope, container,
          undefined, undefined, undefined, isPeerRow(s) ? undefined : byId.get(slotFolders[s.key])))}
        {grouped && restCount > 0 && (
          <div className={`${GROUP_HEADER_CLS} mt-2 text-muted`} data-testid="needs-you-rest-header">
            <span>{i18nT('pages.chatSidebar.needs_you_everything_else')}</span>
            <span className="font-semibold tabular-nums" data-testid="needs-you-rest-count">{fmtNumber(restCount)}</span>
          </div>
        )}
        {hiddenByFilter > 0 && (
          <div className="mt-2 px-3.5 pt-2.5 pb-0.5 border-t border-dashed border-border text-[11px] text-muted" data-testid="needs-you-hidden-note">
            {i18nT('pages.chatSidebar.needs_you_hidden_by_filter', { count: hiddenByFilter })}
          </div>
        )}
      </div>
        )}
      </DndDroppable>
    )
  }
  /** A lane's rows without the ones the rule draws elsewhere. A waiting
   *  code-channel worker the owner's group draws never folds under its conductor
   *  either (`keepCrewWorkerShown`), so the crew neither counts it nor opens a
   *  second copy of it. */
  const withoutGroup = (list: Slot[]): Slot[] =>
    needsGroup.drawnElsewhere.size === 0 ? list : list.filter(s => !needsGroup.drawnElsewhere.has(sessionRowIdentity(s)))
  return { renderNeedsGroup, withoutGroup }
}

export type NeedsGroupRender = ReturnType<typeof createNeedsGroup>
