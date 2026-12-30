"""
PCS (Physics Configuration System) data models.

Tag lifecycle: draft (editable) → locked (immutable, usable in datasets).
Tag numbering: physics tags = category.digit * 1000 + N; e/s/r tags increment from 1 via PersistentState.
Datasets: composed from four tags (plus optional background), auto-named, with block management for Rucio's 100k file limit.
"""
from django.db import models, transaction
from django.core.validators import MinValueValidator, MaxValueValidator
from django.core.exceptions import ValidationError
from django.utils.functional import cached_property

from .name_tokens import (reserved_sample_token_description,
                          sample_name_reserved_collision, trial_name)
from .permanence import PermanentIdentity


#: The signal-free physics tag a standalone background sample names
#: (PCS_BACKGROUND_TAG.md, The no-signal physics tag).
NO_SIGNAL_PHYSICS_TAG = 'p6001'

TAG_STATUS_CHOICES = [
    ('draft', 'Draft'),
    ('locked', 'Locked'),
]


class PhysicsCategory(models.Model):
    """Physics area (e.g. DVCS=3, DIS=4). Digit determines tag number range."""
    digit = models.PositiveSmallIntegerField(
        primary_key=True,
        validators=[MinValueValidator(1), MaxValueValidator(9)],
        help_text="Single digit 1-9. Physics tag numbers = digit * 1000 + N."
    )
    name = models.CharField(max_length=100, unique=True)
    description = models.TextField(blank=True, default='')
    created_by = models.CharField(max_length=100)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = 'pcs_physics_category'
        ordering = ['digit']
        verbose_name_plural = 'physics categories'

    def __str__(self):
        return f"{self.digit}: {self.name}"


class PhysicsTag(PermanentIdentity):
    """Physics process tag (p3001, p3002...). Number = category.digit * 1000 + N."""
    tag_number = models.IntegerField(unique=True)
    tag_label = models.CharField(max_length=10, unique=True)
    category = models.ForeignKey(
        PhysicsCategory, on_delete=models.PROTECT, related_name='tags'
    )
    status = models.CharField(max_length=10, choices=TAG_STATUS_CHOICES, default='draft')
    description = models.TextField(blank=True, default='')
    parameters = models.JSONField(default=dict)
    created_by = models.CharField(max_length=100)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'pcs_physics_tag'
        ordering = ['tag_number']

    def __str__(self):
        return self.tag_label

    def save(self, *args, **kwargs):
        self.tag_label = f"p{self.tag_number}"
        super().save(*args, **kwargs)

    @classmethod
    def allocate_next(cls, category):
        """Atomically allocate the next tag number: category.digit * 1000 + global suffix."""
        suffix = _allocate_simple_tag('pcs_next_physics')
        return category.digit * 1000 + suffix


class EvgenTag(PermanentIdentity):
    """Event generation tag (e1, e2...). Number auto-incremented via PersistentState."""
    tag_number = models.IntegerField(unique=True)
    tag_label = models.CharField(max_length=10, unique=True)
    status = models.CharField(max_length=10, choices=TAG_STATUS_CHOICES, default='draft')
    description = models.TextField(blank=True, default='')
    parameters = models.JSONField(default=dict)
    created_by = models.CharField(max_length=100)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'pcs_evgen_tag'
        ordering = ['tag_number']

    def __str__(self):
        return self.tag_label

    def save(self, *args, **kwargs):
        self.tag_label = f"e{self.tag_number}"
        super().save(*args, **kwargs)

    @classmethod
    def allocate_next(cls):
        return _allocate_simple_tag('pcs_next_evgen')


class SimuTag(PermanentIdentity):
    """Simulation tag (s1, s2...). Number auto-incremented via PersistentState."""
    tag_number = models.IntegerField(unique=True)
    tag_label = models.CharField(max_length=10, unique=True)
    status = models.CharField(max_length=10, choices=TAG_STATUS_CHOICES, default='draft')
    description = models.TextField(blank=True, default='')
    parameters = models.JSONField(default=dict)
    created_by = models.CharField(max_length=100)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'pcs_simu_tag'
        ordering = ['tag_number']

    def __str__(self):
        return self.tag_label

    def save(self, *args, **kwargs):
        self.tag_label = f"s{self.tag_number}"
        super().save(*args, **kwargs)

    @classmethod
    def allocate_next(cls):
        return _allocate_simple_tag('pcs_next_simu')


class RecoTag(PermanentIdentity):
    """Reconstruction tag (r1, r2...). Number auto-incremented via PersistentState."""
    tag_number = models.IntegerField(unique=True)
    tag_label = models.CharField(max_length=10, unique=True)
    status = models.CharField(max_length=10, choices=TAG_STATUS_CHOICES, default='draft')
    description = models.TextField(blank=True, default='')
    parameters = models.JSONField(default=dict)
    created_by = models.CharField(max_length=100)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'pcs_reco_tag'
        ordering = ['tag_number']

    def __str__(self):
        return self.tag_label

    def save(self, *args, **kwargs):
        self.tag_label = f"r{self.tag_number}"
        super().save(*args, **kwargs)

    @classmethod
    def allocate_next(cls):
        return _allocate_simple_tag('pcs_next_reco')


class BackgroundTag(PermanentIdentity):
    """Background tag (k1, k2...). A named, versioned background configuration
    (beam-gas, synchrotron radiation, or overlay samples), independent of any
    physics signal. Number auto-incremented via PersistentState."""
    tag_number = models.IntegerField(unique=True)
    tag_label = models.CharField(max_length=10, unique=True)
    status = models.CharField(max_length=10, choices=TAG_STATUS_CHOICES, default='draft')
    description = models.TextField(blank=True, default='')
    parameters = models.JSONField(default=dict)
    created_by = models.CharField(max_length=100)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'pcs_background_tag'
        ordering = ['tag_number']

    def __str__(self):
        return self.tag_label

    def save(self, *args, **kwargs):
        self.tag_label = f"k{self.tag_number}"
        super().save(*args, **kwargs)

    @classmethod
    def allocate_next(cls):
        return _allocate_simple_tag('pcs_next_background')


class PhysicsConfig(PermanentIdentity):
    """The physics configuration — the campaign-invariant identity
    behind dataset editions (an edition is a physics configuration ×
    campaign) and the home of its associations.

    Identity is the physics tag + the semantic evgen identity
    (generator, version, radiative — not the e-tag label, which may
    differ across campaigns) + optional background tag + sample name.
    ``config_key`` is its canonical serialization, computed only by
    ``pcs.physics_config`` (the single authority). Rows are created and
    bound automatically as editions save; associations (``requestors``
    now, categorization lenses to follow) are set only through the
    ``pcs.services`` setters, with append-only history in metadata."""
    # The name: a minted short label in the house tag vocabulary
    # (pc1, pc2, ...), used in URLs, UI, and service calls. The
    # composition is always displayed beside it.
    label = models.CharField(max_length=16, unique=True)
    config_key = models.CharField(max_length=500, unique=True)
    physics_tag = models.ForeignKey(
        PhysicsTag, on_delete=models.PROTECT,
        related_name='physics_configs')
    background_tag = models.ForeignKey(
        BackgroundTag, on_delete=models.PROTECT,
        related_name='physics_configs', null=True, blank=True)
    sample_name = models.CharField(max_length=120, blank=True, default='')
    # Human-readable form of the semantic evgen identity segment.
    evgen_display = models.CharField(max_length=200, blank=True, default='')
    # Requesting groups (PWG/DSC labels), a small multi-membership list;
    # empty renders as Unassigned. JSONB queries use contains, never
    # exclude-on-missing-key.
    requestors = models.JSONField(default=list, blank=True)
    metadata = models.JSONField(default=dict, blank=True)
    created_by = models.CharField(max_length=100, blank=True, default='')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'pcs_physics_config'
        ordering = ['config_key']

    def __str__(self):
        return self.config_key

    @property
    def evgen_shown(self):
        """``evgen_display`` as shown (pcs.physics_config.evgen_shown)."""
        from .physics_config import evgen_shown
        return evgen_shown(self)

    @property
    def summary(self):
        """What this configuration is, in one line (pcs.physics_config.summary)."""
        from .physics_config import summary
        return summary(self)


