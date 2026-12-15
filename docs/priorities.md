# Opt-in priorities and native lane observations

A project enables ranked backlog selection by including the optional dotted setting
`ranking.home` in its reviewed project pin. Its value is the absolute path of a
private directory on the registry owner host, mode 0700. Use the existing
founding, pin and backlog grant procedures. A project without this setting keeps
the existing selection order and defaults digest. A ranking run grants no
dispatch, preemption, release or closure authority.

## Offline walk-through

From the toolkit root, create a new disposable example. The helper writes a
fictitious project pin, two source items and local callback envelopes. All
commands in this walk-through run locally.

```sh
RANK_DIR=$(mktemp -d)
AT=$(python3 examples/ranker-preview.py "$RANK_DIR")
python3 -m monarchy priorities --home "$RANK_DIR" validate --at "$AT"
python3 -m monarchy --state "$RANK_DIR/royalty.db" priorities --home "$RANK_DIR" refill
python3 -m monarchy priorities --home "$RANK_DIR" explain issue:2 --at "$AT"
python3 -m monarchy priorities --home "$RANK_DIR" render --dry-run --at "$AT"
python3 -m monarchy --state "$RANK_DIR/royalty.db" backlog select "$RANK_DIR/backlog.json" "$RANK_DIR/classifications.json"
```

Run the selector within five minutes of creating the example. It picks issue 2,
which is parked, user-reported and local-only. Legacy size ordering picks issue
1. The ordinary `backlog select`, idle pull and delivery reconciliation all use
`backlog_selection.select()`. Native scope, wanted facts, source content,
ownership and outstanding dependencies first qualify candidates. The adapter
fills the qualified window in rank order. The candidate ID binds this decision,
its typed group, source digests, pool and capacity. Its bucket for investigations
is `close-out`, followed by `acceptance` for deployed work. Existing issue
classifications work without rewriting the input file.

Backlog binding retains grant and continuation checks. Preparation and worker
admission recompute the ranked candidate using current settings, register,
verdicts, native attempts and fresh source. Both check the actual assigned
native session's pool and held writer reservations inside the journal
transaction. Unmapped reservations count conservatively. Builder caps, branch
custody and the existing one-minute fresh backlog read still apply. The native
callback and GitHub read are separate observations from the journal transaction.
Delivery refill accounts for occupied sessions and retained reservations in
each pool before reserving review, rework or new work. It uses the current
placement for a returning lane. A fresh inventory read can update an
unprepared selection when only its ranking changes. A prepared assignment
keeps its binding. Delivery reserves every typed sweep member together, and
the journal checks for overlap with retained writers across pools. A native terminal
receipt releases only that native attempt. A held writer reservation continues
to count until the journal observes its release.

A ranked review reserves its own current selection. Bind the independent
read-only task to the integer `delivery_lane`. The host must map its session
to the reserved pool and supply a census with a refill read at most one minute
old. Preparation can use that read for the exact reserved source. Supply
`--backlog-snapshot` for a fresh source read at admission. Both steps check
the typed group, operator holds, live occupancy and pool capacity. A prepared
review keeps its candidate, review target and session until reconciliation.
The reviewer acquires no writer reservation or backlog authority.

## Dispatcher receipt boundary

Run the receiver on **one authoritative host**, on a local filesystem. Each
trusted dispatcher owner forwards an observed native event after acceptance,
heartbeat or terminal readback. A placement, reservation, elapsed timeout or
lost acknowledgment supplies no terminal evidence. Workers need only their
assignment. The receiver returns acknowledged receipt IDs and the journal digest.

Exercise both origins against the disposable registry above. Each invocation
starts a new process. A duplicate delivery uses exactly the same envelope.

```sh
python3 -m monarchy --state "$RANK_DIR/royalty.db" dispatcher --home "$RANK_DIR" event --origin native-mac --stdin < "$RANK_DIR/native-mac-accepted.json"
python3 -m monarchy --state "$RANK_DIR/royalty.db" dispatcher --home "$RANK_DIR" event --origin connect --stdin < "$RANK_DIR/connect-accepted.json"
python3 -m monarchy priorities --home "$RANK_DIR" lanes
python3 -m monarchy --state "$RANK_DIR/royalty.db" dispatcher --home "$RANK_DIR" event --origin native-mac --stdin < "$RANK_DIR/native-mac-succeeded.json"
python3 -m monarchy priorities --home "$RANK_DIR" render --dry-run --at "$AT"
python3 -m monarchy --state "$RANK_DIR/royalty.db" dispatcher --home "$RANK_DIR" event --origin connect --stdin < "$RANK_DIR/connect-succeeded.json"
python3 -m monarchy --state "$RANK_DIR/royalty.db" priorities --home "$RANK_DIR" refill --pool guest
```

