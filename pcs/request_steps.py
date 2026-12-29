"""Where a production request stands on its way to PanDA, for the request
list (PCS_DATASET_REQUEST_WORKFLOW.md, The request list).

A request goes through four steps: the request itself, a convener's review,
a priority, and the submission of its samples. The step is read from the
request and from the tasks of the samples it is linked to, never stored, so
it cannot disagree with them. ``standing``, ``track`` and ``sample_state``
are the rules, with no database; ``samples_of`` reads the record.

A submitted request revised for a new production goes through the steps
again (``asked_again``): the reviews and the samples of before stay on record and
count for nothing in the new round, and its priority is set anew.
"""
from copy import copy

from django.utils.dateparse import parse_datetime
from django.utils.timezone import is_naive, make_aware

from .plan_stages import BUFFER, DRAFT as DRAFT_TASK, PANDA, task_state

REQUEST, REVIEW, PRIORITY, SUBMIT, SUBMITTED = (
    'request', 'review', 'priority', 'submit', 'submitted')
#: The track every row shows.
TRACK = ((REQUEST, 'Request'), (REVIEW, 'Review'), (PRIORITY, 'Priority'),
         (SUBMIT, 'Submit'))
#: The steps as the boxes above the list name them: who has to act.
WAITING_FOR = ((REQUEST, 'Requester to fix'), (REVIEW, 'Convener to review'),
               (PRIORITY, 'PAC to prioritize'), (SUBMIT, 'Ops to submit'),
               (SUBMITTED, 'Submitted'))

#: Where a linked sample stands: queued or in PanDA for this request, a
#: draft task, run only before it was asked for, no task at all, or
#: submitted for the request as it was before it was asked for again.
QUEUED, DRAFT, EARLIER, NO_TASK, BEFORE = 'queued', 'draft', 'earlier', 'none', 'before'
SAMPLE_WORDS = {QUEUED: 'submitted', DRAFT: 'has a draft task',
                EARLIER: 'was last submitted before this was asked for', NO_TASK: 'has no task yet',
                BEFORE: 'was submitted before the revision'}


def moment(value):
    """An ISO time of the record as a datetime, None for anything else."""
    try:
        at = parse_datetime(value) if isinstance(value, str) else None
    except ValueError:
        return None
    return make_aware(at) if at is not None and is_naive(at) else at


def revisions(req):
    """The revisions of a request, oldest first."""
    found = (req.data or {}).get('revisions')
    return [v for v in found if isinstance(v, dict)] if isinstance(found, list) else []


def earlier_values(req, key):
    """What a field of a request held before each revision that changed it,
    oldest first."""
    before = [v.get('before') for v in revisions(req)]
    return [held[key] for held in before if isinstance(held, dict) and key in held]


def rounds(req):
    """When a submitted request was revised for a new production, each time,
    oldest first: the revisions marked ``again``
    (``services.prodrequest_revise``)."""
    return [at for at in (moment(v.get('at')) for v in revisions(req) if v.get('again')) if at]


def asked_again(req):
    """When a request was last asked for again, or None."""
    return (rounds(req) or [None])[-1]


def since_again(req, entries):
    """Those of ``entries``, dicts with a time ``at``, made since the
    request was asked for again; all of them when it was not."""
    again = asked_again(req)
    return [e for e in entries if again is None or (moment(e.get('at')) or again) > again]


def follows_form(req):
    """Whether a request is held to what the request form asks and goes to
    the conveners: one made on the form, and any other, the campaign sheet's
    too, from when it is asked for again. Until then the others stand as they
    were recorded."""
    return bool((req.data or {}).get('composer')) or asked_again(req) is not None


def askers(req):
    """The accounts a request waits on when something is missing: its
    submitter and, for one not made on the request form, who asked for it
    again."""
    out = {req.created_by}
    if not (req.data or {}).get('composer'):
        out |= {v.get('by') for v in revisions(req) if v.get('again')}
    return out - {None, ''}


def as_submitted(req, at=None):
    """A copy of a request as it was before it was asked for again: its
    fields and priority of then, the later revisions undone. ``at`` is a time
    in the round meant, the last one ended when not given. None when it was
    not asked for again since. The copy is for reading (``is_earlier``)."""
    from .services import REQUEST_FORM_COLUMNS

    found = revisions(req)
    ended = [i for i, v in enumerate(found) if v.get('again') and moment(v.get('at'))
             and (at is None or moment(v['at']) >= at)]
    if not ended:
        return None
    end = ended[-1 if at is None else 0]
    then = copy(req)
    then.data = dict(req.data)
    for revision in reversed(found[end:]):
        before = revision.get('before')
        for key, value in (before.items() if isinstance(before, dict) else ()):
            if key in REQUEST_FORM_COLUMNS:
                setattr(then, key, value)
            else:
                then.data[key] = value
    then.priority = found[end].get('priority')
    then.asked_until = moment(found[end]['at'])
    return then


def may_take_back(req):
    """Whether asking again can still be taken back as a mistake: operations
    linked no sample since."""
    from .services import request_sample_links
    return bool(asked_again(req)) and not since_again(req, request_sample_links(req))