class IdentityHistory(models.Model):
    """Database-written, append-only snapshots, including edition rebindings."""
    table_name = models.CharField(max_length=64)
    record_id = models.BigIntegerField()
    operation = models.CharField(max_length=16)
    before = models.JSONField(null=True)
    after = models.JSONField(null=True)
    changed_at = models.DateTimeField()
    database_user = models.CharField(max_length=100)
    actor = models.CharField(max_length=100, blank=True)
    reason = models.TextField(blank=True)

    class Meta:
        db_table = 'pcs_identity_history'
        ordering = ['id']
        indexes = [models.Index(fields=['table_name', 'record_id', 'id'],
                               name='pcs_identity_history_lookup')]

    def save(self, *args, **kwargs):
        raise ValidationError('Identity history is written only by database triggers.')

    def delete(self, *args, **kwargs):
        raise ValidationError('Identity history is permanent.')


class Dataset(models.Model):
    """
    Production dataset composed from four tags plus an optional background.

    Each row is one block. Block 1 always exists. The dataset_name ties
    blocks together. The DID format is '{scope}:{dataset_name}.b{N}'.
    Tags may be draft during alpha; reproducibility locking is enforced at
    submission prep, not at composition.
    """
    dataset_name = models.CharField(max_length=255)
    # The composed (tag-based) identity, stored and kept current on every save
    # (see save() / build_dataset_name). This is the canonical name used in URLs,
    # the API, and the PanDA taskName / Rucio DID; it is read directly and
    # indexed for resolution, never rebuilt from the tag FKs at read time. The
    # legacy ``dataset_name`` above (a csv_import.<hash> for imported rows) is
    # left untouched. Not unique: block rows (b1, b2, …) share a composed name.
    composed_name = models.CharField(max_length=255, db_index=True, blank=True, default='')
    scope = models.CharField(max_length=100, default='group.EIC')
    detector_version = models.CharField(max_length=50)
    detector_config = models.CharField(max_length=100)
    # Optional bookkeeping link to the production campaign that imported or owns
    # this row. It is not part of the dataset identity; detector_version is the
    # version segment because it describes the conditions of the produced data.
    campaign = models.ForeignKey('Campaign', on_delete=models.PROTECT,
                                 related_name='datasets', null=True, blank=True)
    physics_tag = models.ForeignKey(PhysicsTag, on_delete=models.PROTECT, related_name='datasets')
    evgen_tag = models.ForeignKey(EvgenTag, on_delete=models.PROTECT, related_name='datasets')
    simu_tag = models.ForeignKey(SimuTag, on_delete=models.PROTECT, related_name='datasets')
    reco_tag = models.ForeignKey(RecoTag, on_delete=models.PROTECT, related_name='datasets')
    background_tag = models.ForeignKey(
        BackgroundTag, on_delete=models.PROTECT, related_name='datasets',
        null=True, blank=True,
    )
    # The campaign-invariant identity this edition realizes (an edition
    # is a physics configuration × campaign). Bound automatically on
    # every save from the tag composition; pcs.physics_config is the
    # single authority for the key.
    physics_config = models.ForeignKey(
        PhysicsConfig, on_delete=models.PROTECT, related_name='editions',
        null=True, blank=True)
    # Sample-variant discriminator: the trailing identity segment that tells
    # apart datasets sharing one tag composition (e.g. the single-particle
    # angular range '130to177deg'). It is a production discriminator, not a
    # physics parameter, so it is not a tag; it composes into the dataset name
    # after the tag run. Empty when the tags alone are a unique identity.
    sample_name = models.CharField(max_length=120, blank=True, default='')
    # Cross-campaign propagation disposition of THIS campaign edition of the
    # sample. The composed identity is campaign-specific through its version
    # segment; the version-less tag composition + sample name is the family.
    # Consumed at next-campaign creation: 'continue' editions mint successor
    # editions, 'hold' stays in the catalog without next-campaign production,
    # 'final' produces this campaign and ends the family. Operators (or an
    # operator approving an AI proposal) flip states; ingest never does.
    PROPAGATION_CHOICES = [
        ('continue', 'continue'), ('hold', 'hold'), ('final', 'final'),
    ]
    propagation = models.CharField(
        max_length=16, choices=PROPAGATION_CHOICES, default='continue')
    # Composed name of the successor family when a retirement has a designated
    # replacement (campaign-level changes such as an energy migration). A name
    # reference, not an FK: the successor may not be materialized yet.
    replaced_by = models.CharField(max_length=255, blank=True, default='')
    # Campaign-included expected events for THIS edition — what the campaign
    # is set up to produce for the physics configuration
    # (CAMPAIGN_DELIVERY.md). Null = no target; readers fall back to the
    # linked request's nevents, then to an explicit no-target presentation.
    # Set only through dataset_expected_events_set (append-only history under
    # metadata['expected_events']); block rows mirror the head row, like
    # propagation.
    expected_events = models.BigIntegerField(null=True, blank=True)
    EXPECTED_EVENTS_SOURCES = [
        ('included', 'included'), ('requested', 'requested'),
        ('derived', 'derived'),
    ]
    expected_events_source = models.CharField(
        max_length=16, choices=EXPECTED_EVENTS_SOURCES, blank=True, default='')
    block_num = models.PositiveIntegerField(default=1)
    blocks = models.PositiveIntegerField(default=1)
    did = models.CharField(max_length=300, unique=True)
    file_count = models.IntegerField(default=0)
    data_size = models.BigIntegerField(default=0)
    description = models.TextField(blank=True, default='')
    metadata = models.JSONField(null=True, blank=True)
    created_by = models.CharField(max_length=100)
    created_at = models.DateTimeField(auto_now_add=True)

    EXTERNAL_SOURCE_KINDS = {'csv_manifest', 'path', 'url', 'rucio_did', 'file_list'}

    class Meta:
        db_table = 'pcs_dataset'
        ordering = ['-created_at']
        unique_together = [('dataset_name', 'block_num')]

    def __str__(self):
        return self.did

    def get_metadata(self):
        """Return metadata as a mutable dict, normalizing empty/null values."""
        return self.metadata if isinstance(self.metadata, dict) else {}

    def get_metadata_value(self, *path, default=None):
        data = self.get_metadata()
        for key in path:
            if not isinstance(data, dict) or key not in data:
                return default
            data = data[key]
        return data

    @property
    def stage(self):
        return self.get_metadata_value('stage', default='')

    @property
    def is_external(self):
        source_kind = self.source_kind
        if source_kind:
            return source_kind in self.EXTERNAL_SOURCE_KINDS
        return bool(self.get_metadata_value('external', default=False))

    @property
    def source_kind(self):
        return self.get_metadata_value('source', 'kind', default='')

    @property
    def source_location(self):
        return self.get_metadata_value('source', 'location', default='')

    @property
    def validation_status(self):
        return self.get_metadata_value('validation', 'status', default='')

    @classmethod
    def external_evgen_metadata(
        cls, source_location, source_kind='csv_manifest', **_ignored
    ):
        return {
            'stage': 'evgen',
            'source': {
                'kind': source_kind,
                'location': source_location,
            },
        }

    def clean(self):
        # Draft tags are allowed on datasets during alpha — composition stays
        # editable so ops can fix tag meaning. Reproducibility locking is
        # enforced at submission prep, not here; tightened as we commission.
        # Reserved-token rule (PCS.md §Composed-name suffixes): the sample
        # segment must not collide with optional tag or terminal suffix tokens
        # that anchor positional parsing.
        if sample_name_reserved_collision(self.sample_name):
            raise ValidationError(
                f"sample_name {self.sample_name!r} collides with a reserved "
                f"token ({reserved_sample_token_description()}).")

    def save(self, *args, **kwargs):
        if not self.dataset_name:
            self.dataset_name = self.build_dataset_name()
        if not self.did:
            self.did = f"{self.scope}:{self.dataset_name}.b{self.block_num}"
        # Recompute the stored composed identity on every save so it can never
        # drift from the tag composition, and is read directly at query time.
        self.composed_name = self.build_dataset_name()
        # Bind the campaign-invariant physics configuration the same way:
        # recomputed on every save, single authority in pcs.physics_config.
        from .physics_config import ensure_physics_config
        self.physics_config = ensure_physics_config(self)
        if len(self.dataset_name) > 255:
            raise ValidationError("Dataset name exceeds 255 characters.")
        self.full_clean()
        super().save(*args, **kwargs)

    def build_dataset_name(self):
        """Auto-name: {scope}.{detector_version}.{detector_config}.{p}.{e}.{s}.{r}[.{k}][.{sample_name}]

        The version segment is the detector version because it describes the data
        production conditions. Campaign is bookkeeping and must not move the
        dataset identity. The background segment is appended only when the
        dataset carries a background tag; the sample-variant segment only when
        the dataset carries a sample_name. The sample segment is taken verbatim
        and may contain periods (positional parse, see PCS.md §Sample Variants).
        """
        name = (
            f"{self.scope}.{self.detector_version}.{self.detector_config}"
            f".{self.physics_tag.tag_label}.{self.evgen_tag.tag_label}"
            f".{self.simu_tag.tag_label}.{self.reco_tag.tag_label}"
        )
        if self.background_tag_id:
            name = f"{name}.{self.background_tag.tag_label}"
        if self.sample_name:
            name = f"{name}.{self.sample_name}"
        # A trial of this configuration takes its own identity, the
        # logical trial suffix (docs/PCS.md, Trials). The trial number
        # lives in metadata, so the name is derived from it on every
        # save and the two can never disagree.
        trial = (self.metadata or {}).get('trial') if self.metadata else None
        if trial:
            name = trial_name(name, trial)
        return name

    @property
    def task_name(self):
        """Task name = dataset_name (without .bN block suffix)."""
        return self.dataset_name

    # composed_name is a stored, indexed column (see the field definition and
    # save()), not a derived property — it is read directly. build_dataset_name()
    # remains the single authority that populates it.

    @property
    def tag_facets(self):
        """Catalog filter facets from the bound physics tag (process, beams, Q2,
        species, energy) plus detector_config — the accurate replacement for
        path/DID-string-derived facets now that every dataset carries its real
        physics tag."""
        p = (self.physics_tag.parameters if self.physics_tag_id else {}) or {}
        e = p.get('beam_energy_electron', '')
        h = p.get('beam_energy_hadron', '')
        beam = f'{e}x{h}' if e and h and e != 'N/A' and h != 'N/A' else ''
        return {
            'detector': self.detector_config or '',
            'beam': beam,
            'physics': p.get('process', ''),
            'q2': p.get('q2_range', ''),
            'species': p.get('beam_species', ''),
            'energy': p.get('gun_energy', ''),
        }

    @property
    def has_internal_name(self):
        """True when dataset_name/DID are legacy-import plumbing — an opaque
        csv_import.<hash> or past.<…> key and a synthetic (non-Rucio) DID —
        rather than a real Rucio identity. Used to keep those strings off the
        UI; the source path is the real-world locator for such rows.
        """
        return self.dataset_name.startswith(('csv_import.', 'past.'))


