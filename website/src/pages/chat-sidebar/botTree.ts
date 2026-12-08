/** A Bot's folder in the folder list, drawn as that Bot's tree.
 *
 *  The folder's row is the Bot's thread (the root) and every chat in the folder
 *  hangs under the chat that opened it, at every depth (`buildBotTree`). A chat
 *  whose opener is closed or outside the folder hangs under its nearest ancestor
 *  in the folder, else directly under the thread, as does a chat nobody opened, so
 *  no chat of the folder drops out and the root's number stays the folder's.
 *
 *  Only the thread's row says that something waits on the person (`botTreeMark`):
 *  the chats below it are drawn quiet, the "Needs you" group lifts none of them,
 *  and the Needs you numbers count the thread once for all of them.
 *
 *  The root's fold is the folder's own saved `collapsed` flag. The folds below it
 *  are a set of opened rows stored in the browser (`useBotTreeOpen`,
 *  `BOT_TREE_OPEN_LS_KEY`): a row starts folded,
 *  and a fold the person set survives a reload. */
import { useCallback, useMemo, useState } from 'react'
import { buildLineage } from '../../lib/sessionLineage'
import { isMateManaged, mateHomeOf } from '../../utils/mateFolders'
import { safeSetItem } from '../../utils/safeStorage'
import type { ChatFolder, NeedsYou, NeedsYouKind } from '../../types'
import type { Slot } from './types'
import { isPeerRow } from './rowIdentity'
import { BOT_TREE_OPEN_LS_KEY, readBotTreeOpen } from './persistence'

/** One row of a Bot's tree and the rows it holds, in the list's order. */
export interface BotTreeNode {
  slot: Slot
  children: BotTreeNode[]
  /** Every chat below this row, at every level. */
  count: number
}

/** The tree of one folder's rows, `rows` in the lane's order. A row's place is the
 *  nearest row of `rows` up its chain of openers, the chain read through `byKey`
 *  (every live row, so a link outside the folder is walked through); with none, it
 *  is a top-level row, under the thread. */
export function buildBotTree(rows: readonly Slot[], byKey: ReadonlyMap<string, Slot>): BotTreeNode[] {
  const here = new Set(rows.map(s => s.key))
  const placedParent = (row: Slot): string | null => {
    const seen = new Set<string>([row.key])
    let cursor = row.parent?.key ?? null
    while (cursor != null && !seen.has(cursor)) {
      if (here.has(cursor)) return cursor
      seen.add(cursor)
      cursor = byKey.get(cursor)?.parent?.key ?? null
    }
    return null
  }
  const lineage = buildLineage(rows, { parentIdentityOf: placedParent })
  const bySlotKey = new Map(rows.map(s => [s.key, s] as const))
  const placed = new Set<string>()
  const node = (key: string): BotTreeNode => {
    placed.add(key)
    const children = (lineage.children.get(key) ?? []).filter(k => !placed.has(k)).map(node)
    return { slot: bySlotKey.get(key)!, children, count: children.reduce((n, c) => n + 1 + c.count, 0) }
  }
  const roots = lineage.roots.map(node)
  // `buildLineage` refuses every cycle, so this only keeps a row a future edge
  // rule could strand: no chat of the folder drops out.
  for (const row of rows) if (!placed.has(row.key)) roots.push(node(row.key))
  return roots
}

/** What the thread's row says about what waits below it, or null when nothing does. */
export interface BotTreeMark {
  /** How many wait: each waiting chat once, plus the thread when its own row waits. */
  count: number
  /** The top-level row every waiting chat sits under, when they all sit under one
   *  and the thread itself does not wait; else null. */
  under: Slot | null
  /** The oldest wait's start, epoch seconds, 0 when unknown. */
  oldestTs: number
  /** Where the line goes: the thread, or one chat opened at its ask. */
  opens: { kind: 'thread' } | { kind: 'chat'; slot: Slot }
}

/** The waits a thread shows and answers itself: a tool approval and a question card
 *  (`MateApprovalCards`, `MateWorkerQuestions`, mounted on a Bot's thread pane). */
const ANSWERED_IN_THREAD: ReadonlySet<NeedsYouKind> = new Set(['approval', 'question'])

