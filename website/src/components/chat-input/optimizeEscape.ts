import { useCallback } from 'react'
import { anotherEscapeOwnerIsOpen } from './escapeOwners'
import { escapeStoppedSpeech } from '../../utils/speechStopKey'

/* Escape cancels an in-flight prompt optimize, the way its Cancel button does.
   With no optimize, it stops the running turn the way the Stop button does;
   the turn is the last claimant. See the decision record
   docs/decisions/2026-12-01-escape-in-the-message-box-stops-the-running-turn-on-this-fork.md

   Each composer editor calls this gate on a bare Escape: the textarea's
   keydown (keyboard.ts), the rich-text editor's Escape command
   (LexicalComposerInput), and the composer's Escape-stack layer, which answers
   while an optimize locks the rich-text editor and it drops keys. The gate
   yields to whatever else in the composer owns Escape first. */

/** The part of an Escape keydown the gate reads. Both React's synthetic event
 *  (textarea) and the native event Lexical hands its Escape command fit it. */
export type ComposerEscapeEvent = Pick<KeyboardEvent, 'preventDefault'> & Partial<Pick<KeyboardEvent, 'repeat'>>

/** What the calling editor knows about this keydown beyond the event itself. */
export interface ComposerEscapeContext {
  /** The native keydown (the textarea passes `e.nativeEvent`). */
  native: Event
  /** The calling editor's own IME verdict: each editor tracks composition
   *  through its own latch. */
  composing: boolean
}

/** Run on a bare Escape. Returns true when the gate claimed the key. */
export type ComposerEscapeKey = (e: ComposerEscapeEvent, key: ComposerEscapeContext) => boolean

export function useComposerOptimizeEscape({ isRunning, onStop, anyPickerOpenRef, voiceRecording, voiceDrainCancellable, hasApproval, approvalNudgeActive, optimizingRef, onCancelOptimize }: {
  /** A turn is running on THIS composer's slot. */
  isRunning?: boolean
  /** The Stop protocol the button runs (soft cancel, then force kill on a
   *  second press after its arm window). Absent on a surface with no stop. */
  onStop?: () => void
  /** Any trigger picker (/ @ $ path) is open: it owns Escape to close. */
  anyPickerOpenRef: React.RefObject<boolean>
  /** A dictation is recording or draining: voice.ts owns Escape to discard. */
  voiceRecording: boolean
  voiceDrainCancellable: boolean
  /** A pending tool approval is shown: its own Escape handling owns the key. */
  hasApproval: boolean
  /** The approval-mode nudge is up: Escape hides it for the session. */
  approvalNudgeActive: boolean
  /** A prompt optimize is in flight. */
  optimizingRef?: React.RefObject<boolean>
  onCancelOptimize?: () => void
}): ComposerEscapeKey {
  return useCallback((e: ComposerEscapeEvent, { native, composing }: ComposerEscapeContext): boolean => {
    // Escape that only cancels an IME candidate window, or that already
    // stopped voice read-back, is spent.
    if (composing || escapeStoppedSpeech(native)) return false
    if (anyPickerOpenRef.current) return false
    if (voiceRecording || voiceDrainCancellable) return false
    if (hasApproval || approvalNudgeActive) return false
    if (anotherEscapeOwnerIsOpen()) return false
    if (optimizingRef?.current && onCancelOptimize) {
      e.preventDefault()
      onCancelOptimize()
      return true
    }
    if (!isRunning || !onStop) return false
    // A held Escape must never escalate: after the first soft cancel a press
    // past the Stop protocol's arm window is a force kill, which drops the
    // turn AND the queue, and OS key-repeat starts inside that window. Claim
    // a repeat and do nothing, so escalating needs a release and a new press.
    e.preventDefault()
    if (!e.repeat) onStop()
    return true
  }, [isRunning, onStop, anyPickerOpenRef, voiceRecording, voiceDrainCancellable, hasApproval, approvalNudgeActive, optimizingRef, onCancelOptimize])
}
