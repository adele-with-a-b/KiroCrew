import { describe, it, expect, vi, afterEach } from 'vitest'
import { screen, fireEvent } from '@testing-library/react'
import { useState } from 'react'
import { renderWithProviders } from './helpers'
import ChatInput from '../components/ChatInput'
import { noteEscapeStoppedSpeech } from '../utils/speechStopKey'

// Escape in the message box stops the running turn on this fork
// (docs/decisions/2026-12-01-escape-in-the-message-box-stops-the-running-turn-on-this-fork.md).
// The gate's precedence matrix lives in composerOptimizeEscape.test.ts; these
// pin the wiring on the mounted composer. The rich-text editor's twin is in
// ChatInput.lexicalKeys.test.tsx.

function Host(props: Partial<React.ComponentProps<typeof ChatInput>>) {
  const [value, setValue] = useState('')
  return <ChatInput value={value} onChange={setValue} onSend={vi.fn()} connected={true} {...props} />
}

const textarea = () => screen.getByRole('textbox') as HTMLTextAreaElement

afterEach(() => { document.querySelectorAll('[data-test-escape-owner]').forEach(n => n.remove()) })

describe('ChatInput textarea: Escape stops the running turn', () => {
  it('a bare Escape while a turn runs calls onStop once; a modified one does not', () => {
    const onStop = vi.fn()
    renderWithProviders(<Host isRunning onStop={onStop} />)
    fireEvent.keyDown(textarea(), { key: 'Escape', code: 'Escape' })
    expect(onStop).toHaveBeenCalledTimes(1)
    fireEvent.keyDown(textarea(), { key: 'Escape', code: 'Escape', shiftKey: true })
    expect(onStop).toHaveBeenCalledTimes(1)
  })

  it('a held Escape stops once: its key-repeat presses are swallowed, never a second (force) stop', () => {
    const onStop = vi.fn()
    renderWithProviders(<Host isRunning onStop={onStop} />)
    fireEvent.keyDown(textarea(), { key: 'Escape', code: 'Escape' })
    // fireEvent returns false when the keydown was prevented: the repeat is claimed.
    expect(fireEvent.keyDown(textarea(), { key: 'Escape', code: 'Escape', repeat: true })).toBe(false)
    expect(onStop).toHaveBeenCalledTimes(1)
  })

  it('does nothing when no turn is running', () => {
    const onStop = vi.fn()
    renderWithProviders(<Host onStop={onStop} />)
    fireEvent.keyDown(textarea(), { key: 'Escape', code: 'Escape' })
    expect(onStop).not.toHaveBeenCalled()
  })

  it('an Escape that stopped voice read-back leaves the turn running', () => {
    // Stand-in for the capture-phase stop-speaking shortcut, which marks the
    // keydown it spent before the composer sees it.
    const markSpeech = (e: Event) => { if ((e as KeyboardEvent).key === 'Escape') noteEscapeStoppedSpeech(e) }
    document.addEventListener('keydown', markSpeech, true)
    try {
      const onStop = vi.fn()
      renderWithProviders(<Host isRunning onStop={onStop} />)
      fireEvent.keyDown(textarea(), { key: 'Escape', code: 'Escape' })
      expect(onStop).not.toHaveBeenCalled()
    } finally {
      document.removeEventListener('keydown', markSpeech, true)
    }
  })

  it.each([
    ['an open dialog', 'role', 'dialog'],
    ['a side-panel surface that answers Escape', 'data-escape-owner', ''],
  ])('%s keeps Escape and the turn runs on; once it closes, Escape stops the turn', (_name, attr, val) => {
    const onStop = vi.fn()
    renderWithProviders(<Host isRunning onStop={onStop} />)
    const owner = document.createElement('div')
    owner.setAttribute('data-test-escape-owner', '')
    owner.setAttribute(attr, val)
    document.body.appendChild(owner)
    fireEvent.keyDown(textarea(), { key: 'Escape', code: 'Escape' })
    expect(onStop).not.toHaveBeenCalled()
    owner.remove()
    fireEvent.keyDown(textarea(), { key: 'Escape', code: 'Escape' })
    expect(onStop).toHaveBeenCalledTimes(1)
  })

  it('two composers side by side: Escape stops only the turn of the box it was typed in', () => {
    const left = vi.fn()
    const right = vi.fn()
    renderWithProviders(<><Host isRunning onStop={left} /><Host isRunning onStop={right} /></>)
    const boxes = screen.getAllByRole('textbox')
    expect(boxes).toHaveLength(2)
    fireEvent.keyDown(boxes[1], { key: 'Escape', code: 'Escape' })
    expect(right).toHaveBeenCalledTimes(1)
    expect(left).not.toHaveBeenCalled()
  })

  it('the Stop button is unchanged: its tooltip names no key, and a click stops', () => {
    const onStop = vi.fn()
    renderWithProviders(<Host isRunning onStop={onStop} />)
    const stop = screen.getByTestId('stop-button-armed')
    expect(stop).toHaveAttribute('title', 'Stop generation')
    fireEvent.click(stop)
    expect(onStop).toHaveBeenCalledTimes(1)
  })
})
