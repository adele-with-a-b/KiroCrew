# Work items: acceptance kinds and a worked example

Moved verbatim from the goal-conductor `SKILL.md` core; the core says when to read each part.

## Assertable

2. **Assertable** — you can name its completion condition *now*, before
   dispatching, as one of the evaluator's kinds: `pr_checks` (a non-draft
   PR's checks all green), `pr_merged`, `edition_check`, `git_commit` (a
   local branch has a commit past a base sha), `file` (a path existing) or
   `human_approval` (the user accepts it). For `pr_checks` and
   `pr_merged`, always set `repo` to `owner/name`, with `repo` required.
   **There is deliberately no "run this command" kind**, so "the test suite
   passes" is expressed as `pr_checks` on the PR that carries the work — CI
   runs the suite, and its verdict is the one that counts. If an item's
   completion genuinely cannot be stated as one of these, it is not
   assertable: make it a `file` item (a report the worker writes), or
   `human_approval` only when a person must judge the result; never invent a
   condition. Before you write a kind you have not used in this goal, read
   `<this skill's dir>/references/acceptance-kinds.md` (each kind's object and verdicts; how a
   `human_approval` item is asked and settled is in `references/rare-cases.md`).

## Worked example

Worked example — goal "resolve this repo's open issues":

| Candidate | Verdict |
|---|---|
| Triage the open issues | Yours. One API read plus a classification; not worth a session's context. |
| Queue the actionable ones | Not a task. It is triage's completion condition. |
| Fix issue #N, label it | **Work item** — one per issue; issues meant for one PR are one item. |
| Check status and pick the next round | Yours. This is the control loop. |
| Advise the user on issues nobody can action | Not a task. Run the needs-human checklist (Stop conditions). |
| Write the summary report | Yours. A fold over the ledger. |

## Plan the board: backlog, sprint, releases

The Crew panel shows your board in Jira shape: epics split into stories and
tasks, a ranked backlog, the sprint (your round), and releases. Write it with
`work_ledger_record` (docs/work-ledger.md, "The board plan"):

- Store work you are not starting yet with `action=create` and
  `plan={"backlog": true, "level": "story", "parent": "<epic it_ id>"}`. An
  epic is `plan={"level": "epic"}` and is never dispatched; its stories are.
  A sub-task is `plan={"level": "task", "parent": "<story it_ id>"}`: the
  story's worker does it, and you move its step as that worker reports. None
  of these takes a seat in your concurrency cap, and none can be bound.
- Write an item's early steps with `plan={"step": ...}`: `todo`, `mocks`,
  `build`. The rest move by themselves on each read: a worker's report with a
  `pr` shows `review`, an accepted item with a PR shows `merged`, and a merged
  item whose release is `shipped` shows `released`. Name its release with
  `plan={"release": "0.5"}`, and record the release itself with
  `action=release release={"name": "0.5"}`; `state: "shipped"` once it ships.
- **The person's drag sets the backlog order, and it outranks yours.** When a
  seat frees, pull `conductor.next_pick` from your `work_ledger_read`: never
  another backlog item. Pull it with `action=plan plan={"backlog": false}`,
  then `session_create`, `bind` and seed as the separate steps below
  (`work_dispatch` always creates a new item).
- **A story no worker is on is a backlog row**, even one you never planned:
  the board shows it there and `next_pick` can name it. To show a story in
  the sprint before its worker binds, write `plan={"backlog": false}`.
