# Swarm Ops

A swarm and task-graph orchestration control plane for Eva: create a swarm from a YAML
blueprint, advance a validated DAG of tasks, hand out work as leases and task briefs, accept
submissions against written acceptance criteria, keep a searchable blackboard, and report on
progress with Markdown and a self-contained HTML dashboard.

Everything is local and deterministic by default: state lives in one SQLite database under the
plugin's data directory, every step appends to a hash-chained event journal, and optional LLM
help (tick triage, acceptance verdicts, blueprint drafting) goes only through Eva's configured
provider via `services.llm.structured`, inside a per-swarm call budget. The plugin never opens
a socket of its own, runs no subprocesses, and registers an Eva cron job only when you enable
autopilot.

- **Toolset:** `swarm` (16 tools, all prefixed `swarm_`)
- **CLI:** `eva swarm …`
- **Version:** 0.1.0 · MIT · Akita Labs
- **Requirements:** `>=1.1.0` Eva; pure Python standard library (no required dependencies)

## Install

From the Eva Market catalog:

```bash
eva plugins install swarm-ops --enable
```

From a checkout (development):

```bash
eva plugins validate /path/to/swarm-ops --require-sdk
eva plugins doctor /path/to/swarm-ops
```

The plugin has no Python dependencies. `PyYAML` is used when it happens to be installed; without
it a built-in parser for the blueprint YAML subset takes over. SQLite FTS5 is used when the
runtime's SQLite provides it; otherwise blackboard search falls back to `LIKE`.

## Quick start

```bash
# 1. What can I run?
eva swarm blueprints
eva swarm blueprints research-sprint

# 2. Start a swarm (vars fill {{placeholders}} in the blueprint text)
eva swarm create research-sprint --name "Compost brief" \
    --var "topic=curbside compost pickup" --var "audience=city council"

# 3. Advance it: recycle expired leases, promote ready tasks, optional LLM triage
eva swarm tick sw-1a2b3c4d

# 4. What should be done next? (briefs include dep results, notes, time budget)
eva swarm next sw-1a2b3c4d

# 5. Lease a task to an agent and read the brief
eva swarm claim frame --agent lead --lease 900

# 6. Submit the work with evidence (local files are SHA-256 hashed)
eva swarm submit frame --agent lead \
    --summary "Scope: three research questions agreed with the council" \
    --evidence "kickoff notes" --artifact ./notes/frame.md

# 7. Tick again, work the next ready task; override any call with verify
eva swarm verify gather --verdict pass --reason "sources already in hand" --reviewer lead

# 8. Report and dashboard
eva swarm report sw-1a2b3c4d
eva swarm dashboard sw-1a2b3c4d
```

Every command takes `--json` for the raw result and `--now <ISO-8601>` to pin the clock.

## Concepts

### Swarm

A swarm is one *instance* created from a blueprint: a copy of the blueprint's roles, its tasks
(as rows), its budget and the variables filled in at creation. Swarms are stored under a short
id (`sw-` plus 8 hex characters) and can be in state **draft**, **active**, **paused** or
**archived**.

| State | Claim / submit / tick | Notes |
|---|---|---|
| `draft` | refused / left untouched | created with `draft=true`; `resume` starts it |
| `active` | allowed | the normal working state |
| `paused` | refused / left untouched | `resume` returns to `active` |
| `archived` | read-only | `pause`/`resume`/`tick`/`claim`/`submit`/`verify` refuse; autopilot is disabled |

### Blueprints and roles

A blueprint is a YAML (or JSON) file describing one kind of swarm. It declares **roles** — each
with a `name`, a `kind` (`planner`, `researcher`, `worker`, `verifier`, `critic`, `scribe`) and
optional `model_hint` / `toolsets` metadata — **tasks** forming a DAG, defaults for the budget
and optional `vars` with default values.

Bundled blueprints live in `blueprints/` inside the plugin and are always available:

| Id | Title | Shape |
|---|---|---|
| `research-sprint` | Research Sprint | frame → gather → synthesize → draft → review |
| `code-review` | Code Review | scope → read → risks + checks → verdict |
| `incident-response` | Incident Response | triage → contain + root-cause → fix → verify → postmortem |
| `market-briefing` | Market Briefing | scan → drivers → risks → brief → edit |
| `content-launch` | Content Launch | angle → research → draft → assets → review → checklist |

