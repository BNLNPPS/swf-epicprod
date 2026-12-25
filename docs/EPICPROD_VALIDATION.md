# ePIC Production Validation

ePIC production validation connects three systems. epicprod runs automated ePIC
production through PanDA, producing simulation and reconstruction data. Hydra,
the ePIC validation application, is the evaluator: it runs validation benchmarks
over the produced data. epicprod uses Hydra's validation to mark produced data
as validated. Data that fails validation means the delivered event count
decreases, and automated production continues to restore the count. Validation
outcomes can also serve LLM assessments; argus-ai will be one mechanism for a
natural-language judgment.

This document describes the epicprod → validation → epicprod loop and the two
interfaces that join the systems: the availability signal from epicprod to
Hydra, and the validation results return from Hydra to epicprod and other
consumers.

This plan was discussed in the
[July 28 2026 prod/validation meeting](https://docs.google.com/document/d/1JA8GIQae30Ru62kgDN2pzqK90XBbQKz4LffXYbWNgIY/edit?tab=t.0).
Progress will be followed up biweekly.

The LLM assessment application is described in
[argus-ai.md](https://github.com/BNLNPPS/corun-ai/blob/master/docs/argus-ai.md).
The loop draws on the produced-data availability signal in
[EPICPROD_DATA_LINEAGE.md](EPICPROD_DATA_LINEAGE.md), the configuration record in
[PCS.md](PCS.md), and the current effort to answer the data sample completion
question in the production system: events delivered, and event count target, for
each produced sample.

## Components

- **epicprod** — automated ePIC production through PanDA; the source of produced
  data and of the availability signal.
- **PCS** — Physics Configuration System; the configuration and campaign record.
- **Hydra** — the ePIC validation application; the evaluator. Runs the validation
  benchmarks over completed samples and records the results.
- **argus-ai** — the assessment application; assesses a target and returns a
  natural-language result. See
  [argus-ai.md](https://github.com/BNLNPPS/corun-ai/blob/master/docs/argus-ai.md).

## The loop

```
PanDA processing brings a sample to its event count target
  → the sample's Rucio content is reconciled against the production
    record and accepted (Content validation, below)
  → epicprod calls the Hydra REST endpoint: sample complete
    → Hydra runs the validation benchmarks and evaluates the sample
      → epicprod reads the validation result
          validated → the sample is marked validated
          failed    → the data is invalidated, the delivered event count
                      drops, and production resumes (after human gate) to restore it
```

LLM assessment sits alongside the loop, applied to a validation outcome when a
natural-language reading of it is wanted (see Assessment below).

## Availability signal (epicprod → Hydra)

Production runs task by task; PanDA monitors task processing and determines
completion. The unit of validation is the sample — a task/dataset with an event
count target.

Sample completion is event-based: a sample is complete when its delivered event
count reaches its event count target. The catalog today records file-level
completeness only; the event basis — delivered event counts from production and
per-sample event count targets — is in development on both sides.

### Content validation

The signal is only as sound as the dataset it names, so the first validation is
of the content itself, before any benchmark runs. The production record states
which file is the delivered output of each work unit and how many events it
carries; the Rucio dataset states what it holds. Reconciling the two names
everything that would make the signal false: files present with no work unit
behind them, work units with no delivered file, two files for one unit, and
event counts inferred from file sizes rather than recorded at registration
([RUCIO_RESILIENCE.md](RUCIO_RESILIENCE.md), Measure 3).

A production operator accepts the proposed corrections for a sample as one
action: files that do not belong are detached from the dataset, the delivered
output of each work unit is affirmed, and the sample's delivered event count
becomes the sum of recorded counts. A detached file is kept under a rule of its
own for the hours of `rerun_replaced_keep_hours` (48), in which a mistaken
acceptance can be put right; then storage deletes it. Tries share a dataset, so
acceptance is refused while it holds files of a try the production record does
not know: the outputs of that attempt are taken in first.

Reaching the event count target makes a sample a candidate. Acceptance of its
content makes it complete, and the availability signal follows acceptance. The
delivered event count the signal carries is therefore the sum of recorded
per-file counts. In the return direction the same record makes invalidation
exact: a failed sample loses the event counts of the work units invalidated,
and production knows which units to run again.

In place since 2026-09-07. The reconciliation is `pcs/content_validation.py`,
run by the production operations agent (`content_validate`, doer
`content-validate.py`), one finding per dataset of the task, since a task's
outputs span try namespaces; the finding is stored where the compose page
reads it. The task pane's Content section shows each finding with its
exceptions named by file, and carries two operator actions on the agent
pattern: Check content, which reconciles now, and Accept content, which
performs the acceptance above for one dataset (`content_accept`, doer
`content-accept.py`): a live reconciliation first, the detach through the
production account, the dataset listing verified, then the acceptance
recorded on the sample's dataset rows under `metadata.content[dataset]` with
who, when, the detached names and the count. Three cases are refused for a
person rather than decided: a file with no recorded event count, a work
unit with more than one file in delivered status, and a file of a later try
that the production record does not know yet. The completion endpoints
below report the accepted count once any dataset of the sample is accepted,
and say which in `events_delivered_source` (`accepted`, else `configured`
for files times the configured events per job).

### Dataset check

Every production task that ends has its output datasets compared with the jobs
it was submitted to run, unattended. Each attempt records its job manifest and
the output datasets created for it at submission, and one job delivers one file,
so the two fix what the datasets must hold. The check (`pcs/dataset_check.py`)
reads the JLab catalog and names, per task:

| Finding | Meaning | Repair |
|---|---|---|
| missing | A job with no file on any storage, in any try. Counted from two hours after the task's end, when stashed outputs have been registered. | Rerun Residual on the task's page, or an accepted loss (EPICPROD_RETRIES.md) |
| doubled | Two files of one job in one dataset. | The extra file is taken out of the dataset; after a rerun into the original datasets the nightly step does it (EPICPROD_RETRIES.md, Where a rerun writes) |
| listed without a file | A dataset entry with no available replica on any storage. | The entry is taken out of the dataset |
| of no job | A file that no row of the manifest accounts for. | A person's reading |

A file under a derived name counts as its job's file, and a later try's copy is
not a second one (CAMPAIGN_DELIVERY.md). Where a task keeps the simulation
output, each level owes every job. Trials are left out.

An Event Service task owes events, not a file a job: its jobs register closes,
files that hold the units finished by then. The check
(`pcs/dataset_check_es.py`) takes the events each attempt was given from PanDA's
input records, the events each close holds from the jobs' filed records, and the
closes that exist from the catalog. For these tasks missing and doubled are
counts of events, named by input file; the other two findings are files.

- An event missing from one attempt is owed by the later attempt that was given
  it, so an event that neither delivered is missing once.
- A clean copy (`scripts/es-dedup.py`) does not repeat its original's events.
- The closes of a job without a filed record count by the catalog's event count.
- A close still registering when its job ended, or given up by it, counts once
  its file is in the catalog with as many events as the job's record gives it.
- The ordinary attempts of a task that also ran as Event Service are not read,
  nor the attempts whose sample a later one made again.
- Where attempts share a dataset, each answers for the files its own jobs wrote.
- An event that files of two attempts hold in one dataset is doubled too.
- Missing events are made by a further run of the task. Doubled events are
  located with `scripts/es-duplicate-check.py` and taken out with
  `scripts/es-dedup.py`, which work on one PanDA task; those of two attempts
  are taken out by hand.

The operations agent runs the check hourly (`dataset_check`, doer swf-monitor
`scripts/dataset-check.py`). A task is read at each run for a day after its end,
then for as long as its last finding is not sound, so a repair clears it. The
findings are the cached product `dataset_check`. The alarm `dataset_content`
fires for each task that is not sound, and when the check has not run for three
hours. The check writes nothing to Rucio.

A dataset's files are protected by the dataset's own replication rules. A file
that holds data is given a rule of its own before it is taken out of its
dataset; without one its replicas are open to deletion.

Content validation, above, compares the dataset with the production record,
which is written on demand only (RUCIO_RESILIENCE.md, Measure 3); the dataset
check needs no such record.

When a sample is complete, epicprod signals its availability for validation by
calling a REST endpoint provided by Hydra. Separately, epicprod serves the
campaign catalog: a complete machine-readable description of a campaign — for
each sample, its configuration tags, physics and generator context, originating
request, status, and the produced Rucio data references
([EPICPROD_DATA_LINEAGE.md](EPICPROD_DATA_LINEAGE.md)) with completeness. The
catalog is described in [PCS.md](PCS.md).

## Benchmarks

The Validation Working Group selects the benchmarks that run as the automated
post-campaign validation step, triggered on sample completion. Statistics
requirements differ per benchmark — physics analyses validate at different
levels of statistics — and those requirements, provided by the physics groups,
inform each sample's event count target.

## Hydra

Hydra takes the availability signal and the produced-data references, runs the
selected benchmarks, and records the validation result. Hydra has no LLM
interface; it provides a mechanism for chat interaction with its database.

## Validation results (Hydra → epicprod)

epicprod obtains validation results per sample and campaign from a validation
interface — web page or REST JSON — to complete the automated "is validated"
step of the production workflow and mark the produced data validated. The same
interface serves other consumers of validation outcomes, LLM assessment among
them.

A sample that fails validation is invalidated: the failed data no longer counts
toward the sample, its delivered event count drops below the target, and the
campaign continues or resumes production to restore the event count target,
once an ops person has approved the continuation. 

## REST interface

The two loop interfaces are REST endpoints hosted by Hydra under a common
`/api/v1` base, authenticated by bearer token; the Hydra side remains
proposed. epicprod provides three counterparts, live since 2026-08-11
under `/pcs/api/v1/`: a completion read so validation can also pull, the
campaign catalog document, and a result notification endpoint Hydra
transmits finished results to.

`{sample}` takes the PCS composed name, the logical identity of the produced
dataset — for example `group.EIC.26.07.1.epic_craterlake.p2339.e1.s1.r1` —
used throughout production ([PCS.md](PCS.md)). Physical retry names derived
from it roll up to it, so validation can treat the composed name as an opaque
unique key. `{campaign}` takes the two-part campaign family, for example
`26.07`; the three-part `26.07.1` inside the composed name is the detector
version, an edition within the campaign, and a campaign covers the samples of
all its editions. The epicprod endpoints also accept a detector version as
the `{campaign}` value and truncate it to its family, so passing `26.07.1`
works.

### Availability signal endpoint

    POST /api/v1/samples/{sample}/complete

```json
{
  "sample": "group.EIC.26.07.1.epic_craterlake.p2339.e1.s1.r1",
  "campaign": "26.07",
  "revision": 1,
  "events_delivered": 5000000,
  "event_target": 5000000,
  "rucio": ["group.EIC:group.EIC.26.07.1.epic_craterlake.p2339.e1.s1.r1.b1"],
  "catalog_url": "https://.../pcs/catalog/?campaign=26.07"
}
```

- `revision` increments each time the sample re-completes after a failed
  validation invalidated data and production restored the event count, so a
  sample can be validated more than once, each result tied to the delivery it
  judged. The request is idempotent per (sample, revision).
- `rucio` lists the produced data the benchmarks run over, as Rucio dataset
  references ([EPICPROD_DATA_LINEAGE.md](EPICPROD_DATA_LINEAGE.md));
  `catalog_url` points to the complete campaign description, so the signal
  itself stays small.
- Response: `202` with a `validation_id`.

The request does not select benchmarks: the benchmark set for a sample is
Validation Working Group configuration within Hydra, and the statistics
requirements that inform event count targets reach PCS upstream of this
interface.

### Validation results endpoints

    GET /api/v1/samples/{sample}/validation        latest result; ?revision=N for history
    GET /api/v1/campaigns/{campaign}/validation    per-sample summary for a campaign

```json
{
  "sample": "group.EIC.26.07.1.epic_craterlake.p2339.e1.s1.r1",
  "revision": 1,
  "status": "validated",
  "benchmarks": [
    {"name": "dis-nc-kinematics", "status": "passed", "events_used": 1000000,
     "report_url": "https://hydra.../reports/..."}
  ],
  "invalidated": [],
  "completed_at": "2026-08-11T14:00:00Z",
  "details_url": "https://hydra.../samples/group.EIC.26.07.1.epic_craterlake.p2339.e1.s1.r1"
}
```

- `status` is one of `pending`, `running`, `validated`, `failed`; the
  automated "is validated" step of the production workflow reads this field.
- On `failed`, `invalidated` lists the Rucio references that no longer count
  toward the sample; an empty list means the entire sample is invalidated.
  epicprod reduces the delivered event count accordingly, and production
  resumes after the operator gate.
- `details_url` is the corresponding Hydra web page, the web view of the same
  result.

### Result notification

    POST /api/v1/validation-results        (epicprod-hosted)

epicprod provides this endpoint; Hydra transmits the validation result JSON
above to it when a validation completes, so the production workflow acts on
the outcome without polling. The Hydra GET endpoints remain the authoritative
record of validation results.

### Completion pull (epicprod-hosted)

epicprod serves the same completion state for validation to read, so Hydra
can pull on its own schedule in addition to, or instead of, acting on the
push signal:

    GET /api/v1/samples/{sample}/completion        completion state for a sample
    GET /api/v1/campaigns/{campaign}/completion    per-sample completion for a campaign
    GET /api/v1/campaigns/{campaign}/catalog/      the campaign catalog document

The per-sample body is the availability-signal JSON extended with three
served fields: `complete` (`yes` | `no` | `unknown` — unknown whenever
delivered events or the event target is not yet known for the sample),
`completion_basis` (`events` when the tri-state was computed, empty
otherwise), and `event_target_source` (the target's provenance tier,
`included` | `requested`). The campaign form lists that body per sample.
These are open read-only endpoints.

The catalog endpoint serves the complete machine-readable campaign
description — per sample: the composed name and its tag definitions with
parameters, physics configuration, requestors, originating request, task
status, propagation disposition, expected events, produced outputs with
completeness, and resolved inputs. `catalog_url` in every completion body
points to it.

## Assessment

Validation outcomes can serve LLM assessments; argus-ai will be one mechanism
for a natural-language judgment. An assessment of a validation — a
natural-language judgment with history and benchmark comparison — can be
requested when the validation result needs interpretation. A user request via
DISpatcher passes to argus-ai through corun-ai's MCP service and returns the
assessment. Whether assessments also run automatically on new validations is a
per-source, per-target setting, so the assessment rate stays under operator
control. The assessment itself — its inputs, execution, and history and
benchmark comparison — is described in
[argus-ai.md](https://github.com/BNLNPPS/corun-ai/blob/master/docs/argus-ai.md).

One assessment can cover a single sample or a group of them — a request or a
benchmark — independent of the per-sample availability signal.

## Delivery

When an assessment completes, argus-ai delivers the result to the destinations
registered for that request: Mattermost via DISpatcher, and any registered REST
endpoints. The requestor is recorded.

## Validation track

Validation and its assessment are part of the production workflow, visible
across the loop and recorded against the sample.

## Next steps

- Hydra: establish ePIC as a full member experiment; identify a deployment host.
- Validation: trigger an example benchmark workflow from the production
  availability signal.
- Production: define per-sample event count targets and the PanDA-driven
  completion signaling to validation.

## Related

- [PCS.md](PCS.md) — the configuration and campaign record.
- [EPICPROD_DATA_LINEAGE.md](EPICPROD_DATA_LINEAGE.md) — produced-dataset Rucio references; the availability signal draws on these.
- [argus-ai.md](https://github.com/BNLNPPS/corun-ai/blob/master/docs/argus-ai.md) — the assessment application.
