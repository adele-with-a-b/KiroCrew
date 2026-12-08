/** How a Bot's tree draws (./botTree): each row that holds chats with the sidebar's
 *  disclosure arrow left of its title and, at the right end of its title line, how
 *  many chats it holds; its chats in a folder body under it; and the thread's own
 *  row, the root, whose name opens the thread, whose face folds the tree, and whose
 *  mark line says what waits below it and goes where the person can answer. */
import { useContext, useLayoutEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import { Hand } from 'lucide-react'
import { FolderBody } from '../../components/FolderBody'
import { fmtNumber } from '../../i18n/format'
import { i18nT } from '../../i18n/t'
import { needsYouAge } from '../../lib/needsYou'
import { useMinuteClock } from '../chat/command-center/ConductorModeCrewPanel'
import { sessionDisplayTitle } from '../../utils/sessionDisplayTitle'
import type { ChatFolder } from '../../types'
import type { Slot } from './types'
import { markNameOf, type BotTreeMark, type BotTreeNode } from './botTree'
import { DisclosureChevron, FOLDER_BODY_CLS, FOLDER_BODY_OPEN_PADDING } from './chrome'
import { MateFolderFace } from './MateFolderFace'
import { RowStatusContext, withUnreadRow } from './rowStatus'

/** Where the title line sits in a row, measured, so the arrow and the number sit on
 *  it whatever the card above it shows (its agent line, a crewmate's head). */
interface TitleBox { top: number; height: number }
const TITLE_FALLBACK: TitleBox = { top: 6, height: 20 }
/** The arrow's press target, 24px each way, as the sidebar's touch targets are. */
const ARROW_BOX_PX = 24

function useTitleBox() {
  const ref = useRef<HTMLDivElement>(null)
  const [box, setBox] = useState<TitleBox>(TITLE_FALLBACK)
  useLayoutEffect(() => {
    const el = ref.current
    if (!el) return
    const measure = () => {
      const title = el.querySelector<HTMLElement>('[data-session-title]')
      if (!title) return
      const outer = el.getBoundingClientRect()
      const inner = title.getBoundingClientRect()
      if (inner.height === 0) return
      const next = { top: Math.round(inner.top - outer.top), height: Math.round(inner.height) }
      setBox(prev => (prev.top === next.top && prev.height === next.height ? prev : next))
    }
    measure()
    if (typeof ResizeObserver === 'undefined') return
    const observer = new ResizeObserver(measure)
    observer.observe(el)
    return () => observer.disconnect()
  }, [])
  return { ref, box }
}

/** One row of a Bot's tree, the row itself drawn by the lane (`row`). While
 *  `unreadBelow` (folded over an unread chat) the row reads as unread, so it shows
 *  its own unread dot. */
export function BotTreeNodeRow({ slot, count, open, onToggle, row, unreadBelow = false, children }: {
  slot: Slot
  count: number
  open: boolean
  onToggle: (key: string) => void
  row: ReactNode
  unreadBelow?: boolean
  children?: ReactNode
}) {
  const { ref, box } = useTitleBox()
  const status = useContext(RowStatusContext)
  const rolledUp = useMemo(() => withUnreadRow(status, slot.key), [status, slot.key])
  const name = sessionDisplayTitle(slot)
  const hint = open
    ? i18nT('pages.chatSidebar.bot_tree_fold', { name, count })
    : i18nT('pages.chatSidebar.bot_tree_unfold', { name, count })
  return (
    <div data-bot-tree-node={slot.key} data-testid={`bot-tree-node-${slot.key}`}>
      {/* The title keeps clear of the number at its line's end. */}
      <div ref={ref} className={`relative${count > 0 ? ' [&_[data-session-title]]:pr-6' : ''}`}>
        <RowStatusContext.Provider value={unreadBelow ? rolledUp : status}>{row}</RowStatusContext.Provider>
        {count > 0 && (
          <>
            {/* A sibling of the row, never inside it: the row's own click opens the
             *  chat, and only this arrow folds. It sits in the gutter left of the
             *  title, so no text moves. */}
            <button type="button" data-testid={`bot-tree-toggle-${slot.key}`}
              aria-expanded={open} aria-label={hint} title={hint}
              onMouseDown={e => e.stopPropagation()}
              onClick={e => { e.stopPropagation(); onToggle(slot.key) }}
              style={{ top: box.top + box.height / 2 - ARROW_BOX_PX / 2, width: ARROW_BOX_PX, height: ARROW_BOX_PX }}
              className="absolute -left-2.5 z-[2] flex items-center justify-center rounded p-0 border-none bg-transparent text-muted hover:text-text cursor-pointer focus-ring-accent-inset">
              <DisclosureChevron open={open} size={12} />
            </button>
            <span aria-hidden="true" data-testid={`bot-tree-count-${slot.key}`}
              style={{ top: box.top, height: box.height }}
              className="pointer-events-none absolute right-3 flex items-center text-[11px] text-muted tabular-nums">
              {fmtNumber(count)}
            </span>
          </>
        )}
      </div>
      {children}
    </div>
  )
}

/** The rows of one level of a Bot's tree and, under each open row, its own. */
export function renderBotTreeLevel({ nodes, open, onToggle, unread, renderRow, container, hold }: {
  nodes: readonly BotTreeNode[]
  open: ReadonlySet<string>
  onToggle: (key: string) => void
  /** The chats the person has not read: a folded row over one shows the unread dot. */
  unread: ReadonlySet<string>
  /** The lane's own row for `slot`, `next` the row drawn below it at this level. */
  renderRow: (slot: Slot, node: BotTreeNode | undefined, next: Slot | null, navScope: string, container: string) => ReactNode
  /** The hover hold's container for this level, unique per parent. */
  container: string
  hold: (list: Slot[], container: string) => { rows: Slot[]; navScope: string; container: string }
}): ReactNode[] {
  const byKey = new Map(nodes.map(n => [n.slot.key, n] as const))
  const held = hold(nodes.map(n => n.slot), container)
  return held.rows.map((s, i) => {
    const node = byKey.get(s.key)
    const isOpen = !!node && node.count > 0 && open.has(s.key)
    const next = isOpen ? null : held.rows[i + 1] ?? null
    const row = renderRow(s, node, next, held.navScope, held.container)
    const unreadBelow = !isOpen && !!node && node.children.some(function below(c): boolean {
      return unread.has(c.slot.key) || c.children.some(below)
    })
    return (
      <BotTreeNodeRow key={`bot-tree-${s.key}`} slot={s} count={node?.count ?? 0} open={isOpen} onToggle={onToggle} row={row} unreadBelow={unreadBelow}>
        {node && node.children.length > 0 && (
          <FolderBody padding={FOLDER_BODY_OPEN_PADDING} open={isOpen}>
            <div className={FOLDER_BODY_CLS} data-testid={`bot-tree-children-${s.key}`}>
              {renderBotTreeLevel({ nodes: node.children, open, onToggle, unread, renderRow, container: `${container}>${s.key}`, hold })}
            </div>
          </FolderBody>
        )}
      </BotTreeNodeRow>
    )
  })
}

/** The words of a thread's mark line. The row its waits sit under is named without
 *  a lead's title prefix (`markNameOf`). */
export function botTreeMarkText(mark: BotTreeMark): string {
  const name = mark.under ? markNameOf(sessionDisplayTitle(mark.under)) : null
  if (mark.count === 1) {
    return name ? i18nT('pages.chatSidebar.bot_tree_needs_answer_in', { name }) : i18nT('pages.chatSidebar.bot_tree_needs_answer')
  }
  return name
    ? i18nT('pages.chatSidebar.bot_tree_need_answer_count_in', { count: mark.count, name })
    : i18nT('pages.chatSidebar.bot_tree_need_answer_count', { count: mark.count })
}

/** What the mark line's hover hint says: where a press on it goes. "Answer it here"
 *  only when the thread's pane shows every wait counted; else the thread's open label. */
export function botTreeMarkHint(mark: BotTreeMark, thread: Slot): string {
  if (mark.opens.kind === 'chat') {
    return i18nT('pages.chatSidebar.bot_tree_open_at_question', { name: sessionDisplayTitle(mark.opens.slot) })
  }
  return mark.opens.answersHere
    ? i18nT('pages.chatSidebar.bot_tree_answer_here')
    : i18nT('pages.chatSidebar.bot_thread_open', { name: sessionDisplayTitle(thread) })
}

/** Publish the marked root's real height on its folder block as `--bot-root-h`, so
 *  the rows pinned below it (folderBlocks) sit under it; removed with the mark. */
function useRootHeight(marked: boolean) {
  const ref = useRef<HTMLDivElement>(null)
  useLayoutEffect(() => {
    const header = ref.current?.closest<HTMLElement>('.folder-row-sticky')
    const block = header?.closest<HTMLElement>('[data-folder-drop]')
    if (!marked || !header || !block) return
    const measure = () => {
      const height = Math.round(header.getBoundingClientRect().height)
      if (height > 0) block.style.setProperty('--bot-root-h', `${height}px`)
    }
    measure()
    const observer = typeof ResizeObserver === 'undefined' ? null : new ResizeObserver(measure)
    observer?.observe(header)
    return () => {
      observer?.disconnect()
      block.style.removeProperty('--bot-root-h')
    }
  }, [marked])
  return ref
}

/** The thread's row: the Bot's face (its arrow folds the tree, the folder's own
 *  saved fold), the name and number (they open the thread), and, while something
 *  below waits, the mark line under them. `foldable` is false while the row has
 *  nothing to fold (an empty folder, or the "Needs you" filter drawing the row
 *  alone): the face is then no control, as a plain folder's inert row is. */
export function BotThreadHeaderBody({ folder, thread, count, collapsed, foldable, mark, unreadDot, onFold, onOpenThread, onOpenMark }: {
  folder: ChatFolder
  thread: Slot
  count: number
  collapsed: boolean
  foldable: boolean
  mark: BotTreeMark | null
  unreadDot: ReactNode
  onFold: (from: HTMLElement) => void
  onOpenThread: () => void
  onOpenMark: (mark: BotTreeMark) => void
}) {
  const now = useMinuteClock()
  const foldLabel = collapsed
    ? i18nT('pages.chatSidebar.expand_folder_name', { name: folder.name })
    : i18nT('pages.chatSidebar.collapse_folder_name', { name: folder.name })
  const openLabel = i18nT('pages.chatSidebar.bot_thread_open', { name: sessionDisplayTitle(thread) })
  const age = mark ? needsYouAge(mark.oldestTs, now) : ''
  const face = <MateFolderFace folder={folder} open={!collapsed || !foldable} testId={`folder-collapse-${folder.id}`} />
  const rootRef = useRootHeight(mark !== null)
  return (
    <div ref={rootRef} className="flex flex-col flex-1 min-w-0">
      <div className="flex items-center gap-[5px] min-w-0">
        {foldable ? (
          <button type="button" aria-expanded={!collapsed} aria-label={foldLabel} title={foldLabel}
            onClick={e => onFold(e.currentTarget)}
            className="relative shrink-0 flex items-center p-0 border-none bg-transparent text-inherit cursor-pointer">
            {face}
            <span aria-hidden="true" className="bot-thread-face-arrow absolute -right-1.5 -bottom-1 flex rounded-full text-muted">
              <DisclosureChevron open={!collapsed} size={9} />
            </span>
          </button>
        ) : <span className="shrink-0 flex items-center">{face}</span>}
        <button type="button" data-testid={`bot-thread-open-${folder.id}`} aria-label={openLabel} title={openLabel}
          onClick={onOpenThread}
          className="flex items-center gap-[5px] flex-1 min-w-0 p-0 border-none bg-transparent text-left text-inherit cursor-pointer">
          <span className="flex-1 text-[13px] font-medium text-text truncate">{folder.name}</span>
          {unreadDot}
          {/* On the mark's --needs-subtle wash --muted falls under 4.5:1; --text-strong clears it in every palette. */}
          <span className={`text-[11px] ${mark ? 'text-text-strong' : 'text-muted'} tabular-nums shrink-0`}>{fmtNumber(count)}</span>
        </button>
      </div>
      {mark && (
        <button type="button" data-testid={`bot-thread-mark-${folder.id}`} title={botTreeMarkHint(mark, thread)}
          onClick={() => onOpenMark(mark)}
          className="mt-0.5 flex items-start gap-1 w-full p-0 border-none bg-transparent text-left text-[11.5px] font-medium text-needs cursor-pointer whitespace-normal">
          <Hand size={11} aria-hidden="true" className="shrink-0 mt-[3px]" />
          <span className="flex-1 min-w-0 break-words">{botTreeMarkText(mark)}</span>
          {age && <span className="shrink-0 tabular-nums" data-testid={`bot-thread-mark-age-${folder.id}`}>{age}</span>}
        </button>
      )}
    </div>
  )
}
