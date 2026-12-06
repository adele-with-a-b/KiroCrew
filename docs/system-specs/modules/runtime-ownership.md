# Runtime Ownership — Design Document

## Overview

One agent runtime is one operating-system process, and one process can serve
several sessions. Everything in this spec follows from that sentence. A pid names
a process, never a session, so any code that reads a pid to mean "this session's
runtime" is making a statement about the wrong subject as soon as a sub-agent's
session sits beside its principal's on one process: a teardown ends a neighbour's
live process, a retry budget is charged to a session that did nothing wrong, a
stall verdict is derived from a co-tenant's activity.

The model is three rules:

1. **A pool owns the process.** `runtime_ownership.RuntimeOwnership` places a
   session on a runtime and hands back a lease. A session never names a pid.
2. **Anyone who may end a runtime holds a lease; anyone who is merely using one
   holds a tenancy.** `runtime_ownership.RuntimeTenancy` is the second table,
   because the two claims are held by different parties and answer different
   questions.
3. **Exactly one function decides whether a runtime may die.**
   `runtime_ownership.authorize_runtime_kill` asks both tables and records who
   fired. Every other path asks it first.

What this spec owns: the two ownership tables, the kill gate, death
classification, the kernel-versus-registry reconciler, the pid-shaped guards, and
the asymmetries between platforms. What it does not own: the session registry and
the sweep that drives the cleanup tick ([session.md](session.md)), the eight-step
peer check on a shared pid ([dashboard-token-auth.md](dashboard-token-auth.md) §
*Unix-socket transport: kernel-attested `X-Session-Key`*), and the threat model
([security.md](security.md)).

`runtime_ownership` imports nothing from `kiro_crew`. It is a leaf on purpose:
`session_pid` is the pid-bookkeeping leaf and calls the gate, so an import in the
other direction would close `session_pid → acp → acp.runtime → session_pid`.

`session_pid` is a facade over sibling owners (`kiro_crew._facade_mirror`): every name still
resolves as `kiro_crew.session_pid.<name>`, and a patch through it reaches the owner that
reads the name. New work goes to the owner of its responsibility:

| Module | Owns |
|---|---|
| `src/kiro_crew/session_pid.py` | the reaper's passes over the tracking files (`cleanup_orphaned_sessions`, `_sweep_pid_entries`, `_periodic_pid_sweep`, `_kill_confirmed_and_writeback`, `_cleanup_orphaned_mcp_servers`, `cleanup_orphaned_session_roots`), the kill phase of the orphan sweep (`kill_orphan_mcps`), and the two tree kills that walk descendants through the ACP layer (`_kill_pid_tree`, `_kill_orphan_work_tree`) |
| `src/kiro_crew/session_pid_tracking.py` | `kiro_pids.txt` and `kiro_session_pids.txt`: paths, locks, reads, atomic rewrites, track and untrack; the start-token and age probes; the sweep-protected pid registry |
| `src/kiro_crew/session_pid_harness.py` | whether a pid is a managed agent runtime, read from its command line (`_is_managed_agent_process` and the marker sets) |
| `src/kiro_crew/session_pid_orphan_scan.py` | the untracked-orphan predicates, the environ markers they read, the tracked-pid snapshot, the untracked-runtime report, and the find phase (`find_orphan_mcp_candidates`) |
| `src/kiro_crew/session_pid_provider_kill.py` | the synchronous teardown of a leaked provider (`_sync_kill_provider`: the gate, the commit, the identity-pinned group and descendant signals), the orphaned spawn-group signalling (`signal_orphaned_spawn_group`, `_signal_orphaned_runtime_group`), and `_tracked_child_has_runtime_identity`, the argv check that the vouched members of the ACP runtime's group signalling must pass, and so must a tracked `kiro_pids.txt` child reparented to a `systemd` subreaper in the facade's `_cleanup_orphaned_mcp_servers` |
| `src/kiro_crew/session_pid_orphan_kill.py` | the unreachable-gatewayd, browser-daemon and MCP-subtree orphan kills, and their security event log records |
| `src/kiro_crew/session_pid_mappings.py` | pruning stale `session_pid_<pid>` and `session_token_*` identity mappings |
| `src/kiro_crew/session_pid_rss.py` | a session tree's resident memory, and the leftovers of a runtime's session: processes in it that its live tree does not reach (`find_session_leftovers`), ended only through `platform_compat.terminate_pids_pinned` (`end_session_leftovers`). They are not runtimes, so no lease or tenancy covers them and the runtime gate is not asked; `session_cleanup_leftovers` decides when (after a recycle once the root is gone, or mid-turn behind `session.watchdog_end_leftovers_mid_turn`), and so do `AcpRuntime.kill`, `AcpClient.shutdown` and every other stop of a live `AcpClient` (`runtime_tree_kill.kill_ending_session_leftovers`: read before the kill, ended once the root is gone) |
| `src/kiro_crew/session_memory_guard.py` | the host memory guard's pass at critical memory (`rfc-host-memory-guard.md` §4): which tool tree under a session runtime it may stop (`scan`, `pick`: the largest topmost test-runner tree, else the largest shell-rooted tree, never a runtime, pool spare, companion, in-flight launch, managed harness, MCP root or the gateway), and the stop itself (`stop`), only through `platform_compat.terminate_pids_pinned`, so Linux only. It never ends a runtime, so no lease or tenancy is asked |

### What the model is made of

| Mechanism | Where it lives |
|---|---|
| The lease table, and a lease taken where a chat session joins the registry | `runtime_ownership.RuntimeOwnership`, `acquire_session_lease` |
| The tenancy table, so a party that cannot hold a lease is still defended | `runtime_ownership.RuntimeTenancy`, `claim_runtime_tenancy` |
| The one gate, and the release-before-signal rule every kill path obeys | `runtime_ownership.authorize_runtime_kill`, `process_identity.release_teardown_lease` |
| One death classified once, read by every tenant of the process | `runtime_death.announce`, `caused_by_this_session` |
| The kernel compared against the registry, in both directions | `runtime_reconcile.RuntimeReconciler`, `session_scope_reap.instance_slice_pids` |
| One client-side identity ladder, and a pid mapping that records its tenants | `mcp_caller.resolve_own_identity`, `session_pid_sig.read_session_pid_mapping` |
| Liveness attributed per probe rather than claimed per module | `acp.liveness.LivenessOracle` |
| A cgroup scope named after the runtime that holds it | `sandbox.scope_unit_name`, `name_scope_unit` |
| Two counts of the pattern being removed, each allowed to fall only | `test/test_kill_chokepoint_ratchet.py`, `test/test_pid_reader_ratchet.py` |

## The model

### Leases

`RuntimeOwnership.acquire(key, session_key, spawn, cap=...)` returns an
`Acquisition`. Placement prefers the runtime this session key last landed on while
it is alive and has room, then any compatible runtime with room, then `spawn()`.
Room means an entry not closed to joins (`RuntimeOwnership.close_to_joins`)
with fewer than `cap` leases, AND that no lease on that runtime is this
session key's own (`_Entry.admits`). A runtime lives while at least one lease is
outstanding; the **last** release hands it back for teardown and every earlier
release only drops a reference.

**One session key per process.** The allocator starts one session twice at once on
purpose — it carries a race budget, and a person's FOREGROUND claim deliberately
does not join a BACKGROUND start but cold-starts at its own priority — and both
starts resume the SAME persisted session id. On one process that id is a single
slot: the two `session/load` calls share `_load_replay_frames[sid]` and
`_session_queues[sid]`, so the load that reads the counter second finds no
replayed turn, calls `evict_session(sid)`, and removes the winning start's live
native session and its response routing while that start still holds its lease.
So the second start founds its own process, which is also what every start does at
`cap=1`. The exclusion is on the LEASE, not on the session: once the race loser
releases, that chat rejoins the runtime its history is on. Each start still mints
its own lease and is still releasable on its own.

`cap` defaults to `runtime_ownership.CHAT_RUNTIME_CAP`, which is **1**. At that cap
no entry holding a lease has room, so every acquisition spawns and every release
is a last release — byte-for-byte the unshared behaviour, with the claim recorded.

A chat start may pass a larger cap, and that is the one path that does: chat
runtime sharing, behind the `chat_runtime_sharing` feature preview
(`dashboard.feature_previews`), off by default. `acp.chat_runtime_sharing`
supplies what this module deliberately does not decide. `chat_sharing_ineligible_reason`
says WHICH sessions may share: the preview on, a backend in
`ACP_BACKENDS_CHAT_RUNTIME_SHARING` (asked separately from the subagent
`ACP_BACKENDS_SESSION_SHARING`, because it is the chat teardown this membership
asserts is safe), on KAS an engine `kas_chat_sharing_ready` accepts, no session
environment, persistent memory mode, a dashboard chat origin, and for a Bot (crew
member) session a tree root that is the same member on the same memory store.
`ChatRuntimeKey` is the compatibility key they share ON. It carries the session
tree's root (`share_tree_root_of`, the top of the creator chain the slot list nests
on, read once at the start) and the session's member and store, so sessions share
only inside one tree and two Bots never share. On KAS it leaves out the agent, its
spec generation, the model and the effort, which KAS takes per session. On claude it
leaves out the same fields (`CLAUDE_PER_SESSION_FIELDS`): the spawn reads none of them,
and each session writes its own settings seed and envelope from its own agent and
model, after the spec freshness gate for its own agent (`ClaudeHarness.prepare_session`).
Only a harness whose founder's spec decides the process's tool surface keys the spec
for it (`keys_tool_surface`, KAS). `chat_runtime_cap`
reads `agent.chat_runtime_sharing_max_sessions`, forced back to `CHAT_RUNTIME_CAP`
whenever the preview is off. With the preview off the paragraph above is the
shipped behaviour exactly.

An **eligible sharing** chat start takes its lease in
`providers.chat_share.ChatSharePlacement.place`, before the provider exists,
because there the placement decision and the spawn are one act — a decision taken
after the spawn could only register a process that already exists. It hands the
lease to `AcpSessionProvider` as `runtime_lease`, so `acquire_session_lease`
finds one held and returns. Four inputs a running process cannot shed (the agent
spec generation, the account era, the governed sandbox tier and the
SSH_AUTH_SOCK-forwarding consent) are keyed before the acquisition and re-read
after it; a mismatch releases and retries on the fresh key, and a joiner also
passes the fork-governance admission the founder passed inside `spawn()`. The key
carries the raw `agent.sandbox` value the spawn starts with beside the governed
tier, so a chat recycled for a stricter value founds its own process rather than
rejoining one spawned at a looser raw value with the same governed tier. A field
the key cannot OBSERVE never compares equal to the same absence elsewhere: an
empty era read becomes a token unique to that start, so it founds its own process.
Such a provider carries `shared_runtime=True`, which selects a third teardown arm
(`_shutdown_shared`): it releases, evicts its own session while keeping the resume
record (KAS's `session/close` via
`keep_record_on_teardown`), and kills only the runtime the release hands back.

**A founding `spawn()` holds nothing.** The table's bookkeeping — entries, the
lease index, the last-runtime map, foundings in flight — is only read or written
in stretches with no `await`, which on one event loop is what keeps it consistent
and what keeps a cancellation from landing mid-change; there is no registry lock.
`spawn()` runs outside every such stretch, so a real launch (admission wait,
subprocess, ACP handshake) never makes an unrelated `acquire` or any `release`
wait, and founding starts on different keys overlap. A miss registers a per-key
founding; a same-key arrival waits on it only while the launching runtime will
still have room for it (founder plus waiters below `cap`) and only while its own
session key is not already reserved on that launch, and otherwise founds
concurrently, because waiting would just serialize two launches — or, for a
session key already reserved, buy a launch the arrival may not join and then
leave, which for a foreground claim racing a background start is the exact wait
the allocator's priorities exist to avoid. At `cap=1` nobody ever waits. A waiter
is shielded from the founder's fate: it wakes on success,
failure or cancellation alike and re-picks, founding itself if it must, so a
founder's error is never handed to another session. Every exit from the founder
clears the marker and wakes its waiters; a runtime is published in the same
synchronous stretch in which `spawn()` returns, so no cancellation point lies
between a spawned runtime and its entry.

**A chat's scratch tree is not part of the sharing key.** A resumed chat binds the
scratch tree it was recorded in, and sessions of one tree recorded one directory
per process they ran on, so keying the directory split a tree again after every
restart. Sessions of one tree share by `tree_root` alone; a joiner runs in the
directory the process it joins mounts, and that directory is what it records for
its next restart. A joiner's earlier recorded directory is not mounted. `ChatSharePlacement.place`
holds it for the sweep's grace window before the acquisition, and right after a join adds the
joined process to its owner marker (`_keep_unmounted_scratch`, with a WARNING naming the
session), so it stays on disk while that process runs and is then swept by the ordinary rules.
Unless the owner marker then reads back naming the joined process, the join is given up, and the session
founds its own process, which mounts the directory. The founding records the entry it published, and a woken waiter
takes that entry (when it has room and is alive) before re-picking, so two
restarts of one tree waiting on one launch still land on one process.

