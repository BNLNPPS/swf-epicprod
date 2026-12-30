"""Bounded rebinding of named editions after a derivation correction
(pythia6-lhapdf 1.1.0 x bins, 2026-10-27).

A corrected derivation changes the configuration key an edition derives,
but an issued PhysicsConfig cannot be re-keyed in place (the database
identity guard). The repair resaves exactly the editions bound to the
named configurations, so Dataset.save -> ensure_physics_config binds each
to the configuration its corrected identity names, and then supersedes
each old configuration with the one its editions all moved to. Names,
source DIDs, targets and request/task links stay on the edition rows,
which are not otherwise changed. A moving configuration's requestors are
carried to its target through the requestor setter, recorded in the
target's requestor history; the old configuration keeps its own. Any
other configuration metadata refuses the plan.

``plan_rebind`` reads only; ``classify``, ``plan_problems`` and
``carried_requestors`` are pure;
``apply_rebind`` plans again and writes, in one transaction, only a plan
in which every configuration moves whole.

The database runs READ COMMITTED, so the transaction alone does not hold
what the plan checked. ``apply_rebind`` first locks the named
configurations and their editions (``lock_scope``), in primary-key
order, and only then plans. The configuration lock blocks a concurrent
edition from binding to an old configuration (an insert or rebind takes
FOR KEY SHARE on the referenced row) and blocks concurrent requestor,
metadata or lifecycle changes until commit. Existing targets are locked
and checked again after planning, and no edition may remain on an old
configuration when it is superseded.

A sample that no longer separates anything is cleared first, and not by
a save (``plan_clear_sample``, ``apply_clear_sample``). A save would bind
each edition to the configuration of its new identity there and then,
leaving the old configuration with no editions, which the rebind refuses
and so could never supersede. The clear is a direct update of the sample
and of the composed name that carries it; the configuration binding is
left for the rebind, which then finds every edition where it was and
names unchanged.

An output recorded twice, on the edition its task was submitted for and on
a past-output edition whose evgen tag says the generator was not recorded,
is one edition of one configuration: the past-campaign import made the
second (docs/EPICPROD_DATA_LINEAGE.md). ``plan_fold_unrecorded`` finds such
pairs and ``apply_fold_unrecorded`` folds the second into the first: its
outputs and its delivery go to the edition with the task, and its rows are
deleted.

A task name that was misread when the task was taken in leaves the same pair
on two configurations: the edition with the task on the physics and evgen tags
the misreading made, and the past-output edition on the right ones.
``plan_fold_misread`` and ``apply_fold_misread`` fold named pairs: the edition
with the task takes the other's delivery and tags, and so its name and
configuration, and the configuration it leaves is superseded by it. The pair
is proved by the names, read again: what the task name derives has to be what
the tags that stay record.

A sample converted by the afterburner may stand on two configurations, one
whose evgen tag states no preset and one that names it. ``plan_supersede`` and
``apply_supersede`` supersede the first, when it produced nothing, by the
second, and end its editions with the second as their replacement. They also
supersede a configuration with no edition whose generator is the placeholder
of the import's anchor tag, by one of the same sample with another generator.
``correct_preset`` puts the preset a sample was converted with on its draft
evgen tag, and refuses when an edition would leave its configuration.
"""

#: Per old configuration, what a resave would do to its editions.
MOVES = 'moves'          # every edition to one other key: supersede
UNCHANGED = 'unchanged'  # every edition keeps the key: nothing to do
SPLIT = 'split'          # editions to different keys, or some stay: refuse
EMPTY = 'empty'          # no editions bound: refuse


def classify(old_key, new_keys):
    """The outcome for one configuration from its key and the keys its
    editions would derive."""
    keys = set(new_keys)
    if not keys:
        return EMPTY
    if keys == {old_key}:
        return UNCHANGED
    if len(keys) == 1:
        return MOVES
    return SPLIT


def plan_problems(plan, expect_editions=None):
    """Why the plan may not be applied, as text lines; empty when it may.
    ``plan`` is plan_rebind's result."""
    problems = []
    named = {entry['pc'] for entry in plan}
    for entry in plan:
        label = entry['pc']
        if entry['target'] and entry['target']['label'] in named:
            problems.append(f"{label}: target {entry['target']['label']} is "
                            'itself being superseded')
        if entry['outcome'] != MOVES:
            problems.append(f"{label}: {entry['outcome']}, not one whole move")
        if entry['lifecycle'] != 'active':
            problems.append(f"{label}: lifecycle {entry['lifecycle']}, not active")
        other = sorted(set(entry['metadata']) - {'requestors'})
        if other:
            problems.append(f"{label}: carries metadata {', '.join(other)}; "
                            'move it through the services setters first')
        target = entry['target']
        if target and target['lifecycle'] not in ('', 'active'):
            problems.append(f"{label}: target {target['label']} is "
                            f"{target['lifecycle']}, not active")
    total = sum(len(entry['editions']) for entry in plan)
    if expect_editions is not None and total != expect_editions:
        problems.append(f'{total} editions bound, {expect_editions} expected')
    return problems


