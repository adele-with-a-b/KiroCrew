import type { ChatMessage } from '../../types'

export const SOFT_STOP_DEBOUNCE_MS = 150

/**
 * Literal present in every `spawn_run` launch result, in both output shapes
 * (bare text and the MCP result envelope).
 *
 * Shared because two layers need the same gate: `chatSlice.sseToolResult` uses
 * it to decide whether a tool result is worth copying onto the tool message's
 * meta at all, and `SubagentRunCard` uses it as a cheap reject before parsing.
 * Tool output can reach the server's 1 MB cap and `state.messages` is not
 * capped the way `toolLog` is (`TOOL_LOG_CAP` entries), so a blanket copy would let a long
 * turn grow the heap without bound.
 */
export const SPAWN_LAUNCH_MARKER = 'subagent(s).'

/** Entries a slot's tool log keeps: `sseToolActivity` drops the oldest past this. */
export const TOOL_LOG_CAP = 100

export type TurnItem =
  | { kind: 'single'; msg: ChatMessage; idx: number }
  | { kind: 'group'; msgs: ChatMessage[]; startIdx: number }

/**
 * A fold line of the "Only my messages" view: one run of consecutive turns
 * nobody typed, drawn as one line (`ownTurnsFold.ts`).
 */
export interface OwnTurnsFold {
  /** The line's row identity: stable while turns join the run at its end. */
  id: string
  /** One id per turn in the run. The line is open while the reader has opened
   *  any of them, so a run that grows stays as the reader left it. */
  members: readonly string[]
  /** The prompt ids of the turns whose rest this line holds after a drawn row:
   *  the line is open while the reader has opened the line of any of them, and
   *  "Hide" on it removes them too, so a turn's lines close together. Absent
   *  on a line that holds no such rest. */
  promptIds?: readonly string[]
  /** Turns in the run. */
  count: number
  /** Open: the line is a header and the run's rows follow it as rows of their own. */
  open: boolean
  /** The label and first words of a question that waits on the person, as the
   *  sessions list shows them; `''` when the line says it waits with no words
   *  (the record gave none, or the oldest's row is drawn); null when the line
   *  says nothing of a wait. */
  needs: string | null
  /** How many asks wait, on the line nearest the composer, when the record
   *  names no row or one that is not loaded, or names a drawn row while more
   *  than one waits and the line's run starts after it (`ownTurnsFold.ts`).
   *  Absent on every other line. */
  asks?: number
}

export type DisplayItem =
  | TurnItem
  | {
      kind: 'turn'
      items: TurnItem[]
      complete: boolean
      /**
       * Set on a fold line of the "Only my messages" view and on nothing else.
       * Closed, `items` holds every row of the folded run, so a jump to one of
       * them lands on the line; open, `items` is empty and the rows follow.
       */
      ownFold?: OwnTurnsFold
      /**
       * This turn is the INTERIM work of a sub-agent fan-out: everything the
       * agent emitted between the user's prompt and the synthesis turn that
       * restates it. Set by `groupDisplayItems` when it sees the synthesis
       * injection, and read by TurnBlock, which folds the whole region behind
       * one toggle so the reader lands on the synthesis instead of on N
       * per-completion summaries that say the same thing.
       */
      interim?: boolean
      /**
       * A person's message opened this block: the row the grouping started it
       * on (for an interim region, the prompt that started the region; for a
       * block opened on a sub-agent completion or a synthesis row, the row
       * that opened the run turn it lands in, a prompt or a turn-opening
       * inject, never a steer)
       * belongs to a turn `turnOwners` does not read as `other`, so a message
       * they typed, a steer they sent into a running turn and a row that
       * continues their turn all count, and so does a turn whose owner cannot
       * be told (`createPersonMarker`). Set by `groupDisplayItems` and by
       * ChatMessageList under `personBlocks`, and read by TurnBlock, whose fold
       * then leaves every text row of the agent's in view. Absent on a block
       * automation opened, and on every block a builder that sets no mark
       * builds: a ChatMessageList whose host passes no `personBlocks` (an
       * app's, the search preview's) and the MCP App promotion pass
       * (`transcriptRows.ts`).
       */
      byPerson?: boolean
    }
