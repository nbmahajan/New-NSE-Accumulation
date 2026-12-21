import datetime as dt
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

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

    def test_compact_snapshot_preserves_all_displayed_metrics(self):
        prepared.prepare(app)
        displayed = self.days[-45:]
        expected = {d: market.build_results(app, d)[0] for d in displayed}
        expected_filter = market.filter_history(app, displayed[-1], 45)
        archive = app.DATA / 'compact.zip'
        info = cloud_runtime.make_snapshot(app, archive)
        self.assertEqual(info['displayed_sessions'], 45)
        self.assertEqual(info['retained_cash_sessions'], 109)
        self.assertEqual(info['retained_derivative_sessions'], 50)

        class Destination:
            DATA = app.DATA / 'compact'
            DB = DATA / 'research.db'
            log = staticmethod(lambda message: None)
        Destination.DATA.mkdir()
        cloud_runtime.install_snapshot(Destination, archive, preserve_private=False)
        with patch.object(app, 'DATA', Destination.DATA), patch.object(app, 'DB', Destination.DB), patch.object(app, 'HOSTED', True):
            with app.connect() as c:
                self.assertEqual(c.execute('SELECT COUNT(DISTINCT day) FROM cash').fetchone()[0], 109)
                self.assertEqual(c.execute('SELECT COUNT(*) FROM prepared_days').fetchone()[0], 45)
            for day in displayed:
                self.assertEqual(market.build_results(app, day)[0], expected[day])
            self.assertEqual(market.filter_history(app, displayed[-1], 45), expected_filter)
            self.assertEqual(len(market.symbol_history(app, 'AAA')['rows']), 45)
            with self.assertRaises(ValueError):
                market.build_results(app, self.days[-46])
            # Rebuild after changing a warm-up date and compare with raw calculations.
            with app.connect() as c:
                c.execute('UPDATE cash SET delivery=6000 WHERE symbol=? AND day=?', ('AAA', self.days[-49]))
                c.execute("UPDATE derivatives SET oi=800 WHERE symbol=? AND day=? AND kind='FUT'", ('AAA', self.days[-50]))
                app.touch_data(c, self.days[-50])
            raw = {d: market.build_results(app, d)[0] for d in (displayed[0], displayed[-1])}
            previous = market.build_results(app, self.days[-46], calculation_only=True)[0]
            previous = {r['symbol']: r for r in previous}
            first_changes = {r['symbol']: prepared.changes(r, previous.get(r['symbol'])) for r in raw[displayed[0]]}
            prepared.prepare(app)
            for day, rows in raw.items():
                actual = market.build_results(app, day)[0]
                if day == displayed[0]:
                    self.assertEqual({r['symbol']: r['changes'] for r in actual}, first_changes)
                for row in actual:
                    row.pop('changes')
                self.assertEqual(actual, rows)

            next_day = (dt.date.fromisoformat(self.days[-1]) + dt.timedelta(days=3)).isoformat()
            with app.connect() as c:
                c.execute('INSERT INTO cash SELECT symbol,?,open,high,low,close,volume,turnover,delivery,delivery_pct FROM cash WHERE day=?', (next_day, self.days[-1]))
                c.execute('INSERT INTO derivatives SELECT symbol,?,kind,expiry,strike,side,close,settle,volume,oi,oi_change FROM derivatives WHERE day=?', (next_day, self.days[-1]))
                app.touch_data(c, next_day)
            raw_latest = market.build_results(app, next_day)[0]
            self.assertEqual(prepared.prepare(app), 1)
            latest = market.build_results(app, next_day)[0]
            for row in latest:
                row.pop('changes')
            self.assertEqual(latest, raw_latest)


if __name__ == '__main__':
    unittest.main()
