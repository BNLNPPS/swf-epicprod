"""Fold past-output editions on an unrecorded evgen tag into the editions
whose delivery they record (pcs.edition_repair). Dry run unless --apply."""
from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError

from pcs.edition_repair import (apply_fold_unrecorded, fold_plan_problems,
                                plan_fold_unrecorded)


class Command(BaseCommand):
    help = ('Fold the past-output editions of the named physics configurations that '
            'record, with the generator unrecorded, the delivery of an edition '
            'already in the catalog. Without --pc, report every such edition. '
            'Dry run unless --apply.')

    def add_arguments(self, parser):
        parser.add_argument('--pc', action='append', dest='pcs',
                            help='Physics configuration label (repeat for each); '
                                 'required with --apply.')
        parser.add_argument('--expect-editions', type=int,
                            help='The number of editions to fold; required with --apply.')
        parser.add_argument('--apply', action='store_true',
                            help='Write. Without it nothing is written.')
        parser.add_argument('--actor', default='',
                            help='The acting person (login); required with --apply.')
        parser.add_argument('--reason', default='',
                            help='Recorded on every edition; required with --apply.')

    def handle(self, **options):
        labels = list(dict.fromkeys(options['pcs'] or [])) or None
        plan = plan_fold_unrecorded(labels)
        for entry in plan:
            files = sum(o.get('file_count') or 0 for o in entry['outputs'])
            self.stdout.write(f"{entry['pc']} edition {entry['pk']} {entry['composed_name']}")
            self.stdout.write(f"  into edition {entry['target']} {entry['target_name']}")
            self.stdout.write(f"  {', '.join(entry['dids'])}: {len(entry['outputs'])} "
                              f'outputs, {files} files')
        problems = fold_plan_problems(plan, options['expect_editions'])
        for line in problems:
            self.stdout.write(self.style.WARNING(f'refused: {line}'))
        self.stdout.write(f'{len(plan)} editions.')
        if not options['apply']:
            self.stdout.write('Dry run: nothing written.')
            return
        if (labels is None or options['expect_editions'] is None
                or not options['actor'] or not options['reason']):
            raise CommandError('--apply needs --pc, --expect-editions, --actor and --reason.')
        if problems:
            raise CommandError('Not applied: the plan has problems (above).')
        try:
            plan = apply_fold_unrecorded(labels, actor=options['actor'],
                                         reason=options['reason'],
                                         expect_editions=options['expect_editions'])
        except ValidationError as e:
            raise CommandError('Not applied: ' + '; '.join(e.messages))
        self.stdout.write(self.style.SUCCESS(f'{len(plan)} editions folded.'))