def is_earlier(req):
    """Whether this is a request as it was submitted (``as_submitted``)
    rather than as it asks now."""
    return hasattr(req, 'asked_until')


def asks_the_same(req, then):
    """Whether a request still asks for the physics it did ``then``, from the
    same generator version, so the sample it was submitted as may serve it
    again. It does while it names the same sample, by any of its editions:
    the form clears that when the physics is changed, and keeps it when a
    generator or version that was not on record is filled in."""
    from .models import Dataset
    from .services import in_form_terms, request_generator_version
    from .views import _request_form_key

    names = {then.data.get('physics_config_anchor') or '',
             (req.data or {}).get('physics_config_anchor') or ''}
    if '' not in names:
        config_of = {} if len(names) == 1 else dict(Dataset.objects.filter(
            composed_name__in=names, physics_config__isnull=False)
            .values_list('composed_name', 'physics_config'))
        if len(names) == 1 or len(config_of) == 2 and len(set(config_of.values())) == 1:
            return True
    return (in_form_terms(then) and _request_form_key(req) == _request_form_key(then)
            and request_generator_version(then) in ('', request_generator_version(req)))


def standing(*, missing=(), issue_at=None, returned_at=None, reviewed=False,
             asked=False, priority=None, revised_at=None, done=False):
    """``(step, why)`` of one request.

    ``issue_at`` is when its open problem was flagged and ``returned_at``
    when a convener returned it, None without one; ``asked`` says whether
    the conveners are asked for a review; ``done`` whether its samples are
    submitted (``submitted``). A revision made since hands a problem back to
    who flagged it and a returned request back to the conveners. A review is
    advice: a priority moves a request on without one, and in spite of a
    return."""
    def answered(at):
        return revised_at is not None and revised_at > at

    if done:
        return SUBMITTED, 'submitted'
    if issue_at is not None and not answered(issue_at):
        return REQUEST, 'issue'
    if missing:
        return REQUEST, 'missing'
    if returned_at is not None and priority is None and not answered(returned_at):
        return REQUEST, 'returned'
    if issue_at is not None:
        return PRIORITY, 'check'
    if asked and priority is None and (returned_at is not None or not reviewed):
        return REVIEW, 'review'
    if priority is None:
        return PRIORITY, 'priority'
    return SUBMIT, 'submit'


def next_act(step, why):
    """Who acts next on a request at ``(step, why)`` (``standing``) and on
    what, None for one that is submitted."""
    if step == SUBMITTED:
        return None
    return 'PAC to check the revision' if why == 'check' else dict(WAITING_FOR)[step]


def track(step, *, asked=False, reviewed=False, approved=False, priority=None):
    """The four steps as a row draws them: ``[{'label', 'state'}]``, the
    state ``done``, ``now`` (whose turn it is), ``back`` (with the
    requester) or '' for a step still to come or passed over."""
    order = [key for key, _label in TRACK] + [SUBMITTED]
    at = order.index(step)
    done = {REQUEST: at > 0, REVIEW: approved, PRIORITY: priority is not None,
            SUBMIT: step == SUBMITTED}
    out = []
    for i, (key, label) in enumerate(TRACK):
        state = 'done' if done[key] else ''
        if i == at:
            state = 'back' if key == REQUEST else 'now'
        if key == REVIEW and not reviewed and (not asked or at > i):
            label = 'No review'
        elif key == SUBMIT and done[key]:
            label = 'Submitted'
        out.append({'label': label, 'state': state})
    return out


def counted(task, since=None):
    """Whether a task was sent for a request made at ``since``; None counts
    every run. What waits in the ready buffer has not run yet, so it always
    counts, and a run with no date (``started`` None) only without a
    ``since``."""
    return task['stage'] == BUFFER or (task['stage'] == PANDA and (
        since is None or (task['started'] is not None and task['started'] >= since)))


def sample_state(tasks, since=None):
    """Where a linked sample stands, from its production tasks: each
    ``{'stage', 'started'}``, the stage of ``plan_stages.task_state`` and
    when it was last sent. ``since`` is when the request was made: a sample
    that ran only before it was not run for it."""
    sent = [t for t in tasks if t['stage'] in (BUFFER, PANDA)]
    if any(counted(t, since) for t in sent):
        return QUEUED
    if any(t['stage'] == DRAFT_TASK for t in tasks):
        return DRAFT
    return EARLIER if sent else NO_TASK


