# Retries and Reruns

Failed production work is recovered at one of four levels. They are
routinely confused with each other because three of them are called
some form of "retry" and all four end with jobs running again. They
differ in what they reuse, what they cost, and what has to still exist
for them to work at all.

The rule that orders them: **recover at the lowest level that still
works.** Level 1 costs nothing and is automatic. Level 4 always works
and costs the most. Levels 2 and 3 are cheap but depend on PanDA-side
remains that expire.

## The four levels

| Level | Operation | What runs again | Identity |
|---|---|---|---|
| 1 | Job attempt (automatic) | one failed job, inside its task | same task, same output file |
| 2 | **Add Another Retry** | nothing yet: it raises the per-job attempt ceiling so level 1 can continue | same task, same output file |
| 3 | **Restart Finished Task And Retry Failures** | the task's failed work, inside the existing task | same task, same output files |
| 4 | **Rerun Entire Task** / **Rerun Residual** | all work, or the undelivered remainder, as a new PanDA task | new physical task name, new output file names (own datasets, or the original ones: [Where a rerun writes](#where-a-rerun-writes)) |

Levels 1 to 3 are native PanDA operations on an existing JEDI task.
Level 4 is a new PCS submission: PanDA and JEDI see an ordinary new
task and know nothing about the earlier attempt.

### Level 1 — the job attempt

JEDI regenerates a failed job until the task's attempt limit is
reached. Nothing is submitted or clicked; this is what "the task is
retrying" normally means. The submitter honors a `maxAttempt` carried
in the submission spec, but PCS puts none there, so the limit in force
today is JEDI's default.

Error-keyed rules can cut a job's attempts short of that limit; see
[Error-keyed retry rules](#error-keyed-retry-rules) below.

### Level 2 — Add Another Retry

`increase_attempt_nr(jediTaskID, 1)`. It raises the ceiling and
changes nothing else: use it when a task is still active and its
failures have exhausted the current limit. The compose page shows the
current job-level `nmax` when PanDA exposes it.

### Level 3 — Restart Finished Task And Retry Failures

`retry_task(jediTaskID, new_parameters={})`. The task re-executes its
failed work within itself. Use it when the task has reached a final
state and only the failed part should run again.

`new_parameters` is how a retry changes the task's resource
requirements (`ramCount`, walltime, ...): PanDA merges them into the
stored parameters and re-executes with them. A retry from the compose
page passes none.

### Level 4 — Rerun Entire Task and Rerun Residual

A new physical PanDA submission under the same logical campaign task,
named `<composed name>.tryN`. Use it when levels 2 and 3 cannot work:
the sandbox is purged, the task is beyond native retry, or the task is
`broken`. **Rerun Residual** is the same operation over only the
manifest rows whose output was never delivered, so delivered data is
not regenerated; see [Residual rerun](#residual-rerun) below.

Rerun Entire Task asks for confirmation when PanDA shows the dataset
already produced: an attempt that ended done or finished with at least
99% of its input files finished, and that PCS links to this task or
that carries its composed or stored name (or either with `.tryN`)
without PCS linking it to another task. Reading PanDA catches attempts
submitted outside PCS; the PCS link decides for attempts submitted
under another task's name, such as 40440, named `p2234.try2` and
linked to p2223, whose pythia8 sample it produced. The refusal names
each attempt, and the compose page repeats it in the confirmation.

## Names, namespaces, and the collision rule

A campaign task has two names. The **logical identity** is the PCS
composed name; the **physical attempt name** is the PanDA `taskName`
and BNL `outDS`. Attempt 1 uses the logical name; every later full
submission appends `.tryN`, allocated by PCS and recorded in
`PandaTasks.try_number`. `.tryN` is never part of the identity, and
delivery accounting unions across attempts at the physics
configuration, so a rerun needs no accounting change.

The allocator checks each candidate physical name against every PCS
`PandaTasks` row, regardless of its current owner, and PanDA's
`jedi_tasks.taskname`. It skips occupied names, including attempts that
have been rehomed to another PCS task or submitted outside PCS. A failed
PanDA lookup blocks allocation. Reservations for the same composed
identity are serialized in the PCS database. The local attempt history
alone is insufficient: rehomed attempts caused tasks 41039 and 41040 to
reuse older `.try2` names on 22 October 2026.

Before submission, the credentialed doer also refuses occupied JLab
output and BNL output/log namespaces. BNL checks include JEDI's suffixed
datasets and surviving log files. Catalog lookup errors block submission;
existing datasets are not repaired or reused by a new task, except by a
rerun into the original datasets ([Where a rerun writes](#where-a-rerun-writes)). Within-task
retries and resumes retain their existing datasets.

Science output is named by the payload from the work unit, not by
JEDI:

    RECO/<version>/<config>/<input dir below EVGEN>/<stem>.<chunk>.eicrecon.edm4eic.root

Three consequences, and they are the whole of the collision question:

- **A within-task retry (levels 1 to 3) writes the same file name.**
  That is correct and safe: the earlier attempt failed, so the name is
  free. The exception is a **ghost** — a file DID registered with no
  available replica anywhere, typically one COPYING replica from a
  failed upload. A ghost holds the name. From payload 0.25.53 the next
  attempt runs and registers under a derived name, `<name>.p<pandaid>`
  before the level suffix, which delivery counts as the same row
  (EPICPROD_PAYLOAD.md). A task submitted with an earlier payload keeps
  it: its later attempts on the name exit 79.
- **A `.tryN` rerun cannot collide.** Its try is in every output name,
  as a directory or in the file name
  ([Where a rerun writes](#where-a-rerun-writes)), so the ghosts of
  earlier tries hold other names and are irrelevant.
- **A resubmission made outside PCS collides.** It sets no prefix, so
  it writes the first-try paths again. This is the mechanism behind
  the ghost-and-duplicate-DID failures seen on legacy condor/PanDA
  resubmissions.

Ways out of a ghost: a `.tryN` rerun (new names, always available), or
deletion of the replica rows by the JLab catalog's administrators — a
catalog action, not the storage site's. Never rename by hand; the
mechanism exists.

### Where a rerun writes

`pcs.commands.rerun_layout` decides it for each `.tryN` submission, and
the spec carries the decision and its reason as `rerun`.

| Layout | Payload environment | Output of chunk 0002 in try 2 |
|---|---|---|
| Own datasets | `TAG_PREFIX=tryN`, below the task's own prefix where it has one | `RECO/<version>/<config>/[<prefix>/]try2/<input dir>/<stem>.0002.eicrecon.edm4eic.root` |
| Original datasets | `EPICPROD_SWITCH_OUTPUT_TRY=N` | `RECO/<version>/<config>/[<prefix>/]<input dir>/<stem>.0002.try2.eicrecon.edm4eic.root` |

A rerun of a production task goes into the original datasets, so a
sample is one dataset per level whichever tasks made it. An Event Service close carries
the try the same way, `<stem>.<pandaid>.<close>.tryN.eicrecon.edm4eic.root`.
Three keep datasets of their own:

- a trial, which writes under its own root;
- a residual of attempts that cut the same chunks differently, which only
  attempts from before this rule can be;
- a rerun whose jobs write to a storage (`OUT_RSE`) where an original FULL or
  RECO dataset has no lasting rule in force, because the configuration's
  storage changed since or the sample was moved. A rule added there would copy
  the whole dataset. The rerun replaces nothing: the earlier files stay, and
  the delivered record counts the latest try of each row, or one of the two
  samples where their files cannot be matched (`old_files` `sample` on its
  record, below). To write into the original datasets, set the
  configuration's storage to one that keeps them.

How the files of earlier tries leave is `rerun['old_files']`:

| `old_files` | When | How they leave |
|---|---|---|
| `row` | every earlier file is of a row the rerun runs, cut from its input as before | each job takes out its own row's |
| `sample` | the earlier files answer to no row of the rerun: Event Service on either side (its files are named by PanDA job), or an attempt whose rows cannot be established | all together, once the new files hold every event asked for |
| `none` | an Event Service task over events no attempt has read (`evgen_es.tails`, `evgen_es.recovery`) | nothing leaves: it only adds |

**Rerun Entire Task** keeps the chunks of the tries before it, in datasets of
its own as in the original ones. Where the
configuration cuts them otherwise now, the rows of the last attempt of the
whole task run again, followed by chunks of the present size when more events
are asked for since (`manifests.continued`). An attempt with no file in the
datasets binds nothing. Its files may still arrive, so where it cut the chunks
otherwise the rerun is a `sample` one.

An Event Service sample is whole when the files in the catalog hold every event
asked for, by the jobs' records of what each file contains: a close awaiting
registration does not count, nor an event twice. A close whose job ended
before it settled counts once its file is in the catalog with as many events
as the job's last record gives it. A file with fewer events than its record
adds no more than it holds. Only the
datasets the rerun was submitted to write count and lose files; a file in one
of another release, input or `tryN` directory stays, and the nightly step says
so.

After a `sample` rerun, what the readers of a task ask of it starts at that
try (`commands.sample_since`): the residual, the unread events of an Event
Service task and the check that the sample is whole. The delivered record
counts one sample of the task, the one whose files hold the most measured
events, the newer of equals (`delivery_daily.count_one_sample`): the earlier
one until the new one has caught up, and never both.

Every reader takes both layouts: `pcs.commands.reco_row_try` reads the
try from the file name, else from the path, and the delivery record, the
residual and `scripts/check_try_duplicates.py` key files through it. The
Event Service tools (`es-dedup.py`, `es-duplicate-check.py`,
`es-output-sources.py`) read and change only the files of the PanDA task
they are given.

The submission doer (swf-monitor `submit-evgen-task.py`) keeps a dataset
that exists only when the spec names it as the task's own: recorded by an
earlier attempt, one whose submission failed after creating it included, or
owned by the task (EPICPROD_DATA_LINEAGE.md, Output ownership). It creates
the ones that are absent. It refuses the submission, creating nothing, when
a dataset

- is closed or expiring;
- has no lasting rule in force at the storage the jobs write to: a
  generated EVGEN sample kept elsewhere, or a rule that changed after PCS
  decided the layout;
- declares another `software_release`, `geometry_config` or
  `is_background_mixed` than these jobs have. A different setup is a new
  edition of the sample.

While a dataset holds two delivered copies of a work unit, each under its
plain name, content acceptance refuses it (EPICPROD_VALIDATION.md, Content
validation): the production record keeps both tries of a chunk in one unit. A
diverted registration is a unit of its own there, so a copy of that kind
beside another is not noticed. It refuses, too, while the record does not know
a later try's files.

**The copies a job replaces** (`row`):

1. PCS lists them when it builds the spec (`pcs.replaced_copies`): for
   each manifest row, every FULL and RECO file of an earlier try that the
   rerun's own datasets hold for the row's stem and chunk, ghosts and
   diverted registrations (`.p<pandaid>`) included. The spec carries them
   as `replaces`, by row number. A listing that cannot be read refuses the
   rerun.
2. The confirmation of either rerun, and of **Submit** on a task that has
   run, states how many files of how many jobs that is, with the first names
   (`residual-preview`, `rerun-entire-preview`). The decision and the list
   are made again at submission.
3. The doer writes the list into the sandbox as `<csvBase>.replaces`, one
   line per row, and the attempt's metadata records the counts under
   `replaces` and the layout under `rerun`.
4. The dispatcher hands each job its own row's names, and the payload takes
   them out once its new file is registered and checked
   (EPICPROD_PAYLOAD.md, item 34). The job's payload report carries what
   was taken out, and what was left with the reason.

**The files that leave afterwards** (`pcs.earlier_tries`). The nightly step
`earlier_tries` (swf-monitor `take-out-earlier-tries.py`, before the
delivered record is built) goes over the tasks with a rerun into the original
datasets:

- a sample made again takes the place of the earlier one, level by level,
  when every file counted is available and has its event count, and every row
  has a file with all its events or is an [accepted loss](#residual-rerun) of
  the attempt that made the sample. An Event Service sample is
  whole by the jobs' records of what the files contain, as above, over the
  events it covers (`rerun['covers']`); PanDA's credit is not asked;
- a row's earlier copies that its job left in place leave when the newer file
  is available and holds no fewer events.

What stays is logged with the reason. By hand,
`take-out-earlier-tries.py --task NAME` says what would leave, and
`--execute` does it.

A replaced copy with data keeps a rule of its own for the hours in the
SysConfig setting `rerun_replaced_keep_hours` (48), where it lies, and
storage deletes it after that. At 0 there is no such rule and the file is
deleted at once. Until the rule expires a replacement can be undone:
attach the old file to its dataset again and detach the new one, which needs
a rule of its own first if it is to be kept. A value that is not a number of hours
refuses the rerun.

**What to know after a rerun:**

- from the first new file of a `sample` rerun until the earlier sample leaves,
  the dataset holds events of both. The try in the file name tells them apart.
  The delivered count is of one of them;
- a row's new file counts from the first delivery build after its events are
  measured. The copy it replaced has left the dataset by then, so the
  delivered count can dip for a night;
- the notice of outputs missing after a task ends
  (`scripts/prod-notify.py`) counts all the files of a dataset, so it does
  not see that a rerun into the original datasets fell short.

## What each level needs to still exist

Levels 2 and 3 regenerate jobs against the task's existing datasets and
sandbox, so both must survive. A level 3 retry of an Event Service task needs
its event records too:

**The event records.** A retry of an Event Service task skips the events
PanDA's own rows show as done and reads every other event of each unfinished
input. It knows nothing of the task's other attempts, and the rows of an
aborted task are deleted three days after it ends
(`swf_epicprod/event_cleanup.py`). The doer therefore **refuses** the retry
(swf-monitor `monitor_app/panda/es_retry.py`) when

- a later attempt was given any of the same events, by a recovery, a tail or a
  rerun of the whole task: they would be made twice;
- the attempt is aborted and its rows are gone or due to go: what it had made
  would be made again;
- either cannot be read.

What is still unread is made by `scripts/evgen-es-recovery.py` for a sample
with EVGEN input, else by a rerun.

**The sandbox tarball.** The PanDA server purges cache files untouched
for seven days, and a retry whose tarball is gone fails every job in
pre-process (executor error 5303). The doer therefore checks the task's
stored parameters for its tarball and HEADs the cache URL before any
retry-class operation, and **refuses** with a resubmit recommendation
when it is a confirmed 404 (`refused: sandbox_purged`). A check that
cannot reach a verdict lets the operation through rather than blocking
a legitimate retry. `--force-retry` bypasses the guard.

**The log datasets.** PanDA closes a task's BNL log datasets at
finalization, and the generic-VO JEDI plugins, unlike the ATLAS ones,
never reopen them; every log registration in a post-final retry would
fail with DDM error 200 ("is closed"). Every retry-class operation
therefore reopens the task's closed BNL datasets first, located by
their `task_id` metadata (never by name pattern, which collides across
sibling tasks), and gives each a fresh 30-day lifetime so the retried
task's logs do not expire on the original clock. The reopen report is
merged into the operation record; a reopen failure is reported, not
raised, and the retry proceeds.

### Keeping tasks retryable

The nightly `panda_sandbox_keepalive` step of the `catalog_sync` chain
(EPICPROD_OPS.md) touches the sandbox tarball of every task worth
keeping retryable, which resets the modification time the purge reads.
Candidates are EIC tasks — the epic VO, or working group `EIC` under
any VO (legacy production uses `vo='wlcg'`, `workinggroup='EIC'`) — in a
non-final state, plus tasks
`finished`, `failed` or `exhausted` within SysConfig
`panda_sandbox_keepalive_final_days` (default 90). So native retry is
dependable for 90 days after a task goes final, not seven.

Detail worth knowing:

- `aborted` and `broken` tasks are deliberately not kept alive.
- The former `vo = 'epic'` filter omitted EIC production tasks submitted
  as `vo='wlcg'`, allowing their sandboxes to age out under the seven-day
  cache policy. Task 40857 was paused after executor 5303 sandbox-download
  failures on 25 October 2026.
- One sandbox can serve several tasks; each tarball is touched once.
- A tarball already purged is recorded per task in the run inventory:
  that task is not natively retryable. This is established state, not
  a failure of the pass. API and authentication failures are errors.
- The same pass refreshes the BNL log datasets' lifetimes when they
  would expire inside the retention window.
- The same pass records the manifest of every candidate attempt still
  lacking one, read once from its sandbox and kept compactly on the
  `PandaTasks` row, so the attempt's work units outlive the cache (see
  Residual rerun). A hundred per night at most, spreading the one-time
  catch-up over a few nights.

## The task-state gates

PanDA accepts an operation only from certain task states. The
production surfaces check before sending, so an operator meets the
gate as a disabled control rather than as a rejection:

| Operation | One task | In bulk |
|---|---|---|
| Pause | any state except `finished`, `failed`, `done`, `aborted`, `broken`, `paused` | `running` |
| Resume | `paused`, `throttled`, `staging` | `paused` |
| Retry failures | `finished`, `failed`, `exhausted`, `aborted` | same |
| Finish | `running`, `paused`, `throttled`, `staging`, `exhausted`, `ready`, `pending`, `scouting`, `assigning`, `defined`, `registered` | same |

Pause and resume are gated more narrowly in bulk than singly; retry and
finish take the same states either way.

**`aborted` is the trap.** PanDA's command gate refuses a plain retry
of an aborted task. The operation therefore takes the reactivation
path automatically: a retry carrying `new_parameters` becomes an
`incexec`, which the gate accepts. The parameters restate the task's
own stored `taskPriority` verbatim, so nothing about the task changes.
PanDA answers that path with return code 3 and an explicit acceptance
message, which counts as accepted. When the stored parameters cannot
be read, a plain retry is sent instead and its refusal is recorded,
rather than risking a priority change.

**Kill is deliberately not offered.** It strands a task in `aborted`.
**Finish** is the stop verb: the task ends `finished`, completed output
is kept, and plain retry remains available.

## Error-keyed retry rules

Under the per-attempt count, the PanDA server's retry module applies
error-keyed rules: a `RETRYERRORS` row matches a failed job's error
source, code and diagnostic pattern and invokes a `RETRYACTIONS`
implementation (`no_retry`, `limit_retry`, and others). This is how a
known-hopeless error stops consuming attempts.

A job that failed on memory is retried with more of it. The
`increase_memory` rules (cgroup out-of-memory kills, and the SIGTERM
by which an OSG glidein evicts a job over its memory request) move the
job's inputs to the next step of 1000, 2000, 3000, 4000, 6000 and
8000 MB, and once more than 30% of a task's inputs are above its
`ramCount` the task's own `ramCount` is raised, so its remaining jobs
start at the larger size. A queue's `maxrss` does not hold a raised
job back from a task already placed on that queue: JEDI's brokerage
compares memory with `maxrss` only for a task with no site, and the
dispatcher gives a job to any pilot that reports at least the job's
memory, which the pilot reads from its node. The raised job runs in
whatever slot its pilot holds. On `BNL_OSG_PanDA_1`, whose pilots ask
the pool for 4,096 MB, task 42182's jobs raised to 6,000 MB ran on
27 November 2026: 294 finished and 589 were evicted on memory again,
each eviction spending one of the input's attempts. Where the slot
holds the raised size, a running task needs no operator action, no
kill and no configuration edit; where it does not, the pilots' memory
request is raised with the queue's `maxrss` (on OSG a fixed 4,096 MB
in the submit description, OSG_SUBMISSION.md), or the work is moved
to a queue with more memory.

Two facts govern their use:

- A rule enforces only when **both** switches are set,
  `retryerrors.active` and `retryactions.active`. With either off the
  module logs what it would have done and does nothing.
- JEDI caches the rule set, so a change takes about an hour to take
  effect.

The rule-level switch is managed by
`swf-monitor/scripts/panda-retry-rules.py` (list by default, dry-run
without `--apply`). The action-level switch disables an action for
every rule that uses it and is deliberately not managed there. The
System page's PanDA Configuration section shows both tables live, and
the epic rule set with its rationale is in PANDA_ANCILLARY_AUDIT.md.

## Residual rerun

A full `.tryN` regenerates the whole workload, delivered rows included.
The residual rerun submits only the manifest rows whose output was
never delivered. It is an ordinary client-API `.tryN` submission whose
workload is the remainder; the residual computation is entirely
PCS-side. Design and derivation:
[JEDI_INTEGRATION.md § Residual rerun](JEDI_INTEGRATION.md).

**A prefixed task's files map onto its rows.** A background-mixed task
writes under its prefix, `RECO/<version>/<config>/<prefix>/[tryN/]<input dir>`;
the row key leaves the task's prefix out and then the try segment
(`pcs.commands.output_prefix`, `reco_row_key`), so its residual is
established like any other task's.

**Delivered means registered and arrived.** A file counts only with an
AVAILABLE replica on at least one RSE, so a catalog entry whose data
never landed — a ghost — falls into the residual and is rerun.

**The residual is over the rows the attempt actually ran.** Each row
names its input file, its per-job event count and its chunk index, and
the payload skips chunk × count events into the file, so the rerun job
regenerates the missing chunk only with the same row. The rows come,
in the order of the evidence, from the record on the attempt's
`PandaTasks` row (written at submission for PCS attempts, harvested
nightly from the cache for the rest), from the attempt's sandbox in the
PanDA cache, or by reconstruction from the definition's per-file event
totals and the attempt's row count, verified against the delivered
outputs. When an exact manifest and the reconstruction are both in
hand they are compared and a disagreement is stated on the preview.
Nothing is asked of the configuration's per-job event count. The
attempt completed is the one with the most rows, the latest of equals;
when a task's attempts were cut differently, the preview names the one
it counts against ("M of the N jobs of attempt 2").

Chunk indices are padded to at least four digits and may exceed 9999;
the manifest, delivered-row key and file-event reader accept the same
indices, including diverted copies. A nonblank malformed manifest line
invalidates the whole exact record. Submission still records its PanDA
association, with the rejected-row counts instead of a partial manifest.

Older records ending a file at chunk 9999 need verification against the
submitted row count. `nEvents` supplies that count only for the no-input
serial dispatcher with one pseudo-event per job; it is not a general
physics-event-to-row conversion. A mismatch, or an unavailable comparable
count, blocks residual preview and exclusion acceptance until the record
is explicitly repaired. A preview does not replace a suspect record.
Repair uses the exact submitted sandbox CSV, retaining the previous record
and checking row count, event sum and the canonical `rows_sha256` digest;
an exactly 10,000-chunk input alone is not evidence of truncation.

`scripts/repair_attempt_manifest.py --jedi-taskid <PanDA task id>` runs
that verification read-only, under the normal production-host Django
environment (run from `<swf-monitor>/src` using its venv). It prints the
CSV's row count, physics-event sum and canonical digest, with the
comparable submitted count when available. Missing or non-row task
parameters do not prevent verification from an unambiguous exact CSV.
To apply, supply `--apply --rows <reviewed rows> --events <reviewed sum>
--sha256 <reviewed digest> --reason <reason>`. Apply rechecks these
values, locks the attempt and refuses if its manifest changed during
verification. It preserves unrelated metadata and retains the prior
manifest under `manifest_superseded`, with the operating account, time
and reason. The repair and its `attempt_manifest_repair` action-stream
record commit together; a failed audit write rolls back the repair.
The repaired record retains the sandbox verification bound to its row
count and digest, so a verified boundary record remains usable when the
submitted row count is unavailable.

The `PandaTasks` association records what the attempt covers:
`residual_of`, the row coverage ("M of N rows"), the registered and
unarrived file counts per checked DID, and how the manifest was
established, so every surface can state it.

**It refuses rather than guesses.** The refusals, each with its reason:

- no recorded RECO outputs to diff against (run the Rucio update
  first, or rerun the entire task);
- an input resolving differently than at first submission;
- zero residual, every row registered and arrived;
- no recorded PanDA submission on the task itself;
- an attempt whose manifest none of the three sources can establish:
  no record, sandbox gone from the cache, and a reconstruction that
  the delivered outputs contradict or that the definition cannot
  supply. The attempt's job logs remain as evidence in that case.

**Explicit exclusions apply to one rerun.** The preview identifies
undelivered rows whose latest job failed in simulation with payload exit 1.
These are suspected bad inputs, not individual FATAL diagnoses. The person
can tick **Exclude suspected bad-input rows for this rerun** before
confirming, or supply file/chunk records through `exclude_rows` on the
REST action or `pcs-submit.py residual --exclude-rows CSV`.

The preview signs its exact candidate set, source attempt and ordered
manifest identity. Submission accepts that set rather than querying a
new one after confirmation. A changed manifest or expired preview is
refused. The queued operation holds an independent exclusion snapshot,
which is copied to the submitted attempt; it includes the actor, source,
sequence numbers and manifest identity. Coverage reports `rows_excluded`.
No task-wide exclusion persists into a later rerun. An exclusion that
leaves no residual is refused, and cancelling confirmation does nothing.
Reconstructed manifests cannot establish sequence-to-row identity, so
row exclusions require an exact manifest.

**Accepted loss.** A retry keeps its job's input and seed, so a job whose
events crash the simulation crashes at every try, in a rerun as well. When the
decision is to accept that loss (SEGFAULT_DIAGNOSIS.md, Production
disposition), a production operator records it:

```
pcs-submit.py accept-loss <task> --rows CSV --reason TEXT
```

The CSV has the columns `file` and `chunk`. The record goes on the attempt that
ran every job, `PandaTasks.metadata['accepted_loss']` (`pcs/accepted_loss.py`),
bound to its exact manifest: the rows, their events, the reason, who and when.
A row that has delivered is refused. The dataset check
(EPICPROD_VALIDATION.md) then does not count these rows as missing and still
owes every other row, and a sample made again is whole without them, so the
sample it replaces can leave (Where a rerun writes). The task's page shows the
loss under the attempt. Nothing
else changes: a later Rerun Residual takes the rows, so a corrected simulation
can deliver them, and `--withdraw` makes them owed again. The REST action is
`accept-loss`; each change is an `accepted_loss` action.

**Rerun Residual** is preview-then-confirm: the preview
(`residual-preview`) performs the JLab listing on demand and returns
the coverage or the refusal, never in a page render.

For generation-only tasks the residual is target minus delivered
events, with delivered taken from registered outputs and the
event-measurement store and stated as floors. The `.tryN` advances the
output template `offset` past the prior try's serial range, so `${SN}`,
file names and sequence-derived seeds never collide. The operation
refuses when delivered events cannot be established.

### Legacy tasks

A task linked to PCS only by name match is not a PCS submission and
cannot be rerun until it is made one. It lacks a PanDA association
recorded on the task itself and a bound production configuration in
place of the import placeholder. The compose page carries this as one
control, **Move this task to PCS**, which records the task's latest
PanDA try as the submission and binds the edition's Standard Production
configuration. It states what it will do or why it is blocked, and
submits nothing. A matched EVGEN input in JLab Rucio is not a condition
of the move: the residual runs the attempt's own rows, which the payload
reads from the JLab door by path, and the operations that build new work
from the input, Rerun Entire Task and a trial, state that requirement
themselves. Most of the July campaign's inputs were never registered in
Rucio, and until 2026-09-09 the move was blocked on that for 136 of its
177 legacy tasks.

## Surfaces

**Compose page** (one campaign task): Add Another Retry, Restart
Finished Task And Retry Failures, Rerun Entire Task, Rerun Residual.
The operations table with the "when used" reading is in
[EPICPROD_OPS.md](EPICPROD_OPS.md).

**PanDA task list** (many tasks at once): pause, resume, retry
failures, and finish as paced bulk requests, up to 5000 tasks. Commands
are sent with pacing and then verified on one shared clock; a bulk
retry verifies its tasks left the terminal states, while a single-task
retry from the compose page is fire-and-report.

**REST**, on the PCS task: `panda-add-retry`, `panda-retry-failures`,
`residual-preview`, `rerun-residual`, `rerun-entire-preview`,
`rerun-entire-task`,
`adopt-readiness`.

**Under all of them** the web tier holds no credential. It queues a
request to the production operations agent, which runs
`scripts/panda-task-operation.py` under the production token and
returns the result over SSE (EPICPROD_OPS_AGENT.md).

## Choosing

- The task is active and out of attempts → **Add Another Retry**.
- The task is final and only the failures should run again →
  **Restart Finished Task And Retry Failures**. Refused for an Event Service
  attempt whose left-over events a later attempt was given, or whose event
  records are gone → `scripts/evgen-es-recovery.py`, or a rerun.
- The retry was refused for a purged sandbox, or the task is `broken`
  → **Rerun Residual** if outputs are recorded, otherwise **Rerun
  Entire Task**.
- The task is `aborted` → **Restart Finished Task And Retry Failures**
  still applies; it takes the reactivation path by itself.
- Jobs are failing on one known error and eating attempts → a retry
  rule, not an operation.
- Jobs are failing on memory → nothing, while the pilots' slots hold
  the raised size: the `increase_memory` rules retry them at the next
  memory step and raise the task when most of it needs more. Where the
  slots are smaller, the raised jobs are evicted again: raise the
  pilots' memory request with the queue's `maxrss`, or move the work.
- A ghost is holding an output name in a task submitted with a payload
  before 0.25.53 (exit 79) → **Rerun Residual**; it covers the row and
  writes under new names. Later payloads need no action.