class ProdConfig(models.Model):
    """
    Production configuration template — mutable operational settings for job submission.

    Captures everything needed to build a production submit command beyond what
    the four tags and dataset already define: background mixing, output control,
    software stack, resource targets, condor template, and PanDA/Rucio overrides.
    Always mutable — the PanDA task/job spec is the immutable record.
    """
    name = models.CharField(max_length=200, unique=True,
                            help_text="Human-readable config name, e.g. 'DVCS 10x100 standard'")
    description = models.TextField(blank=True, default='')

    # Background mixing
    bg_mixing = models.BooleanField(default=False)
    bg_cross_section = models.CharField(max_length=200, blank=True, default='')
    bg_evtgen_file = models.CharField(max_length=500, blank=True, default='')

    # Output file control
    copy_reco = models.BooleanField(default=True)
    copy_full = models.BooleanField(default=False)
    copy_log = models.BooleanField(default=True)
    use_rucio = models.BooleanField(default=True)

    # Software stack
    jug_xl_tag = models.CharField(max_length=100, blank=True, default='',
                                  help_text="e.g. 26.02.0-stable")
    container_image = models.CharField(max_length=500, blank=True, default='',
                                       help_text="Singularity/Apptainer image reference")

    # Resource targets
    target_hours_per_job = models.DecimalField(max_digits=6, decimal_places=2, null=True, blank=True,
                                               help_text="Target walltime per job in hours")
    events_per_task = models.PositiveIntegerField(null=True, blank=True,
                                                  help_text="Total events for the task")

    # Condor template
    condor_template = models.TextField(blank=True, default='',
                                       help_text="HTCondor submission template")

    # PanDA overrides (nullable — PanDA decides defaults)
    panda_site = models.CharField(max_length=200, blank=True, default='')
    panda_queue = models.CharField(max_length=200, blank=True, default='')
    panda_working_group = models.CharField(max_length=100, blank=True, default='')
    panda_resource_type = models.CharField(max_length=100, blank=True, default='')

    # Rucio overrides (nullable)
    rucio_rse = models.CharField(max_length=200, blank=True, default='',
                                 help_text="Rucio Storage Element for output")
    rucio_replication_rules = models.JSONField(null=True, blank=True,
                                               help_text="Rucio replication rule definitions")

    # Extensible submission parameters (no migration needed for new keys).
    # Keys: workflow_mode, transformation, processing_type,
    # prod_source_label, vo, n_jobs, events_per_job, events_per_file,
    # files_per_job, corecount, no_build, skip_scout, exec_command, scope
    data = models.JSONField(null=True, blank=True,
                            help_text="Additional submission parameters (JSON)")

    created_by = models.CharField(max_length=100)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'pcs_prod_config'
        ordering = ['-updated_at']

    def __str__(self):
        return self.name

    @property
    def workflow_mode(self):
        """Production workflow mode: 'external_evgen' (default) or
        'internal_evgen'. Stored in ``data['workflow_mode']``; defaults
        to 'external_evgen' (current production reality)."""
        return (self.data or {}).get('workflow_mode', 'external_evgen')

    @property
    def submission_path(self):
        """Submission path: 'condor' or 'panda'. Stored in
        ``data['submission_path']``; defaults to 'condor' (current
        production submission path). Whether evgen is run in-house
        or read from input files is a separate axis (workflow_mode)
        and is independent of the submission path."""
        return (self.data or {}).get('submission_path', 'condor')


