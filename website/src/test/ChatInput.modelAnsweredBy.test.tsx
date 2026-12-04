// When a message of the chat was passed on to another model and that model
// answered, the model chip says so for an hour: amber, an arrow, the model that
// answered and how long ago. Its title and accessible name carry the whole
// sentence; after the hour the chip is as it was, by itself.
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { screen } from '@testing-library/react'
import { renderWithProviders } from './helpers'
import ChatInput from '../components/ChatInput'
import { stubStripHeights } from './stripHeights'
import { defaultProps } from './ChatInputTestUtils'
import { __resetSecondClockForTests } from '../hooks/useSecondClock'

// A fixed reading of the clock, in whole seconds as the slot carries it.
const NOW_S = 1_796_328_000

beforeEach(() => {
  vi.restoreAllMocks()
  stubStripHeights()
  localStorage.clear()
  vi.useFakeTimers({ toFake: ['Date'] })
  vi.setSystemTime(NOW_S * 1000)
  __resetSecondClockForTests()
})

afterEach(() => {
  vi.useRealTimers()
  __resetSecondClockForTests()
})

function renderChip(at: number | null, model = 'us.anthropic.model-b') {
  renderWithProviders(
    <ChatInput
      {...defaultProps}
      modelName="model-a"
      onModelClick={vi.fn()}
      modelAnsweredBy={at == null ? null : { model, at }}
    />,
  )
  return screen.getByTestId('composer-model-chip')
}

describe('ChatInput model chip: another model answered', () => {
  it('turns amber, shows the arrow and names the model that answered just now', () => {
    const chip = renderChip(NOW_S - 30)
    expect(chip).toHaveClass('text-warn')
    expect(chip).not.toHaveClass('text-muted')
    expect(chip.querySelector('svg.lucide-corner-down-right')).not.toBeNull()
    // The routing prefix is dropped, as the footer drops it.
    expect(chip).toHaveTextContent('model-b answered')
    expect(chip).not.toHaveTextContent('us.anthropic.')
    expect(screen.getByTestId('composer-model-chip-answered-age')).toHaveTextContent('just now')
  })

  it('carries the whole sentence in its title and accessible name', () => {
    const chip = renderChip(NOW_S - 30)
    const sentence =
      'model-b answered your last message. This chat is set to model-a; that model could not answer, ' +
      'so the request was passed to model-b. Your next message goes to model-a again. Click to pick a model.'
    expect(chip.getAttribute('title')).toContain(sentence)
    expect(chip.getAttribute('aria-label')).toContain(sentence)
  })

  it('reads the age in minutes after the first one', () => {
    renderChip(NOW_S - 14 * 60 - 5)
    expect(screen.getByTestId('composer-model-chip-answered-age')).toHaveTextContent('14 min')
  })

  it('is the plain chip again an hour after the message was passed on', () => {
    const chip = renderChip(NOW_S - 3600)
    expect(chip).toHaveClass('text-muted')
    expect(chip).not.toHaveClass('text-warn')
    expect(chip.querySelector('svg.lucide-corner-down-right')).toBeNull()
    expect(chip).toHaveTextContent('model-a')
    expect(chip).not.toHaveTextContent('answered')
    expect(screen.queryByTestId('composer-model-chip-answered-age')).toBeNull()
  })

  it('is the plain chip when no other model answered', () => {
    const chip = renderChip(null)
    expect(chip).toHaveClass('text-muted')
    expect(chip).not.toHaveTextContent('answered')
    expect(chip.getAttribute('aria-label')).not.toContain('answered')
  })
})
