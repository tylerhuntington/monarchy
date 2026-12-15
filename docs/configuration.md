# Configure the royalty

Configuration chooses how the royalty behave. It does not grant backlog work,
delegation, spending, production actions or contact with people. It provides
strict configuration, confirmed profiles, durable pins and standing orders.
The [conversation](conversation.md), [delegation](delegation.md) and
[cadence](cadence.md) contracts read these settings. Commands remain bounded;
printing configuration or rendering orders starts no background service.

## Four layers

| Layer | Source | Scope |
| --- | --- | --- |
| defaults | `monarchy/config.py` `KEYS` | Reusable recommendations and bounds |
| project | `.agents/monarchy.json` in a project repository | That project's facts and allowed restrictive limits |
| owner | `.monarchy/preferences.json` in the configured owner repository | Preferences for the royalty and private owner facts |
| overrides | Private royalty records | Allowlisted live restrictions |

Each key has explicit allowed homes. Replace values have a single writable home;
min takes the tightest limit; union adds safety restrictions. A project cannot
set the royalty's voice, profiles or another project's values. The invariant floor cannot
be removed. Keys are flat dotted names. Profile values are explicitly typed
objects; other arbitrary nested configuration is rejected. Files may contain a
`_why` map keyed by settings present in that file.

The schema includes reserved values consumed by later phases.
Inspect the executable `KEYS` table and `config show` for current keys and defaults. Unknown keys,
duplicates, nonfinite numbers, wrong types, wrong homes and out-of-bounds values
fail with safe diagnostics. Python 3.9's standard library is sufficient.

Use the [version 1 schema](../.monarchy/preferences.schema.json) and the
[synthetic example](../examples/preferences.json) for the owner document.

```json
{
  "version": 1,
  "settings": {
    "voice.zone": "Asia/Tokyo",
    "orders.notes.worker": "Include the unit beside each measurement.",
    "policy.preset": "standard",
    "policy.production.validity_minutes": 43
  }
}
```

Validate a working copy before committing it to the owner repository. Only the
schema and synthetic example belong in the public toolkit. At the selected
owner commit, founding and pinning look first for `.monarchy/preferences.json`.
If that path is absent, they read the original flat `owner.json`. An explicit
`--owner-file` selects the exact repository-relative path. A malformed native
file holds the operation. Existing pins retain their original source bytes.

A minimal project file:

```json
{"project.repository":"example/project","project.required_checks":["unit"]}
```

Keep real account facts, protected workspace names and source mappings private.
Neither file may contain activation grants. Model profiles are recommendations
until the two founding confirmations have been recorded.

## Validate and preview without state

```sh
python3 -m monarchy config check /path/to/project/.agents/monarchy.json --layer project
python3 bin/monarchy.py check --preferences examples/preferences.json
python3 -m monarchy orders worker --owner examples/preferences.json
python3 -m monarchy config show --owner /path/to/private/profile/.monarchy/preferences.json --project /path/to/project/.agents/monarchy.json
python3 -m monarchy config show reports.max_lines
python3 -m monarchy orders worker
```

These commands do not create a database, start an agent or install a hook. Preview
output includes values, layer names and supplied `_why` reasons. Keep output
private when it contains owner data. Preview is not an approved configuration.

## Draft risk preferences

An operator opts in by setting a `policy.*` key in the existing native preferences or a
scoped layer. An installation with no risk settings keeps its previous standing orders
and pin digests. Use role notes for tone. Put approval conditions in structured settings.

For example, this private operator profile asks for a screenshot and a short consent
window. The names and values here are invented.

```json
{
  "version": 1,
  "settings": {
    "policy.preset": "cautious",
    "policy.production.validity_minutes": 43,
    "policy.visual.required_evidence": ["screenshot"]
  }
}
```

The standard, cautious and ship-fast presets supply starting values. An explicit
key in the same file replaces the preset suggestion. The trusted operator profile
chooses the baseline within toolkit bounds. Each project or session can then tighten it.

