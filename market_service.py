"""Build all-stock cash and derivatives views from stored NSE reports."""
from collections import defaultdict
from statistics import mean, median
import math
import prepared_metrics as prepared


def _delivered_value(row):
    try:
        volume = float(row['volume'] or 0)
        if volume <= 0:
            return None
        return float(row['turnover'] or 0) * 100_000 * float(row['delivery'] or 0) / volume
    except (KeyError, TypeError, ValueError):
        return None


def _cash_metrics(history):
    current = history[-1] if history else None
    if not current:
        return dict(delivery_value_cr=None, delivery_ratio=None)
    recent = history[-5:]
    recent_values = [_delivered_value(row) for row in recent]
    delivery_value = round(sum(recent_values) / 10_000_000, 3) if len(recent_values) == 5 and all(v is not None for v in recent_values) else None
    activity = None
    if len(history) >= 65 and len(recent_values) == 5 and all(v is not None for v in recent_values):
        baseline = [_delivered_value(row) for row in history[-65:-5]]
        if len(baseline) == 60 and all(v is not None for v in baseline):
            typical = median(baseline)
            if typical > 0:
                activity = round(mean(recent_values) / typical, 3)
    return dict(delivery_value_cr=delivery_value, delivery_ratio=activity)


def _derivative_metrics(symbol, asof, spot, by_day, cash_days, lots):
    today = by_day.get(asof, [])
    futures = [r for r in today if r['kind'] == 'FUT' and r['expiry'] > asof and r['volume'] > 0 and r['oi'] > 0]
    options = [r for r in today if r['kind'] == 'OPT' and r['expiry'] > asof and r['volume'] > 0 and r['oi'] > 0 and r['close'] > 0]
    future_result = None
    if futures:
        futures.sort(key=lambda r: r['expiry'])
        nearest = futures[0]
        future_result = dict(expiry=nearest['expiry'], oi=nearest['oi'], oi_change=None)
        if len(cash_days) >= 6:
            reference_day = cash_days[-6]
            prior = {r['expiry']: r for r in by_day.get(reference_day, []) if r['kind'] == 'FUT' and r['oi'] > 0}
            expiries = sorted({r['expiry'] for r in futures})[:3]
            current_by_expiry = {r['expiry']: r for r in futures}
            comparable = []
            for expiry in expiries:
                old = prior.get(expiry)
                new = current_by_expiry.get(expiry)
                if not old or not new:
                    continue
                old_lot = lots.get((reference_day, expiry))
                new_lot = lots.get((asof, expiry))
                if old_lot and new_lot and old_lot != new_lot:
                    continue
                comparable.append((old, new))
            old_total = sum(old['oi'] for old, _ in comparable)
            new_total = sum(new['oi'] for _, new in comparable)
            if old_total > 0:
                future_result['oi_change'] = round((new_total / old_total - 1) * 100, 2)

    option_result = None
    if spot and spot > 0:
        eligible = []
        for row in options:
            days_to_expiry = (row['expiry_date'] - row['trade_date']).days if 'expiry_date' in row and 'trade_date' in row else None
            if days_to_expiry is None:
                from datetime import date
                days_to_expiry = (date.fromisoformat(row['expiry']) - date.fromisoformat(asof)).days
            if abs(row['strike'] / spot - 1) <= .10 and 2 <= days_to_expiry <= 90:
                eligible.append(row)
        if eligible:
            expiry = min(r['expiry'] for r in eligible)
            near = [r for r in eligible if r['expiry'] == expiry]
            calls_oi = sum(r['oi'] for r in near if r['side'] == 'CE')
            puts_oi = sum(r['oi'] for r in near if r['side'] == 'PE')
            calls_volume = sum(r['volume'] for r in near if r['side'] == 'CE')
            puts_volume = sum(r['volume'] for r in near if r['side'] == 'PE')
            option_result = dict(
                expiry=expiry,
                contracts=len(near),
                put_call_oi=round(puts_oi / calls_oi, 2) if calls_oi > 0 else None,
                put_call_volume=round(puts_volume / calls_volume, 2) if calls_volume > 0 else None,
                call_oi=calls_oi,
                put_oi=puts_oi,
            )
    return future_result, option_result


