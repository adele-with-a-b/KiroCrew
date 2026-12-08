import { useCallback, useEffect, useRef, useState } from 'react'
import type { SetURLSearchParams } from 'react-router-dom'

import type { PaneLanding } from '../../components/ChatPane'

/** The chat page's message deep-link keys, which a Bot thread's link carries too
 *  (`_link` in `dashboard/needs_you_notes.py`). */
const MSG_PARAM = 'msg'
const MID_PARAM = 'mid'

interface ThreadLinkLandingOptions {
  /** The address's query (`location.search`). */
  search: string
  /** The query key naming the Bot whose thread is open (the page's `MEMBER_PARAM`). */
  memberParam: string
  /** The Bot whose thread is open now. */
  activeName: string
  setSearchParams: SetURLSearchParams
}

/**
 * A Members page link that names a message of a Bot's thread
 * (`/members?member=<Bot>&msg=<ts>&mid=<id>`, a needs-you note's link): the
 * message the thread's pane lands on. The link's `msg`/`mid` leave the address
 * at once, so a reload does not land again. The landing is held here, by the
 * column, and handed to the pane only while the link's Bot is the one whose
 * thread is open. A pane takes it only once that pane's page has landed and
 * reports it through `taken`; it is dropped then, so a pane that mounts again
 * later (another Bot opened, then this one) is handed nothing. A landing no pane
 * took, because its page had not landed, is still handed to the next mount. The
 * same link opened again is a new landing.
 */
export function useThreadLinkLanding({ search, memberParam, activeName, setSearchParams }: ThreadLinkLandingOptions): {
  landAt: PaneLanding | undefined
  taken: (seq: number) => void
} {
  const [held, setHeld] = useState<(PaneLanding & { member: string }) | null>(null)
  const seq = useRef(0)
  useEffect(() => {
    const params = new URLSearchParams(search)
    if (!params.has(MSG_PARAM) && !params.has(MID_PARAM)) return
    const member = params.get(memberParam)
    const ts = params.get(MSG_PARAM)
    const id = params.get(MID_PARAM)
    if (member && ts) {
      seq.current += 1
      setHeld({ member, ts, ...(id ? { id } : {}), seq: seq.current })
    }
    setSearchParams(prev => {
      const next = new URLSearchParams(prev)
      next.delete(MSG_PARAM)
      next.delete(MID_PARAM)
      return next
    }, { replace: true })
  }, [search, memberParam, setSearchParams])
  // Only the landing the pane took is dropped: a newer link held meanwhile stays.
  const taken = useCallback((s: number) => setHeld(h => (h && h.seq === s ? null : h)), [])
  const landAt = held && held.member === activeName
    ? { ts: held.ts, ...(held.id ? { id: held.id } : {}), seq: held.seq }
    : undefined
  return { landAt, taken }
}
