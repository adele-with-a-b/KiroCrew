/** The slot's open reply ask (`reply_ask` on its slot row, `dashboard/needs_you_aside.py`)
 *  when it sits on the reply `rowId` (`meta.mid`), else null: the gateway's own
 *  per-reply answer to "this reply asks the person something" (an options line or
 *  a question label), which the Needs-you state counts while it is not set aside.
 *  Read by "Not now" under the reply (`NotNowLine`) and by a Bot chat's folded
 *  agent rows ("Asked you" on the row, "Waits on you" on its reply's footer). */
import { useAppSelector } from '../../store'
import type { ReplyAsk } from '../../types'

export function useReplyAskOn(slotKey: string | undefined, rowId: string | undefined): ReplyAsk | null {
  return useAppSelector(st => {
    if (!slotKey || !rowId) return null
    const ask = st.dashboard.slots.find(s => s.key === slotKey)?.reply_ask
    return ask && ask.row_id === rowId ? ask : null
  })
}
