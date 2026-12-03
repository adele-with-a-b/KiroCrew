import { describe, it, expect, vi } from 'vitest'
import { act, fireEvent, render, screen } from '@testing-library/react'
import FollowUpBar from './FollowUpBar'
import en from '../i18n/locales/en.manual.json'

/** Option chips while the signed-out banner shows: before the fix a tap went to a
 *  send that was refused, and nothing on the row said so. */
const signOut = () => act(() => { window.dispatchEvent(new CustomEvent('mc-auth-required')) })
const signBackIn = () => act(() => { window.dispatchEvent(new CustomEvent('mc-auth-cleared')) })

describe('option chips on a signed-out page', () => {
  it('marks every chip disabled, refuses the tap and says why in words', () => {
    const onSelect = vi.fn()
    render(<FollowUpBar options={['Ship it', 'Pause']} picked={new Set()} onSelect={onSelect} />)
    signOut()
    const chip = screen.getByRole('button', { name: 'Ship it' })
    expect(chip).toHaveAttribute('aria-disabled', 'true')
    expect(screen.getByRole('button', { name: 'Pause' })).toHaveAttribute('aria-disabled', 'true')
    fireEvent.click(chip)
    expect(onSelect).not.toHaveBeenCalled()
    expect(screen.getByText(en.app.signed_out_sign_in_again_to_send)).toBeInTheDocument()
  })

  it('takes taps again once the banner clears', () => {
    const onSelect = vi.fn()
    render(<FollowUpBar options={['Ship it']} picked={new Set()} onSelect={onSelect} />)
    signOut()
    signBackIn()
    fireEvent.click(screen.getByRole('button', { name: 'Ship it' }))
    expect(onSelect).toHaveBeenCalledTimes(1)
    expect(screen.queryByText(en.app.signed_out_sign_in_again_to_send)).toBeNull()
  })
})
