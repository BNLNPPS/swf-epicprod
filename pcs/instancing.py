"""Campaign instancing: the continuum's forward mechanism
(CAMPAIGN_CONTINUUM.md).

Instancing carries a campaign's physics forward: group the source
campaign's editions by physics configuration, apply each configuration's
disposition, and mint the target campaign's editions — merging onto
editions the ingest has already observed, never duplicating.

A minted edition is the target campaign's own: its version segment is
the campaign's first release (26.12 -> 26.12.0), its simulation and
reconstruction tags are that release's pair (found or minted by
``services.campaign_stage_tags``), and its task's production
configuration is the release's counterpart of the one the configuration's
last successful source edition ran with (``release_prodconfig``). Nothing
names a campaign or release in the code, so each future campaign is
populated the same way.

A configuration's disposition is the target campaign's plan row when one
is applied (include, defer or retire: CONTINUOUS_PRODUCTION.md, Campaign
assembly), else the propagation state decided on its editions
(``pcs.plan_dispositions``). An included row's target and priority are
copied onto the edition and task instancing creates or adopts.

The plan is computed first and is the review surface: what would be
minted, what merges onto existing editions, what the dispositions retire
or hold, and what is not safe to act on (unresolved identities, editions
of one configuration with conflicting dispositions). Execution consumes
a reviewed plan; nothing here mutates until the operator fires it.
"""
import logging
import re

from django.db import transaction

from .models import Campaign, Dataset, ProdConfig, ProdTask
from .physics_config import group_editions, physics_config_key
from .plan_dispositions import instancing_disposition

_log = logging.getLogger(__name__)

# Request context carried from the source edition's task onto the target
# edition's: everything that makes a row a working-catalog row.
_CARRY_FIELDS = ('prod_config', 'request', 'requestor', 'priority',
                 'pre_tdr_use', 'early_science_use', 'other_use',
                 'new_request', 'csv_file', 'description')


def _campaign_heads(campaign_name):
    """One head row per composed identity in the campaign."""
    return list(
        Dataset.objects.filter(campaign__name=campaign_name)
        .select_related('physics_tag', 'evgen_tag', 'simu_tag',
                        'background_tag', 'campaign', 'physics_config')
        .order_by('composed_name', 'block_num', 'pk')
        .distinct('composed_name'))


def _is_generator_stage(dataset):
    """An EVGEN-stage record: the registered generator sample of a
    configuration (``stage`` evgen, the zero simu tag ``s0``), not an
    edition that was simulated. It names no simulation or reconstruction
    and is never the edition a successor is copied from."""
    return dataset.stage == 'evgen' or dataset.simu_tag.tag_number == 0


def _release_order(dataset):
    """An edition's release in numeric order: 26.07.10 after 26.07.3."""
    return tuple(int(t) for t in re.findall(r'\d+', dataset.detector_version or ''))


def _source_edition(editions, with_context, delivered=frozenset()):
    """The edition a configuration's successor is made from: its last
    successful edition, the newest produced edition whose working task
    has recorded outputs (``delivered``); when none has delivered, the
    newest produced edition with a working task. Generator-stage records
    are left out. None when it has none: curation supplies the context."""
    produced = [d for d, _ in editions
                if not _is_generator_stage(d) and d.composed_name in with_context]
    if not produced:
        return None
    return max(produced, key=lambda d: (d.composed_name in delivered,
                                        _release_order(d), d.composed_name))


def first_release(campaign_name):
    """The release a campaign is first populated at: its ``.0``
    (26.12 -> 26.12.0). A name that already carries a patch level is the
    release itself (26.06.0)."""
    name = str(campaign_name or '').strip()
    return name if len(name.split('.')) >= 3 else f'{name}.0'


def _release_stage_tags(release):
    """The release's simulation and reconstruction tags when they exist,
    else (None, None): the read-only lookup of the instancing plan, which
    writes nothing. Execution finds or mints them
    (``services.campaign_stage_tags``)."""
    from .models import RecoTag, SimuTag
    simu = (SimuTag.objects.active()
            .filter(parameters__sim_version=release,
                    parameters__detector_sim='npsim')
            .order_by('tag_number').first())
    reco = (RecoTag.objects.active()
            .filter(parameters__reco_version=release,
                    parameters__reco_config='standard')
            .order_by('tag_number').first())
    return simu, reco


