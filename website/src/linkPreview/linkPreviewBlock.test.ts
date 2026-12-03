import { describe, it, expect, afterEach, beforeEach, vi } from 'vitest'
import { createElement } from 'react'
import { render } from '@testing-library/react'
import { BlockBox, CLOSE_GRACE_MS, LABEL_GONE_MS, blockBarRoot, blockSpot, centreBlockFor } from './linkPreviewBlock'
import { BLOCK_GAP_ATTR, blockEl, clearGap, gapOf, setGap, useBlockGaps, writeMarks, type BlockTarget } from './linkPreviewGaps'
import { cardRoom } from './linkPreviewPlace'
import { SLOT, addReply, installFrames, label, makeChat, setRect, setScroll, spans, type TestChat } from '../test/linkPreviewBlockTestUtils'

const KEY = 'refs-app:cards'
const GAP = '--link-preview-gap'
const target = (text: string, ts = 't1', nth = 0): BlockTarget => ({ slot: SLOT, message: { ts }, text, nth })
const marked = () => [...document.querySelectorAll<HTMLElement>(`[${BLOCK_GAP_ATTR}]`)]
const gapPx = (el: HTMLElement) => el.style.getPropertyValue(GAP)

let chat: TestChat
let frames: ReturnType<typeof installFrames>

/** The reply the tests stand on: two questions in two paragraphs, one in a table. */
function reply(parent: HTMLElement = chat.list, ts = 't1') {
  return addReply(parent, ts,
    `<p id="p4">${label('[Q4a]')} Ship both?</p><p id="p5">${label('[Q5a]')} And the pump? See ${label('[Q4a]')} too.</p>` +
    `<div class="markdown-table" id="tw"><table><tbody><tr><td>${label('[Q6a]')}</td></tr></tbody></table></div>`)
}
const byId = (id: string) => document.getElementById(id) as HTMLElement

