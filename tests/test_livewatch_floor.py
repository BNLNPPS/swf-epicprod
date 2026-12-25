"""The live watch's floor (docs/EPICPROD_ASSESSMENTS.md, The live watch)."""
import unittest
from datetime import datetime, timedelta, timezone

from swf_epicprod.livewatch import evidence, spec

NOW = datetime(2026, 12, 25, 21, 25, tzinfo=timezone.utc)
HARMLESS = 'system_status_refresh@ops-agent~c8320aca'


def group(key=HARMLESS, **fields):
    return dict({'key': key, 'count_24h': 0, 'days_7d': 4, 'ok_since_failure': 900,
                 'hours_since_failure': 70.0}, **fields)


class FloorTests(unittest.TestCase):
    def test_stopped_failure_without_cost_is_set_aside(self):
        verdict, reasons, aside = spec.floor([group()], [])
        self.assertEqual((verdict, reasons), ('ok', []))
        self.assertIn('failing on 4 days of 7; 900 successes', aside[0])

    def test_recent_blip_with_three_successes_is_set_aside(self):
        item = group(count_24h=3, ok_since_failure=3, hours_since_failure=0.3)
        flap = {'key': 'system_status_refresh@ops-agent', 'turns_24h': 3,
                'ok_since_failure': 3, 'hours_since_failure': 0.3}
        self.assertEqual(spec.floor([item], [flap])[0], 'ok')

    def test_failure_still_going_holds_the_floor(self):
        for since, hours in ((0, 9.0), (2, 0.2), (None, None)):
            item = group(ok_since_failure=since, hours_since_failure=hours)
            self.assertEqual(spec.floor([item], [])[0], 'attention')

    def test_nightly_action_stops_with_one_success_after_the_window(self):
        key = 'progress_refresh@ops-agent~1'
        self.assertEqual(spec.floor([group(key, ok_since_failure=1, hours_since_failure=4.0)], [])[0], 'ok')
        self.assertEqual(spec.floor([group(key, ok_since_failure=1, hours_since_failure=3.9)], [])[0],
                         'attention')

    def test_on_demand_action_stops_with_time_alone(self):
        self.assertLessEqual(spec.ON_DEMAND, spec.NO_PRODUCTION)
        for hours, wanted in ((4.0, 'ok'), (3.9, 'attention')):
            item = group('payload_log_fetch@ops-agent~1', count_24h=3, ok_since_failure=0,
                         hours_since_failure=hours)
            self.assertEqual(spec.floor([item], [])[0], wanted)

    def test_production_action_holds_the_floor_though_it_works_again(self):
        for action in ('stash_drain', 'front_cycle', 'registrar', 'an_action_added_later'):
            verdict, reasons, aside = spec.floor([group(f'{action}@ops-agent~1')], [])
            self.assertEqual((verdict, len(reasons), aside), ('attention', 1, []))

    def test_since_failure_reads_an_action_across_components(self):
        def row(hours, instance, action='front_cycle'):
            return (NOW - timedelta(hours=hours), instance, {'action': action, 'outcome': 'timeout'}, '')
        asked = []

        def successes(action, since):
            asked.append((action, since))
            return 7
        out = evidence.since_failure([row(5, 'ops-agent'), row(2, 'front')], successes, NOW)
        self.assertEqual(out, {'front_cycle': {'ok_since_failure': 7, 'hours_since_failure': 2.0}})
        self.assertEqual(asked, [('front_cycle', NOW - timedelta(hours=2))])

    def test_failures_of_test_outputs_alone_are_left_out(self):
        refused = ("{} unanswered, tried again next pass: add_files_to_datasets: Error related to file "
                   "consistency.\nDetails: bytes mismatch for 'epic:{}': 2638629!=393308656")
        test, reco = '/TEST/canary/a/x.0000.try3.root', '/RECO/26.12.1/epic_craterlake/x.root'
        for reason, wanted in ((refused.format(1, test), True), (refused.format(2, test), False),
                               (refused.format(1, reco), False),
                               (f'{test}: refused; {reco}: refused', False),
                               (f'{test}: registration refused', True),
                               ('timed out after 120s', False), ('', False)):
            self.assertIs(evidence.tests_only({'reason': reason}), wanted, reason)

    def test_a_set_aside_failure_need_not_be_judged_and_ok_is_accepted(self):
        verdict, reasons, aside = spec.floor([group()], [])
        bundle = {'failure_groups': [group()], 'flapping': [],
                  'floor': {'verdict': verdict, 'reasons': reasons, 'set_aside': aside}}
        artifact = {'schema_version': spec.SCHEMA_VERSION, 'verdict': 'ok', 'noise': [],
                    'recurring': [], 'missing': [], 'narration': 'Nothing recurs unresolved.',
                    'generation_report': {'consulted': [], 'investigation': [], 'problems': [],
                                          'unavailable': []}}
        self.assertEqual(spec.validate_artifact(artifact, bundle), [])
        self.assertIn('Set aside, stopped without cost to production', spec.render_report(bundle, artifact))
        self.assertIn('FLOOR.set_aside', spec.system_prompt_text())


if __name__ == '__main__':
    unittest.main()
