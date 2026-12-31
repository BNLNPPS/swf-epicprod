# PCS Production Planning Workflow

This note describes the PCS-based workflow for ePIC production
dataset requests. It is both an implementation guide and a
summary to confirm that it matches the production
planning workflow foreseen by the production team and taking shape in `eic/epic-prod`.

## Summary

PCS should be the authoritative record for production 
requests, which take form as
task specifications composed from dataset, tag, and production configuration specs.
The tasks are also the source of record for downstream production state as
production progresses. Mattermost/DISpatcher is a two-way conversational
interface between users and PCS. The `eic/epic-prod` issue/PR/Jekyll workflow is
the public catalogue projection of production plans as expressed in PCS data,
with PCS the source of truth.

The current production reality starts from generator-level files supplied by
PWGs or DSCs, input as CSV file spec manifests. PCS must represent
this present reality, describing
those externally supplied inputs explicitly, while also providing a clean path to a
future mode where EVGEN is run as an internal production stage.

## Current Situation

Production coordination has described and prototyped this public intake path:

1. A requester submits a dataset request through a GitHub issue template or,
   later, through Mattermost/DISpatcher as dialog front end to issue creation.
2. A GitHub Action triggered by the issue creation appends a row to `eic/epic-prod`:
   `docs/_data/datasets.csv`.
3. A pull request is opened for review.
4. Once merged, the Jekyll-generated page at the campaign datasets documentation displays
   the new request.

The public CSV currently stores fields such as:

- DSC or PWG
- Dataset Path
- Generator/Dataset Version
- Number of Events
- Background
- New Request
- Pre-TDR Use
- Early Science Use
- Other Use
- Description
- Priority
- Issue

This is metadata that maps onto the PCS components that
compose into either a fully or partially specified production task. 

At present, `Generator/Dataset Version` is a loose string,
not a structured PCS EvGen tag, and `Dataset Path` is an external data source or
manifest, not a tag attribute.

## PCS Authority

PCS is designed to be the authoritative source and record for task configuration:

- request state
- inferred and confirmed metadata
- associated physics, EvGen, simulation, and reconstruction tags
- input and output datasets
- production configuration
- workflow mode and stage structure
- validation status
- public catalogue issue, PR, row, and page references
- user comments
- downstream production status and task IDs

PCS definition and composition into tasks is currently based in a web interface.
Intake goes through a single service layer (`pcs.services`) that is the source
of truth for validation, idempotency, and lifecycle. REST and MCP are peer
surfaces over that layer: each is a thin adapter that turns wire-format input
(HTTP body or MCP args) into a service call and the service result back into
wire-format output.

- **Bots trigger; they do not mediate.** DISpatcher receives a Mattermost
  event, then calls a PCS MCP tool. Bots do not embed PCS logic. Intake
  decisions, validation, and persistence live in the service layer.
- **Web UI uses REST.** PCS web pages call PCS REST for reads and writes;
  nothing in the UI bypasses the service layer.
- **MCP and REST are peers over the same services.** Adding a new
  operation is "add the service function, expose it via REST and MCP" —
  the two surfaces stay aligned because they share business logic.
- **Scripts and other automation** typically call REST (e.g. `pcs-task-cmd`
  is a stdlib HTTP client over REST). They could equally well use MCP;
  the contract is the same.
- **GitHub issue creation, when needed,** is performed by PCS server-side
  on receipt of a 'go' from the bot/user via REST or MCP — programmatically
  precise, so traceability and review are preserved.

User-supplied comments arrive through whichever front-end the user chose
(bot, web, script). PCS records them as part of the request history through
the same service layer. The bot's job is to relay PCS responses (questions,
inferred values, short option lists, validation errors) back to the user;
PCS's job is to compute them.

The intake surface — REST endpoints and the corresponding MCP tools — is
listed under "Intake Surface" below.

## Model Direction

Tags remain reusable attribute sets. They do not carry concrete file paths or
manifests. A concrete data sample is a dataset, described by one or more tags.

PCS should keep one generalized dataset model and extend it to cover externally
supplied data as well as internally produced data. The key additions are:

- stage or role, e.g. `evgen`, `simu`, `reco`, `full`, `log`
- source kind and source location, e.g. CSV manifest, path, URL, Rucio DID, file list