def carried_requestors(plan, current):
    """The requestors each target takes from the configurations moving to
    it: its own (``current``, by target key) followed by theirs, each label
    once. Returns {target key: labels} for the targets whose list changes."""
    carried = {}
    for entry in plan:
        if not entry['target'] or not entry['requestors']:
            continue
        key = entry['target']['key']
        labels = carried.setdefault(key, list(current.get(key) or []))
        for label in entry['requestors']:
            if label not in labels:
                labels.append(label)
    return {key: labels for key, labels in carried.items()
            if labels != list(current.get(key) or [])}


def plan_rebind(pc_labels):
    """What resaving the editions of the named configurations would bind,
    without writing. One entry per label, in the order given."""
    from .models import Dataset, PhysicsConfig, ProdTask
    from .physics_config import _source_path, config_name, physics_config_key

    plan = []
    for label in pc_labels:
        pc = PhysicsConfig.objects.select_related('physics_tag').get(label=label)
        editions = []
        rows = (Dataset.objects.filter(physics_config=pc)
                .select_related('physics_tag', 'evgen_tag', 'background_tag', 'campaign')
                .order_by('pk'))
        for ds in rows:
            key = config_name(physics_config_key(ds))
            existing = PhysicsConfig.objects.filter(config_key=key).first()
            editions.append({
                'pk': ds.pk,
                'composed_name': ds.composed_name,
                'stage': (ds.metadata or {}).get('stage', ''),
                'campaign': ds.campaign.name if ds.campaign_id else '',
                'source': _source_path(ds),
                'tasks': list(ProdTask.objects.filter(dataset=ds)
                              .order_by('pk').values_list('name', flat=True)),
                'new_key': key,
                'new_pc': existing.label if existing else '',
                'new_pc_lifecycle': existing.lifecycle if existing else '',
            })
        new_keys = [e['new_key'] for e in editions]
        outcome = classify(pc.config_key, new_keys)
        target = None
        if outcome == MOVES:
            first = editions[0]
            target = {'key': first['new_key'], 'label': first['new_pc'],
                      'lifecycle': first['new_pc_lifecycle']}
        plan.append({
            'pc': pc.label, 'key': pc.config_key, 'lifecycle': pc.lifecycle,
            'requestors': pc.requestors or [], 'metadata': pc.metadata or {},
            'x_range': (pc.physics_tag.parameters or {}).get('x_range', ''),
            'physics_tag': pc.physics_tag.tag_label,
            'outcome': outcome, 'target': target, 'editions': editions,
        })
    return plan


def lock_scope(pc_labels):
    """Lock the named configurations, then every edition bound to them,
    each in primary-key order, for the rest of the enclosing transaction.
    Returns the locked configurations by label; refuses an unknown label."""
    from django.core.exceptions import ValidationError
    from .models import Dataset, PhysicsConfig

    configs = list(PhysicsConfig.objects.select_for_update()
                   .filter(label__in=pc_labels).order_by('pk'))
    missing = sorted(set(pc_labels) - {pc.label for pc in configs})
    if missing:
        raise ValidationError(f"unknown configuration(s): {', '.join(missing)}")
    list(Dataset.objects.select_for_update().filter(physics_config__in=configs)
         .order_by('pk').values_list('pk', flat=True))
    return {pc.label: pc for pc in configs}


def lock_targets(plan):
    """Lock the existing target configurations in primary-key order and
    return why any may not receive editions, as text lines."""
    from .models import PhysicsConfig

    keys = {entry['target']['key'] for entry in plan if entry['target']}
    problems = []
    for pc in (PhysicsConfig.objects.select_for_update()
               .filter(config_key__in=keys).order_by('pk')):
        if pc.lifecycle != 'active':
            problems.append(f'target {pc.label} is {pc.lifecycle}, not active')
    return problems


