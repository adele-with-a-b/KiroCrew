/** One fold line of the "Only my messages" view (`OwnTurnsFoldLine`). */
import { describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen } from '@testing-library/react'

import OwnTurnsFoldLine from './OwnTurnsFoldLine'
import type { OwnTurnsFold } from './types'

const fold = (over: Partial<OwnTurnsFold> = {}): OwnTurnsFold =>
  ({ id: 'own-fold:t2', members: ['t2', 't4'], count: 2, open: false, needs: null, ...over })

describe('a fold line', () => {
  it('is one button that says how many turns it holds and that a press shows them', () => {
    render(<OwnTurnsFoldLine fold={fold()} onToggle={() => {}} />)
    const line = screen.getByRole('button')
    expect(line.getAttribute('aria-expanded')).toBe('false')
    expect(line.textContent).toContain("2 turns you didn't start")
    expect(line.textContent).toContain('Show')
    expect(line.textContent).not.toContain('Hide')
    expect(screen.queryByTestId('own-turns-fold-needs')).toBeNull()
  })

  it('counts one turn in the singular', () => {
    render(<OwnTurnsFoldLine fold={fold({ members: ['t2'], count: 1 })} onToggle={() => {}} />)
    expect(screen.getByRole('button').textContent).toContain("1 turn you didn't start")
  })

  it('says it is open, and that a press hides its turns again', () => {
    render(<OwnTurnsFoldLine fold={fold({ open: true })} onToggle={() => {}} />)
    const line = screen.getByRole('button')
    expect(line.getAttribute('aria-expanded')).toBe('true')
    expect(line.textContent).toContain('Hide')
    expect(line.textContent).not.toContain('Show')
  })

  it('hands its own fold to the press', () => {
    const onToggle = vi.fn()
    const held = fold()
    render(<OwnTurnsFoldLine fold={held} onToggle={onToggle} />)
    fireEvent.click(screen.getByRole('button'))
    expect(onToggle).toHaveBeenCalledTimes(1)
    expect(onToggle).toHaveBeenCalledWith(held)
  })

  it('names a question that waits on the person inside it, in the sessions list\'s colour and words', () => {
    render(<OwnTurnsFoldLine fold={fold({ needs: 'Q3a · Should I restart the job?' })} onToggle={() => {}} />)
    const ask = screen.getByTestId('own-turns-fold-needs')
    expect(ask.className).toContain('text-needs')
    expect(ask.textContent).toContain('Needs you')
    expect(ask.textContent).toContain('Q3a · Should I restart the job?')
    // Inside the one button, so its words are part of the line's name.
    expect(screen.getByRole('button').contains(ask)).toBe(true)
  })

  it('still says "Needs you" when the wait came with no words', () => {
    render(<OwnTurnsFoldLine fold={fold({ needs: '' })} onToggle={() => {}} />)
    expect(screen.getByTestId('own-turns-fold-needs').textContent).toBe('Needs you')
  })

  it('says how many asks wait when it stands for asks it cannot point to, in the sessions list\'s words', () => {
    render(<OwnTurnsFoldLine fold={fold({ needs: 'Q1a · Which region?', asks: 5 })} onToggle={() => {}} />)
    const ask = screen.getByTestId('own-turns-fold-needs')
    expect(ask.textContent).toContain('Needs you')
    expect(ask.textContent).toContain('5 open asks')
    expect(ask.textContent).toContain('Q1a · Which region?')
  })

  it('carries the count with no words when the oldest ask is drawn elsewhere', () => {
    render(<OwnTurnsFoldLine fold={fold({ needs: '', asks: 3 })} onToggle={() => {}} />)
    const ask = screen.getByTestId('own-turns-fold-needs')
    expect(ask.textContent).toContain('Needs you')
    expect(ask.textContent?.replace(/[\s·]/g, '')).toBe('Needsyou3openasks')
  })
})
