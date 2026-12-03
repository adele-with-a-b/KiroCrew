import { useCallback, useRef, useState } from 'react'
import { ListFilter } from 'lucide-react'
import { useLabelTip } from '../../../components/InstantTip'
import { useActionShortcutHint } from '../../../hooks/useActionShortcutHint'
import { formatChordCaps, isMacPlatform, useShortcutBindings } from '../../../hooks/useKeyboardShortcuts'
import { i18nT } from '../../../i18n/t'
import { OWN_TURNS_SHORTCUT_ID } from '../../../lib/ownTurnsToggle'

/**
 * The "Only my messages" switch in the chat's title row: a state chip, outlined
 * while off and accent-filled while on, the way the row's "Popped out" and
 * "In split" chips say a state. Same width off and on.
 *
 * In a narrow row (the row is the `chathead` container) the words go and the
 * chip is a 28 px icon tile like its neighbours. The tip then names the switch,
 * since nothing else on screen does; with the words showing it says what a
 * press does.
 *
 * The tip spells the chord as it is bound now, and leaves it out when the
 * shortcuts are off or the chord is unbound: a tip must not teach a key that
 * does nothing.
 *
 * A `button` with `role="switch"`, not `Clickable`: that one is always
 * `role="button"`, and a screen reader must hear on / off.
 */
export default function OwnTurnsChip({ on, onToggle }: { on: boolean; onToggle: () => void }) {
  const label = i18nT('pages.chat.ownTurns.label')
  const hint = useActionShortcutHint(OWN_TURNS_SHORTCUT_ID)
  const bound = useShortcutBindings()[OWN_TURNS_SHORTCUT_ID]?.primary ?? null
  const shortcut = hint && bound ? formatChordCaps(bound, OWN_TURNS_SHORTCUT_ID).join(isMacPlatform() ? '' : '+') : null
  const wordsRef = useRef<HTMLSpanElement | null>(null)
  // Read when the tip is about to show: the container query hides the words,
  // and no script knows the row's width before then.
  const [iconOnly, setIconOnly] = useState(false)
  const readForm = useCallback(() => {
    const words = wordsRef.current
    setIconOnly(!!words && words.getClientRects().length === 0)
  }, [])
  // Literal keys, each in both forms: an assembled key is invisible to the
  // catalog checks.
  const tipText = iconOnly
    ? (shortcut ? i18nT('pages.chat.ownTurns.label_shortcut', { shortcut }) : label)
    : on
      ? (shortcut ? i18nT('pages.chat.ownTurns.tip_show_every_turn_shortcut', { shortcut }) : i18nT('pages.chat.ownTurns.tip_show_every_turn'))
      : (shortcut ? i18nT('pages.chat.ownTurns.tip_fold_shortcut', { shortcut }) : i18nT('pages.chat.ownTurns.tip_fold'))
  const tip = useLabelTip(tipText, { onPointerEnter: readForm, onFocus: readForm })
  return (
    <button
      type="button"
      role="switch"
      aria-checked={on}
      aria-label={label}
      aria-keyshortcuts={hint?.ariaKeyshortcuts}
      onClick={onToggle}
      data-testid="chat-own-turns-switch"
      className={`pointer-events-auto flex items-center gap-1.5 h-6 px-2 mr-1 shrink-0 rounded-md border text-[12px] font-medium leading-none whitespace-nowrap cursor-pointer transition-colors @max-[40rem]/chathead:w-7 @max-[40rem]/chathead:h-7 @max-[40rem]/chathead:px-0 @max-[40rem]/chathead:justify-center @max-[40rem]/chathead:border-transparent ${on
        ? 'border-transparent text-accent bg-accent/10 hover:bg-accent/20'
        : 'border-border bg-transparent text-muted hover:bg-bg-hover hover:text-text-strong hover:border-border-strong'}`}
      {...tip.handlers}
    >
      <ListFilter size={14} aria-hidden="true" className="shrink-0 @max-[40rem]/chathead:w-[15px] @max-[40rem]/chathead:h-[15px]" />
      <span ref={wordsRef} className="@max-[40rem]/chathead:hidden">{label}</span>
      {tip.bubble}
    </button>
  )
}