def apply_rebind(pc_labels, *, actor, reason, expect_editions):
    """Lock the scope, plan again under the locks, then resave every
    planned edition, supersede each old configuration with its target and
    carry its requestors there, all in one transaction. Refuses (nothing written) when plan_problems
    or lock_targets report a problem, an edition does not bind as planned,
    or an edition is left on an old configuration. Returns
    (plan, {old label: new label})."""
    from django.core.exceptions import ValidationError
    from .models import Dataset, PhysicsConfig
    from .permanence import identity_change, set_lifecycle

    if not actor or not reason:
        raise ValidationError('An acting person and a reason are required.')
    moved = {}
    with identity_change(actor, reason):
        locked = lock_scope(pc_labels)
        plan = plan_rebind(pc_labels)
        problems = plan_problems(plan, expect_editions) + lock_targets(plan)
        if problems:
            raise ValidationError(problems)
        for entry in plan:
            target_key = entry['target']['key']
            for planned in entry['editions']:
                ds = Dataset.objects.get(pk=planned['pk'])
                ds.save()
                ds.refresh_from_db()
                if ds.physics_config.config_key != target_key:
                    raise ValidationError(
                        f"edition {ds.pk} bound {ds.physics_config.config_key}, "
                        f"planned {target_key}")
                if ds.composed_name != planned['composed_name']:
                    raise ValidationError(
                        f'edition {ds.pk} renamed {planned["composed_name"]} '
                        f'-> {ds.composed_name}')
            old = locked[entry['pc']]
            left = list(Dataset.objects.filter(physics_config=old)
                        .order_by('pk').values_list('pk', flat=True))
            if left:
                raise ValidationError(
                    f"{old.label}: editions {left} still bound; not superseded")
            new = PhysicsConfig.objects.get(config_key=target_key)
            set_lifecycle(old, 'superseded', reason=reason, changed_by=actor,
                          replacement=new)
            moved[old.label] = new.label
        targets = {pc.config_key: pc for pc in PhysicsConfig.objects.select_for_update()
                   .filter(config_key__in={e['target']['key'] for e in plan})
                   .order_by('pk')}
        _carry_requestors(plan, targets, actor=actor, reason=reason)
    return plan, moved


def _carry_requestors(plan, targets, *, actor, reason):
    """Set on each target ({key: configuration}) the requestors of the
    configurations the plan moves to it."""
    from django.core.exceptions import ValidationError
    from .services import ServiceError, physics_config_requestors_set

    carried = carried_requestors(
        plan, {key: pc.requestors for key, pc in targets.items()})
    if not carried:
        return
    try:
        physics_config_requestors_set(
            [{'config': targets[key].label, 'requestors': labels}
             for key, labels in carried.items()],
            f'carried from the configuration this one supersedes: {reason}',
            changed_by=actor)
    except ServiceError as e:
        raise ValidationError(f'requestors not carried: {e}')


def plan_clear_sample(pks):
    """What clearing the sample of the named editions would change,
    without writing. One entry per edition, in primary-key order: its
    sample, its name now and without the sample, and why it may not be
    cleared (``problems``, text lines; empty when it may)."""
    from .models import Dataset

    pks = sorted(set(pks))
    rows = {ds.pk: ds for ds in
            Dataset.objects.filter(pk__in=pks)
            .select_related('physics_tag', 'evgen_tag', 'simu_tag', 'reco_tag',
                            'background_tag', 'physics_config', 'campaign')}
    plan = []
    taken = {}
    for pk in pks:
        ds = rows.get(pk)
        if ds is None:
            plan.append({'pk': pk, 'problems': ['no such edition']})
            continue
        sample = ds.sample_name
        name = ds.composed_name
        ds.sample_name = ''
        new_name = ds.build_dataset_name()
        ds.sample_name = sample
        problems = []
        if not sample:
            problems.append('carries no sample')
        if name != ds.build_dataset_name():
            problems.append(f'stored name {name} is not the name its tags compose')
        if Dataset.objects.filter(dataset_name=ds.dataset_name).exclude(pk=pk).exists():
            problems.append('has block rows; they share the name and are not handled')
        holder = (Dataset.objects.filter(composed_name=new_name)
                  .exclude(pk__in=pks).order_by('pk').first())
        if holder is not None:
            problems.append(f'{new_name} is already edition {holder.pk}')
        if new_name in taken:
            problems.append(f'{new_name} would also be edition {taken[new_name]}')
        taken.setdefault(new_name, pk)
        plan.append({
            'pk': pk, 'sample': sample, 'composed_name': name, 'new_name': new_name,
            'campaign': ds.campaign.name if ds.campaign_id else '',
            'pc': ds.physics_config.label if ds.physics_config_id else '',
            'problems': problems,
        })
    return plan


def apply_clear_sample(pks, *, actor, reason):
    """Clear the sample of the named editions by direct update, in one
    transaction: the sample, the composed name without it, and the change
    in ``metadata['rebind']``, so the former name still resolves. No
    edition is saved, so each stays bound to the configuration it was on.
    A request anchored on a former name follows it. Refuses (nothing
    written) when any edition's plan has a problem. Returns the plan."""
    from django.core.exceptions import ValidationError
    from django.utils import timezone
    from .models import Dataset, ProdRequest
    from .permanence import identity_change

    if not actor or not reason:
        raise ValidationError('An acting person and a reason are required.')
    with identity_change(actor, reason):
        list(Dataset.objects.select_for_update().filter(pk__in=list(pks))
             .order_by('pk').values_list('pk', flat=True))
        plan = plan_clear_sample(pks)
        problems = [f"edition {entry['pk']}: {line}"
                    for entry in plan for line in entry['problems']]
        if problems:
            raise ValidationError(problems)
        now = timezone.now().isoformat(timespec='seconds')
        for entry in plan:
            ds = Dataset.objects.get(pk=entry['pk'])
            history = list((ds.metadata or {}).get('rebind') or [])
            history.append({'from': {'sample': entry['sample']}, 'to': {'sample': ''},
                            'name_before': entry['composed_name'], 'by': actor,
                            'at': now, 'reason': reason})
            Dataset.objects.filter(pk=ds.pk).update(
                sample_name='', composed_name=entry['new_name'],
                metadata=dict(ds.metadata or {}, rebind=history))
            for req in ProdRequest.objects.filter(
                    data__physics_config_anchor=entry['composed_name']):
                data = dict(req.data or {})
                data['physics_config_anchor'] = entry['new_name']
                req.data = data
                req.save(update_fields=['data'])
    return plan