On the **chat** registration path a lease means the same thing as registry
membership, which is why it is taken there rather than at provider start:
`session_allocation.SessionAllocationService._get_or_create_impl` calls
`acquire_session_lease` immediately after the session enters `self._sessions`.
Before that line no tenant exists, which is why every earlier cleanup path in
`session_allocation.py` and its `session_allocation_parts/` owners may kill unconditionally.

That equivalence holds for chat and nowhere else, and the difference matters to
anyone reading a lease count as a tenancy count. `acquire_session_lease` is reached
from the chat registration path alone: `open_task_session` registers a session
without one, the task-run path forces `_owns_runtime = False` on the provider it
hands the runtime to, and a companion runtime is spawned bare. So a
**sub-agent-shared** runtime holds no lease, `outstanding_leases` reads 0 for a
perfectly healthy one, and what defends it is a tenancy. A mechanism keyed on
lease absence would end a task run's runtime at the close of its first step.

A **chat-shared** runtime is the other way round: each of its chat sessions holds
its own lease, so `outstanding_leases` reads the number of chats resident on it,
and a sub-agent mid-turn on that process adds a tenancy on top. Both are holders
the gate refuses a kill for, which is why the reset path's "is this process still
in use" question (`session_lifecycle_parts.teardown._pid_is_still_held`, asked only
for a shared chat session) reads both tables, and why the RSS watchdog scales its
ceiling by the leases on a pid (`session_cleanup_spare.rss_limit_for`).

### Shared chats never wait for each other

A chat must not wait for another chat's turn, so chat sharing is offered only
where the engine itself runs the chats on one process in parallel, and Crew adds
no turn lock of its own.

**kiro-cli is not a chat-sharing backend.** kiro-cli emits some session-control
frames without a `sessionId`: a compaction, a `/clear` and an agent switch are
`session/update` frames for the ONE session whose turn triggered them, but the
frame does not say which. The reader loop delivers such a frame to every session
queue, marked `fanout_no_owner`. Chats sharing a kiro-cli process would have to
take turns for each frame's producer to be unambiguous, so a kiro-cli chat keeps
its own process with the preview on (`backend_not_chat_shareable`).

**KAS** names the session on every `session/update` and keeps its own turn order:
one turn per session (a second prompt to a busy session is steered into its
running turn, since `@kiro/agent` 0.66.91). From 0.66.104 (kiro-agent#3741) turns
of different sessions also run in parallel: only a spec-generation turn waits for
the engine's single model slot. Older engines (0.66.91 in kiro-cli 3.1.0, 0.66.102
in kiro-cli 3.2.1) make every Crew custom-agent turn wait in that slot, so shared
chats there would answer one at a time. `kas_chat_sharing_ready` therefore admits a
KAS start only when the engine its route will run is at or above
`KAS_CHAT_SHARING_MIN_ENGINE` (0.66.104): on the bundle route the installed pinned
bundle's install record, on the relay the `@kiro/agent` manifest in kiro-cli's
own `kas/<version>-<sha256>` extract for the kiro-cli version Crew spawns. The
kiro-cli version alone does not count, and an engine version that cannot be read
(no extract yet, no installed bundle) keeps one process per chat
(`kas_engine_not_shareable`).

**Each harness has its own switch under the preview.** The table is
`agent_sdk.backends_sessions.CHAT_RUNTIME_SHARING_HARNESSES`: one row per harness
that may share chats, with the default of its switch (KAS: on). The switch is
`agent.chat_runtime_sharing_harnesses.<harness>`, shown under the preview's row in
Settings > Developer > Feature previews only while the preview is on. A chat may
share only when the preview is on AND its harness's switch is on AND every rule
above holds; a harness switched off keeps one process per chat
(`harness_switched_off`, checked before the KAS engine is read). Letting another
harness share chats is one row in that table.

The preview also moves KAS onto Crew's own pinned engine by itself
(`kas_route.REASON_SHARING_PREVIEW`), so it works from the Feature previews row
alone, without `agent.kas_bundle`. A stored Kiro CLI pick and the operator's
`KIROCREW_KIRO_BIN` keep their route. The first chat installs the engine and keeps
its own process; later chats share it. An engine that cannot be installed or
started is logged and the spawn continues on the default route, unshared. With the
preview off routing is unchanged.

### Tenancies

A lease is a claim by a party that MAY end the runtime. A tenancy is a claim by a
party that is using a process it may NOT end: a session-sharing sub-agent mid-turn
on its principal's runtime (`acp.session_provider.AcpSessionProvider._claim_shared_turn`
/ `_end_shared_turn`), and the OAuth mint child mid-exchange
(`connections.mint`). At `cap=1` a tenancy is the only way such a party is
represented at all, because an acquisition cannot join an occupied runtime. Above
that cap a chat co-tenant holds a LEASE instead (it may end the process once it is
the last holder), while a sub-agent and the mint child keep their tenancy: neither
may end the process at all.

A claim records two things: `holder`, a label written for the refusal log, and
`session_key`, the auth binding (`RuntimeTenancy.claim(target, holder=...,
session_key=...)`). Session claimers (a sharing sub-agent's turn, a task run) pass
their key; the OAuth mint child passes none and binds nothing. The claim is the
record that binds a sharing sub-agent's `X-Session-Key` to its process: a
sub-agent holds no lease, so without the claim nothing would place its session on
the pid (`tenant_keys_on_pid`, read through `session_keys_bound_to_pid`). So a
sub-agent turn whose claim cannot be recorded does not run: `_claim_shared_turn`
logs a warning and raises `AcpProcessDied`, the answer callers already handle by
getting another runtime, rather than running a turn whose every stub call would be
refused `peer_session_unbound`.

The two tables are separate for a reason a single refcount cannot express: a
tenancy has to outlive the lease. A principal's last release forgets the lease
entry, and that is the exact moment a co-tenant becomes undefended.

The scope of a sub-agent's tenancy is the **turn**, not the object's lifetime. A
turn is the interval in which ending the process destroys work that is never
retried; an idle sub-agent holding a claim for its whole life would pin a runtime
nobody is using.

A sharing `spawn_run` child on a **KAS** parent also holds one claim from its bind
to its provider's shutdown (`AcpSessionProvider.hold_shared_session`, taken in
`_bind_shared_handle`, released at the end of the shutdown through
`_end_shared_turn`). Between its `session/new` and its first prompt (the MCP
readiness wait) no turn defends it, and a parent recycle's kill there ended the
run as a runtime death with no retry. A run is not idle, and every path that binds
the child shuts its provider down, so the claim lasts as long as the run's session
does. When that refused kill leaves the process alive, the parent's own KAS session
is closed there with its record kept (`close_own_session_left_on_process`): KAS
holds a loaded session's lease in the process that loaded it, and the successor
that loads the parent session on a new process would otherwise have every turn
refused (`SessionHeldElsewhereError`) until the children finish.

A self-shield is not a tenancy. Every `AcpRuntime` shields its own pid as it spawns
and drops the shield only once its kill has succeeded, so
`session_pid._PROTECTED_PIDS` is held for the whole life of the very process its
owner is entitled to end. The gate therefore **never** reads it: doing so would
refuse every ordinary teardown and leak the process it declined to signal. A
tenancy is taken by a party that is not the owner, is named, and is released when
that party is done — which is what lets the gate refuse on its behalf without ever
refusing an owner.

### The shape in one picture

```
   session A ──lease──┐                          ┌── RuntimeTenancy ────────────┐
   session B ──lease──┼──► RuntimeOwnership      │ sub-agent turn  ─► claim     │
   session C ──lease──┘    (lease table,         │ OAuth mint      ─► claim     │
                            cap = 1 today)       │ kill owed ──► hand-back      │
                                 │               └──────────────┬───────────────┘
                                 │  placement / last release    │
                                 ▼                              │
                         ┌───────────────┐                      │
                         │ runtime pool  │  one runtime = one process
                         │  AcpRuntime   │  = one cgroup scope kirocrew-rt-<token>
                         └───────┬───────┘                      │
      every kill path            │                              │
   ─────────────────────────────►│◄─────────────────────────────┘
   session teardown              ▼
   dashboard reset-all   authorize_runtime_kill(target, reason=, caller=)
   cron run reaper         1. leases outstanding?  → REFUSED (release first)
   sub-agent reset ladder  2. tenancies outstanding? → REFUSED (debt recorded)
   scope reaper            3. note_runtime_kill: WARNING with caller + reason
   cleanup sweep                 │ allow
   reconciler                    ▼
                          kill seam: identity re-checked, then the signal
                                    │
                                    ▼  death detected once
                          runtime_death.announce ──► every tenant reads ONE record

   reconciler (every cleanup tick): kernel cgroup.procs  vs  the registry
        record with no process ──► retract, notify the holder once
        process with no record ──► count; kill only when all conditions hold
```

## The one kill gate

`authorize_runtime_kill(target, *, reason, caller) -> bool` returns a verdict and
does not kill. Ownership ("does anyone still need this runtime?") and identity
("is this pid still the process I recorded?", `process_identity`) are different
questions, and a caller that owns a careful escalation — a SIGTERM grace before
SIGKILL, a process group proved by a vouching member, a Windows tree pinned by
handle — keeps that escalation and asks the gate once, at the top. Folding them
together would mean re-resolving a process group from a pid at signal time, which
is the identity defect.

False means REFUSED, on either of two grounds:

- **Leases outstanding.** The caller holds a pid it does not own. A caller that
  legitimately ends this runtime releases its lease first and is then authorized;
  one that signals without releasing is refusing its own teardown. The gate
  therefore depends on every release site releasing first: a gate without them
  would decline every force-kill path and leak the process it declines to signal.
- **Tenancies outstanding.** Somebody who does not own the process is mid-flight
  on it. This refusal is not the caller's mistake — the owner may have released
  correctly — and the remedy is to let the tenant finish.

Both outcomes log at WARNING. The allow path logs through
`note_runtime_kill`, so there is one attribution implementation and the refusal is
the only thing the gate adds:

```
runtime_ownership REFUSED kill pid=<pid> leases=<n> caller=<caller> reason=<reason>:
  the process is still leased, so this caller must release before it signals
runtime_ownership REFUSED kill pid=<pid> tenants=<n> holders=<a,b> caller=<caller> reason=<reason>:
  a party that does not own this process is still using it
```

Two call sites are pinned by test, and the rest hold by convention. That
difference is load-bearing for anyone adding a kill path, so it is stated rather
than blurred:

| Call site | Enforcement |
|---|---|
| `session_pid._sync_kill_provider` — the funnel the session layer's hard-kill sites reach | `test_kill_chokepoint_ratchet.py`'s `ATTRIBUTED_KILL_PATHS`: must call the gate, must pass `reason` and `caller`, must act on the verdict |
| `acp.runtime.AcpRuntime.kill` | same |
| `cron_service.service.run_kill._sigkill_session` (bound as `CronService._sigkill_session`; it passes `caller="cron._sigkill_session"`) | convention |
| `session_cleanup._kill_authorized` | convention |
| `session_scope_reap._stop_and_signal_members` | convention |
| `subagent_manager.monitoring._reconcile_orphans_impl` | convention |
| `subagent_manager.terminal._sigkill_session_impl` | convention |
| `runtime_reconcile._default_authorize` | convention |
| `runtime_reconcile.RuntimeReconciler.reclaim_untracked` (through the same `_authorize` seam) | convention |

A convention site that drops its gate call is not caught: the primitive call it
still makes stays counted, so `BYPASS_SITES` does not move and the suite stays
green. Adding a site to `ATTRIBUTED_KILL_PATHS` is what promotes it.

Releasing before the signal is shared rather than re-implemented:
`process_identity.release_teardown_lease` releases the lease held by the teardown's
OWN subject — matched by the handle's pid and start identity, from the manager's
torn-down table and from the caller's captured pop — and touches no tenancy and no
other session's lease. It is best effort by design: a release that did not happen
costs an honest refusal, while an exception raised out of it would cost a wedged
process its only remaining kill.

The funnel also ends a registration that is not a lease. A provider reaching
`_sync_kill_provider` is being abandoned — its client's `shutdown` will never run —
so the funnel calls the client's own synchronous hand-back for its
`settings.local.json` seed (`AcpClient.release_settings_seed_claim`, resolved by
name so this leaf stays ignorant of the ACP layer). Without it the client's live
claim on that seed outlived the client for the life of the gateway and every later
session on the same work dir read the path as a live sibling's. The hand-back
follows the gate's verdict rather than running ahead of it, because a successor
that adopts the seed re-writes `permissions.defaultMode` on disk, and that must not
happen under a runtime that may still be running:

- **released** when the teardown is authorized and committed, immediately before
  the first signal (ahead of the grace, so a replacement spawn on the same work dir
  finds the slot free when it seeds); when there is no pid at all (a seed is
  written before the spawn publishes one, so the claim belongs to the client
  object and no runtime stands behind it); and when the recorded root is known to
  be gone or recycled (`_root_identity_refuted`: the pid names no process, or a
  live start identity was read and differs from the recorded one);
