"""Campaign instancing: the continuum's forward mechanism
(CAMPAIGN_CONTINUUM.md).

Instancing carries a campaign's physics forward: group the source
campaign's editions by physics configuration, apply each configuration's
disposition, and mint the target campaign's editions — merging onto
editions the ingest has already observed, never duplicating.

A minted edition is the target campaign's own: its version segment is
the campaign's first release (26.12 -> 26.12.0), or the one its tasks are
at once it has been populated, its simulation and
reconstruction tags are that release's pair (found or minted by
``services.campaign_stage_tags``), and its task's production
configuration is the release's counterpart of the one the configuration's
last successful source edition ran with (``release_prodconfig``). Nothing
names a campaign or release in the code, so each future campaign is
populated the same way; the operator can name a later release of the
campaign when its first was never published. The plan is read-only and
runs on every load of the catalog tab; execution takes the target
campaign's lock, so one population runs at a time.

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
        .select_related('physics_tag', 'evgen_tag', 'simu_tag', 'reco_tag',
                        'background_tag', 'campaign', 'physics_config')
        .order_by('composed_name', 'block_num', 'pk')
        .distinct('composed_name'))


def _is_generator_stage(dataset):
    """An EVGEN-stage record: the registered generator sample of a
    configuration, wearing the zero simu tag ``s0``, not an edition that
    was simulated. It names no simulation or reconstruction, is never
    the edition a successor is copied from, and in the target campaign
    does not stand for an edition already made.

    The tag is the test, not the stage word: a request row submitted in
    place is rebound to its release's tags and keeps ``stage`` evgen in
    its metadata, and it is a produced edition."""
    return dataset.simu_tag.tag_number == 0


def _release_order(dataset):
    """An edition's release in numeric order: 26.07.10 after 26.07.3."""
    return tuple(int(t) for t in re.findall(r'\d+', dataset.detector_version or ''))


def _source_edition(editions, working, withdrawn=frozenset()):
    """The edition a configuration's successor is made from: its last
    successful edition. ``working`` maps an edition's name to its
    working task; ``withdrawn`` is the source campaign's withdrawn
    (test-only) releases.

    Candidates are the produced editions with a working task. Left out:
    generator-stage records, trials (``metadata['trial']``: a trial
    proves a configuration and counts toward no physics) and editions of
    a withdrawn release. Among the candidates, in order:

    1. one whose task has recorded outputs and did not fail (delivered);
    2. one whose task was submitted (neither a draft nor failed);
    3. any other;

    and within a rank the newest release. None when there is no
    candidate: curation supplies the context."""
    def rank(dataset):
        task = working[dataset.composed_name]
        failed = task.status == 'failed'
        return (bool(task.outputs) and not failed,
                task.status != 'draft' and not failed,
                _release_order(dataset), dataset.composed_name)

    produced = [d for d, _ in editions
                if d.composed_name in working
                and not _is_generator_stage(d)
                and 'trial' not in (d.metadata or {})
                and d.detector_version not in withdrawn]
    return max(produced, key=rank) if produced else None


_FAMILY_RE = re.compile(r'^\d+\.\d+$')
_RELEASE_RE = re.compile(r'^\d+\.\d+\.\d+$')
# A release named inside a longer string (an image path, a tag).
_RELEASE_IN_RE = re.compile(r'(?<![\d.])(\d+\.\d+\.\d+)(?![\d.])')


def first_release(campaign_name):
    """The release a campaign is first populated at: its ``.0``
    (26.12 -> 26.12.0). A name that already carries a patch level is the
    release itself (26.06.0); any other name is returned as it is."""
    name = str(campaign_name or '').strip()
    return f'{name}.0' if _FAMILY_RE.match(name) else name