beforeEach(() => {
  vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
  frames = installFrames()
  chat = makeChat()
})
afterEach(() => {
  clearGap(KEY)
  clearGap('other-app:cards')
  writeMarks()
  document.body.replaceChildren()
  vi.useRealTimers()
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

describe('the gap under a label\'s block of text', () => {
  it('is one attribute and one property on the label\'s paragraph, and nothing in the measure farm\'s copy', () => {
    reply()
    const farm = document.createElement('div')
    farm.setAttribute('data-farm-index', '0')
    document.body.append(farm)
    const copy = reply(farm)
    setGap(KEY, target('[Q4a]'), 240)
    expect(marked()).toEqual([byId('p4')])
    expect(gapPx(byId('p4'))).toBe('240px')
    expect(copy.scope.querySelector(`[${BLOCK_GAP_ATTR}]`)).toBeNull()
    expect(byId('p4').children.length).toBe(1)
    clearGap(KEY)
    expect(marked()).toEqual([])
    expect(gapPx(byId('p4'))).toBe('')
  })

  it('goes under the copy of the label the target names, and a table\'s wrapper for a label in a table', () => {
    reply()
    setGap(KEY, target('[Q4a]', 't1', 1), 100)
    expect(marked()).toEqual([byId('p5')])
    setGap(KEY, target('[Q6a]'), 100)
    expect(marked()).toEqual([byId('tw')])
  })

  it('moves in one write, keeps no mark for a height of 0, and none for a message that is not on the page', () => {
    reply()
    setGap(KEY, target('[Q4a]'), 240)
    setGap(KEY, target('[Q5a]'), 180)
    expect(marked()).toEqual([byId('p5')])
    expect(gapPx(byId('p5'))).toBe('180px')
    setGap(KEY, target('[Q5a]'), 0)
    expect(marked()).toEqual([])
    setGap(KEY, target('[Q4a]', 'another-reply'), 240)
    expect(marked()).toEqual([])
    expect(blockEl(target('[Q4a]', 'another-reply'))).toBeNull()
  })

  it('reads only its own chat\'s reply, by the message\'s stamp and id', () => {
    const mine = reply()
    mine.scope.setAttribute('data-link-preview-mid', 'm-1')
    addReply(chat.list, 't1', `<p id="other">${label('[Q4a]')} Another chat.</p>`, 'chat-8')
    expect(blockEl({ slot: SLOT, message: { ts: 't1', id: 'm-1' }, text: '[Q4a]', nth: 0 })).toBe(byId('p4'))
    expect(blockEl({ slot: SLOT, message: { ts: 't1', id: 'm-2' }, text: '[Q4a]', nth: 0 })).toBeNull()
    expect(blockEl({ slot: 'chat-8', message: { ts: 't1' }, text: '[Q4a]', nth: 0 })).toBe(byId('other'))
  })

  it('is written again on a row that came back as a new node, after a rendered message commits', () => {
    const first = reply()
    setGap(KEY, target('[Q4a]'), 240)
    first.row.remove()
    reply()
    expect(marked()).toEqual([])
    const Message = () => { useBlockGaps(); return null }
    render(createElement(Message))
    expect(marked()).toEqual([byId('p4')])
    expect(gapPx(byId('p4'))).toBe('240px')
  })
})

describe('where a card may stand as a block', () => {
  it('names the chat\'s holder and which copy of the label was asked for', () => {
    reply()
    const second = spans('[Q4a]')[1]
    expect(blockSpot(second, SLOT, { ts: 't1' })).toEqual({ holder: chat.holder, target: target('[Q4a]', 't1', 1) })
  })

  it('is nowhere in a chat without a registered holder, in a farm copy, or for a label in no block of text', () => {
    reply()
    const farm = document.createElement('div')
    farm.setAttribute('data-farm-index', '0')
    chat.list.append(farm)
    reply(farm, 't2')
    expect(blockSpot(spans('[Q4a]', farm)[0], SLOT, { ts: 't2' })).toBeNull()
    const bare = addReply(chat.list, 't3', label('[Q9a]'))
    expect(blockSpot(spans('[Q9a]', bare.scope)[0], SLOT, { ts: 't3' })).toBeNull()
    chat.undo()
    expect(blockSpot(spans('[Q4a]')[0], SLOT, { ts: 't1' })).toBeNull()
  })
})

describe('BlockBox', () => {
  let gone: ReturnType<typeof vi.fn>
  let box: BlockBox
  let height: number

  /** A box whose card is `height` px tall: the test DOM lays nothing out. */
  function makeBox(): BlockBox {
    const b = new BlockBox(chat.holder, KEY, gone)
    setRect(b.frameRoot.parentElement as HTMLElement, () => ({ height }))
    return b
  }

  beforeEach(() => {
    gone = vi.fn()
    height = 240
    reply()
    box = makeBox()
  })
  afterEach(() => box.dispose())

  it('stands in the holder, hidden, with a root for the frame and one for Crew\'s bar', () => {
    expect(box.el.parentElement).toBe(chat.holder)
    expect(box.el.getAttribute('data-link-preview-block')).toBe(KEY)
    expect(box.el.style.visibility).toBe('hidden')
    expect(box.el.style.height).toBe('0px')
    const frame = document.createElement('iframe')
    box.frameRoot.append(frame)
    const bar = blockBarRoot(frame)
    expect(bar?.hasAttribute('data-link-preview-block-bar')).toBe(true)
    expect(bar?.previousElementSibling).toBe(box.frameRoot)
    const floating = document.createElement('iframe')
    document.body.append(floating)
    expect(blockBarRoot(floating)).toBeNull()
  })

  it('opens the gap at the card\'s height only when the card is ready, and closes it after the grace', () => {
    box.aim(target('[Q4a]'))
    expect(marked()).toEqual([])
    box.open()
    expect(marked()).toEqual([byId('p4')])
    expect(gapPx(byId('p4'))).toBe('240px')
    expect(box.el.style.visibility).toBe('visible')
    box.close()
    expect(box.el.style.visibility).toBe('hidden')
    expect(marked()).toEqual([byId('p4')])
    vi.advanceTimersByTime(CLOSE_GRACE_MS)
    expect(marked()).toEqual([])
    expect(gapOf(KEY)).toBeUndefined()
  })

  it('moves the open gap to the next label in one change when it is opened again within the grace', () => {
    box.aim(target('[Q4a]'))
    box.open()
    box.close()
    box.aim(target('[Q5a]'))
    expect(marked()).toEqual([byId('p5')])
    box.open()
    vi.advanceTimersByTime(CLOSE_GRACE_MS * 3)
    expect(marked()).toEqual([byId('p5')])
    expect(box.el.style.visibility).toBe('visible')
  })

  it('follows the card\'s height', () => {
    box.aim(target('[Q4a]'))
    box.open()
    height = 300
    box.sync()
    expect(gapPx(byId('p4'))).toBe('300px')
  })

  it('is laid over the gap at the row\'s content width, from the gap\'s top', () => {
    const row = byId('p4').closest('[data-display-index]') as HTMLElement
    row.style.paddingLeft = '16px'
    row.style.paddingRight = '16px'
    setRect(row, { left: 200, top: 100, width: 800, height: 600 })
    setRect(chat.holder, { left: 180, top: -1000, width: 840 })
    setRect(byId('p4'), { left: 216, top: 220, width: 768, height: 280 })
    box.aim(target('[Q4a]'))
    expect(box.width).toBe(768)
    box.open()
    expect(box.el.style.left).toBe('36px')
    expect(box.el.style.width).toBe('768px')
    // The block ends at 500 with its gap of 240 inside it: the gap starts at 260, 1260 below the holder.
    expect(box.el.style.top).toBe('1260px')
  })

  it('keeps the block\'s top where it was when the gap\'s height changes', () => {
    setScroll(chat.sc, 3000, 600, 900)
    setRect(chat.sc, { top: 0, height: 600 })
    let top = 300
    setRect(byId('p4'), () => ({ left: 100, top, width: 600, height: 40 }))
    box.aim(target('[Q4a]'))
    box.open()
    frames.run(2)
    expect(chat.sc.scrollTop).toBe(900)
    height = 300
    box.sync()
    // The list moved the view by the row's growth: the block is 60 px higher.
    top = 240
    frames.run(2)
    expect(chat.sc.scrollTop).toBe(840)
  })

  it('centres a block that does not fit where it is when it opens', () => {
    setScroll(chat.sc, 3000, 600, 900)
    setRect(chat.sc, { top: 0, height: 600 })
    const room = cardRoom({ left: 100, top: 300, width: 600, height: 0 })
    // The block with its gap is 280 tall and starts 100 px above the room's end.
    const top = room.bottom - 100
    setRect(byId('p4'), { left: 100, top, width: 600, height: 280 })
    box.aim(target('[Q4a]'))
    box.open()
    frames.run(2)
    expect(chat.sc.scrollTop).toBe(900 + (top - (room.top + room.bottom - 280) / 2))
  })

  it('closed at the bottom where it was opened, hands the scroll to the list\'s own call', () => {
    setScroll(chat.sc, 1000, 400, 600)
    setRect(chat.sc, { top: 0, height: 400 })
    setRect(byId('p4'), { left: 100, top: 200, width: 600, height: 40 })
    box.aim(target('[Q4a]'))
    box.open()
    frames.run(2)
    box.close()
    vi.advanceTimersByTime(CLOSE_GRACE_MS)
    expect(chat.toBottom).not.toHaveBeenCalled()
    frames.run(2)
    expect(chat.toBottom).toHaveBeenCalledTimes(1)
  })

  it('does not call the list for a block opened away from the bottom', () => {
    setScroll(chat.sc, 1000, 400, 100)
    setRect(chat.sc, { top: 0, height: 400 })
    setRect(byId('p4'), { left: 100, top: 200, width: 600, height: 40 })
    box.aim(target('[Q4a]'))
    box.open()
    frames.run(2)
    chat.sc.scrollTop = 600
    box.close()
    vi.advanceTimersByTime(CLOSE_GRACE_MS)
    frames.run(2)
    expect(chat.toBottom).not.toHaveBeenCalled()
  })

  it('ends when its label left a reply that is on the page, not when the row left the list\'s window', () => {
    box.aim(target('[Q4a]'))
    box.open()
    const row = byId('p4').closest('[data-display-index]') as HTMLElement
    row.remove()
    frames.run()
    frames.clock.now += LABEL_GONE_MS * 4
    frames.run()
    expect(gone).not.toHaveBeenCalled()
    // The row is back as new nodes: the gap is written on them.
    reply()
    frames.run()
    expect(marked()).toEqual([byId('p4')])
    for (const span of spans('[Q4a]')) span.remove()
    frames.run()
    frames.clock.now += LABEL_GONE_MS - 100
    frames.run()
    expect(gone).not.toHaveBeenCalled()
    frames.clock.now += 200
    frames.run()
    expect(gone).toHaveBeenCalledTimes(1)
  })

  it('ends when its chat\'s holder went', () => {
    box.aim(target('[Q4a]'))
    box.open()
    chat.sc.remove()
    frames.run()
    expect(gone).toHaveBeenCalled()
  })

  it('disposed, takes its gap and its box with it', () => {
    box.aim(target('[Q4a]'))
    box.open()
    box.dispose()
    expect(marked()).toEqual([])
    expect(box.el.isConnected).toBe(false)
    frames.run(3)
    expect(gone).not.toHaveBeenCalled()
  })
})

describe('a step of a card that stands as a block', () => {
  it('is left to the caller when the provider has no open block', () => {
    reply()
    expect(centreBlockFor(KEY, spans('[Q5a]')[0])).toBe(false)
  })

  it('brings the next label\'s block into the room as it will stand with the gap under it', () => {
    reply()
    setScroll(chat.sc, 3000, 600, 900)
    setRect(chat.sc, { top: 0, height: 600 })
    setRect(byId('p5'), { left: 100, top: 700, width: 600, height: 40 })
    setGap(KEY, target('[Q4a]'), 240)
    const room = cardRoom({ left: 100, top: 300, width: 600, height: 0 })
    expect(centreBlockFor(KEY, spans('[Q5a]')[0])).toBe(true)
    expect(chat.sc.scrollTop).toBe(900 + (700 - (room.top + room.bottom - 280) / 2))
  })
})
