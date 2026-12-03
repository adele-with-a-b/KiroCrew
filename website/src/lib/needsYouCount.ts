/** The browser tab's attention number, as the owner's "Tab title count" choice
 *  (`dashboard.tab_title_count`, lib/needsYouSettings) names it: by default how
 *  many of the person's chats wait on them (`needsYouOf`); on request how many
 *  chats are unread; or no number at all. Read by the shell's tab title. */
import { createSelector } from '@reduxjs/toolkit'
import type { RootState } from '../store'
import { selectPersonSlots } from '../store/personSlots'
import { selectUnreadByMode } from '../store/dashboardSlice'
import { crewWaitingApprovals } from '../pages/chat/command-center/model'
import { needsYouOf } from './needsYou'
import type { TabTitleCount } from './needsYouSettings'

/** Over the person's own list (`selectPersonSlots`), crew approvals read from
 *  every live row, crew members included. */
export const selectChatsWaitingOnYou = createSelector(
  [(state: RootState) => state.dashboard.slots, selectPersonSlots],
  (all, person) => {
    const crewApprovals = crewWaitingApprovals(all)
    let n = 0
    for (const s of person) if (needsYouOf(s, crewApprovals[s.key] ?? 0)) n += 1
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