def _config_release(config):
    """The release a production configuration runs: its image tag without
    the ``-stable`` suffix (26.07.3-stable -> 26.07.3). '' for a
    configuration that names no release (the placeholder, a test)."""
    tag = (config.jug_xl_tag or '').strip()
    hit = re.match(r'^(\d+(?:\.\d+)+)(?:-stable)?$', tag)
    return hit.group(1) if hit else ''


def release_prodconfig_name(config, release):
    """The name of ``config``'s counterpart for ``release``: the same
    name with the release it runs replaced (``26.07.3 Standard Production
    - 500 Events Per Job`` -> ``26.12.0 Standard Production - 500 Events
    Per Job``). ``config``'s own name when it names no release or already
    runs ``release``."""
    old = _config_release(config)
    if not old or old == release:
        return config.name
    if old in config.name:
        return config.name.replace(old, release)
    return f'{release} {config.name}'


def release_prodconfig(config, release, *, created_by=''):
    """``config``'s counterpart for ``release``: every setting of the
    configuration the last successful edition ran with (events per job,
    outputs, site and storage choices, submission parameters), with the
    release, its image tag and its container image replaced. Found by
    name, else created.

    A configuration naming an absent image would fail every job at
    container start, so, as for the standard configuration
    (``services.standard_prodconfig_create``), a counterpart is created
    only when the release's image is published; otherwise ServiceError.
    A configuration that names no release is returned as it is."""
    from .models import ProdConfig
    from .services import ServiceError, standard_prodconfig_image_present

    name = release_prodconfig_name(config, release)
    if name == config.name:
        return config
    existing = ProdConfig.objects.filter(name=name).first()
    if existing is not None:
        return existing
    if not standard_prodconfig_image_present(release):
        raise ServiceError(
            f'no production configuration {name!r}: the {release} container '
            f'image is not on CVMFS')
    old = _config_release(config)
    values = {}
    for field in ProdConfig._meta.concrete_fields:
        if field.name in ('id', 'name', 'created_by', 'created_at', 'updated_at'):
            continue
        values[field.name] = getattr(config, field.name)
    for field in ('jug_xl_tag', 'container_image', 'description'):
        values[field] = (values.get(field) or '').replace(old, release)
    return ProdConfig.objects.create(
        name=name, created_by=created_by or 'campaign_instancing', **values)


def _plan_governs(campaign_name, plan):
    """Whether the campaign has a plan in the making: applied rows, or
    plan proposals of any status (pending, denied, executed). While it
    has, a configuration without an applied row is held back."""
    if plan:
        return True
    from ai.models import Proposal
    return Proposal.objects.filter(action='campaign_plan',
                                   counterpart_key=campaign_name).exists()


def _plan_entries(plan, editions):
    """The target campaign's applied plan entries for a configuration:
    the plan is keyed by physics configuration label, which the
    configuration's editions carry."""
    labels = sorted({d.physics_config.label for d, _ in editions
                     if d.physics_config_id})
    return [plan[label] for label in labels if plan.get(label)]


