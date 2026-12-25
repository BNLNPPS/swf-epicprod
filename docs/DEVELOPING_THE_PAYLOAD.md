# Developing the payload

The epicprod payload (`swf_epicprod/payload`, [EPICPROD_PAYLOAD.md](EPICPROD_PAYLOAD.md))
is the code every production job runs. It reaches production on merge:
`main` deploys itself ([AUTODEPLOY.md](AUTODEPLOY.md)), and each
submission copies the payload from the deployed release into the task's
sandbox. A change merged to `main` therefore runs in every production
job submitted after the deploy.

## Switches

New behaviour enters the payload behind a switch: an environment
variable named `EPICPROD_SWITCH_<NAME>`, read where the behaviour
lives, the behaviour off when the variable is unset. A merged change
whose switch is unset leaves production as it was. When the change is
proven, a follow-up pull request turns it on by default or removes the
switch.

## Testing a change with a payload canary

The opt-in Event Service fast close additionally checks the merge in the
campaign's image before site commissioning: split a registered file into
disjoint inputs, merge with and without an input metadata category, and
read the result with normal PODIO. Verify exact event identities, generated
truth, every collection's size, and the rewritten merged-input metadata.

A payload canary (site-canary
[IMPLEMENTATION.md](https://github.com/BNLNPPS/site-canary/blob/main/docs/IMPLEMENTATION.md),
Payload canaries) runs the payload on one manifest row of a chosen PCS
task, as a one-job canary task on a chosen queue, and returns a
checklist verdict read from the payload's own report: input,
simulation, reconstruction, validation, registration, the payload exit
code, events produced against those requested, and the output
available in the catalog. Its outputs go to `epic:/TEST/canary/<stamp>`
with a seven-day lifetime; no production path or record is touched.

The Run control on the canary page (`/prod/canary/`) takes, beside the
task and the queue:

- **Payload source**: the deployed payload by default, or the payload
  of a pull request (`pr:<N>`), a branch (`<branch>`), or a fork's
  branch (`<owner>:<branch>`). The submission exports
  `swf_epicprod/payload` at that commit into the sandbox. A pull
  request from a fork needs no write access to the repository.
- **Switches**: `EPICPROD_SWITCH_<NAME>=<value>` settings for the job,
  one per line. Values carry no spaces or shell characters.
- **Credential**: `panda` (default), as production runs: the sandbox
  carries no credential, and the job writes and registers with the
  tokens it gets from the PanDA server (item 22 of
  EPICPROD_PAYLOAD.md). Or `token`, which also ships the token file
  configured for canaries as `BEARER_TOKEN_FILE`; it is refused, with
  that reason, while no token file is configured.
- **Threads** and **container image**, as for any payload canary.

The run records the payload source, the commit it ran and who sent
it, because the code runs with the production credential. Sending a
canary needs a sign-in at epic-devcloud.org through GitHub as a member
of the eic organisation.

### A canary of a rerun

A rerun into the original datasets replaces files of earlier tries
(EPICPROD_RETRIES.md, Where a rerun writes), which one canary alone cannot
show: its dataset is new. Two or more canaries of the same task do:

| Canary | Switches | What it does |
|---|---|---|
| first | none | writes the first try into `epic:/TEST/canary/<stamp>` |
| second | `EPICPROD_SWITCH_CANARY_REPLACES=<stamp of the first>`<br>`EPICPROD_SWITCH_OUTPUT_TRY=2`<br>`EPICPROD_SWITCH_REPLACED_KEEP_S=3600` | writes try 2 into the first canary's dataset, takes the first try out and keeps it for an hour |
| third | the same with `OUTPUT_TRY=3` and `REPLACED_KEEP_S=0` | takes try 2 out and keeps nothing |

The second and third run the production path: the try in the name, the
registration, and `replace_earlier.py` with the job's own credential. Only
the list differs. It is the job's own name in each try before, in place of
the one PCS makes. The canary dataset of their own stamp stays empty and
expires.

`scripts/check_canary_replacement.py <stamp of the first> <try expected>` reads the
outcome from the catalog, with no write: what the dataset holds, and for
each replaced file whether the dataset ever held it, its rule and its copies.
Run again after the hour, it shows whether storage deleted the first try. The job's payload report
carries the same under `registration.replaced`.

An Event Service canary shows the try in the names of its closes with
`EPICPROD_SWITCH_OUTPUT_TRY=2` alone. It replaces nothing: an Event Service
sample leaves its dataset centrally, not by its jobs.

## The sequence

1. Put the change behind its switch, off by default.
2. Open the pull request and run payload canaries from it, with the
   switch set, on the task and queue the change concerns, until the
   verdict is clean at the head commit.
3. Merge. Production is unchanged.
4. Turn the switch on in a follow-up pull request, proven the same way.

A payload pull request is to carry a passing canary at its head commit,
reported to the pull request as a check, before it merges; that check
is not built yet.
