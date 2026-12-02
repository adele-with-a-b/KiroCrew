import { describe, it, expect, vi } from 'vitest'
import { act, fireEvent, screen } from '@testing-library/react'
import { createConnectedTestStore, renderWithProviders } from '../../test/helpers'
import ChatInput from '../ChatInput'
import en from '../../i18n/locales/en.manual.json'

/**
 * A signed-out page whose socket is still up. The latch is the banner's own
 * `mc-auth-required` / `mc-auth-cleared` pair (api/client.ts), so these fire
 * the same events the banner does. Before the fix the box said "Message…",
 * Send stayed live and Enter sent into a refusal.
 */
const signOut = () => act(() => { window.dispatchEvent(new CustomEvent('mc-auth-required')) })
const signBackIn = () => act(() => { window.dispatchEvent(new CustomEvent('mc-auth-cleared')) })
const sendButton = () => document.querySelector<HTMLButtonElement>('[data-ui-location="composer.send"]')!
const box = () => screen.getByLabelText('Message input')
const renderComposer = (onSend = vi.fn()) => renderWithProviders(
  <ChatInput value="my answer" onChange={vi.fn()} onSend={onSend} connected />,
  { store: createConnectedTestStore() },
)

describe('the composer on a signed-out page, socket still up', () => {
  it('says the person is signed out, not that the gateway is offline', () => {
    renderComposer()
    signOut()
    expect(screen.getByPlaceholderText(en.app.signed_out_sign_in_again_to_send)).toBeInTheDocument()
    expect(screen.queryByPlaceholderText(en.components.chatInput.gateway_offline_message_will_not_send)).toBeNull()
  })

  it('refuses Send and Enter and keeps the typed text', () => {
    const onSend = vi.fn()
    renderComposer(onSend)
    signOut()
    expect(sendButton()).toBeDisabled()
    fireEvent.keyDown(box(), { key: 'Enter' })
    expect(onSend).not.toHaveBeenCalled()
    expect(box()).toHaveValue('my answer')
  })

  it('opens again once the banner clears, with the draft still there', () => {
    const onSend = vi.fn()
    renderComposer(onSend)
    signOut()
    signBackIn()
    expect(sendButton()).not.toBeDisabled()
    expect(box()).toHaveValue('my answer')
    fireEvent.keyDown(box(), { key: 'Enter' })
    expect(onSend).toHaveBeenCalledTimes(1)
  })
})
