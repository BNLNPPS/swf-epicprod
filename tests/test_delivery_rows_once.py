"""Each manifest row counted once in the delivery record, by its latest
try (swf_epicprod.analytics.delivery_daily.count_each_row_once), keyed by
pcs.commands.reco_row_try."""
import datetime as dt
import unittest

from pcs.commands import reco_row_key, reco_row_try
from swf_epicprod.analytics.delivery_daily import count_each_row_once

BASE = '/RECO/26.07.1/epic_craterlake/EXCLUSIVE/UPSILON/1S/9x275/hiDiv'
TRY2 = '/RECO/26.07.1/epic_craterlake/try2/EXCLUSIVE/UPSILON/1S/9x275/hiDiv'
TRY3 = TRY2.replace('/try2/', '/try3/')
TRY9 = TRY2.replace('/try2/', '/try9/')
TRY10 = TRY2.replace('/try2/', '/try10/')


def t(hour):
    return dt.datetime(2026, 9, 21, hour, tzinfo=dt.timezone.utc)


def f(location, chunk, hour, nbytes=100):
    return (f'{location}/upsilon_run000.{chunk:04d}.eicrecon.edm4eic.root',
            '26.07', t(hour), nbytes)


class RowsOnce(unittest.TestCase):

    def test_key_is_the_same_across_tries(self):
        self.assertEqual(reco_row_key(f(BASE, 7, 1)[0]), reco_row_key(f(TRY2, 7, 1)[0]))
        self.assertEqual(reco_row_key(f(BASE, 7, 1)[0]),
                         ('26.07.1', 'epic_craterlake', 'EXCLUSIVE/UPSILON/1S/9x275/hiDiv',
                          'upsilon_run000', '0007'))
        self.assertIsNone(reco_row_key('/SIMU/26.07.1/epic_craterlake/x/y.0001.edm4hep.root'))

    def test_try_number_is_read_from_the_path(self):
        self.assertEqual(reco_row_try(f(BASE, 7, 1)[0])[1], 1)
        self.assertEqual(reco_row_try(f(TRY2, 7, 1)[0])[1], 2)
        self.assertEqual(reco_row_try(f(TRY10, 7, 1)[0])[1], 10)
        self.assertEqual(reco_row_try('/SIMU/26.07.1/epic_craterlake/x/y.0001.edm4hep.root'),
                         (None, None))
        prefix = 'Bkg_Exact1S_2us_e_only/GoldCt/10um'
        mixed = f'/RECO/26.07.1/epic_craterlake/{prefix}/try3/EXCLUSIVE/UPSILON/1S/9x275/hiDiv'
        self.assertEqual(reco_row_try(f(mixed, 7, 1)[0], prefix),
                         (reco_row_key(f(BASE, 7, 1)[0]), 3))

    def test_diverted_copy_is_the_same_row(self):
        # A retry's output registered under a derived name (the attempt's
        # mark after the chunk) is a second copy of the row, not a new one.
        # Both are of one try, so the later registration stands.
        diverted = (f'{TRY2}/upsilon_run000.0007.p4614093.eicrecon.edm4eic.root', '26.07', t(5), 100)
        self.assertEqual(reco_row_key(diverted[0]), reco_row_key(f(TRY2, 7, 1)[0]))
        kept, dup = count_each_row_once([f(TRY2, 7, 1), diverted])
        self.assertEqual(([r[0] for r in kept], dup), ([diverted[0]], {TRY2: 1}))

    def test_latest_try_stands(self):
        # Chunk 1 was run in the base and again in try2; chunk 2 only in
        # the base; chunk 3 only in try2.
        records = [f(BASE, 1, 1), f(TRY2, 1, 3), f(BASE, 2, 1), f(TRY2, 3, 4)]
        kept, dup = count_each_row_once(records)
        self.assertEqual(sorted(r[0] for r in kept),
                         sorted([f(TRY2, 1, 3)[0], f(BASE, 2, 1)[0], f(TRY2, 3, 4)[0]]))
        self.assertEqual(dup, {BASE: 1})

    def test_try_outranks_registration_time(self):
        # The base copy registered after the rerun's is still the earlier try.
        kept, dup = count_each_row_once([f(BASE, 1, 9), f(TRY2, 1, 3)])
        self.assertEqual(([r[0] for r in kept], dup), ([f(TRY2, 1, 3)[0]], {BASE: 1}))

    def test_highest_of_several_tries_stands(self):
        records = [f(BASE, 1, 1), f(TRY3, 1, 2), f(TRY2, 1, 5)]
        kept, dup = count_each_row_once(records)
        self.assertEqual(([r[0] for r in kept], dup),
                         ([f(TRY3, 1, 2)[0]], {BASE: 1, TRY2: 1}))

    def test_tries_compare_as_numbers(self):
        kept, dup = count_each_row_once([f(TRY9, 1, 5), f(TRY10, 1, 1)])
        self.assertEqual(([r[0] for r in kept], dup), ([f(TRY10, 1, 1)[0]], {TRY9: 1}))

    def test_row_of_one_try_stands_whatever_its_neighbours(self):
        # A later try that reran other rows takes nothing from this one.
        records = [f(BASE, 5, 1), f(TRY2, 6, 3), f(TRY3, 7, 4)]
        kept, dup = count_each_row_once(records)
        self.assertEqual((sorted(r[0] for r in kept), dup),
                         (sorted(r[0] for r in records), {}))

    def test_same_try_is_settled_by_registration_not_by_name(self):
        # The plain copy registered after the diverted one stands, though
        # its name sorts first.
        diverted = (f'{TRY2}/upsilon_run000.0007.p4614093.eicrecon.edm4eic.root', '26.07', t(1), 100)
        plain = f(TRY2, 7, 5)
        self.assertLess(plain[0], diverted[0])
        kept, dup = count_each_row_once([diverted, plain])
        self.assertEqual(([r[0] for r in kept], dup), ([plain[0]], {TRY2: 1}))

    def test_same_try_and_time_is_settled_by_name(self):
        # Rucio registers to the second, so two copies can share a time;
        # the choice is then the same on every build, whatever the order
        # the inventory lists them in.
        low = (f'{TRY2}/upsilon_run000.0007.p1000.eicrecon.edm4eic.root', '26.07', t(1), 100)
        high = (f'{TRY2}/upsilon_run000.0007.p999.eicrecon.edm4eic.root', '26.07', t(1), 100)
        self.assertLess(low[0], high[0])
        for records in ([low, high], [high, low]):
            kept, dup = count_each_row_once(records)
            self.assertEqual(([r[0] for r in kept], dup), ([high[0]], {TRY2: 1}))

    def test_try1_segment_is_the_first_try(self):
        # A try1 segment and no segment are both the first try, so
        # registration settles them, either way round.
        try1 = TRY2.replace('/try2/', '/try1/')
        kept, dup = count_each_row_once([f(BASE, 1, 1), f(try1, 1, 5)])
        self.assertEqual(([r[0] for r in kept], dup), ([f(try1, 1, 5)[0]], {BASE: 1}))
        kept, dup = count_each_row_once([f(BASE, 1, 5), f(try1, 1, 1)])
        self.assertEqual(([r[0] for r in kept], dup), ([f(BASE, 1, 5)[0]], {try1: 1}))

    def test_versions_are_separate_deliveries(self):
        other = BASE.replace('26.07.1', '26.07.3')
        kept, dup = count_each_row_once([f(BASE, 1, 1), f(other, 1, 2)])
        self.assertEqual((len(kept), dup), (2, {}))

    def test_non_reco_files_pass(self):
        simu = ('/SIMU/26.07.1/epic_craterlake/x/y.0001.edm4hep.root', '26.07', t(1), 5)
        kept, dup = count_each_row_once([simu, simu])
        self.assertEqual((len(kept), dup), (2, {}))

    def test_prefixed_task_rows_counted_once_across_tries(self):
        # A background-mixed task's base and try2 copies of a row are one
        # row once each location is keyed with the task's prefix.
        prefix = 'Bkg_Exact1S_2us_e_only/GoldCt/10um'
        tail = 'EXCLUSIVE/UPSILON/1S/9x275/hiDiv'
        base = f'/RECO/26.07.1/epic_craterlake/{prefix}/{tail}'
        try2 = f'/RECO/26.07.1/epic_craterlake/{prefix}/try2/{tail}'
        records = [f(base, 7, 1), f(try2, 7, 3), f(try2, 8, 3)]
        kept, dup = count_each_row_once(records)
        self.assertEqual((len(kept), dup), (3, {}))
        prefixes = {base.strip('/'): prefix, try2.strip('/'): prefix}
        kept, dup = count_each_row_once(records, prefixes)
        self.assertEqual(sorted(r[0] for r in kept), sorted([f(try2, 7, 3)[0], f(try2, 8, 3)[0]]))
        self.assertEqual(dup, {base: 1})
        # The try decides for a prefixed task too: its base copy
        # registered after the rerun's is still the earlier try.
        kept, dup = count_each_row_once([f(base, 7, 9), f(try2, 7, 3)], prefixes)
        self.assertEqual(([r[0] for r in kept], dup), ([f(try2, 7, 3)[0]], {base: 1}))


if __name__ == '__main__':
    unittest.main()