CAMPAIGN_LIFECYCLE_CHOICES = [
    ('past', 'Past'),
    ('current', 'Current'),
    ('future', 'Future'),
]


class Campaign(models.Model):
    """
    Production campaign — a time-ordered grouping of ProdTasks.

    Lifecycle drives the catalog tabs: past (grey), current (green),
    future (blue). ``set_current`` in the service layer enforces the
    'one current at a time' invariant; no DB constraint, to keep
    transitions painless.
    """
    name = models.CharField(max_length=100, unique=True,
                            help_text="Campaign name, e.g. '26.02.0'")
    lifecycle = models.CharField(max_length=20, default='future')
    description = models.TextField(blank=True, default='')
    start_date = models.DateField(null=True, blank=True)
    end_date = models.DateField(null=True, blank=True)
    clone_of = models.ForeignKey('self', null=True, blank=True,
                                 on_delete=models.SET_NULL, related_name='clones',
                                 help_text="Campaign this was cloned from")
    data = models.JSONField(default=dict, blank=True,
                            help_text="Flexible extension fields (no migration to add new keys)")
    created_by = models.CharField(max_length=100)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'pcs_campaign'
        ordering = ['-start_date', '-created_at']

    def __str__(self):
        return self.name


QUESTIONNAIRE_STATUS_CHOICES = [
    ('active', 'Active'),
    ('review', 'Review'),
    ('linked', 'Linked'),
    ('closed', 'Closed'),
]


class Questionnaire(models.Model):
    """
    Read-only mirror of one ePIC production-request Google Form response.

    Requesters still submit through the Google Form; PCS mirrors the backend
    export so production records can link to the submitted request provenance.
    """
    submitted_at = models.DateTimeField(
        unique=True,
        help_text="Google Form response timestamp; the intake idempotency key",
    )
    description = models.TextField(
        blank=True, default='',
        help_text="Dataset, generator, and purpose as submitted",
    )
    repository = models.TextField(blank=True, default='')
    contact = models.TextField(blank=True, default='')
    nevents = models.TextField(blank=True, default='')
    benchmark = models.TextField(blank=True, default='')
    estimate = models.TextField(blank=True, default='')

    status = models.CharField(
        max_length=20, choices=QUESTIONNAIRE_STATUS_CHOICES, default='active')
    source_url = models.CharField(max_length=500, blank=True, default='')
    source_row = models.CharField(max_length=100, blank=True, default='')
    content_hash = models.CharField(max_length=64, db_index=True)
    data = models.JSONField(default=dict, blank=True)
    created_by = models.CharField(max_length=100)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'pcs_questionnaire'
        ordering = ['-submitted_at']

    def __str__(self):
        return f"questionnaire#{self.pk} {self.submitted_at:%Y-%m-%d %H:%M}"


PRODREQUEST_STATUS_CHOICES = [
    ('new', 'New'),
    ('review', 'Review'),
    ('blocked', 'Blocked'),
    ('ready', 'Ready'),
    ('linked', 'Linked'),
    ('closed', 'Closed'),
]


class ProdRequest(models.Model):
    """
    PWG/DSC production request — upstream of ProdTask.

    Captures the request spreadsheet fields, system fields for intake
    idempotency and traceability, and production-team triage state.
    Use flags and requestor are duplicated onto ProdTask at task
    creation; both rows are mutable independently after that.
    """
    questionnaire = models.ForeignKey(
        Questionnaire, null=True, blank=True,
        on_delete=models.SET_NULL, related_name='prod_requests',
        help_text="Originating Google Form response mirror, if linked",
    )

    # Requester-facing fields (request spreadsheet)
    requestor = models.CharField(max_length=100, blank=True, default='',
                                 help_text="PWG or DSC making the request")
    simu_path = models.CharField(max_length=500, blank=True, default='',
                                 help_text="Declared simulation/EVGEN input location")
    gen_config = models.TextField(blank=True, default='',
                                  help_text="Generator configuration text from the request")
    nevents = models.BigIntegerField(null=True, blank=True,
                                     help_text="Requested event count")
    background = models.CharField(max_length=200, blank=True, default='',
                                  help_text="Requested background condition")
    description = models.TextField(blank=True, default='')
    priority = models.IntegerField(null=True, blank=True,
                                   help_text="Requester or production priority")

    # Use flags
    pre_tdr_use = models.BooleanField(default=False)
    early_science_use = models.BooleanField(default=False)
    other_use = models.BooleanField(default=False)
    new_request = models.BooleanField(default=False)

    # System / traceability
    status = models.CharField(max_length=20, default='new')
    source_url = models.CharField(max_length=500, blank=True, default='',
                                  help_text="Source spreadsheet or form URL")
    source_row = models.CharField(max_length=100, blank=True, default='',
                                  help_text="Source row identifier for idempotent import")

    # Production-team triage
    input_status = models.CharField(max_length=100, blank=True, default='',
                                    help_text="Whether declared inputs are located/registered/usable")
    rucio_source = models.CharField(max_length=300, blank=True, default='',
                                    help_text="Rucio DID or container for registered input")
    validation_status = models.CharField(max_length=100, blank=True, default='',
                                         help_text="Validation summary")

    data = models.JSONField(default=dict, blank=True,
                            help_text="Flexible extension fields (no migration to add new keys)")
    created_by = models.CharField(max_length=100)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'pcs_prod_request'
        ordering = ['-updated_at']

    def __str__(self):
        return f"req#{self.pk} {self.requestor or '(unspecified)'}"


PRODTASK_STATUS_CHOICES = [
    ('draft', 'Draft'),
    ('ready', 'Ready'),
    ('submitted', 'Submitted'),
    ('completed', 'Completed'),
    ('failed', 'Failed'),
]


