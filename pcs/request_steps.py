"""Where a production request stands on its way to PanDA, for the request
list (PCS_DATASET_REQUEST_WORKFLOW.md, The request list).

A request goes through four steps: the request itself, a convener's review,
a priority, and the submission of its samples. The step is read from the
request and from the tasks of the samples it is linked to, never stored, so
it cannot disagree with them. ``standing``, ``track`` and ``sample_state``
are the rules, with no database; ``samples_of`` reads the record.
"""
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
#: draft task, run only before the request was made, or no task at all.
QUEUED, DRAFT, EARLIER, NO_TASK = 'queued', 'draft', 'earlier', 'none'
SAMPLE_WORDS = {QUEUED: 'submitted', DRAFT: 'has a draft task',
                EARLIER: 'last ran before this request', NO_TASK: 'has no task yet'}


def standing(*, missing=(), issue_at=None, returned_at=None, reviewed=False,
             asked=False, priority=None, revised_at=None, samples=1, queued=0):
    """``(step, why)`` of one request.

    ``issue_at`` is when its open problem was flagged and ``returned_at``
    when a convener returned it, None without one; ``asked`` says whether
    the conveners are asked for a review; ``queued`` counts the samples
    submitted. A revision made since hands a problem back to who flagged
    it and a returned request back to the conveners. A review is advice, so
    a priority moves a request on without one."""
    def answered(at):
        return revised_at is not None and revised_at > at

    if queued >= samples:
        return SUBMITTED, 'submitted'
    if issue_at is not None and not answered(issue_at):
        return REQUEST, 'issue'
    if missing:
        return REQUEST, 'missing'
    if returned_at is not None and not answered(returned_at):
        return REQUEST, 'returned'
    if issue_at is not None:
        return PRIORITY, 'check'
    if asked and priority is None and (returned_at is not None or not reviewed):
        return REVIEW, 'review'
    if priority is None:
        return PRIORITY, 'priority'
    return SUBMIT, 'submit'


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


def sample_state(tasks, since=None):
    """Where a linked sample stands, from its production tasks: each
    ``{'stage', 'started'}``, the stage of ``plan_stages.task_state``.
    ``since`` is when the request was made: a sample that ran only before
    it was not run for it. None counts every run. What waits in the ready
    buffer has not run yet, so it always counts."""
    sent = [t for t in tasks if t['stage'] in (BUFFER, PANDA)]
    if any(since is None or t['stage'] == BUFFER or t['started'] >= since for t in sent):
        return QUEUED
    if any(t['stage'] == DRAFT_TASK for t in tasks):
        return DRAFT
    return EARLIER if sent else NO_TASK


def samples_of(rows):
    """``{request pk: [sample]}``: the physics configurations each request
    is linked to, in order, as ``{'config', 'pc', 'state', 'campaigns',
    'linked'}``: the configuration and its label, ``sample_state``, the
    campaigns holding a production task of it, newest first, and whether
    operations made the link.

    The links are those operations recorded (``services.request_linked_editions``),
    else the configuration the request was made for or adopted
    (``physics_config_anchor``). A request made on the request form counts
    only what was sent after it was made, unless operations confirmed an
    earlier run; the campaign sheet's, the sample registrations' and the
    legacy requests record work that was under way, so every run counts."""
    from django.db.models import Min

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
        wanted[r.pk] = ([(edition.physics_config, link) for link, edition in linked[r.pk]
                         if edition.physics_config_id] if r.pk in linked else
                        [(config_of[anchor_of[r.pk]], None)]
                        if anchor_of[r.pk] in config_of else [])

    configs = {config.pk for pairs in wanted.values() for config, _link in pairs}
    found = list(ProdTask.objects.filter(dataset__physics_config__in=configs)
                 .exclude(dataset__metadata__has_key='trial').order_by('pk')
                 .values('pk', 'status', 'panda_task_id', 'overrides', 'created_at',
                         'campaign__name', 'dataset__campaign__name',
                         'dataset__physics_config'))
    attempts = PandaTasks.objects.filter(prod_task__in=[t['pk'] for t in found]).order_by()
    in_flight = set(_open_attempts(attempts).values_list('prod_task', flat=True))
    first_sent = dict(attempts.exclude(jedi_task_id__isnull=True, status_snapshot='submit_failed')
                      .values('prod_task').annotate(at=Min('created_at'))
                      .values_list('prod_task', 'at'))
    tasks = {}
    for t in found:
        past = t['status'] == 'past_output'
        tasks.setdefault(t['dataset__physics_config'], []).append({
            'stage': PANDA if past else task_state(
                t['status'], t['panda_task_id'], t['overrides'], in_flight=t['pk'] in in_flight),
            'started': first_sent.get(t['pk']) or t['created_at'], 'past': past,
            'campaign': t['campaign__name'] or t['dataset__campaign__name'] or ''})

    out = {}
    for r in rows:
        made = r.created_at if (r.data or {}).get('composer') else None
        out[r.pk] = []
        for config, link in wanted[r.pk]:
            since = None if (link or {}).get('earlier') else made
            # A record of past output is no task: it says the sample ran
            # once, not when, so it never stands for a form request's run.
            own = [t for t in tasks.get(config.pk, []) if since is None or not t['past']]
            campaigns = {t['campaign'] for t in tasks.get(config.pk, []) if t['campaign']}
            out[r.pk].append({
                'config': config, 'pc': config.label, 'linked': link is not None,
                'state': sample_state(own, since),
                'campaigns': sorted(campaigns, key=lambda n: _version_tuple(n) or (0,),
                                    reverse=True)})
    return out
