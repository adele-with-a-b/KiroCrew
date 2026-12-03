/**
 * A send from a card's answering mode (`meta.answers`) is drawn as panel 5b of
 * the agreed answering pages: a row across the chat, a thin rule with Crew's
 * pill at its right end, and the whole message opening under the rule in the
 * bubble's own paint. A row without the fold keeps its bubble. happy-dom
 * resolves no CSS, so the pin is the DOM order and the class contract.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { fireEvent, render, screen } from '@testing-library/react'
import UserMessage from '../pages/chat/UserMessage'

const FULL = 'Q1a go, but phone first.\nQ4a go.\nQ6a go.'
const FOLD = { answers: { count: 3, app: 'Answer Cards' } }

function renderRow(meta?: Record<string, unknown>) {
  return render(
    <UserMessage
      content={FULL}
      meta={meta}
      messageTs="2026-11-26T19:00:00Z"
      renderContent={c => <p data-testid="rendered-content">{c}</p>}
    />,
  )
}

const rowRoot = () => document.querySelector('[data-role="user"]') as HTMLElement
const bubbleBox = () => document.querySelector('.message-bubble') as HTMLElement

beforeEach(() => {
  Element.prototype.scrollIntoView = vi.fn()
})

afterEach(() => {
  vi.restoreAllMocks()
})

describe('UserMessage answers fold (panel 5b)', () => {
  it('spans the row as a rule with the pill at its right end, and draws no bubble', () => {
    renderRow(FOLD)

    expect(rowRoot().hasAttribute('data-message-answers-fold')).toBe(true)
    expect(rowRoot().classList.contains('self-stretch')).toBe(true)
    const box = bubbleBox()
    expect(box.classList.contains('w-full')).toBe(true)
    for (const paint of ['w-fit', 'px-4', 'rounded-xl', 'user-bubble', 'bg-card']) {
      expect(box.classList.contains(paint)).toBe(false)
    }
    const [rule, pill, ...rest] = Array.from(screen.getByTestId('user-message-answers-row').children)
    expect(rest).toHaveLength(0)
    expect(rule).toBe(screen.getByTestId('user-message-answers-rule'))
    expect(rule.classList.contains('flex-1')).toBe(true)
    expect(rule.getAttribute('aria-hidden')).toBe('true')
    expect(pill).toBe(screen.getByTestId('user-message-answers-pill'))
    expect(pill.lastElementChild).toBe(screen.getByTestId('user-message-banner-toggle'))
    // Crew's chrome, not the person's words: search and quoting skip it.
    expect(pill.hasAttribute('data-message-search-skip')).toBe(true)
    expect(screen.getByTestId('user-message-banner').textContent).toBe('3 answers sent · Answer Cards')
    expect(pill.querySelector('strong')?.textContent).toBe('3 answers sent')
    expect(screen.queryByTestId('rendered-content')).toBeNull()
    expect(screen.queryByTestId('user-message-banner-from')).toBeNull()
  })

  it('opens the whole message under the rule, in the bubble paint and the search scope', () => {
    renderRow(FOLD)
    const toggle = screen.getByTestId('user-message-banner-toggle')
    expect(toggle.textContent).toBe('Show full message')
    expect(toggle.getAttribute('aria-expanded')).toBe('false')

    fireEvent.click(toggle)

    expect(toggle.getAttribute('aria-expanded')).toBe('true')
    expect(toggle.textContent).toBe('Hide full message')
    const full = screen.getByTestId('user-message-banner-full')
    expect(full.contains(screen.getByTestId('rendered-content'))).toBe(true)
    expect(screen.getByTestId('rendered-content').textContent).toBe(FULL)
    expect(screen.getByTestId('user-message-answers-row').compareDocumentPosition(full) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    for (const paint of ['user-bubble', 'bg-card', 'rounded-xl', 'ml-auto']) {
      expect(full.classList.contains(paint)).toBe(true)
    }
    // The highlight rules reach only `[data-hl-scope]`, the bubble's box.
    expect(full.closest('[data-hl-scope]')).toBe(bubbleBox())
  })

  it('spans the row when the send steered the turn, where a row without the fold hugs its bubble', () => {
    // A steered row splices one more box between the column and the bubble, to
    // animate the bubble's entrance and host the ring drawn inside its edges.
    // That box shrink-wraps (`relative w-fit max-w-full`, the bubble's own cap,
    // so both land on one end edge), which a fold row must not inherit: it
    // draws no bubble and its rule spans the column.
    const { unmount } = renderRow({ ...FOLD, steer: true })
    expect(screen.getByTestId('user-message-answers-row')).toBeTruthy()
    // It keeps its steer badge, above the rule.
    const badge = screen.getByText('Steered into the running turn')
    expect(badge.compareDocumentPosition(screen.getByTestId('user-message-answers-row')) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    expect(bubbleBox().classList.contains('w-full')).toBe(true)
    expect(bubbleBox().closest('.relative.w-fit')).toBeNull()
    unmount()

    renderRow({ steer: true })
    const hug = bubbleBox().closest('.relative.w-fit') as HTMLElement
    expect(hug).toBeTruthy()
    expect(hug.classList.contains('max-w-full')).toBe(true)
  })

  it.each([undefined, { banner: 'Rebase CR-1 and rebuild' }, { answers: { count: 0, app: 'Answer Cards' } }])(
    'keeps the bubble of a row without the fold (%o)',
    meta => {
      renderRow(meta as Record<string, unknown> | undefined)

      expect(rowRoot().hasAttribute('data-message-answers-fold')).toBe(false)
      expect(rowRoot().classList.contains('self-stretch')).toBe(false)
      for (const paint of ['w-fit', 'px-4', 'rounded-xl', 'user-bubble', 'bg-card']) {
        expect(bubbleBox().classList.contains(paint)).toBe(true)
      }
      expect(screen.queryByTestId('user-message-answers-row')).toBeNull()
    },
  )
})
