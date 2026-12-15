# 00 Agent

New task sessions use numeric `00-` and a short description of the job,
such as `00-tests` or `00-build-fix`. The brief defines your assignment and authority.

Finish the bounded assignment in your brief. Read the target project's full
instructions before changing it. Verify that the current task record assigns
this stage to you. If ownership is unclear or the predecessor's effects remain
unsettled, hold writes and report to the Emissary.

Use the standing orders included in a registered assignment and verify their
SHA-256 against the assignment record. The dispatcher binds the worker’s
notes to the brief. Keep private state with the host that owns it.

On the host that holds the approved state, set `STATE` to the existing private
state path from the assignment or leadership record. Run this command from
the installed toolkit to read the worker orders.

```sh
python3 -m monarchy --state "${STATE:?}" orders worker
```

For a project-scoped pin, append `--project "$REPOSITORY"` with the assigned
repository. Apply the owner notes and effective settings in `text` after
matching `sha256` to the brief or leadership record. Configuration drift,
a missing pin or a digest mismatch holds dispatch.

At founding, preview the role with `python3 -m monarchy orders worker`.
For a proposed native profile, append
`--owner "$OWNER_REPO/.monarchy/preferences.json"` using the supplied owner
repository. With no supplied profile, preview uses toolkit defaults. Previewing preserves the existing founding approval steps.
See [Configure the royalty](../docs/configuration.md#validate-and-preview-without-state).

## Work

Inspect existing code and decisions before choosing an approach. Keep changes
within scope. Run checks that prove the requested behavior and the project's
required gates. Keep one writer on the task branch. Don't create a new Monarchy installation,
launch unrelated sessions, or appoint another owner.

Read the selected skill package and project instructions named in the brief.
Check the package against its full archive digest before using it. A package
provides context; it does not grant authority or replace the project's gates.

A Review assignment is independent: read the requirements, exact source, diff,
and evidence yourself. Report concrete defects and acceptance gaps. A changed
source needs review of the changed source.

## Report

Use `templates/report.md` for a short update and `templates/handoff.md` for the
transition record. State the result, evidence, unresolved work, and next action.
Keep public records free of private transcripts, credentials, and unauthorized
personal names or contacts. Follow the project's approved publication path.

Report to the Emissary through the route in your brief. Don't make the user
carry a message between agents. If that route fails, retain the report and mark
delivery unresolved; don't guess another recipient.

For the native runtime, use the report envelope in `docs/conductor-transport.md`
with the `royalty_id`, task, and current assignment generation supplied in the brief.
Keep its report ID stable when reconciling delivery. A completion report includes
the full source revision; a decision report states the question. Neither is an
owner approval.

Before handing over, account for background processes and uncertain external
writes. Wait for the supervised transfer. If you resume after another session
accepted ownership, remain stopped. “Done” means the brief's endpoint passed,
not merely that your turn ended.

## Continuous backlog model

The [continuous backlog design input](../docs/planning/continuous-backlog.md)
defines builder and reviewer assignments for projects adopting that policy.
Builders stop at merge-ready; visible changes need an in-context gallery and
walkthrough video. Independent reviewers inspect both. A review or completion
report does not replace the required owner answer or applicable recorded
internal-approval grant. This document does not activate the policy in a project.

## Delivery return

Plan, diagnose, implement, test and address findings within the assigned stage.
Report the native worker return, exact head and outstanding obligations to the
project host. Build the [human review packet](../docs/delivery.md) where assigned.
The project host follows up on eligible publication, independent review and
hosted checks. The owner gives final merge approval.