/** The mark for one Bot's tree. `waitOf` says what a chat waits on (the Needs-you
 *  rule's answer, and its sub-agents held at the spawn gate); `threadNeeds` is the
 *  thread's own wait. One wait the thread cannot show (an options reply, a
 *  labelled ask, a sub-agent approval) opens that chat at its ask; everything else,
 *  two or more waits included, opens the thread, so the line never picks one of two. */
export function botTreeMark(
  roots: readonly BotTreeNode[],
  waitOf: (slot: Slot) => { needs: NeedsYou | null; subagents: number },
  threadNeeds: NeedsYou | null,
): BotTreeMark | null {
  const waiting: { slot: Slot; top: Slot; needs: NeedsYou | null; subagents: number }[] = []
  const walk = (nodes: readonly BotTreeNode[], top: Slot | null) => {
    for (const n of nodes) {
      const w = waitOf(n.slot)
      if (w.needs !== null || w.subagents > 0) waiting.push({ slot: n.slot, top: top ?? n.slot, ...w })
      walk(n.children, top ?? n.slot)
    }
  }
  walk(roots, null)
  const count = waiting.length + (threadNeeds ? 1 : 0)
  if (count === 0) return null
  const tops = new Set(waiting.map(w => w.top.key))
  const under = !threadNeeds && tops.size === 1 ? waiting[0].top : null
  const starts = [threadNeeds?.oldest_ts ?? 0, ...waiting.map(w => w.needs?.oldest_ts ?? 0)].filter(ts => ts > 0)
  const oldestTs = starts.length > 0 ? Math.min(...starts) : 0
  const only = count === 1 ? waiting[0] : undefined
  const inThread = !only || (only.subagents === 0 && !!only.needs && only.needs.kinds.length > 0
    && only.needs.kinds.every(k => ANSWERED_IN_THREAD.has(k)))
  return { count, under, oldestTs, opens: inThread ? { kind: 'thread' } : { kind: 'chat', slot: only.slot } }
}

/** The Bot's thread a home folder stands for: the live member thread its chats name
 *  as their root (`mate_root`), else the one a chat of it was opened by. */
export function threadOfHome(rows: readonly Slot[], live: ReadonlyMap<string, Slot>): Slot | null {
  const tally = new Map<string, number>()
  for (const s of rows) {
    for (const key of [s.mate_root, s.parent?.key]) {
      if (key && live.get(key)?.mode === 'member') tally.set(key, (tally.get(key) ?? 0) + 1)
    }
  }
  let best: string | null = null
  for (const [key, n] of tally) if (best === null || n > tally.get(best)!) best = key
  return best === null ? null : live.get(best) ?? null
}

/** The Bot trees for one render, read by the needs-you rule, the chip and the folder
 *  blocks. Off (every answer empty) outside the folder list. */
export interface BotTrees {
  /** Whether the folder list draws Bot folders as trees this render. */
  on: boolean
  /** True while the "Needs you" filter narrows the list: a Bot's home is then its
   *  thread's row alone, which carries the mark, and no chat below it is drawn. */
  headerOnly: boolean
  /** Every live row by key, the chain a row's place in its tree is read through. */
  byKey: ReadonlyMap<string, Slot>
  /** Whether `slot` sits in a Bot's tree: filed in a Bot's home or a folder inside it. */
  inTree: (slot: Slot) => boolean
  /** The home folder's thread, or null when no live thread is found for it. */
  threadOf: (homeId: string) => Slot | null
  /** The home folder's mark, from every chat filed in it and below it. */
  markOf: (homeId: string) => BotTreeMark | null
  /** How the Needs you numbers change: the waiting chats in trees leave them
   *  (`rowsLeaving`), and each tree that waits counts once (`treesWaiting`), its
   *  thread not counted again when it already waits on its own. */
  rowsLeaving: number
  treesWaiting: number
}

/** No Bot trees: the answer outside the folder list, and while no folder is a Bot's. */
export const NO_TREES: BotTrees = {
  on: false, headerOnly: false, byKey: new Map(), inTree: () => false, threadOf: () => null, markOf: () => null, rowsLeaving: 0, treesWaiting: 0,
}