def _build_row(symbol, company, asof, history, derivative_rows, cash_days, lots):
    history = [row for row in history if row['day'] <= asof]
    current = history[-1] if history and history[-1]['day'] == asof else None
    cash_metrics = _cash_metrics(history) if current else dict(delivery_value_cr=None, delivery_ratio=None)
    by_day = defaultdict(list)
    for row in derivative_rows:
        if row['day'] <= asof:
            by_day[row['day']].append(row)
    future_result, option_result = _derivative_metrics(
        symbol, asof, current['close'] if current else None, by_day,
        [day for day in cash_days if day <= asof], lots,
    )
    coverage = []
    if current:
        coverage.append('Cash')
    if future_result:
        coverage.append('futures')
    if option_result:
        coverage.append('options')
    row = dict(
        symbol=symbol,
        company=company or '',
        day=asof,
        close=current['close'] if current else None,
        market_data={k: current.get(k) if current else None for k in ('open', 'high', 'low', 'volume', 'turnover', 'delivery', 'delivery_pct')},
        futures=future_result,
        options=option_result,
        delivery_value_cr=cash_metrics['delivery_value_cr'],
        delivery_ratio=cash_metrics['delivery_ratio'],
        coverage=' + '.join(coverage) if coverage else 'Unavailable',
    )
    return row


def build_results(app, asof, calculation_only=False):
    with app.connect() as c:
        all_days = [r[0] for r in c.execute('SELECT DISTINCT day FROM cash ORDER BY day')]
        visible = prepared.display_dates(c, all_days)
        cash_days = [d for d in all_days if d <= asof]
        if asof not in cash_days or (not calculation_only and asof not in visible):
            raise ValueError('Choose a stored cash-market date available in this dashboard copy.')
        shown_days = [d for d in visible if d <= asof]
        revision_row = c.execute("SELECT value FROM settings WHERE key='data_revision'").fetchone()
        cached = prepared.results(c, asof)
        if cached is not None:
            return cached, shown_days, int(revision_row[0]) if revision_row else 0
        idx = cash_days.index(asof)
        cash_window_days = cash_days[max(0, idx - 64):idx + 1]
        derivative_window_days = cash_days[max(0, idx - 5):idx + 1]
        first_cash_day = cash_window_days[0]
        equities = {r['symbol']: r['name'] for r in c.execute('SELECT symbol,name FROM equities WHERE listed IS NULL OR listed<=?', (asof,))}
        if equities:
            symbols = set(equities)
        else:
            symbols = {r['symbol'] for r in c.execute('SELECT DISTINCT symbol FROM cash WHERE day<=?', (asof,))}
        symbols.update(r[0] for r in c.execute('SELECT DISTINCT symbol FROM cash WHERE day>=? AND day<=?', (first_cash_day, asof)))
        results = []
        days_for_change = derivative_window_days
        for symbol in sorted(symbols):
            history = [dict(r) for r in c.execute(
                'SELECT * FROM cash WHERE symbol=? AND day>=? AND day<=? ORDER BY day',
                (symbol, first_cash_day, asof))]
            derivative_rows = [dict(r) for r in c.execute(
                'SELECT * FROM derivatives WHERE symbol=? AND day>=? AND day<=? ORDER BY day,kind,expiry',
                (symbol, derivative_window_days[0], asof))]
            lots = {(r['day'], r['expiry']): r['lot'] for r in c.execute(
                'SELECT day,expiry,lot FROM contract_lots WHERE symbol=? AND day>=? AND day<=?',
                (symbol, derivative_window_days[0], asof))}
            results.append(_build_row(symbol, equities.get(symbol, ''), asof, history, derivative_rows, days_for_change, lots))
    return results, shown_days, int(revision_row[0]) if revision_row else 0


