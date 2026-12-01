# Escape in the message box stops the running turn on this fork

Decided by: the owner of this fork
Date: 2026-12-01
Supersedes: 2026-11-24-escape-in-the-message-box-does-not-stop-the-turn.md (on this fork only; upstream's entry stands for upstream)

## Decision

On this fork a bare Escape in the message box stops the running turn, as the
Stop button does, once nothing else that answers Escape (a picker, a
dictation, an approval, an open dialog or a side-panel surface that answers
it, IME composition, voice read-back, an in-flight optimize, which Escape
cancels alone) has taken it; with no turn running Escape does what upstream's entry says, and the Stop
button, its tooltip, the shortcuts reference and the absence of the
second-Escape setting stay as upstream has them.

## Why

- The fork keeps the behaviour its owner uses every day across the move to
  release v0.14.0, which took it away.
- The case upstream's entry names (one Escape meant to close the chat side
  panel stopped the reply) stays as it was before the move. A side-panel
  surface that answers an Escape typed in the message box (the file preview,
  the chat's history search) takes it and the turn runs on. The artifact
  panel and the activity viewer do not answer that Escape, so with either
  open, Escape in the message box stops the reply and the panel stays open.

## Evidence

- The owner's answer, given on 2026-12-01 in a private channel to the
  fork's maintainers. There is no public link to it.
- Upstream pull request 42216 removed the stop; this fork restores it in the
  composer's Escape gate, `website/src/components/chat-input/optimizeEscape.ts`.