| Setting | Meaning |
| --- | --- |
| `policy.production.approver_role` | Required human consent from the owner, optionally with an independent reviewer. |
| `policy.production.approver_seats` | Allowlist of executing seat identifiers. Human consent applies independently. |
| `policy.production.release_bound_picker` | Require an explicit picker answer bound to the release, rollout and target. |
| `policy.production.validity_minutes` | Maximum age of consent in minutes, from 1 to 1440. |
| `policy.production.prerequisite_stage` | Required passed stage for the candidate. Build, test and staging represent successively stricter gates. |
| `policy.production.target` | Exact deployment target identifier. A scoped input needs an owner exception to redirect the binding. |
| `policy.production.allow_self_approval` | Whether supplemental policy permits the requester to supply the required approval when independently eligible. |
| `policy.production.allow_admin_bypass` | Whether an administrator can seek an exception to supplemental policy. Human consent, host protections and project gates always apply. |
| `policy.production.audit_all_attempts` | Require a record of every attempt, including refusals and replays. |
| `policy.merge.approval`, `policy.merge.required_evidence` | Human approval requirement and additional evidence for the candidate. Project-required checks continue to apply. |
| `policy.outside_contact.mode` | Block contact or require explicit owner approval. |
| `policy.spending.cap_usd_cents` | Maximum cumulative spend per task in integer US cents, conditional on separate spending authority. |
| `policy.spending.synthetic_run` | Optional inclusive lifetime forecast ceiling for one identified synthetic run or test environment, with a human decision route. |
| `policy.visual.required_evidence` | Additional evidence for a visual change. |
| `policy.operations.decision_cadence` | Require an operator decision per batch, checkpoint or action. |
| `policy.routing.allowed_routes`, `policy.placement.allowed_locations`, `policy.identity.allowed_principals` | Private identifiers for permitted routes, execution locations and authenticated people. |
| `policy.output.required_items` | Required output, including evidence links or tested revisions. |
| `policy.publication.allowed_draft_stages` | Accepted stages for draft publication: `working-fix`, `checks-complete`, `review-complete`. |
| `policy.placement.allowed_heavy_locations` | Additional allowlist of private location identifiers for heavy work. Heavy work must satisfy both location lists. |
| `policy.delegation.autonomy` | Constrain a delegated task to its existing grant, preparation or observation. |

Optional visual evidence tokens include `annotated-before-after`, `essentials-view`
and `headed-desktop`. The merge evidence token `owner-sheet-signoff-if-applicable`
requests a recorded owner sheet signoff when the project's signoff condition applies.
The consumer checks applicability and the actual evidence.

The resolver applies defaults, owner, project and overrides in that order for risk
settings. Shorter windows, lower caps and stricter modes win. Evidence and output
requirements accumulate. Allowlists intersect. A null allowlist adds no constraint
and an empty list allows no members. Keep concrete identifiers and working profiles
private. Seats receive effective requirements for their project.

Only the trusted owner profile can specify `policy.relaxations`. Each exception matches
one repository, receiving layer, key, prior effective value and proposed value exactly.
For example, an owner can allow a project to request a different window with this
entry in the profile's `settings` object.

```json
"policy.relaxations": [{
  "repository": "example/greenhouse",
  "layer": "project",
  "key": "policy.production.validity_minutes",
  "from": 43,
  "to": 55
}]
```

An owner can include a key in `policy.locks` to prohibit exceptions for it.
Conflicting lock and exception declarations fail validation. Bounds and required
human authority apply to every value, including exceptions. Production consumers
obtain owner trust through the existing approved source pin. The project pin binds
the repository identity. A working-file preview is for inspection only.

```sh
python3 -m monarchy config explain policy.production.validity_minutes --owner examples/preferences.json
python3 -m monarchy config explain policy.merge.required_evidence --owner OWNER --project PROJECT --overrides SESSION
python3 -m monarchy --state PRIVATE_DB config explain policy.production.approver_seats --project example/greenhouse
```

`config explain KEY` adds `effective_sources` to the selected row. Each source
names a layer and a kind (`default`, `explicit` or `preset`). Preset sources also
name the preset. An unconfigured optional key has no effective sources.
For a minimum, `layers` lists the evaluated layers. A looser or equal proposal
leaves the earlier effective source in place. Replacement, including an exact
owner exception, starts attribution at the replacing layer. For unions, a source
is credited when it adds members. For intersections, a narrower allowlist that
alone supplies the result takes credit. If two lists narrow each other, the
explanation includes both narrowing steps. A null or equally restrictive
allowlist leaves attribution in place.

A file's explicit setting replaces its preset suggestion within that file.
Recorded overrides instead accumulate restrictions across applicable journal
entries in sequence. For instance, a recorded cautious preset followed by an
explicit 60-minute window retains 20 minutes and credits the cautious preset.
The override reason lists the kinds of proposals considered in that layer.
Pin validation, standing orders and the configuration digest use the existing
`config show` representation.

A private consumer can import `monarchy.preferences.read_policy(records, repository)`
to read a detached dictionary from the current pin and effective scoped overrides.
Missing pins and holds raise errors. An empty dictionary means the optional policy is
unconfigured. Offline previews use `monarchy.config.load_file`, `resolve` and
`policy_values` on the same files. The consumer authenticates events and people,
verifies evidence, checks live grants and performs any authorized action separately.

The serial fixture in `tests/risk_witness.py` models one explicit owner-picker flow
using invented identities, a mock event source and a temporary attempt log. Run an
individual portable case from the checkout with the following command.

