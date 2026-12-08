/**
 * The folded-row look the transcript uses for a step it keeps closed: the
 * full-width header button, the open body behind its inset rule, and the small
 * accent link under it. One copy, read by the folded tool / reasoning group
 * (`CollapsibleToolGroup`) and by a Bot chat's folded agent message
 * (`components/chat/AgentFoldRow`), so the two rows cannot drift apart.
 *
 * @module pages/chat/foldRowClasses
 */

/** The header button, without its ring colour (the caller picks it by state). */
export const FOLD_ROW_HEADER_CLS =
  'flex items-center gap-2 px-3 py-2 rounded-md text-[13px] leading-5 font-mono text-muted bg-card ring-1 ring-inset forced-colors:border cursor-pointer transition-all w-full text-left'

/** The header's ring at rest. */
export const FOLD_ROW_RESTING_RING_CLS = 'ring-border hover:ring-border-strong'

/** The open body: indented under the header, behind the 2px inset rule. */
export const FOLD_ROW_BODY_CLS = 'mt-1 ml-4 pl-3 shadow-[inset_2px_0_0_0_var(--border)] forced-colors:border-l-2'

/** The small accent link in an open body ("View full activity", "Hide"). */
export const FOLD_ROW_LINK_CLS = 'text-[12px] leading-5 text-accent hover:underline cursor-pointer font-body'
