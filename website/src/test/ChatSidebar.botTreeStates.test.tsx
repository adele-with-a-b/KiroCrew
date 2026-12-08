/**
 * When a Bot's folder is its tree, and how the tree keeps every chat in it within
 * reach: a home whose thread is not found stays the flat folder; while no tree is
 * drawn the trees' answer stays one object and its path reads the latest list; a reveal or the
 * mark's own road unfolds the rows above its chat; a folded row says an unread
 * chat is below it; the mark keeps still under the pointer; the pinned rows
 * below a marked root sit under its real height; a marked root's count reads on
 * the mark's wash; and a pinned header, the root's
 * or a plain folder's, stands the dock's shelf solid above it.
 */
import { readFileSync } from 'node:fs'
import { dirname, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import { describe, it, expect, vi } from 'vitest'
import { act, fireEvent, waitFor, within } from '@testing-library/react'
import { rig } from './botTreeRigState'

vi.mock('framer-motion', async () => (await import('./botTreeRigState')).framerMotionMock())
vi.mock('../components/ProjectPicker', () => ({ default: () => null }))
vi.mock('../pages/chat/ChatSettings', () => ({
  loadChatConfig: () => ({ tagColumnsEnabled: false, confirmCloseSession: false }),
  saveChatConfig: vi.fn(),
}))
vi.mock('../api/client', async () => (await import('./botTreeRigState')).apiClientMock())
vi.mock('../hooks/useIsMobile', async () => (await import('./botTreeRigState')).isMobileMock())

Object.defineProperty(window, 'matchMedia', {
  writable: true,
  value: vi.fn().mockImplementation((q: string) => ({
    matches: false, media: q, onchange: null,
    addListener: vi.fn(), removeListener: vi.fn(),
    addEventListener: vi.fn(), removeEventListener: vi.fn(), dispatchEvent: vi.fn(),
  })),
})

import {
  BOT, GARDEN, HOME, WREN_ROSTER_ROW, at, botChat, chipOf, faceOf, folders, groupKeys, hover, isLoud, leave, markOf, nodeOf,
  ready, renderSidebar, rowOf, rowsOf, scene, setUpBotTreeRig, shown, thread, toggleOf,
} from './botTreeRig'
import { renderHookWithProviders } from './helpers'
import { useBotTrees } from '../pages/chat-sidebar/botTree'
import type { Slot } from '../pages/chat-sidebar/types'
import { requestSlotReveal } from '../store/chatSlice'
import type { ChatFolder, ChatSlot } from '../types'

setUpBotTreeRig()

const groupOff = () => { rig.config = { dashboard: { needs_you_group: false } } }
const unreadDot = (c: HTMLElement, key: string) => within(rowOf(c, key)!).queryByTestId('session-unread-dot')

describe('a Bot home is a tree only while its thread is found', () => {
  // The thread is closed: no live member thread for the folder's chats to name.
  const noThread = (waits: Record<string, Record<string, unknown>>) => scene(waits).filter(s => s.key !== BOT)
  const waits = { 'parser-helper': { needs_input: true }, 'atlas-docs': { needs_input: true } }

  it('draws a home with no live thread as the flat folder: its waiting chats loud and lifted into the group', async () => {
    const { container } = renderSidebar(noThread(waits))
    await ready(container)
    expect(container.querySelector(`[data-testid="bot-tree-node-lead-atlas"]`)).toBeNull()
    expect(container.querySelector(`[data-testid="bot-thread-open-${HOME}"]`)).toBeNull()
    expect([...groupKeys(container)].sort()).toEqual(['atlas-docs', 'parser-helper'])
    for (const key of ['parser-helper', 'atlas-docs']) {
      expect(rowsOf(container, key), key).toHaveLength(1)
      expect(isLoud(container, key), key).toBe(true)
    }
  })

  it('counts each waiting chat of a home with no live thread on the chip, as any folder\'s', async () => {
    groupOff()
    const { container } = renderSidebar(noThread(waits))
    await ready(container)
    await waitFor(() => expect(chipOf(container)?.textContent).toBe('Needs you2'))
    expect(isLoud(container, 'parser-helper')).toBe(true)
  })

  // The thread is live, but the folder's only chat is one the person made: it names no thread.
  const onlyMine = () => [thread(), botChat('mine', 'My own note', 25, null, { needs_input: true })] as unknown as ChatSlot[]

  it('draws a home whose only chat is one the person made as the flat folder, its wait loud, lifted and counted', async () => {
    const { container } = renderSidebar(onlyMine())
    await ready(container, 'mine')
    expect(nodeOf(container, 'mine')).toBeNull()
    expect(container.querySelector(`[data-testid="bot-thread-open-${HOME}"]`)).toBeNull()
    expect(groupKeys(container)).toEqual(['mine'])
    expect(isLoud(container, 'mine')).toBe(true)
  })

  it('counts the only chat of such a home on the chip', async () => {
    groupOff()
    const { container } = renderSidebar(onlyMine())
    await ready(container, 'mine')
    await waitFor(() => expect(chipOf(container)?.textContent).toBe('Needs you1'))
    expect(isLoud(container, 'mine')).toBe(true)
  })

  it('finds the thread from the Bot that owns the folder when no chat names it', async () => {
    rig.roster = [WREN_ROSTER_ROW]
    const { container } = renderSidebar(onlyMine())
    await waitFor(() => expect(container.querySelector(`[data-testid="bot-thread-open-${HOME}"]`)).not.toBeNull())
    expect(nodeOf(container, 'mine')).not.toBeNull()
    expect(markOf(container)?.textContent).toContain('Needs your answer')
    expect(isLoud(container, 'mine')).toBe(false)
    expect(groupKeys(container)).toEqual([])
  })
})

describe('the trees are off where the list keeps its own shape', () => {
  it('draws the Bot folder flat at phone width', async () => {
    rig.mobile = true
    const { container } = renderSidebar(scene())
    await ready(container)
    expect(container.querySelector('[data-testid^="bot-tree-node-"]')).toBeNull()
    expect(shown(rowOf(container, 'parser-helper'))).toBe(true)
  })

  it('draws the Bot folder flat while a search ranks the list', async () => {
    rig.search = [{ key: 'atlas-build', title: 'Atlas: build the parser' }, { key: 'lead-atlas', title: 'Lead: Atlas' }]
    const view = renderSidebar(scene())
    await ready(view.container)
    expect(nodeOf(view.container, 'atlas-build')).not.toBeNull()
    fireEvent.change(view.getByPlaceholderText('Search sessions…'), { target: { value: 'Atlas' } })
    await waitFor(() => expect(view.container.querySelector('[data-testid^="bot-tree-node-"]')).toBeNull())
    expect(shown(rowOf(view.container, 'atlas-build'))).toBe(true)
  })
})

describe('while no tree is drawn the trees are one unchanging answer', () => {
  const NO_WAITS: readonly string[] = []
  const NO_APPROVALS: Readonly<Record<string, number>> = {}
  const noNeeds = () => null
  const asSlots = (rows: ChatSlot[]) => rows as unknown as Slot[]
  const filed = (rows: ChatSlot[]) =>
    Object.fromEntries(asSlots(rows).flatMap(s => (s.folder_id ? [[s.key, s.folder_id]] : []))) as Record<string, string>
  const homeFolders = () => folders() as unknown as ChatFolder[]
  /** The same two folders with the Bot's home a plain folder. */
  const plainFolders = () => homeFolders().map(f => ({ ...f, mate_home: false }))
  /** A chat Parser: grammar check opened, two rows below the lead. */
  const late = botChat('parser-late', 'Parser: late pass', 4, 'parser-helper') as unknown as Slot
  const withLate = () => [...scene(), late] as unknown as ChatSlot[]
  const mount = (on: boolean, rows: ChatSlot[], list: ChatFolder[]) => {
    let input = {
      on, headerOnly: false, rows: asSlots(rows), live: asSlots(rows), folders: list as readonly ChatFolder[],
      folderOf: filed(rows), needsOf: noNeeds, subagentApprovals: NO_APPROVALS, threadsWaiting: NO_WAITS, frozen: false,
    }
    const view = renderHookWithProviders(() => useBotTrees(input))
    const change = (next: Partial<typeof input>) => { input = { ...input, ...next }; view.rerender() }
    return { result: view.result, change }
  }

  it('keeps the off value one object across changes of rows, live rows, folders and the folder map with no Bot home', () => {
    const { result, change } = mount(true, scene(), plainFolders())
    const off = result.current
    expect(off.on).toBe(false)
    change({ rows: asSlots(withLate()), live: asSlots(withLate()) })
    expect(result.current).toBe(off)
    change({ folders: plainFolders().map(f => ({ ...f, name: `${f.name} 2` })) })
    expect(result.current).toBe(off)
    change({ folderOf: { ...filed(withLate()), 'parser-late': GARDEN } })
    expect(result.current).toBe(off)
    expect(off.pathTo(late)).toEqual([])
  })

  it('keeps the off value one object while the lane draws no tree, its path read from the rows and folders of the call', () => {
    const { result, change } = mount(false, scene(), homeFolders())
    const off = result.current
    expect(off.on).toBe(false)
    expect(off.pathTo(late)).toEqual([])
    change({ rows: asSlots(withLate()), live: asSlots(withLate()), folderOf: filed(withLate()) })
    expect(result.current).toBe(off)
    expect(off.pathTo(late)).toEqual(['lead-atlas', 'atlas-build', 'parser-helper'])
    change({ folders: plainFolders() })
    expect(result.current).toBe(off)
    expect(off.pathTo(late)).toEqual([])
  })
})

describe('a chat below folded rows is reached', () => {
  it('unfolds every row above a chat the sidebar is asked to reveal', async () => {
    const { container, store } = renderSidebar(scene())
    await ready(container)
    expect(shown(rowOf(container, 'parser-helper'))).toBe(false)
    act(() => { store.dispatch(requestSlotReveal('parser-helper')) })
    await waitFor(() => expect(toggleOf(container, 'atlas-build')?.getAttribute('aria-expanded')).toBe('true'))
    expect(toggleOf(container, 'lead-atlas')?.getAttribute('aria-expanded')).toBe('true')
    expect(shown(rowOf(container, 'parser-helper'))).toBe(true)
    expect(rowOf(container, 'parser-helper')!.closest('[inert]')).toBeNull()
    // Nothing else unfolds.
    expect(toggleOf(container, 'lead-harbor')?.getAttribute('aria-expanded')).toBe('false')
  })

  it('unfolds every row above the chat the mark opens at its ask', async () => {
    const options = { has_options: true, options: ['Ship it', 'Hold it'], options_ts: at(4) }
    const { container, onSelectSlot } = renderSidebar(scene({ 'parser-helper': options }))
    await ready(container)
    const mark = markOf(container)!
    expect(mark.getAttribute('title')).toBe('Open Parser: grammar check at the question')
    fireEvent.click(mark)
    expect(onSelectSlot).toHaveBeenCalledWith('parser-helper')
    await waitFor(() => expect(toggleOf(container, 'atlas-build')?.getAttribute('aria-expanded')).toBe('true'))
    expect(toggleOf(container, 'lead-atlas')?.getAttribute('aria-expanded')).toBe('true')
    expect(shown(rowOf(container, 'parser-helper'))).toBe(true)
    expect(rowOf(container, 'parser-helper')!.closest('[inert]')).toBeNull()
  })

  it('unfolds every row above a revealed chat that the typed search does not match, while the search draws the folder flat', async () => {
    rig.search = [{ key: 'garden-plan', title: 'Garden planner' }]
    const view = renderSidebar(scene())
    await ready(view.container)
    fireEvent.change(view.getByPlaceholderText('Search sessions…'), { target: { value: 'planner' } })
    // The server has ranked the list: the trees are off, not only filtered out of sight.
    await waitFor(() => expect(view.getByTestId('sidebar-search-count').textContent).toBe('1 match, best first'))
    expect(view.container.querySelector('[data-testid^="bot-tree-node-"]')).toBeNull()
    act(() => { view.store.dispatch(requestSlotReveal('parser-helper')) })
    await waitFor(() => expect(toggleOf(view.container, 'atlas-build')?.getAttribute('aria-expanded')).toBe('true'))
    expect(toggleOf(view.container, 'lead-atlas')?.getAttribute('aria-expanded')).toBe('true')
    expect(shown(rowOf(view.container, 'parser-helper'))).toBe(true)
    expect(rowOf(view.container, 'parser-helper')!.closest('[inert]')).toBeNull()
  })

  it('opens a folded root when the mark opens a chat below it at its ask', async () => {
    const options = { has_options: true, options: ['Ship it', 'Hold it'], options_ts: at(4) }
    const { container, onSelectSlot } = renderSidebar(scene({ 'parser-helper': options }), { folders: folders(true) })
    await ready(container)
    expect(faceOf(container)?.getAttribute('aria-expanded')).toBe('false')
    fireEvent.click(markOf(container)!)
    expect(onSelectSlot).toHaveBeenCalledWith('parser-helper')
    await waitFor(() => expect(faceOf(container)?.getAttribute('aria-expanded')).toBe('true'))
    await waitFor(() => expect(shown(rowOf(container, 'parser-helper'))).toBe(true))
    expect(rowOf(container, 'parser-helper')!.closest('[inert]')).toBeNull()
  })

  it('puts the unread dot on a folded row with an unread chat below it, and only while it is folded', async () => {
    const { container } = renderSidebar(scene(), { unread: ['parser-helper'] })
    await ready(container)
    // As first seen: the root open, Lead: Atlas folded over the unread chat two levels down.
    const dot = unreadDot(container, 'lead-atlas')
    expect(dot).not.toBeNull()
    expect(dot!.getAttribute('aria-label')).toBe('Agent finished — your turn')
    expect(unreadDot(container, 'lead-harbor')).toBeNull()
    // Unfolded, the lead shows only its own state; the row still folded over the chat says it.
    fireEvent.click(toggleOf(container, 'lead-atlas')!)
    await waitFor(() => expect(unreadDot(container, 'lead-atlas')).toBeNull())
    expect(unreadDot(container, 'atlas-build')).not.toBeNull()
    fireEvent.click(toggleOf(container, 'atlas-build')!)
    await waitFor(() => expect(unreadDot(container, 'atlas-build')).toBeNull())
    expect(unreadDot(container, 'parser-helper')).not.toBeNull()
  })

  it('hides the folded row\'s unread dot with the owner\'s setting that hides every unread dot', async () => {
    rig.config = { dashboard: { needs_you_group: true, show_unread_dot: false } }
    const { container } = renderSidebar(scene(), { unread: ['parser-helper'] })
    await ready(container)
    await waitFor(() => expect(container.querySelector('[data-testid="session-unread-dot"]')).toBeNull())
    expect(unreadDot(container, 'lead-atlas')).toBeNull()
  })
})

describe('the mark keeps still while the pointer is on the list', () => {
  it('holds back a mark that appears under the pointer, the chip counting it at once', async () => {
    groupOff()
    const view = renderSidebar(scene())
    await ready(view.container)
    expect(markOf(view.container)).toBeNull()
    hover(view.container, 'lead-harbor')
    view.rerenderSlots(scene({ 'parser-helper': { needs_input: true } }))
    await waitFor(() => expect(chipOf(view.container)?.textContent).toBe('Needs you1'))
    expect(markOf(view.container)).toBeNull()
    leave(view.container)
    await waitFor(() => expect(markOf(view.container)?.textContent).toContain('Needs your answer · in Atlas'))
  })

  it('keeps a shown mark under the pointer after its wait ends, until the pointer leaves', async () => {
    groupOff()
    const view = renderSidebar(scene({ 'parser-helper': { needs_input: true } }))
    await ready(view.container)
    await waitFor(() => expect(markOf(view.container)).not.toBeNull())
    hover(view.container, 'lead-harbor')
    view.rerenderSlots(scene())
    await waitFor(() => expect(chipOf(view.container)).toBeNull())
    expect(markOf(view.container)).not.toBeNull()
    expect(markOf(view.container)!.textContent).toContain('Needs your answer · in Atlas')
    leave(view.container)
    await waitFor(() => expect(markOf(view.container)).toBeNull())
  })
})

describe('the rows pinned under a marked root sit below its real height', () => {
  const SUB = 'f-wren-notes'
  const withSub = (collapsed = false) => [...folders(collapsed), { id: SUB, name: 'Notes', order: 0, parent_id: HOME, collapsed: false }]
  const withSubChat = (waits: Record<string, Record<string, unknown>> = {}) =>
    [...scene(waits), botChat('sub-note', 'Notes: the outline', 30, null, { folder_id: SUB })] as unknown as ChatSlot[]
  const blockOf = (c: HTMLElement, id: string) => c.querySelector<HTMLElement>(`[data-folder-drop="${id}"]`)!
  const headerOf = (c: HTMLElement, id: string) => c.querySelector<HTMLElement>(`[data-folder-row="${id}"]`)!
  /** No layout engine here: the marked root measures 52px tall, every other box 0. */
  const measureRoot = () => vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockImplementation(function (this: HTMLElement) {
    const height = this.classList.contains('bot-thread-marked') ? 52 : 0
    return { x: 0, y: 0, top: 0, left: 0, width: 200, height, right: 200, bottom: height, toJSON: () => ({}) } as DOMRect
  })

  it('publishes the marked root\'s height on its block, and the pinned rows below it read it', async () => {
    const spy = measureRoot()
    try {
      const { container } = renderSidebar(withSubChat({ 'parser-helper': { needs_input: true } }), { folders: withSub() })
      await ready(container, 'sub-note')
      await waitFor(() => expect(blockOf(container, HOME).style.getPropertyValue('--bot-root-h')).toBe('52px'))
      expect(blockOf(container, HOME).style.getPropertyValue('--folder-pin-stack')).toContain('var(--bot-root-h')
      expect(blockOf(container, SUB).style.getPropertyValue('--folder-pin-stack')).toContain('var(--bot-root-h')
      expect(headerOf(container, SUB).style.getPropertyValue('--bot-pin-top')).toContain('var(--bot-root-h')
      // A plain folder keeps the one-row stack.
      expect(blockOf(container, GARDEN).style.getPropertyValue('--folder-pin-stack')).toBe('calc(var(--folder-row-sticky-h) * 1)')
    } finally { spy.mockRestore() }
  })

  it('keeps the one-row offsets in a home with no mark', async () => {
    const spy = measureRoot()
    try {
      const { container } = renderSidebar(withSubChat(), { folders: withSub() })
      await ready(container, 'sub-note')
      expect(markOf(container)).toBeNull()
      expect(blockOf(container, HOME).style.getPropertyValue('--bot-root-h')).toBe('')
      expect(blockOf(container, HOME).style.getPropertyValue('--folder-pin-stack')).toBe('calc(var(--folder-row-sticky-h) * 1)')
      expect(blockOf(container, SUB).style.getPropertyValue('--folder-pin-stack')).toBe('calc(var(--folder-row-sticky-h) * 2)')
      expect(headerOf(container, SUB).style.getPropertyValue('--bot-pin-top')).toBe('')
    } finally { spy.mockRestore() }
  })
})

describe('the root\'s chat count reads on the mark\'s wash', () => {
  const countOf = (c: HTMLElement) =>
    c.querySelector<HTMLElement>(`[data-testid="bot-thread-open-${HOME}"]`)?.querySelector<HTMLElement>('.tabular-nums') ?? null

  it('inks a marked root\'s count in text-text-strong and keeps an unmarked root\'s count text-muted', async () => {
    // --muted on the --needs-subtle wash reads 4.31:1 in kiro-dark; --text-strong
    // clears 4.5:1 on that wash in every built-in palette.
    const marked = renderSidebar(scene({ 'parser-helper': { needs_input: true } }))
    await ready(marked.container)
    await waitFor(() => expect(markOf(marked.container)).not.toBeNull())
    expect(marked.container.querySelector(`[data-folder-row="${HOME}"]`)!.classList.contains('bot-thread-marked')).toBe(true)
    expect(countOf(marked.container)!.classList.contains('text-text-strong')).toBe(true)
    expect(countOf(marked.container)!.classList.contains('text-muted')).toBe(false)
    marked.unmount()

    const plain = renderSidebar(scene())
    await ready(plain.container)
    expect(markOf(plain.container)).toBeNull()
    expect(countOf(plain.container)!.classList.contains('text-muted')).toBe(true)
    expect(countOf(plain.container)!.classList.contains('text-text-strong')).toBe(false)
  })
})

describe('a folder header pinned under the dock stands the dock\'s shelf solid above it', () => {
  const blockOf = (c: HTMLElement, id: string) => c.querySelector<HTMLElement>(`[data-folder-drop="${id}"]`)!
  const headerOf = (c: HTMLElement, id: string) => c.querySelector<HTMLElement>(`[data-folder-row="${id}"]`)!

  it('marks a top-level header stuck only while its block has scrolled past it, a plain folder\'s and the Bot root alike', async () => {
    // No layout engine here: each box sits where the test puts it, 32px tall.
    const tops = new Map<Element, number>()
    const spy = vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockImplementation(function (this: HTMLElement) {
      const top = tops.get(this) ?? 0
      return { x: 0, y: top, top, left: 0, width: 200, height: 32, right: 200, bottom: top + 32, toJSON: () => ({}) } as DOMRect
    })
    try {
      const { container } = renderSidebar(scene())
      await ready(container)
      for (const id of [GARDEN, HOME]) {
        const settle = async (blockTop: number, headerTop: number, stuck: boolean) => {
          tops.set(blockOf(container, id), blockTop).set(headerOf(container, id), headerTop)
          fireEvent.scroll(container)
          await waitFor(() => expect(headerOf(container, id).hasAttribute('data-stuck'), id).toBe(stuck))
        }
        // Pinned: the header rides the dock's edge, its block's top scrolled above it.
        await settle(-200, 60, true)
        // At its block's top again.
        await settle(60, 60, false)
        // Pushed off the top of the list by its block's end.
        await settle(-400, -40, false)
      }
    } finally { spy.mockRestore() }
  })

  it('keeps the shelf\'s fade where no header is stuck, and stands the shelf solid while one is', () => {
    const css = readFileSync(resolve(dirname(fileURLToPath(import.meta.url)), '../styles/sidebar-and-side-panel.css'), 'utf-8')
    expect(css).toContain(':where(.sidebar) .list-dock-shelf{background:linear-gradient(to bottom,transparent,var(--folder-row-sticky-bg,var(--bg-elevated)) 8px)}')
    expect(css).toContain(':where([data-theme="kiro-light"] .sidebar-inner) .list-dock-shelf{background:linear-gradient(to bottom,transparent,var(--folder-row-sticky-bg,var(--panel)) 8px)}')
    expect(css).toContain(':where(.sidebar:has(.folder-row-sticky[data-stuck])) .list-dock-shelf{background:var(--folder-row-sticky-bg,var(--bg-elevated))}')
    expect(css).toContain(':where([data-theme="kiro-light"] .sidebar-inner:has(.folder-row-sticky[data-stuck])) .list-dock-shelf{background:var(--folder-row-sticky-bg,var(--panel))}')
  })
})
