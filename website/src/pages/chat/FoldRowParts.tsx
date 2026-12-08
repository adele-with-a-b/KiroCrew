/**
 * The two marks a folded row's header leads with (`foldRowClasses.ts` holds its
 * classes): the chevron that turns as the row opens, and the running dot that
 * takes its place while the row's work runs. Shared by `CollapsibleToolGroup`
 * and a Bot chat's `AgentFoldRow`.
 */
import { ChevronRight } from 'lucide-react'

/** Lucide, never a text glyph, and decorative: the button's label carries the
 *  name. 13px matches RecoveryCard and CompactionCard, so stacked rows share
 *  one chevron column. */
export function FoldChevron({ expanded }: { expanded: boolean }) {
  return <ChevronRight size={13} aria-hidden="true" className={`flex-shrink-0 transition-transform duration-150 ${expanded ? 'rotate-90' : ''}`} />
}

/** The pulsing dot a row shows while its work runs. With no `label` it is
 *  decorative, for a row whose visible text already says it runs. */
export function FoldRunningDot({ label }: { label?: string }) {
  return <span className="w-2.5 h-2.5 rounded-full bg-ok animate-pulse flex-shrink-0" aria-label={label} aria-hidden={label ? undefined : true} />
}
