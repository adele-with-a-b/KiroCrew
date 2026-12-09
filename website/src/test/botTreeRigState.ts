/**
 * What the Bot tree tests' module mocks serve (ChatSidebar.botTree*.test.tsx): the
 * gateway's folders, config, Bots roster and search results, and the phone-width
 * answer. Imports no app module, so each test file's `vi.mock` factory can load it
 * before the sidebar does. Every test starts from `resetBotTreeRig`.
 */
import { vi } from 'vitest'

type Row = Record<string, unknown>

export const rig = {
  folders: [] as Row[],
  /** The owner's "Show “Needs you” at the top of Sessions": on unless a test says off. */
  config: { dashboard: { needs_you_group: true } } as Row,
  /** `servedAfter` counts the folder lists served after a "Collapse all folders"
   *  write: the refetch that write's settle asks for (`invalidateFoldersWhenIdle`). */
  collapseAll: { calls: 0, servedAfter: 0 },
  /** The Bots roster (`api.members`). */
  roster: [] as Row[],
  /** What the session search ranks (`api.sessionsSearch`). */
  search: [] as Row[],
  mobile: false,
}

export function resetBotTreeRig() {
  rig.folders = []
  rig.config = { dashboard: { needs_you_group: true } }
  rig.collapseAll = { calls: 0, servedAfter: 0 }
  rig.roster = []
  rig.search = []
  rig.mobile = false
}

/** `../api/client`, serving the rig as the gateway would. */
export function apiClientMock() {
  const served: Record<string, (...args: never[]) => unknown> = {
    chatFolders: () => {
      if (rig.collapseAll.calls > 0) rig.collapseAll.servedAfter += 1
      return Promise.resolve(rig.folders)
    },
    kirocrewConfig: () => Promise.resolve(rig.config),
    // As the gateway does, one write closes every folder, so the refetch after it
    // serves them closed rather than painting the old open tree back.
    collapseAllChatFolders: () => {
      rig.collapseAll.calls += 1
      rig.folders = rig.folders.map(f => ({ ...f, collapsed: true }))
      return Promise.resolve({})
    },
    updateChatFolder: (id: string, body: Row) => {
      rig.folders = rig.folders.map(f => (f.id === id ? { ...f, ...body } : f))
      return Promise.resolve(rig.folders.find(f => f.id === id) ?? {})
    },
    members: () => Promise.resolve({ members: rig.roster }),
    sessionsSearch: () => Promise.resolve({ sessions: rig.search }),
  }
  return {
    SEARCH_MIN_CHARS: 2,
    api: new Proxy({} as Record<string, unknown>, {
      get: (_t, prop: string) => served[prop] ?? vi.fn().mockResolvedValue([]),
    }),
  }
}

/** `../hooks/useIsMobile`, answering `rig.mobile`. */
export function isMobileMock() {
  return { MOBILE_BREAKPOINT: 768, useIsMobile: () => rig.mobile }
}

/** `framer-motion`, drawing each `motion.<tag>` as its plain tag, one component per tag. */
export async function framerMotionMock() {
  const React = await import('react')
  const FRAMER_PROPS = new Set([
    'layout', 'layoutId', 'layoutScroll', 'initial', 'animate', 'exit',
    'transition', 'variants', 'whileHover', 'whileTap', 'whileInView',
    'drag', 'dragConstraints', 'dragElastic', 'onAnimationComplete',
  ])
  const make = (tag: string) =>
    React.forwardRef((props: Record<string, unknown>, ref: React.Ref<unknown>) => {
      const clean: Record<string, unknown> = {}
      for (const k of Object.keys(props)) {
        if (k === 'children' || FRAMER_PROPS.has(k)) continue
        clean[k] = props[k]
      }
      return React.createElement(tag, { ...clean, ref }, props.children as React.ReactNode)
    })
  const byTag = new Map<string, ReturnType<typeof make>>()
  const motion = new Proxy({}, {
    get: (_t, tag: string) => {
      if (!byTag.has(tag)) byTag.set(tag, make(tag))
      return byTag.get(tag)
    },
  })
  return {
    motion,
    AnimatePresence: ({ children }: { children?: React.ReactNode }) => React.createElement(React.Fragment, null, children),
    LayoutGroup: ({ children }: { children?: React.ReactNode }) => React.createElement(React.Fragment, null, children),
  }
}