def _fold_problems(row, target, tasks):
    """Why the past-output edition ``row`` may not be folded into
    ``target``, as text lines; empty when it may."""
    from .physics_config import physics_config_key

    problems = []
    # The tag that stays has to record the generator the path names; its
    # radiation and afterburner settings are not this repair's to judge.
    kept = target.evgen_tag.parameters or {}
    named = physics_config_key(row)['evgen']
    if named[:2] != (str(kept.get('generator', '')).lower(),
                     str(kept.get('generator_version', '')).lower()):
        problems.append(f'{target.evgen_tag.tag_label} on edition {target.pk} does not '
                        f"record {' '.join(named[:2]).strip()}; rebind it first")
    return problems + _reference_problems(row, tasks)


def _reference_problems(row, tasks):
    """What still refers to the past-output edition ``row`` or its tasks and
    keeps them from being deleted, as text lines; empty when nothing does."""
    from monitor_app.models import EpicProdFile, EpicProdJob
    from .models import (Dataset, DeliveredOutput, PandaTasks, ProdRequest,
                         ValidationResult)

    problems = []
    if Dataset.objects.filter(dataset_name=row.dataset_name).exclude(pk=row.pk).exists():
        problems.append('has block rows; they are not handled')
    for task in tasks:
        if task.status != 'past_output':
            problems.append(f'task {task.name} is {task.status}')
        for model, label in ((PandaTasks, 'PanDA attempts'), (EpicProdJob, 'jobs'),
                             (EpicProdFile, 'files'),
                             (DeliveredOutput, 'delivered outputs')):
            if model.objects.filter(prod_task=task).exists():
                problems.append(f'task {task.name} has {label}')
    if ProdRequest.objects.filter(
            data__sample_links__contains=[{'edition': row.pk}]).exists():
        problems.append('a request is linked to it')
    if ValidationResult.objects.filter(sample=row.composed_name).exists():
        problems.append('a validation result names it')
    return problems


def plan_fold_unrecorded(pc_labels=None):
    """The past-output editions on an unrecorded evgen tag that record the
    delivery of an edition already in the catalog, without writing: those of
    the named configurations, or of every one. One entry per edition, in
    primary-key order, with the edition and task it folds into and why it may
    not (``problems``, text lines; empty when it may). An edition that is the
    only record of its output is not listed: it is not a duplicate."""
    from .models import Dataset, EvgenTag, ProdTask
    from .reconcile import _identity_task
    from .services import UNRECORDED, delivered_edition

    unrecorded = EvgenTag.objects.filter(parameters__generator=UNRECORDED)
    rows = (Dataset.objects.filter(evgen_tag__in=unrecorded, block_num=1,
                                   dataset_name__startswith='past.')
            .select_related('physics_tag', 'evgen_tag', 'reco_tag', 'background_tag',
                            'physics_config', 'campaign').order_by('pk'))
    if pc_labels is not None:
        rows = rows.filter(physics_config__label__in=pc_labels)
    plan = []
    for row in rows:
        metadata = row.metadata or {}
        past = metadata.get('past_output') or {}
        did = (metadata.get('source') or {}).get('location', '')
        if not (did and past and row.campaign_id):
            continue
        target = delivered_edition(row, campaign=row.campaign, stage=past.get('stage', ''))
        if target is None:
            continue
        tasks = list(ProdTask.objects.filter(dataset=row).order_by('pk'))
        plan.append({
            'pk': row.pk, 'pc': row.physics_config.label if row.physics_config_id else '',
            'campaign': row.campaign.name, 'composed_name': row.composed_name,
            'dids': [did] + [a for a in past.get('alternate_paths') or [] if a != did],
            'outputs': [o for t in tasks for o in (t.overrides or {}).get('outputs') or []],
            'target': target.pk, 'target_name': target.composed_name,
            'target_task': _identity_task(target.composed_name).name,
            'problems': _fold_problems(row, target, tasks),
        })
    return plan


def fold_plan_problems(plan, expect_editions=None):
    """Why the fold may not be applied, as text lines; empty when it may."""
    problems = [f"edition {entry['pk']}: {line}"
                for entry in plan for line in entry['problems']]
    if expect_editions is not None and len(plan) != expect_editions:
        problems.append(f'{len(plan)} editions to fold, {expect_editions} expected')
    return problems


