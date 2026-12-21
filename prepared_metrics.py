"""Daily dashboard metrics, prepared once and reused by local and hosted views."""
import json
import math

VERSION = '1'
SESSIONS = 120
HOSTED_SESSIONS = 45


def display_dates(c, dates):
    """Hide calculation-only warm-up sessions in a compact market copy."""
    limit = setting(c, 'dashboard_display_sessions')
    return dates[-int(limit):] if limit and int(limit) > 0 else dates


def ensure_tables(c):
    c.executescript('''
        CREATE TABLE IF NOT EXISTS prepared_metrics(
            symbol TEXT NOT NULL, day TEXT NOT NULL, row_json TEXT NOT NULL,
            pcr1d REAL, pcr_volume1d REAL, futures1d REAL, futures5d REAL,
            delivery_ratio REAL, coverage TEXT, PRIMARY KEY(symbol,day));
        CREATE INDEX IF NOT EXISTS prepared_metrics_day ON prepared_metrics(day);
        CREATE TABLE IF NOT EXISTS prepared_days(day TEXT PRIMARY KEY);
    ''')


def setting(c, key, default=None):
    row = c.execute('SELECT value FROM settings WHERE key=?', (key,)).fetchone()
    return row[0] if row else default


def ready(c):
    return (setting(c, 'prepared_metrics_version') == VERSION and
            setting(c, 'prepared_metrics_revision') is not None and
            setting(c, 'prepared_metrics_revision') == setting(c, 'data_revision', '0') and
            setting(c, 'prepared_dirty_from') is None)


def store_stats(c):
    row = c.execute('SELECT MIN(day),MAX(day),COUNT(*),COUNT(DISTINCT symbol),COUNT(DISTINCT day) FROM cash').fetchone()
    cash = dict(zip(('first','latest','records','symbols','sessions'), row))
    row = c.execute('SELECT MIN(day),MAX(day),COUNT(*),COUNT(DISTINCT day) FROM derivatives').fetchone()
    fo = dict(zip(('first','latest','records','sessions'), row))
    c.execute('INSERT OR REPLACE INTO settings VALUES(?,?)', ('prepared_market_stats', json.dumps(dict(cash=cash, fo=fo))))


def stats(c):
    if not ready(c):
        return None
    value = setting(c, 'prepared_market_stats')
    return json.loads(value) if value else None


def mark_dirty(c, day=None):
    # A changed master or an unknown import can affect the entire window.
    earliest = day or '0000-00-00'
    previous = setting(c, 'prepared_dirty_from')
    if previous:
        earliest = min(previous, earliest)
    c.execute('INSERT OR REPLACE INTO settings VALUES(?,?)', ('prepared_dirty_from', earliest))


def _change(current, prior, field, value):
    if not current or not prior or not current.get(field) or current.get(field) != prior.get(field):
        return None
    try:
        before = float(prior.get(value) or 0)
        now = float(current.get(value) or 0)
        return (now / before - 1) * 100 if before > 0 and math.isfinite(before) and math.isfinite(now) else None
    except (TypeError, ValueError):
        return None


def changes(row, prior):
    opt, old_opt = row.get('options'), (prior or {}).get('options')
    fut, old_fut = row.get('futures'), (prior or {}).get('futures')
    return dict(pcr1d=_change(opt, old_opt, 'expiry', 'put_call_oi'),
                pcr_volume1d=_change(opt, old_opt, 'expiry', 'put_call_volume'),
                futures1d=_change(fut, old_fut, 'expiry', 'oi'))


