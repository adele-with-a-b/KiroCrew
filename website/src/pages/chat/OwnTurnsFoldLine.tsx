import { memo } from 'react'
import { ChevronRight, Hand, ListFilter } from 'lucide-react'
import { i18nT } from '../../i18n/t'
import { useLanguageGeneration } from '../../i18n/useLanguageGeneration'
import type { OwnTurnsFold } from './types'

/**
 * One fold line of the "Only my messages" view: a run of consecutive turns
 * nobody typed, as one ruled line in the register of the check-in line. The
 * rules left and right make it a break in the chat, where bare centred words
 * would read as one more check-in.
 *
 * One button with `aria-expanded`. Its words are its name: the count, then,
 * when the line says a question waits on the person, "Needs you" in the
 * sessions list's own colour, how many asks wait when the line stands for
 * asks no drawn row shows (`asks`, the list's own "open asks" words), and the
 * oldest question's label and first words, then Show / Hide. In a narrow
 * column the wait takes a line of its own under the rule and wraps.
 *
 * Open, the line stays as the run's header and the run's rows follow it as
 * rows of their own (`ownTurnsFold.ts`), so nothing above the line moves.
 */
function OwnTurnsFoldLine({ fold, onToggle }: { fold: OwnTurnsFold; onToggle?: (fold: OwnTurnsFold) => void }) {
  // A language switch redraws the line: its props do not change with it.
  useLanguageGeneration()
  const ask = fold.needs !== null
  const rule = <span aria-hidden="true" className="h-px min-w-4 flex-[1_1_24px] bg-border" />
  return (
    <div className="px-4 pt-10 mx-auto w-full" style={{ maxWidth: 'var(--mc-content-width, 900px)' }} data-own-turns-fold={fold.id}>
      <button
        type="button"
        aria-expanded={fold.open}
        onClick={() => onToggle?.(fold)}
        data-testid="own-turns-fold"
        className={`group/fold flex w-full items-center gap-2 md:gap-3 px-0 py-0.5 text-[12px] leading-5 text-muted hover:text-text bg-transparent border-none cursor-pointer transition-colors ${ask ? 'flex-wrap gap-y-px md:flex-nowrap' : ''}`}
      >
        {rule}
        <span className={`${ask ? 'contents md:flex' : 'flex'} min-w-0 items-center justify-center gap-x-1.5`}>
          <span className="inline-flex shrink-0 items-center gap-1.5 whitespace-nowrap">
            <ListFilter size={12} aria-hidden="true" className="shrink-0 opacity-70" />
            {i18nT('pages.chat.ownTurns.fold_count', { count: fold.count })}
          </span>
          {ask && (
            <>
              <span aria-hidden="true" className="hidden opacity-50 md:inline">·</span>
              <span className="order-last inline-flex min-w-0 basis-full items-start justify-center gap-[5px] px-2 text-needs md:order-none md:basis-auto md:items-center md:justify-start md:px-0" data-testid="own-turns-fold-needs">
                <Hand size={12} aria-hidden="true" className="mt-1 shrink-0 md:mt-0" />
                <b className="shrink-0 whitespace-nowrap font-semibold">{i18nT('pages.chatSidebar.needs_you_status')}</b>
                {!!fold.asks && (
                  <span className="shrink-0 whitespace-nowrap">
                    <span aria-hidden="true">· </span>{i18nT('pages.chatSidebar.needs_you_open_count', { count: fold.asks })}
                  </span>
                )}
                {fold.needs && (
                  <span className="min-w-0 whitespace-normal text-left text-text md:truncate">
                    <span aria-hidden="true">· </span>{fold.needs}
                  </span>
                )}
              </span>
            </>
          )}
          <span aria-hidden="true" className="opacity-50">·</span>
          <span className="inline-flex shrink-0 items-center gap-0.5 underline-offset-2 group-hover/fold:underline">
            {fold.open ? i18nT('pages.chat.ownTurns.fold_hide') : i18nT('pages.chat.ownTurns.fold_show')}
            <ChevronRight size={11} aria-hidden="true" className={`shrink-0 transition-transform duration-150 motion-reduce:transition-none ${fold.open ? 'rotate-90' : ''}`} />
          </span>
        </span>
        {rule}
      </button>
    </div>
  )
}

export default memo(OwnTurnsFoldLine)
