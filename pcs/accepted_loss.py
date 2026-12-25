"""Accepted losses: jobs of a task that are given up, on the record
(docs/EPICPROD_RETRIES.md, Accepted loss).

A retry keeps its job's input and seed, so a job whose events crash the
simulation crashes at every try. An operator's decision to accept that loss is
kept on the attempt that submitted the jobs, in
``PandaTasks.metadata['accepted_loss']``: one record per decision, with the
rows, their events, the reason, who and when, bound to the attempt's exact
manifest as a rerun's exclusion is. The dataset check does not count these rows
as missing, and a sample made again is whole without them
(``earlier_tries.missing_of_sample``). Nothing else reads the record: a Rerun
Residual takes the rows, and a row that delivers is held like any other.
"""
from django.utils import timezone

from . import manifests, residual_exclusions

KEY = 'accepted_loss'


def accepted_rows(attempt, lines):
    """The sequence numbers of the attempt's rows given up."""
    out = set()
    for record in (attempt.metadata or {}).get(KEY) or []:
        out |= residual_exclusions.excluded_rows(attempt, lines, record)
    return out


def _described(lines, seqs):
    rows = [{'file': lines[s - 1][0], 'chunk': int(lines[s - 1][3]), 'events': int(lines[s - 1][2])}
            for s in sorted(seqs)]
    return {'seq_numbers': sorted(seqs), 'rows': rows, 'events': sum(r['events'] for r in rows)}


def _chosen(task, listed, reason):
    """The task's full attempt, its manifest and the listed rows of it."""
    from .dataset_check import owed
    from .services import ServiceError
    if not str(reason or '').strip():
        raise ServiceError('An accepted loss needs its reason.', status=400)
    try:
        attempt, names, lines, keys = owed(task)
    except (ValueError, manifests.ManifestUnavailable) as exc:
        raise ServiceError(str(exc), status=409) from exc
    bound = {'of': attempt.jedi_task_id, 'manifest_rows': len(lines),
             'manifest_sha256': residual_exclusions.manifest_identity(lines)}
    residual_exclusions.validate_snapshot(task, bound)
    seqs = residual_exclusions.listed_rows(lines, listed)
    if not seqs:
        raise ServiceError('No rows were listed.', status=400)
    return attempt, names, lines, keys, bound, seqs


def _store(task, attempt, change, what, seqs, lines, reason, by):
    """Write ``change(records)`` on the locked attempt with its action, or neither."""
    from django.db import transaction
    from monitor_app.epicprod_logging import log_epicprod_action
    from .models import PandaTasks
    said = _described(lines, seqs)
    with transaction.atomic():
        locked = PandaTasks.objects.select_for_update().get(pk=attempt.pk)
        meta = dict(locked.metadata or {})
        meta[KEY] = change(locked, meta.get(KEY) or [])
        if not meta[KEY]:
            del meta[KEY]
        locked.metadata = meta
        locked.save(update_fields=['metadata', 'updated_at'])
        if log_epicprod_action(
                'web', 'accepted_loss', subject_type='campaign_task', subject_key=task.composed_name,
                username=by or '', sublevel='normal', live_default=True, reason=reason,
                message=(f"{task.composed_name}: loss of {len(seqs)} job{'s' if len(seqs) != 1 else ''}, "
                         f"{said['events']:,} events, {what}: {reason}"),
                change=what, jedi_task_id=attempt.jedi_task_id, rows=said['rows'], events=said['events']) is None:
            raise RuntimeError('the action could not be recorded; nothing was changed')
    return meta.get(KEY) or []


def accept(task, listed, reason, by=''):
    """Give up the listed rows, each of which must be undelivered now."""
    from .commands import output_prefix
    from .dataset_check import compare, read_dataset, row_label
    from .services import ServiceError
    attempt, names, lines, keys, bound, seqs = _chosen(task, listed, reason)
    chosen = {keys[s - 1] for s in seqs}
    missing = compare(keys, {n: read_dataset(n) for n in names}, output_prefix(task),
                      set(keys) - chosen)['missing']
    absent = {m.split(' ', 1)[1] for m in missing}
    delivered = sorted(row_label(k) for k in chosen if row_label(k) not in absent)
    if delivered:
        raise ServiceError(f'Delivered, so not a loss: {", ".join(delivered[:5])}', status=409)

    def add(locked, records):
        if accepted_rows(locked, lines) & seqs:
            raise ServiceError('A listed row is already an accepted loss.', status=409)
        return [*records, {**bound, **_described(lines, seqs), 'reason': str(reason).strip(),
                           'by': by or '', 'at': timezone.now().isoformat()}]

    return _store(task, attempt, add, 'accepted', seqs, lines, str(reason).strip(), by)


def withdraw(task, listed, reason, by=''):
    """Owe the listed rows again."""
    from .services import ServiceError
    attempt, _names, lines, _keys, _bound, seqs = _chosen(task, listed, reason)

    def remove(locked, records):
        if seqs - accepted_rows(locked, lines):
            raise ServiceError('A listed row is not an accepted loss.', status=409)
        kept = [(r, set(r['seq_numbers']) - seqs) for r in records]
        return [{**r, **_described(lines, left)} for r, left in kept if left]

    return _store(task, attempt, remove, 'withdrawn', seqs, lines, str(reason).strip(), by)