def prepare(app, progress=None):
    """Refresh the latest window from raw data, starting at the earliest changed date."""
    import market_service as market
    with app.connect() as c:
        ensure_tables(c)
        c.execute('BEGIN IMMEDIATE')
        revision = setting(c, 'data_revision', '0')
        if ready(c):
            return 0
        dates = [r[0] for r in c.execute('SELECT DISTINCT day FROM cash ORDER BY day')]
        if not dates:
            raise ValueError('Load market data before preparing metrics.')
        window = display_dates(c, dates)[-SESSIONS:]
        dirty = setting(c, 'prepared_dirty_from')
        if setting(c, 'prepared_metrics_version') != VERSION or not dirty:
            dirty = window[0]
        existing = {r[0] for r in c.execute('SELECT day FROM prepared_days')}
        targets = [d for d in window if d >= dirty or d not in existing]
        if not targets:
            targets = list(window)
        first = dates.index(targets[0])
        last = len(dates) - 1
        # Include the preceding session for 1D comparisons and 64 sessions for delivery.
        needed = max(0, first - 1)
        cash_start = dates[max(0, needed - 64)]
        derivative_start = dates[max(0, needed - 5)]
        equities = {r['symbol']: (r['name'], r['listed']) for r in c.execute('SELECT * FROM equities')}
        first_cash = {r[0]: r[1] for r in c.execute('SELECT symbol,MIN(day) FROM cash GROUP BY symbol')}
        symbols = sorted(set(equities) | set(first_cash))
        first_equity = min((listed or '0000-00-00' for _, listed in equities.values()), default='9999-12-31')
        target_set = set(targets)
        c.execute('DELETE FROM prepared_metrics WHERE day<?', (window[0],))
        c.execute('DELETE FROM prepared_days WHERE day<?', (window[0],))
        for d in targets:
            c.execute('DELETE FROM prepared_metrics WHERE day=?', (d,))
            c.execute('DELETE FROM prepared_days WHERE day=?', (d,))
        if progress:
            progress.stage('Preparing daily dashboard metrics', len(symbols), 'symbols')
        else:
            app.log(f'Preparing daily dashboard metrics · {len(targets)} sessions.')
        for position, symbol in enumerate(symbols, 1):
            history = [dict(r) for r in c.execute('SELECT * FROM cash WHERE symbol=? AND day>=? AND day<=? ORDER BY day', (symbol, cash_start, dates[-1]))]
            derivatives = {}
            for r in c.execute('SELECT * FROM derivatives WHERE symbol=? AND day>=? AND day<=? ORDER BY day,kind,expiry', (symbol, derivative_start, dates[-1])):
                derivatives.setdefault(r['day'], []).append(dict(r))
            lots = {(r['day'], r['expiry']): r['lot'] for r in c.execute('SELECT day,expiry,lot FROM contract_lots WHERE symbol=? AND day>=? AND day<=?', (symbol, derivative_start, dates[-1]))}
            name, listed = equities.get(symbol, ('', '9999-12-31'))
            prior = None
            output = []
            for i in range(needed, last + 1):
                d = dates[i]
                lower = dates[max(0, i - 64)]
                cash = [r for r in history if lower <= r['day'] <= d]
                in_universe = ((symbol in equities and (not listed or listed <= d)) or
                    (bool(cash) if first_equity <= d else first_cash.get(symbol, '9999-12-31') <= d))
                if not in_universe:
                    prior = None
                    continue
                reference = dates[i - 5] if i >= 5 else None
                rows = derivatives.get(d, []) + (derivatives.get(reference, []) if reference else [])
                company = name if not listed or listed <= d else ''
                row = market._build_row(symbol, company, d, cash, rows, dates[max(0, i-5):i+1], lots)
                row['changes'] = changes(row, prior)
                if d in target_set:
                    ch = row['changes']
                    output.append((symbol, d, json.dumps(row, separators=(',', ':'), allow_nan=False),
                        ch['pcr1d'], ch['pcr_volume1d'], ch['futures1d'],
                        (row['futures'] or {}).get('oi_change'), row['delivery_ratio'], row['coverage']))
                prior = row
            if output:
                c.executemany('INSERT OR REPLACE INTO prepared_metrics VALUES(?,?,?,?,?,?,?,?,?)', output)
            if progress:
                progress.advance()
            elif position % 250 == 0:
                app.log(f'Prepared metrics for {position:,} of {len(symbols):,} symbols.')
        c.executemany('INSERT OR REPLACE INTO prepared_days VALUES(?)', [(d,) for d in targets])
        store_stats(c)
        for key, value in (('prepared_metrics_version', VERSION), ('prepared_metrics_revision', revision)):
            c.execute('INSERT OR REPLACE INTO settings VALUES(?,?)', (key, value))
        c.execute("DELETE FROM settings WHERE key='prepared_dirty_from'")
    return len(targets)


def results(c, day):
    if not ready(c) or not c.execute('SELECT 1 FROM prepared_days WHERE day=?', (day,)).fetchone():
        return None
    return [json.loads(r[0]) for r in c.execute('SELECT row_json FROM prepared_metrics WHERE day=? ORDER BY symbol', (day,))]


def history(c, symbol, days):
    if not ready(c) or not days:
        return {}
    return {r['day']: json.loads(r['row_json']) for r in c.execute(
        'SELECT day,row_json FROM prepared_metrics WHERE symbol=? AND day>=? AND day<=?', (symbol, days[0], days[-1]))}