def plan_campaign_instancing(source_campaign, target_campaign):
    """The instancing plan from source to target campaign.

    Classes, each item carrying its configuration key and edition names:

    - ``merge``  — continuing configuration whose target edition the
      ingest already observed and whose task still awaits adoption: the
      working context attaches to the existing edition.
    - ``aligned`` — continuing configuration whose target edition exists
      with a working task already: instancing has nothing to do.
    - ``mint``   — continuing configuration with no target edition yet:
      a new edition is created, at the target campaign's first release
      (``release``) with that release's stage tags; the item names the
      production configuration its task will take (``prod_config``,
      with ``prod_config_new`` when execution will create it).
    - ``hold``   — held in the catalog, no target production: decided
      on an edition, or deferred by the target campaign's plan.
    - ``final``  — produced its last campaign, decided on an edition or
      retired by the target campaign's plan; ``replaced_by`` carried
      when a successor is designated.
    - ``no_context`` — continuing configuration with no produced source
      edition that has a working task to carry request context from (a
      generator-stage record alone does not count); instancing cannot
      act, curation supplies the context.
    - ``name_collision`` — the edition this configuration would mint is
      named identically to an existing target edition of a *different*
      resolved configuration: the anchor-tag ambiguity (one tag label
      covering several generators). Tag refinement resolves it; minting
      would corrupt identity, so it is excluded and listed.
    - ``unresolved`` — the configuration identity could not be resolved
      (the curation pool); acting on it risks duplication, so it is
      excluded from action and listed.
    - ``undecided`` — the target campaign has a plan in the making and
      this continuing configuration has no applied row in it (pending,
      denied or not proposed): nothing is created or adopted until a
      person decides the row; a later run picks it up.
    - ``conflict`` — editions grouping to one configuration disagree on
      disposition, or the plan includes a configuration an edition holds
      or ends; a human reconciles before instancing touches it.
    - ``target_only`` — target editions with no source counterpart
      (genuinely new in the target, or unresolved on either side);
      informational.

    Pending AI disposition proposals are not consumed — the plan reads
    decided state only, so deciding proposals changes the plan.

    The target campaign's plan (``Campaign.data['plan']``, the applied
    rows of the campaign plan page) decides a configuration it has a row
    for: ``retire`` classes it ``final`` and ``defer`` ``hold`` whatever
    its editions say, and ``include`` continues it, its item carrying
    the row's ``target_events`` and ``priority`` under ``plan``. An item
    the plan decided carries ``by_plan``. A configuration with no
    applied row (pending, denied or never proposed) keeps an edition's
    ``hold`` or ``final``; a continuing one is ``undecided`` while the
    campaign has a plan in the making (``_plan_governs``), and is
    decided by its editions alone when the campaign has no plan
    (``pcs.plan_dispositions.instancing_disposition``).
    Only configurations with an edition in the source campaign are
    read: a plan row for any other configuration is not consulted.

    Dispositions are configuration-level decisions stored on whichever
    edition the decider touched (PCS.md) — commonly the current
    campaign's, while the plan may source from a newer producing
    campaign. They are therefore resolved across ALL campaigns'
    editions of each configuration: a deliberate hold or final anywhere
    decides it (the default ``continue`` is non-information); hold and
    final disagreeing across editions is a conflict for a human.
    """
    from .services import campaign_plan_get

    campaign_plan = campaign_plan_get(target_campaign)
    plan_governs = _plan_governs(target_campaign, campaign_plan)
    source_groups = group_editions(_campaign_heads(source_campaign))
    target_groups = group_editions(_campaign_heads(target_campaign))
    # Configuration-wide decided state: the non-default rows are few;
    # resolve each to its configuration key and union into the read.
    decided_states = {}
    decided_replaced = {}
    for row in (Dataset.objects.exclude(propagation='continue')
                .select_related('physics_tag', 'evgen_tag',
                                'background_tag')
                .order_by('composed_name', 'block_num', 'pk')
                .distinct('composed_name')):
        row_key = physics_config_key(row)['key']
        decided_states.setdefault(row_key, set()).add(row.propagation)
        if row.replaced_by:
            decided_replaced.setdefault(row_key, set()).add(row.replaced_by)
    # Adoption state is identity-level: one identity carries one working
    # task (composed-name-as-identity), and a multi-row identity's
    # sibling tasks remain output records. An identity is awaiting
    # adoption only while NO working task exists for it.
    target_working = set(
        ProdTask.objects.filter(campaign__name=target_campaign)
        .exclude(status='past_output')
        .values_list('dataset__composed_name', flat=True))
    awaiting_adoption = set(
        ProdTask.objects.filter(campaign__name=target_campaign,
                                status='past_output')
        .values_list('dataset__composed_name', flat=True)) - target_working
    # The source campaign's working tasks, one per edition (the first by
    # pk, as _source_task reads): the request context carriers.
    working = {}
    for task in (ProdTask.objects.filter(campaign__name=source_campaign)
                 .exclude(status='past_output')
                 .select_related('dataset', 'prod_config').order_by('pk')):
        working.setdefault(task.dataset.composed_name, task)
    source_with_context = set(working)

    target_names = {d.composed_name
                    for g in target_groups.values()
                    for d, _ in g['editions']}
    # A source edition whose working task has recorded outputs delivered:
    # the last successful edition is the newest of those.
    delivered = {name for name, task in working.items() if task.outputs}
    release = first_release(target_campaign)
    release_simu, release_reco = _release_stage_tags(release)
    config_names = set(ProdConfig.objects.values_list('name', flat=True))

    plan = {'source_campaign': source_campaign,
            'target_campaign': target_campaign,
            'release': release,
            'stage_tags': [t.tag_label for t in (release_simu, release_reco)
                           if t is not None],
            'merge': [], 'aligned': [], 'mint': [], 'no_context': [],
            'name_collision': [], 'hold': [], 'final': [],
            'undecided': [],
            'unresolved': [], 'conflict': [], 'target_only': []}

    for key, group in source_groups.items():
        editions = group['editions']
        item = {
            'pc': key,
            'source_editions': [d.composed_name for d, _ in editions],
        }
        if not all(detail['resolved'] for _, detail in editions):
            plan['unresolved'].append(item)
            continue
        decided = ({d.propagation for d, _ in editions}
                   | decided_states.get(key, set())) - {'continue'}
        disposition, detail = instancing_disposition(
            decided, _plan_entries(campaign_plan, editions),
            plan_governs=plan_governs)
        if detail['by_plan']:
            item['by_plan'] = True
        if disposition == 'conflict':
            item['dispositions'] = detail['dispositions']
            plan['conflict'].append(item)
            continue
        if disposition == 'undecided':
            plan['undecided'].append(item)
            continue
        if detail.get('entry'):
            item['plan'] = {
                'target_events': detail['entry'].get('target_events'),
                'priority': detail['entry'].get('priority')}
        if disposition == 'hold':
            plan['hold'].append(item)
            continue
        if disposition == 'final':
            replaced = sorted({d.replaced_by for d, _ in editions
                               if d.replaced_by}
                              | decided_replaced.get(key, set()))
            if replaced:
                item['replaced_by'] = replaced
            plan['final'].append(item)
            continue
        # The successor is made from the newest produced edition with a
        # working task, never from a generator-stage record (s0.r0),
        # whose tags name no simulation or reconstruction.
        source = _source_edition(editions, source_with_context, delivered)
        has_context = source is not None
        if source is not None:
            item['source_edition'] = source.composed_name
        if key in target_groups:
            names = [d.composed_name
                     for d, _ in target_groups[key]['editions']]
            item['target_editions'] = names
            if not any(name in awaiting_adoption for name in names):
                plan['aligned'].append(item)
            elif has_context:
                plan['merge'].append(item)
            else:
                plan['no_context'].append(item)
        elif has_context:
            # The name the edition will carry, when the release's stage
            # tags exist; before they do no edition can collide with it.
            expected = (_minted_name(source, release, release_simu, release_reco)
                        if release_simu and release_reco else None)
            if expected and expected in target_names:
                item['collides_with'] = expected
                plan['name_collision'].append(item)
            else:
                name = release_prodconfig_name(
                    working[source.composed_name].prod_config, release)
                item['prod_config'] = name
                if name not in config_names:
                    item['prod_config_new'] = True
                plan['mint'].append(item)
        else:
            plan['no_context'].append(item)

    for key, group in target_groups.items():
        if key not in source_groups:
            plan['target_only'].append({
                'pc': key,
                'target_editions': [d.composed_name
                                    for d, _ in group['editions']],
            })

    plan['summary'] = {cls: len(plan[cls]) for cls in
                       ('merge', 'aligned', 'mint', 'no_context',
                        'name_collision', 'hold', 'final', 'undecided',
                        'unresolved', 'conflict', 'target_only')}
    return plan