def apply_fold_unrecorded(pc_labels, *, actor, reason, expect_editions):
    """Fold the planned editions of the named configurations, in one
    transaction. The edition with the task is registered at the delivered
    dataset, as the import registers it (``services.register_delivery``), and
    its task takes the outputs. The folded row and its past-output tasks are
    deleted, with a full copy in the edition's ``metadata['fold']``; its
    former name still resolves, from ``metadata['rebind']``, and a request
    anchored on it follows. Refuses (nothing written) when an entry has a
    problem, the count is not the one expected, an edition would change
    configuration, or a folded dataset is left with another owner. Returns
    the plan."""
    from django.core.exceptions import ValidationError
    from django.utils import timezone
    from .models import Dataset, ProdRequest, ProdTask
    from .permanence import identity_change

    if not actor or not reason:
        raise ValidationError('An acting person and a reason are required.')
    with identity_change(actor, reason):
        lock_scope(pc_labels)
        list(ProdTask.objects.select_for_update()
             .filter(dataset__physics_config__label__in=pc_labels)
             .order_by('pk').values_list('pk', flat=True))
        plan = plan_fold_unrecorded(pc_labels)
        problems = fold_plan_problems(plan, expect_editions)
        if problems:
            raise ValidationError(problems)
        now = timezone.now().isoformat(timespec='seconds')
        for entry in plan:
            row = Dataset.objects.get(pk=entry['pk'])
            target = Dataset.objects.get(pk=entry['target'])
            task = ProdTask.objects.get(name=entry['target_task'])
            tasks = list(ProdTask.objects.filter(dataset=row).order_by('pk'))
            _take_delivery(target, row, task, tasks, entry['outputs'],
                           actor=actor, at=now, reason=reason)
            metadata = target.metadata
            metadata['rebind'] = list(metadata.get('rebind') or []) + [{
                'from': {'evgen': row.evgen_tag.tag_label},
                'to': {'evgen': target.evgen_tag.tag_label},
                'name_before': row.composed_name, 'by': actor, 'at': now,
                'reason': reason}]
            bound = target.physics_config_id
            target.save()
            if target.physics_config_id != bound:
                raise ValidationError(
                    f'edition {target.pk} would leave its configuration for '
                    f'{target.physics_config.label}')
            for req in ProdRequest.objects.filter(
                    data__physics_config_anchor=row.composed_name):
                req.data = dict(req.data, physics_config_anchor=target.composed_name)
                req.save(update_fields=['data'])
            for past_task in tasks:
                past_task.delete()
            row.delete()
        _settle_ownership(plan)
    return plan


def _take_delivery(target, row, task, tasks, outputs, *, actor, at, reason):
    """Give the edition ``target`` and its ``task`` what the past-output
    edition ``row`` records: its outputs, delivery and expected events, with a
    full copy of the row. The caller saves ``target``."""
    from .reconcile import _upsert_task_output
    from .services import register_delivery

    for output in outputs:
        _upsert_task_output(task, output)
    register_delivery(target, row.metadata, file_count=row.file_count,
                      data_size=row.data_size)
    if target.expected_events is None and row.expected_events is not None:
        target.expected_events = row.expected_events
        target.expected_events_source = row.expected_events_source
    target.metadata['fold'] = list(target.metadata.get('fold') or []) + [{
        'folded': _row_record(row, tasks), 'by': actor, 'at': at, 'reason': reason}]


def _settle_ownership(plan):
    """Consolidate the outputs of the plan's campaigns; refuse when a folded
    dataset does not belong to the task it was folded into."""
    from django.core.exceptions import ValidationError
    from .models import Campaign
    from .services import _output_owner_names, consolidate_output_ownership

    for name in sorted({entry['campaign'] for entry in plan}):
        campaign = Campaign.objects.get(name=name)
        consolidate_output_ownership(campaign)
        owners = _output_owner_names(campaign)
        for entry in plan:
            for did in entry['dids'] if entry['campaign'] == name else ():
                if owners.get(did) != entry['target_task']:
                    raise ValidationError(
                        f"{did} would belong to {owners.get(did) or 'no task'}, "
                        f"not {entry['target_task']}")


def _misread_problems(old, kept, target, row, tasks):
    """Why ``target``, the edition with the task on ``old``, may not take the
    place of the past-output edition ``row`` on ``kept``, as text lines."""
    from .models import Campaign, Dataset, ValidationResult
    from .physics_config import _source_path, evgen_identity
    from .physics_match import derive_physics
    from .services import _physics_key

    problems = [f'{pc.label} is {pc.lifecycle}, not active'
                for pc in (old, kept) if pc.lifecycle != 'active']
    other = sorted(set(old.metadata or {}) - {'requestors'})
    if other:
        problems.append(f"{old.label} carries metadata {', '.join(other)}")
    planned = sorted(Campaign.objects.filter(data__plan__has_key=old.label)
                     .values_list('name', flat=True))
    if planned:
        problems.append(f"{old.label} is on the plan of {', '.join(planned)}")
    path = _source_path(target)
    if _physics_key(derive_physics(path)) != _physics_key(row.physics_tag.parameters):
        problems.append(f'{path} does not derive {row.physics_tag.tag_label}')
    (named, _), (recorded, basis) = evgen_identity(target), evgen_identity(row)
    if named is None or named != recorded or basis != 'tag+path':
        problems.append(f'{path} does not derive {row.evgen_tag.tag_label}')
    own = target.physics_tag, target.evgen_tag
    target.physics_tag, target.evgen_tag = row.physics_tag, row.evgen_tag
    name = target.build_dataset_name()
    target.physics_tag, target.evgen_tag = own
    if name != row.composed_name or target.campaign_id != row.campaign_id:
        problems.append(f'it would be {name}, not {row.composed_name}')
    if Dataset.objects.filter(dataset_name=target.dataset_name).exclude(pk=target.pk).exists():
        problems.append(f'edition {target.pk} has block rows; they are not handled')
    if ValidationResult.objects.filter(sample=target.composed_name).exists():
        problems.append(f'a validation result names {target.composed_name}')
    return problems + _reference_problems(row, tasks)


