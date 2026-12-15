# Set up the royalty

Set up one conversation with the Queen, then give the royalty a small task in
Conductor cloud. Start with a read-only investigation: the result should come
back to the Queen without you coordinating the 00 Agents.

You need Python 3.9 or later on macOS or Linux, plus Bash and jq for the upstream
compatibility test. Live work also needs the Conductor CLI with access to your
cloud sessions. GitHub PR reads need an authenticated `gh` CLI. Use agent and model access you already have. Decision 0007 adopts recommended
model profiles with one founding confirmation; the configuration foundation now records those confirmations.
[Validate and pin preferences](configuration.md) before registering a new task. Installing Monarchy supplies no subscription or runtime grant.

## 1. Check the package

In a terminal, clone the repository and enter it:

```bash
git clone https://github.com/tylerhuntington/monarchy.git
cd monarchy
python3 bin/monarchy.py check --royalty examples/royalty.json
python3 bin/monarchy.py check --preferences examples/preferences.json
python3 -m unittest discover -s tests -v
```

The watch-list check prints `"valid": true` with zero tasks. The tests should pass
without credentials or network access. They exercise the record layer, transport
fixtures, skill packages, and an isolated First Mate outcome store. They do not
activate the royalty or prove that an agent follows a skill correctly.

## 2. Give the Queen a home

Open this repository in a dedicated **Conductor cloud workspace**. This workspace
holds the Queen and Emissary; project changes happen in separate task
workspaces. The cloud workspace has its own checkout, so run the remaining file
commands there, from its Monarchy root.

For a new installation, create private working records from the templates. An
existing installation should keep its leadership record and pass its existing
watch-list path to `--royalty` in the examples below.

```bash
mkdir -p .monarchy
cp -n examples/royalty.json .monarchy/royalty.json
cp -n templates/leadership.md .monarchy/leadership.md
```

These files are gitignored. On a disposable machine, retain important handoffs in
an approved durable location before the machine goes away.

The runtime's canonical task state is a private SQLite database outside the
checkout. `.monarchy/royalty.json` is only the observer's watch list; it does not
replace the journal. Follow [the runtime setup](runtime.md) to register the
existing 00 Agent and Emissary sessions before sending a task. Setup starts no
watcher, agent, or service.

Start your chosen agent in that workspace and give it this instruction:

> Act as the Queen using AGENTS.md and roles/queen.md. Set up the royalty for
> the project I specify. Keep a leadership record, use an Emissary for
> coordination, and follow each project's existing rules. Keep my requests,
> status updates, important decisions, and results in this conversation. Start
> with one read-only task. Ask for missing project or model choices before dispatch.

This authorizes setup of that Monarchy installation and the bounded task, not changes to every
repository the agent can access. The Queen records the project, model choices,
report route, and limits, then uses [the Conductor guide](conductor.md) to arrange
the Emissary and task session. Monarchy does not install a service or hooks.

## 3. Try one assignment

Give the Queen an outcome such as:

> In my project, find where CSV exports are built. Return a short explanation
> with file references. Do not change files or publish anything.

The Queen records the brief and endpoint. The Emissary selects the
[skills and project instructions](skills.md) the 00 Agent needs, registers its
native binding, then prepares and explicitly delivers the assignment through
[the runtime](runtime.md). Start with an existing session whose observed profile
matches the requested one; the current CLI cannot explicitly disable fast mode
when creating a session.

For optional status watching, add a row to `.monarchy/royalty.json` using
[the task format](observer.md#register-the-work). Its `repo` must match the native
workspace's repository. The runtime adapter checks that association; the separate
observer does not.

## 4. Get the result in the Queen's thread

Ask the Queen how the task is going. She should give you a concise status and any
choice that needs your input. Routine questions and follow-ups stay with the royalty.

When the 00 Agent finishes, the Emissary ingests its native report and checks the
file references. Independent review ties the result to the exact source revision
before it reaches the Queen's results inbox. The Queen returns the explanation
and evidence in your conversation. Check that it answers the original request.
You should not need to relay a report or ask a
second agent to pick up the work.

If the result is incomplete, tell the Queen what's missing. She routes the
follow-up through the royalty within the original assignment, or asks about any
new scope.

### Optional: inspect the machinery

To inspect the task yourself, run this from the Monarchy root in the cloud
workspace:

```bash
python3 bin/monarchy.py status --royalty .monarchy/royalty.json
```

You should see the task's session status with an empty `errors` list. An idle
status means the turn ended, not that the requested outcome passed.

To exercise recovery, ask the Queen to arrange a handoff to a fresh session.
The successor should recover the request and decisions from the records and
accept ownership through [the succession protocol](succession.md). This checks
how the royalty preserve your direction when an underlying session changes.

## Next

Use [the bounded watcher](observer.md#wait-for-a-change) for a longer task.
Use [the runtime guide](runtime.md) for decision answers, delivery recovery, and
inbox acknowledgments. Each command exits after its work; the Emissary must
arrange the next check.
Add a build task with independent review once the first task returns a checked
result through the Queen.
Keep the [implementation limits](limits.md) visible when deciding how much
supervision to delegate.
