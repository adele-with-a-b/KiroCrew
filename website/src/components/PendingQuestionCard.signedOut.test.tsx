import { describe, it, expect, vi, afterEach } from 'vitest'
import { act, fireEvent, screen } from '@testing-library/react'
import { createTestStore, renderWithProviders } from '../test/helpers'
import PendingQuestionCard from './PendingQuestionCard'
import { api } from '../api/client'
import en from '../i18n/locales/en.manual.json'

// The raised-by label reads the Shared Crew decisions; this file is about the card's own controls.
vi.mock('../pages/chat/shared-crew/useRaisedBy', () => ({ useRaisedBy: () => '' }))

/** The answer card while the signed-out banner shows. Before the fix Submit stayed
 *  live: a blocked ask's answer failed with "could not be sent", and a legacy card
 *  cleared itself after a send that never left. */
const signOut = () => act(() => { window.dispatchEvent(new CustomEvent('mc-auth-required')) })
const withCard = (card: { ask_id: string } | { serverCardId: string }) => createTestStore({
  chat: {
    activeSlot: 'chat-1',
    messages: [],
    pendingQuestions: {
      'chat-1': { slot: 'chat-1', ...card, questions: [{ question: 'Pick a trust model', options: [{ label: 'Carve-out' }, { label: 'Public only' }] }] },
    },
  },
} as never)
const submitButton = () => screen.getByText('Submit').closest('button')!

describe('the answer card on a signed-out page', () => {
  afterEach(() => { vi.restoreAllMocks() })

  it('disables Submit and says why, so the answer is not sent into a refusal', () => {
    const answer = vi.spyOn(api, 'answerQuestion').mockResolvedValue({ ok: true } as never)
    renderWithProviders(<PendingQuestionCard slotKey="chat-1" onFallbackSend={vi.fn()} />, { store: withCard({ ask_id: 'ask-1' }) })
    fireEvent.click(screen.getByText('Carve-out'))
    signOut()
    expect(submitButton()).toBeDisabled()
    fireEvent.click(submitButton())
    expect(answer).not.toHaveBeenCalled()
    expect(screen.getByText(en.app.signed_out_sign_in_again_to_send)).toBeInTheDocument()
  })

  it('keeps a legacy card and its pick instead of clearing it after a send that never left', () => {
    const onDirectSend = vi.fn()
    const store = withCard({ serverCardId: 'card-1' })
    renderWithProviders(<PendingQuestionCard slotKey="chat-1" onFallbackSend={vi.fn()} onDirectSend={onDirectSend} />, { store })
    fireEvent.click(screen.getByText('Carve-out'))
    signOut()
    fireEvent.click(submitButton())
    expect(onDirectSend).not.toHaveBeenCalled()
    expect(store.getState().chat.pendingQuestions?.['chat-1']).toBeDefined()
  })
})
