# On this fork a labelled question waits in an installed app's store until it is answered, withdrawn or set aside

Decided by: the owner of this fork
Date: 2026-12-02
Supersedes: 2026-09-13-options-are-read-from-the-newest-reply-only.md (for labelled question lines on this fork only; that entry stands for `[OPTIONS:]` asks here, and in full for upstream)

## Decision

On this fork, when an installed app declares a store of waiting asks
(`contributes.waitingAsks`) and that store knows a chat, the sidebar's "Needs
you" counts the chat's waiting question records from the store instead of the
question labels of the newest reply: a question stays counted while its record
waits, and leaves when the person answers it, when it is withdrawn, or when the
person sets it aside. With no store, or no record for the chat, the
newest-reply rule applies as before. `[OPTIONS:]` asks, approvals and question
cards are unchanged.

## Why

- A question asked once left the count with the next reply, so an agent had to
  repeat every open question in each reply to keep it in front of the owner.
  The owner ordered the count to follow the record of the question.
- An answered question must not light a chat again because a later reply names
  its label; only a record tells answered from open.
- One store, owned by the app that builds it: Kiro Crew keeps no copy of a
  question and writes nothing to the store.
- Known gap, accepted: the store is a file of the person's own user, and the
  standard sandbox tier does not fence a shell, so an agent's shell can write
  it. A forged row can light or clear a "Needs you" row. It grants nothing, the
  transcripts the store is rebuilt from are fenced no better, and a rebuild
  removes the row. No sandbox seal is added for it.

## Evidence

- The owner's order, given on 2026-12-02 in a private channel to the fork's
  maintainers. There is no public link to it.
- The pull requests of this fork that add the manifest field, the reader and
  the press name this entry.