def approved_without_edition(campaign_name):
    """The labels of a campaign's applied include rows whose configuration
    has no edition in it yet: what an instancing run is still to create."""
    from .services import campaign_plan_get

    include = {pc for pc, entry in (campaign_plan_get(campaign_name) or {}).items()
               if entry.get('disposition') == 'include'}
    made = set(Dataset.objects.filter(
        campaign__name=campaign_name, physics_config__label__in=include)
        .values_list('physics_config__label', flat=True))
    return sorted(include - made)


def working_release(campaign_name):
    """The newest release a campaign's own tasks are at, withdrawn ones
    aside; '' before it has any."""
    from .services import campaign_withdrawn_editions

    withdrawn = campaign_withdrawn_editions(campaign_name)
    releases = {v for v in ProdTask.objects.filter(campaign__name=campaign_name)
                .exclude(status='past_output')
                .values_list('dataset__detector_version', flat=True)
                if _RELEASE_RE.match(v or '') and v not in withdrawn}
    return max(releases, key=lambda v: tuple(map(int, v.split('.'))), default='')


def instancing_release(target_campaign, release=None):
    """The release an instancing run mints at: ``release`` when the
    operator names one (a campaign whose ``.0`` was never published is
    populated at its first usable patch), else the one the campaign's
    tasks are at, else the campaign's first release. A named release
    must be a release of the campaign."""
    from .name_tokens import campaign_family
    from .services import ServiceError

    release = (str(release or '').strip() or working_release(target_campaign)
               or first_release(target_campaign))
    if (not _RELEASE_RE.match(release)
            or campaign_family(release) != campaign_family(target_campaign)):
        raise ServiceError(
            f'{release!r} is not a release of campaign {target_campaign}')
    return release


def _config_release(config):
    """The release a production configuration runs, read from its image
    tag and its container image (submission uses the image first, the
    tag when there is none). '' for a configuration that names no
    release (the placeholder, nightly). ServiceError when the two name
    different releases: nothing can say which one a counterpart is of."""
    from .services import ServiceError

    named = set(_RELEASE_IN_RE.findall(config.jug_xl_tag or ''))
    named |= set(_RELEASE_IN_RE.findall(config.container_image or ''))
    if len(named) > 1:
        raise ServiceError(
            f'configuration {config.name!r} names more than one release '
            f'({", ".join(sorted(named))}) in its image tag and container image')
    return named.pop() if named else ''


def _swap_release(value, old, new):
    """``value`` with every whole occurrence of release ``old`` replaced
    by ``new``, through strings, lists and dicts (26.07.1 inside
    26.07.10 is left alone)."""
    if isinstance(value, str):
        return re.sub(rf'(?<![\d.]){re.escape(old)}(?![\d.])', new, value)
    if isinstance(value, list):
        return [_swap_release(v, old, new) for v in value]
    if isinstance(value, dict):
        return {k: _swap_release(v, old, new) for k, v in value.items()}
    return value


# A configuration's bookkeeping, not its settings.
_CONFIG_BOOKKEEPING = ('id', 'name', 'description', 'created_by',
                       'created_at', 'updated_at')


def _counterpart_values(config, old, release):
    """The settings ``config``'s counterpart for ``release`` takes: every
    setting of the configuration, with the release replaced wherever it
    is named (image tag, container image, and any other field or
    ``data`` value that carries it)."""
    return {field.name: _swap_release(getattr(config, field.name), old, release)
            for field in ProdConfig._meta.concrete_fields
            if field.name not in _CONFIG_BOOKKEEPING}


def _same_settings(config, values):
    return all(getattr(config, name) == value for name, value in values.items())


