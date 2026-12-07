/**
 * "Hide" on a fold line of the "Only my messages" view closes what opening it
 * opened: a turn's lines open together from the line that holds its prompt,
 * and close together from any of them (`useOwnTurnsView`'s `toggleFold`, over
 * the real fold and the real line).
 */
import { useMemo } from 'react'
import { afterEach, beforeEach, describe, expect, it } from 'vitest'
import { fireEvent, render, screen } from '@testing-library/react'

import type { ChatMessage } from '../../../types'
import { groupDisplayItems } from '../groupDisplayItems'
import { createOwnTurnsFolder } from '../ownTurnsFold'
import OwnTurnsFoldLine from '../OwnTurnsFoldLine'
import type { DisplayItem, TurnItem } from '../types'
import { useOwnTurnsView } from './useOwnTurnsView'

let clock = 0
const row = (role: string, content: string, meta?: Record<string, unknown>): ChatMessage =>
  ({ role, content, cls: '', ts: `t${++clock}`, ...(meta ? { meta } : {}) } as ChatMessage)
const typed = (content: string) => row('user', content, { human: true })
const ended = (content: string) => row('assistant', content, { turn_stats: { elapsed_ms: 1200 } })
const msgKey = (m: ChatMessage) => m.ts as string

const texts = (item: DisplayItem | TurnItem): string[] =>
  item.kind === 'single' ? [String(item.msg.content)] : item.kind === 'group' ? item.msgs.map(m => String(m.content)) : item.items.flatMap(texts)

/** A chat with the switch on: the real fold, its lines, and each drawn row's text. */
function Chat({ messages }: { messages: ChatMessage[] }) {
  const view = useOwnTurnsView({ activeSlot: 'chat-a', messages, shown: true, slot: null })
  const folder = useMemo(() => createOwnTurnsFolder(), [])
  const items = groupDisplayItems(messages).turns
  const rows = view.rows ? folder(items, messages, { openIds: view.rows.openIds, msgKey, needs: null }) : items
  return (
    <div>
      {rows.flatMap((item, i) => (item.kind === 'turn' && item.ownFold
        ? [<div key={item.ownFold.id} data-line><OwnTurnsFoldLine fold={item.ownFold} onToggle={view.toggleFold} /></div>]
        : texts(item).map((text, k) => <p key={`${i}-${k}`} data-line>{text}</p>)))}
    </div>
  )
}

// Turn A, nobody typed, holds a reply with a label: its prompt and first
// steps fold in one line, the steps after the label in a second. Turn B,
// nobody typed either, folds in a third line of its own.
const messages = [
  typed('hello'), row('assistant', 'hi'),
  row('nudge', 'check in A'), row('assistant', 'looking at A'), row('assistant', '[R1] part one of A is done'), row('tool', 'ran A'), ended('A is done'),
  row('nudge', 'check in B'), row('tool', 'ran B'), ended('B is done'),
  typed('next'),
]
const SHOW = "1 turn you didn't start·Show"
const HIDE = "1 turn you didn't start·Hide"
const CLOSED = ['hello', 'hi', SHOW, '[R1] part one of A is done', SHOW, 'A is done', SHOW, 'B is done', 'next']

const drawn = () => [...document.querySelectorAll('[data-line]')].map(el => el.textContent)
const press = (line: number) => fireEvent.click(screen.getAllByTestId('own-turns-fold')[line])

beforeEach(() => localStorage.setItem('mc-own-turns:chat-a', '1'))
afterEach(() => localStorage.clear())

describe('"Hide" on a line of a turn', () => {
  it('on the later line closes it and the line that opened it', () => {
    render(<Chat messages={messages} />)
    expect(drawn()).toEqual(CLOSED)
    press(0)
    expect(drawn()).toEqual(['hello', 'hi', HIDE, 'check in A', 'looking at A', '[R1] part one of A is done', HIDE, 'ran A', 'A is done', SHOW, 'B is done', 'next'])
    press(1)
    expect(drawn()).toEqual(CLOSED)
  })

  it('on the first line still closes both', () => {
    render(<Chat messages={messages} />)
    press(0)
    press(0)
    expect(drawn()).toEqual(CLOSED)
  })

  it('leaves a line of another turn open', () => {
    render(<Chat messages={messages} />)
    press(2)
    press(0)
    expect(drawn()).toEqual(['hello', 'hi', HIDE, 'check in A', 'looking at A', '[R1] part one of A is done', HIDE, 'ran A', 'A is done', HIDE, 'check in B', 'ran B', 'B is done', 'next'])
    press(1)
    expect(drawn()).toEqual(['hello', 'hi', SHOW, '[R1] part one of A is done', SHOW, 'A is done', HIDE, 'check in B', 'ran B', 'B is done', 'next'])
  })
})