def plan_fold_misread(pairs):
    """What folding each named pair would do, without writing. ``pairs`` holds
    (label the misreading made, label that stays). One entry per pair, in the
    order given, with why it may not be folded (``problems``)."""
    from .models import Dataset, PhysicsConfig, ProdTask

    plan = []
    for old_label, kept_label in pairs:
        old = PhysicsConfig.objects.get(label=old_label)
        kept = PhysicsConfig.objects.get(label=kept_label)
        targets, rows = (list(
            Dataset.objects.filter(physics_config=pc).order_by('pk').select_related(
                'physics_tag', 'evgen_tag', 'simu_tag', 'reco_tag', 'background_tag',
                'physics_config', 'campaign')) for pc in (old, kept))
        entry = {'pc': old.label, 'requestors': old.requestors or [],
                 'target': {'key': kept.config_key, 'label': kept.label}, 'problems': []}
        plan.append(entry)
        if len(targets) != 1 or len(rows) != 1:
            entry['problems'].append(f'{len(targets)} editions on {old.label} and '
                                     f'{len(rows)} on {kept.label}, not one on each')
            continue
        target, row = targets[0], rows[0]
        working = list(ProdTask.objects.filter(dataset=target)
                       .exclude(status='past_output').order_by('pk'))
        tasks = list(ProdTask.objects.filter(dataset=row).order_by('pk'))
        metadata = row.metadata or {}
        past = metadata.get('past_output') or {}
        did = (metadata.get('source') or {}).get('location', '')
        if len(working) != 1 or not (did and past and row.campaign_id):
            entry['problems'].append(f'edition {target.pk} has {len(working)} working tasks and '
                                     f"edition {row.pk} {'a' if past else 'no'} past output")
            continue
        entry.update({
            'edition': target.pk, 'composed_name': target.composed_name,
            'target_task': working[0].name, 'pk': row.pk, 'new_name': row.composed_name,
            'campaign': row.campaign.name,
            'dids': [did] + [a for a in past.get('alternate_paths') or [] if a != did],
            'outputs': [o for t in tasks for o in (t.overrides or {}).get('outputs') or []],
            'from': {'physics': target.physics_tag.tag_label, 'evgen': target.evgen_tag.tag_label},
            'to': {'physics': row.physics_tag.tag_label, 'evgen': row.evgen_tag.tag_label},
            'problems': _misread_problems(old, kept, target, row, tasks),
        })
    return plan


def misread_plan_problems(plan):
    """Why the pairs may not be folded, as text lines; empty when they may."""
    problems = [f"{entry['pc']}: {line}" for entry in plan for line in entry['problems']]
    labels = [label for entry in plan for label in (entry['pc'], entry['target']['label'])]
    return problems + [f'{label} is named more than once'
                       for label in sorted({x for x in labels if labels.count(x) > 1})]