def filter_history(app, asof, sessions):
    try:
        sessions = int(sessions)
    except (TypeError, ValueError):
        raise ValueError('Lookback sessions must be a positive whole number.')
    if sessions < 1:
        raise ValueError('Lookback sessions must be a positive whole number.')
    with app.connect() as c:
        all_days = [row[0] for row in c.execute('SELECT DISTINCT day FROM cash ORDER BY day')]
        visible = prepared.display_dates(c, all_days)
    cash_days = [d for d in all_days if d <= asof]
    if asof not in visible:
        raise ValueError('Choose a stored cash-market date available in this dashboard copy.')
    end_index = cash_days.index(asof)
    start_index = max(cash_days.index(visible[0]), end_index - sessions + 1)
    selected = cash_days[start_index:end_index + 1]
    with app.connect() as c:
        if prepared.ready(c):
            available = {r[0] for r in c.execute('SELECT day FROM prepared_days WHERE day>=? AND day<=?', (selected[0], selected[-1]))}
            if set(selected) <= available:
                by_day = {d: [] for d in selected}
                for r in c.execute('SELECT day,symbol,pcr1d,futures1d,futures5d,delivery_ratio,coverage FROM prepared_metrics WHERE day>=? AND day<=? ORDER BY day,symbol', (selected[0], selected[-1])):
                    by_day[r['day']].append({k: r[k] for k in ('symbol','pcr1d','futures1d','futures5d','delivery_ratio','coverage')})
                revision = int(prepared.setting(c, 'data_revision', '0'))
                return dict(as_of=asof, sessions=len(selected), data_revision=revision,
                    days=[dict(day=d, rows=by_day[d]) for d in selected])
    first_needed = max(0, start_index - 1)
    snapshots = {}
    revision = 0
    for market_day in cash_days[first_needed:end_index + 1]:
        results, _, revision = build_results(app, market_day, calculation_only=True)
        snapshots[market_day] = {row['symbol']: row for row in results}
    days = []
    for day_index in range(start_index, end_index + 1):
        market_day = cash_days[day_index]
        prior = snapshots.get(cash_days[day_index - 1], {}) if day_index else {}
        current = snapshots.get(market_day, {})
        rows = []
        for symbol, row in current.items():
            previous = prior.get(symbol, {})
            options = row.get('options')
            previous_options = previous.get('options')
            pcr_1d = None
            if options and previous_options and options.get('expiry') and options.get('expiry') == previous_options.get('expiry'):
                before_raw = previous_options.get('put_call_oi')
                now_raw = options.get('put_call_oi')
                before = 0.0 if before_raw is None else float(before_raw)
                now = 0.0 if now_raw is None else float(now_raw)
                if math.isfinite(before) and before > 0 and math.isfinite(now):
                    pcr_1d = (now / before - 1) * 100
            futures = row.get('futures')
            previous_futures = previous.get('futures')
            futures_1d = None
            if futures and previous_futures and futures.get('expiry') and futures.get('expiry') == previous_futures.get('expiry'):
                before_raw = previous_futures.get('oi')
                now_raw = futures.get('oi')
                before = 0.0 if before_raw is None else float(before_raw)
                now = 0.0 if now_raw is None else float(now_raw)
                if math.isfinite(before) and before > 0 and math.isfinite(now):
                    futures_1d = (now / before - 1) * 100
            rows.append(dict(
                symbol=symbol,
                pcr1d=pcr_1d,
                futures1d=futures_1d,
                futures5d=futures.get('oi_change') if futures else None,
                delivery_ratio=row.get('delivery_ratio'),
                coverage=row.get('coverage') or 'Unavailable',
            ))
        days.append(dict(day=market_day, rows=rows))
    return dict(as_of=asof, sessions=len(days), data_revision=revision, days=days)