For a separate Connect guest, its **acceptance/terminal owner** pipes the same
sanitized JSON over an operator-provided authenticated channel. For example,
given an existing SSH alias `atlas-registry-connect` with a forced receiver
command, the exact guest calls are:

```sh
ssh -T atlas-registry-connect < connect-accepted.json
ssh -T atlas-registry-connect < connect-succeeded.json
```

The fixed command at that alias's destination, executed with the installed
toolkit on the Python path, is:

```sh
python3 -m monarchy dispatcher --home /var/lib/atlas/ranking event --origin connect --stdin
```

The local Mac dispatcher calls the equivalent command on that same host with
`--origin native-mac`. Bind the origin and destination directory at the trusted
receiver. The guest controls neither argument. Provisioning the relay and
connecting provider-specific native callbacks are host integration work.

A sample guest event follows. Terminal events reuse the attempt identity and
have a **distinct** receipt, timestamp, native evidence reference and status.

```json
{"project":"atlas","repository":"example/atlas","kind":"issue","number":2,
 "environment":"guest-test","thread":"drawing-thread","run":"attempt-01",
 "pool":"guest","link":"https://example.invalid/threads/drawing-thread",
 "event":"accepted","at":"2030-05-18T12:00:00Z","receipt":"guest-01-accepted",
 "evidence":"guest-native-event-17"}
```

Use `issue` or `pull-request`, and `accepted`, `heartbeat`, `succeeded`,
`failed` or `cancelled`. A grouped assignment can carry `members`, a list of exact
kind/number references including its primary item. Forward the same group on
all receipts so every assigned member stays frozen. A reused thread gets a new native run ID. For
reconciliation submit a JSON array of up to 256 observed events to
`dispatcher --home DIR reconcile --origin ORIGIN --stdin`. Empty and partial
inventories leave previously accepted attempts occupied. A terminal-first
receipt survives a later acceptance. Conflicting content for a keyed receipt or
native attempt raises a conflict and records a private conflict file. A later
matching terminal releases only its attempt. Writer reservation release has its
own journal evidence gate.

When ranking is configured, observing both acceptance and terminal status for
a run triggers a saved refill for its pool. Ready items stay on the board while
all lanes in their pool are occupied. Selection checks capacity before choosing
a candidate. Completion refreshes the queue from current source and operator
directives. It does not start a worker or mark the tracked item done.

Use the same global `--state PATH` on the receiver and on manual refills for
a project with a reviewed pin. A saved refill includes its run ID in the
acknowledgment. A stale or incomplete source returns `refill.status=deferred`
and keeps the receipt. Refresh the source and retry the same envelope. The
queue records which completed native runs it covers, so a retry after a
successful save leaves that run and its stabilization history intact.
The CLI treats `refill --at` as a read-only preview. Omit `--at` to save a
refill against the current clock and record completion coverage.

`priorities --home DIR init` initializes a new registry explicitly. `lanes.json`
contains immutable keyed receipts, their digest and the checked projection,
written together under an advisory process lock with atomic rename and fsync.
Retry the original receipt after an uncertain acknowledgment. Restore the
authoritative registry from backup if an initialized registry goes missing.
Preserve the full private directory when transferring custody.

## Ranking source and configuration

The `ranking.home` directory contains the following private files.

| File | Contract |
| --- | --- |
| `ranking.json` | The ranking settings object. Required keys are `project`, `repository`, `source`, `default_branch`, `capacity` with nonnegative `local` and `guest` integers, and `sessions` mapping native session IDs to pools. Unknown placement defaults to local. |
| `snapshot.json` | For source `snapshot`, provide canonical repository, offset timestamp `as_of`, boolean `complete` and an `items` array. This is a trusted adapter input. |
| `team-registry.json` | In snapshot mode, explicitly provide repository, boolean `paused`, `holds` keyed by number and `do_not_dispatch` objects with numeric `target` and `reason`. Operator holds exclude. Legacy ownership is annotated. A current owner excludes. |
| `verdicts.json` | Trusted verifier observations keyed by current content digest. Initialize to an empty object. |
| `overrides.json` | Operator directives by typed key such as `issue:2`. Initialize to an empty object. |
| `PRIORITIES.md` | Operator-owned board with the exact marker lines shown below. Required for rendering. |
| `approvals.json` | Optional operator dispositions referencing an immutable review batch. |