def resolve_release_prodconfig(config, release, by_name):
    """What ``config``'s counterpart for ``release`` is, writing nothing:
    ``(existing configuration, None)`` or ``(None, {name, values,
    description})`` for one to create. ``by_name`` maps configuration
    names to configurations.

    The counterpart is the configuration the last successful edition ran
    with, at the new release: same settings, the release replaced. Its
    name is the source's with the release replaced (``26.07.3 Standard
    Production - 500 Events Per Job`` -> ``26.12.0 Standard Production -
    500 Events Per Job``), or the release put in front when the name
    does not carry it. A configuration that names no release, or
    already runs ``release``, is its own counterpart.

    A name is never trusted alone. An existing configuration of that
    name is the counterpart only when its settings are the ones the
    source gives; two sources that differ (26.07.1 and 26.07.3 Particle
    Gun; the template-made Standard Production) would otherwise share
    whichever was made first. A differing one is left as it is and the
    counterpart is named after its source, ``<name> - as <old
    release>``. ServiceError when that name too is held by different
    settings, or the configuration's release cannot be read."""
    from .services import ServiceError

    old = _config_release(config)
    if not old or old == release:
        return config, None
    values = _counterpart_values(config, old, release)
    name = _swap_release(config.name, old, release)
    if name == config.name:
        name = f'{release} {config.name}'
    for candidate in (name, f'{name} - as {old}'):
        existing = by_name.get(candidate)
        if existing is None:
            return None, {
                'name': candidate, 'values': values,
                'description': (f'{release} form of {config.name!r}, made at '
                                f'campaign instancing. '
                                + (config.description or '')).strip()}
        if _same_settings(existing, values):
            return existing, None
    raise ServiceError(
        f'no production configuration for {config.name!r} at {release}: '
        f'{name!r} and its "- as {old}" form both exist with other settings')


def release_prodconfig(config, release, *, created_by='', by_name=None):
    """``config``'s counterpart for ``release``, found or created
    (``resolve_release_prodconfig``): ``(configuration, created)``.

    A configuration naming an absent image would fail every job at
    container start, so, as for the standard configuration
    (``services.standard_prodconfig_create``), a counterpart is created
    only when the release's image is published; otherwise ServiceError."""
    from .services import ServiceError, standard_prodconfig_image_present

    if by_name is None:
        by_name = {c.name: c for c in ProdConfig.objects.all()}
    existing, create = resolve_release_prodconfig(config, release, by_name)
    if existing is not None:
        return existing, False
    if not standard_prodconfig_image_present(release):
        raise ServiceError(
            f'no production configuration {create["name"]!r}: the {release} '
            f'container image is not on CVMFS')
    made = ProdConfig.objects.create(
        name=create['name'], description=create['description'],
        created_by=created_by or 'campaign_instancing', **create['values'])
    by_name[made.name] = made
    return made, True


def _chosen_labels(configs):
    """The operator's physics configurations as labels: ``pc6849`` or
    ``6849``, case and spaces ignored. None or empty chooses all."""
    if not configs:
        return None
    labels = set()
    for c in configs:
        c = str(c).strip().lower()
        if c:
            labels.add(c if c.startswith('pc') else f'pc{c}')
    return labels or None


def _group_labels(group):
    """The physics configuration labels a group's editions carry."""
    return {d.physics_config.label for d, _ in group['editions']
            if d.physics_config_id}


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


