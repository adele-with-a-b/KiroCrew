/** A Bot's folder in the folder list, drawn as that Bot's tree.
 *
 *  The folder's row is the Bot's thread (the root) and every chat in the folder
 *  hangs under the chat that opened it, at every depth (`buildBotTree`). A chat
 *  whose opener is closed or outside the folder hangs under its nearest ancestor
 *  in the folder, else directly under the thread, as does a chat nobody opened, so
 *  no chat of the folder drops out and the root's number stays the folder's.
 *  A home is a tree only while its thread is found (`BotTrees.homeOf`): the thread
 *  of the Bot that owns the folder, else the one its chats name. Without one it is
 *  the plain folder, its rows drawn and counted as any folder's.
 *
 *  Only the thread's row says that something waits on the person (`botTreeMark`):
 *  the chats below it are drawn quiet, the "Needs you" group lifts none of them,
 *  and the Needs you numbers count the thread once for all of them.
 *
 *  The root's fold is the folder's own saved `collapsed` flag. The folds below it
 *  are a set of opened rows stored in the browser (`useBotTreeOpen`,
 *  `BOT_TREE_OPEN_LS_KEY`): a row starts folded,
 *  and a fold the person set survives a reload. */
import { useCallback, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { membersRosterQuery } from '../../api/membersQuery'
import type { MemberRosterRow } from '../../api/client'
import { mateApprovalShown } from '../../components/crew/CrewApprovalCards'
import { mateQuestionShown } from '../../components/crew/MateWorkerQuestions'
import backendPhrases from '../../lib/backendPhrases.json'
import { buildLineage } from '../../lib/sessionLineage'
import { useAppSelector } from '../../store'
import { isMateManaged, mateHomeOf } from '../../utils/mateFolders'
import { safeSetItem } from '../../utils/safeStorage'
import type { ChatFolder, NeedsYou, NeedsYouKind } from '../../types'
import type { Slot } from './types'
import { isPeerRow } from './rowIdentity'
import { BOT_TREE_OPEN_LS_KEY, readBotTreeOpen } from './persistence'
import { mateStoreOfFolder } from './MateFolderFace'

/** The title convention for a Bot's lead chats: a Bot titles each lead it opens
 *  `Lead: <project>`. The Bot's own prompt, outside this repository, passes that
 *  title to `session_create`; no code here writes it.
 *
 *  It lives in `lib/backendPhrases.json`, not as a literal here, because the sidebar
 *  MATCHES it against a stored title and never shows it as copy. */
export const LEAD_TITLE_PREFIX = backendPhrases.leadTitlePrefix

/** The name the thread's mark gives the top-level row its waits sit under, from that
 *  row's display *title*: the title with a leading `LEAD_TITLE_PREFIX` left off, so the
 *  mark reads "in Atlas" for `Lead: Atlas`. Display only: the row, its arrow and every
 *  other surface keep the whole title. A title with nothing after the prefix is kept. */
export function markNameOf(title: string): string {
  const bare = title.startsWith(LEAD_TITLE_PREFIX) ? title.slice(LEAD_TITLE_PREFIX.length).trim() : ''
  return bare || title
}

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
  /** Where the line goes: the thread (`answersHere` when its pane shows every
   *  wait counted), or one chat opened at its ask. */
  opens: { kind: 'thread'; answersHere: boolean } | { kind: 'chat'; slot: Slot }
}

/** The mark for one Bot's tree. `waitOf` says what a chat waits on (the Needs-you
 *  rule's answer, and its sub-agents held at the spawn gate); `threadNeeds` is the
 *  thread's own wait; `shownInThread` says whether the thread's pane shows a chat's
 *  wait of one kind as a card it answers there. A lone wait the pane does not show
 *  (an options reply, a labelled ask, a sub-agent approval, an approval or question
 *  of a chat the thread did not dispatch) opens that chat at its ask; everything
 *  else, two or more waits included, opens the thread, so the line never picks one
 *  of two. */
export function botTreeMark(
  roots: readonly BotTreeNode[],
  waitOf: (slot: Slot) => { needs: NeedsYou | null; subagents: number },
  threadNeeds: NeedsYou | null,
  shownInThread: (slot: Slot, kind: NeedsYouKind) => boolean,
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
  const answeredHere = (w: (typeof waiting)[number]) => w.subagents === 0 && !!w.needs && w.needs.kinds.length > 0
    && w.needs.kinds.every(k => shownInThread(w.slot, k))
  const only = count === 1 ? waiting[0] : undefined
  if (only && !answeredHere(only)) return { count, under, oldestTs, opens: { kind: 'chat', slot: only.slot } }
  return { count, under, oldestTs, opens: { kind: 'thread', answersHere: waiting.every(answeredHere) } }
}

/** The live thread of the Bot that owns *home*: the roster row on the folder's
 *  memory store (`mateStoreOfFolder`, the rule the folder's face reads) names its
 *  thread by `slot_key`. Null when the roster has no such row or the thread is not live. */
