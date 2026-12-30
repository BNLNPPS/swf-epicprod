"""Fold past-output editions into the editions with the task whose name was
misread when it was taken in, and supersede the configurations the misreading
made (pcs.edition_repair). Dry run unless --apply."""
from django.core.exceptions import ObjectDoesNotExist, ValidationError
from django.core.management.base import BaseCommand, CommandError

from pcs.edition_repair import (apply_fold_misread, misread_plan_problems,
                                plan_fold_misread)
from pcs.services import rebuild_questionnaire_match_cache


class Command(BaseCommand):
    help = ('Fold named pairs of physics configurations: the edition with the task, on '
            'the one a misread task name made, takes the delivery, tags and name of the '
            'past-output edition on the one that stays, and the first is superseded by '
            'the second. Dry run unless --apply.')

    def add_arguments(self, parser):
        parser.add_argument('--pair', action='append', required=True, dest='pairs',
                            metavar='OLD=KEPT',
                            help='Physics configuration labels, pcNN=pcMM (repeat for each).')
        parser.add_argument('--retire-evgen', action='append', default=[],
                            help='An evgen tag the misreading made, to retire once no '
                                 'edition is on it (repeat for each).')
        parser.add_argument('--apply', action='store_true',
                            help='Write. Without it nothing is written.')
        parser.add_argument('--actor', default='',
                            help='The acting person (login); required with --apply.')
        parser.add_argument('--reason', default='',
                            help='Recorded with every change; required with --apply.')

    def handle(self, **options):
        pairs = [tuple(pair.split('=')) for pair in options['pairs']]
        if any(len(pair) != 2 or not all(pair) for pair in pairs):
            raise CommandError('--pair takes two labels, pcNN=pcMM.')
        try:
            plan = plan_fold_misread(pairs)
        except ObjectDoesNotExist as e:
            raise CommandError(str(e))
        for entry in plan:
            self.stdout.write(f"{entry['pc']} into {entry['target']['label']}")
            if 'edition' in entry:
                files = sum(o.get('file_count') or 0 for o in entry['outputs'])
                self.stdout.write(f"  edition {entry['edition']} {entry['composed_name']} "
                                  f"becomes {entry['new_name']}")
                self.stdout.write(f"  takes edition {entry['pk']}: {', '.join(entry['dids'])}, "
                                  f"{len(entry['outputs'])} outputs, {files} files")
        problems = misread_plan_problems(plan)
        for line in problems:
            self.stdout.write(self.style.WARNING(f'refused: {line}'))
        self.stdout.write(f'{len(plan)} pairs.')
        if not options['apply']:
            self.stdout.write('Dry run: nothing written.')
            return
        if not options['actor'] or not options['reason']:
            raise CommandError('--apply needs --actor and --reason.')
        if problems:
            raise CommandError('Not applied: the plan has problems (above).')
        try:
            apply_fold_misread(pairs, actor=options['actor'], reason=options['reason'],
                               retire_evgen=options['retire_evgen'])
        except (ObjectDoesNotExist, ValidationError) as e:
            raise CommandError('Not applied: ' + '; '.join(getattr(e, 'messages', [str(e)])))
        rebuild_questionnaire_match_cache(updated_by=options['actor'])
        retired = ''.join(f', {label} retired' for label in options['retire_evgen'])
        self.stdout.write(self.style.SUCCESS(f'{len(plan)} pairs folded{retired}.'))
