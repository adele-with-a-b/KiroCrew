/**
 * A Bot's thread takes a go made to it from elsewhere: a status item's row or
 * go, or an installed app's session control in another chat
 * (`lib/statusGo`). The go opened the Members page with that Bot (`page`); once
 * that Bot's thread is the one on screen, its request is handed to the thread's
 * own control the way the chat page hands it (`handOverStatusGo`), so the box
 * opens in the thread as it does in an ordinary chat.
 *
 * The request reaches only the thread the go names: another Bot's thread on
 * screen is never handed it. Until the named thread has been on screen once,
 * another one is the page still on its way there; after, it is the operator
 * leaving, and the go ends. It ends before that too, so it is never taken
 * later, unasked: when the operator picks another Bot once the page has shown
 * the named one, when the Members page goes away, and at the go's own time
 * bound (`THREAD_GO_GIVE_UP_MS`, `lib/statusGo`).
 *
 * @module pages/members/threadStatusGo
 */
import { useEffect, useRef } from 'react'

import { getActiveStatusGo, setActiveStatusGo, useActiveStatusGo, type ActiveStatusGo } from '../../lib/statusGo'
import { handOverStatusGo, openStatusTarget, type OpenAppTarget } from '../chat/useStatusLinks'

/** The Bot a go's page opens (`?member=`), or null for the bare Members page. */
function memberOfPage(page: string): string | null {
  const q = page.indexOf('?')
  return q < 0 ? null : new URLSearchParams(page.slice(q + 1)).get('member')
}

/** Members pages mounted now. A go with a `page` outlives none of them. */
let mounted = 0

/**
 * Hand a go to `slot`, the thread on screen ('' while none is), its request.
 * `member` is the Bot the page has open (its `?member=`), '' while none is.
 */
export function useThreadStatusGo(slot: string, member: string, open: OpenAppTarget = openStatusTarget): void {
  const go = useActiveStatusGo()
  const openRef = useRef(open)
  openRef.current = open
  // The go whose thread was last on screen here: the hand-off replaces the go
  // with its request taken, and this follows it, so a newer go is never it.
  const landed = useRef<ActiveStatusGo | null>(null)
  // The go whose Bot the page has shown: a different Bot after that, before the
  // thread came on screen, is the operator's own pick. After it, the thread
  // leaving the screen says the same (below).
  const shown = useRef<ActiveStatusGo | null>(null)
  useEffect(() => {
    mounted += 1
    return () => {
      mounted -= 1
      // Read once the commit is over: a remount in the same commit (a dev
      // build's double mount) is not the page going away.
      queueMicrotask(() => {
        if (mounted === 0 && getActiveStatusGo()?.page) setActiveStatusGo(null)
      })
    }
  }, [])
  useEffect(() => {
    if (!go || !go.page) return
    const named = memberOfPage(go.page)
    if (named !== null && member && landed.current !== go) {
      if (member === named) shown.current = go
      else if (shown.current === go) {
        setActiveStatusGo(null)
        return
      }
    }
    if (!slot) return
    if (slot !== go.to) {
      if (landed.current === go) setActiveStatusGo(null)
      return
    }
    landed.current = go
    return handOverStatusGo(go, () => openRef.current)
  }, [go, slot, member])
}