export function ownerThreadOf(
  home: ChatFolder, roster: readonly Pick<MemberRosterRow, 'memory_store' | 'slot_key'>[] | undefined,
  live: ReadonlyMap<string, Slot>,
): Slot | null {
  const store = mateStoreOfFolder(home)
  const key = store ? roster?.find(r => r.memory_store === store)?.slot_key : undefined
  const thread = key ? live.get(key) : undefined
  return thread?.mode === 'member' ? thread : null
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
 *  blocks. Off (every answer empty but `pathTo`) outside the folder list. */
export interface BotTrees {
  /** Whether the folder list draws Bot folders as trees this render. */
  on: boolean
  /** True while the "Needs you" filter narrows the list: a Bot's home is then its
   *  thread's row alone, which carries the mark, and no chat below it is drawn. */
  headerOnly: boolean
  /** Every live row by key, the chain a row's place in its tree is read through. */
  byKey: ReadonlyMap<string, Slot>
  /** The one answer to "is this folder drawn as a tree": the Bot's home holding
   *  *folderId* (the home itself included) when that home's thread is found, else
   *  null. A home whose thread is not found is the plain folder, in every reader. */
  homeOf: (folderId: string) => string | null
  /** Whether `slot` sits in a Bot's tree: filed in a tree's home or a folder inside it. */
  inTree: (slot: Slot) => boolean
  /** The home folder's thread, or null when no live thread is found for it. */
  threadOf: (homeId: string) => Slot | null
  /** The home folder's mark, from every chat filed in it and below it. While the
   *  list is frozen under the pointer it keeps the state the freeze began with. */
  markOf: (homeId: string) => BotTreeMark | null
  /** The tree rows above `slot` in its folder's tree, outermost first: the placement
   *  `buildBotTree` gives the folder's rows, the one the drawn tree has. Worked out
   *  whether or not the trees are drawn this render and whether or not the home's
   *  thread is found yet, so a reveal that clears a search, or arrives on phone
   *  width, in another lane or before the roster, opens the rows the tree will draw.
   *  Empty outside a Bot's home. */
  pathTo: (slot: Slot) => string[]
  /** Whether a mark is held back from what is live, so the pointer leaving the
   *  list has something to draw. */
  holding: boolean
  /** How the Needs you numbers change: the waiting chats in trees leave them
   *  (`rowsLeaving`), and each tree that waits counts once (`treesWaiting`), its
   *  thread not counted again when it already waits on its own. Never held. */
  rowsLeaving: number
  treesWaiting: number
}

/** No Bot trees: the answer outside the folder list, and while no folder is a Bot's. */
export const NO_TREES: BotTrees = {
  on: false, headerOnly: false, byKey: new Map(), homeOf: () => null, inTree: () => false, threadOf: () => null,
  markOf: () => null, pathTo: () => [], holding: false, rowsLeaving: 0, treesWaiting: 0,
}

/** The keys from a root of *nodes* down to the row above *key*, or null when *key*
 *  is not in them. */
function pathIn(nodes: readonly BotTreeNode[], key: string): string[] | null {
  for (const n of nodes) {
    if (n.slot.key === key) return []
    const below = pathIn(n.children, key)
    if (below) return [n.slot.key, ...below]
  }
  return null
}

/** Where the rows of every Bot's home sit, read from the folders alone (no thread,
 *  no roster): the home holding each folder inside one, every live row by key, and
 *  the rows filed in each home (`rowsOfHome`, subfolders included) and in each
 *  folder of one (`rowsOfFolder`). */
function placeHomeRows(rows: readonly Slot[], live: readonly Slot[], folders: readonly ChatFolder[],
  folderOf: Readonly<Record<string, string>>) {
  const homeOfFolder = new Map<string, string>()
  for (const f of folders) {
    if (!isMateManaged(f, folders)) continue
    const home = mateHomeOf(f, folders)
    if (home) homeOfFolder.set(f.id, home.id)
  }
  const liveByKey = new Map<string, Slot>()
  for (const s of live) liveByKey.set(s.key, s)
  for (const s of rows) if (!isPeerRow(s) && !liveByKey.has(s.key)) liveByKey.set(s.key, s)
  const rowsOfHome = new Map<string, Slot[]>()
  const rowsOfFolder = new Map<string, Slot[]>()
  for (const s of rows) {
    const folder = isPeerRow(s) ? '' : folderOf[s.key] ?? ''
    const home = homeOfFolder.get(folder)
    if (!home) continue
    for (const [map, id] of [[rowsOfHome, home], [rowsOfFolder, folder]] as const) {
      const list = map.get(id)
      if (list) list.push(s)
      else map.set(id, [s])
    }
  }
  return { homeOfFolder, liveByKey, rowsOfHome, rowsOfFolder }
}

type Marks = ReadonlyMap<string, BotTreeMark | null>

/** The Bot trees over `rows` (every row of the person's list), `live` every live
 *  slot (the threads are among them), `on` while the folder list is the lane shown,
 *  `frozen` while the list holds still under the pointer (the Needs you group's own
 *  hold). */
export function useBotTrees({ on, headerOnly, rows, live, folders, folderOf, needsOf, subagentApprovals, threadsWaiting, frozen }: {
  on: boolean
  headerOnly: boolean
  rows: readonly Slot[]
  live: readonly Slot[]
  folders: readonly ChatFolder[]
  folderOf: Readonly<Record<string, string>>
  needsOf: (slot: Slot) => NeedsYou | null
  subagentApprovals: Readonly<Record<string, number>>
  threadsWaiting: readonly string[]
  frozen: boolean
}): BotTrees {
  const drawn = on && folders.some(f => f.mate_home)
  const { data: roster } = useQuery({ ...membersRosterQuery, enabled: drawn })
  const pending = useAppSelector(s => s.chat.pendingQuestions)
  const notices = useAppSelector(s => s.chat.restoredQuestionNotices)
  const built = useMemo(() => {
    if (!drawn) return null
    const placed = placeHomeRows(rows, live, folders, folderOf)
    const { homeOfFolder, liveByKey, rowsOfHome } = placed
    const byFolder = new Map(folders.map(f => [f.id, f] as const))
    const waitOf = (s: Slot) => ({ needs: needsOf(s), subagents: subagentApprovals[s.key] ?? 0 })
    const threads = new Map<string, Slot>()
    const marks = new Map<string, BotTreeMark | null>()
    let rowsLeaving = 0
    let treesWaiting = 0
    const waitingThreads = new Set(threadsWaiting)
    for (const [home, list] of rowsOfHome) {
      const folder = byFolder.get(home)
      if (!folder) continue
      const thread = ownerThreadOf(folder, roster, liveByKey) ?? threadOfHome(list, liveByKey)
      if (!thread) continue
      threads.set(home, thread)
      // The waits the thread's pane shows as cards: the same rules its two card mounts read.
      const shownInThread = (s: Slot, kind: NeedsYouKind) => kind === 'approval' ? mateApprovalShown(s, thread.key)
        : kind === 'question' ? mateQuestionShown(s, thread.key, pending, notices) : false
      rowsLeaving += list.filter(s => needsOf(s) !== null).length
      const mark = botTreeMark(buildBotTree(list, liveByKey), waitOf, needsOf(thread), shownInThread)
      marks.set(home, mark)
      if (mark && !waitingThreads.has(thread.key)) treesWaiting += 1
    }
    const homeOf = (folderId: string): string | null => {
      const home = homeOfFolder.get(folderId)
      return home && threads.has(home) ? home : null
    }
    return { placed, homeOf, threads, marks: marks as Marks, rowsLeaving, treesWaiting }
  }, [drawn, rows, live, folders, folderOf, needsOf, subagentApprovals, threadsWaiting, roster, pending, notices])
  // The mark adds or takes a line of the header's height, so it keeps still while
  // the list is frozen, as the group's joins do (`useJoinHold`); the counts do not.
  const held = useRef<Marks | null>(built?.marks ?? null)
  if (!frozen || !built || !held.current) held.current = built?.marks ?? null
  const marks = held.current
  // `pathTo` reads the inputs of the last commit, so it keeps one identity and the
  // off value below stays one object while rows, folders and the folder map change.
  // Its callers (the reveal's effect, the mark's click) run after that commit.
  const inputs = useRef({ built, rows, live, folders, folderOf })
  useLayoutEffect(() => { inputs.current = { built, rows, live, folders, folderOf } }, [built, rows, live, folders, folderOf])
  // Placed on the call while the trees are not drawn, so an undrawn list costs nothing.
  const pathTo = useCallback((s: Slot): string[] => {
    const now = inputs.current
    const { liveByKey, rowsOfFolder } = now.built?.placed ?? placeHomeRows(now.rows, now.live, now.folders, now.folderOf)
    const list = isPeerRow(s) ? undefined : rowsOfFolder.get(now.folderOf[s.key] ?? '')
    return list ? pathIn(buildBotTree(list, liveByKey), s.key) ?? [] : []
  }, [])
  const off = useMemo(() => ({ ...NO_TREES, pathTo }), [pathTo])
  return useMemo(() => {
    if (!built || !marks) return off
    const { placed, homeOf, threads, rowsLeaving, treesWaiting } = built
    return {
      on: true,
      headerOnly,
      byKey: placed.liveByKey,
      homeOf,
      inTree: s => !isPeerRow(s) && homeOf(folderOf[s.key] ?? '') !== null,
      threadOf: home => threads.get(home) ?? null,
      markOf: home => (homeOf(home) === home ? marks.get(home) ?? null : null),
      pathTo,
      holding: marks !== built.marks,
      rowsLeaving,
      treesWaiting,
    }
  }, [built, marks, headerOnly, folderOf, pathTo, off])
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
  /** Unfold every row in `keys`, idempotently. Called with `BotTrees.pathTo` by the
   *  sidebar's reveal (`expandRevealAncestors`) and by the mark when it opens a chat
   *  at its ask (folderBlocks), so the chat's row is in an open body. */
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