def samples_of(rows):
    """``{request pk: [sample]}``: the physics configurations each request
    is linked to, in order, as ``{'config', 'pc', 'edition', 'state', 'ran',
    'at', 'campaigns', 'sent_in', 'linked', 'link', 'ago'}``: the configuration
    and its label, the edition the link names, ``sample_state``, whether it
    ever ran, when it was sent for this request, the campaigns holding a
    production task of it and those it was sent in for this request, newest
    first, whether operations made the link, the link itself, and how many
    times the request was asked for again since.

    The links are those operations recorded (``services.request_linked_editions``),
    else the configuration the request was made for or adopted
    (``physics_config_anchor``). A request made on the request form counts
    only what was sent after it was made, unless operations confirmed an
    earlier run; the campaign sheet's, the sample registrations' and the
    legacy requests record work that was under way, so every run counts. For
    a request asked for again it is what was sent since, and a link from
    before is in the state BEFORE whatever its tasks do; what waited in the
    ready buffer when it was asked for again was sent for the earlier round.

    A task is dated by its newest attempt. A residual rerun does not date
    it, since it completes an older run, and a rerun that failed to submit
    does not undo the runs before it."""
    from django.db.models import Max

    from .models import Dataset, PandaTasks, ProdTask
    from .plan_stages import _open_attempts
    from .services import request_linked_editions
    from .views import _version_tuple

    linked = request_linked_editions(rows)
    anchor_of = {r.pk: (r.data or {}).get('physics_config_anchor') or ''
                 for r in rows if r.pk not in linked}
    config_of = {}
    for edition in (Dataset.objects
                    .filter(composed_name__in=set(anchor_of.values()) - {''},
                            physics_config__isnull=False)
                    .select_related('physics_config__physics_tag',
                                    'physics_config__background_tag')
                    .order_by('composed_name', 'pk')):
        config_of.setdefault(edition.composed_name, edition.physics_config)
    wanted = {}
    for r in rows:
        wanted[r.pk] = ([(edition.physics_config, edition.composed_name, link)
                         for link, edition in linked[r.pk]] if r.pk in linked else
                        [(config_of[anchor_of[r.pk]], anchor_of[r.pk], None)]
                        if anchor_of[r.pk] in config_of else [])

    configs = {config.pk for found in wanted.values() for config, _name, _link in found}
    found = list(ProdTask.objects.filter(dataset__physics_config__in=configs)
                 .exclude(dataset__metadata__has_key='trial').order_by('pk')
                 .values('pk', 'status', 'panda_task_id', 'overrides', 'created_at',
                         'campaign__name', 'dataset__campaign__name',
                         'dataset__physics_config'))
    attempts = PandaTasks.objects.filter(prod_task__in=[t['pk'] for t in found]).order_by()
    in_flight = set(_open_attempts(attempts).values_list('prod_task', flat=True))
    in_panda = set(attempts.filter(jedi_task_id__isnull=False).values_list('prod_task', flat=True))
    last_sent = dict(attempts.exclude(jedi_task_id__isnull=True, status_snapshot='submit_failed')
                     .exclude(metadata__has_key='residual_of')
                     .values('prod_task').annotate(at=Max('created_at'))
                     .values_list('prod_task', 'at'))
    tasks = {}
    for t in found:
        mark = (t['overrides'] or {}).get('queued')
        mark = mark if isinstance(mark, dict) else {}
        if t['status'] == 'past_output':
            # The record of an output made before PCS had its task: the
            # sample ran, and nothing says when.
            stage, started = PANDA, None
        elif mark.get('kind') == 'rerun_entire':
            stage, started = BUFFER, t['created_at']
        else:
            stage = task_state(t['status'], t['panda_task_id'], t['overrides'],
                               in_flight=t['pk'] in in_flight or t['pk'] in in_panda)
            started = last_sent.get(t['pk']) or t['created_at']
        if stage == BUFFER:
            started = moment(mark.get('at')) or started
        tasks.setdefault(t['dataset__physics_config'], []).append({
            'stage': stage, 'started': started,
            'campaign': t['campaign__name'] or t['dataset__campaign__name'] or ''})

    def newest_first(tasks):
        return sorted({t['campaign'] for t in tasks if t['campaign']},
                      key=lambda name: _version_tuple(name) or (0,), reverse=True)

    out = {}
    for r in rows:
        ended = rounds(r)
        again = ended[-1] if ended else None
        made = again or (r.created_at if (r.data or {}).get('composer') else None)
        out[r.pk] = []
        for config, name, link in wanted[r.pk]:
            since = None if (link or {}).get('earlier') else made
            linked_at = moment((link or {}).get('at'))
            ago = sum(linked_at is None or linked_at <= at for at in ended) if link is not None else 0
            own = [dict(t, stage=PANDA) if again and t['stage'] == BUFFER and t['started'] < again else t
                   for t in tasks.get(config.pk, [])]
            sent = [t for t in own if counted(t, since)]
            dates = [t['started'] for t in sent if t['started']]
            out[r.pk].append({
                'config': config, 'pc': config.label, 'edition': name,
                'linked': link is not None, 'link': link, 'ago': ago,
                'state': BEFORE if ago else sample_state(own, since),
                'ran': any(t['stage'] == PANDA for t in own),
                'at': max(dates + ([linked_at] if linked_at else []), default=None),
                'campaigns': newest_first(own), 'sent_in': newest_first(sent)})
    return out


def submitted(req, samples):
    """Whether as many of a request's ``samples`` (``samples_of``) are
    submitted as it takes: those it asks for, or those operations linked,
    where a revision to fewer left more."""
    from .services import request_samples
    now = [s for s in samples if s['state'] != BEFORE]
    return (sum(s['state'] == QUEUED for s in now)
            >= max(request_samples(req), sum(s['linked'] for s in now)))
