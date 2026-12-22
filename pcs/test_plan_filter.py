"""The campaign plan's filter axes (pcs.views) over plain rows, and the plan
page itself with a filter in its URL."""

from django.http import QueryDict
from django.test import RequestFactory, SimpleTestCase, TestCase
from django.urls import reverse

from pcs import plan_conveners as pcv
from pcs.models import Campaign
from pcs.views import (_assembly_filter, _plan_facets, _plan_filter,
                       _plan_evidence, _plan_filter_context,
                       _plan_only_edition)

KEEP, DEFER = {'choice': 'include'}, {'choice': 'defer'}


def row(pc, state='proposed', groups=('INCLUSIVE',), recs=None, **extra):
    """An assembly row with the fields the facets read."""
    return {'pc': pc, 'requestors': list(groups), 'process': 'DIS',
            'generator': 'pythia8', 'beam': '18x275', 'q2': '',
            'sample': pc, 'expected_events': 1000, 'priority': 1,
            'status': 'below target', 'disposition': 'include',
            'state': state, 'stage': 'decide', 'choice': '', 'consensus': pcv.consensus(list(groups), recs or {}),
            **extra}


def shown(pairs, rows, assembly=True):
    query = QueryDict(mutable=True)
    query['f'] = pairs
    flt = (_assembly_filter if assembly else _plan_filter)(query)
    return [r['pc'] for r in flt.apply(rows, _plan_facets(assembly))]


class AssemblyFilter(SimpleTestCase):
    def test_no_axis_repeats_another(self):
        keys = [f.key for f in _plan_facets(True)]
        self.assertEqual(len(keys), len(set(keys)))
        self.assertNotIn('astate', keys)
        self.assertNotIn('dispo', keys)

    def test_what_the_rows_are_found_by(self):
        two = ('INCLUSIVE', 'EDT')
        rows = [
            row('waiting'),
            row('differ', groups=two, recs={'EDT': KEEP, 'INCLUSIVE': DEFER}),
            row('ready', groups=(), choice='include'),
            row('kept', state='approved', stage='draft', since_groups=['EDT']),
            row('denied', state='denied', stage='aside'),
        ]
        self.assertEqual(shown('stage:decide', rows), ['waiting', 'differ', 'ready'])
        self.assertEqual(shown('decision:open', rows), ['waiting', 'differ'])
        self.assertEqual(shown('decision:include', rows), ['ready', 'kept'])
        self.assertEqual(shown('decision:denied', rows), ['denied'])
        self.assertEqual(shown('convener:differ', rows), ['differ'])
        self.assertEqual(shown('convener:since', rows), ['kept'])

    def test_an_earlier_link_still_selects(self):
        rows = [row('p', generator='pythia6 6-eic.1.0.0', q2='minQ2=10', sample='GoldCt.5um'),
                row('q', state='approved', stage='draft', since_groups=['EDT'],
                    generator='pythia8 8.3')]
        for pairs, want in (('astate:proposed', ['p']), ('astate:since', ['q']),
                            ('astate:approved', ['q']), ('dispo:include', ['q']),
                            ('generator:pythia6 6-eic.1.0.0', ['p']),
                            ('generator:pythia6-eic 1.0.0', ['p']),
                            ('q2:minQ2=10', ['p']), ('q2:q2_10toINF', ['p']),
                            ('sample:GoldCoat.5um', ['p'])):
            with self.subTest(pairs=pairs):
                self.assertEqual(shown(pairs, rows), want)