def symbol_history(app, symbol):
    symbol = str(symbol or '').strip().upper()
    if not symbol:
        raise ValueError('Enter an NSE symbol.')
    with app.connect() as c:
        full_history = [dict(r) for r in c.execute('SELECT * FROM cash WHERE symbol=? ORDER BY day', (symbol,))]
        if not full_history:
            raise ValueError(f'No cash-market history found for {symbol}.')
        all_days = [r[0] for r in c.execute('SELECT DISTINCT day FROM cash ORDER BY day')]
        visible = set(prepared.display_dates(c, all_days))
        history = [r for r in full_history if r['day'] in visible][-180:]
        if not history:
            raise ValueError(f'No cash-market history found for {symbol} in the displayed sessions.')
        start_day = history[0]['day']
        cached = prepared.history(c, symbol, [r['day'] for r in history])
        if all(r['day'] in cached for r in history):
            rows = [cached[r['day']] | {'history_reconstructed': True} for r in history]
            return dict(symbol=symbol, rows=rows, history_reconstructed=True, range_limited=bool(app.HOSTED), first=rows[0]['day'], last=rows[-1]['day'])
        derivative_start = all_days[max(0, all_days.index(start_day) - 5)]
        derivative_rows = [dict(r) for r in c.execute('SELECT * FROM derivatives WHERE symbol=? AND day>=? ORDER BY day,kind,expiry', (symbol, derivative_start))]
        lots = {(r['day'], r['expiry']): r['lot'] for r in c.execute('SELECT day,expiry,lot FROM contract_lots WHERE symbol=? AND day>=?', (symbol, derivative_start))}
        company_row = c.execute('SELECT name,listed FROM equities WHERE symbol=?', (symbol,)).fetchone()
    derivatives_by_day = defaultdict(list)
    for row in derivative_rows:
        derivatives_by_day[row['day']].append(row)
    rows = []
    day_indexes = {d: i for i, d in enumerate(all_days)}
    for cash_row in history:
        asof = cash_row['day']
        if asof in cached:
            rows.append(cached[asof] | {'history_reconstructed': True})
            continue
        i = day_indexes[asof]
        lower = all_days[max(0, i - 64)]
        cash_window = [r for r in full_history if lower <= r['day'] <= asof]
        reference = all_days[i - 5] if i >= 5 else None
        relevant = derivatives_by_day[asof] + (derivatives_by_day[reference] if reference else [])
        company = company_row['name'] if company_row and (not company_row['listed'] or company_row['listed'] <= asof) else ''
        result = _build_row(symbol, company, asof, cash_window, relevant, all_days[max(0, i - 5):i + 1], lots)
        rows.append(result | {'history_reconstructed': True, 'market_data': {k: cash_row.get(k) for k in ('open', 'high', 'low', 'volume', 'turnover', 'delivery', 'delivery_pct')}})
    return dict(symbol=symbol, rows=rows, history_reconstructed=True, range_limited=bool(app.HOSTED), first=rows[0]['day'] if rows else None, last=rows[-1]['day'] if rows else None)


def market_price_moves(app, results, asof, latest):
    if not asof or not results:
        return {}
    with app.connect() as c:
        target = asof
        if latest and asof < latest:
            target = (c.execute('SELECT MIN(day) FROM cash WHERE day>?', (asof,)).fetchone() or [None])[0] or asof
        rows = c.execute("SELECT current.symbol,current.day AS price_day,current.close AS price,prior.day AS comparison_day,prior.close AS comparison_close FROM cash AS current LEFT JOIN cash AS prior ON prior.symbol=current.symbol AND prior.day=(SELECT MAX(p.day) FROM cash AS p WHERE p.symbol=current.symbol AND p.day<current.day) WHERE current.day=?", (target,)).fetchall()
    moves = {}
    symbols = {row['symbol'] for row in results}
    for row in rows:
        symbol = row['symbol']; price = row['price']; before = row['comparison_close']
        if symbol in symbols and price and before:
            moves[symbol] = dict(price=price, change_pct=round((price / before - 1) * 100, 8), price_day=row['price_day'], comparison_day=row['comparison_day'])
    return moves

def analyse(app):
    with app.connect() as c:
        latest = c.execute('SELECT MAX(day) FROM cash').fetchone()[0]
    if not latest:
        raise ValueError('Download or import cash data first.')
    prepared.prepare(app)
    results, _, _ = build_results(app, latest)
    app.log(f'Market metrics refreshed · {len(results):,} stocks · {latest}.')


def download_reports(app, start, end, recheck_existing=False):
    app.download(start, end, recheck_existing=recheck_existing)