The present externally supplied EVGEN files are then ordinary PCS datasets with
`stage=evgen` and `source.kind=csv_manifest` or another external source kind.
They are described by PCS physics and EvGen tags, but their file/path/CSV
source is dataset metadata, not tag metadata.
Future PCS/PanDA-produced EVGEN outputs are also ordinary datasets, with
`stage=evgen` and an internal production source when that exists.

Interim implementation: externally supplied EVGEN inputs are represented in the
existing `Dataset.metadata` JSON rather than by new database columns. The
metadata convention is:

```json
{
  "stage": "evgen",
  "source": {
    "kind": "csv_manifest",
    "location": "path/to/input.csv"
  }
}
```

This keeps the external-input capability lightweight and transitional while
preserving the path to a later first-class workflow/stage model for EVGEN run
inside PCS/PanDA.

Production tasks should compose lists of datasets rather than a single dataset:

```text
ProdTask
  prod_config
  input_datasets[]
  output_datasets[]
  overrides
  status and submission tracking
```

The current `ProdTask.dataset` is really the output dataset. The current
`ProdTask.csv_file` is really source metadata for an external input dataset.
Both should migrate in that direction while preserving backward compatibility.

`ProdConfig` should carry workflow-mode defaults: external EVGEN input, internal
EVGEN stage execution, stage template, transformation or executable, splitting
strategy, resources, and site/queue defaults. Task-level `overrides` remain the
last-mile specialization mechanism for a reusable production config.

## Workflow Modes

The same production intent should be expressible in two modes:

```text
external EVGEN dataset -> simulation/reconstruction -> output dataset(s)
```

and later:

```text
internal EVGEN stage -> simulation stage -> reconstruction stage -> output dataset(s)
```

The internal EVGEN case should still be one PCS production task or request,
with an internal workflow graph describing the stages. It should not require a
graph of multiple top-level PCS tasks. The model should also allow both modes
to be run and compared under the same physics, EvGen, simulation, and
reconstruction metadata.

## Lifecycle

The public catalogue publication state is not production readiness. The
current issue fields are sufficient to create a public planning row and a
partial PCS request, but not a fully specified PCS production task.

The PCS lifecycle is the simple five-state set already on `ProdTask`:

```text
draft  →  ready  →  submitted  →  completed | failed
```

`draft` covers every incomplete state — missing metadata, missing tag
mapping, unvalidated inputs, partial public-catalogue projection. When
everything required is in place and the operator has confirmed, the task
transitions to `ready`. From `ready` the operator submits, which
transitions to `submitted`; PanDA then drives the terminal transitions
to `completed` or `failed`.

PCS infers likely values where possible, surfaces missing fields and
validation errors via the same surface (web / REST / MCP), and supports
operator completion through templates and defaults. The visible state
stays `draft` until readiness checks pass and the operator confirms;
there is no separate `needs_metadata`, `planned`, or
`ready_for_operator_review` state — those are sub-states *inside*
`draft` driven by validation, not enumerated transitions.