GitHub mode uses `"source":"github"` and `"team_registry":{"ref":"refs/heads/main","file":"policy/register.json"}`.
The adapter reads the register through the repository's Git blob API. An explicit
`references` window accepts up to 20 typed items. Without it the adapter pages
open issue and PR inventory. Reads are bounded by 500 inventory items, ten
100-node pages per history connection, 200 requests, 8 MiB of response data,
and a 60-second deadline. Connection cutoffs mark incomplete history or
inventory. Failed reads hold the run. Refill and board writes require complete
fresh source. Each native backlog selection still uses its own bounded window.
Hosted reads require an independently configured read-only GitHub client.

The snapshot item requires kind, number, title, body, filing time `createdAt`,
state, labels, `historyComplete`, all comments and the closed/reopened timeline.
Selection also binds `updatedAt`. Comments contain `at`, `actor`, `body` and
optional `bot`. Timeline entries contain `at`, `actor` and `event` equal to
`ClosedEvent` or `ReopenedEvent`. PR facts include head and base, revision,
draft, checks, conflict, review, lines, last commit, closing issues and branch
repository. Issue facts include `blockedBy`, parent, epic progress, size and
referenced `merges` with PR number, title, timestamp, full merge revision and
default-branch ancestry. Meaningful activity uses discussion and commit dates.
Label-only updates do not refresh idle time.

Governed GitHub register `facts` may supplement each typed item with pool
suitability (`guestSafe`), ownership, P0, reports, acceptance criteria, endpoint
and serving receipt, paths, plan, repeated alert and sibling order. Unknown
guests, user reports, security and deployed checks route to the Mac. The
operator can supply named `required_checks` in ranking settings.

The optional dotted project pin setting `ranking.queue_hold.mode` overrides
the private `queue_hold.mode` setting. Supply the global `--state PATH` option
before `priorities` to use the approved pin and its named required checks for
operator commands. A standalone home preview uses the private settings. The
default is `classify`;
`gate` treats the label as a merge gate and `hold` treats it as a work hold.
Classification uses the body and last four comments, named blockers, branch
stack, and the repository register. Project patterns can be supplied in
`queue_hold.park_marker` (three captures for item, relation and successor),
`stop_patterns`, and `unclear_patterns` within that object. A pre-merge ritual
receives a retired note only with explicit `retired_premerge_signoff: true`.
`hold_labels` accepts glob patterns and `ignore_labels_for_holds` defaults to
hold-prod, park and parked. A release hold remains a release constraint.

A later-operation decision can leave implementation eligible. A later owner
approval after an explicit PR stop changes its classification to unclear and
requires fresh confirmation. A completed named dependency or a governed
`endedFreezes` entry for that PR can retire the corresponding hold. Supply
literal freeze names through the scoped register. An unresolved blocker stays
visible, including work parked while another numbered item goes first.

The ranker computes best confidence-weighted paths up to depth six, collapsing
hard cycles and retaining graph evidence. Reports expose score parts, group
anchor and vehicle, digest-bound decisions, explanations, placement, held and
pending items, pool floor deficits, queue changes and batches. The newest
filing anchors a group. A verifier's independent same-intent decision uses
the digest of the sorted pair of current item digests, with `same_intent`,
`independent` and numeric `confidence` of at least 0.8. Similarity alone
produces a proposal. Refills retain the private content-addressed run, current
hold classifications and queue stabilization memory.

PR-only failures use head-bound `redGateDigests` in each PR's governed facts
or equivalent snapshot. Each entry names the failed `step`, its enclosing
`check` if different, the full `revision`, `prOnly: true`, and an `evidence`
reference. An optional `rule` identifies what the step enforces. Three distinct
open red PRs with the same step qualify as systemic. When the project's
`retired_rules` lists the rule, the waiting section shows one
`(auto, systemic)` line for the step with its affected PR count. Refill
recomputes it against current heads. The line proposes operator attention.

## Acceptance and operator actions

A merged title reference, title overlap, or a claim such as “PR #600 merged”
in the issue's own comments can nominate an investigation. The reader resolves
a claimed PR in the same repository and checks its merge revision. Evidence
log PRs with test, docs or chore titles beginning with record, log or note
are excluded from delivery anchors. Links and code spans are stripped before
matching. The original history remains part of the verifier digest.

Deployment requirements use the body's acceptance section and comments after
the latest delivery merge. Environment and acceptance language must occur in
one sentence. A passing record must identify an environment and revision,
include a positive result in the same claim, and survive negation checks.
Use a standalone plain-text comment such as “Staging revision abc1234 passed.”
or “Verified on staging revision web-42 (commit abc1234).” Keep the assertion
in one plain paragraph. Lines may wrap. Indented code examples and claims
split across paragraphs leave the check pending. The whole assertion must
describe the requested deployment. Partial counts, unrelated checks, local
results, placeholders, markup and ambiguous qualifiers leave it pending.
The optional confirmations “All criteria passed” and “No errors” may follow.
A reopen remains unresolved until a later qualifying deployed record. Its nearest comment
supplies the reason. A remaining implementation sentence yields finish
remaining. An acceptance-only remaining sentence yields deployed acceptance.

