import type { CSSProperties } from 'react'

/** The small pie before "N of M stories merged": the merged share filled in the
 *  theme's green over a quiet track. A data mark drawn from the two counts, not an
 *  icon: a disc whose fill is a conic gradient (`.crew-board-ring`). The words
 *  beside it say the same numbers, so it is hidden from screen readers. */
export default function MergedRing({ done, total }: { done: number; total: number }) {
  const share = total > 0 ? Math.min(1, Math.max(0, done / total)) : 0
  return (
    <span
      aria-hidden="true"
      className="crew-board-ring shrink-0 self-center"
      data-testid="board-merged-ring"
      data-share={share.toFixed(2)}
      style={{ '--crew-board-ring-share': `${share * 360}deg` } as CSSProperties}
    />
  )
}
