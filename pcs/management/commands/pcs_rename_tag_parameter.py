"""Rename a parameter on the active draft tags of one type, values unchanged.
Dry run unless --apply."""
from collections import Counter

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from pcs.models import EvgenTag, PhysicsTag
from pcs.permanence import identity_change
from pcs.schemas import TAG_SCHEMAS
from pcs.services import _physics_key

MODELS = {'p': PhysicsTag, 'e': EvgenTag}


class Command(BaseCommand):
    help = ('Rename a parameter on every active draft tag of a type, after the code '
            'that derives it has changed. Refused when a tag carrying it is locked or '
            'has the new name already, or when two physics tags would become one '
            'identity. Dry run unless --apply.')

    def add_arguments(self, parser):
        parser.add_argument('--tag-type', choices=sorted(MODELS), required=True)
        parser.add_argument('--from', dest='old', required=True, metavar='NAME')
        parser.add_argument('--to', dest='new', required=True, metavar='NAME')
        parser.add_argument('--apply', action='store_true',
                            help='Write. Without it nothing is written.')
        parser.add_argument('--actor', default='', help='Who acts; required with --apply.')
        parser.add_argument('--reason', default='',
                            help='Recorded with every change; required with --apply.')

    def handle(self, **o):
        schema = TAG_SCHEMAS[o['tag_type']]
        if o['new'] not in schema['required'] + schema['optional']:
            raise CommandError(f"{o['new']} is not a parameter of a {schema['label']} tag.")
        if o['apply'] and not (o['actor'] and o['reason']):
            raise CommandError('--apply needs --actor and --reason.')
        model = MODELS[o['tag_type']]
        with identity_change(o['actor'], o['reason']):
            tags = list(model.objects.active().select_for_update()
                        .filter(parameters__has_key=o['old']).order_by('tag_number'))
            for tag in tags:
                if tag.status == 'locked' or o['new'] in tag.parameters:
                    raise CommandError(f"{tag.tag_label} is locked or has {o['new']} already.")
                tag.parameters = {o['new'] if k == o['old'] else k: v
                                  for k, v in tag.parameters.items()}
                tag.save()
                self.stdout.write(f"{tag.tag_label}: {o['new']} {tag.parameters[o['new']]}")
            if o['tag_type'] == 'p':
                keys = Counter(_physics_key(p) for p in
                               model.objects.active().values_list('parameters', flat=True))
                if max(keys.values(), default=0) > 1:
                    raise CommandError('Not applied: two physics tags would be one identity.')
            if not o['apply']:
                transaction.set_rollback(True)
        self.stdout.write(f"{len(tags)} tags. "
                          + ('Written.' if o['apply'] else 'Dry run: nothing written.'))
