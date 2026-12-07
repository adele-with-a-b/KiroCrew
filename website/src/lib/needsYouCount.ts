/** How many chats wait on the person, for every number that says so: the
 *  browser tab's attention number, as the owner's "Tab title count" choice
 *  (`dashboard.tab_title_count`, lib/needsYouSettings) names it (by default how
 *  many of the person's chats wait on them, `needsYouOf`; on request how many
 *  chats are unread; or no number at all), and the Sessions list's "Needs you"
 *  numbers, which add the Bot threads that wait (`selectBotThreadsWaitingOnYou`). */
import { createSelector } from '@reduxjs/toolkit'
import type { RootState } from '../store'
import { selectPersonSlots } from '../store/personSlots'
import { selectUnreadByMode } from '../store/dashboardSlice'
import { crewWaitingApprovals } from '../pages/chat/command-center/model'
import { liveMateThreads } from './crewMode'
import { needsYouOf } from './needsYou'
import type { TabTitleCount } from './needsYouSettings'

/** The keys of the live Bot threads whose own row waits on the person
 *  (`needsYouOf`). A Bot's thread is no row of the Sessions list (it lives on the
 *  Bots page, `isChatPageSurface`), so every number of chats that wait on the
 *  person reads them here and counts each once. A session a Bot dispatched is not
 *  one of them: it counts as its own chat only where the person's list shows its
 *  row (Show Bot sessions in Sessions), and is never added to its Bot's thread. */
export const selectBotThreadsWaitingOnYou = createSelector(
  [(state: RootState) => state.dashboard.slots],
  (all): readonly string[] => {
    const threads = liveMateThreads(all)
    return all.filter(s => threads.has(s.key) && needsYouOf(s) !== null).map(s => s.key)
  },
)

/** Over the person's own list (`selectPersonSlots`), crew approvals read from
 *  every live row, crew members included; its Bot threads as the reader above
 *  counts them. */
export const selectChatsWaitingOnYou = createSelector(
  [(state: RootState) => state.dashboard.slots, selectPersonSlots, selectBotThreadsWaitingOnYou],
  (all, person, botThreads) => {
    const crewApprovals = crewWaitingApprovals(all)
    const counted = new Set(botThreads)
    let n = counted.size
    for (const s of person) if (!counted.has(s.key) && needsYouOf(s, crewApprovals[s.key] ?? 0)) n += 1
    return n
  },
)

/** The unread chats: the chat page's own unread count, the number the Chats
 *  rail item's badge shows. */
export const selectUnreadChats = selectUnreadByMode('')

/** The tab's number for the owner's choice; 0 draws none. */
export function tabTitleNumber(mode: TabTitleCount, waitingOnYou: number, unreadChats: number): number {
  if (mode === 'off') return 0
  return mode === 'unread' ? unreadChats : waitingOnYou
}
