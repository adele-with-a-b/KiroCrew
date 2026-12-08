import { useEffect, useRef, useState } from 'react'
import type { SetURLSearchParams } from 'react-router-dom'

import type { PaneLanding } from '../../components/chatPaneJumps'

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
 * message the thread's pane lands on. Each such link is taken once, then its
 * `msg`/`mid` leave the address, so a reload or a later switch of Bot does not
 * land again; the same link opened again is a new landing. Handed to the pane
 * only while the link's Bot is the one whose thread is open.
 */
export function useThreadLinkLanding({ search, memberParam, activeName, setSearchParams }: ThreadLinkLandingOptions): PaneLanding | undefined {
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
  if (!held || held.member !== activeName) return undefined
  return { ts: held.ts, ...(held.id ? { id: held.id } : {}), seq: held.seq }
}