def _minted_name(source_head, release, simu, reco):
    """The name a minted target edition would carry — the builder run
    over the source head's physics, generator, background and sample
    with the target release and its stage tags (transient instance;
    build_dataset_name stays the single authority)."""
    return Dataset(
        scope=source_head.scope,
        detector_version=release,
        detector_config=source_head.detector_config,
        physics_tag=source_head.physics_tag,
        evgen_tag=source_head.evgen_tag,
        simu_tag=simu,
        reco_tag=reco,
        background_tag=source_head.background_tag,
        sample_name=source_head.sample_name,
    ).build_dataset_name()


def _source_task(dataset):
    """The source edition's working task (request context carrier)."""
    return (ProdTask.objects.filter(dataset__composed_name=dataset)
            .exclude(status='past_output')
            .select_related('prod_config').order_by('pk').first())


def _source_task_for(item):
    """The working task of the edition the plan chose as the source
    (``source_edition``): the configuration's newest produced edition,
    never a generator-stage record."""
    name = item.get('source_edition')
    return _source_task(name) if name else None


def _carry_context(source_task, target_task):
    """Attach the source task's request context to the target task,
    preserving the target's own outputs record."""
    for field in _CARRY_FIELDS:
        setattr(target_task, field, getattr(source_task, field))
    overrides = dict(target_task.overrides or {})
    csv_block = (source_task.overrides or {}).get('csv_import')
    if csv_block:
        overrides['csv_import'] = csv_block
    target_task.overrides = overrides


