/** The slot's open reply ask (`reply_ask` on its slot row, `dashboard/needs_you_aside.py`)
 *  when it sits on the reply `rowId` (`meta.mid`), else null: the gateway's own
 *  per-reply answer to "this reply asks the person something" (an options line or
 *  a question label), which the Needs-you state counts while it is not set aside.
 *  Read by "Not now" under the reply (`NotNowLine`) and by a Bot chat's folded
 *  agent rows ("Asked you" on the row, "Waits on you" on its reply's footer).
 *
 *  Subscribed to the dashboard store when one is mounted. A host with no store
 *  (the app SDK hands these renderers to hosts outside the dashboard) gets null,
 *  so it draws no ask mark and never throws. */
import { useContext, useSyncExternalStore } from 'react'
import { ReactReduxContext } from 'react-redux'
import type { RootState } from '../../store'
import type { ReplyAsk } from '../../types'

const noSubscribe = () => () => {}

export function useReplyAskOn(slotKey: string | undefined, rowId: string | undefined): ReplyAsk | null {
  const store = useContext(ReactReduxContext)?.store
  return useSyncExternalStore(store ? store.subscribe : noSubscribe, () => {
    if (!store || !slotKey || !rowId) return null
    const ask = (store.getState() as RootState).dashboard.slots.find(s => s.key === slotKey)?.reply_ask
    return ask && ask.row_id === rowId ? ask : null
  })
}