User blueprints are read from `<data_dir>/blueprints/*.yaml` (and `*.yml`). Built-in ids are
reserved: a user file that reuses one is reported in `swarm_blueprints`' `errors` list and
ignored. Blueprint files passed directly to `swarm_create` are read from the explicit path only
after Eva's read policy allows it (`read_denied` otherwise).

### DAG tasks and states

Tasks are validated when a blueprint loads:

- **duplicate task ids** → `validation_error` naming the id;
- **unknown dependency** → `validation_error` naming the task and the missing dep;
- **unknown role** → `validation_error` listing the declared roles;
- **unknown role kind / priority** → `validation_error`;
- **dependency cycle** → `cycle`, with the loop in the message (`alpha -> beta -> gamma -> alpha`).

Task states: `pending`, `ready`, `claimed`, `done`, `failed`, `blocked`, `dead_letter`.

- **Ready** means *pending (or ready) with every dependency done*. `swarm_tick` persists the
  promotion (`pending` → `ready`), and `swarm_claim` also accepts a pending task whose
  dependencies are done.
- **Claiming** a task sets `claimed_by`, `lease_until` and increments `attempts`.
- **Leases** expire when `now >= lease_until`. `swarm_tick` and `swarm_claim` recycle expired
  leases back to `pending` (attempts are kept; an event is recorded), after which the task is
  promoted again on the next tick or claimed directly. `swarm_submit` after expiry recycles the
  task and refuses with `invalid_state` / `cause: lease_expired`, so the agent re-claims it.
- **Blocked** tasks have a dependency that is `failed` or `dead_letter`. When that dependency is
  later resolved to `done` (usually with `swarm_verify`), the blocked task is released to `ready`.