- **kept** while the gate refuses the kill because a lease or a tenancy still
  holds the runtime, and when the root's identity cannot be read (the pid exists
  but its start identity is unavailable, or none was recorded at spawn). A kept
  claim keeps the successor on the live-sibling rule — it declines its own seed
  rather than re-seeding the file — and is handed back by a later teardown of the
  same runtime or reclaimed as stale once this process exits.

Like the lease release it is best effort and never lets an exception out. Which
registrations it withdraws, and why the durable half, is the seed's own spec
([claude-code-provider.md](claude-code-provider.md) § *Session-scoped Claude
settings*).

### Kill owed, and the hand-back

A refusal on tenancy grounds would otherwise lose the teardown: the owner has
released, nobody will ask again, and the process outlives every record of it. So
the refusal records a **debt** on the claims it refused for
(`RuntimeTenancy.refuse_for_tenants`), and the last tenant out of a runtime that
owes one is handed the runtime back:

```
runtime_tenancy outcome=kill_owed_handback pid=<pid> holder=<holder>: ...
```

The count and the debt are one call, not a read followed by a write, because the
two can straddle the last tenant's departure and leave a debt owed by a process
that has no tenants — to be spent on whichever runtime holds that pid later. The
debt is keyed so it cannot migrate to a process that reuses the pid
(`test_runtime_ownership.py::test_refusal_debt_does_not_migrate_to_a_later_process_reusing_the_pid`).

A verdict is a statement about the past, so an authorized kill also takes a
barrier before it signals: `tenancy_epoch` is read right after the allow and
`commit_runtime_teardown` is called immediately before the first signal. A claim
that lands in between makes the commit fail and the kill is **abandoned**, because
the signal would land on a live turn that is never retried. A commit refused by a
live tenant records the same debt `refuse_for_tenants` does, on every live claim in
the same critical section, so the last tenant to leave is handed the runtime
(`test_runtime_ownership.py::test_a_teardown_refused_by_a_live_tenant_is_handed_back_by_the_last_one`). The provider killer (`_sync_kill_provider`) asks once more with `idle_only=True` when refused (live claims checked and the barrier raised under one lock, epoch not consulted): its provider is already out of every registry, so a refusal on the epoch alone would have no later drain. A tenant on the pid still refuses that second ask (`test_runtime_ownership.py::test_the_provider_killer_commits_once_the_turn_that_came_and_went_has_left`). A claim arriving after
the commit is refused with `RuntimeTeardownCommitted` rather than granted. The
barrier is dropped on every exit from the signal path, including a raise — a pid
left committed is one no tenant can claim for the life of the gateway.

## A death is a process event

`runtime_death.announce` is called ONCE, where the death is detected, and records
what the process was carrying at that instant. Every tenant then reads the same
record instead of re-deriving one, and the question a retry budget or a circuit
breaker asks is `runtime_death.caused_by_this_session(target)` — by handle, never
by pid, because a session that can name a pid can signal it.

One record is what keeps a single process death from costing N resets, N budget
charges and N unrelated accounts of why. A death on a shared runtime takes every
session on the process with it, several of them mid-prompt, and a tenant deciding alone has no way to tell that loss from its own failure.

The record carries two independent readings of co-tenancy, and both are needed.
`leases` is what the lease table holds; `acp_sessions` is how many ACP sessions the
process was actually multiplexing. A sub-agent runs on its parent's runtime and
holds no lease, so the registry alone would call that process single-tenant and
hand the parent the bill. The runtime alone would miss a tenant that has a lease
but has not opened its session yet. The lease reading is also not available on
every path, and the contract says so: on a REAPED death the return code is already
set, so the registry considers the runtime dead and the lease count is 0 whatever
it holds.

Tenants PULL the record rather than being pushed it. A tenant learns of the death
the way it already does — its poisoned session queue raises into whatever turn it
had — and reads the record while handling it. A tenant with no turn in flight has
nothing to recover and re-acquires on its next turn, which drops a dead runtime on
the way past. A sub-agent run parked on a wait cannot: nothing restarts an `AcpRuntime`
under it, so the sub-agent reaper asks that run's own handle each sweep and ends the run
([subagent.md](subagent.md), *Transient Retry (mid-stream 5xx) and dependency waits*).
There is deliberately no observer registry: a notification channel
with no subscriber is a mechanism whose first real consumer would have to redesign
it.

A shared death still has to bound recovery, so it is counted per session
(`note_shared_death` / `clear_shared_deaths`) as the substitute ceiling for the
per-session streak it is exempt from. A substitute ceiling must share the key and
the clearing point of the counter it replaces, or it never trips. Its contract:

- **Charge sites.** The typed recovery handlers (dashboard chat, task executor,
  cron, the Slack sub-agent path) and, for channel dispatchers that catch a failed
  turn generically, `messaging.dispatch.charge_turn_failure`. Only a process death
  the session did not cause (`caused_by_this_session` false) is exempt; every
  other failure charges the session's own counter.
- **Budget.** The re-queue is bounded by `max(own streak, shared streak)` against
  the same ladder limit, so a shared death never refunds attempts the session
  already spent.
- **Hand-over at the limit.** At the threshold the caller performs the actuator
  the counter stood in for (the same reset the breaker performs) rather than
  charging the session; the streak is cleared after that hand-over returns, and on
  any landed turn. Nothing refunds a charge.
- **Keys.** A session's own key; a cron job's streak is keyed `cron:<job.id>`.
- **Table bounds.** At most `_SHARED_STREAK_MAX_KEYS` (512) keys, evicting the
  least recently touched; a key longer than 256 characters is stored as a
  `sha256:` digest, never truncated.
- **User-facing strings.** When the shared ceiling is reached the dashboard says
  "The agent process this chat shares kept restarting — please retry."
- **Sub-agent guard.** A sub-agent whose provider died resets its parent only
  when `caused_by_this_session` is true; on a shared runtime's death the parent
  and its co-tenants are left alone.

Pinned by `test_runtime_death_is_a_process_event.py` —
`test_a_shared_runtimes_death_is_nobodys_single_failure`,
`test_co_tenancy_is_read_before_the_dead_flag_flips`,
`test_the_death_is_announced_exactly_once`,
`test_a_tenant_asks_by_handle_never_by_pid`.

## Reconciliation: the kernel against the registry

Every other sweep in the gateway asks "is this pid one I still need?" and asks it
of a record. `runtime_reconcile.RuntimeReconciler` asks the kernel instead, and
compares both answers in **both** directions, because each direction is a
different leak:

| Direction | What it means | Action |
|---|---|---|
| `owned_dead` | A record names a pid that is gone, or one the kernel gave to an unrelated process. | Retract the record; tell the holder once. The stranger is never signalled. |
| `unowned_alive` | A process runs in this install's own agent slice and no record claims it, and it is not excluded as sandboxed tool work (below). | Count it. Kill only when every condition below holds. |
| `owned_alive` | The healthy population. | Reported as the denominator. |

`unowned_alive` and `owned_dead` are the SLI, published so an operator sees a leak
while it is small; the actions are what makes a non-zero reading temporary rather
than permanent. `test/e2e/process_inventory.py` uses the same three names for the
same reconciliation read from outside the process, so a published reading and an
external inventory describe one host state in one vocabulary.

One qualification on that shared vocabulary: `resource_status.slice_ownership`
publishes `unowned_alive` as every unclaimed slice pid, while the reconciler's own
reading subtracts the tool-marker exclusion. On a host doing long-lived tool work the
two therefore disagree by design, and the larger number is not a fault — it answers
"what is unclaimed", where the reconciler's answers "what this arm can act on".

A recycled pid belongs in `owned_dead` and not in the healthy population, which is
what makes the reading a usable safety number: a record whose pid now names a
stranger is the exact input that turns a sweep signalling by pid into a kill of
somebody else's process.

Mounted on the cleanup tick at
`session_cleanup.SessionCleanup._reconcile_runtimes_hook`, built once and
retained across ticks because the two-pass confirmation IS its state. Two whole-pass
refusals come first, because a half-read pass is the dangerous one: a kernel
reading that cannot be taken, and a registry that cannot be read, each refuse the
entire pass rather than acting on the half that answered. An incomplete active-pid
union does the same.

A refused pass reclaims nothing and publishes no counts, so it surfaces at WARNING
(`SessionCleanup._note_reconcile_refusal`): once per
`RECONCILE_REFUSAL_WARN_INTERVAL_SECS` (3600s) while the same reason persists, at
once when the reason changes, with the exact reason at debug every tick. The first
supported pass after a refusal logs the recovery and re-arms the warning
(`_clear_reconcile_refusal`).

The registry is every record this process can read for the data home, because the
slice is scoped to the data home too: the manager's live-pid union, the MCP backend
pidfile, both tracked pid files across every gateway pid, and the app backend's own
process table. An app backend runs in the slice and is none of the others.
`apps.backend.running_spawned_backend_pids` names the root pid of each backend this
process spawned, while its `Popen` handle says the child is running: a child that has
not been reaped keeps its pid, so the number provably names the backend, and one that
has exited leaves the registry instead of reading as a dead runtime. Where this
gateway's own wrap inserted a forking sandbox launcher -- the Linux namespace
launcher, whose `Popen` root is the launcher parent and whose forked child is the real
server -- that root's direct children are named too, because the handle alone would
leave the server (a sibling in the same slice) claimed by nothing. The table is
in-process memory, never `app_backends.pids.json`. That file lives in the
agent-writable data home and is only the stale-reap's record, so reading it for
membership would let a written row make any pid owned. The table claims a spawned
backend's root process, plus the launcher's forked server child where the wrap forks:
an adopted backend, the processes a backend forks BELOW that server child, and a
backend another process on this data home spawned are not in it.

### Leaked untracked runtimes: read every pass, reclaimed only on a user confirm

`session_pid`'s report-only arm finds a managed runtime reparented to init with our marker and in neither pid file. For a `claude` argv0 it also needs a runtime flag in argv (`-p`, `--print`, `--output-format` or `--input-format`, `_CLAUDE_RUNTIME_FLAGS`), so a helper the Claude CLI starts for itself, such as `claude __otel-server`, is not reported, counted or offered for reclaim. Every pass copies its current hits into the reading as `leaked_untracked`, `leaked_rss_bytes` (each root counted with its descendants) and `leaked`, Linux only. No scheduled arm acts on them.

`RuntimeReconciler.reclaim_untracked` is the one path that may, and its only caller is the owner-only `POST /api/system/leaked-runtimes/reclaim` with `{"confirm": true}`. A candidate must have been reported by a sweep and be detected again on a complete tracked snapshot. Each condition can only withhold: tracked, protected, leased or claimed; not a managed harness; no spawn marker; younger than the age floor; a `KIROCREW_SPAWN_HOME` that is absent or names another data home (the marker is shared by every install on this uid, and a sibling's runtime is tracked only in its own pid files); a live session leader or group leader other than itself (the session id comes from `platform_compat.read_proc_stat`, so a leader whose name is not UTF-8 still reads as live); no readable `KIROCREW_SPAWN_INSTANCE`; or any live process outside its own tree carrying the same instance. The last one is what keeps a live runtime's descendant safe: the stamps are inherited, so that runtime itself holds the instance. The start identity is re-read before `authorize_runtime_kill` and pinned into `_kill_pid_tree`, under the tenancy barrier, at most `min(session.reconcile_max_kills, DEFAULT_MAX_KILLS)` trees per call. At a budget of `0` every candidate is refused "kill budget spent" and audited `refused`.

### Why an unowned process is counted before it is killed

Absence from the record is evidence that something is unclaimed, not evidence that
it is abandoned. The unowned population on a healthy host is dominated by processes
with perfectly good owners that no *session* record describes: a Playwright
chromium tree owned by a browser panel, `mcp start-server` processes owned by a
stub connection, sandbox shim wrappers owned by a spawn in progress. Killing on
first sight would take a user's live browser out from under them and call it a leak
fixed. Such processes are present on a healthy host at rest and grow under load.

One class leaves the population before any of that, in `_unowned` rather than by a
condition: a pid carrying the `KIROCREW_SANDBOX_TOOL` marker whose argv0 is **not** a
managed harness. The sandbox chokepoint stamps that marker on every tree it spawns, so
a build, an `npx` install or a provisioning run is identified as tool work by
exec-time state a same-uid process cannot forge on another process, rather than by the
argv0 the name test reads. Both conditions are required, because the marker describes
a tree while the argv test is per process: the chokepoint takes harness argv on purpose
(`is_kiro_cli`), and a marked tool tree can spawn a harness, so an orphaned harness can
carry the marker without being tool work and must stay reachable. The exclusion is
therefore exactly the population the argv condition withheld already — the arm's reach
is unchanged, and what it removes is their count in `unowned_alive` on every pass and
the withheld-reason audit rows each would write (a "first pass unowned" row, then a
"not a managed agent process" row, per process identity). It removes no gate allow or
attribution: condition 3 withholds a non-harness pid before the gate is asked, so none
was ever written for one.
It FAILS OPEN, unlike every condition below: an unreadable marker leaves the pid a
candidate, because a sparing that fails closed would widen what escapes the conditions
on doubt.

So a kill needs all of these, and any one missing leaves the process alone and
merely counted (`RuntimeReconciler._why_not_yet`, `_reconcile_unowned`):

1. the per-pass kill budget is not spent — `runtime_reconcile.DEFAULT_MAX_KILLS` is
   the shipped value and `session.reconcile_max_kills` bounds it, with a ceiling
   equal to that default so the setting can only lower the budget and never raise
   it; the budget is re-read on every cleanup tick. At `0` the arm evaluates the
   local conditions (two-pass confirmation, argv, spawn marker, age, unclaimed,
   no live owned spawn instance, unchanged identity), counts each full candidate in `would_kill`, and signals
   nothing. The ownership gate and the teardown barrier are deliberately not
   consulted there, so no kill authorization is logged. A reconciler that is wrong about a whole population is wrong slowly
   enough to be noticed;
2. it was unowned on the PREVIOUS pass too, keyed on pid **and** process identity
   so a recycled pid cannot inherit the confirmation;
3. its argv names a harness this gateway manages
   (`runtime_reconcile.process_is_a_managed_agent`, the kill seam's own recycle
   guard asked here at the decision point). Most of the unowned population carries
   the inherited spawn marker and is not a harness — a Playwright chromium tree, an
   `mcp start-server` broker, a sandbox shim, another install's interpreter — and
   the seam declines every one. A sandbox shim is declined for what it WRAPS, not
   for being a shim: on Linux the namespace launcher is the pid a real agent runtime
   is tracked under, so the gate steps over the launcher and asks its positional
   rules of the wrapped argv (see [session.md](session.md) §Reclaim identity) — a
   launcher around an MCP probe or an app backend still answers "not a harness", and
   one around `kiro-cli` answers that it is. Asked here they are withheld by name; asked only
   inside the seam, each first collects a gate allow and the attribution that allow
   writes. The seam still re-applies it last, because a pid can change hands
   between the two answers;
4. it carries this install's own spawn marker (`KIROCREW_SPAWNED`, via
   `runtime_reconcile.process_is_ours`), so it is ours to end;
