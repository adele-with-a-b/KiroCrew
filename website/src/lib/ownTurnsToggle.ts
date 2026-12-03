/**
 * The "Only my messages" switch of the chat on screen, asked for from the
 * keyboard.
 *
 * The keyboard handler does not hold the switch: the chat page does, per chat.
 * So the handler broadcasts and the page that shows the switch answers. With no
 * switch on screen (a chat with nothing to fold) the chord is still claimed and
 * does nothing, so it never types a character into the draft.
 */
export const OWN_TURNS_SHORTCUT_ID = 'toggle-own-turns'

export const OWN_TURNS_TOGGLE_EVENT = 'own-turns-toggle'

export function requestOwnTurnsToggle(): void {
  window.dispatchEvent(new Event(OWN_TURNS_TOGGLE_EVENT))
}
