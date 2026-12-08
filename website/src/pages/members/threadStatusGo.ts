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
 * leaving, and the go ends.
 *
 * @module pages/members/threadStatusGo
 */
import { useEffect, useRef } from 'react'

import { setActiveStatusGo, useActiveStatusGo, type ActiveStatusGo } from '../../lib/statusGo'
import { handOverStatusGo, openStatusTarget, type OpenAppTarget } from '../chat/useStatusLinks'

/** Hand a go to `slot`, the thread on screen ('' while none is), its request. */
export function useThreadStatusGo(slot: string, open: OpenAppTarget = openStatusTarget): void {
  const go = useActiveStatusGo()
  const openRef = useRef(open)
  openRef.current = open
  // The go whose thread was last on screen here: the hand-off replaces the go
  // with its request taken, and this follows it, so a newer go is never it.
  const landed = useRef<ActiveStatusGo | null>(null)
  useEffect(() => {
    if (!go || !go.page || !slot) return
    if (slot !== go.to) {
      if (landed.current === go) setActiveStatusGo(null)
      return
    }
    landed.current = go
    return handOverStatusGo(go, () => openRef.current)
  }, [go, slot])
}