def apply_fold_misread(pairs, *, actor, reason, retire_evgen=()):
    """Fold the named pairs in one transaction. The past-output edition is
    deleted, with a full copy in the ``metadata['fold']`` of the edition with
    the task, which takes its delivery, tags and name; the former name still
    resolves, from ``metadata['rebind']``. The configuration left is superseded
    by the one that stays, which takes its requestors. A request anchored on
    the former name, or matched to a deleted task, follows. ``retire_evgen``
    names evgen tags to retire, which no edition may be left on. Refuses
    (nothing written) when an entry has a problem or does not end as planned.
    Returns the plan."""
    from django.core.exceptions import ValidationError
    from django.utils import timezone
    from .models import Dataset, EvgenTag, PhysicsConfig, ProdRequest, ProdTask
    from .permanence import identity_change, set_lifecycle

    if not actor or not reason:
        raise ValidationError('An acting person and a reason are required.')
    labels = [label for pair in pairs for label in pair]
    with identity_change(actor, reason):
        configs = lock_scope(labels)
        list(ProdTask.objects.select_for_update().filter(dataset__physics_config__label__in=labels)
             .order_by('pk').values_list('pk', flat=True))
        plan = plan_fold_misread(pairs)
        problems = misread_plan_problems(plan)
        if problems:
            raise ValidationError(problems)
        now = timezone.now().isoformat(timespec='seconds')
        stays = {}
        for entry in plan:
            row = Dataset.objects.get(pk=entry['pk'])
            target = Dataset.objects.get(pk=entry['edition'])
            task = ProdTask.objects.get(name=entry['target_task'])
            tasks = list(ProdTask.objects.filter(dataset=row).order_by('pk'))
            _take_delivery(target, row, task, tasks, entry['outputs'],
                           actor=actor, at=now, reason=reason)
            target.metadata['rebind'] = list(target.metadata.get('rebind') or []) + [{
                'from': entry['from'], 'to': entry['to'],
                'name_before': entry['composed_name'], 'by': actor, 'at': now,
                'reason': reason}]
            target.physics_tag, target.evgen_tag = row.physics_tag, row.evgen_tag
            for past_task in tasks:
                stays[past_task.pk] = task.pk
                past_task.delete()
            row.delete()  # frees the name
            target.save()
            kept = configs[entry['target']['label']]
            if (target.physics_config_id, target.composed_name) != (kept.pk, entry['new_name']):
                raise ValidationError(f'edition {target.pk} bound {target.physics_config.label} '
                                      f'as {target.composed_name}')
            for req in ProdRequest.objects.filter(
                    data__physics_config_anchor=entry['composed_name']):
                req.data = dict(req.data, physics_config_anchor=target.composed_name)
                req.save(update_fields=['data'])
            set_lifecycle(configs[entry['pc']], 'superseded', reason=reason,
                          changed_by=actor, replacement=kept)
        _move_request_matches(stays)
        targets = {pc.config_key: pc for pc in PhysicsConfig.objects.filter(
            label__in=[entry['target']['label'] for entry in plan])}
        _carry_requestors(plan, targets, actor=actor, reason=reason)
        _settle_ownership(plan)
        for label in retire_evgen:
            tag = EvgenTag.objects.get(tag_label=label)
            left = Dataset.objects.filter(evgen_tag=tag).count()
            if left:
                raise ValidationError(f'{label} is still on {left} editions; not retired')
            set_lifecycle(tag, 'retired', reason=reason, changed_by=actor)
    return plan


def _move_request_matches(stays):
    """Point the requests' production matches at the tasks that stay
    ({deleted task pk: its pk}); a request already matched to one keeps that
    match alone."""
    from .models import Questionnaire

    for request in Questionnaire.objects.select_for_update().order_by('pk'):
        matches = (request.data or {}).get('prod_matches') or []
        held = {m.get('task_id') for m in matches if isinstance(m, dict)}
        if held.isdisjoint(stays):
            continue
        kept = []
        for match in matches:
            pk = stays.get(match.get('task_id')) if isinstance(match, dict) else None
            if pk is None:
                kept.append(match)
            elif pk not in held:
                held.add(pk)
                kept.append(dict(match, task_id=pk))
        request.data = dict(request.data, prod_matches=kept)
        request.save(update_fields=['data', 'updated_at'])


def _row_record(row, tasks):
    """A folded edition in full, for the record of the edition it joined."""
    return {
        'pk': row.pk, 'dataset_name': row.dataset_name,
        'composed_name': row.composed_name, 'did': row.did,
        'campaign': row.campaign.name if row.campaign_id else '',
        'physics_config': row.physics_config.label if row.physics_config_id else '',
        'tags': {kind: getattr(row, f'{kind}_tag').tag_label
                 for kind in ('physics', 'evgen', 'simu', 'reco', 'background')
                 if getattr(row, f'{kind}_tag_id')},
        'file_count': row.file_count, 'data_size': row.data_size,
        'expected_events': row.expected_events,
        'created_by': row.created_by, 'created_at': row.created_at.isoformat(),
        'metadata': row.metadata,
        'tasks': [{'pk': t.pk, 'name': t.name, 'status': t.status,
                   'outputs': (t.overrides or {}).get('outputs') or []}
                  for t in tasks],
    }


def _anchor_generator():
    """The generator of e1, the evgen tag the import put on every sample whose
    generator it did not know (services._ensure_csvimport_anchors)."""
    from .models import EvgenTag

    parameters = EvgenTag.objects.get(tag_number=1).parameters
    return f"{parameters['generator']} {parameters['generator_version']}"