class ProdTask(models.Model):
    """
    A production task: Dataset + ProdConfig + submission-specific params.
    Fully defines a production submission from which Condor and PanDA
    commands can be generated.
    """
    name = models.CharField(max_length=255, unique=True,
                            help_text="Task name (auto-derived from dataset or manual)")
    description = models.TextField(blank=True, default='')
    status = models.CharField(max_length=20, default='draft')

    # Core composition
    dataset = models.ForeignKey(Dataset, on_delete=models.PROTECT, related_name='prod_tasks')
    prod_config = models.ForeignKey(ProdConfig, on_delete=models.PROTECT, related_name='prod_tasks')

    # Campaign / Request linkage
    campaign = models.ForeignKey(Campaign, null=True, blank=True,
                                 on_delete=models.PROTECT, related_name='prod_tasks',
                                 help_text="Campaign this task belongs to")
    request = models.ForeignKey(ProdRequest, null=True, blank=True,
                                on_delete=models.SET_NULL, related_name='prod_tasks',
                                help_text="Originating PWG/DSC request, if any")

    # Catalog row fields (seeded from request at creation; mutable thereafter)
    requestor = models.CharField(max_length=100, blank=True, default='')
    priority = models.IntegerField(null=True, blank=True)
    pre_tdr_use = models.BooleanField(default=False)
    early_science_use = models.BooleanField(default=False)
    other_use = models.BooleanField(default=False)
    new_request = models.BooleanField(default=False)

    # Task-specific submission params
    csv_file = models.CharField(max_length=500, blank=True, default='',
                                help_text="CSV file path in simulation_campaign_datasets")
    overrides = models.JSONField(null=True, blank=True,
                                 help_text="Per-task overrides of ProdConfig fields (JSON)")

    # Generated commands (cached on save)
    condor_command = models.TextField(blank=True, default='',
                                      help_text="Generated Condor submission command")
    panda_command = models.TextField(blank=True, default='',
                                     help_text="Generated PanDA submission command")

    # Submission tracking
    panda_task_id = models.BigIntegerField(null=True, blank=True,
                                            help_text="PanDA task ID after submission")
    condor_cluster_id = models.CharField(max_length=100, blank=True, default='',
                                          help_text="Condor cluster ID after submission")

    created_by = models.CharField(max_length=100)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'pcs_prod_task'
        ordering = ['-updated_at']

    def __str__(self):
        return self.name

    @staticmethod
    def campaign_for(dataset):
        """The campaign a task on ``dataset`` belongs to: the dataset's own,
        else the campaign named by the dataset's version family (26.07.1
        belongs to 26.07, CAMPAIGN_FAMILY.md). None when neither resolves."""
        from .name_tokens import campaign_family
        if dataset is None:
            return None
        if dataset.campaign_id:
            return dataset.campaign
        family = campaign_family(dataset.detector_version)
        return Campaign.objects.filter(name=family).first() if family else None

    def save(self, *args, **kwargs):
        # No task without a campaign. The compose page, the task list and
        # the campaign record are all scoped to one, so a task outside every
        # campaign is invisible rather than visibly wrong: two of the
        # production team's tasks vanished that way on 2026-09-08, saved
        # through the one creation path that named no campaign. A caller
        # that names the campaign keeps it; otherwise it is derived from the
        # dataset here, and a task that resolves to none is refused rather
        # than saved silently.
        if self.campaign_id is None:
            campaign = self.campaign_for(self.dataset if self.dataset_id else None)
            if campaign is None:
                version = self.dataset.detector_version if self.dataset_id else ''
                raise ValidationError(
                    f'task {self.name!r} has no campaign: its dataset names '
                    f'none and no campaign record matches the version '
                    f'{version!r}')
            self.campaign = campaign
            update_fields = kwargs.get('update_fields')
            if update_fields is not None and 'campaign' not in update_fields:
                kwargs['update_fields'] = list(update_fields) + ['campaign']
        super().save(*args, **kwargs)

    @cached_property
    def composed_name(self):
        """The task's canonical identity: its dataset's composed tag name
        (group.EIC.<detector_version>.<detector>.p.e.s.r[.k][.sample]). This is
        what every task URL and API lookup keys on; the stored ``name`` may be a
        legacy csv_import slash path, kept resolvable but never the identity.
        ``build_dataset_name`` is the single authority, so this can never drift
        from the rendered name. Falls back to ``name`` only for the
        schema-impossible datasetless task."""
        return self.dataset.composed_name if self.dataset_id else self.name

    def _dids_from_overrides(self, list_key, single_key=None):
        """Resolve a list of DIDs from overrides JSON.

        Reads ``overrides[list_key]`` if it is a non-empty list; else, if
        ``single_key`` is provided and present, wraps that single DID; else
        returns an empty list. JSON-only, no schema column — per
        PCS_DATASET_REQUEST_WORKFLOW.md interim model.
        """
        ov = self.overrides or {}
        dids = ov.get(list_key)
        if isinstance(dids, list) and dids:
            return [d for d in dids if d]
        if single_key:
            single = ov.get(single_key)
            if single:
                return [single]
        return []

    def _resolve_datasets(self, dids):
        """Resolve a list of DIDs to Dataset objects, preserving order.
        DIDs not found are silently dropped.
        """
        if not dids:
            return []
        by_did = {d.did: d for d in Dataset.objects.filter(did__in=dids)}
        return [by_did[d] for d in dids if d in by_did]

    @property
    def input_datasets(self):
        """List of input Datasets from overrides['input_dataset_dids'] or
        the singular 'input_dataset_did' (back-compat shortcut for the
        single-input EVGEN case)."""
        return self._resolve_datasets(
            self._dids_from_overrides('input_dataset_dids', 'input_dataset_did')
        )

    @property
    def output_dataset_overrides(self):
        """Datasets named by ``overrides['output_dataset_dids']`` only.

        This is not the canonical task output. The canonical output/requested
        dataset is the ``dataset`` FK until that field is renamed by migration.
        """
        dids = self._dids_from_overrides('output_dataset_dids')
        return self._resolve_datasets(dids)

    @property
    def intermediate_datasets(self):
        """List of intermediate Datasets from overrides['intermediate_dataset_dids']."""
        return self._resolve_datasets(
            self._dids_from_overrides('intermediate_dataset_dids')
        )

    @property
    def input_dataset(self):
        """Single helper: first of ``input_datasets`` (or None)."""
        inputs = self.input_datasets
        return inputs[0] if inputs else None

    @property
    def output_dataset(self):
        """Compatibility alias for the canonical output/requested dataset.

        Do not read ``overrides['output_dataset_dids']`` here; that override
        list is exposed separately as ``output_dataset_overrides``.
        """
        return self.dataset if self.dataset_id else None

    @property
    def outputs(self):
        """Produced Rucio datasets — one entry per dataset, never aggregated,
        lifecycle-neutral. The single home for the produced-output ↔ task
        association, stored in ``overrides['outputs']``; each entry is
        ``{did, stage, version, filters, rses:[{rse,files,total,complete}],
        file_count, bytes, complete, checked_at}``. Supersedes the old
        ``csv_import.output`` rollup and the ``past_output`` block — see
        EPICPROD_DATA_LINEAGE.md."""
        out = (self.overrides or {}).get('outputs')
        return out if isinstance(out, list) else []

    @property
    def has_output(self):
        """True if any produced Rucio dataset is recorded — owned or
        referenced. A task that matched produced data stays findable by
        the output facets even when another task owns the record."""
        return bool(self.outputs or self.output_refs)

    @property
    def output_refs(self):
        """Light references to produced datasets owned by another task:
        ``{did, stage, owner, checked_at}`` per entry — the counterpart
        of ``outputs`` under the edition-owns rule
        (EPICPROD_DATA_LINEAGE.md § Output ownership)."""
        refs = (self.overrides or {}).get('output_refs')
        return refs if isinstance(refs, list) else []

    @property
    def output_stages(self):
        """Distinct production stages present in outputs, e.g. ['FULL', 'RECO']."""
        stages = {o.get('stage') for o in self.outputs if o.get('stage')}
        stages |= {r.get('stage') for r in self.output_refs if r.get('stage')}
        return sorted(stages)

    @property
    def output_incomplete(self):
        """True if any produced dataset is not fully replicated at every RSE."""
        return any(not o.get('complete', True) for o in self.outputs)

    @property
    def inputs(self):
        """Resolved Rucio EVGEN input datasets — the matched entries written by
        the EVGEN assimilation onto the bound Dataset's
        ``metadata['rucio']['matched']`` (each ``{did, stage, filters, rses,
        file_count, bytes, complete, checked_at}``). The input-side analog of
        ``outputs``; see EPICPROD_EVGEN_INPUTS.md."""
        md = (self.dataset.metadata or {}) if self.dataset_id else {}
        matched = (md.get('rucio') or {}).get('matched')
        if isinstance(matched, list) and matched:
            return matched
        # A RECO or FULL edition's own dataset is its OUTPUT, so the EVGEN
        # assimilation never writes matched inputs onto it: it resolves
        # evgen-stage datasets only. The input is the evgen dataset carrying
        # the same physics and evgen tags (and sample) — the same rule
        # ``evgen_paths`` already uses to name a production task's EVGEN
        # sample, applied to the matched entries themselves so the task can
        # resolve a manifest rather than merely name its input.
        if self.dataset_id:
            entries = evgen_matched_for_tags(self.dataset)
            if entries:
                return entries
        return matched if isinstance(matched, list) else []

    @property
    def has_input(self):
        """True if the EVGEN input request resolved to one or more Rucio datasets."""
        return bool(self.inputs)

    @property
    def evgen_paths(self):
        """The /EVGEN/... paths of the task's EVGEN input: its matched Rucio
        DIDs, else the request's /EVGEN/ tail, else — for a task whose
        dataset is a RECO or FULL edition — the evgen dataset carrying the
        same physics and evgen tags (and sample), which name the EVGEN
        sample independently of background and detector. The key of the
        PWG marks (EvgenMark; EPICPROD_EVGEN_INPUTS.md, PWG marks)."""
        cached = getattr(self, '_evgen_paths', None)
        if cached is not None:
            return cached
        paths = evgen_paths_for(self.inputs, self.input_source_location)
        if not paths and self.dataset_id:
            paths = evgen_paths_for_tags(self.dataset, evgen_paths_by_tags())
        self._evgen_paths = paths
        return paths

    @property
    def pwg_priority(self):
        """The PWG priority of the task's EVGEN input — the highest level
        (lowest number) across its paths; 0 = unset. A guide to the
        operations team's ordering, distinct from ``priority`` (the
        requester or production priority). List views preload the marks
        with ``annotate_pwg_priority``; a bare access queries once."""
        cached = getattr(self, '_pwg_priority', None)
        if cached is None:
            cached = pwg_priority_for(self.evgen_paths)
            self._pwg_priority = cached
        return cached

    @property
    def input_incomplete(self):
        """True if any resolved Rucio input is not fully replicated at every RSE."""
        return any(not i.get('complete', True) for i in self.inputs)

    @property
    def input_source_kind(self):
        """Source kind of the external input. Linked Dataset wins; csv_file fallback."""
        ds = self.input_dataset
        if ds:
            return ds.source_kind
        return 'csv_manifest' if self.csv_file else ''

    @property
    def input_source_location(self):
        """Source location of the external input. Linked Dataset wins; csv_file fallback."""
        ds = self.input_dataset
        if ds:
            return ds.source_location
        return self.csv_file or ''

    @property
    def input_source_stage(self):
        """Stage of the external input. Linked Dataset wins; csv_file → 'evgen'."""
        ds = self.input_dataset
        if ds:
            return ds.stage
        return 'evgen' if self.csv_file else ''

    def campaign_standard_config(self):
        """The campaign's ``<edition> Standard Production``, which every
        unattended value is filled from. None when the campaign has none.
        A caller holding many tasks sets ``_campaign_standard_config`` on
        each (the config, or False for none) so a page does not read the
        same row once per task."""
        held = getattr(self, '_campaign_standard_config', None)
        if held is not None:
            return held or None
        from .services import standard_prodconfig_name
        edition = ''
        if self.dataset_id:
            edition = str(self.dataset.detector_version or '').strip()
        if not edition:
            return None
        return ProdConfig.objects.filter(
            name=standard_prodconfig_name(edition)).first()

    def config_fills(self):
        """Which effective values came from the campaign rather than from this
        task's own configuration: ``{field: source config name}``, empty when
        nothing was filled. What the page reports so a filled value is visible
        and can be changed, instead of being either invisible or a refusal."""
        _, fills = self._effective_config_and_fills()
        return fills

    def _effective_config_and_fills(self):
        from .services import PLACEHOLDER_PRODCONFIG_NAME
        config = self.prod_config
        standard = None
        # A value nobody set is not a decision. Where the bound configuration
        # carries nothing — every field of the Placeholder, an empty key on a
        # real config — the campaign's Standard Production supplies it. The
        # fill only ever reaches what is empty; overrides always win over both.
        #
        # The fill describes what WOULD run, so it stops at the point work has
        # run. A task with a recorded PanDA submission is history, and its
        # executed software is whatever PanDA recorded, not what the campaign
        # standardised afterwards — which is the reason the Placeholder exists
        # at all (EPICPROD_TASK_CATALOG.md). Such a task gets a real
        # configuration by being adopted, which records the truth; never by a
        # display-time fill that would quietly restate its history.
        ran = self.panda_task_id is not None or self.status not in ('draft', 'ready')
        placeholder = (not ran
                       and getattr(config, 'name', '') == PLACEHOLDER_PRODCONFIG_NAME)
        overrides = self.overrides or {}
        result, fills = {}, {}
        for field in config._meta.get_fields():
            if not hasattr(field, 'attname'):
                continue
            name = field.name
            if name in ('id', 'created_at', 'updated_at', 'name'):
                continue
            own = getattr(config, name)
            if name in overrides:
                result[name] = overrides[name]
                continue
            if not ran and (placeholder or own in (None, '')):
                if standard is None:
                    standard = self.campaign_standard_config() or False
                if standard and hasattr(standard, name):
                    filled = getattr(standard, name)
                    if filled not in (None, '') and filled != own:
                        result[name] = filled
                        fills[name] = standard.name
                        continue
            result[name] = own
        # data merges key by key, campaign first, so a key the task's own
        # config sets always beats the campaign's.
        if standard is None and not ran:
            standard = self.campaign_standard_config() or False
        std_data = (standard.data or {}) if (standard and not ran) else {}
        base_data = config.data or {}
        if placeholder:
            base_data = {**std_data, **base_data}
        elif std_data:
            base_data = {**{k: v for k, v in std_data.items()
                            if base_data.get(k) in (None, '')},
                         **base_data}
        for k, v in std_data.items():
            if (config.data or {}).get(k) in (None, '') and base_data.get(k) == v:
                fills[f'data.{k}'] = standard.name
        override_data = overrides.get('data', {})
        if isinstance(override_data, dict):
            result['data'] = {**base_data, **override_data}
        else:
            result['data'] = base_data
        result['name'] = getattr(config, 'name', '')
        # A dataset carrying a background tag over a real signal mixes: the
        # k tag in its identity says so (PCS_BACKGROUND_TAG.md, Behavior), and
        # a run without the mix would be published under a name that claims
        # it. Identity decides, over the configuration and any override.
        bg_tag = self.identity_background_tag()
        if bg_tag is not None and not result.get('bg_mixing'):
            result['bg_mixing'] = True
            fills['bg_mixing'] = f'background tag {bg_tag.tag_label}'
        return result, fills

    def identity_background_tag(self):
        """The background tag this task's identity mixes in, else None. A
        standalone background sample, on the signal-free physics tag, carries
        a k tag and mixes nothing."""
        ds = self.dataset if self.dataset_id else None
        if ds is None or not ds.background_tag_id:
            return None
        if ds.physics_tag_id and ds.physics_tag.tag_label == NO_SIGNAL_PHYSICS_TAG:
            return None
        return ds.background_tag

    @property
    def mixes_background(self):
        """Whether this task's jobs mix background into the signal."""
        return bool(self.get_effective_config().get('bg_mixing'))

    def get_effective_config(self):
        """ProdConfig field values, campaign fill for what nobody set, then
        per-task overrides, then background mixing where the identity carries
        a background tag. See ``_effective_config_and_fills``."""
        result, _ = self._effective_config_and_fills()
        return result

    def generate_commands(self):
        """Generate and cache both Condor and PanDA commands."""
        from .commands import build_condor_command, build_panda_command
        self.condor_command = build_condor_command(self)
        self.panda_command = build_panda_command(self)