The readiness checks (`prodtask_readiness_problems`) are what a valid
submission needs and what the production dispatcher needs to place the
task (CONTINUOUS_PRODUCTION.md, The intake): a physics output
configured; a matched EVGEN input; coherent background parameters; the
physics tag's beam matching the sample; an ion beam's isotope
resolvable; a per-job event count (`events_per_job` on the
configuration, `max_events_per_job` on the task, or a trial's measured
cost); an event target (the edition's, else the request's count); a
priority level (the task's, the campaign plan entry's, or the
request's); and the declared walltime and memory within the pinned
queue's `maxtime` and `maxrss`. Two more follow as recorded stamps
rather than live checks: the input's replica availability, written by
the nightly EVGEN sweep, and a current payload-canary verdict for a new
or changed configuration.

PCS should store the public catalogue mapping internally:

```text
public_catalog_repo = eic/epic-prod
public_catalog_issue
public_catalog_pr
public_catalog_row_index
public_catalog_csv_path = docs/_data/datasets.csv
public_catalog_row_key = Issue=<issue number>
public_catalog_page_url
public_catalog_commit_sha
```

The GitHub issue number is the durable update key. The visible row index is a
useful human locator, but advisory.

## Intake Surface

All intake — from bots (via MCP), scripts, and the web UI — goes through
the same service layer (`pcs.services`). REST endpoints and MCP tools are
peer adapters over the same service functions; the contract (validation,
idempotency, lifecycle rules) is identical on both surfaces.

| Method | Endpoint | Purpose |
|---|---|---|
| POST   | `/pcs/api/datasets/`                          | Generic create. Body carries `metadata` (validated for external source.kind/location). |
| POST   | `/pcs/api/datasets/intake/`                   | Idempotent: given a CSV-manifest location (+ optional tag handles), find-or-create the external EVGEN Dataset, return its DID. |
| POST   | `/pcs/api/prod-tasks/`                        | Generic create. |
| POST   | `/pcs/api/prod-tasks/intake/`                 | Idempotent on a request key (e.g. `epic-prod#<issue>` or `csv_path+row_key`): create a draft ProdTask, ensure linked input Dataset(s), persist `public_catalog_*` mapping fields in `overrides`, return the task. |
| POST   | `/pcs/api/ingest/request/`                    | From a PC-ingest line: the request anchored on the line's edition and the draft task in its campaign, as the CSV import records a catalog row (PCS_INGEST.md § Creating the request). |
| POST   | `/pcs/api/prod-tasks/<name>/link-input/`      | Link an existing Dataset as input by DID (writes `overrides.input_dataset_did(s)`). Sugar over PATCH. |
| POST   | `/pcs/api/prod-tasks/<name>/set-status/`      | Lifecycle transition with rule enforcement (e.g. only `ready → submitted`). |
| POST   | `/pcs/api/prod-tasks/record-submission/?name=`| Record JEDI submission outcome (`panda_task_id`, `status='submitted'`). Rejects if `panda_task_id` already set, or `status != 'ready'`. |
| GET    | `/pcs/api/prod-tasks/command/?name=&fmt=`     | Submission artifact — `condor`/`panda`/`jedi`/`dump`. |
| GET    | `/pcs/api/{datasets,prod-tasks}/`             | List with filters (`stage`, `source_kind`, `status`, `public_catalog_issue`, …). |

### Idempotency keys

The two `intake/` endpoints are idempotent and require a stable key in
the request body:

- `datasets/intake/` keys on `source.location` (+ `source.kind`, default
  `csv_manifest`). Repeated calls with the same location return the same
  Dataset row.
- `prod-tasks/intake/` keys on either:
  - `public_catalog_issue` when the request originated from a GitHub
    issue, or
  - `(public_catalog_csv_path, public_catalog_row_key)` when the request
    is identified by a row in `datasets.csv`.

Repeated calls with the same key return the same ProdTask row, never
duplicate. New input fields are merged into the existing draft (until
the task is locked or submitted).

### MCP tools

Each MCP tool is a peer to the corresponding REST endpoint, calling the
same service function. The two surfaces stay aligned because they share
business logic.

Read:
- `pcs_dataset_list(stage=None, source_kind=None, source_location=None, scope=None, name_contains=None, limit=20, offset=0)`
- `pcs_dataset_get(did=None, dataset_name=None)`
- `pcs_prodtask_list(status=None, public_catalog_issue=None, name_contains=None, limit=20, offset=0)`
- `pcs_prodtask_get(name)`
- `pcs_prodtask_artifact(name, fmt='dump')` — `condor` / `panda` / `jedi` / `dump`

Write (intake / lifecycle):
- `pcs_dataset_intake(source_location, source_kind='csv_manifest', physics_tag=…, evgen_tag=…, simu_tag=…, reco_tag=…, detector_version=…, detector_config=…, scope='group.EIC.evgen', stage='evgen', description='', created_by=…)` — idempotent on `(source_kind, source_location)`.
- `pcs_prodtask_intake(public_catalog_issue=…, public_catalog_csv_path=…, public_catalog_row_key=…, name=…, dataset=…, prod_config=…, description=…, input_dataset_did=…, public_catalog_*=…)` — idempotent on the catalogue key.
- `pcs_prodtask_link_input(task_name, did=None, dids=None)`
- `pcs_prodtask_set_status(task_name, status)`
- `pcs_prodtask_unplace(task_name, reason, by='')` — return a placed task whose work has not started to the pressure front, which places it again by present conditions (CONTINUOUS_PRODUCTION.md, Unplace).

Submission itself (`pcs-task-cmd <name> --submit`, which calls
`pandaclient.Client.insertTaskParams()`) is **not** exposed via MCP.
The MCP server runs on swf-monitor and has no operator PanDA auth
context; the operator runs the CLI on a host where their proxy or
OIDC token is live. A future `pcs_prodtask_submit` MCP tool needs an
OIDC service account on swf-monitor first.

### Public catalogue mapping fields

Stored in `ProdTask.overrides` under reserved keys (no schema columns
needed for the interim model):

`public_catalog_repo`, `public_catalog_issue`, `public_catalog_pr`,
`public_catalog_row_index`, `public_catalog_csv_path`,
`public_catalog_row_key`, `public_catalog_page_url`,
`public_catalog_commit_sha`.

## Request Composer

The request composer (`/pcs/request/`) is the native intake surface on the
path to replacing the Google Form, which serves as its guide rather than its
specification. A requester names who the request is for, the physics in plain
terms, how many events and what for, and the page shows, live, the physics
configurations the system already has that match: what they are, where they
were produced, and how much. Contact name and email are required, prefilled
for signed-in users.

A request names at least one group: physics working groups (`PWG_OPTIONS` in
`pcs/working_groups.py`), detector subsystem collaborations by broad category
(`DSC_OPTIONS` there), or both. The form offers these alone; for a category
that is not listed it says to contact the Production WG. The working groups
are shown with the campaign plan's short forms (`PWG_FORM_NAMES`); the stored
value is the option string.

What else a request must give follows the kind of simulation it asks for,
whoever asks (`REQUIRED` in `pcs/request_form.py`):

| Kind | Required |
|---|---|
| Event generator | physics process, generator and its version, input files, configuration repository with its tag or commit |
| Single particles | particle, energy, and an angle range or eta |

A generator request based on an existing configuration gives its input files,
repository and tag as well. Beams, species, Q², sample variant, background,
event count, intended use and description are optional. The page marks the
required fields and lists what is still needed beside Submit; the service
refuses a request that is not complete. The kind is kept as
`data['simulation']`; a request made before the form asked it has none, and
the request list holds it to the rule it was made under (generator version,
input files, repository and tag, of a working group's request only:
`PWG_REQUIRED` in `pcs/services.py`).

Numbers and gun settings are read as people write them, by
`pcs/request_form.py`; the page shows how it read them, and what cannot be
read is refused with what to write instead:

| Field | Written | Recorded |
|---|---|---|
| Events | `10M`, `1e6`, `1.5 million`, `500,000` | the number |
| Particles | `pi+, pi-`, `pi+ and pi-` | the names |
| Energies | `500 MeV`, `1, 5, 10 GeV` | `500MeV`, `1GeV, 5GeV, 10GeV`; a gun runs at a fixed energy, so no ranges |
| Angles | `3 to 50 deg`, `eta -1.7, 0.0` | `3to50deg`, `eta-1.7, eta0.0`, as sample names write them |

A single-particle request covers one sample for each combination of its
particles, energies and angles, `data['samples']` in number when more than
one. Its event count is asked per sample, and `nevents` holds it so: it is
the event target of the physics configuration the request is bound to, which
is one sample. The request list and the Requested events page show the total.
A request based on an existing sample is asked for its events in total, those
that exist included, as the target is the largest request and adds nothing to
what was delivered. The input files are at most 500 characters, what their
column holds.

A request naming a PWG also records whether its submitter confirms that the
simulation was requested in the past or passed the test production
(`data['requested_or_tested']`, the physics analysis coordinators' request of
2026-12-07); the confirmation gates nothing. The groups are kept as
`data['pwgs']` and `data['dscs']`; the requestor column holds the PWGs joined,
or the DSCs when there is no PWG, or the first and a count when that exceeds
the column.

The background chooser offers overlays only, the configurations a signal is
mixed with (`k` tags of type OVERLAY or carrying a sources file), never the
single-source samples they are built from. Each overlay shows the beams it
was made for and the sources it mixes, with their rates, from the sources
JSON PCS holds (PCS_BACKGROUND_TAG.md); one whose JSON PCS does not hold says
the production team confirms its composition. Only overlays made for the
request's beam energies are offered, and the service refuses a registered
background made for other beams; a side a tag leaves unrecorded constrains
nothing, and single particles, which have no beams, are offered every
overlay. "Use this"
bases the request on an existing configuration, recording the same
physics-configuration anchor the CSV import writes, so a composed request
projects onto campaign editions exactly like an imported one. Changing the
physics, the sample variant, the background or a recorded generator version
afterwards clears it. A request for several samples is based on none; the
samples of it that exist are shown for information. Small production samples
and guns the form cannot ask for (the superseded eta scans) are not offered. The mapping is
deterministic throughout: form fields land in the request's filter block and
columns; no inference intervenes.

Submission is a `/pcs/api/` POST (external-safe through the swf-remote
proxy) gated by login; the page itself is readable by anyone, with the
submit control visible but inactive for visitors. Each submission is an
action-stream event. The confirmation, with what was recorded, takes the
form's place, so a request is sent once.

The composer is also the first "my epicprod" surface: the signed-in user's
past requests are shown as the starting point for the next one ("start from
this"), and their groups and contact are remembered in per-user
preferences. The same identity surface is where user-level analysis support
enters later — the system that knows a user's physics and runs their bulk
production is positioned to run their analysis over it as well.

### Revising a request

Every request is revised on the form: Revise on the request list opens
`/pcs/request/?revise=<pk>` filled in from the request, and saving updates the
request in place (`POST /pcs/api/requests/<pk>/revise/`,
`services.prodrequest_revise`). The physics analysis coordinators and
operations may revise any request, and its submitter one made on the form
(`services.may_revise_request`).
Submission and revision go through one check of the form's fields
(`services._request_form`), with one difference: a revision is saved whatever
it holds, and the request list shows what the request still
lacks (Torre Wenaus, 2026-12-03: "obv when we are declaring request to hasve
incomplete info they have to be reviosable"). A revision replaces the fields
the form writes and keeps the rest: priority, issue, convener reviews and
their histories. Each revision is kept in `data['revisions']`, with its time,
who made it and the earlier value of every field it changed, and is an
action-stream event; the list shows the latest under the request.

On a request that is already submitted the form first asks what the revision
is for, and sends the answer as `again`:

- **A new production** (true), such as more events, or for a later campaign. The
  request goes through its steps again (The request list, Asking again). It can
  be saved with no field changed.
- **A correction** (false). What was submitted is still right, and the request
  stays submitted, unless the correction asks for more samples than were; its
  row says when it was corrected.

Asking again by mistake is taken back on the same form with A correction, until
operations link the request to a sample anew: it is then submitted as before,
with its earlier priority. Before a request is submitted the question is not
asked, and a revision keeps what was reviewed and prioritized. A call without
`again` never moves a request to another round.

The campaign sheet's, the sample registrations' and the legacy requests
record their physics as the sample they were made for. The form opened on one
says where it came from and is filled in from that sample: its physics,
generator version and background. The sheet's group code gives the group, and a
release link in its generator column the repository and tag
(`request_form.read_release`). What the form cannot ask for, such as the angle of
an eta scan, is left empty. The first revision records the request in the
form's terms, with what was recorded before in `data['revisions']`. It keeps its
source, shown under Made by, its sample, and a requestor the form does not know;
the form goes on saying what the sheet said of a background until one is chosen.
A correction leaves it where it stands and needs no contact. Who asks for a new
production of it is the contact of that. Once it is asked for again it is held to
what the form asks and goes to the conveners like any other
(`request_steps.follows_form`); what it lacks then waits on who asked for it
again (`request_steps.askers`). A generator or version that was not on record is
filled in without making it another sample. A new import of the sheet leaves a
revised request alone, and a request that names an edition the import renames
follows it.

A request made before the form asked the kind of simulation opens as single
particles when its process is SINGLE, and as an event generator otherwise; once
a revision changes it, it is held to today's rule. The contact is filled in for
signed-in readers only.

A request made on the form may be deleted by the people who may revise it, from
the form opened on it, after a confirmation (`POST /pcs/api/requests/<pk>/delete/`,
`services.prodrequest_delete`; Torre Wenaus, 2026-12-03: "add confirmed
delete"). A request that production tasks name as their originating request
is not deleted. The action-stream event of a deletion carries the whole
record, columns and data.

A request made before the form had its own generator-version field carries
the version in its generator text ("MG5_aMC v3.7.0"); the list reads it there
(`services.request_generator_version`), and the form opened on such a request
shows it in the version field.

## The request list

The request list (`/pcs/requests/`, Requests → Request list in the user view)
shows every production request, newest first, from the request form, the
campaign sheet, sample registrations and legacy submissions, and says of each
which step it is at and who acts next. What a sample has delivered is not
repeated there: a submitted request links its samples on the campaign plan and
the status grids.

### The steps

A request goes through four steps, drawn on its row as a track with the next
step written under it (`pcs/request_steps.py`). The step is read from the
request and its samples' tasks each time, never stored.

| Step | A request is at it when | Who acts |
|---|---|---|
| Request | it lacks required information (`services.request_missing`), has an open problem, or a convener returned it and it has no priority | Requester |
| Review | a working group's request held to the form has no convener review and no priority | Convener |
| Priority | it has no priority | PAC or operations |
| Submit | it has a priority, and fewer samples submitted than it asks for | Operations |
| Submitted | as many samples as it asks for are in the ready buffer or in PanDA | nobody |

- **A review is advice.** A priority moves a request on without one, and in
  spite of a return; without one the track then reads "No review" (Torre Wenaus, 2026-12-01: "do not gate
  anything on it"). The campaign sheet's, the sample registrations' and the
  legacy requests are not asked for one until they are asked for again, and a
  request naming no working group never is.
- **A revision hands the request back.** When it was revised after a problem
  was flagged, the PAC checks the revision (**Check revision**: settled, or
  still a problem, which sends it back); when it was revised after a convener
  returned it, the conveners review it again.
- **The steps gate nothing.** Submitting a task does not depend on its
  request's step.

### Asking again

A submitted request revised for a new production starts again from the first
step (`request_steps.asked_again`: the time of its latest revision marked
`again`). What was done before stays on record and counts for nothing in the
new round:

- **Reviews** made before it are history, so a working group's request is
  reviewed again.
- **The priority** has to be set again. The earlier one goes with the mark on the
  revision; until a new one is set the row says what it was, and until the
  request is submitted, how many events it asked for before.
- **The samples** it was submitted as stay linked, shown in the opened row under
  Earlier, and count for nothing whatever their tasks do; what still waited in
  the ready buffer was sent for the earlier round. Operations mark the request
  submitted again, with the same sample or another. A sample adopted on the form
  in the revision is the request's own, as on a new request.

On the campaign plan the request stands in each campaign as it was asked there
(`services.pc_request_projection`): with the events and priority it was
submitted at in every campaign up to the last its sample was sent in (`ran_in`
of the link), where the priority control does not write to it, and with those it
asks for now in a later one, if it still asks for the same physics
(`request_steps.asks_the_same`) and that sample is not marked yet. The next
campaign is proposed with what it asks for now, as long as its row there is
not decided (CONTINUOUS_PRODUCTION.md, Campaign assembly), and a task with no
priority of its own goes out at the priority the request has in its campaign
(`services.pc_anchored_request_priority`).

The same sample in the next campaign needs no revision: the campaign plan
carries it.

### The samples of a request

A request is linked to the physics configurations that serve it, by one of:

- `data['physics_config_anchor']`, the edition the request was made for: the
  sheet import, a sample registration, a legacy ingest, or an existing sample
  adopted on the form;
- `data['sample_links']`, the samples operations submitted it as, one for each
  sample asked for. Where there are any they take the anchor's place, on the
  campaign plan too (`services.pc_anchored_requests`). Each keeps the label,
  the edition's id, who made it and when; the edition is found by its id, so a
  link follows it when it is renamed.

Operations make the second kind with **Mark submitted**, giving the pc numbers
(`POST /pcs/api/requests/<pk>/samples/`, `services.prod_request_samples_set`).
It submits nothing by itself: the task is made and queued as before, and a
request linked to a draft task turns to Submitted when that is queued. It is
open to operations at every step, since the steps gate nothing. Remove link, in
the opened row, takes a wrong one back. When a revision leaves more samples
linked than are asked for, the request waits at Submit until the extra links
are removed or all of them are sent.

A form request counts only what was sent to the ready buffer or PanDA after it
was made, so adopting a sample that ran earlier does not make it submitted. A
task is dated by its newest attempt; a residual rerun does not date it, since it
completes an older run. When the earlier run is what was asked for, operations
confirm it and the link records so (`earlier`); a sample that also has a new
draft task offers this in the opened row (Its earlier run was meant). For the
other sources, which record work that was under way, every run counts. Trials
never count.

### The page

- **Boxes** count the requests by who acts next: Open (not yet submitted), the
  reader's own (Mine), Requester to fix, Convener to review, PAC to prioritize,
  Ops to submit, Submitted. A request is in one step's box. Pressing a box
  shows it, pressing it again or Show all shows every request.
- **It opens** on Open for the PAC, operations and visitors, on Convener to
  review for a convener, and on Mine for anyone else; an empty box gives way to
  Open.
- **The filter** is the campaign plan's: a search over the whole row and
  checklists for Group, Priority, Made by (the source) and More (open problem,
  not confirmed as requested or tested, possible duplicate, has a trial, reviewed by a
  convener, no PWG). It is kept in the URL (`f=step:submit|group:…`,
  `show=all`). Links in the list's earlier parameters (`group`, `prio`,
  `source`, `missing`, `unreviewed` and the like) are read as today's.
- **A row** gives the physics, request number, groups, contact (to signed-in
  readers), date and samples; the events asked for; the priority; and the
  track. The physics is that of the sample the request was made for, else what
  the form recorded, without the generator. Opened, it adds the rest:
  description, intended use, generator (as asked for, else the sample's, with
  the release link the sheet gave; none for single particles), input files, configuration, review, trials (PCS.md, Trials),
  requests for the same physics, revisions, and each sample's state and links
  (campaign plan, status grids, datasets). An open problem shows on the row
  also when the request is submitted.
- **A link to one request** (`#req-12`) shows it opened, whatever its step.

Working groups are named by their short form where they have one (EDT, JETS_HF,
EW_BSM; `working_groups.pwg_short`). The campaign sheet's group codes are read
as the groups they name (`PWG_SHEET_CODES`, `DSC_SHEET_CODES`). Two requests
ask for the same physics when they are for the same physics configuration, or,
where one of them has none yet, when their process, beams, species, Q², generator, sample and
background agree, or their particles, energies, angles and background, in any
order.

### Reading it from a program

`GET /pcs/api/requests/` gives the request list as JSON to a signed-in person or
an API token (`api_views.prod_requests`). It is read-only and made from the
page's own rows (`views._request_rows`), so the two say the same. Without a
sign-in or a token it is refused, since requests name people. Use the monitor's
own address: the public one asks for a browser sign-in first, for the API too.
The pages take no token on either.

It takes the page's filters (`f`) with the page's result, except that
`step:mine` is always the reader's own requests, even when there are none. The
search (`q`) looks in the values given here and in the names the page has for a
group and a source, not in its buttons and sentences; an event count is found
with or without commas, and a date as `2026-12-29` or `29 Dec 2026`. Without
either it gives every request.

```bash
curl -H "Authorization: Token $PCS_TOKEN" \
  "https://<monitor host>/swf-monitor/pcs/api/requests/?f=step:open&q=DEMP"
```

The answer holds `total` (requests on record), `count` (those that match),
`query` (the filters and search applied) and `requests`, newest first. A filter
with a name or value the page does not have stays in `query` and finds no
request; one without a colon is ignored and missing there. Of each request:

| Field | What it says |
|---|---|
| `id`, `url`, `created` | its number, its place on the page, when it was made |
| `source` | `form`, `sheet` (campaign sheet), `registered` (sample registration) or `ingest` (legacy submission) |
| `physics`, `generator` | null when not given; `generator` is empty for single particles |
| `generator_note`, `input_files`, `configuration`, `configuration_ref` | the generator as recorded when that is a link, the input path, the configuration repository and its tag or commit |
| `groups`, `contact`, `description`, `intended_use` | as on the page |
| `samples_asked`, `events_per_sample`, `events_total` | what is asked for |
| `priority` | null until one is set |
| `step`, `why`, `next` | where it stands, the reason, and who acts next (null once submitted) |
| `missing`, `unconfirmed` | the information it lacks; whether its submitter did not confirm it as requested or tested before |
| `problem`, `revised` | the flagged problem, which stays after a revision, and the last revision with the `count` of them |
| `review` | the last review; `before` marks one from before the request was asked for again |
| `asked_again` | when it was asked for again, else null |
| `samples`, `earlier_samples` | the samples it was submitted or drafted as, and those of before it was asked for again |
| `trials`, `same_physics_as` | its trials with their state, the numbers of requests for the same physics |

`why` is `issue`, `missing` or `returned` at step `request`, `check` (a revision
answers a flagged problem) or `priority` at step `priority`, and the step's own
name at `review`, `submit` and `submitted`.

A sample has its configuration (`pc`), `edition`, `state` and that state in
`words`. Its `campaigns` are those with a task of it, drafts included, and
`sent_in` those it was submitted in since this was last asked for, so none for
one of `earlier_samples`.

| `state` | The sample |
|---|---|
| `queued` | was submitted for this request, whether or not it has finished |
| `draft` | has a draft task |
| `earlier` | was last submitted before this was asked for |
| `none` | has no task yet |
| `before` | was submitted before the request was asked for again |

### Who may do what

| Action | Who | Record |
|---|---|---|
| Set the priority | PAC, operations | `priority` |
| Flag a problem, edit it, mark it as solved | PAC, operations | `data['issue']`, every change in `data['issue_history']`; `POST /pcs/api/requests/<pk>/issue/` |
| Review: approve, or return with a comment | Conveners, on a working group's request held to the form | `data['convener_reviews']`, newest last |
| Mark submitted, remove a link | Operations | `data['sample_links']` |
| Revise | PAC and operations; the submitter, a request made on the form | `data['revisions']` (Revising a request) |

Every action is on the row, shown to those who may take it, filled when it is
that reader's turn. The convener role is one status, the same for every
convener whatever their group (Torre Wenaus, 2026-12-07: "one 'ok to approve'
status not many."), and one approval is enough for a request naming several
groups (2026-12-03: "Yes one approver is enough"). A review records the
reviewer's login and name (`services.review_signer`). For a set that already
has a physics configuration, a convener says which to keep on the next
campaign's plan instead
([CONTINUOUS_PRODUCTION.md](CONTINUOUS_PRODUCTION.md), Convener
recommendations). The roles are granted by hand on the User admin page
(swf-monitor AUTHORITY.md, The roles). No notification is sent.

A working group's request held to the form whose submitter did not confirm that the
simulation was requested in the past or passed the test production says so in
its opened row (`services.request_requested_or_tested_warning`); a request made
before the form asked carries no note, and Revise records the confirmation.
The Google Form is no longer used; its responses page
(`/pcs/questionnaires/`) remains reachable by address.

## Dynamic Public Catalog

The present GitHub/Jekyll public catalog webpage provides a static snapshot of production requests, but does not offer dynamic modification: cloning of established requests into new campaigns, modification of requests and injection into campaigns, adjustment of priorities, withdrawal of requests, and other changes, all of them based on authenticated users with particular production system rights.

PCS already has dynamic listings and edit/copy/delete/update extensible functionality in its web interface, including the task interface. PCS dynamic changes should still preserve traceability/audit/review, perhaps by GitHub PRs at first and later by PCS-native audit logs and approval workflows. This dynamic interface will be developed as a candidate for adoption as the official public catalog interface, once PCS and automated production is proven and established on an ePIC owned server. 

## Roles and Approval

Once PCS is integrated with the ePIC phonebook and COmanage, role assertions gate the dynamic catalog. PWG members author Physics Configs within templated requirements enforced by PCS. Production managers approve those configurations before they propagate to automated production.

## Implementation Plan

1. Extend `Dataset` with stage and source metadata.
2. Add task-dataset relations for input, output, and intermediate dataset lists.
3. Migrate current `ProdTask.dataset` semantics to an output dataset relation.
4. Move current `ProdTask.csv_file` semantics to external input dataset source
   metadata, with backward compatibility during transition.
5. Add workflow-mode/template fields to `ProdConfig`.
6. Add the intake endpoints listed under "Intake Surface"
   (`datasets/intake/`, `prod-tasks/intake/`, `link-input/`, the
   lifecycle gates on `set-status/` and `record-submission/`).
   Expose each as a peer MCP tool calling the same service function,
   so DISpatcher and other MCP clients drive intake, status transitions,
   comment append, catalogue-row preview, and PCS-driven GitHub issue
   creation through the shared service layer rather than constructing
   REST queries.
7. Continue to develop the integrated automated production workflow from user input to
   running task, including a dynamic web interface providing documentation and
   flexible interaction with and control of the automated production system,
   as well as the mattermost/bot interface.
