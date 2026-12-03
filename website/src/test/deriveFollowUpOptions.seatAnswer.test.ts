/**
 * A seat's answer copied into its front offers its choices on the front's chip
 * bar, as a reply does. Only the newest one: a newer owner line, a newer copy
 * without choices or a pointer line (the seat now waits on a card, an approval
 * or an error) closes them, and an older copy never reaches past a newer row.
 */
import { describe, it, expect } from 'vitest'
import type { ChatMessage } from '../types'
import { deriveFollowUpOptions } from '../app-sdk/protocol'

const SEAT = 'chat-2-a1b2c3'
const owner = (content: string): ChatMessage => ({ role: 'user', content, cls: 'msg msg-u' })
const assistant = (content: string): ChatMessage => ({ role: 'assistant', content, cls: 'msg msg-a' })
// The delivery notice the gateway writes when the owner's line goes to the seat: no kind.
const sentTo = (): ChatMessage =>
  ({ role: 'notice', content: 'Sent to the chat "Release board". A turn started there for it.', cls: 'msg msg-info' })
const copied = (content: string, mid: string): ChatMessage =>
  ({ role: 'notice', content, cls: 'msg msg-info', meta: { kind: 'seat_answer', seat: SEAT, mid } })
const pointer = (): ChatMessage =>
  ({ role: 'notice', content: 'The chat "Release board" waits on a tool approval.', cls: 'msg msg-info', meta: { kind: 'seat_pointer', seat: SEAT } })

const ASKS = 'Shall I send it?\n[OPTIONS: Send Task 3 today | Remove the empty rows first]'
const base = (): ChatMessage[] => [owner('Is the export ready?'), sentTo(), copied(ASKS, 'm-1')]

describe('chips from a copied seat answer', () => {
  it('the newest copied answer with choices offers them, keyed on its row', () => {
    expect(deriveFollowUpOptions(base(), false)).toEqual({
      followUpOptions: ['Send Task 3 today', 'Remove the empty rows first'],
      followUpSourceKey: 'm-1',
      followUpMulti: true,
    })
  })

  it('a single-choice marker keeps its select mode', () => {
    const rows = [owner('Which task?'), sentTo(), copied('Which one?\n[OPTION: Task 3 | Task 4]', 'm-1')]
    expect(deriveFollowUpOptions(rows, false).followUpMulti).toBe(false)
  })

  it('a newer copied answer with choices offers its own, never the older one\'s', () => {
    const rows = [...base(), copied('Which file?\n[OPTIONS: A new file | The same file]', 'm-2')]
    expect(deriveFollowUpOptions(rows, false).followUpOptions).toEqual(['A new file', 'The same file'])
    expect(deriveFollowUpOptions(rows, false).followUpSourceKey).toBe('m-2')
  })

  it.each([
    ['a newer copied answer without choices', copied('Sent. Task 3 is out.', 'm-2')],
    ['a pointer line', pointer()],
    ['an owner line', owner('Send Task 3 today')],
  ])('the older copy offers nothing behind %s', (_name, newer) => {
    // Offered first, so this fails where a copy offers nothing at all.
    expect(deriveFollowUpOptions(base(), false).followUpOptions).toHaveLength(2)
    const after = deriveFollowUpOptions([...base(), newer], false)
    expect(after.followUpOptions).toEqual([])
    expect(after.followUpSourceKey).toBeNull()
  })

  it('offers nothing while a turn streams or a question card is pending', () => {
    expect(deriveFollowUpOptions(base(), true).followUpOptions).toEqual([])
    expect(deriveFollowUpOptions(base(), false, true).followUpOptions).toEqual([])
  })
})

describe('other notices behave as before', () => {
  it('a notice without a kind stays transparent to the scan', () => {
    const rows = [owner('Is it ready?'), assistant(ASKS), sentTo()]
    expect(deriveFollowUpOptions(rows, false).followUpOptions).toEqual(['Send Task 3 today', 'Remove the empty rows first'])
  })

  it('a pointer line leaves the chips of the front\'s own reply above it', () => {
    const rows = [owner('Is it ready?'), assistant(ASKS), pointer()]
    expect(deriveFollowUpOptions(rows, false).followUpOptions).toEqual(['Send Task 3 today', 'Remove the empty rows first'])
  })

  it('a notice without a kind offers no chips of its own, even with a marker in it', () => {
    const rows: ChatMessage[] = [owner('Is it ready?'), { role: 'notice', content: ASKS, cls: 'msg msg-info' }]
    expect(deriveFollowUpOptions(rows, false).followUpOptions).toEqual([])
  })
})