5. it is older than `runtime_reconcile.DEFAULT_MIN_AGE_SECS` — the same
   registration window seen from the other side;
6. neither table claims the pid, and an unreadable table counts as claimed;
7. no live owned pid outside its own tree carries its `KIROCREW_SPAWN_INSTANCE`
   (`RuntimeReconciler._instance_held_by_live_owner`, refusal reason "its spawn
   instance belongs to a live recorded runtime"). The stamp is inherited, so a
   `kiro-cli` an agent's shell tool starts carries its parent runtime's instance
   while appearing in no record of its own, and would otherwise be killed while the
   session that started it waits on it. An agent an MCP server starts is the same
   case: the session's `kiro-cli` starts each server with its own environment, so a
   workflow runner the server detaches, and each agent that runner starts, carry the
   runtime's instance even after the server exits and the runner reparents to the
   user manager (`test_runtime_reconcile_mcp_descendants.py`). Only a holder this pass found recorded and
   alive, leased or claimed can shelter a candidate, so a leaked tree cannot shelter
   itself and a tree whose recorded runtime died is still reclaimed. The anchor set
   is rebuilt each pass; until it is, the condition withholds. An unreadable instance
   on the candidate adds no refusal (the confirmed reclaim already refuses such a
   runtime); an unreadable process table, once a holder matches, withholds;
8. its process identity has not changed since classification, re-read in the
   instant before the signal;
9. the gate allows it — asked LAST among the authorities, because the allow path
   writes the kill attribution, so asking earlier would record a kill that never
   happened;
10. the teardown barrier commits, so a tenancy claimed after the verdict abandons
    the kill.

What the kill line records is the seam's own COUNT over the tree it walked, not a
verdict about the root: the seam signals every managed descendant it discovered and
can still withhold the root's signal afterwards, so the log and audit name the
count and the tree rather than claiming the root was killed.

Every kill decision and phase is audited in the SEL with `session_key` `gateway`
and `tool_kind` `process_kill` (`process_identity._audit_kill`):

- sweep decision rows (`audit_kill_decision`) record `allowed` or `refused` per
  pid;
- sweep phase rows (`audit_kill_phase`) record `killed` or `failed` with resources
  `allowed=N killed=M`, written only once the signal's result is known;
- the reconciler records `refused`, `killed`, `failed` and `would_kill`.

`allowed` never means killed: a phase re-judges every candidate, so only a
`killed` row says a signal happened.

Two counting rules keep the SLI honest. A call the kill seam answers by signalling
NOTHING (its own managed-agent check refused) is not a kill: counting it would
spend the whole budget on the same lowest pids every pass, forever, while the
reading reported kills and nothing changed. And a withheld pid is audited on a
CHANGE of reason, not every pass — most of the unowned population is permanently
withheld, and one row per pid per pass would evict the history an operator needs.

The dead direction acts immediately and needs no second pass: forgetting a dead
pid harms nothing and the lease holder learns its runtime died instead of waiting
out a timeout. A single liveness probe saying DEAD is still not enough on its own —
an unsignalable pid is an unknown, not an absence.

Retraction is three-valued (`retracted` / `failed` / `not-mine`) rather than a
bool. A row owned by a concurrent CLI or a predecessor gateway is a real dead
record this pass cannot remove, and a pid known only to the MCP backend pidfile, the
app backend table or the manager's in-memory union has no row in either tracking
file. Folding those
into the same `False` a real failure gets would publish one WARNING per stale pid
per tick for the gateway's life — a steady state reported as a fault.

The same rule sets the level of the two per-pass summaries. The dead-direction
line (`runtime_reconcile owned_dead=... forgotten=...`) is WARNING only when the
pass retracted a record or a retraction it owed failed, and the hook's
`Runtime reconcile: unowned_alive=...` line is WARNING only when the pass killed,
would have killed or retracted something. A reading made only of permanently
withheld unowned pids and `not-mine` records repeats every tick, so both lines
drop to DEBUG; the `kirocrew.session.runtime_reconcile` counter still counts every
pass, with each reading field as a nonzero flag rather than its raw count, because a
raw count as an attribute value opens a new series on nearly every pass.

### Platform scope

The kernel side of the unowned direction is Linux-only. It reads
`session_scope_reap.instance_slice_pids`, which enumerates `cgroup.procs` of this
install's per-instance child slice and each transient scope beneath it; an
unresolvable slice returns the EMPTY set and the pass then has nothing to compare.
Scoping to the per-instance child slice, not the shared parent, is what stops a
co-resident gateway's process reading here as one of ours with no record.

`session_scope_reap.reap_abandoned_agent_scopes` likewise reports
`supported=False` off Linux, without cgroup-v2 delegation, or with no
per-instance slice directory. The scope naming degrades the same way:
`sandbox.name_scope_unit` returns the argv unchanged wherever
`cgroup_scope_argv` hands back the bare command, and the runtime logs the unit
systemd actually received rather than one re-derived from the token, so a host
with no scope never announces one.

The `owned_dead` direction is portable: it compares records against liveness and
process identity and needs no cgroup.

## Identity: one ladder, and a pid that records its tenants

A pid answers per PROCESS, and one kiro-cli process hosts many ACP sessions, so on
a shared runtime a pid-keyed identity lookup succeeds with whichever session
published last. A wrong name is worse than no name, because the caller cannot tell
it is wrong.

**Client side** — `mcp_caller.resolve_own_identity` is the single ladder every
client-side consumer shares, so the rungs cannot drift between files. Strongest
first: (1) the protected member binding for this process, where an EMPTY string is
a refusal that must never fall through; (2) the signed per-SESSION token on this
process's own element, above the env var because a warm-pool rekey makes the env
stale; (3) `KIROCREW_SESSION_KEY`; (4) the `session_pid_<pid>.txt` mapping, by the
launcher-exported `KIROCREW_HOST_PID` and then by ancestor walk. Rung 4 is the one
that cannot express the tree it reads, so it REFUSES on a shared pid rather than
answering, and every caller that reaches it at all is warned. It never raises: an
identity source that can raise turns a resolvable session into a crashed tool call.

**The mapping** — `session_pid_sig` publishes `session_pid_<pid>.txt` with a
`session_pid_<pid>.sig` MAC sidecar keyed by the agent-unreadable SEL trust root
with the pid bound into the MAC. The `.txt` carries a `tenants=<n>` line and one
`tenant=<key>` line per member.

Read it through the mapping readers, not the string ones. `read_session_pid_mapping`
(lenient) and `verify_session_pid_mapping` (MAC-verified) return a
`session_pid_sig.PidMapping` whose `session_key` is non-empty only when the pid
names exactly one session; otherwise `tenants` / `tenant_count` carry what is known
and `refusal` says which kind it is (`REFUSAL_ABSENT`, `REFUSAL_MALFORMED`,
`REFUSAL_RECYCLED`, `REFUSAL_CO_TENANT`). `read_session_pid_txt` and
`verify_session_pid` are the thin `str` views of those two, kept for the historical
callers: they answer `""` for every refusal, so a caller written against them
cannot tell a co-tenanted pid from an absent file — which is the misattribution
this section exists to prevent. The refusal kind matters at the auth boundary
because a recycle is reported only after the signature verifies, so it is the
publisher's attested statement rather than ambiguity about who is calling.

**Server side** — the `.txt` is agent-readable, so membership in the roster is
necessary but never sufficient: a co-tenant can read a sibling's key out of it and
declare it. On a shared pid the caller must additionally present an
`X-Session-Token` that `session_token_sig.verify_session_token` resolves to
exactly the declared key. The full eight-step check —
`socketsec.check_peer_is_self`, the peer pid,
`peer_resolve.resolve_peer_identity(..., signed_only=True)`, the mismatch denial,
the shared-pid token demand, the unverifiable-MAC arm, the live-manager arm, and
the unresolved arm that proceeds under today's semantics — is specified in
[dashboard-token-auth.md](dashboard-token-auth.md) § *Unix-socket transport:
kernel-attested `X-Session-Key` (POSIX)* and is not repeated here.

The sidecar publication contract itself lives in [session.md](session.md) §
*session_pid sidecar contract*. Topology is pinned by
`test_identity_topology.py`.

**Liveness attribution** — `acp.liveness` states per probe whether it survives a
shared process tree, rather than claiming it for the module. The cmdline match keys
shell evidence to this session's in-flight command and attributes. The movement and
socket probes read the WHOLE tree, so a co-tenant's build reads as this session's
progress and a co-tenant's backend connection suppresses this session's wedge
signature — both err toward forbearance, which costs detection latency and no work.
The one reading acted on at once, the model-wait DEAD, is gated on a declared
`tenancy` callable: with co-tenants it degrades to UNKNOWN tagged
`liveness.EVIDENCE_SHARED_TREE`. Where attribution is impossible the verdict
degrades to UNKNOWN, never to a kill.

## Guards

### Two ratchets

Both are counts of a pattern the refactor is removing. Each may fall in any change
and may never rise, and a change that lowers one records the new number in the same
commit.

- `test/test_kill_chokepoint_ratchet.py` — `BYPASS_SITES` counts, per module, src sites that
  call a kill primitive without going through the gate. It also pins what a falling
  count has to MEAN: `ATTRIBUTED_KILL_PATHS` must call the gate
  (`test_attributed_kill_paths_consult_the_gate`), pass both `reason` and `caller`
  (`test_the_gate_call_names_a_caller_and_a_reason`), and act on the verdict
  (`test_the_gate_verdict_is_acted_on`) — a count driven to zero by renaming the
  primitives, with nothing logged, would satisfy a bare ceiling and leave the field
  as undiagnosable as before. A positive control
  (`test_the_needles_match_a_known_call_site`) stops an empty scan reading as total
  success.
- `test/test_pid_reader_ratchet.py` — `_BASELINE` counts, per file, src sites that
  read a runtime's pid, by AST rather than grep so reflective reads survive nesting
  and wrapping. A site whose reading genuinely belongs to the module that owns the
  pid carries an owner marker and is counted apart, in the second number of its
  file's entry, so marking a site is a visible act rather than a silent exemption.
  The exact-match test refuses a stale entry in either direction: an entry left
  above the real count leaves room for a future reader to fill silently.

The baseline is an invariant of the tree, not of a branch. The kill-chokepoint
baseline is one total, so whoever merges after someone else re-measures on their
own tree. The pid-reader baseline is one line per file, so two changes to different
files merge with the table right and two changes to one file conflict on its line.

### The leak and chaos gates

`test/e2e/test_process_leak_invariant.py` boots one real gateway on a throwaway
data home, drives several dashboard sessions through a full turn each, closes every
one, and then asks the kernel and the registry what survived. Four populations must
be empty: live pids in the instance's own agent slice that any session created
(with the gateway's own background runtimes as the one documented residue, bounded
by count and identified by the agent they run), managed MCP stub processes,
registry entries naming a process that is gone, and crew-log write handles held by
the gateway.

Two design points carry the gate. It runs a real gateway SUBPROCESS because two of
the four assertions are about the gateway process itself — `/proc/<pid>/fd` is only
the gateway's fd table when the gateway is its own process, and an agent slice is
only this instance's when the instance has its own data home. And the live PEAK is
asserted BEFORE the teardown, because "nothing survived" is also what a run
produces when nothing ever started.

Two switches, for the same reason: `KIROCREW_E2E` lifts the module skip, and
`KIROCREW_E2E_REQUIRE` turns an unmet precondition from a skip into a failure,
because pytest counts a skip as a pass. The nightly job asserts the suite reported
its expected passing count rather than trusting a zero-failure exit.

`test/e2e/test_process_chaos.py` covers the external-death direction: kill a
runtime root from outside and the registry must forget it and the lease holder must
recover.

## Chats that outlive the gateway: the chat keeper

**Status: behind `agent.chat_keeper` (default off), POSIX only, claude backend only.**
The flag is honoured only while `agent.agent_started_turns` is on too
(`client_keeper._keeps`): the rest of a kept turn reaches the next gateway as an
agent-started turn, so without those turns a kept chat would run on unseen.

Without the keeper, a gateway exit ends every chat. Every exit counts: `kirocrew restart`,
an applied update, the dashboard Restart, a crash and the supervisor's relaunch. A chat's
adapter is the gateway's child, its stdin closes when the gateway goes, and
`close_all` kills it on the way out. Claude Code dies with it, and so does everything
Claude Code was running: the turn in flight, its background subagents, its background
shells. The keeper is a small process that owns the adapter's stdio. It outlives the
gateway, so the next gateway can attach to it and carry on the same conversation in the
same adapter process.

### Shape

```
gateway ──unix socket (authenticated)──▶ keeper (setsid'd by the launch; recorded pid)
                                            └─ adapter (keeper's process group) ─▶ claude ─▶ …
```

- **The keeper is the process the gateway starts.** `acp.launch.launch` builds the
  adapter's argv, environment, sandbox wrap, scope and rlimit profile exactly as for a
  direct spawn. Then `chat_keeper.spawn.KeeperSpawn` (its `wrap` and `finish`) starts
  `python -I -c <boot> --kirocrew-chat-keeper --instance … --dir … --adopt-secs …` in the adapter's place, with
  the same environment, working directory and `start_new_session=True`. The keeper
  starts the wrapped argv as its own child, in its own process group, so the recorded
  pid (`AcpClient._pid`) is the keeper's, and every kill path that signals that pid's
  group (`runtime_tree_kill`, `session_pid_provider_kill`, the boot sweep) ends the
  keeper, the adapter and its whole tree, as it ended the adapter tree before. The keeper's
  own argv names no harness, so `session_pid_harness` does not take it for one. A
  keeper is known by a stronger mark than argv: its live record, a pid together with
  its start identity. The adapter beneath it is tracked as the keeper's child in
  `kiro_pids.txt`. The adapter's argv
  and the secret ride the keeper's stdin bootstrap, never its command line. The keeper is
  reparented to init by design, and a command line holding the sandbox-wrapped argv (with
  its `kirocrew_sandbox_` profile path) reads, to the orphan-MCP sweep of every gateway on
  the host, as an escaped sandboxed MCP server. That includes a gateway of another
  version or another data home, which knows nothing of this keeper's record; the live
  proof lost three keepers that way to a second gateway on the same Mac. The keeper
  starts from the gateway's interpreter with `-I`, so a module planted in the chat's
  working directory is never imported, and the package root the gateway imported is put
  first on its path. It loads its code once, so an update that replaces the package on
  disk does not change a running keeper.
- **The gateway talks to it through `chat_keeper.transport.KeeperProcess`**, which has
  the members `AcpClient` reads on an `asyncio.subprocess.Process`: `pid`,
  `returncode`, `stdin`, `stdout`, `stderr`, `wait()`, `kill()`, `terminate()`,
  `send_signal()`. Above that object, the client cannot tell a keeper from a pipe.
- **Why a relay, and not fd passing or a bare `setsid`.** A bare `setsid` leaves the
  adapter reading a closed stdin (claude-agent-acp exits) and writing into a pipe
  nobody reads. Passing the pipes to the next gateway over `SCM_RIGHTS` still leaves
  nobody reading stdout during the gap, so the adapter blocks once the pipe fills,
  mid-turn. It also leaves no record of which frames the old gateway consumed or which
  requests are still open. A relay keeps the agent unblocked through the gap and makes
  the gap observable. The keeper reads every line the adapter writes, and it numbers
  and journals each one.
- **Why the adopted turn is an agent-started turn.** The new gateway never sent the
  prompt that is running, so from its side the adapter is running a turn with no
  request open. That is exactly a turn the agent started on its own
  (`ACP_BACKENDS_AGENT_STARTED_TURNS`,
  [claude-code-provider](claude-code-provider.md) "A turn Claude Code starts on its
  own"). The client's idle reader sees the replayed frames, the chat runs
  `_run_chat(_agent_started=True)`, and that turn's tool rows, permission cards, hooks,
  SEL records and persistence are a user turn's own. It ends on the response to the
  old `session/prompt` id (`_ends_agent_started_turn`). No second turn runner exists.
- **The cut reply reads as one reply.** The dying gateway saves the text streamed so
  far as an assistant row marked `meta.carries_on` (`REPLY_CARRIES_ON_META_KEY`),
  only when its client was handed to a keeper (`_handed_to_a_chat_keeper`); a turn
  whose process died gets no mark. The transcript keeps both rows, so rewind,
  redaction and native message ids stay per row. The dashboard draws a marked row
  and the agent-started row that continues it (live `streaming`, then
  `meta.origin.kind == "agent"`) as ONE bubble under the cut row's identity
  (`website/src/pages/chat/carriedOnReply.ts`, used by `groupDisplayItems` and the
  app-sdk `ChatMessageList`). Notices and approvals between them pass over; any other
  row ends the join. Pinned by `test_reply_carries_on.py` and
  `carriedOnReply.test.ts`.

### Process tree and who reaps a keeper

A keeper is reaped by exactly one of these:

1. **The gateway that holds it.** Every teardown that ends a chat's process today
   (close, reset, eviction, a stalled child, a failed start) ends the keeper through the
   same calls, the same lease and the same `authorize_runtime_kill`. The adopt runs
   inside `AcpClient._spawn`, so an adopted client takes its lease, its tracking rows
   and its tenancy on the ordinary path.
2. **The keeper itself.** When the adapter exits, the keeper hands the exit status
   and the frames still journaled to an attached gateway, then exits. If no gateway is
   attached, it keeps them until the adopt window closes. With no gateway attached
   for `chat_keeper.ADOPT_SECS` (300 s, a fixed constant, not a setting), counted from
   the moment the last attachment closed, it sends SIGTERM to its process group,
   waits `KEEPER_TERM_GRACE_SECS` (5), sends SIGKILL, removes its files and exits.
   That window is today's teardown, only later.
3. **The adopt pass of the next gateway**, when it refuses to adopt (see version
   skew below), or when it will not adopt a keeper at all (its key is missing, the
   attach is refused, another keeper serves the chat, the flag is off). An attached
   keeper is sent an authenticated `terminate`; one it could not attach to gets
   SIGTERM on its group. `client_keeper._end_unadopted` then waits until the group
   is empty, up to `KEEPER_TERM_GRACE_SECS` plus a second, and sends SIGKILL if it
   is not; every signal is to the recorded pid's group, start token pinned. Only
   then does the start go on to spawn a fresh adapter, so two adapters never hold
   one session. Pinned by
   `test_a_keeper_not_adopted_is_gone_before_the_end_returns`.

The sweeps recognise a keeper this way. `session_pid._sweep_pid_entries`, the one
per-entry pass behind the boot sweep, the periodic sweep and the shutdown sweep,
skips any tracked pid that a live keeper record names. The record's keeper pid and
start token must both match (`chat_keeper.records.live_keeper_pids`).
`cleanup_orphaned_session_roots`, the dead-gateway pass over the same file, skips that
pid too. So does the untracked-orphan scan, in `session_pid_orphan_scan._our_orphan_pids`,
which feeds the orphan-MCP kill and the untracked-runtime report. A keeper is
reparented to init by design. Its own argv carries no `kirocrew_sandbox_` marker, because
the wrapped adapter argv rides its stdin bootstrap, so a gateway that holds no record of
it (another data home, another version) does not take it for an escaped sandboxed MCP
server either. The skip reads records only, never config, so a sweep stays a
pure function of the tracking files, the process table and the keepers directory. So with the flag off the directory is still listed on every sweep and on every POSIX spawn of a client with a session key; it is empty unless a keeper was left from when the flag was on. With the flag off, the adopt pass is what ends a leftover
keeper: it refuses every record and terminates it. The reconciler sees a keeper as a tracked
runtime and never as a leak. On Linux, a keeper's cgroup scope is a transient unit of
its own, separate from the gateway service's unit, so stopping the service does not
take it down. `reap_abandoned_agent_scopes` does not consult keeper records yet, so
whether it leaves a keeper's scope alone is unverified on Linux (see Known gaps).

### Gateway exit: detach, never kill

When the gateway exits (`SessionLifecycleService.close_all`, which the shutdown and
both in-app restarts run), each provider whose client is attached to a keeper and is
**eligible** is detached instead of shut down (`AcpProvider.detach_for_gateway_exit`,
then `acp.client_keeper.detach`). Eligible (`client_keeper.eligible`) means all of
these hold:

- the session key starts with `dashboard:`, so it is not a channel's, a cron's, a
  sub-agent's or the background session's;
- the memory mode is `persistent`;
- the session is not a Side Chat;
- the backend is in `ACP_BACKENDS_CHAT_KEEPER`.

A provider that is not eligible, has no keeper, or whose detach raises is shut down
as before (`session_lifecycle_parts.fleet._close_one`), so a failed detach never
leaves its process running unowned.

A detach:

1. stops the client's idle reader, so the frames it held go back into the buffer;
2. sends `detach(ack)` to the keeper. Each frame the client parsed carries the
   sequence number of its line (`_keeper_seq`), so `ack` is the line before the
   oldest frame still in the buffer, or the last line consumed when the buffer is
   empty;
3. marks the process detached, shuts its write side (`write_eof`) and waits up to
   `DETACH_DRAIN_SECS` (2 s) for the keeper to close its end, and aborts the
   socket if the keeper has not closed by then; a transport that cannot
   half-close is closed whole (see "The gateway's half of it" below). From then
   on a write that any unwinding task attempts (a `session/cancel`, a permission
   answer, a prompt) is dropped locally and never reaches the adapter.
   `_kill_process` and `shutdown` return without touching the process or the
   settings seed. Nothing kills the process, sends `session/cancel` or deletes
   the native record.

To this gateway the detached process then reads as exited with status 0
(`DETACHED_RETURNCODE`). The turn that was streaming therefore unwinds as at any
gateway exit and saves the text its user watched, while the adapter goes on writing
the rest into the keeper's journal. The next gateway's adopted turn starts exactly
where that saved text stops. The chat's transcript shows the reply as two assistant
rows with one native message id: the part streamed before the restart, then the rest
(`meta.origin.kind = "agent"`). Stop recovery
(`chat_turn.stop_recovery`) sees that death as a retryable one, persists the partial
reply, then ends the turn quietly when the client's keeper is detached: no "Connection
lost — retrying" row and no recovery prompt queued for the adopted session. The
in-app restart reaches that branch, because it runs `close_all` before the shutdown
flag the SIGTERM path sets. The restore does not add the "interrupted when the app
restarted" row to such a chat: `dashboard.chat_keeper_adopt.arm` reads the live
records before the restore, and `slot_persistence.turn_marker` asks
`kept_by_a_keeper`. The row is owed, not dropped: the restore marks the slot
(`_restart_interruption_owed`), and when the adopt pass cannot attach the chat's
keeper it appends the row then (`turn_marker.append_restart_interruption`).

`drain_active_turns` leaves these providers alone: `turn_survives_disconnect` is True
for an attached, eligible keeper client, the same flag a Kiro Cloud turn uses. The
session map keeps the session id that `close_all` already writes. Every other
keeper-backed process (the warm pool, a chat that is not eligible) is shut down as
before, and its group dies with it.

### Discovery and authentication

- **Where.** `<data home>/chat-keepers/`, mode 0700, is a `HIDDEN` sandbox leaf
  (`sandbox_leaves._CREW_HIDDEN_LEAVES`, precreated by `sandbox_precreate` so no
  sandbox ever sees it appear unmasked, and fenced from agent file tools by
  `security/paths_lists.py`). Nothing sandboxed reads or writes it. The keeper runs
  outside the adapter's sandbox wrap, and it is the only writer there besides the
  gateway. Each keeper has a 12-hex instance id and these files:
  - `<instance>.json`: the record (session key, backend, keeper pid and start token,
    adapter pid, socket path, wire version, creation time; nothing secret);
  - `<instance>.key`: 32 random bytes, mode 0600;
  - `<instance>.s`: the listener, mode 0600. The name is short because AF_UNIX caps
    the whole path at 103 bytes;
  - `<instance>.log`: the keeper's own log.

  The keeper removes all four when it ends.
- **The secret never rides argv or the environment.** Any same-uid process can read
  both (`ps`, `KERN_PROCARGS2`, `/proc/<pid>/environ`). The gateway mints the secret,
  writes the key file and hands the secret to the keeper on its stdin, which the
  keeper then closes. The keeper holds it in memory only.
- **The handshake proves both ends.** The gateway connects and reads the kernel peer
  credentials (`mcp_gateway.socketsec.get_peer_pid`, `check_peer_is_self`). The
  peer's pid must equal the record's keeper pid, the pid's start token must equal the
  recorded one, and the peer's uid must be the gateway's own. A planted socket at the
  path therefore fails before any byte is sent. Each side then sends a nonce, and each
  answers with `HMAC-SHA256(secret, role ‖ instance ‖ wire version ‖ both nonces)`,
  compared with `hmac.compare_digest`. The keeper refuses a peer whose uid is not its
  own, and an attach that fails the HMAC. The state in the keeper's authenticated
  welcome names its session key, and the adopting gateway refuses a keeper whose key
  is not the slot's.
- **The chat's identity token comes back only in a welcome.** The launching gateway
  puts the client's identity token (the one the chat's MCP servers carry in their env,
  `docs/architecture/mcp.md` "Session token") on the bootstrap line beside the secret
  (`KeeperSpawn.session_token`, `repr=False`). The keeper holds it in memory only and
  sends it as the welcome's top-level `session_token`, beside `proof` and outside
  `state`, so it reaches only a gateway that passed both proofs. Neither side accepts
  anything but exactly 64 lowercase hex digits (`wire.session_token`); any other value,
  or none, is no token and refuses nothing. The gateway keeps it only on a held
  attach, off the attach state, until `adopt_session` takes it once
  (`KeeperProcess.take_session_token`). This hand-back puts it in no record, log line
  or argv, and the bootstrap adds it to no environment. The keeper's environment
  already carries it: the keeper starts with the adapter's environment, which holds
  the token for the chat's MCP servers.
- **What this closes, and what it does not.** A sandboxed agent cannot read the key
  or the record, cannot create a socket in the directory, and cannot pass the HMAC, so
  it can neither attach to its own chat's keeper nor to another chat's, nor stand in
  for one. Each keeper has its own secret, so a key one chat could read opens no
  other. With the sandbox off, the agent runs as the operator with the operator's
  reach. It can then read the key, just as it can read `token_signing.key`; the keeper
  adds no exposure beyond that.
- **One attachment at a time.** An authenticated attach replaces the current one,
  because only a gateway holds the secret and a new attach means the old gateway is
  gone or going. An unauthenticated connection never affects the current attachment.

### Wire (version 1)

Each frame is a 4-byte big-endian length, then 1 byte of kind, then the payload. The
kinds are `hello`/`auth` (JSON), `stdin` (bytes for the adapter), `stdout` (8-byte
sequence number plus one line), `stderr` (bytes), `ack`, `detach`, `resume`, `exit`
(the adapter's status), `replayed` (sent after the backlog an attachment was owed)
and `terminate`. The keeper parses JSON-RPC envelopes only:
`id`, `method`, and whether the frame has a `result` or an `error`. It reads three
ACP names besides: the `session/new` and `session/load` answers it caches, and the
`session/update` kinds it caches (`current_mode_update`, `config_option_update`,
`usage_update`). Its welcome also counts the open adapter requests by `method`
(`open_agent_methods`, at most 16 names, a name past 64 characters as `?`), and the
gateway keeps only protocol-shaped names from it, for its log. Nothing else about
Crew or about the harness is in it. That is why
an old keeper and a new gateway can still talk: the ACP wire is the contract, and
`KEEPER_WIRE_VERSION` versions the relay.

### Replay and ordering

- The keeper numbers each adapter stdout line from 1. The journal holds every line
  after the last ack, bounded at `KEEPER_JOURNAL_MAX_BYTES` (64 MiB). If the journal
  overflows, the keeper drops its oldest lines; a dropped line no gateway has acked
  sets `gap`, and an ack past it (a gateway read it live) clears it. A gateway that
  attaches while `gap` is set refuses to adopt, because a turn with frames missing
  cannot be shown truthfully.
- While a gateway is attached, the keeper delivers each line as soon as it reads it.
  The gateway acks at safe points: no turn running and nothing buffered. On an orderly
  detach it acks exactly what it consumed, below the first frame it read but has not
  handled, and in the same step, before any await, it drops those frames and every
  line still unread in its reader, so the turn unwinding on this gateway does not
  stream what the next one is replayed (`KeeperProcess.detach`,
  `client_keeper.detach`).
- **What an ack may name.** The gateway's reader (`SeqStreamReader.consumed_seq`)
  acks the highest number at or below which every line was consumed, never above a
  line still in its buffer. On a held attach lines do not arrive in number order: the
  answers to the attachment's own requests come first and the older backlog after
  `resume`. So until the keeper's `replayed` frame has been read past, an ack is
  capped at the `last_ack` the keeper reported at attach, and a second exit in that
  window loses no backlog line.
- **Delivery is held on attach.** Until the gateway sends `resume`, the keeper
  delivers only responses to requests that this attachment sent. This lets the adopt
  handshake (`initialize`, `session/status`) be answered without the in-flight turn's
  frames reaching a reader that is not ready for them. On `resume`, it delivers three
  things in order: first, each adapter-to-client request (a permission, an fs or
  terminal call) that is still unanswered and whose line was at or before the ack,
  because the old gateway saw it and never answered; then every journaled line after
  the ack, in sequence; then live lines. Each line is delivered at most once per
  attachment.
- **The guarantee.** Delivery is exactly-once across an orderly gateway exit, and
  at-least-once from the last safe-point ack across a crash. So after a crash the
  adopted turn streams the cut turn's frames again from the last idle point, and
  the segments and tool rows the crashed gateway had already saved show twice;
  nothing dedupes them by seq.
- **What the keeper guarantees about frames already sent.** A gateway may write its
  last frames (a stdin line, `detach` with its ack) and close at once, or die. Every
  frame it wrote before its socket closed reaches the keeper's `_serve` in order,
  whatever the keeper writes to that socket meanwhile (an adapter line, `replayed`,
  stderr, `exit`). asyncio ends a connection on the first failed write and its
  reader then raises before the data it buffered, so the keeper's attachment reader
  (`keeper._AttachmentProtocol`) treats the end of a connection, by any road (a
  failed write, a read error, an abort), as the end of its input: before the
  transport closes the socket it reads what the socket still holds, then EOF
  follows the buffered data. From the failed write on, the attachment is
  write-dead (`_write` skips a closing writer). It still ends: a closed peer sends
  nothing more, so the read reaches EOF and `_serve` returns. A gateway that
  attaches while another is attached waits up to `_HANDOVER_SECS` (2 s) for the old
  attachment to hand on its last frames, then gets its welcome. Not recovered: a
  line the gateway never wrote, and the old attachment's frames when the adapter
  does not take its stdin within those 2 s. With the ack handed on, an orderly exit
  replays nothing the old gateway consumed, when three things hold: the keeper was
  started on this build or later, the detach ends inside its `DETACH_DRAIN_SECS`
  bound, and the detach runs at all. `close_all` detaches 8 chats at a time under
  one 5 s cap on closing every chat; a chat still waiting for its turn when the cap is
  hit is cancelled before its detach runs, so no ack is sent, and the next gateway
  replays its lines from the last ack it had. A keeper started on an earlier build
  that is busy past the 2 s bound loses the frames its reader buffered, the detach
  and its ack among them, at its next failed write. After a crash, delivery is still
  at-least-once from the last ack the gateway sent, as above. An `exit` frame the
  keeper writes to a gateway that has gone is not delivered again: the keeper ends
  after writing it.
- **The gateway's half of it.** `KeeperProcess.detach` writes `detach`, then shuts
  only its write side (`write_eof`) and keeps the socket open until the keeper
  closes its end, so the keeper reads every frame up to the detach while its own
  writes still land; frames that arrive after the detach are dropped
  (`KeeperProcess._on_frame`). The wait is `DETACH_DRAIN_SECS` (2 s), after which the
  gateway aborts the socket, so a keeper that never closes holds a gateway's exit for
  at most that long. A transport that cannot half-close is closed whole, and so is
  one whose keeper has already closed its end (it read the detach). Which half
  protects whom: a keeper started on this build or later is protected against a
  detach, a stop and a crash by its own reader. A keeper started earlier keeps its
  code through an install, so only the gateway's half covers it: a clean detach and
  a stop are protected while the keeper closes its end within `DETACH_DRAIN_SECS`;
  a detach it is too busy to finish in that time, and a gateway crash, are not.
  That lasts until the chat's process starts anew (Reload session, a conversation
  reset, the chat's close or eviction, or its adapter exiting), which starts a
  keeper of the running build.
- **Ids.** The keeper records the highest request id the gateway ever sent and
  returns it in the attach reply. The adopting client starts its counter above that
  id, so no new request can share an id with the old prompt whose answer is still to
  come.

### What the adopting gateway rebuilds

The adopt pass (`dashboard.chat_keeper_adopt.adopt_kept_chats`) runs after the
dashboard restores its open slots; it reaches `acp.client_keeper` only through
`agent_sdk/chat_keeper.py`, the boundary gate's one surface for it. For each live keeper record whose session key
names a restored slot, it starts that slot's session through the eager start
(`chat_turn.eager_spawn._eager_spawn`, called directly, one chat at a time, so neither
the `session.eager_spawn` switch nor its concurrency cap can skip it). The first try
is a resume start. A chat whose first turn was still running at the restart maps a
session id the session map will not resume yet (`session_map.UNLANDED_SID_FIELD`),
and the speculative resume refuses such an id before any process starts. For that
chat the start is made once more as a fresh one, and `_spawn` attaches to the keeper
either way. Once attached, the pass cancels the resume-prefetch TTL, which would
otherwise end an unclaimed session. It registers the slot's agent-started-turn watch
(`_watch_agent_turns`) and starts the idle reader, so the adopted client reads before
any user turn does. When the eager start stands down, its own INFO-level reason is
kept and logged at WARNING, and the pass ends the keeper and appends the chat's
"interrupted" row: a keeper left for the first message would hand that prompt the old
turn's frames as its own. The exceptions are another start of the chat that holds the
keeper, and a turn already running, both below. A keeper record that names no restored slot gets the
refusal path. Either way its session key leaves the kept set, so a slot built later
gets its "interrupted" row.

**What the adopt logs.** The gateway log keeps WARNING and above, and the adopt's
own lines (`client_keeper.adopt_for`'s INFO line, the old gateway's "detached from
chat keeper ... at seq N") sit below that. So for each chat adopted with its turn
running (`restart_receipt.turn_ran_on`, the receipt's own test), the pass writes one
INFO line with its own logger raised to INFO for that line, the same way it lets the
eager start's INFO reasons through (`_info_reaches_log`): the keeper's ack at the
detach and the lines after it, the open agent requests counted by method (the
welcome's `open_agent_methods`; a keeper too old to send it shows `-`), and whether
the client knows a tool call open (`_tool_dispatched`, which the tool-stall watchdog
reads). An idle chat gets no line. Then, on that first turn read after the adopt,
`_prompt_loop` writes one WARNING when the turn has made no step for the stale
window and no cutoff applies to it (no text streamed, so the stale cutoff is not
armed; no tool call known open, so the tool-stall watchdog is not; no failed
compaction), with the text chunk count and whether the agent process is alive.
It does not consult the liveness oracle: a sample would move the baseline the
stale cutoff reads if text streams later. Neither line changes a cutoff, a timeout
or the turn, and both hold counts, ids, sequence numbers and method names only.

**The order of the pass.** The chats that were running a turn go first, then the
idle ones, each group in keeper creation order (`_attach_order`). A running turn is
what a late attach holds up: its tool calls that need an answer wait, and its keeper
ends the chat after `ADOPT_SECS` with no gateway, while a pass under load has taken
over two minutes. "Running" here is what the restore saw
(`restart_receipt.turn_in_flight_at_restore`: the owed "interrupted" row, or a turn
marker not ended before the restart), because a keeper reports `turn_at_detach` only
once attached. A keeper with no restored chat is ended after every running attach,
not at its creation place: it sorts with the idle ones by creation (with the flag
off there is no running group, so every keeper is ended in creation order). The
order changes no outcome: what is kept, left, cut and ended follows from each chat
alone. The kept set is emptied on every way out of the pass: the restore calls
`chat_keeper_adopt.disarm` in a `finally` that spans `arm` to the end of
`adopt_kept_chats`, so an attach that raises, or a restore that raises after
arming, leaves no chat reading `kept`, and the exception still propagates.

**What a waiting chat reads as.** From `arm` until the pass reaches it, a kept chat
has no session in this gateway, yet its process runs on under its keeper. Its
`process` value is `kept` (`session_status.process_state`, from `kept_by_a_keeper`
on a slot with no live session), not `released`, and the `session_status` tool
says it is waiting for the app to reconnect and is not to be messaged: a message
sent then starts the chat ahead of the pass (see Known gaps). Once attached it reads
`live`; one the pass ended, or any chat after the pass, reads as before.

**One start of a kept chat at a time.** A keeper hands its attachment to the last
authenticated attach, so two starts of one chat in this gateway would take it from
each other: a page left open across the restart reconnects and its own eager start
runs beside the pass's. `client_keeper` therefore keeps an in-process hold
(`holder_of`): from the moment a client begins to attach a keeper until that client
lets go of the process (its start failed, it detached, or the keeper ended). A start
that finds its chat's keeper held by another client raises `KeeperHeldElsewhere`
before it spawns: it neither attaches, nor ends the keeper, nor starts a fresh
adapter beside it, and `ensure_ready` does not retry it. The eager start reads it as
a stand-down. `_end_unadopted` leaves a held keeper alone. The pass first waits for
the slot's eager start already in flight, and when its own start stood down because
another start holds the keeper, it waits for that start to register its provider and
for its task to end, since the page's start arms its prefetch TTL and cap after the
registration, then adopts the chat through it: the TTL cancel, the watch and the idle
reader. Every wait of one chat shares one 75 s bound, so a slow start holds back the
later kept chats, whose keepers wait 300 s, by that much at most. A slot whose turn is already running is left to that turn's start,
which adopts the keeper or ends it before it spawns.

In `AcpClient._spawn`, the preparation runs as for a spawn: the spec checks, the
settings seed and the session identity. The seed is rewritten with this gateway's
settings, as at any start; the live adapter's Claude Code reads the file again when
it changes. The launch and its scratch allocation are replaced by
`acp.client_keeper.adopt_for`, which attaches held (`chat_keeper.transport.attach`).
The handshake is then `acp.client_keeper.adopt_session` in place of
`_initialize_session`:

| Step | On a spawn | On an adopt |
|---|---|---|
| `initialize` | sent | sent again. claude-agent-acp's handler is stateless: it records the client's capabilities and returns its own and its version, so the floor checks judge the live adapter |
| restore | `session/load` | `session/status` must answer `open` for the mapped session id, or, when the map holds none it will resume (an unlanded first turn), for the one session the keeper saw created. No `session/load`: on a session it already holds, the adapter replays the whole transcript into the live stream |
| mode, model, config options | `set_mode` / `set_model` / the pin | nothing is sent. claude-agent-acp answers `session/set_mode`, `session/set_model` and `session/set_config_option` without a `session/update`, so the keeper writes each one the adapter accepted into its cache itself (a `current_mode_update`; for a model, by `set_model` or by the `model` config option claude switches with, the answer's `models.currentModelId` and the `model` select's `currentValue`, taken from the `model` select the config option answer carries when it names a model, else the value written; any config option answer's `configOptions` as a `config_option_update`, as is the adapter's own `config_option_update`). The head of claude's `model` select is its pseudo-model `default`, the entry a model the adapter resolved to its own default is named by: an answer to a model write that reports it for another value keeps the value written (`keeper._accepted_model`), the id a start records (`_apply_startup_model`). The keeper keeps the model it noted per session (`Keeper.session_models`) and whether that model came from such a write (`Keeper.answered_with_head`). Each option list carries the whole `model` select naming the model the adapter runs, so after such a write a later list names `default` again: the answer to the effort write a start sends after the model, or the adapter's own update. For a session so marked, every list the keeper caches, from an option write's answer or from the adapter, is kept naming the value written where it names the head (`Keeper._settled_options`), and the cached answer and its laid-over options read back the model a cold start named. Every other list is the adapter's word, cached as sent and noted: a real id wins, and so does the head, as when the adapter moves itself onto its first entry (a fallback, a typed model command) after a write it answered with the written model's own row; the kept chat then reads `default`, the entry it runs, not the old pin. A head written on purpose is noted as the head. A select that offers no options is judged by the head of the session's own cached answer. A new session answer clears what was noted and the option list cached before it, so the answer's own model is read until a later list comes. A write the adapter refused is not noted, so a refused pin reads `default` as on a start. Known gap: a switch the adapter answers with a policy-substitution advisory is an error answer, so the keeper notes nothing and a kept chat comes back reporting the model it ran before that switch. The keeper's cached session answer and its latest mode and config updates go through `_capture_available_models`, `_store_session_config` and `_verify_session_mode`, so the picker, the mode and the switches show what the old gateway showed, and a session whose mode reads back permissive is refused just as on a load. A session that leaves a project `.claude` settings file out is checked against the deny and ask rules it was created with, which the creating gateway wrote into the record (`client_keeper.record_session_restrictions`, restored by `restore_launch_state`); a project file that gained one since stops it, as on a spawn |
| running turn | (none) | the replay starts an agent-started turn, which ends at the old prompt's response |
| identity token | minted by the client; its mapping is published and claimed before `session/new` or `session/load` and at every turn start | the keeper's token (the one the live MCP servers carry) replaces the client's fresh one. Last in the handshake, after `_pin_starting_mode` and with nothing awaited before `resume`, its signed mapping is published (with or without a gateway socket) and it is claimed in the turn-start shape (`reclaim`'s work dir, backend and `confinement_mode`), since a kept turn has no turn start to send the confinement flag. If that step fails or is cancelled, the fresh token is put back, the claim forgotten and the mapping retracted once the publish has settled (a cancel does not stop the publish's thread, so the retract waits for its write), and the adopt is refused as any other. A keeper that sends no well-formed token leaves the fresh token in place: the adopt goes on, and the live servers stay unattested until the chat's process starts anew |
| meter | from `usage_update` | from the keeper's cached last `usage_update`, then from the replay |
| queue | | already durable (session.md "Queued prompt durability"); it drains behind the adopted turn as behind any agent-started turn |
| pending approvals | | each re-delivered request opens its card on the normal path, preceded by the `tool_call` line it names when no replay would carry that line (`Keeper._flush_backlog`): the old gateway held that call's shell kind and raw params in memory, and the new one judges and shows the request with them. While no gateway is attached the adapter waits, so a tool that needs an answer cannot run during the gap: the gap fails closed |
| Trust / Read mode | | restored by the boot restore that owns it (the signed Trust record); the adopt path reads and writes no mode of its own |

### Version skew and refusal

The adopting gateway refuses, and falls back to today's cold start (`session/load` in
a new process), when any of these holds:

- the keeper's wire version is not this gateway's;
- the handshake fails (peer credentials, HMAC, session key);
- `initialize` errors, or the adapter's reported version fails the floor checks the
  client applies at every start;
- `session/status` is not `open`;
- the journal has a gap;
- the keeper was launched under another sandbox: the record carries the launching
  gateway's `chat_keeper.spawn.sandbox_fingerprint` (the sandbox mode as applied,
  after the governance floor's clamp, the configured read-only layer and its
  exceptions, the launch's extra hidden directories, and the `HIDDEN` and `READONLY`
  leaf tables, read before the launch's wrap, so a floor raised in between leaves
  the record naming the looser sandbox), and this
  gateway's own launch would compute a different one, so a tightened mode or a leaf
  an update added is never left out of a kept chat;
- the keeper's session was started with another Conductor context window than a
  start of the chat carries now. Claude Code reads the window
  (`session.conductor_context_window`, claude-code-provider.md) when its session
  starts, from the envelope of `session/new` or `session/load`, and the adopt
  handshake sends neither, so an adopted session keeps the window of its launch for
  as long as it is kept. The record's `launch.conductor_window` holds the tokens the
  session was started with (`client_keeper.record_session_restrictions` writes it
  beside the shipped rules: the number `apply_conductor_window` put in that session's
  envelope, kept on the client as `_claude_launch_window`, so an edit of the setting
  between the envelope and the write is not recorded; 0 for a session given none; a
  record without the key reads as 0), and `client_keeper.adopt_for` compares it with
  `claude_conductor_window.conductor_window_tokens` for the starting client. So a
  Conductor chat whose keeper was launched by a version that sent no window, or
  before a change of the setting, is started anew at the restart, with the window; a
  turn it was running then is cut, as on any refusal. Every other chat reads 0 on
  both sides;
- the flag is off.

An adopted client also gets what the launching gateway's `launch()` set on its own
client: the record's `launch` state restores `_scratch_dir` (unless it was swept
since), `_sandbox_wrapped_by_crew`, `_sandbox_hidden_dirs`, `_child_env_names` and
`_ssh_auth_sock_forwarded` (`client_keeper.restore_launch_state`).

A refusal ends the keeper (see "Process tree and who reaps a keeper") before the
replacement spawns, so two adapters never run one session.

### The restart receipt

Each gateway start that restores chats records what happened to each one
(`dashboard.restart_receipt`). The boot restore calls `begin` before the open tabs are
rebuilt. The adopt pass then reports each keeper's outcome: kept (attached here),
left to another start of the chat (`left`: neither kept nor cut, because that
start's outcome is not the pass's to report), or ended, with the reason: "the flag
is off", "its chat was not restored", "its chat was closed during the restart" (the
slot left the table after the pass read it, so its eager start stood down and says
"slot … is gone" at INFO), or "the eager adopt did not attach". `finish`
runs last in the restore's `finally`, so a restore that raised at any step after
`begin`, including after the parked-send drain, still writes what it got to, with
`complete: false` and `cut: null` (the
adopt pass may not have reported the chats a keeper still holds, so none is
claimed as cut; the summary says "cut unknown"). It adds the chats whose
running turn the restart cut and the restored queue cards waiting for a person
(`is_held_queue_entry`: a card the boot drain already accepted sends by itself). A
cut chat is a restored turn marker that no keeper kept and that the restore did not
find ended before the restart (the marker's `cut`: false after the user's own Stop
card or a refused model). Only slots built by then count: a crewmate thread the
member-slot retry builds, or a channel conversation reconciled later, gets its
"interrupted" row then and is not in `cut`. It appends the whole receipt as one JSON
line to `<data home>/logs/restart-receipts.jsonl` and logs its `summary` line at
INFO. The file lives in the existing `logs/` directory, is owner-only, and is rotated
at 1 MiB (`rotate_jsonl_at`). One line per start carries `v`, `started_at`,
`written_at`, `gateway_pid`, `complete`, `kept`, `left`, `cut`, `queued`, `ended`
and `summary`, so an installer or a Conductor reads the last start with
`tail -1 … | jq .summary`. Every step is best effort: a receipt never fails a boot
or an adopt.

**What the keeper measures.** The welcome's state carries four more fields, which an
older keeper omits and the gateway then reads as unknown (`AttachState.from_json`
drops a non-number, a negative or a NaN, and believes none of the others without
`detached_secs`):

- `detached_secs`: how long no gateway was attached to this chat before this attach.
  It is absent on a first attach. It runs to this chat's own attach, so it also holds
  the restore and the adopts of the kept chats before it, and the row calls it the
  time "the app was disconnected from this chat", not a tool outage.
- `turn_at_detach`: whether a `session/prompt` was still unanswered when that gap
  began, so a turn ran on through it.
- `permission_waits`: the `session/request_permission` requests still unanswered at
  this attach.
- `permission_wait_secs`: the longest time one of them waited while detached.

The keeper takes both from its own monotonic clock. A request that waits is the
fail-closed half of the gap (see "pending approvals" above). The numbers do not depend
on the inherited-mode pin: when no permission request was open, nothing is said about
waits.

**The row.** A kept chat the adopt pass attached whose turn was running, or whose
approval waited, gets one `notice` row. "Running" is the keeper's `turn_at_detach`
or the restore's `_restart_interruption_owed`; the keeper's word is needed because
the owed flag is not set when the transcript on disk already reads as cut. An older
keeper reports no gap and no `turn_at_detach`, so for it a restored turn marker
with `cut` not false stands in. The row is
`GATEWAY_NOTICE_RESTART_KEPT_RUNNING` with `meta.kind` `restart_receipt`, appended
after the attach and before `_watch_agent_turns`, so it lands above the continuing
turn's rows. Its `notice_args` carry `running: 1` when the turn ran on, and only the
measured numbers: `detached_secs`, and `waits` with `wait_secs` when above 0. The
dashboard draws it as a single line with a closed "What happened" fold
(`RestartReceiptNotice`, lines from `restartReceiptDetails`; the "turn carried on"
line only with `running`). An idle kept chat gets no row, only its entry in the
record. A chat left to another start gets no row: that start attaches through
`client_keeper.adopt_for`, which reports nothing to the receipt.
A cut chat already has its "interrupted" row and a held card already shows in its
chat, so neither gets a second row.

### Platforms and harnesses

- **POSIX only.** The keeper relies on AF_UNIX peer credentials by pid, process groups
  and `setsid`. `chat_keeper.supported()` is `platform_compat.IS_POSIX`; on Windows
  the flag is ignored and logged once, and the client spawns as before. The keeper
  forks once after reading its bootstrap, so that it is no gateway's child. Nothing in
  the gateway's own lifecycle can then end it: asyncio's subprocess transport kills a
  child it still holds when it is closed or collected. It then calls `setsid`.
- **Membership is positive.** `ACP_BACKENDS_CHAT_KEEPER` (`agent_sdk.backends_sessions`)
  is `{claude}`. A member must:
  - run one process per chat on `AcpClient` (the shared `AcpRuntime` is out of scope);
  - answer a repeated `initialize` statelessly;
  - answer `session/status` with `open` for a session it holds;
  - be in `ACP_BACKENDS_AGENT_STARTED_TURNS`, which is what carries the adopted turn.

  Every other backend keeps today's behaviour.

Pinned by `test/test_chat_keeper_wire.py` (framing, proofs, the command line and its
absence of the orphan-MCP marker,
records, the keeper's request and journal bookkeeping, consumed-line accounting) and
`test/test_chat_keeper_process.py`, which runs a real keeper over
`test/fixtures/chat_keeper/fake_adapter.py`. That file covers exactly-once replay to a
held attach, a re-delivered open request, an old attachment's answer withheld, an exit
while detached, the welcome's gap and approval-wait report, the orphan timer, a terminate, a group SIGTERM, the three
attach refusals, a pinned chat read back on its pin through the start's push and a real adopt, and a gateway on another data home whose orphan-MCP sweep, holding
no record of a reparented keeper, passes it over while it takes a marked control. `test/test_chat_keeper_adopt.py` covers the client side: which chats
are eligible, the adopt handshake and its refusal, a keeper started with another Conductor context window (ended) or the same one, including the setting at 0 with a record naming none and a chat on the configured `agent.crew_mode_agent` read from the snapshot a dashboard boot primes before its restore (both adopted), and the window the record names (the envelope's, not a later edit of the setting), an unlanded first turn, the detach
ack, the idle safe-point ack, the restore's interruption row, and two starts of one kept chat: the second neither attaches nor ends the keeper, and the pass waits on the start holding it. `test/test_restart_receipt.py` covers the receipt: the row and its ordering before the watch, no wait line without a wait, no running line for a row only a wait raised, an older keeper's running turn read from the restore's marker, the keeper's gap report on a frozen clock, and the record's kept, left, cut (a stopped turn excluded), queued (a boot-accepted card excluded) and ended entries and its single append. `test/test_slot_list_rebuild.py` pins that a restore that raises still writes its receipt, marked incomplete. `test/test_chat_keeper_sweeps.py`
covers the sweep skip, with a positive control. The handshake the adopt relies on is
captured live in `test/fixtures/acp_frames/claude/chat-keeper-adopt-live.jsonl`
(claude-agent-acp 0.109.0).

## Known gaps

- **The chat keeper is unproven on Linux.** It is written against POSIX calls only,
  and the live proof ran on macOS. The two Linux paths it relies on are untested:
  the transient-scope separation from the service unit, and whether
  `reap_abandoned_agent_scopes`, which reads no keeper record, leaves a keeper's scope alone. The namespace launcher's
  confinement record (`remember_namespace_launcher`) names the keeper's pid, while the
  launcher is the keeper's child; that is not reconciled yet either. Crew-spawned
  subagent runtimes (`AcpRuntime`) and the shared chat runtime get no keeper, so they
  still end at a gateway exit. Claude Code's own Agent-tool subagents run inside the
  chat's adapter and survive with it.
- **A chat claimed from the warm pool may get no keeper.** Eligibility is judged at
  spawn on the `dashboard:` session key, and a pooled process may spawn before it is
  rekeyed to its chat (`session.pool_size`, off by default). Such a chat ends at a
  gateway exit as it does with the flag off; it is not kept, and not harmed.
- **A stop detaches too.** `close_all` detaches on every gateway exit, `kirocrew stop`
  and quitting the app included, because it is not told why the gateway is going.
  A kept turn then runs on with no gateway for up to `ADOPT_SECS` (300 s): tool calls
  that need an answer wait, pre-approved ones run, and the keeper ends its group if
  no gateway attaches. Detaching only on a restart or an applied update needs an
  exit reason threaded into `close_all`.
- **On Linux without a delegated cgroup scope, a service stop reaches the keeper.**
  With no scope wrap the keeper stays in the gateway service's cgroup, and the
  rendered unit sets no `KillMode`, so systemd's default signals the whole cgroup on
  a stop or restart whatever `setsid` did. The keeper's SIGTERM handler then ends
  the chat as without the keeper.
- **A kept chat's token comes back, its agent binding does not.** The adopt restores
  the token's signed mapping and its claim, but the binding of that token to the
  session's declared agents lived in the old gateway's memory and is built from
  `session/new` parameters an adopt never sends. Stubs that register again then serve
  with no declaring agent, which fails closed, so a private backend misses its declared
  env until the chat's process starts anew. A keeper started before its gateway sent
  the token returns none, so that chat's live servers stay unattested in the same way.
- **A failure after the kept turn resumed leaves the kept mapping.** The retract
  covers only the adopt's own token step. A failure once `resume` has run (in
  `_keep_session_head(adopted=True)`, say) tears the client down as any start failure
  does: the kept token's published mapping and the daemon's binding for it stay in
  place.
- **A loop shutdown can put the retract before the publish's write.** If the event
  loop shuts down while the publish thread runs, the retract can still land before the
  write; the leftover is the chat's own token, at process exit.
- **The inherited-mode pin is skipped on an adopt.** With
  `KIROCREW_CC_PIN_INHERITED_MODE` or `agent.claude_guards` on,
  `_pin_claude_starting_mode` returns early
  when `_mcp_mount_servers` is empty, and an adopted client has none, so the pin a
  load would apply under that switch does not run on an adopt.
- **The sessions list previews only the rest of a cut reply.** The sidebar's one-line
  preview reads the newest assistant row (`slot_row_memo`, and the history tail walk
  for a closed tab), so after an adopted turn it starts where the restart cut the
  reply, until the next message. The bubble itself is whole.
- **An eager start that stands down ends a kept chat.** The adopt pass starts each
  kept chat through `_eager_spawn`, whose pre-warm gates (a memory hold, a Bot, app
  or environment slot, a pending reset) can stand it down. The pass then ends the
  keeper and appends the "interrupted" row, so on such a
  boot the chat loses its turn as it would with the flag off. An adopt that skips
  only those gates needs its own start path.
- **A page start that adopts a kept chat can be cancelled.** When the reconnected
  page's eager start holds the keeper, a tab change, blur or socket drop in the
  seconds after the restart cancels that start, and a cancel after it attached ends
  the provider and with it the keeper (`get_or_create`'s hard kill of a started
  provider). The pass then starts the chat itself, cold, and the kept turn is lost.
- **A chat left to another start gets no "interrupted" row if that start fails.**
  When a running turn's own start, or a holder the pass gave up on at 75 s, then
  refuses or loses the keeper, the turn the restart cut ends with no row saying so.
- **The hold covers the keepers this gateway adopted.** A keeper this gateway
  launched is not held, so a third start of the chat after a refused adopt fell
  back to a fresh keeper could still attach or end it. Not seen in use: the
  duplicate start comes from the adopt pass, which runs once.
- **A kept turn that is quiet at adopt time looks idle.** `session/status` reports the
  session open but not whether a prompt is still running, so a turn waiting on a long
  tool call reads as idle until its next frame, and a message sent meanwhile is
  prompted into the same session. A first message that reaches the slot before the
  adopt pass starts it the same way (`AcpClient._spawn` adopts), ahead of the pass.
- **The pass orders by what the restore saw.** A turn the agent started itself
  leaves no turn marker, so a chat running only such a turn is attached with the
  idle ones. The keeper record carries no running state to order by.
- **A running keeper keeps the code it started with.** What it notes for a model write
  changes only for keepers started by a build that carries the change. A keeper started
  earlier can hold `default` for a write the adapter answered with it, and the adopting
  gateway cannot tell that write from a refused one: nothing it reads records which.
  So such a chat reads `default` after each restart until its next cold start. The
  chat's Reload (the tab menu, or the `session_reload` verb) is one: it ends the
  keeper and loads the session, conversation kept, in a fresh process
  (`chat_api.session_relaunch.reload_slot_session`).
- **A config option set through `session/set_config_option` is not cached.** The
  keeper caches the session answer with the later mode and model, not other
  options, so after an adopt the picker shows the option the session was created with
  until it is set again.
- **A downgrade to a build without the keeper runs a second adapter.** That build
  neither adopts nor ends a keeper, so the next message cold-starts a fresh adapter
  on the same session while the keeper runs on until its 300 s window closes.
- **On macOS a same-uid process can hold the socket's accept queue.** `connect()` on
  the keeper socket needs only the directory's 0700 owner; the peer check and HMAC
  refuse the attach, so the residual is a slower handshake, never an attachment.
- **Adapter stderr written while no gateway is attached is not kept.** The keeper
  forwards stderr only to an attached gateway and journals stdout alone, so an
  adapter that fails before the launching gateway's first attach (a sandbox refusal,
  a signed-out account) reaches `ensure_ready` with its exit status but no stderr,
  and the start's stderr classifiers name nothing. A keeper whose launcher reports
  no ready line within its timeout is ended through the launcher only; the forked
  keeper and its adapter then run until the first-attach window closes.
- **The one-bubble join reads row order.** The dashboard joins the `carries_on` row to
  the next agent-started reply; an unrelated agent-started reply that lands first
  (a cron wake on the same chat) is joined in its place.

- **A session token binds only where the tables can speak.** `X-Session-Token` is
  a bearer: a same-uid process that can read `/proc/<pid>/environ` can present a
  neighbour's token. On a shared pid, a declared key is refused
  `peer_session_unbound` unless a lease or a tenancy places it on the nearest
  chain pid (`session_keys_bound_to_pid`, read by
  `token_auth._bound_session_keys_on_chain`). The residual gap is the empty case:
  when neither table speaks about the pid the check changes nothing and the token
  keeps fail-open bearer semantics.
- **The `tenancy` seam in `acp.liveness.LivenessOracle` has no production
  declarer.** All four construction sites take the single-tenant reading, so the
  model-wait DEAD verdict is not degraded on a shared runtime. Wiring it means
  passing a lease-plus-claim count from each site.
- **`providers/base.py` still exposes process-shaped members.** Abort does not use
  them: it takes the opaque `RuntimeAbortTarget` from `runtime_abort_target()`. The remaining members are the bulk of what the pid
  reader ratchet still counts; each needs classifying as a session-level question,
  a runtime handle, or a reading whose owner is the module that holds the pid.
- **Chat sharing is a preview.** The `chat_runtime_sharing` feature preview is off
  by default, so a default install still serves one chat per runtime. The members
  are KAS (its switch on by default), codex (off by default), claude (off by
  default, dashboard chats only), goose (off by default, dashboard chats only; a
  goose Side Chat never shares, because its goose home is the process-wide
  `GOOSE_PATH_ROOT`) and deepseek (off by default, dashboard chats only; a
  deepseek Side Chat never shares, because its READ_ONLY proof is recorded per
  process); kiro-cli is not,
  because some of its session-control frames name no session. A shared codex
  process takes no new chat once any chat leaves it and dies with its last chat
  (`chat_closes_on_departure`, read by `RuntimeOwnership.release`): codex's
  `session/close` leaves the departed session's MCP fleet running, so this bounds
  the leftover fleets to cap-1 per process instead of one per chat turnover. goose
  does not set it: its `session/close` drops that session's agent
  (`AgentManager::remove_session_if_loaded`, goose v1.57.0
  `crates/goose/src/execution/manager.rs`), and the agent's stdio MCP servers run
  under rmcp's `TokioChildProcess`, whose drop kills the child (rmcp 3.4.1
  `transport/child_process.rs`, `ChildWithCleanup`), so a departed goose chat
  leaves no MCP server behind.
- **Membership is narrower than the slice it is compared against.** The app
  backend table claims each spawned backend's root process, plus that root's direct
  children where the gateway's wrap inserted a forking sandbox launcher (so the
  launcher's forked server child is covered). An adopted backend
  (one found already listening on its port), the processes a spawned backend forks
  BELOW that server child, and a backend spawned by another process on this data home
  are in no record, so
  when they run in the slice they are unowned on every pass, and what keeps them
  unsignalled is the argv condition rather than an ownership record. A long-lived
  sandboxed subprocess is the other case and answers by identity
  instead: the sandbox chokepoint stamps `KIROCREW_SANDBOX_TOOL` on its whole tree
  and `_unowned` excludes a pid that carries it and is not a managed harness, so
  tool work leaves the candidate population on exec-time evidence rather than on
  its argv0. Both conditions are required because the marker is inherited while the
  argv test is per process: a harness leaked inside a tool tree carries the marker
  without being tool work, and stays a candidate. The excluded population is
  therefore exactly the one the argv condition withheld already — the kill arm's
  reach is the same, and what the exclusion removes is their count in
  `unowned_alive` on every pass and their withheld-reason audit rows. It removes no
  gate allow or kill attribution, because the argv condition withholds them before
  the gate is asked.