def plan_campaign_instancing(source_campaign, target_campaign, release=None,
                             configs=None):
    """The instancing plan from source to target campaign.

    Classes, each item carrying its configuration key and edition names:

    - ``merge``  — continuing configuration whose target edition the
      ingest already observed and whose task still awaits adoption: the
      working context attaches to the existing edition.
    - ``aligned`` — continuing configuration whose target edition exists
      with a working task already: instancing has nothing to do. A
      generator-stage record in the target (a sample registered for the
      new campaign) is not such an edition.
    - ``mint``   — continuing configuration with no target edition yet:
      a new edition is created, at the run's release (``release``: the
      campaign's first, or the one named) with that release's stage
      tags, modelled on the item's ``source_edition``; the item names
      the production configuration its task will take (``prod_config``,
      with ``prod_config_new`` when execution will create it), or why
      none can be made (``prod_config_problem``: execution reports it
      and does not mint), and ``full_only`` when the source was not
      reconstructed and the edition keeps r0. The plan's
      ``image_present`` says whether the release's image is published;
      execution mints nothing while it is not.
    - ``hold``   — held in the catalog, no target production: decided
      on an edition, or deferred by the target campaign's plan.
    - ``final``  — produced its last campaign, decided on an edition or
      retired by the target campaign's plan; ``replaced_by`` carried
      when a successor is designated.
    - ``no_context`` — continuing configuration with no source edition
      to model a successor on (``_source_edition``: a produced edition
      with a working task; generator-stage records, trials and withdrawn
      releases do not count); instancing cannot act, curation supplies
      the context.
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

    ``configs`` narrows the plan to the named physics configurations
    (labels, e.g. ``['pc6706', '6783']``): every other configuration, in
    source and target, is left out of the plan, so execution neither
    creates nor counts it; a named configuration with no edition in the
    source campaign is listed under ``not_in_source``. The plan's
    dispositions still apply to the named ones: naming a configuration
    the target's plan retires, defers or has not decided creates
    nothing for it. Editions are grouped over the whole campaign first,
    so the narrowing never changes how a configuration resolves.
    """
    from .services import (campaign_plan_get, campaign_stage_tags,
                           campaign_withdrawn_editions,
                           standard_prodconfig_image_present)

    release = instancing_release(target_campaign, release)
    campaign_plan = campaign_plan_get(target_campaign)
    plan_governs = _plan_governs(target_campaign, campaign_plan)
    source_groups = group_editions(_campaign_heads(source_campaign))
    target_groups = group_editions(_campaign_heads(target_campaign))
    # Every target edition's name, whichever configurations are named:
    # a minted name must not collide with any of them.
    target_names = {d.composed_name
                    for g in target_groups.values()
                    for d, _ in g['editions']}
    chosen = _chosen_labels(configs)
    not_in_source = []
    if chosen is not None:
        source_groups = {k: g for k, g in source_groups.items()
                         if _group_labels(g) & chosen}
        found = set().union(*map(_group_labels, source_groups.values()))
        not_in_source = sorted(chosen - found)
        target_groups = {k: g for k, g in target_groups.items()
                         if k in source_groups or _group_labels(g) & chosen}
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
    # pk, as _source_task reads): the request context carriers. Only the
    # columns the plan reads: this runs on every load of the catalog tab.
    working = {}
    for task in (ProdTask.objects.filter(campaign__name=source_campaign)
                 .exclude(status='past_output')
                 .select_related('dataset')
                 .only('status', 'overrides', 'prod_config_id',
                       'dataset__composed_name').order_by('pk')):
        working.setdefault(task.dataset.composed_name, task)
    withdrawn = set(campaign_withdrawn_editions(source_campaign))

    # The release's stage tags when they exist (the plan writes nothing;
    # execution finds or mints them), whether its image is published, and
    # every configuration by name and pk for the counterparts.
    release_simu, release_reco = campaign_stage_tags(release, mint=False)
    image_present = standard_prodconfig_image_present(release)
    configs = list(ProdConfig.objects.all())
    config_by_name = {c.name: c for c in configs}
    config_by_pk = {c.pk: c for c in configs}
    counterparts = {}  # source configuration pk -> (name, new, problem)

    def counterpart(config_pk):
        if config_pk not in counterparts:
            try:
                existing, create = resolve_release_prodconfig(
                    config_by_pk[config_pk], release, config_by_name)
                counterparts[config_pk] = (
                    (existing.name, False, '') if existing is not None
                    else (create['name'], True, ''))
            except Exception as e:                            # noqa: BLE001
                counterparts[config_pk] = ('', False, str(e))
        return counterparts[config_pk]

    plan = {'source_campaign': source_campaign,
            'target_campaign': target_campaign,
            'release': release,
            'configs': sorted(chosen) if chosen else [],
            'not_in_source': not_in_source,
            'image_present': image_present,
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
            'labels': sorted(_group_labels(group)),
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
        # The successor is made from the configuration's last successful
        # edition, never from a generator-stage record (s0.r0), whose
        # tags name no simulation or reconstruction.
        source = _source_edition(editions, working, withdrawn)
        has_context = source is not None
        if source is not None:
            item['source_edition'] = source.composed_name
        # The target editions that stand for the configuration: a
        # generator-stage record there (a sample registered for the new
        # campaign) is not an edition already made.
        names = [d.composed_name
                 for d, _ in target_groups.get(key, {'editions': ()})['editions']
                 if not _is_generator_stage(d)]
        if names:
            item['target_editions'] = names
            if not any(name in awaiting_adoption for name in names):
                plan['aligned'].append(item)
            elif has_context:
                plan['merge'].append(item)
            else:
                plan['no_context'].append(item)
        elif has_context:
            # A source that was simulated and not reconstructed (r0)
            # stays so: the release's simulation tag, and r0.
            full_only = source.reco_tag.tag_number == 0
            if full_only:
                item['full_only'] = True
            reco = source.reco_tag if full_only else release_reco
            # The name the edition will carry, when the release's stage
            # tags exist; before they do no edition can collide with it.
            expected = (_minted_name(source, release, release_simu, reco)
                        if release_simu and reco else None)
            if expected and expected in target_names:
                item['collides_with'] = expected
                plan['name_collision'].append(item)
            else:
                name, new, problem = counterpart(
                    working[source.composed_name].prod_config_id)
                if problem:
                    item['prod_config_problem'] = problem
                else:
                    item['prod_config'] = name
                    if new:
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
                                created_by='', release=None,
                                configs=None):
    """Execute the instancing plan: populate the target campaign's
    working catalog from the source campaign (CAMPAIGN_CONTINUUM.md).

    One run at a time per target campaign: the run takes the campaign
    row's lock and computes the plan under it, so a second press waits,
    then sees what the first made and classes it aligned. The plan is
    recomputed at execution — a reviewed plan that has gone stale is
    never blindly applied. Per class:

    - **merge**: the ingested target edition's task becomes a working
      task — renamed to its composed name (composed-name-as-identity;
      the legacy name keeps resolving), status ``submitted`` (adopted
      production, already producing), the source task's request context
      attached, its recorded outputs preserved. Its production
      configuration is the counterpart, for the adopted edition's own
      release, of the source task's, when that counterpart exists or
      can be made; otherwise the source task's is kept and the edition
      is listed under ``config_kept``.
    - **mint**: a new target edition — Dataset named by the builder at
      the run's release (``instancing_release``: the one the campaign's
      tasks are at, its first, or the one the operator names) with that release's stage tags,
      found or minted once per run; a source that was not reconstructed
      (r0) stays r0. Physics, generator, background and sample are
      carried from the item's ``source_edition``, the target campaign
      bound, and a ``draft`` task carries the request context: planned,
      not yet produced. The task takes the release's counterpart of the
      source task's production configuration (``release_prodconfig``).
      An item whose counterpart cannot be made is not minted and is
      reported as an error.
    - hold / final / undecided / unresolved / conflict / target_only:
      untouched, counted.

    Nothing is minted, and no stage tag is made, while the release's
    container image is not published: every job of such an edition
    would fail at container start.

    An item the target campaign's plan includes takes the plan row's
    priority on its task, and its target as the edition's included
    expected events when the edition has none (a minted edition never
    has; an adopted one keeps a target already set on it).

    Idempotent by construction: a re-run classifies a previously minted
    edition as aligned (it has its draft task) and leaves it alone. The
    plan is therefore applied where instancing creates or adopts, once: a
    row applied or changed after its edition exists does not reach that
    edition or its task, and a retire or defer does not remove them. One
    ``campaign_instancing`` action-stream event per run, naming the stage
    tags and production configurations the run created.
    """
    from monitor_app.epicprod_logging import log_epicprod_action

    from .services import campaign_stage_tags

    merged, minted, skipped_no_task, errors = [], [], [], []
    config_kept, created_tags, created_configs = [], [], []
    targets = {}  # edition name -> the plan row's target events
    targets_set = []
    creator = created_by or 'campaign_instancing'

    with transaction.atomic():
        # The batch-derived next campaign may have no row until its first
        # population; created here it enters as lifecycle 'future' (the
        # model default) and the normal rotation takes over from there.
        Campaign.objects.get_or_create(
            name=target_campaign,
            defaults={'created_by': created_by or 'instancing'})
        # One populate at a time: a concurrent run waits here and then
        # plans against what this one committed.
        target = (Campaign.objects.select_for_update()
                  .get(name=target_campaign))
        plan = plan_campaign_instancing(source_campaign, target_campaign,
                                        release=release, configs=configs)
        release = plan['release']
        by_name = {c.name: c for c in ProdConfig.objects.all()}
        configs = {}  # (source configuration pk, release) -> counterpart

        def counterpart(source_config, for_release):
            """The release's counterpart of ``source_config``, or the
            exception that refused it; made at most once per run."""
            key = (source_config.pk, for_release)
            if key not in configs:
                try:
                    with transaction.atomic():
                        config, created = release_prodconfig(
                            source_config, for_release,
                            created_by=created_by, by_name=by_name)
                    if created:
                        created_configs.append(config.name)
                    configs[key] = config
                except Exception as e:                        # noqa: BLE001
                    configs[key] = e
            return configs[key]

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
                        .select_related('dataset').order_by('pk').first())
                if task is None:
                    skipped_no_task.append(name)
                    continue
                _carry_context(source_task, task)
                # The adopted edition ran its own release: its task takes
                # that release's form of the source's configuration, so a
                # rerun does not pair the old image with the new geometry.
                edition_release = task.dataset.detector_version or ''
                if _RELEASE_RE.match(edition_release):
                    config = counterpart(source_task.prod_config, edition_release)
                    if isinstance(config, Exception):
                        config_kept.append(name)
                    else:
                        task.prod_config = config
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

        simu = reco = None
        mint_items = plan['mint']
        if mint_items and not plan['image_present']:
            # Checked once, before anything is written: no tags, no
            # configurations and no editions for an unpublished release.
            errors.append(
                f'nothing minted: the {release} container image is not on '
                f'CVMFS ({len(mint_items)} configuration(s) wait for it)')
            mint_items = []
        if mint_items:
            before = campaign_stage_tags(release, mint=False)
            simu, reco = campaign_stage_tags(release, created_by=creator)
            created_tags = [tag.tag_label for tag, had in
                            zip((simu, reco), before) if had is None]
        for item in mint_items:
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
            config = counterpart(source_task.prod_config, release)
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
                # simulated and not reconstructed stays so
                reco_tag=(source_head.reco_tag
                          if source_head.reco_tag.tag_number == 0 else reco),
                background_tag=source_head.background_tag,
                sample_name=source_head.sample_name,
                propagation='continue',
                blocks=1, block_num=1,
                metadata={'source': {'kind': 'campaign_instancing',
                                     'location': source_head.composed_name}},
                created_by=creator,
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
                        campaign=target, overrides={}, created_by=creator,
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
               'release': release,
               'configs': ', '.join(plan['configs']),
               'created_stage_tags': ', '.join(created_tags),
               'created_prod_configs': ', '.join(created_configs),
               'config_kept': len(config_kept),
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
                 f'{target_campaign}'
                 + (f" ({len(plan['configs'])} named configuration(s))"
                    if plan['configs'] else '')
                 + f': {len(minted)} edition(s) minted, '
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
            'release': release, 'not_in_source': plan['not_in_source'],
            'classes': {label: (cls, item) for cls in
                        ('aligned', 'no_context', 'name_collision', 'hold', 'final',
                         'undecided', 'unresolved', 'conflict')
                        for item in plan[cls] for label in item['labels']},
            'created_stage_tags': created_tags,
            'created_prod_configs': created_configs,
            'config_kept': config_kept,
            'summary': summary}