```sh
PYTHONPATH=tests python3 -m unittest -v test_risk_witness.WitnessTests.test_wrong_target
```

### Offline synthetic spending forecasts

The optional `policy.spending.synthetic_run` setting in the private version 1
profile takes an object such as
`{"ceiling_usd_cents":2713,"approver":"opal-reader","seat":"ochre-desk"}`.
Omission at the owner baseline or an explicit null disables the exception.
A downstream layer can inherit the rule, disable it, or lower its ceiling with
the same human and seat. A conflicting route disables the rule. Enabling,
redirecting or raising it requires the existing exact scoped owner relaxation.
Presets leave this optional rule alone.

A trusted local adapter imports `bind_activity` and `SpendingRun` from
`monarchy.spending`. It binds the inventory's canonical activity ID and native
task once. For a provisioned environment, that ID is the resource identity
across all its jobs and requests. The adapter verifies the inventory, identity,
data classification, tester privileges and automatic expiry outside this module.
It supplies the complete initial lifetime forecast as a mapping of stable cost
items to cents. Each observation is immutable. Use the same journal and ID
after a restart. Route each request to the handle selected by that trusted
context. Bind ordinary and unknown activity to its task for general accounting.

```python
run = bind_activity(records, "mosaic-fixture", "mosaic-task", kind="environment",
                    synthetic_data=True, tester_role="non-admin-tester",
                    automatic_expiry_verified=True, lifetime_estimates={"rental": 2700})
decision = run.estimate("sample-estimate", "materials", 14)
accounting = run.actual("sample-invoice", "materials", 19)
```

`estimate` reads the current project pin and effective overrides under the same
transaction as the observation. Held or missing policy blocks a forecast decision.
Give each cost item its own stable ID. An ordinary `estimate` proposes a whole
lifetime cost, including incurred costs. It can raise the outstanding forecast.
To correct an existing line, the trusted adapter reads `run.forecast(item)`,
verifies the new whole-line amount against that observation, and calls
`run.revise_forecast(receipt_id, item, cents, expected_version=observed["version"])`.
Only the trusted forecaster may select this operation. Keep requests on the
`estimate` path. The version belongs to that activity and item.

A correction replaces the line's previous forecast, including the original
binding amount. The journal retains every receipt and the original inventory
facts. Each fresh proposal or correction advances the line version. A stale
correction raises a conflict. Read the line again and verify that the correction
still applies before issuing a new observation. An exact retry with the original
receipt and predecessor returns the current decision.

The expected total sums the greater of the current forecast and accumulated
actuals for each line. A lower forecast can therefore bring a run back within
its ceiling while preserving incurred costs. Record each incurred amount with
`actual`, including overruns and observations made during a policy hold.
Opening an older journal upgrades it atomically. Existing estimate receipts and
binding amounts keep their original high-water value until a trusted revision.

A qualifying total at or below the ceiling returns `within-run-ceiling`. Above
it, `human-decision-required` identifies the configured approver and seat. A
synthetic test without an initial lifetime forecast returns
`whole-run-forecast-required` while the exception is enabled. Other activity
uses the general per-task cap across all activity recorded for the task in
this journal, including synthetic runs. An eligible forecast compares only its
own run total to the configured ceiling. Both results describe local forecasts. Any human
answer, spending authority and payment remain outside this adapter.

Receipt IDs identify unique observations across the journal. A matching replay
returns current totals. A changed amount, item, kind or activity for the same
receipt raises a conflict. Run the durable fixture with
`PYTHONPATH=. python3 tests/spending_witness.py` to print JSON Lines from an
invented pin, two database opens and the offline adapter.

## Found and pin

Commit both files first. Fetch the project's default branch and ensure the local
`refs/remotes/origin/HEAD` identifies it. Project pins must be ancestors of that
branch, and `project.repository` must match the origin GitHub repository. Owner
pins also require a full commit object ID. The source reader never loads working
file bytes, follows a symbolic file, resolves a moving branch name or honors Git
replacement objects.

Run each command from a clean committed Monarchy checkout. Replace all uppercase
placeholders with actual values; a commit is a full 40- or 64-hex object ID.

```sh
python3 -m monarchy --state /path/to/private/royalty.sqlite3 config founding \
  --owner-repo /path/to/private/profile --owner-commit OWNER_COMMIT \
  --project-repo /path/to/project --project-commit PROJECT_COMMIT
```

This returns two durable decisions: complete role profiles together, then timezone.
The Queen presents each separately through the trusted owner interface. The CLI
creates decision records; it does not open a native host decision box or establish
human identity. After an actual answer, save `{"accept":true}` or
`{"accept":false}` in a private file and record it through the existing `answer`
command with the returned decision ID and revision:

```sh
python3 -m monarchy --state /path/to/private/royalty.sqlite3 answer DECISION_ID \
  /path/to/private/answer.json --revision REVISION --owner-message TRUSTED_OWNER_MESSAGE
```

