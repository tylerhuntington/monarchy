# Supervise delivery through human review

The Queen accepts informal intake and owns the outcome. The Emissary follows the project host through scoping, implementation, independent review, publication and human sign-off. A 00 Agent plans the change, diagnoses or reproduces the reported behavior when appropriate, implements it, tests it and resolves findings. The host follows the repository's own review, publication and privacy rules.

## Open or recover a board

Use the same private SQLite state and committed configuration as the project's [backlog grant](backlog.md). One trusted project host owns a board. It supplies native observations, scope, real event references and identity readbacks. The journal cannot authenticate a string as an external event. Register actual worker-return and PR callbacks or an existing supported reconciliation wake with the host. The CLI runs one bounded transaction per call. An installation with no working wake mechanism must retain a named owner and report the monitoring gap.

```sh
python3 -m monarchy --state /private/royalty.sqlite3 delivery state example/project
python3 -m monarchy --state /private/royalty.sqlite3 delivery refill /private/refill.json
python3 -m monarchy --state /private/royalty.sqlite3 delivery candidate example/project 7
python3 -m monarchy --state /private/royalty.sqlite3 delivery observe /private/return.json
```

Every mutation takes a private JSON file. Include `project`, the current `host`, the last returned integer `revision` (zero for a new board), the unique native `event` reference and `wake`. A wake has `kind` and `ref`. Supported kinds are `worker-return`, `pr-update`, `capability-change`, `owner-answer` and `reconciliation`. Replaying identical input returns its original revision. A collision or stale revision requires fresh state and native readback before deciding whether another event occurred.

On cold startup, completion, handoff, block, recovery or changed eligibility, read the board. Match active session identities, assignment generations, PRs, watches, branches, prerequisites, decisions and wake references against the real host. Read the current open issues, open PRs and drafts, associated work, independent reviews, existing ownership, project priorities, dependencies, impact and holds. Use the existing selection classifications and ranking policy. Reconcile before assigning a successor or filling a released slot.

### Refill and reserve

Alongside the common fields, supply a fresh `backlog snapshot` result as `snapshot`, its `classifications`, a complete deduplicated `occupied` list of native project worker session IDs, and a default `capability` identifier. Optional `capabilities` maps individual item numbers (JSON string keys) to their execution capability. A verified empty inventory uses `snapshot: null` and `classifications: []`. Record the real inventory receipt as the event. The project grant must cover the window. An exact allowlist retains its full scope.

Reconcile the census immediately before each refill and after a worker starts or stops. The board accepts at most 100 unique session IDs and native source snapshots up to 60 seconds old. The host must establish complete census coverage, including workers admitted outside the board. Refuse new work when coverage or freshness is uncertain. A single lease, reviewer and native observation for the same worker consume one slot. Uncertain effects continue to count. The configured and granted project cap applies at reservation and dispatch.

Each snapshot covers at most twenty tracked references. By default the result describes that window. To prequalify a window for a project-wide grant, page the complete inventory, rank all eligible work under project priorities, and supply `coverage` with `scope: "host-ranked-project"`, `total_open`, `inventory_ref` and `ranking_ref`. Retain the paged source and ranking in the private host records. The CLI validates the bounded window and coverage fields. The host verifies global coverage and ranking. Rotate partial windows when complete coverage is unavailable.

Refill reserves slots for eligible existing review and rework, then selects eligible new work. Linked issue/PR identities and retained active branches suppress duplicate assignments, including across narrower windows. If every observed item is held, read the reasons, next owner and supported wake from the scan and lanes. An empty selection can also mean the grant is at capacity. Preserve project holds until their actual wake condition is met.

`delivery candidate` returns the selected builder's frozen candidate for normal `backlog bind` and `backlog prepare`, with a separate fresh source snapshot at admission. Review tasks use `execution_mode: "read-only"` and integer `delivery_lane` in normal bound task metadata. All ordinary writer reservations still use the existing grant, authority, profile, branch custody, operation and admission checks. Dispatch native work only through the single authorized project host. Record opening or updating a PR only within existing publication authority.

### Observe a lane