/** The Bot trees over `rows` (every row of the person's list), `live` every live
 *  slot (the threads are among them), `on` while the folder list is the lane shown. */
export function useBotTrees({ on, headerOnly, rows, live, folders, folderOf, needsOf, subagentApprovals, threadsWaiting }: {
  on: boolean
  headerOnly: boolean
  rows: readonly Slot[]
  live: readonly Slot[]
  folders: readonly ChatFolder[]
  folderOf: Readonly<Record<string, string>>
  needsOf: (slot: Slot) => NeedsYou | null
  subagentApprovals: Readonly<Record<string, number>>
  threadsWaiting: readonly string[]
}): BotTrees {
  return useMemo(() => {
    if (!on || !folders.some(f => f.mate_home)) return NO_TREES
    const byFolder = new Map(folders.map(f => [f.id, f] as const))
    const homeOfFolder = new Map<string, string>()
    for (const f of folders) {
      if (!isMateManaged(f, folders)) continue
      const home = mateHomeOf(f, folders)
      if (home) homeOfFolder.set(f.id, home.id)
    }
    const homeOfRow = (s: Slot): string | undefined => (isPeerRow(s) ? undefined : homeOfFolder.get(folderOf[s.key] ?? ''))
    const liveByKey = new Map<string, Slot>()
    for (const s of live) liveByKey.set(s.key, s)
    for (const s of rows) if (!isPeerRow(s) && !liveByKey.has(s.key)) liveByKey.set(s.key, s)
    const rowsOfHome = new Map<string, Slot[]>()
    for (const s of rows) {
      const home = homeOfRow(s)
      if (!home) continue
      const list = rowsOfHome.get(home)
      if (list) list.push(s)
      else rowsOfHome.set(home, [s])
    }
    const waitOf = (s: Slot) => ({ needs: needsOf(s), subagents: subagentApprovals[s.key] ?? 0 })
    const threads = new Map<string, Slot | null>()
    const marks = new Map<string, BotTreeMark | null>()
    let rowsLeaving = 0
    let treesWaiting = 0
    const waitingThreads = new Set(threadsWaiting)
    for (const [home, list] of rowsOfHome) {
      if (!byFolder.has(home)) continue
      const thread = threadOfHome(list, liveByKey)
      threads.set(home, thread)
      rowsLeaving += list.filter(s => needsOf(s) !== null).length
      const mark = botTreeMark(buildBotTree(list, liveByKey), waitOf, thread ? needsOf(thread) : null)
      marks.set(home, mark)
      if (mark && !(thread && waitingThreads.has(thread.key))) treesWaiting += 1
    }
    return {
      on: true,
      headerOnly,
      byKey: liveByKey,
      inTree: s => homeOfRow(s) !== undefined,
      threadOf: home => threads.get(home) ?? null,
      markOf: home => marks.get(home) ?? null,
      rowsLeaving,
      treesWaiting,
    }
  }, [on, headerOnly, rows, live, folders, folderOf, needsOf, subagentApprovals, threadsWaiting])
}

/** The rows of the Bot trees the person has unfolded, kept in the browser under
 *  `BOT_TREE_OPEN_LS_KEY`. A row absent from the set is folded. */
export function useBotTreeOpen() {
  const [botTreeOpen, setOpen] = useState<ReadonlySet<string>>(readBotTreeOpen)
  const toggleBotTreeOpen = useCallback((key: string) => {
    setOpen(prev => {
      const next = new Set(prev)
      if (next.has(key)) next.delete(key)
      else next.add(key)
      safeSetItem(BOT_TREE_OPEN_LS_KEY, JSON.stringify([...next]))
      return next
    })
  }, [])
  /** Unfold every row in `keys`, idempotently (a reveal of a chat below them). */
  const openBotTreeRows = useCallback((keys: readonly string[]) => {
    setOpen(prev => {
      if (keys.every(k => prev.has(k))) return prev
      const next = new Set([...prev, ...keys])
      safeSetItem(BOT_TREE_OPEN_LS_KEY, JSON.stringify([...next]))
      return next
    })
  }, [])
  return { botTreeOpen, toggleBotTreeOpen, openBotTreeRows }
}
