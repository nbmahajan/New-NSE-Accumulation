import datetime as dt
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

import app
import cloud_runtime
import market_service as market
import prepared_metrics as prepared


class PreparedMetricsTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.old_paths = app.DATA, app.DB
        self.addCleanup(self.restore_paths)
        app.DATA, app.DB = root, root / 'research.db'
        app.init()
        self.days = []
        date = dt.date(2025, 1, 1)
        while len(self.days) < 130:
            if date.weekday() < 5:
                self.days.append(date.isoformat())
            date += dt.timedelta(days=1)
        with app.connect() as c:
            c.execute('INSERT INTO equities VALUES(?,?,?,?)', ('AAA', 'Alpha', '', None))
            for i, day in enumerate(self.days):
                # Keep expiry fixed within each twenty-session block.
                expiry = (dt.date.fromisoformat(self.days[(i // 20) * 20]) + dt.timedelta(days=45)).isoformat()
                for symbol in ('AAA', 'BBB'):
                    if symbol == 'BBB' and i % 17 == 0:
                        continue
                    c.execute('INSERT INTO cash VALUES(?,?,?,?,?,?,?,?,?,?)',
                        (symbol, day, 100, 105, 95, 100+i/10, 10000, 12, 4000+i, 40))
                    for kind, strike, side, oi in [('FUT', 0, '', 1000+i), ('OPT', 100, 'CE', 100+i), ('OPT', 100, 'PE', 150+2*i)]:
                        c.execute('INSERT INTO derivatives VALUES(?,?,?,?,?,?,?,?,?,?,?)',
                            (symbol, day, kind, expiry, strike, side, 100, 100, 50+i, oi, 0))
            app.touch_data(c)

    def restore_paths(self):
        app.DATA, app.DB = self.old_paths

    def test_preparation_and_incremental_update(self):
        sample = self.days[-4:]
        expected = {d: market.build_results(app, d)[0] for d in sample}
        expected_filter = market.filter_history(app, sample[-1], 3)
        self.assertEqual(prepared.prepare(app), 120)
        self.assertEqual(prepared.prepare(app), 0)
        for d in sample:
            actual = market.build_results(app, d)[0]
            for row in actual:
                row.pop('changes')
            self.assertEqual(actual, expected[d])
        self.assertEqual(market.filter_history(app, sample[-1], 3), expected_filter)
        self.assertEqual(len(market.symbol_history(app, 'AAA')['rows']), 130)
        with app.connect() as c:
            c.execute('UPDATE cash SET close=110 WHERE symbol=? AND day=?', ('AAA', sample[-2]))
            app.touch_data(c, sample[-2])
            self.assertFalse(prepared.ready(c))
        expected = market.build_results(app, sample[-1])[0]
        self.assertEqual(prepared.prepare(app), 2)
        actual = market.build_results(app, sample[-1])[0]
        for row in actual:
            row.pop('changes')
        self.assertEqual(actual, expected)

    def test_snapshot_preserves_prepared_metrics(self):
        archive = app.DATA / 'market.zip'
        info = cloud_runtime.make_snapshot(app, archive)
        self.assertEqual(info['prepared_metrics_version'], prepared.VERSION)
        class Destination:
            DATA = app.DATA / 'installed'
            DB = DATA / 'research.db'
            log = staticmethod(lambda message: None)
        Destination.DATA.mkdir()
        cloud_runtime.install_snapshot(Destination, archive, preserve_private=False)
        with closing(sqlite3.connect(Destination.DB)) as c:
            c.row_factory = sqlite3.Row
            self.assertTrue(prepared.ready(c))
            rows = prepared.results(c, self.days[-1])
            self.assertEqual({r['symbol'] for r in rows}, {'AAA', 'BBB'})
            self.assertIn('changes', rows[0])


if __name__ == '__main__':
    unittest.main()