def plan_supersede(pairs):
    """What superseding each (old label, kept label) would do, without
    writing: the old configuration's editions, the edition named as their
    replacement, and why it may not be done (``problems``). ``placeholder``:
    the old generator is the import's anchor and no edition is bound to it,
    so nothing on record states it and the two generators may differ."""
    from .models import Dataset, PandaTasks, PhysicsConfig, ProdTask
    from .physics_config import _source_path

    plan = []
    anchor = _anchor_generator()
    for old_label, kept_label in pairs:
        old = PhysicsConfig.objects.get(label=old_label)
        kept = PhysicsConfig.objects.get(label=kept_label)
        editions = list(Dataset.objects.filter(physics_config=old).order_by('pk'))
        heads = list(Dataset.objects.filter(physics_config=kept, metadata__stage='evgen')
                     .order_by('-pk'))
        tasks = ProdTask.objects.filter(dataset__in=editions)
        problems = [f'{pc.label} is {pc.lifecycle}' for pc in (old, kept)
                    if pc.lifecycle != 'active']
        if ((old.physics_tag_id, old.background_tag_id, old.sample_name)
                != (kept.physics_tag_id, kept.background_tag_id, kept.sample_name)):
            problems.append('physics, background or sample differ')
        placeholder = old.evgen_display == anchor and not editions
        if kept.evgen_display.rpartition(' ')[0] != old.evgen_display and not placeholder:
            problems.append(f'generators differ: {old.evgen_display}, {kept.evgen_display}')
        if set(old.requestors or []) - set(kept.requestors or []):
            problems.append(f'requestors {old.requestors} are not all on {kept.label}')
        if not heads or not _source_path(heads[0]):
            problems.append(f'{kept.label} has no edition of an EVGEN sample')
        done = [d.pk for d in editions if d.file_count or (d.metadata or {}).get('past_output')]
        done += [t.pk for t in tasks if t.status != 'draft' or t.panda_task_id
                 or (t.overrides or {}).get('outputs')]
        if done or PandaTasks.objects.filter(prod_task__in=tasks).exists():
            problems.append(f'{old.label} has work or output on record')
        plan.append({'pc': old.label, 'kept': kept.label,
                     'editions': [d.composed_name for d in editions],
                     'tasks': sorted(t.pk for t in tasks),
                     'replaced_by': heads[0].composed_name if heads else '',
                     'placeholder': placeholder, 'problems': problems})
    return plan


def apply_supersede(pairs, *, actor, reason):
    """Supersede each old configuration by the one kept and set its editions
    ``final`` with their replacement, in one transaction. Nothing is written
    when an entry has a problem. Returns the plan."""
    from django.core.exceptions import ValidationError
    from .permanence import identity_change, set_lifecycle
    from .services import dataset_propagation_set

    if not actor or not reason:
        raise ValidationError('An acting person and a reason are required.')
    with identity_change(actor, reason):
        configs = lock_scope([label for pair in pairs for label in pair])
        plan = plan_supersede(pairs)
        problems = [f"{e['pc']}: {line}" for e in plan for line in e['problems']]
        if problems:
            raise ValidationError(problems)
        for entry in plan:
            if entry['editions']:
                dataset_propagation_set(entry['editions'], 'final', reason,
                                        replaced_by=entry['replaced_by'], changed_by=actor)
            set_lifecycle(configs[entry['pc']], 'superseded', reason=reason,
                          changed_by=actor, replacement=configs[entry['kept']])
    return plan


def correct_preset(tag_label, preset, *, actor, reason, apply=False):
    """Record on a draft evgen tag the afterburner preset its samples were
    converted with, in place of a name that is none
    (``physics_match.unstated_preset_beams``), which stays as the tag's
    ``path_preset``. Returns the configurations of the tag's editions with what
    they show before and after; every edition keeps its configuration, or
    nothing is written."""
    from django.core.exceptions import ValidationError
    from django.db import transaction
    from .models import Dataset, EvgenTag, PhysicsConfig
    from .permanence import identity_change
    from .physics_config import config_name, physics_config_key
    from .physics_match import unstated_preset_beams

    if apply and not (actor and reason):
        raise ValidationError('An acting person and a reason are required.')
    with identity_change(actor, reason):
        tag = EvgenTag.objects.select_for_update().get(tag_label=tag_label)
        before = (tag.parameters or {}).get('afterburner_preset', '')
        beams = unstated_preset_beams(before)
        if tag.status == 'locked' or tag.lifecycle != 'active':
            raise ValidationError(f'{tag_label} is {tag.status}, {tag.lifecycle}')
        if not beams or unstated_preset_beams(preset) or not preset.endswith(f'_{beams}'):
            raise ValidationError(f'{preset!r} does not stand in for {before!r} on {tag_label}')
        editions = Dataset.objects.filter(evgen_tag=tag)
        configs = PhysicsConfig.objects.filter(
            pk__in=editions.values('physics_config')).order_by('pk')
        shown = {pc.label: [pc.evgen_shown] for pc in configs}
        tag.parameters = dict(tag.parameters, afterburner_preset=preset,
                              path_preset=before)
        tag.save()
        for d in editions.select_related('physics_tag', 'evgen_tag', 'background_tag',
                                         'physics_config'):
            key = config_name(physics_config_key(d))
            if key != d.physics_config.config_key:
                raise ValidationError(f'edition {d.pk} would leave {d.physics_config.label}: {key}')
        for pc in configs:
            shown[pc.label].append(pc.evgen_shown)
        if not apply:
            transaction.set_rollback(True)
    return shown