class PandaTasks(models.Model):
    """PanDA/JEDI task associations for one PCS production task.

    The plural class name is intentional: this is the association/history record
    for PanDA task attempts attached to a ProdTask, not a one-to-one peer model.
    """
    prod_task = models.ForeignKey(
        ProdTask, on_delete=models.CASCADE, related_name='panda_tasks',
    )
    try_number = models.PositiveIntegerField(default=1)
    jedi_task_id = models.BigIntegerField(null=True, blank=True, db_index=True)
    # PanDA permits a resubmission to reuse the same taskName under a new
    # jediTaskID. The JEDI id and the PCS attempt number identify the physical
    # attempt; task_name is therefore indexed, not unique.
    task_name = models.CharField(max_length=300, db_index=True)
    out_ds = models.CharField(max_length=300, blank=True, default='')
    log_ds = models.CharField(max_length=300, blank=True, default='')
    site = models.CharField(max_length=100, blank=True, default='')
    status_snapshot = models.CharField(max_length=50, blank=True, default='')
    association_source = models.CharField(max_length=50, blank=True, default='')
    match_reason = models.TextField(blank=True, default='')
    metadata = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'pcs_panda_tasks'
        ordering = ['prod_task', 'try_number']
        constraints = [
            models.UniqueConstraint(
                fields=['prod_task', 'try_number'],
                name='pcs_panda_tasks_unique_try',
            ),
            models.UniqueConstraint(
                fields=['jedi_task_id'],
                condition=models.Q(jedi_task_id__isnull=False),
                name='pcs_panda_tasks_unique_jedi_task',
            ),
        ]

    def __str__(self):
        return f"{self.prod_task.composed_name} try{self.try_number}"