- **dead_letter** is the end of the line for a task that used all its attempts (`max_attempts`,
  default 3, or the task's own `max_attempts`). It adds an entry to the swarm's escalation list
  and records an `escalation` decision.
- **failed** is reserved for an explicit reviewer `fail` via `swarm_verify`; the DAG then blocks
  its dependents.

### Task briefs

`swarm_next` and `swarm_claim` return a brief with everything a worker needs:

- `description`, `acceptance` criteria, `role`, `priority`, `depends_on`, attempt counters;
- `dependency_results` — for each completed dependency: summary, artifacts, evidence, verdict;
- `notes` — blackboard notes linked to the task (`task_id`) or tagged with the task id;
- `time_budget` — lease seconds, lease expiry (for a claim), suggested minutes and the swarm's
  remaining wall-clock minutes;
- `previous_attempt` — after a rework: the failed checks and the reasons, so the next attempt
  knows what to fix.

### Acceptance criteria

Each task carries a list of criteria lines. Three forms are checked deterministically by
`swarm_submit`:

| Criterion | Passes when |
|---|---|
| `contains: <text>` | `<text>` appears (case-insensitive) in the summary, in any text artifact, or in any evidence item |
| `requires-evidence` | at least one `evidence[]` item was submitted |
| `min-evidence:N` | at least `N` `evidence[]` items were submitted |

Any other line is **advisory**: it is recorded in the checks list with `kind: advisory`, and it
is shown to the reviewer / model, but it never fails a submission by itself.

When the deterministic checks pass and a model provider answers within the swarm's budget, the
model is asked for a strict JSON verdict (`{"verdict": "pass"|"rework"|"fail", "reasons": [...]}`)
against the task description, all criteria, the summary, artifacts and evidence. The model's
verdict is final for that submission (a `fail` that leaves attempts remaining is treated like
`rework`). When deterministic checks fail, the model is not called at all.

Outcome:

- **pass** → `done`, `completed_at` set, dependents promoted (`unblocked` lists them);
- **rework / fail** → `pending` while `attempts < max_attempts`; otherwise `dead_letter` plus an
  escalation entry (`escalations`) and a recorded `escalation` decision.

Artifacts are strings. A string that names an existing local file (single line, under 1024
characters, up to 50 MiB) and passes Eva's read policy is stored as
`{"type": "file", "path", "sha256", "size"}` — the file is only read for hashing. Anything else
(including a file the read policy refuses) is stored as `{"type": "text", "text"}`.

### Blackboard

Notes are the swarm's shared memory: a finding, a decision, a constraint, a link. Each note has
an id (`note-0001`, …), optional `key` (stable label such as `decision:scope`), `tags`, optional
`task_id`, and its text.

- **Dedupe:** per swarm by the SHA-256 of the normalised text (lower-case, whitespace collapsed).
  Repeating a note returns the existing id with `duplicate: true` and creates nothing.
- **Search:** `swarm_notes` takes a full-text `query` and/or filters (`tags` — all must match,
  `task_id`, `key`). With FTS5 the query is an AND of prefix terms ranked by `bm25`; without it a
  LIKE-based scorer counts term occurrences (key and tag hits weigh extra). Either way each
  result carries a `score`, and `mode` says which path ran (`fts5`, `like` or `filter`).
- Notes linked with `task_id`, or tagged with the task id, are attached to that task's briefs.

### Budgets

Every swarm has a budget:

| Field | Default | Meaning |
|---|---|---|
| `max_llm_calls` | 20 (or the blueprint's value) | cap on successful `services.llm.structured` calls for this swarm |
| `max_minutes` | none | wall-clock cap measured from creation (paused time counts) |
| `max_attempts` | 3 | default per-task attempt limit; a task may override it |

`budget.halted` becomes true when either cap is reached, and `halt_reason` says which
(`max_llm_calls`, `max_minutes` or both). A halted budget turns **LLM assist off** for tick
triage and submit verdicts — deterministic checks, claims, submissions, verify and reports keep
working, so a swarm is never stuck because a model is unavailable or out of budget. Only
successful model calls are counted: a provider error or an invalid response costs nothing.

### Event journal and decisions

Every mutation appends to an `events` table: `swarm_created`, `task_ready`, `task_blocked`,
`task_claimed`, `lease_expired`, `task_done`, `task_rework`, `task_dead_letter`, `task_verified`,
`note_added`, `autopilot_enabled`, `autopilot_disabled`, `swarm_paused`, `swarm_resumed`,
`swarm_archived`.

Each event stores `prev_hash` and `hash = sha256(prev_hash | swarm_id | ts | kind | actor |
task_id | detail)` over the whole journal, starting from 64 zeros. `swarm_report` and the
dashboard verify the chain and say so (`events_verified`, or `BROKEN at seq N`); editing,
deleting or reordering a row breaks it from that point on.

`decisions` is the human/model decision log: `verify` (reviewer overrides), `triage` (LLM tick
triage: `next_action` as the reason, priority and note in detail), `acceptance` (LLM verdicts)
and `escalation` (dead-lettered tasks).

### Autopilot

`swarm_autopilot enable` registers one Eva cron job through `services.cron`:

- **name:** `eva-swarm-ops-<swarm_id>`
- **schedule:** `every <minutes>m` (default 15, from `swarm_autopilot.minutes` or the plugin
  setting `autopilot_minutes`)
- **deliver:** `local` (output is saved, never posted to a chat)
- **prompt:** asks Eva to run `eva swarm tick <swarm_id>` and report only exceptions
  (dead-lettered tasks, expired leases, a budget halt, a paused swarm); it must not claim,
  submit or verify tasks.

The flag (`enabled`, `minutes`, `job_id`, `schedule`) is stored on the swarm. Enabling again
reuses the same job and updates its schedule when `minutes` changed. `disable` removes the job
and clears the flag. Missing or refusing cron service → `not_configured`; an archived swarm →
`invalid_state`. Archiving a swarm disables autopilot and removes its job.

## Blueprint YAML reference

A blueprint is one mapping. Unknown top-level keys are ignored; the recognised ones:

| Key | Required | Notes |
|---|---|---|
| `id` | no | slug (lower-case, hyphens); defaults to the file name. Built-in ids are reserved |
| `title` | no | defaults to the id, title-cased |
| `description` | no | free text; `{{var}}` allowed |
| `vars` | no | mapping of default values for `{{name}}` placeholders (lower_snake_case) |
| `budget` | no | `max_llm_calls` (0-1000, default 20), `max_minutes` (1-100000, optional), `max_attempts` (1-20, default 3) |
| `roles` | **yes** | non-empty list of `{name, kind, model_hint?, toolsets?}` |
| `tasks` | **yes** | non-empty list of task mappings |

Role fields: `name` (1-32 chars of letters, digits, `_`, `-`; unique), `kind` (`planner`,
`researcher`, `worker`, `verifier`, `critic`, `scribe`; default `worker`), `model_hint` (free
text hint for whoever assigns models), `toolsets` (list of strings, advisory).

Task fields: `id` (lower_snake_case, unique, 1-48 chars), `title`, `description`, `role` (must
be a declared role), `depends_on` (list of task ids; a string is accepted), `acceptance` (list
of criteria strings; `acceptance_criteria` is accepted as an alias), `priority`
(`high`/`medium`/`low`, default `medium`), `max_attempts` (optional, overrides the budget's for
this task).

`{{var}}` substitution applies to the title, description, role `model_hint`, and task title,
description and acceptance lines. A placeholder with no default and no value passed to
`swarm_create` is a `validation_error` naming the missing variables.

### Full example

```yaml
id: research-sprint
title: Research Sprint
description: >
  A focused research pass on {{topic}} for {{audience}}: frame the question, gather primary
  sources, synthesise findings, draft a brief and review it against the frame.
vars:
  topic: the research question
  audience: the decision maker
budget:
  max_llm_calls: 16
  max_minutes: 180
  max_attempts: 3
roles:
  - name: lead
    kind: planner
    model_hint: reasoning
  - name: scout
    kind: researcher
    toolsets: [web, notes]
  - name: analyst
    kind: worker
  - name: reviewer
    kind: verifier
  - name: scribe
    kind: scribe
tasks:
  - id: frame
    title: Frame the question
    description: >
      Restate {{topic}} for {{audience}}: scope, key questions, assumptions, and what a good
      answer looks like.
    role: lead
    depends_on: []
    acceptance:
      - "contains: questions"
    priority: high
  - id: gather
    title: Gather sources
    description: Collect primary sources on {{topic}}; cite each and say why it matters.
    role: scout
    depends_on: [frame]
    acceptance:
      - requires-evidence
      - "min-evidence:3"
    priority: high
  - id: synthesize
    title: Synthesise findings
    description: Turn the gathered evidence into findings, tensions and open gaps.
    role: analyst
    depends_on: [gather]
    acceptance:
      - requires-evidence
      - "contains: finding"
    priority: medium
  - id: draft
    title: Draft the brief
    description: Bottom line first, then findings, caveats and next steps.
    role: scribe
    depends_on: [synthesize]
    acceptance:
      - "contains: next steps"
      - "min-evidence:2"
    priority: medium
  - id: review
    title: Review the brief
    description: Check the brief against the frame; pass it or send it back with reasons.
    role: reviewer
    depends_on: [draft, frame]
    acceptance: []
    priority: high
```

### YAML subset

When PyYAML is not installed the built-in parser reads this subset: two-space indented block
mappings and lists, `- key: value` list items, inline `[]` and `{}`, single- and double-quoted
scalars, block scalars `|`, `|-`, `>`, `>-`, `#` comments, `---`/`...` markers, and
`true`/`false`/`null`. Tabs for indentation are refused. The factory writes exactly this subset.

## Tools

All tools return JSON-serialisable dicts. Expected failures come back as a `ToolError` whose
`details.reason` is a stable code: `not_found`, `invalid_state`, `validation_error`, `cycle`,
`invalid_input`, `invalid_time`, `read_denied`, `write_denied`, `not_configured`,
`already_exists`, `budget_exhausted` (as an `llm.reason`). Sub-causes (such as `not_ready`,
`already_claimed`, `lease_expired`) appear as `details.cause`.

| Tool | Arguments | Returns |
|---|---|---|
| `swarm_blueprints` | `blueprint?` | list: `{count, blueprints[{id, title, description, roles, task_count, priority_order, budget, vars, source, path}], errors[]}`; with `blueprint`: `{blueprint{…, tasks[], priority_order}}` |
| `swarm_create` | `blueprint`, `name?`, `overrides?{budget{max_llm_calls,max_minutes,max_attempts}}`, `vars?`, `draft?` | `{swarm_id, name, blueprint, blueprint_source, state, budget, vars, tasks[], ready[], next}` |
| `swarm_status` | `swarm_id`, `event_limit?`, `now?` | `{swarm, state, counts, progress, ready[], claimed[], blockers{blocked, blocked_detail, failed, dead_letter, escalations}, budget, autopilot, recent_events[]}` |
| `swarm_tasks` | `swarm_id`, `status?`, `role?`, `limit?`, `now?` | `{swarm_id, count, total, tasks[{task_id, title, role, status, priority, depends_on, claimed_by, lease_until, lease_expired, attempts, max_attempts, acceptance, summary, verdict}]}` |
| `swarm_tick` | `swarm_id`, `use_llm?`, `now?` | `{swarm_id, at, state, paused, halted, halt_reason, lease_expired[], newly_ready[], newly_blocked[], released[], ready[], counts, llm{used, reason, model?, decisions?}, decisions[], budget, next}` |
| `swarm_next` | `swarm_id`, `role?`, `limit?`, `lease_seconds?`, `now?` | `{swarm_id, state, at, paused, halted, budget, count, total_ready, tasks[brief…], note}` |
| `swarm_claim` | `task_id`, `agent`, `lease_seconds?`, `now?` | `{task_id, swarm_id, status, claimed_by, lease_seconds, lease_until, attempt, max_attempts, recycled[], budget, brief{…}}` |
| `swarm_submit` | `task_id`, `agent`, `summary`, `artifacts?`, `evidence?`, `now?` | `{swarm_id, task_id, verdict, status, attempts, max_attempts, checks[], reasons[], llm{…}, artifacts[], evidence_count, unblocked[], escalations[], decision_id, budget, next}` |
| `swarm_verify` | `task_id`, `verdict` (`pass`/`rework`/`fail`), `reason`, `reviewer`, `now?` | `{swarm_id, task_id, verdict, status, reviewer, reason, decision_id, unblocked[], blocked[]}` |
| `swarm_note` | `swarm_id`, `text`, `key?`, `tags?`, `task_id?`, `now?` | `{id, swarm_id, task_id, key, text, tags, created_at, duplicate, created}` |
| `swarm_notes` | `swarm_id`, `query?`, `tags?`, `task_id?`, `key?`, `limit?` | `{swarm_id, query, mode, count, total_notes, notes[{id, key, text, tags, task_id, created_at, score?}]}` |
| `swarm_report` | `swarm_id`, `window_hours?`, `now?` | `{swarm_id, generated_at, window_hours, counts, progress, budget, risks[], next_steps[], events_verified, notes_count, markdown}` |
| `swarm_dashboard` | `swarm_id`, `path?`, `now?` | `{swarm_id, path, bytes, generated_at, tasks_count, notes_count}` |
| `swarm_autopilot` | `swarm_id`, `action` (`status`/`enable`/`disable`), `minutes?`, `now?` | `{swarm_id, action, enabled, minutes, job_name, job{id,name,schedule,state,next_run_at}, cron_available}` (+ `removed_job_ids` on disable) |
| `swarm_factory` | `spec`, `use_llm?`, `now?` | `{id, path, title, source, roles, task_count, tasks[] (ids), budget, preview}` |
| `swarm_control` | `swarm_id`, `action` (`pause`/`resume`/`archive`), `note?`, `now?` | `{swarm_id, action, state, previous_state, changed, note, unblocked, autopilot_disabled}` |

`task_id` is the blueprint task id (`frame`). When two swarms share a task id, tools that take
only `task_id` (`swarm_claim`, `swarm_submit`, `swarm_verify`) refuse with `invalid_input` and
list the qualified forms; pass `swarm_id:task_id` (e.g. `sw-1a2b3c4d:frame`).

## CLI

`eva swarm <command>` mirrors the tools. Run `eva swarm` for the short help.

| Command | Example |
|---|---|
| `blueprints [ID]` | `eva swarm blueprints code-review` |
| `create BLUEPRINT` | `eva swarm create research-sprint --name "Brief" --var topic=compost --max-llm-calls 12 --draft` |
| `status SWARM` | `eva swarm status sw-1a2b3c4d --events 20` |
| `tasks SWARM` | `eva swarm tasks sw-1a2b3c4d --status ready --role scout` |
| `tick SWARM` | `eva swarm tick sw-1a2b3c4d --no-llm` |
| `next SWARM` | `eva swarm next sw-1a2b3c4d --role lead --lease 600` |
| `claim TASK` | `eva swarm claim frame --agent lead --lease 900` |
| `submit TASK` | `eva swarm submit frame --agent lead --summary "…" --evidence "…" --artifact ./out.md` |
| `verify TASK` | `eva swarm verify draft --verdict rework --reason "no citations" --reviewer lead` |
| `note SWARM TEXT` | `eva swarm note sw-1a2b3c4d "Council wants cost per household" --tag scope --task gather` |
| `notes SWARM` | `eva swarm notes sw-1a2b3c4d --query "cost household" --tag scope` |
| `report SWARM` | `eva swarm report sw-1a2b3c4d --window-hours 24` |
| `dashboard SWARM` | `eva swarm dashboard sw-1a2b3c4d --path ./dash.html` |
| `autopilot SWARM ACTION` | `eva swarm autopilot sw-1a2b3c4d enable --minutes 10` |
| `factory SPEC` | `eva swarm factory "Audit warehouse security posture" --no-llm` |
| `pause SWARM` / `resume SWARM` / `archive SWARM` | `eva swarm pause sw-1a2b3c4d --note "overnight"` |

Options: `--json` (raw result JSON on every command), `--now <ISO-8601>` (fixed clock, hidden
from help), `--artifact`/`--evidence`/`--tag`/`--var` repeat as needed. Failures print
`error (<reason>): <message>` and exit with status 1.

## The orchestration loop

1. **List / choose** — `swarm_blueprints` (or `swarm_factory` to scaffold one from a one-line
   spec), then `swarm_create` with `vars` and any budget overrides.
2. **Tick** — `swarm_tick` recycles expired leases, promotes ready tasks and blocks dependents
   of failed work.
3. **Next** — `swarm_next` returns the ready briefs in priority order with dependency results
   and linked notes.
4. **Delegate or do** — for each brief: claim it (`swarm_claim task_id=… agent=…`), do the work
   (yourself, with tools, or by delegating to a subagent with the brief as the task), then
   submit (`swarm_submit` with a summary, artifacts and evidence).
5. **Verify** — deterministic checks and/or the model verdict decide pass or rework. Use
   `swarm_verify` to overrule or to resolve dead letters.
6. **Report** — `swarm_report` for a Markdown digest, `swarm_dashboard` for the HTML page; add
   blackboard notes as findings appear so later tasks and later sessions can find them.

### Writing acceptance criteria

- Prefer **one objective check per line** and make `contains:` text a phrase a good submission
  would naturally write (`contains: next steps`, not `contains: ok`).
- Use `requires-evidence` on every task that makes claims, and `min-evidence:N` when several
  independent sources are expected; ask for evidence items that name their source.
- Keep subjective criteria (`tone is right`, `no jargon`) as **advisory** lines — the
  deterministic engine records them and the LLM verdict weighs them, but they never fail a
  submission by themselves.
- Do not make criteria that contradict each other or the description; a model reading the
  brief cannot pass `contains: X` if the description says never to mention X.
- A criterion on a review/decision task is usually unnecessary — leave `acceptance: []` there
  and let `swarm_verify` carry the human call.

### Budget and autopilot discipline

- Set `max_llm_calls` deliberately (default 20): tick triage costs one call per tick with ready
  tasks; each LLM-judged submission costs one. Deterministic work costs nothing.
- Set `max_minutes` when a swarm must not outlive a meeting or a day; wall-clock is measured
  from creation and includes paused time.
- When the budget halts, finish the remaining tasks deterministically (or start a new swarm with
  a bigger budget). Do not keep ticking expecting the model to come back.
- Autopilot only ticks and reports; it never claims or submits. Enable it when you want
  lease expiry and DAG promotion handled while you are away, and leave it off when a human is
  driving the loop.
- `swarm_autopilot disable` removes the job; archiving a swarm removes it too.

### When to pause

Pause a swarm (`swarm_control pause`) when a decision needs a human, when a dependency outside
the swarm is not ready, when the results so far look wrong, or when work must not be handed out
overnight. Claims and submits are refused while paused and tick leaves the swarm untouched;
`resume` re-promotes ready tasks and lets work continue. `archive` when the swarm is finished:
it is read-only from then on, and a new swarm is the way to run the blueprint again.

### Blackboard conventions

- One note = one idea, written to stand alone (the reader has not seen your chat).
- Use `key` for stable labels (`decision:scope`, `finding:waste`, `constraint:budget`) so
  `swarm_notes key=…` finds the current answer.
- Use `tags` for cross-cutting topics (`evidence`, `risk`, `logistics`) and `task_id` (or a
  tag equal to the task id) to attach a note to a task's brief.
- Record decisions and their reasons on the blackboard, not just in a summary: summaries stay
  with their task, notes are searched by everyone.
- Dedupe is by normalised text; do not rely on it to update a note — add a new corrected note
  (the old one stays, which is the point of a blackboard).

## Safety and disclosure

- **Local SQLite only.** All state is in `swarm-ops.sqlite3` under the plugin data directory
  (`services.data_dir`), WAL mode, schema created once in a single transaction.
- **Files written:** that database; user blueprint YAMLs created by `swarm_factory` under
  `<data_dir>/blueprints`; dashboards under `<data_dir>/reports`, or an explicit `path` after
  Eva's write policy allows it (`write_denied` otherwise).
- **Files read:** bundled blueprints; user blueprints (`<data_dir>/blueprints`); a blueprint
  file passed explicitly to `swarm_create`; an artifact file passed to `swarm_submit` (read
  only for SHA-256 + size, only if Eva's read policy allows it). Nothing else.
- **LLM calls:** only through `services.llm.structured` (Eva's configured provider) with strict
  JSON schemas, `purpose="swarm_ops_*"`, `temperature=0.0`, and only within the swarm's
  `max_llm_calls` budget. `llm_assist: off` disables them entirely. A provider error, an invalid
  response or an exhausted budget falls back to the deterministic path (recorded as
  `llm.used: false` with a reason).
- **No network of its own, no subprocesses, no telemetry, no self-updating.**
- **Cron:** one Eva cron job per swarm, named `eva-swarm-ops-<swarm_id>`, created only by
  `swarm_autopilot enable` through `services.cron`, removed by `disable` or on archive.
- **Integrity:** the event journal is hash-chained; reports and the dashboard verify it.

## Settings

Set with `eva config set --force plugins.entries.swarm-ops.settings.<key> <value>`.

| Key | Default | Values | Meaning |
|---|---|---|---|
| `llm_assist` | `auto` | `auto`, `off` | `auto` lets tick triage and acceptance checks use a model when one answers and budget remains; `off` keeps everything deterministic |
| `lease_seconds` | `900` | 30-86400 | default lease when `swarm_claim` omits `lease_seconds` (and for `swarm_next` hints) |
| `autopilot_minutes` | `15` | 1-1440 | default tick interval when `swarm_autopilot enable` omits `minutes` |

## Limits

- Blueprint: roles and tasks are lists; ids are 48 characters max; priorities
  `high`/`medium`/`low`; role kinds the six listed above.
- Budget: `max_llm_calls` 0-1000, `max_minutes` 1-100000, `max_attempts` 1-20 per task.
- Lease: 1-86400 seconds. Name up to 120 characters; agent up to 80.
- Notes: 4000 characters, 12 tags, tag length 32; note text dedupe per swarm.
- Lists: tasks 200, briefs 20, events 100, notes 100, decisions 300 in the report, 5 latest
  notes in the dashboard.
- Artifacts: files up to 50 MiB are hashed (streamed); text artifacts are truncated at 2000
  characters. Evidence items are truncated at 1000 characters.
- Report window: 1-8760 hours.
- SQLite FTS5 is optional; without it note search is LIKE-based and still ranked. PyYAML is
  optional; without it the built-in YAML subset parser is used.
- `max_minutes` is wall-clock from creation (paused time counts). There is no automatic retry
  scheduler: a reworked task waits for the next claim; autopilot only ticks.

## Data and files

```
<data_dir>/                         # services.data_dir (plugin data directory)
  swarm-ops.sqlite3                 # swarms, tasks, notes (+ notes_fts), decisions, events, meta
  blueprints/<slug>.yaml            # user blueprints (swarm_factory writes here)
  reports/<swarm_id>-dashboard.html # dashboards written by swarm_dashboard
```

## Platform notes

Pure Python standard library; no platform-specific code and no compiled dependencies. Works on
Linux, macOS, Windows, FreeBSD, NetBSD and Akita Labs Adamantium. SQLite must be built with
FTS5 for ranked full-text search (the plugin probes it and degrades to LIKE); PyYAML is optional.
All timestamps are UTC ISO-8601 (`YYYY-MM-DDTHH:MM:SSZ`) and compare lexicographically.

## Tests

```bash
eva plugins validate /path/to/swarm-ops --require-sdk
eva plugins doctor /path/to/swarm-ops
cd /srv/eva-agent && UV_CACHE_DIR=/srv/eva-home/cache/uv uv run --no-project --with pytest \
  --python "$VPY" python -m pytest /path/to/swarm-ops/tests -q -p no:cacheprovider
```

The suite is offline: explicit `now=` on every call, scripted `FakeLlm` structured replies, an
in-memory `FakeCron` implementing `services.cron`, `FakePolicy` for denied reads/writes.

## License

MIT © 2026 Akita Labs Inc. See `LICENSE`.
