"""Supersede configurations that state no afterburner preset by the ones that
name it, or that have no edition and only the import's placeholder generator,
and correct a preset on a draft evgen tag (pcs.edition_repair). Dry run unless
--apply."""
from django.core.exceptions import ObjectDoesNotExist, ValidationError
from django.core.management.base import BaseCommand, CommandError

from pcs.edition_repair import apply_supersede, correct_preset, plan_supersede


class Command(BaseCommand):
    help = ('Supersede physics configurations that produced nothing by the ones of the '
            'same sample whose evgen tag names the afterburner preset, or, for one with no '
            'edition, whose generator is not the import\'s placeholder; or put the right '
            'preset on a draft evgen tag. Dry run unless --apply.')

    def add_arguments(self, parser):
        parser.add_argument('--pair', action='append', default=[], dest='pairs',
                            metavar='OLD=KEPT',
                            help='Physics configuration labels, pcNN=pcMM (repeat for each).')
        parser.add_argument('--preset', action='append', default=[], dest='presets',
                            metavar='TAG=PRESET',
                            help='An evgen tag and the preset its samples were converted with.')
        parser.add_argument('--apply', action='store_true',
                            help='Write. Without it nothing is written.')
        parser.add_argument('--actor', default='', help='Who acts; required with --apply.')
        parser.add_argument('--reason', default='',
                            help='Recorded with every change; required with --apply.')

    def handle(self, **options):
        pairs, presets = ([tuple(x.split('=')) for x in options[k]] for k in ('pairs', 'presets'))
        if any(len(x) != 2 or not all(x) for x in pairs + presets) or not pairs + presets:
            raise CommandError('Give --pair pcNN=pcMM or --preset eNN=<preset>.')
        who = {'actor': options['actor'], 'reason': options['reason']}
        apply = options['apply']
        if apply and not all(who.values()):
            raise CommandError('--apply needs --actor and --reason.')
        try:
            for entry in (apply_supersede(pairs, **who) if apply and pairs
                          else plan_supersede(pairs)):
                self.stdout.write(f"{entry['pc']} superseded by {entry['kept']}; tasks "
                                  f"{entry['tasks']} end, replaced by {entry['replaced_by']}")
                if entry['placeholder']:
                    self.stdout.write(f"  the generator of {entry['pc']} is the import's "
                                      'placeholder and it has no edition')
                for line in entry['problems']:
                    self.stdout.write(self.style.WARNING(f'  refused: {line}'))
            for tag, preset in presets:
                for label, (before, after) in correct_preset(
                        tag, preset, apply=apply, **who).items():
                    self.stdout.write(f'{label}: {before} becomes {after}')
        except (ObjectDoesNotExist, ValidationError) as e:
            raise CommandError('Not applied: ' + '; '.join(getattr(e, 'messages', [str(e)])))
        self.stdout.write('Written.' if apply else 'Dry run: nothing written.')