def _apply_plan_priority(item, task):
    """An included plan row's priority becomes the task's own, so the
    priority carried from the source campaign does not shadow it."""
    from .commands import PRIORITY_LEVELS

    priority = (item.get('plan') or {}).get('priority')
    if priority in PRIORITY_LEVELS:
        task.priority = priority


def execute_campaign_instancing(source_campaign, target_campaign, *,
                                created_by=''):
    """Execute the instancing plan: populate the target campaign's
    working catalog from the source campaign (CAMPAIGN_CONTINUUM.md).

    The plan is recomputed at execution — a reviewed plan that has gone
    stale is never blindly applied. Per class:

    - **merge**: the ingested target edition's task becomes a working
      task — renamed to its composed name (composed-name-as-identity;
      the legacy name keeps resolving), status ``submitted`` (adopted
      production, already producing), the source task's request context
      attached, its recorded outputs preserved.
    - **mint**: a new target edition — Dataset named by the builder at
      the target campaign's first release with that release's stage tags
      (found or minted once per run), physics, generator, background and
      sample carried from the item's ``source_edition``, the target
      campaign bound; its task takes the release's counterpart of the
      source task's production configuration (``release_prodconfig``),
      and an item whose counterpart cannot be made (the release's image
      is not published) is not minted and is reported as an error and a ``draft`` task carrying the request
      context: planned, not yet produced.
    - hold / final / undecided / unresolved / conflict / target_only:
      untouched, counted.

    An item the target campaign's plan includes takes the plan row's
    priority on its task, and its target as the edition's included
    expected events when the edition has none (a minted edition never
    has; an adopted one keeps a target already set on it).

    Idempotent by construction: a re-run classifies a previously minted
    edition as aligned (it has its draft task) and leaves it alone. The
    plan is therefore applied where instancing creates or adopts, once: a
    row applied or changed after its edition exists does not reach that
    edition or its task, and a retire or defer does not remove them. One
    ``campaign_instancing`` action-stream event per run.
    """
    from monitor_app.epicprod_logging import log_epicprod_action

    plan = plan_campaign_instancing(source_campaign, target_campaign)
    # The batch-derived next campaign may have no row until its first
    # population; created here it enters as lifecycle 'future' (the
    # model default) and the normal rotation takes over from there.
    target, _created = Campaign.objects.get_or_create(
        name=target_campaign,
        defaults={'created_by': created_by or 'instancing'})
    merged, minted, skipped_no_task, errors = [], [], [], []
    targets = {}  # edition name -> the plan row's target events
    targets_set = []

    with transaction.atomic():
        for item in plan['merge']:
            source_task = _source_task_for(item)
            if source_task is None:
                skipped_no_task.append(item.get('source_edition')
                                       or item['source_editions'][0])
                continue
            for name in item['target_editions']:
                # One working task per identity: adopt the first output
                # record; a multi-row identity's siblings remain output
                # records, and an identity already carrying a working
                # task is never re-adopted (rename would collide).
                if ProdTask.objects.filter(dataset__composed_name=name)\
                        .exclude(status='past_output').exists():
                    continue
                task = (ProdTask.objects
                        .filter(dataset__composed_name=name,
                                status='past_output')
                        .order_by('pk').first())
                if task is None:
                    skipped_no_task.append(name)
                    continue
                _carry_context(source_task, task)
                _apply_plan_priority(item, task)
                task.name = name
                task.status = 'submitted'
                task.save()
                merged.append(name)
                target_events = (item.get('plan') or {}).get('target_events')
                if target_events is not None and not Dataset.objects.filter(
                        composed_name=name,
                        expected_events__isnull=False).exists():
                    targets[name] = target_events

        release = plan['release']
        simu = reco = None
        if plan['mint']:
            from .services import campaign_stage_tags
            simu, reco = campaign_stage_tags(
                release, created_by=created_by or 'campaign_instancing')
        configs = {}  # source configuration pk -> the release's counterpart
        for item in plan['mint']:
            source_head = (Dataset.objects
                           .filter(composed_name=item.get('source_edition')
                                   or item['source_editions'][0])
                           .order_by('block_num', 'pk')
                           .select_related().first())
            source_task = _source_task_for(item)
            if source_head is None or source_task is None:
                skipped_no_task.append(item.get('source_edition')
                                       or item['source_editions'][0])
                continue
            # The release's counterpart of the configuration the last
            # successful edition ran with; refused before anything of
            # this item is written.
            source_config = source_task.prod_config
            if source_config.pk not in configs:
                try:
                    with transaction.atomic():
                        configs[source_config.pk] = release_prodconfig(
                            source_config, release, created_by=created_by)
                except Exception as e:                        # noqa: BLE001
                    configs[source_config.pk] = e
            config = configs[source_config.pk]
            if isinstance(config, Exception):
                errors.append(f'{source_head.composed_name}: {config}')
                continue
            edition = Dataset(
                scope=source_head.scope,
                detector_version=release,
                detector_config=source_head.detector_config,
                campaign=target,
                physics_tag=source_head.physics_tag,
                evgen_tag=source_head.evgen_tag,
                simu_tag=simu,
                reco_tag=reco,
                background_tag=source_head.background_tag,
                sample_name=source_head.sample_name,
                propagation='continue',
                blocks=1, block_num=1,
                metadata={'source': {'kind': 'campaign_instancing',
                                     'location': source_head.composed_name}},
                created_by=created_by or 'campaign_instancing',
            )
            name = edition.build_dataset_name()
            edition.dataset_name = name
            edition.composed_name = name
            edition.did = f'{edition.scope}:{name}.b1'
            # Its own savepoint: one edition the database refuses (a name
            # already taken) leaves the rest of the run intact.
            try:
                with transaction.atomic():
                    edition.save()
                    task = ProdTask(
                        name=name, status='draft', dataset=edition,
                        campaign=target, overrides={},
                        created_by=created_by or 'campaign_instancing',
                    )
                    _carry_context(source_task, task)
                    task.prod_config = config
                    _apply_plan_priority(item, task)
                    task.save()
            except Exception as e:                            # noqa: BLE001
                errors.append(f'{name}: {e}')
                continue
            minted.append(name)
            target_events = (item.get('plan') or {}).get('target_events')
            if target_events is not None:
                targets[name] = target_events

        if targets:
            from .services import dataset_expected_events_set
            targets_set = dataset_expected_events_set(
                [{'name': name, 'expected_events': value,
                  'source': 'included'}
                 for name, value in sorted(targets.items())],
                f'{target_campaign} campaign plan target, set at instancing',
                changed_by=created_by)['changed']

    summary = {**plan['summary'], 'merged_tasks': len(merged),
               'minted_editions': len(minted),
               'plan_targets_set': len(targets_set),
               'skipped_no_task': len(skipped_no_task),
               'errors': len(errors)}
    log_epicprod_action(
        'web', 'campaign_instancing',
        subject_type='campaign', subject_key=target_campaign,
        username=created_by,
        sublevel='high', live_default=True,
        outcome='ok' if not errors else 'error',
        reason='; '.join(errors[:5]),
        message=(f'campaign instancing {source_campaign} -> '
                 f'{target_campaign}: {len(minted)} edition(s) minted, '
                 f'{len(merged)} task(s) adopted; '
                 f"{plan['summary']['hold']} held, "
                 f"{plan['summary']['final']} final, "
                 f"{plan['summary']['undecided']} awaiting a plan "
                 f'decision, '
                 f"{plan['summary']['unresolved']} unresolved left to "
                 f'curation'),
        **summary,
    )
    return {'merged': merged, 'minted': minted,
            'skipped_no_task': skipped_no_task, 'errors': errors,
            'summary': summary}