VALIDATION_STATUS_CHOICES = [
    ('pending', 'Pending'),
    ('running', 'Running'),
    ('validated', 'Validated'),
    ('failed', 'Failed'),
]


class ValidationResult(models.Model):
    """One received validation result for a sample delivery revision.

    Append-only: the validation system POSTs a result per status change
    (EPICPROD_VALIDATION.md § Result notification); the newest row per
    (sample, revision) is the current result and the row history is the
    validation record. Receipt mirrors the newest status onto the
    sample's Dataset rows under ``metadata['validation']`` (the
    ``Dataset.validation_status`` reader).
    """
    sample = models.CharField(max_length=255, db_index=True,
                              help_text="PCS composed name of the validated sample")
    revision = models.PositiveIntegerField(default=1)
    status = models.CharField(max_length=20, choices=VALIDATION_STATUS_CHOICES)
    benchmarks = models.JSONField(default=list, blank=True)
    invalidated = models.JSONField(default=list, blank=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    details_url = models.CharField(max_length=500, blank=True, default='')
    raw = models.JSONField(default=dict, blank=True)
    received_from = models.CharField(max_length=100, blank=True, default='')
    received_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = 'pcs_validation_result'
        ordering = ['sample', 'revision', '-received_at']
        indexes = [
            models.Index(fields=['sample', 'revision', '-received_at'],
                         name='pcs_valresult_latest'),
        ]

    def __str__(self):
        return f"{self.sample} rev{self.revision} {self.status}"


class EvgenMark(models.Model):
    """PWG triage mark on an EVGEN entry, keyed by the /EVGEN/... path —
    the vocabulary shared by the recorded Rucio inventory and the
    convention-implied registration worklist. The row holds the current
    state with who set it, when, and why; every change is logged to the
    action stream."""

    path = models.CharField(max_length=500, unique=True)
    obsolete = models.BooleanField(default=False)
    set_by = models.CharField(max_length=150, blank=True, default='')
    set_at = models.DateTimeField(null=True, blank=True)
    comment = models.TextField(blank=True, default='')
    # PWG priority: 0 = unset, 1 (highest) to 3. A guide to the
    # operations team's ordering; it does not feed PanDA task priority.
    # Its own attribution, independent of the obsolete mark's.
    priority = models.PositiveSmallIntegerField(default=0)
    priority_set_by = models.CharField(max_length=150, blank=True, default='')
    priority_set_at = models.DateTimeField(null=True, blank=True)

    PRIORITY_LEVELS = (1, 2, 3)

    class Meta:
        db_table = 'pcs_evgen_mark'
        ordering = ['path']

    def __str__(self):
        state = 'obsolete' if self.obsolete else 'not obsolete'
        prio = f', priority {self.priority}' if self.priority else ''
        return f'{self.path}: {state}{prio}'


def evgen_paths_for(matched, source_location=''):
    """/EVGEN/... paths from matched Rucio entries (``{did, ...}``), else
    from a request location carrying an /EVGEN/ tail."""
    paths = []
    for entry in matched or []:
        did = str((entry or {}).get('did') or '')
        tail = did.partition(':')[2] if ':' in did else did
        path = '/' + tail.lstrip('/')
        if path.startswith('/EVGEN/') and path not in paths:
            paths.append(path)
    if not paths:
        location = str(source_location or '')
        if '/EVGEN/' in location:
            paths.append('/EVGEN/' + location.split('/EVGEN/', 1)[1].strip('/'))
    return paths


def pwg_priority_for(paths, marks=None):
    """The highest PWG priority (lowest number) marked on any of ``paths``;
    0 when none. ``marks`` is an optional preloaded {path: EvgenMark}."""
    if not paths:
        return 0
    if marks is None:
        levels = list(EvgenMark.objects.filter(path__in=paths, priority__gt=0)
                      .values_list('priority', flat=True))
    else:
        levels = [marks[p].priority for p in paths
                  if p in marks and marks[p].priority]
    return min(levels) if levels else 0


def evgen_paths_by_tags():
    """The EVGEN paths of every evgen-stage dataset, keyed two ways: by
    (physics tag, evgen tag, sample name) and, as the fallback, by
    (physics tag, evgen tag) — the tags that name the EVGEN sample
    independently of background, detector, and campaign. One query."""
    exact, loose = {}, {}
    for ds in (Dataset.objects.filter(metadata__stage='evgen')
               .only('physics_tag_id', 'evgen_tag_id', 'sample_name',
                     'metadata')):
        metadata = ds.metadata or {}
        paths = evgen_paths_for((metadata.get('rucio') or {}).get('matched'),
                                (metadata.get('source') or {}).get('location'))
        if not paths:
            continue
        exact.setdefault((ds.physics_tag_id, ds.evgen_tag_id,
                          ds.sample_name or ''), paths)
        loose.setdefault((ds.physics_tag_id, ds.evgen_tag_id), paths)
    return {'exact': exact, 'loose': loose}


_EVGEN_MATCHED_CACHE = {'built_at': 0.0, 'exact': None, 'loose': None}
_EVGEN_MATCHED_TTL = 60.0


def evgen_matched_by_tags():
    """The matched Rucio EVGEN entries of every evgen-stage dataset, keyed the
    two ways ``evgen_paths_by_tags`` keys paths: by (physics, evgen, sample)
    and, as the fallback, by (physics, evgen).

    ONE query, memoised briefly. A list page annotates a thousand tasks and a
    query per task turned the compose page into a nine-second render; the
    assimilation writes these entries a few times a day, so a short cache
    cannot show anything meaningfully stale.
    """
    import time as _time
    now = _time.monotonic()
    if (_EVGEN_MATCHED_CACHE['exact'] is not None
            and now - _EVGEN_MATCHED_CACHE['built_at'] < _EVGEN_MATCHED_TTL):
        return _EVGEN_MATCHED_CACHE
    exact, loose = {}, {}
    for ds in (Dataset.objects.filter(metadata__stage='evgen')
               .only('physics_tag_id', 'evgen_tag_id', 'sample_name',
                     'metadata')):
        entries = ((ds.metadata or {}).get('rucio') or {}).get('matched')
        if not isinstance(entries, list) or not entries:
            continue
        exact.setdefault((ds.physics_tag_id, ds.evgen_tag_id,
                          ds.sample_name or ''), entries)
        loose.setdefault((ds.physics_tag_id, ds.evgen_tag_id), entries)
    _EVGEN_MATCHED_CACHE.update({'built_at': now, 'exact': exact,
                                 'loose': loose})
    return _EVGEN_MATCHED_CACHE


def evgen_matched_for_tags(dataset):
    """The matched Rucio EVGEN entries of the evgen-stage dataset that names
    this dataset's EVGEN sample — same physics and evgen tags, and sample name
    where one distinguishes it.

    A production edition's own dataset is its output, so nothing writes the
    input onto it; the sample it consumes is named by its tags. Returns [] when
    no evgen dataset carries those tags or none of them is matched yet.
    """
    if dataset is None or not dataset.physics_tag_id or not dataset.evgen_tag_id:
        return []
    table = evgen_matched_by_tags()
    key = (dataset.physics_tag_id, dataset.evgen_tag_id,
           dataset.sample_name or '')
    return list(table['exact'].get(key)
                or table['loose'].get(key[:2]) or [])


def evgen_paths_for_tags(dataset, tag_map):
    """A dataset's EVGEN paths through its tags (see evgen_paths_by_tags)."""
    key = (dataset.physics_tag_id, dataset.evgen_tag_id,
           dataset.sample_name or '')
    return list(tag_map['exact'].get(key)
                or tag_map['loose'].get(key[:2]) or [])


def annotate_pwg_priority(tasks):
    """Attach ``task._pwg_priority`` (and the resolved EVGEN paths) to
    every task from two queries — the marks and the evgen datasets'
    paths by tags — so list views read ``task.pwg_priority``
    without a query per row."""
    tasks = list(tasks)
    marks = {m.path: m for m in EvgenMark.objects.filter(priority__gt=0)}
    tag_map = evgen_paths_by_tags()
    for task in tasks:
        paths = evgen_paths_for(task.inputs, task.input_source_location)
        if not paths and task.dataset_id:
            paths = evgen_paths_for_tags(task.dataset, tag_map)
        task._evgen_paths = paths
        task._pwg_priority = pwg_priority_for(paths, marks)
    return tasks


def _allocate_simple_tag(state_key):
    """Atomically allocate the next tag number using PersistentState."""
    from monitor_app.models import PersistentState
    with transaction.atomic():
        obj, _ = PersistentState.objects.select_for_update().get_or_create(
            id=1, defaults={'state_data': {}}
        )
        current = obj.state_data.get(state_key, 1)
        obj.state_data[state_key] = current + 1
        obj.save()
        return current


class DeliveredOutput(models.Model):
    """One produced output file of one production task, as the job that
    made it reported it (RUCIO_RESILIENCE.md, Measure 3).

    This is the authoritative record of what a task produced: the
    catalog holds the bytes, this holds the truth. Each row is one file
    — a job produces up to two, FULL from simulation and RECO from
    reconstruction, from one segment of work — so a duplicate or a
    diverted registration is another row rather than a case that fits
    nowhere, and a work unit's state is derived by grouping on
    ``segment`` rather than stored where it could drift from the files
    it describes.

    The rows arrive from the payload's own report, which carries per
    output the file, its size, its event count and the registration
    outcome, and which leaves the job on every heartbeat whatever its
    exit. Rows in ``pending`` are the registrar's worklist; rows in
    ``delivered`` are what content validation reconciles against the
    Rucio dataset (EPICPROD_VALIDATION.md).
    """
    STATUS_CHOICES = [
        ('delivered', 'Delivered'),      # registered, in the catalog
        ('pending', 'Pending'),          # uploaded, registration owed
        ('diverted', 'Diverted'),        # registered under a derived name
        ('lost', 'Lost'),                # the job died before delivering
    ]
    KIND_CHOICES = [('FULL', 'FULL'), ('RECO', 'RECO')]

    prod_task = models.ForeignKey(
        ProdTask, on_delete=models.CASCADE, related_name='delivered_outputs',
    )
    # The physical attempt that produced it; a task may have several.
    panda_task = models.ForeignKey(
        PandaTasks, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='delivered_outputs',
    )
    pandaid = models.BigIntegerField(db_index=True)
    did = models.CharField(max_length=500)
    scope = models.CharField(max_length=100, default='epic')
    kind = models.CharField(max_length=8, choices=KIND_CHOICES)
    # The unit of work both outputs belong to, from the output name; a
    # unit is delivered when its outputs are.
    segment = models.CharField(max_length=200, blank=True, default='',
                               db_index=True)
    events = models.BigIntegerField(null=True, blank=True)
    bytes = models.BigIntegerField(null=True, blank=True)
    status = models.CharField(max_length=16, choices=STATUS_CHOICES,
                              default='delivered', db_index=True)
    # Why a row is pending or diverted, in the job's own words, and the
    # name actually registered when it differs from ``did``.
    reason = models.TextField(blank=True, default='')
    registered_did = models.CharField(max_length=500, blank=True, default='')
    reported_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'pcs_delivered_output'
        ordering = ['prod_task', 'segment', 'kind']
        constraints = [
            models.UniqueConstraint(
                fields=['prod_task', 'did'],
                name='pcs_delivered_output_unique_did',
            ),
        ]
        indexes = [
            models.Index(fields=['status', 'prod_task']),
        ]

    def __str__(self):
        return f"{self.did} ({self.status})"