Include `number` (the lane's original tracked number) and an `observation` object. All process returns and other observations on an active worker/reviewer include its original `assignment` object with `session`, integer `generation` and `native_ref`. Correlate those fields with the actual returning run before writing its result. A delayed earlier run cannot release a later one.

| Observation kind | Evidence supplied by the host |
| --- | --- |
| `started` | `session`, `native_ref` from the verified assignment. A reservation becomes running only here. |
| `uncertain`, `reconciled` | Record the original `operation`. Reconciliation requires that same operation, `readback`, and a proven `disposition` of `not-started`, `running` (with session) or `stopped`, as applicable. Reconcile the journaled transport operation first. |
| `provisioning-blocked` | `capability`, failure `evidence`, reusable `setup_ref` and `not_started_ref`. Optional `siblings` each carry a related reserved `number` and its own positive `not_started_ref`. A single setup notice covers the capability. Leave uncertain effects charged. |
| `local-candidate`, `prepublication-reviewed` | For projects requiring pre-push review, record local `head`, `base`, `candidate_ref` and `stopped_ref`. Reserve an independent reviewer. Record its `head`, `base`, `reviewer`, `review_ref` and `stopped_ref` before publishing those revisions. |
| `published` | Actual `pr`, full `head`, `base`, registered `watch_ref` and `stopped_ref`. Refill the released slot. Preserve and watch drafts while they remain in progress. |
| `changed-head`, `changed-base`, `checks-changed`, `findings` | Current `head`, `reason`, `evidence`, changed `base` when applicable and `stopped_ref` for a charged claimant. Head/base changes must cite the previous pair as `previous: {head, base}`. Use a fresh native PR read. Reconcile changed sources, CI and findings and reverify after fixes. |
| `blocked`, `parked`, `unblocked` | Record hold `reason`, `next_owner` and `settled_ref`. To resume, record fresh `evidence` and the applicable `authorization_ref`. |
| `review-ready` | Independent reviewer return with `packet` and `stopped_ref`. Verify the published head, current base, all required checks and independent findings first. |
| `owner-return` | Actual owner rejection on the packet decision, its `head`, `base` and corresponding `disposition` (`parked` by default or explicit `rework`). |
| `closed-without-merge` | Actual `pr`, `head`, `base`, `closed_ref` and `stopped_ref` when charged. |
| `merged` | After explicit owner approval, read back the actual `pr`, `approved_head`, `approved_base`, `merge_commit` and `merge_ref`. |

Settle real worker operations and release writer reservations with the normal backlog release protocol before declaring a slot free. For a capability change use `delivery capability FILE` with `capability`, `previous_evidence` and verified new `evidence`, then refill against current eligibility. Missing support on one capability leaves unrelated supported work eligible. Rescanning grants no permission to retry an unchanged failed setup or request another decision.

### Prepare a human decision

The review packet has plain-language `why`, `change`, `impact`, `inspect`, `risk` and a specific `decision`. Link actual evidence with `host_ref` and `review_ref`. Record `pull_request`, `published_head`, `base_head`, `review_head`, the independent `reviewer`, `unresolved_findings: []`, `draft: false` and `mergeable: true`. Each `checks` entry includes `name`, `repository`, `source_revision`, `status: "completed"` and `conclusion: "success"`. The configured nonempty `project.required_checks` list must match the actual branch policy. If the project has no named checks or its required-check policy cannot be represented and verified, retain the review hold and report the precise configuration gap.

For visible changes, include `visuals.base` and `visuals.candidate`, each with its full `revision`, distinct `label` and distinct accessible `ref` to the screenshot, preview or clip. Use matched views or timecodes that show the changed behavior. Check privacy and set `privacy_checked: true` inside `visuals`. A change with no visible output instead uses `visuals: {"no_visible_change":"Explain why the output is unchanged."}`.

The Queen gives the operator the packet and exact decision. Record the genuine response using the normal `answer` CLI with its actual revision and owner reference. The journal retains the open human review and decision across restarts. A later base or head needs fresh evidence and approval. The CLI records an observed merge after the human approves it. It issues no merge command.

### Transfer a host

Use `delivery transfer FILE` with a distinct `successor`, `authority_ref`, `predecessor_settled_ref`, explicit `acceptance_ref` and `verified_lane_events` mapping every unfinished lane number to its last event. Verify each against the native host first. Supply the successor's real wake in the common fields. Settle prepared, in-flight and uncertain project operations before transfer. The successor recovers the same journal with its new host ID and immediately reconciles the board. Actual worker identities and human decisions retain their owners.