Only a literal Boolean true accepts. A report, recommended default, numeric one
or merely supplied message reference is not a founding answer. The caller must
already have authenticated the owner through the host route. These local records
do not authenticate hostile processes sharing the operating-system account.

After both exact proposals are accepted, record the approved source pins:

```sh
python3 -m monarchy --state /path/to/private/royalty.sqlite3 config pin \
  --owner-repo /path/to/private/profile --owner-commit OWNER_COMMIT \
  --project-repo /path/to/project --project-commit PROJECT_COMMIT \
  --owner-message TRUSTED_PIN_APPROVAL
python3 -m monarchy --state /path/to/private/royalty.sqlite3 config show --project example/project
python3 -m monarchy --state /path/to/private/royalty.sqlite3 orders worker --project example/project
```

Pins retain exact source bytes, commit/blob identities, SHA-256, toolkit revision,
effective-config digest, order hashes and approval reference. Successors can load
them without source checkouts or network access. `config show` reports drift;
new dispatch/admission holds until the configuration is approved again. Changed
project facts, removed checks, changed defaults/orders or owner sources require
an exact configuration-change decision returned by `config founding` before
re-pinning. A new project cannot silently restore an older owner profile for the royalty.
Profile and timezone answers are reused when their exact values are unchanged.

Changing the owner source for the royalty can put other project pins on hold. Re-pin them
against the newly approved owner source. Re-bind existing tasks with an explicit
assignment-generation change using the records API after reconciling uncertain
operations; never edit a retained brief or delete pending operations to pass a gate.

## Registration and standing orders

`register` requires an approved pin for its project. It fills a missing binding
profile from the confirmed role and rejects a conflicting supplied profile.
`metadata.profile_role` accepts `queen`, `emissary` or `worker` and defaults to `worker`.
The Emissary uses the existing `secretary` identity in durable records. The task retains the pin ID, exact
standing orders and their hash. Dispatch includes them with the unchanged
user-authored brief. Operation admission rechecks the current pin, profile,
orders integrity and pause/stop inside the journal transaction. Readback of an
already uncertain operation remains available while new actions are held.

Existing databases migrate transactionally through v2 (`pins` and `overrides`)
to v3 (`prompt_observations`), v4 (nullable prompt cancellation reasons), v5
(answer provenance and append-only delegation history), v6 (cadence checks and
evidence), v7 (backlog history and writer reservations), and v8 (delivery board, native event receipts and provisioning prerequisites).
Existing ambiguous prompt observations remain unknown with no cancellation reason.
Existing owner answers retain their provenance; migration activates no category grant.
Legacy explicitly bound Monarchy installations remain recoverable before configuration adoption.
After a Monarchy installation adopts pins, legacy tasks need an approved configuration binding
before another external action. Pending decisions and uncertain operations survive
the migration.

Every order has a stable rule marker. The owner may omit named taste rules through
`orders.omit` and add bounded `orders.notes.queen`, `orders.notes.emissary` or `orders.notes.worker` notes.
The original `orders.notes.secretary` and `profiles.secretary` keys remain valid.
Use one spelling per setting.
Invariants cannot be omitted. Project values render as labeled, escaped JSON data,
not instruction text. Worker briefs exclude unrelated private leadership facts. Pinning rejects orders
that exceed the transport budget, and registration checks orders plus the complete
brief without truncating user text.
The renderer supplies forwarding/report limits, repair stop policies and the
leadership cadence/backlog settings with their provenance. The conversation
adapter enforces forwarding and native report-summary caps. Bounded
[cadence checks](cadence.md) consume their configured intervals; repair limits
remain agent instructions, not an arbitrary repair-command executor.
[Backlog grants](backlog.md) bind their own frozen policy and authority separately
from these settings.

## Restrictive overrides

Configuration files admit only allowlisted restrictions. For example, save
`{"royalty.paused":true}` to a private file, then:

```sh
python3 -m monarchy --state /path/to/private/royalty.sqlite3 config override royalty.paused \
  /path/to/private/pause.json --owner-message TRUSTED_OWNER_MESSAGE
```

Overrides belong to the royalty, not the current session. Pause and stop also hold
legacy task admissions before the first configuration pin. An accumulated override
that violates bounds or cannot render is rejected in the same transaction. Min and union restrictions
accumulate without losing earlier restrictions, including limits shared by the royalty and project-specific limits.
`--project example/project` accepts only project-scoped keys. Arbitrary model
changes, grants, false control values and removal of protected entries fail.
Confirmed resume, model and handoff commands use separate answered decisions and
approved receipts; they never become permissive config-file values. See the
[conversation contract](conversation.md). Do not write around these boundaries
directly in SQLite.
