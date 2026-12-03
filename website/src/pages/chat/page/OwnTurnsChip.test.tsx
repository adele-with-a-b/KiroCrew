/** The "Only my messages" switch in the chat's title row (`OwnTurnsChip`). */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, fireEvent, render, screen } from '@testing-library/react'

import { OPEN_DELAY_MS } from '../../../components/InstantTip'
import { SHORTCUT_OVERRIDES_EVENT, SHORTCUT_OVERRIDES_KEY } from '../../../lib/shortcutRegistry'
import OwnTurnsChip from './OwnTurnsChip'

/** The test DOM lays nothing out: say whether the chip's words are drawn. */
let wordsDrawn = true
beforeEach(() => {
  wordsDrawn = true
  vi.useFakeTimers()
  localStorage.removeItem(SHORTCUT_OVERRIDES_KEY)
  vi.spyOn(HTMLElement.prototype, 'getClientRects').mockImplementation(() => (wordsDrawn ? [{}] : []) as unknown as DOMRectList)
})
afterEach(() => {
  vi.useRealTimers()
  vi.restoreAllMocks()
  localStorage.removeItem(SHORTCUT_OVERRIDES_KEY)
})

/** Point at the chip and wait out the tip's own open delay, on the one test clock. */
function hover(el: HTMLElement) {
  fireEvent.pointerEnter(el)
  fireEvent.mouseEnter(el)
  act(() => { vi.advanceTimersByTime(OPEN_DELAY_MS) })
}
const tipText = () => document.querySelector('[role="tooltip"]')?.textContent ?? ''

describe('the switch', () => {
  it('is a switch named "Only my messages" that says off and on', () => {
    const { rerender } = render(<OwnTurnsChip on={false} onToggle={() => {}} />)
    const chip = screen.getByRole('switch', { name: 'Only my messages' })
    expect(chip.getAttribute('aria-checked')).toBe('false')
    expect(chip.textContent).toBe('Only my messages')
    expect(chip.className).toContain('border-border')
    rerender(<OwnTurnsChip on onToggle={() => {}} />)
    expect(chip.getAttribute('aria-checked')).toBe('true')
    expect(chip.className).toContain('text-accent')
    expect(chip.className).toContain('bg-accent/10')
  })

  it('a press asks for the other state', () => {
    const onToggle = vi.fn()
    render(<OwnTurnsChip on={false} onToggle={onToggle} />)
    fireEvent.click(screen.getByRole('switch'))
    expect(onToggle).toHaveBeenCalledTimes(1)
  })

  it('names its key for assistive tech', () => {
    render(<OwnTurnsChip on={false} onToggle={() => {}} />)
    expect(screen.getByRole('switch').getAttribute('aria-keyshortcuts')).toBe('Alt+Shift+O')
  })
})

describe('the tip', () => {
  it('says what a press does, with the key', () => {
    const { rerender } = render(<OwnTurnsChip on={false} onToggle={() => {}} />)
    hover(screen.getByRole('switch'))
    expect(tipText()).toBe("Fold the turns you didn't start (Alt+Shift+O)")
    rerender(<OwnTurnsChip on onToggle={() => {}} />)
    hover(screen.getByRole('switch'))
    expect(tipText()).toBe('Show every turn (Alt+Shift+O)')
  })

  it('names the switch when the row is too narrow for its words', () => {
    wordsDrawn = false
    render(<OwnTurnsChip on={false} onToggle={() => {}} />)
    hover(screen.getByRole('switch'))
    expect(tipText()).toBe('Only my messages (Alt+Shift+O)')
  })

  it('spells the key as it is bound now, and leaves out a key that is unbound', () => {
    render(<OwnTurnsChip on={false} onToggle={() => {}} />)
    const chip = screen.getByRole('switch')
    const bind = (chord: unknown) => act(() => {
      localStorage.setItem(SHORTCUT_OVERRIDES_KEY, JSON.stringify({ 'toggle-own-turns': chord }))
      window.dispatchEvent(new Event(SHORTCUT_OVERRIDES_EVENT))
    })
    bind({ key: 'u', alt: true, shift: true })
    hover(chip)
    expect(tipText()).toBe("Fold the turns you didn't start (Alt+Shift+U)")
    expect(chip.getAttribute('aria-keyshortcuts')).toBe('Alt+Shift+U')
    bind(null)
    hover(chip)
    expect(tipText()).toBe("Fold the turns you didn't start")
    expect(chip.hasAttribute('aria-keyshortcuts')).toBe(false)
  })
})
