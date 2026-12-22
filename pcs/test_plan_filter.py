"""The campaign plan's filter axes and one-click views (pcs.views), over
plain rows, and the plan page itself with a filter in its URL."""

import sys
import types
from unittest.mock import patch

from django.http import QueryDict
from django.test import RequestFactory, SimpleTestCase, TestCase
from django.urls import reverse

from pcs import plan_conveners as pcv
from pcs.models import Campaign
from pcs.views import (PLAN_STATUS_SLUGS, _plan_facets, _plan_filter,
                       _plan_filter_context, _plan_views)

KEEP, DEFER = {'choice': 'include'}, {'choice': 'defer'}


def row(pc, state='proposed', groups=('INCLUSIVE',), recs=None, **extra):
    """An assembly row with the fields the facets read."""
    return {'pc': pc, 'requestors': list(groups), 'process': 'DIS',
            'generator': 'pythia8', 'beam': '18x275', 'q2': '',
            'sample': pc, 'expected_events': 1000, 'priority': 1,
            'status': 'below target', 'disposition': 'include',
            'state': state, 'consensus': pcv.consensus(list(groups), recs or {}),
            **extra}


def shown(view, rows, assembly, has_completion=True):
    pairs = {label: pairs for label, pairs, _t
             in _plan_views(assembly, has_completion)}[view]
    query = QueryDict(mutable=True)
    query['f'] = '|'.join(f'{k}:{v}' for k, v in pairs)
    return [r['pc'] for r in _plan_filter(query).apply(
        rows, _plan_facets(assembly, has_completion))]


class PlanViews(SimpleTestCase):
    def test_every_view_names_an_axis_and_a_value_the_page_has(self):
        known = {'astate': {'proposed', 'approved', 'denied', 'since'},
                 'convener': set(pcv.CONSENSUS_ORDER),
                 'status': {slug for slug, _label in PLAN_STATUS_SLUGS},
                 'nev': {'specified', 'unspecified'}, 'priority': {'1'}}
        for assembly, completion in ((True, True), (False, True), (False, False)):
            keys = {f.key for f in _plan_facets(assembly, completion)}
            for label, pairs, title in _plan_views(assembly, completion):
                with self.subTest(view=label, completion=completion):
                    self.assertTrue(title)
                    for key, value in pairs:
                        self.assertIn(key, keys)
                        self.assertIn(value, known[key])

    def test_assembly_views_part_the_undecided_rows(self):
        two = ('INCLUSIVE', 'EDT')
        rows = [
            row('waiting'),
            row('partial', groups=two, recs={'EDT': KEEP}),
            row('agree', groups=two, recs={'EDT': KEEP, 'INCLUSIVE': KEEP}),
            row('differ', groups=two, recs={'EDT': KEEP, 'INCLUSIVE': DEFER}),
            row('differ-one-missing', groups=two + ('JETS_HF',),
                recs={'EDT': KEEP, 'INCLUSIVE': DEFER}),
            row('nogroup', groups=()),
            row('done', state='approved', groups=two,
                recs={'EDT': KEEP, 'INCLUSIVE': DEFER}),
            row('reopened', state='approved', since_groups=['EDT']),
        ]
        self.assertEqual(shown('Recommendation missing', rows, True),
                         ['waiting', 'partial'])
        self.assertEqual(shown('Conveners differ', rows, True),
                         ['differ', 'differ-one-missing'])
        self.assertEqual(shown('Conveners agree', rows, True), ['agree'])
        self.assertEqual(shown('Undecided', rows, True),
                         [r['pc'] for r in rows if r['state'] == 'proposed'])
        self.assertEqual(shown('Change asked for', rows, True), ['reopened'])

    def test_plan_views(self):
        rows = [row('p1'), row('p2', priority=2), row('done', status='complete'),
                row('none', expected_events=None, priority=None,
                    status='not started')]
        self.assertEqual(shown('Below target', rows, False), ['p1', 'p2'])
        self.assertEqual(shown('Priority 1, below target', rows, False), ['p1'])
        self.assertEqual(shown('No target recorded', rows, False), ['none'])


class PlanFilterContext(SimpleTestCase):
    def context(self, query=''):
        request = RequestFactory().get('/pcs/plan/?' + query)
        return _plan_filter_context(
            _plan_filter(request.GET), [row('a')], _plan_facets(True),
            request, assembly=True, has_completion=True)

    def test_count_and_chips_are_pinned_and_the_views_offered(self):
        ctx = self.context()
        self.assertTrue(ctx['pin'])
        self.assertEqual([v['label'] for v in ctx['views']],
                         [label for label, _p, _t in _plan_views(True)])

    def test_a_swf_monitor_without_views_gets_the_former_call(self):
        from monitor_app import inclusive_filter as real

        old = types.ModuleType('monitor_app.inclusive_filter')
        old.Facet, old.InclusiveFilter = real.Facet, real.InclusiveFilter
        with patch.dict(sys.modules, {'monitor_app.inclusive_filter': old}):
            ctx = self.context()
        self.assertFalse(ctx['pin'])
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
                self.assertContains(response, 'No target recorded')