The report's `rule_work` records the classifier's result. Until a current
verifier confirms a verify-close result, effective `work` is deployed acceptance
with F10, S+2 and local placement. A confirmed investigation receives F16 and
S+4 and can enter a close-out sweep. Each swept issue requires a verified-done
receipt or reclassification before it can leave as completed work.
The classifier checks the whole
history for outstanding prerequisites, remaining scope, deployed requirements
and reopen reasons, in that order. A recent pickup outside the lane registry or
a pending direction decision holds admission. A current verifier entry contains
`confirmed_type`, `at` and `evidence`, and may include `confirmed_flags`.
Allowed confirmations cover check-owner, check-hold and triage-gate. Independent
operator holds and current ownership remain enforced. Configure history patterns
under `acceptance_history` and numeric finish, size and batch values under
`finish`, `size` and `close_batches`. Only verify-close investigations enter
pool-specific sweeps. Each sweep presents at most 15 issues, counting every
member of a same-intent group. Mixed groups retain the work types of their
members in `member_work`. Implementation work comes before verification, and
any deployed acceptance obligation keeps the whole assignment local.

For deployed work, the serving observation must match the requested environment,
identify the revision and show that it equals or contains the relevant merge.
A synthetic example is
`{"environment":"staging","revision":"web-42","ancestors":["bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"],"at":"2030-05-18T12:00:00Z"}`.
Fresh admission reads this evidence on the owner host. A positive verifier
receipt adds `result: verified-done`, exact `revision`, `checksPassed: true`,
named check results in `checks` where required and `passed` covering each
required criterion. Deployment receipts also need `environment`,
`servingRevision` and criterion-by-criterion `observations` describing the
checks. The source and verification must both be within five minutes. A
negative receipt uses `verified-not-done` and lists `remaining` work.
Operator staging acceptance, verified done, stale drafts and fold-ins are
separate proposal batches of at most 20. Evidence comments are local proposals.

To review a saved batch, use its `run` from `queue.json` and its one-based
`batch` index. In `approvals.json`, record the approval ID with `owner_receipt`,
`run`, `kind`, `batch`, the canonical `batch_digest`, and all typed item keys
partitioned into `approved` and `struck`. Digests use
`monarchy.preferences.digest` over the exact JSON value. A struck digest stays
declined and returns to finish remaining. A current `verified-not-done`
receipt for that digest can confirm `finish-remaining` with evidence and a
nonempty list of outstanding work while the decline stays in effect.
Inspect an approved close proposal
with `priorities --home DIR proposal issue:2 --approval REVIEW_ID`. The command
rereads the current open item and evidence and prepares a COMPLETED proposal.
GitHub comments, deployment, acceptance and closure belong to the authorized
operator. Native success alone never moves a product item to Done.

## Board and cadence

Start with an empty automatic region. Preserve the markers as separate lines.

```markdown
<!-- ranker:begin v1 -->
<!-- ranker:end -->

## Waiting on operator
```

Outside the region the operator can write, for example,
`<!-- priority issue:2 pin=1 go -->`, `<!-- priority issue:3 skip until=2030-06-01 -->`
or `<!-- priority pull-request:7 level=2 -->`. For grouped work the newest
filed member with a position directive sets the position. The newest member
with a level, promotion or demotion sets the level adjustment. Holds and skips
on any member apply to the group. Directives also accept hold,
promote and demote. Expired directives are annotated. Refills preserve manual
ordering, notes and history. Only the marked region and explicitly owned
`- (auto) ` lines under the waiting heading are rendered. Review the preview
and pass its whole-file revision to the write:

```sh
python3 -m monarchy priorities --home "$RANK_DIR" render --dry-run
python3 -m monarchy priorities --home "$RANK_DIR" render --write-revision "$REVIEWED_REVISION"
```

The writer verifies the managed digest and whole-file revision, preserves
unowned bytes and line endings, and switches the board with atomic rename.
Concurrent programmatic editors should take the same exclusive `ranker.lock`
while editing. A non-cooperating editor can race the final filesystem rename.

At startup or after operator edits, refresh the source and run `validate`,
`refill`, then `render`. After operator-confirmed completion refresh evidence
and repeat. The dispatcher refreshes the completed pool on receipt.
Use `refill --pool local` or `refill --pool guest` for an explicit refresh. The reported `validation_minutes` and
`refresh_hours` default to 60 and 4. They describe the cadence for a separately
authorized host scheduler. Offline tests exercise the receiver and journal
contracts. Qualification on native hosts and a live GitHub schema is separate.