class PlanFilter(SimpleTestCase):
    def test_the_results_axes(self):
        rows = [row('p1'), row('p2', priority=2), row('done', status='complete'),
                row('none', expected_events=None, priority=None, status='not started')]
        self.assertEqual(shown('status:below-target', rows, False), ['p1', 'p2'])
        self.assertEqual(shown('priority:1|status:below-target', rows, False), ['p1'])
        self.assertEqual(shown('nev:unspecified', rows, False), ['none'])

    def test_the_two_views_share_their_axes_and_spellings(self):
        """A selection on a shared axis finds the same rows in both views,
        in today's spelling and in an earlier link's."""
        rows = [row('p', generator='pythia6 6-eic.1.0.0', q2='minQ2=10', sample='GoldCt.5um'),
                row('q', generator='pythia8 8.3', beam='', sample='x_10x100')]
        plan, results = ({f.key for f in _plan_facets(a)} for a in (True, False))
        self.assertEqual(results - plan, {'status'})
        for pairs, want in (('generator:pythia6 6-eic.1.0.0', ['p']),
                            ('generator:pythia6-eic 1.0.0', ['p']),
                            ('q2:q2_10toINF', ['p']), ('sample:GoldCoat.5um', ['p']),
                            ('beam:10x100', ['q']), ('process:DIS', ['p', 'q'])):
            for assembly in (True, False):
                with self.subTest(pairs=pairs, assembly=assembly):
                    self.assertEqual(shown(pairs, rows, assembly), want)

    def test_a_link_that_names_one_status_presses_its_box(self):
        flt = _plan_filter(QueryDict('status=below-target&priority=1'))
        self.assertEqual((flt.selections, flt.narrow),
                         ([('status', 'below-target')], [('priority', '1')]))
        rows = [row('p1'), row('p2', priority=2), row('done', status='complete')]
        self.assertEqual([r['pc'] for r in flt.apply(rows, _plan_facets(False))], ['p1'])

    def test_without_a_completion_record_status_alone_is_no_axis(self):
        """A priority ticked on the plan still selects on the results."""
        keys = [f.key for f in _plan_facets(False, False)]
        self.assertNotIn('status', keys)
        self.assertIn('priority', keys)


class Evidence(SimpleTestCase):
    def test_the_plan_leaves_the_last_campaigns_delivery_to_its_results(self):
        for text, want in (
                ('26.07: complete, delivered 2,000 of target 1,000', ''),
                ('26.07: not started, delivered 0; requested 5,000; decided hold',
                 'requested 5,000; decided hold'),
                ('composed in 26.12 via PCS', 'composed in 26.12 via PCS'),
                ('', ''), (None, '')):
            with self.subTest(text):
                self.assertEqual(_plan_evidence(text), want)


class OnlyEdition(SimpleTestCase):
    def test_a_row_with_one_edition_names_it(self):
        one = [{'edition': '26.07.1', 'events': 5}]
        for want, row_ in (
                ('26.07.1', {'delivered_events': 5, 'headline_edition': '26.07.1'}),
                ('26.07.1', {'delivered_events': 5, 'delivered_editions': one}),
                ('26.07.3', {'delivered_events': 0, 'headline_edition': '26.07.3'}),
                # listed beneath, no record, or a total of editions unnamed
                ('', {'delivered_events': 5, 'headline_edition': '26.07.3', 'delivered_split': one * 2}),
                ('', {'delivered_events': None, 'headline_edition': '26.07.1'}),
                ('', {'delivered_events': 5, 'delivered_editions': one * 2})):
            with self.subTest(row_):
                self.assertEqual(_plan_only_edition(row_), want)


class PlanFilterContext(SimpleTestCase):
    def context(self, query=''):
        request = RequestFactory().get('/pcs/plan/?' + query)
        return _plan_filter_context(
            _assembly_filter(request.GET), [row('a')], _plan_facets(True), request)

    def test_count_and_chips_are_pinned_and_no_views_offered(self):
        ctx = self.context()
        self.assertTrue(ctx['pin'])
        self.assertEqual(ctx['views'], [])

    def test_a_priority_that_only_looks_like_a_number_is_no_error(self):
        self.context('f=priority:%C2%B2')


class PlanPage(TestCase):
    def test_the_page_renders_with_a_filter_in_the_url(self):
        Campaign.objects.create(name='99.01', lifecycle='current')
        for query in ('', '&f=beam:18x275|beam:10x100', '&n=priority:1',
                      '&f=nosuch:x&match=all'):
            with self.subTest(query=query):
                response = self.client.get(
                    reverse('pcs:pcs_campaign_plan') + '?campaign=99.01' + query)
                self.assertEqual(response.status_code, 200)
                self.assertContains(response, 'data-if-pin="1"')
