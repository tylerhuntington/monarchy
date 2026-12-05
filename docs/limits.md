# What This Version Does

Monarchy supplies role instructions, twelve core skills, and an opt-in runtime for
the royalty. You still need an active Emissary to coordinate the work. Installing
the package starts no agents, hooks, or background service.

| Included | Boundary |
| --- | --- |
| Queen, Emissary, and 00 Agent instructions | Agents must follow them; they are not access controls. |
| Twelve core skills and checked 00 agent packages | Package tests check integrity and contracts; model-driven skill scenarios remain unrun. |
| Private SQLite records for tasks, reports, decisions, and outcomes | Survive local process restarts; host-loss recovery needs a separate backup or durable volume. |
| Assignment generations and operation admission | Fence stale writes through the record API; do not stop native sessions or subprocesses. |
| Conductor message delivery and native report ingestion | Require explicit commands and verified membership of the royalty; do not authenticate new owner authority. |
| Queen and Emissary pull inboxes and explicit bounded forwards | Presenting a result does not acknowledge it. Forwarding requires a known prompt state and qualified opt-in hooks. |
| Durable owner controls | Widening controls require exact answered proposals; handoff records intent only. |
| Category grants and actual answer provenance | Owner-confirmed scope, revocation and current evidence checks; no native owner authentication or GitHub approval/merge action. |
| Durable cadence checks, receipts and builder census | Bounded due/wait passes; roster and observations come from trusted adapters, not the builder cap. |
| Scoped backlog grants, read-only selection and writer reservations | Explicit owner activation and current admission evidence; no automatic scheduler, merge grant or host process fencing. |
| Source-bound completion review | Checks the submitted evidence contract; the reviewer must perform the actual checks. |
| Conductor session and GitHub PR observation | Does not verify test results, merge queues, deployment health, or completion. |
| Pinned First Mate source and isolated compatibility test | Reference distribution, not the engine that runs the royalty. |

The [runtime](runtime.md) processes one bounded command at a time. Preparing a
dispatch saves an intent; `deliver` performs or reconciles the native action.
After an uncertain result, it reads the original identities rather than sending
again. The separate observer only polls. Neither command keeps supervision alive
after it exits.

The [cadence](cadence.md) wait prepares a durable wake intent; it does not prove
the host woke a session or complete the underlying check. Its Claude re-arm
snippet is explicitly opt-in and has no native qualification claim. A timeout
ends that bounded wait. Pause, Stop and configuration drift hold new action;
Queen prompt holds and owner absence preserve internal Emissary supervision.
Repair limits reach agents through standing orders; the runtime does not execute
or count arbitrary repair commands.

The [delegation contract](delegation.md) checks typed action classification and
owner-origin precedents. Trusted adapters supply those facts, current heads and
review evidence; the runtime does not infer them from prose or fetch them from
GitHub. New worker delivery requires an explicit read-only or writer mode.
Writer dispatch reserves a canonical repository and branch across tasks in the
private journal. Historical unknown branch custody holds new project writers;
release needs retained evidence. This local admission contract does not sandbox
agents, stop host processes or prevent unjournaled external writers. See
[backlog](backlog.md) for its trust and native qualification boundaries.

The current [Conductor adapter](conductor-transport.md) targets cloud sessions.
It cannot verify the agent type from session readback, prove human authority from
missing sender markers, or itself observe whether the Queen has an open decision prompt.
The separate [prompt hooks](prompt-hooks.md) persist conservative observations;
their native integration must be qualified before use.
The CLI can enable fast mode but cannot explicitly disable it, so new-session
requests with `fast_mode=False` are held. Workspace creation remains a host action.

Offline tests use controlled transport fixtures and local databases. The upstream
compatibility test runs First Mate's real outcome store in an isolated home.
The separate [native pilot](native-qualification.md) covers message delivery,
cross-workspace reports and a verified read-only result. It does not qualify
unattended operation or native owner authentication. These remain separate gates
in [the adoption plan](planning/firstmate-adoption.md).

The source royalty have additional reporting, forwarding, hook, and delivery
integrations. Decision 0007 adopts their behavior as a staged parity target, with
opinionated defaults and private owner/project facts. The configuration layer now provides strict validation, owner confirmations,
immutable pins and rendered orders. It does not migrate the source royalty. Existing authority
grants, credentials, staging limits and production permissions never transfer
through defaults.

Keep the runtime database outside the source checkout and retain it with a
SQLite-consistent backup procedure. Private handoffs and the observer's
`.monarchy/` files also need deliberate retention. Public Git history is not the
place for private task state.

No production release, infrastructure change, model subscription, or personal
outreach is authorized by installing Monarchy. Those permissions belong to the
owner and each project.

The [bounded backlog runtime](backlog.md) implements scoped selection, capacity,
idle pulls and retained trial-review decisions. The wider
[continuous backlog model](planning/continuous-backlog.md) remains a design input.
This release does not implement its 24/7 scheduler, gallery/video pipeline, native
owner sign-off boxes, or approval-bound merge coordination. Project adoption and
native qualification must precede unattended use.

## Journal upgrades and rollback

Opening an existing journal with this toolkit upgrades its SQLite schema to
version 11, including installations using unprofiled orders or Conductor.
Before opening it, take a consistent SQLite online backup or stop all clients
and back up the database and its journal files together. Rehearse the upgrade
on a copy. For rollback, stop the clients, retain the upgraded journal separately
and restore the pre-upgrade backup with the matching older toolkit. Reconcile
work recorded after the backup before resuming dispatch. Older releases that
support schema 8 cannot open schema 11.
