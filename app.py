"""Local, manual NSE end-of-day research. Python standard library only."""
from __future__ import annotations
import csv, datetime as dt, gzip, hashlib, http.client, http.cookiejar, io, json, math, os, re, secrets, sqlite3, threading, tempfile, traceback, urllib.request, urllib.error, webbrowser, zipfile, time, concurrent.futures
import market_service, cloud_access, cloud_runtime, prepared_metrics
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent
HOSTED = os.environ.get('NSE_DEPLOYMENT')=='render' or os.environ.get('RENDER')=='true'
DATA = Path(os.environ.get('NSE_DATA_DIR',str(ROOT/'data')))
DB = DATA / 'research.db'
TOKEN = secrets.token_urlsafe(32)
LOCK = threading.Lock()
STATE_LOCK = threading.Lock()
JOB = {'running': False, 'message': 'Ready', 'log': [], 'error': None}
PORT = int(os.environ.get('PORT','10000') if HOSTED else '8766')
ACCESS = cloud_access.Access(HOSTED)
DOWNLOAD_TICKETS = {}
DOWNLOAD_TICKETS_LOCK = threading.Lock()
DOWNLOAD_TICKET_TTL = 300
NSE_INDEX_CACHE = {'fetched_monotonic': 0.0, 'payload': None}
NSE_INDEX_CACHE_LOCK = threading.Lock()
NSE_MARKET_SESSION_CACHE = {'fetched_monotonic': 0.0, 'payload': None}
NSE_MARKET_SESSION_LOCK = threading.Lock()
NSE_HOLIDAY_CACHE = {'fetched_monotonic': 0.0, 'holidays': None, 'error': None}
NSE_HOLIDAY_CACHE_LOCK = threading.Lock()
NSE_EQUITY_QUOTE_CACHE = {}
NSE_EQUITY_QUOTE_CACHE_LOCK = threading.Lock()
NSE_EQUITY_QUOTE_TTL = 150
NSE_EQUITY_SESSION_LOCK = threading.Lock()
NSE_EQUITY_SESSION = {'expires': 0.0, 'cookie': '', 'generation':0}
NSE_INDEX_API = 'https://www.nseindia.in/api/NextApi/apiClient/marketWatchApi?functionName='
NSE_EQUITY_QUOTE_API = 'https://www.nseindia.in/api/NextApi/apiClient/GetQuoteApi?functionName=getSymbolData&marketType=N&series=EQ&symbol='

def create_download_ticket():
    now=time.monotonic();ticket=secrets.token_urlsafe(32)
    with DOWNLOAD_TICKETS_LOCK:
        for key,expires in list(DOWNLOAD_TICKETS.items()):
            if expires<=now:DOWNLOAD_TICKETS.pop(key,None)
        if len(DOWNLOAD_TICKETS)>=100:DOWNLOAD_TICKETS.pop(next(iter(DOWNLOAD_TICKETS)))
        DOWNLOAD_TICKETS[ticket]=now+DOWNLOAD_TICKET_TTL
    return ticket

def consume_download_ticket(ticket):
    with DOWNLOAD_TICKETS_LOCK:expires=DOWNLOAD_TICKETS.pop(ticket,None)
    return expires is not None and expires>time.monotonic()

class ClosingConnection(sqlite3.Connection):
    def __exit__(self, *args):
        try: return super().__exit__(*args)
        finally: self.close()

def connect():
    c = sqlite3.connect(DB, timeout=60, factory=ClosingConnection, uri=True)
    c.row_factory = sqlite3.Row
    return c

def init():
    DATA.mkdir(parents=True,exist_ok=True)
    vacuum = False
    with connect() as c:
        c.executescript("""
        CREATE TABLE IF NOT EXISTS cash(symbol TEXT, day TEXT, open REAL, high REAL, low REAL, close REAL, volume REAL, turnover REAL, delivery REAL, delivery_pct REAL, PRIMARY KEY(symbol,day));
        CREATE INDEX IF NOT EXISTS cash_day ON cash(day);
        CREATE TABLE IF NOT EXISTS derivatives(symbol TEXT,day TEXT,kind TEXT,expiry TEXT,strike REAL,side TEXT,close REAL,settle REAL,volume REAL,oi REAL,oi_change REAL,PRIMARY KEY(symbol,day,kind,expiry,strike,side));
        CREATE INDEX IF NOT EXISTS deriv_day ON derivatives(day);
        CREATE TABLE IF NOT EXISTS contract_lots(symbol TEXT,day TEXT,expiry TEXT,lot REAL,PRIMARY KEY(symbol,day,expiry));
        CREATE TABLE IF NOT EXISTS files(day TEXT,segment TEXT,filename TEXT,rows INTEGER,imported TEXT,PRIMARY KEY(day,segment));
        CREATE TABLE IF NOT EXISTS nse_downloads(day TEXT,segment TEXT,filename TEXT,sha256 TEXT,bytes INTEGER,rows INTEGER,transport TEXT,verified TEXT,PRIMARY KEY(day,segment));
        CREATE TABLE IF NOT EXISTS watch(symbol TEXT PRIMARY KEY, quantity REAL, cost REAL);
        CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY,value TEXT);
        CREATE TABLE IF NOT EXISTS equities(symbol TEXT PRIMARY KEY,name TEXT,isin TEXT,listed TEXT);
        CREATE TABLE IF NOT EXISTS purchases(id INTEGER PRIMARY KEY,symbol TEXT NOT NULL,purchased TEXT,quantity REAL NOT NULL,cost REAL NOT NULL);
        """)
        vacuum = not c.execute("SELECT 1 FROM settings WHERE key='simplified_derivatives_dashboard_v2'").fetchone()
        obsolete=('benchmarks','corporate_actions','data_coverage','disclosures','security_history','security_manual','security_observations','flow_signals','flow_trades','market_calendar','signals','decisions','learning_decisions','learning_models','learning_observations','learning_outcomes','learning_runs')
        for table in obsolete:
            c.execute('DROP TABLE IF EXISTS '+table)
        c.execute("DELETE FROM files WHERE segment IN ('indices','securities')")
        c.execute("DELETE FROM nse_downloads WHERE segment IN ('indices','securities')")
        c.execute("DELETE FROM settings WHERE key IN ('audit','flow_validation','flow_config','flow_analysed','learning_report','learning_paused','learning_revision','learning_baseline','learning_training')")
        c.execute("DELETE FROM settings WHERE key='simplified_derivatives_dashboard_v1'")
        c.execute("INSERT OR REPLACE INTO settings VALUES('simplified_derivatives_dashboard_v2','1')")
        if not c.execute("SELECT 1 FROM settings WHERE key='purchases_migrated'").fetchone():
            c.execute('INSERT OR IGNORE INTO purchases(symbol,purchased,quantity,cost) SELECT symbol,NULL,quantity,cost FROM watch WHERE quantity>0')
            c.execute('UPDATE watch SET quantity=0,cost=0')
            c.execute("INSERT OR REPLACE INTO settings VALUES('purchases_migrated','1')")
    if vacuum:
        with connect() as c:
            c.execute('VACUUM')
        (DATA/'cloud-market.zip').unlink(missing_ok=True)
        download_folder=DATA/'downloads'
        if download_folder.exists():
            for pattern in ('corporate_actions_*','ind_close_all_*'):
                for archive in download_folder.glob(pattern):
                    if archive.is_file(): archive.unlink()


def touch_data(c, changed_day=None):
    c.execute("INSERT INTO settings(key,value) VALUES('data_revision','1') ON CONFLICT(key) DO UPDATE SET value=CAST(value AS INTEGER)+1")
    prepared_metrics.mark_dirty(c, changed_day)

def save_position(body):
    symbol=str(body.get('symbol','')).strip().upper()
    with connect() as c:
        if body.get('remove'):
            c.execute('DELETE FROM purchases WHERE symbol=?',(symbol,))
            c.execute('DELETE FROM watch WHERE symbol=?',(symbol,))
            return
        if body.get('remove_lot'):
            c.execute('DELETE FROM purchases WHERE id=?',(int(body['remove_lot']),))
            return
        quantity=number(body.get('quantity'),0); cost=number(body.get('cost'),0)
        if not symbol or quantity<0 or cost<0: raise ValueError('Enter a symbol and non-negative quantity/cost.')
        if not c.execute('SELECT 1 FROM cash WHERE symbol=?',(symbol,)).fetchone(): raise ValueError('Symbol not found in the cash database.')
        if quantity>0:
            if cost<=0: raise ValueError('A purchase price greater than zero is required.')
            purchased=day(body.get('purchased',''))
            if purchased>ist_today().isoformat(): raise ValueError('Purchase date cannot be in the future.')
            if body.get('lot_id'):
                cur=c.execute('UPDATE purchases SET symbol=?,purchased=?,quantity=?,cost=? WHERE id=?',(symbol,purchased,quantity,cost,int(body['lot_id'])))
                if not cur.rowcount: raise ValueError('Purchase no longer exists. Refresh and retry.')
            else: c.execute('INSERT INTO purchases(symbol,purchased,quantity,cost) VALUES(?,?,?,?)',(symbol,purchased,quantity,cost))
        elif body.get('lot_id'): raise ValueError('Use Remove purchase to delete a lot; its quantity must be positive.')
        c.execute('INSERT OR IGNORE INTO watch VALUES(?,0,0)',(symbol,))



def number(v, default=None):
    if v is None or str(v).strip() in ('', '-', 'NA', 'N/A'): return default
    n = float(str(v).replace(',', '').strip())
    if not math.isfinite(n): raise ValueError('Non-finite number in file')
    return n

def day(v):
    s = str(v).strip()
    if len(s)>10 and s[4:5]=='-' and s[7:8]=='-': s=s[:10]
    for fmt in ('%Y-%m-%d', '%d-%b-%Y', '%d-%m-%Y', '%d/%m/%Y'):
        try: return dt.datetime.strptime(s, fmt).date().isoformat()
        except ValueError: pass
    raise ValueError('Unrecognised date: ' + str(v))

def ist_today():
    return dt.datetime.now(dt.timezone(dt.timedelta(hours=5, minutes=30))).date()

def _nse_json(url):
    request = urllib.request.Request(url, headers={
        'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/132.0.0.0 Safari/537.36',
        'Accept': 'application/json,text/plain,*/*',
        'Referer': 'https://www.nseindia.in/market-data/live-market-indices',
    })
    with urllib.request.urlopen(request, timeout=18) as response:
        raw = response.read(8_000_000)
    return json.loads(raw.decode('utf-8'))

def nse_trading_holidays(force=False):
    """Return the official NSE Capital Market trading-holiday map."""
    now = time.monotonic()
    cached = NSE_HOLIDAY_CACHE['holidays']
    if not force and cached is not None and now - NSE_HOLIDAY_CACHE['fetched_monotonic'] < 21600:
        return cached, None
    with NSE_HOLIDAY_CACHE_LOCK:
        now = time.monotonic()
        cached = NSE_HOLIDAY_CACHE['holidays']
        if not force and cached is not None and now - NSE_HOLIDAY_CACHE['fetched_monotonic'] < 21600:
            return cached, None
        try:
            payload = _nse_json('https://www.nseindia.in/api/holiday-master?type=trading')
            segment = next((value for key, value in payload.items()
                if str(key).strip().casefold() in ('cm', 'capital market') and isinstance(value, list)), None)
            if segment is None:
                raise ValueError('NSE holiday response did not contain the Capital Market calendar.')
            holidays = {}
            for item in segment:
                if not isinstance(item, dict):
                    continue
                raw_date = item.get('tradingDate') or item.get('date')
                if not raw_date:
                    continue
                try:
                    parsed = day(raw_date)
                except ValueError:
                    continue
                holidays[parsed] = str(item.get('description') or item.get('holidayDescription') or 'NSE trading holiday')
            NSE_HOLIDAY_CACHE.update(fetched_monotonic=time.monotonic(), holidays=holidays, error=None)
            return holidays, None
        except Exception as error:
            if cached is not None:
                return cached, str(error)
            NSE_HOLIDAY_CACHE['error'] = str(error)
            return None, str(error)

def nse_market_session(force=False):
    """Use NSE's live Capital Market status as the gate, with its holiday calendar for context."""
    now = time.monotonic()
    cached = NSE_MARKET_SESSION_CACHE['payload']
    if not force and cached is not None and now - NSE_MARKET_SESSION_CACHE['fetched_monotonic'] < 30:
        return cached
    with NSE_MARKET_SESSION_LOCK:
        now = time.monotonic()
        cached = NSE_MARKET_SESSION_CACHE['payload']
        if not force and cached is not None and now - NSE_MARKET_SESSION_CACHE['fetched_monotonic'] < 30:
            return cached
        try:
            status_payload = _nse_json('https://www.nseindia.in/api/marketStatus')
            states = status_payload.get('marketState') or status_payload.get('marketStatus') or []
            if isinstance(states, dict):
                states = list(states.values())
            if not isinstance(states, list):
                raise ValueError('NSE market-status response is in an unknown format.')
            capital = next((item for item in states if isinstance(item, dict) and
                any(term in str(item.get('market') or item.get('marketName') or '').casefold()
                    for term in ('capital market', 'equity market'))), None)
            if capital is None:
                raise ValueError('NSE market status did not include the Capital Market segment.')
            market_status = str(capital.get('marketStatus') or capital.get('status') or '').strip()
            message = str(capital.get('marketStatusMessage') or capital.get('message') or market_status).strip()
            normalized_status = market_status.casefold().replace('-', '_').replace(' ', '_')
            normalized_message = message.casefold()
            is_open = normalized_status in ('open', 'normal_open', 'regular_open') or (
                normalized_status.endswith('_open') and not normalized_status.startswith('pre_')) or (
                'market is open' in normalized_message and 'closed' not in normalized_message)
            holidays, calendar_error = nse_trading_holidays()
            today = ist_today().isoformat()
            holiday_name = (holidays or {}).get(today)
            session = {
                'open': bool(is_open),
                'holiday': bool(holiday_name),
                'holiday_name': holiday_name or '',
                'special_session': bool(holiday_name and is_open),
                'market_status': market_status or 'Unavailable',
                'message': message,
                'calendar_available': holidays is not None,
                'calendar_error': calendar_error or '',
                'checked_at': dt.datetime.now(dt.timezone(dt.timedelta(hours=5, minutes=30))).isoformat(timespec='seconds'),
                'source': 'NSE Capital Market status and trading calendar',
            }
            NSE_MARKET_SESSION_CACHE.update(fetched_monotonic=time.monotonic(), payload=session)
            return session
        except Exception as error:
            # Do not show a cached live session when NSE cannot confirm that it is still open.
            session = {
                'open': False, 'holiday': False, 'holiday_name': '', 'special_session': False,
                'market_status': 'Unavailable', 'message': 'Live quotes paused because NSE market status could not be confirmed.',
                'calendar_available': NSE_HOLIDAY_CACHE['holidays'] is not None,
                'calendar_error': NSE_HOLIDAY_CACHE['error'] or '',
                'checked_at': dt.datetime.now(dt.timezone(dt.timedelta(hours=5, minutes=30))).isoformat(timespec='seconds'),
                'source': 'NSE', 'error': str(error),
            }
            return session

def nse_index_data(force=False):
    """Return NSE sectoral index moves and constituents, cached for one minute."""
    now = time.monotonic()
    cached = NSE_INDEX_CACHE['payload']
    if not force and cached is not None and now - NSE_INDEX_CACHE['fetched_monotonic'] < 60:
        return cached
    with NSE_INDEX_CACHE_LOCK:
        now = time.monotonic()
        cached = NSE_INDEX_CACHE['payload']
        if not force and cached is not None and now - NSE_INDEX_CACHE['fetched_monotonic'] < 60:
            return cached
        try:
            listing = _nse_json(NSE_INDEX_API + 'getIndexList')
            market_groups = listing.get('data') or {}
            indexes = market_groups.get('Sectoral Market Indices') or {}
            broad_indexes = next((value for key,value in market_groups.items()
                if 'broad market' in str(key).casefold() and isinstance(value,dict)),{})
            if not isinstance(indexes, dict) or not indexes:
                raise ValueError('NSE did not return its sectoral index list.')
            def load_index(item):
                name, nse_symbol = item
                from urllib.parse import quote
                result = _nse_json(NSE_INDEX_API + 'getIndicesData&symbol=' + quote(str(nse_symbol), safe=''))
                rows = ((result.get('data') or {}).get('data') or [])
                if not rows:
                    return None
                index_row = next((row for row in rows if str(row.get('symbol', '')).strip().upper() == str(name).strip().upper()), rows[0])
                constituents = sorted({
                    str(row.get('symbol', '')).strip().upper()
                    for row in rows
                    if row is not index_row and row.get('symbol') and str(row.get('symbol')).strip().upper() != str(name).strip().upper()
                })
                constituent_quotes = {
                    str(row.get('symbol', '')).strip().upper(): {
                        'change_pct': row.get('pChange'),
                        'price': row.get('lastPrice'),
                        'as_of': row.get('lastUpdateTime') or index_row.get('lastUpdateTime') or '',
                    }
                    for row in rows
                    if row is not index_row and row.get('symbol') and str(row.get('symbol')).strip().upper() != str(name).strip().upper()
                }
                return {
                    'name': name,
                    'symbol': nse_symbol,
                    'change_pct': index_row.get('pChange'),
                    'as_of': index_row.get('lastUpdateTime') or '',
                    'constituents': constituents,
                    'constituent_quotes': constituent_quotes,
                }
            targets=[('sector',item) for item in indexes.items()]+[('broad',item) for item in broad_indexes.items()]
            def load_target(target):
                try:return target[0],load_index(target[1])
                except Exception:return target[0],None
            with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
                loaded=list(pool.map(load_target,targets))
            rows=[row for category,row in loaded if category=='sector']
            broad_rows=[row for category,row in loaded if category=='broad']
            rows = sorted((row for row in rows if row), key=lambda row: row['name'].casefold())
            if not rows:
                raise ValueError('NSE did not return current index data.')
            coverage_quotes={}
            for row in [*(r for r in broad_rows if r),*rows]:coverage_quotes.update(row['constituent_quotes'])
            fetched_at = dt.datetime.now(dt.timezone(dt.timedelta(hours=5, minutes=30))).isoformat(timespec='minutes')
            payload = {'indices': rows, 'coverage_quotes':coverage_quotes,'fetched_at': fetched_at, 'source': 'NSE'}
            NSE_INDEX_CACHE.update(fetched_monotonic=time.monotonic(), payload=payload)
            return payload
        except Exception as error:
            if cached is not None:
                return {**cached, 'stale': True, 'error': str(error)}
            raise ValueError('NSE index data is temporarily unavailable: ' + str(error)) from error

def _nse_equity_cookie(force=False,previous=None):
    now=time.monotonic()
    if not force and now<NSE_EQUITY_SESSION['expires']:return NSE_EQUITY_SESSION['cookie'],NSE_EQUITY_SESSION['generation']
    if force and now<NSE_EQUITY_SESSION['expires'] and NSE_EQUITY_SESSION['generation']!=previous:return NSE_EQUITY_SESSION['cookie'],NSE_EQUITY_SESSION['generation']
    with NSE_EQUITY_SESSION_LOCK:
        now=time.monotonic()
        if not force and now<NSE_EQUITY_SESSION['expires']:return NSE_EQUITY_SESSION['cookie'],NSE_EQUITY_SESSION['generation']
        if force and now<NSE_EQUITY_SESSION['expires'] and NSE_EQUITY_SESSION['generation']!=previous:return NSE_EQUITY_SESSION['cookie'],NSE_EQUITY_SESSION['generation']
        jar=http.cookiejar.CookieJar()
        opener=urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
        headers={'User-Agent':'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/134.0.0.0 Safari/537.36',
            'Accept':'text/html,application/xhtml+xml,application/json,*/*','Accept-Language':'en-GB,en-US;q=0.9,en;q=0.8',
            'Referer':'https://www.nseindia.in/','Upgrade-Insecure-Requests':'1','Sec-Fetch-Dest':'document',
            'Sec-Fetch-Mode':'navigate','Sec-Fetch-Site':'none','Connection':'keep-alive'}
        for url in ('https://www.nseindia.in/','https://www.nseindia.in/market-data/live-equity-market',
            'https://www.nseindia.in/get-quotes/equity?symbol=RELIANCE'):
            try:
                with opener.open(urllib.request.Request(url,headers=headers),timeout=12) as response:response.read(512_000)
            except Exception:pass
        cookie='; '.join(f'{item.name}={item.value}' for item in jar)
        generation=NSE_EQUITY_SESSION['generation']+1
        NSE_EQUITY_SESSION.update(expires=time.monotonic()+420,cookie=cookie,generation=generation)
        return cookie,generation

def _nse_equity_payload(symbol,cookie):
    from urllib.parse import quote
    encoded=quote(symbol,safe='')
    headers={'User-Agent':'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/134.0.0.0 Safari/537.36',
        'Accept':'application/json,text/plain,*/*','Referer':'https://www.nseindia.in/get-quotes/equity?symbol='+encoded,
        'X-Requested-With':'XMLHttpRequest','Cache-Control':'no-cache','Accept-Language':'en-GB,en-US;q=0.9,en;q=0.8',
        'Sec-Fetch-Dest':'empty','Sec-Fetch-Mode':'cors','Sec-Fetch-Site':'same-origin','Connection':'keep-alive'}
    if cookie:headers['Cookie']=cookie
    request=urllib.request.Request(NSE_EQUITY_QUOTE_API+encoded,headers=headers)
    with urllib.request.urlopen(request,timeout=18) as response:
        raw=response.read(4_000_001)
    if len(raw)>4_000_000:raise ValueError('NSE quote response exceeded the size limit')
    try:return json.loads(raw.decode('utf-8'))
    except (UnicodeDecodeError,json.JSONDecodeError) as error:raise ValueError('NSE returned a non-JSON quote response') from error

def _nse_equity_quote(symbol):
    cookie,generation=_nse_equity_cookie()
    try:payload=_nse_equity_payload(symbol,cookie)
    except urllib.error.HTTPError as error:
        if error.code not in (401,403):raise
        cookie,generation=_nse_equity_cookie(force=True,previous=generation)
        payload=_nse_equity_payload(symbol,cookie)
    except ValueError as error:
        if str(error)!='NSE returned a non-JSON quote response':raise
        cookie,generation=_nse_equity_cookie(force=True,previous=generation)
        payload=_nse_equity_payload(symbol,cookie)
    rows=payload.get('equityResponse') if isinstance(payload,dict) else None
    item=rows[0] if isinstance(rows,list) and rows and isinstance(rows[0],dict) else rows if isinstance(rows,dict) else None
    if not item:
        cookie,generation=_nse_equity_cookie(force=True,previous=generation)
        payload=_nse_equity_payload(symbol,cookie)
        rows=payload.get('equityResponse') if isinstance(payload,dict) else None
        item=rows[0] if isinstance(rows,list) and rows and isinstance(rows[0],dict) else rows if isinstance(rows,dict) else None
    if not item:raise ValueError('NSE returned no equity quote for this symbol')
    price_info=item.get('priceInfo') or {}
    order_book=item.get('orderBook') or {}
    metadata=item.get('metaData') or item.get('metadata') or {}
    price=price_info.get('lastPrice')
    if price is None:price=order_book.get('lastPrice',item.get('lastPrice'))
    change=price_info.get('pChange')
    if change is None:change=item.get('pChange',metadata.get('pChange'))
    try:price=float(str(price).replace(',',''))
    except (TypeError,ValueError):price=None
    try:change=float(str(change).replace(',',''))
    except (TypeError,ValueError):change=None
    if price is None or not math.isfinite(price) or price<=0 or change is None or not math.isfinite(change):
        raise ValueError('NSE quote is missing a valid last price or percentage change')
    as_of=(item.get('lastUpdateTime') or metadata.get('lastUpdateTime') or item.get('timestamp')
        or metadata.get('timestamp') or payload.get('timestamp'))
    return {'symbol':symbol,'price':price,'change_pct':change,'as_of':str(as_of or ''),'source':'NSE equity quote'}

def nse_equity_quotes(symbols,force=False):
    symbols=list(dict.fromkeys(str(s).strip().upper() for s in symbols if s))
    if len(symbols)>400:raise ValueError('Request quotes for no more than 400 F&O stock symbols at a time.')
    if any(not re.fullmatch(r'[A-Z0-9&_.-]{1,40}',s) for s in symbols):raise ValueError('Invalid NSE symbol in quote request.')
    session=nse_market_session()
    if not session.get('open'):
        reason=session.get('message') or 'NSE Capital Market is closed; stored prices remain in use.'
        if session.get('holiday_name'):reason='NSE Capital Market holiday: '+session['holiday_name']+'. '+reason
        return {'quotes':{},'unavailable':symbols,'errors':{},'session':session,'message':reason,
            'fetched_at':dt.datetime.now(dt.timezone(dt.timedelta(hours=5,minutes=30))).isoformat(timespec='seconds'),'source':'NSE'}
    now=time.monotonic();quotes={};errors={};pending=[]
    with NSE_EQUITY_QUOTE_CACHE_LOCK:
        for symbol in symbols:
            cached=NSE_EQUITY_QUOTE_CACHE.get(symbol)
            ttl=NSE_EQUITY_QUOTE_TTL if cached and cached.get('quote') else 30
            if not force and cached and now-cached['fetched']<ttl:
                if cached.get('quote'):quotes[symbol]=cached['quote']
                elif cached.get('error'):errors[symbol]=cached['error']
            else:pending.append(symbol)
    def fetch(symbol):
        try:return symbol,_nse_equity_quote(symbol),None
        except Exception as error:return symbol,None,str(error)
    if pending:
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            for symbol,quote_data,error in pool.map(fetch,pending):
                with NSE_EQUITY_QUOTE_CACHE_LOCK:
                    NSE_EQUITY_QUOTE_CACHE[symbol]={'fetched':time.monotonic(),'quote':quote_data,'error':error}
                if quote_data:quotes[symbol]=quote_data
                elif error:errors[symbol]=error[:180]
    return {'quotes':quotes,'unavailable':[symbol for symbol in symbols if symbol not in quotes],
        'errors':errors,'fetched_at':dt.datetime.now(dt.timezone(dt.timedelta(hours=5,minutes=30))).isoformat(timespec='seconds'),'source':'NSE'}

def log(message):
    JOB['message'] = message
    JOB['log'] = (JOB['log'] + [message])[-160:]

def report_job_progress(progress):
    JOB['progress'] = progress

def run_job(action):
    if not LOCK.acquire(False): raise ValueError('Another task is running. Please wait for it to finish.')
    JOB.update(running=True, error=None, log=[], message='Starting…', progress=None)
    def work():
        try:
            # State responses calculate a full market view. Keep them from
            # overlapping downloads, Drive restores, or analysis on Render's
            # small hosted instance.
            with STATE_LOCK: action()
        except Exception as e:
            JOB['error'] = str(e)
            log('Stopped: ' + str(e))
            traceback.print_exc()
        finally:
            JOB['running'] = False
            LOCK.release()
    threading.Thread(target=work, daemon=True).start()

def parse_file(payload, filename, expected=None, receipt=None, replace_existing=False):
    if receipt and (receipt.get('bytes') != len(payload) or receipt.get('sha256') != hashlib.sha256(payload).hexdigest()):
        raise ValueError('Downloaded report changed before import; no data was changed.')
    archive = None
    source = io.BytesIO(payload)
    if payload[:2] == b'PK':
        archive = zipfile.ZipFile(source)
        names = [n for n in archive.namelist() if n.lower().endswith('.csv')]
        if len(names) != 1:
            archive.close()
            raise ValueError('ZIP must contain exactly one bhavcopy CSV.')
        info = archive.getinfo(names[0])
        if info.file_size > 180_000_000:
            archive.close()
            raise ValueError('Uncompressed file is too large.')
        source = archive.open(names[0])
    text_stream = io.TextIOWrapper(source, encoding='utf-8-sig', newline='')
    try:
        reader = csv.DictReader(text_stream)
        fields = {str(f).strip().upper() for f in (reader.fieldnames or [])}
        if 'NAME OF COMPANY' in fields and 'ISIN NUMBER' in fields and 'SYMBOL' in fields:
            records=[]
            for raw in reader:
                r={str(k).strip().upper():str(v or '').strip() for k,v in raw.items() if k}
                if r.get('SERIES')=='EQ' and r.get('SYMBOL') and r.get('ISIN NUMBER','').startswith('INE'):
                    records.append((r['SYMBOL'],r['NAME OF COMPANY'],r['ISIN NUMBER'],day(r['DATE OF LISTING'])))
            if not records: raise ValueError('No ordinary EQ shares in the equity master file.')
            with connect() as c:
                c.execute('DELETE FROM equities')
                c.executemany('INSERT INTO equities VALUES(?,?,?,?)',records)
                c.execute('INSERT OR REPLACE INTO settings VALUES(?,?)',('equity_master_date',ist_today().isoformat()))
                touch_data(c)
            return 'equity master',ist_today().isoformat(),len(records)
        is_cash = 'DELIV_QTY' in fields and 'SYMBOL' in fields
        is_fo = ('FININSTRMTP' in fields and 'OPNINTRST' in fields) or ('INSTRUMENT' in fields and 'OPEN_INT' in fields)
        if not is_cash and not is_fo:
            raise ValueError('Unsupported file. Use NSE full cash + delivery CSV, or F&O UDiFF ZIP/CSV (legacy F&O CSV is also supported).')
        segment = 'cash' if is_cash else 'fo'
        days, parsed_dates = set(), {}
        row_batch, lot_batch, records = [], [], 0
        def report_day(value):
            if value not in parsed_dates: parsed_dates[value] = day(value)
            return parsed_dates[value]
        table = 'cash' if is_cash else 'derivatives'
        insert_sql = ('INSERT OR REPLACE INTO cash VALUES(?,?,?,?,?,?,?,?,?,?)' if is_cash
            else 'INSERT OR REPLACE INTO derivatives VALUES(?,?,?,?,?,?,?,?,?,?,?)')
        with connect() as c:
            if replace_existing:
                if is_cash: c.execute('DELETE FROM cash WHERE day=?',(expected,))
                else:
                    c.execute('DELETE FROM derivatives WHERE day=?',(expected,))
                    c.execute('DELETE FROM contract_lots WHERE day=?',(expected,))
            for line, raw in enumerate(reader, 2):
                r = {str(k).strip().upper(): (v.strip() if isinstance(v,str) else v) for k,v in raw.items() if k}
                if not any(r.values()): continue
                try:
                    if is_cash:
                        if r.get('SERIES') != 'EQ': continue
                        d, symbol = report_day(r['DATE1']), r['SYMBOL']
                        vals = [number(r.get(k)) for k in ('OPEN_PRICE','HIGH_PRICE','LOW_PRICE','CLOSE_PRICE','TTL_TRD_QNTY','TURNOVER_LACS','DELIV_QTY','DELIV_PER')]
                        if any(x is None for x in vals[:6]): raise ValueError('Missing required price/volume')
                        if vals[4]==0 and min(vals[:4])<=0: continue
                        if min(vals[:4]) <= 0 or vals[1] < vals[2] or vals[4] < 0 or vals[5] < 0: raise ValueError('Invalid price/volume')
                        row_batch.append((symbol,d,*vals))
                    else:
                        kind_raw = r.get('FININSTRMTP', r.get('INSTRUMENT'))
                        if kind_raw in ('STF','SF','FUTSTK'): kind = 'FUT'
                        elif kind_raw in ('STO','SO','OPTSTK'): kind = 'OPT'
                        else: continue
                        d = report_day(r.get('TRADDT', r.get('TIMESTAMP')))
                        symbol = r.get('TCKRSYMB', r.get('SYMBOL'))
                        expiry = report_day(r.get('XPRYDT', r.get('EXPIRY_DT')))
                        side = r.get('OPTNTP', r.get('OPTION_TYP','')) if kind == 'OPT' else ''
                        strike = number(r.get('STRKPRIC',r.get('STRIKE_PR')),0) if kind == 'OPT' else 0
                        if kind == 'OPT' and (side not in ('CE','PE') or strike <= 0): raise ValueError('Invalid option type/strike')
                        close = number(r.get('CLSPRIC',r.get('CLOSE')))
                        settle = number(r.get('STTLMPRIC',r.get('SETTLE_PR')))
                        volume = number(r.get('TTLTRADGVOL',r.get('CONTRACTS')))
                        oi = number(r.get('OPNINTRST',r.get('OPEN_INT')))
                        change = number(r.get('CHNGINOPNINTRST',r.get('CHG_IN_OI')))
                        if close is None or volume is None or oi is None or min(close,volume,oi) < 0: raise ValueError('Missing/invalid derivative values')
                        row_batch.append((symbol,d,kind,expiry,strike,side,close,settle,volume,oi,change))
                        lot=number(r.get('NEWBRDLOTQTY'))
                        if kind=='FUT' and lot and lot>0: lot_batch.append((symbol,d,expiry,lot))
                    if not symbol: raise ValueError('Missing symbol')
                    if d > ist_today().isoformat(): raise ValueError('Future trade date')
                    days.add(d)
                    records += 1
                    if len(row_batch) >= 2000:
                        c.executemany(insert_sql,row_batch); row_batch.clear()
                    if len(lot_batch) >= 2000:
                        c.executemany('INSERT OR REPLACE INTO contract_lots VALUES(?,?,?,?)',lot_batch); lot_batch.clear()
                except (ValueError,KeyError,TypeError) as e:
                    raise ValueError(f'Line {line}: {e}. File was not imported.') from e
            if not records: raise ValueError('No eligible EQ / stock-derivative records found.')
            if len(days) != 1: raise ValueError('A daily file must contain exactly one trading date.')
            d = next(iter(days))
            if expected and d != expected: raise ValueError(f'File date {d} differs from requested date {expected}')
            if row_batch: c.executemany(insert_sql,row_batch)
            if lot_batch: c.executemany('INSERT OR REPLACE INTO contract_lots VALUES(?,?,?,?)',lot_batch)
            if receipt or replace_existing:
                stored=c.execute(f'SELECT COUNT(*) FROM {table} WHERE day=?',(d,)).fetchone()[0]
                if stored != records: raise ValueError(f'Report has {records:,} rows but {stored:,} unique database rows; report was not marked complete.')
            c.execute('INSERT OR REPLACE INTO files VALUES(?,?,?,?,?)', (d,segment,Path(filename).name,records,dt.datetime.now().isoformat()))
            if receipt:
                c.execute('INSERT OR REPLACE INTO nse_downloads VALUES(?,?,?,?,?,?,?,?)',(d,segment,Path(filename).name,receipt['sha256'],receipt['bytes'],records,receipt['transport'],dt.datetime.now().isoformat()))
            touch_data(c, d)
        return segment,d,records
    finally:
        text_stream.close()
        if archive is not None: archive.close()

class IncompleteNseReport(Exception):
    pass

def _read_nse_report_once(url):
    req=urllib.request.Request(url,headers={'User-Agent':'Mozilla/5.0','Accept':'*/*','Referer':'https://www.nseindia.com/'})
    with urllib.request.urlopen(req,timeout=35) as response:
        status=response.getcode()
        payload=response.read(50_000_001)
        content_length=response.headers.get('Content-Length')
        transfer_encoding=(response.headers.get('Transfer-Encoding') or '').lower()
    if status != 200: raise ValueError(f'NSE returned unexpected HTTP status {status}')
    if len(payload)>50_000_000: raise ValueError('Download exceeded 50 MB limit')
    if content_length:
        try: expected=int(content_length)
        except ValueError as e: raise ValueError('NSE returned an invalid Content-Length header') from e
        if expected != len(payload): raise IncompleteNseReport(f'Received {len(payload):,} of {expected:,} bytes')
        return payload,'content-length'
    if 'chunked' in transfer_encoding: return payload,'chunked'
    return payload,'unframed'

def fetch_nse_report(url,date,segment):
    for attempt in range(1,4):
        try:
            payload,transport=_read_nse_report_once(url)
            if transport=='unframed':
                second,second_transport=_read_nse_report_once(url)
                if hashlib.sha256(payload).digest()!=hashlib.sha256(second).digest():
                    raise IncompleteNseReport('Two independent reads did not match')
                payload=second
                transport='matching-double-read' if second_transport=='unframed' else second_transport+'-double-read'
            return payload,transport
        except urllib.error.HTTPError as e:
            if e.code in (404,410): raise ValueError(f'NSE report is not published (HTTP {e.code})') from e
            if e.code < 500 and e.code != 429: raise ValueError(f'NSE rejected the request (HTTP {e.code})') from e
            error=e
        except (IncompleteNseReport,urllib.error.URLError,TimeoutError,OSError,http.client.HTTPException) as e:
            error=e
        if attempt<3:
            log(f'{date} · {segment.upper()} transfer check {attempt}/3 failed: {error}; retrying')
            time.sleep(attempt*1.5)
    raise ValueError(f'Could not verify a complete NSE report after 3 attempts: {error}') from error

def download_verified(date,segment,url,name):
    payload,transport=fetch_nse_report(url,date,segment)
    digest=hashlib.sha256(payload).hexdigest()
    folder=DATA/'downloads';folder.mkdir(exist_ok=True)
    fd,temporary=tempfile.mkstemp(prefix='.'+name+'.',suffix='.part',dir=folder)
    try:
        with os.fdopen(fd,'wb') as stream:
            stream.write(payload);stream.flush();os.fsync(stream.fileno())
        stored_hash=hashlib.sha256()
        with open(temporary,'rb') as staged:
            for chunk in iter(lambda:staged.read(1024*1024),b''):stored_hash.update(chunk)
        if os.path.getsize(temporary)!=len(payload) or stored_hash.hexdigest()!=digest:
            raise OSError('Staged download failed its size or checksum check')
        result=parse_file(payload,name,date,receipt=dict(bytes=len(payload),sha256=digest,transport=transport),replace_existing=True)
        try:os.replace(temporary,folder/name)
        except OSError as e:log(f'{date} · {segment.upper()} database is complete, but source archive could not be finalized: {e}')
        return result
    finally:
        try:os.unlink(temporary)
        except FileNotFoundError:pass

def report_is_verified(date,segment):
    table='cash' if segment=='cash' else 'derivatives'
    with connect() as c:
        record=c.execute('''SELECT f.rows AS file_rows,r.rows AS receipt_rows,r.bytes AS byte_count,r.sha256 AS sha256
            FROM files f JOIN nse_downloads r ON r.day=f.day AND r.segment=f.segment
            WHERE f.day=? AND f.segment=?''',(date,segment)).fetchone()
        if not record:return False
        stored=c.execute(f'SELECT COUNT(*) FROM {table} WHERE day=?',(date,)).fetchone()[0]
        try:
            return (int(record['file_rows'])==int(record['receipt_rows']) and int(record['byte_count'])>0
                and len(record['sha256'] or '')==64 and stored==int(record['receipt_rows']))
        except (TypeError,ValueError):
            return False

def download(start,end,recheck_existing=False):
    a,b = dt.date.fromisoformat(start),dt.date.fromisoformat(end)
    if a>b or (b-a).days>92: raise ValueError('Choose a range of at most 93 calendar days.')
    if b>ist_today(): raise ValueError('The end date cannot be in the future.')
    if recheck_existing:log('Rechecking and safely replacing every existing report in the selected range')
    log('Refreshing NSE ordinary-equity list (excludes ETFs and funds)')
    try:
        req=urllib.request.Request('https://nsearchives.nseindia.com/content/equities/EQUITY_L.csv',headers={'User-Agent':'Mozilla/5.0'})
        with urllib.request.urlopen(req,timeout=35) as response: master=response.read(5_000_000)
        seg,d,n=parse_file(master,'EQUITY_L.csv')
        log(f'Equity list refreshed · {n:,} ordinary shares')
    except (urllib.error.URLError,TimeoutError,ValueError,OSError) as e:
        log(f'Equity list could not refresh: {e}. Existing list will be used; import EQUITY_L.csv if unavailable.')
    missing = 0
    for offset in range((b-a).days+1):
        date = a+dt.timedelta(days=offset)
        d = date.isoformat()
        for segment in ('cash','fo'):
            with connect() as c:
                exists = c.execute('SELECT 1 FROM files WHERE day=? AND segment=?',(d,segment)).fetchone()
            if exists and not recheck_existing and d!=b.isoformat() and report_is_verified(d,segment):
                log(f'{d} · {segment.upper()} already verified; skipped')
                continue
            elif exists and not recheck_existing:
                log(f'{d} · {segment.upper()} is unverified, inconsistent, or the selected Through date; rechecking it')
            if segment == 'cash':
                name = f'sec_bhavdata_full_{date:%d%m%Y}.csv'
                url = 'https://nsearchives.nseindia.com/products/content/'+name
            elif date >= dt.date(2024,7,8):
                name = f'BhavCopy_NSE_FO_0_0_0_{date:%Y%m%d}_F_0000.csv.zip'
                url = 'https://nsearchives.nseindia.com/content/fo/'+name
            else:
                name = f'fo{date:%d%b%Y}bhav.csv.zip'.upper().replace('FO','fo',1).replace('BHAV.CSV.ZIP','bhav.csv.zip')
                url = f'https://nsearchives.nseindia.com/content/historical/DERIVATIVES/{date:%Y}/{date:%b}'.upper().replace('HTTPS://NSEARCHIVES.NSEINDIA.COM/CONTENT/HISTORICAL/DERIVATIVES/','https://nsearchives.nseindia.com/content/historical/DERIVATIVES/')+'/'+name
            log(f'{d} · downloading {segment.upper()}')
            try:
                seg,actual,count=download_verified(d,segment,url,name)
                if seg!=segment: raise ValueError('Unexpected report segment')
                log(f'{d} · {count:,} {segment.upper()} records saved · full report verified')
            except (urllib.error.URLError,TimeoutError,ValueError,OSError,EOFError,zipfile.BadZipFile,http.client.HTTPException,sqlite3.Error) as e:
                missing+=1
                log(f'{d} · {segment.upper()} unavailable: {e}. Holiday, unpublished report or access problem; retry/import later.')
    log(f'Download finished. {missing} reports unavailable. Run analysis when ready.')

def analyse():
    return market_service.analyse(__import__(__name__))

def summary(as_of=None):
    with connect() as c:
        saved_stats=prepared_metrics.stats(c)
        if saved_stats:
            cash,fo=saved_stats['cash'],saved_stats['fo']
        else:
            cash=dict(c.execute('SELECT MIN(day) first,MAX(day) latest,COUNT(*) records,COUNT(DISTINCT symbol) symbols,COUNT(DISTINCT day) sessions FROM cash').fetchone())
            fo=dict(c.execute('SELECT MIN(day) first,MAX(day) latest,COUNT(*) records,COUNT(DISTINCT day) sessions FROM derivatives').fetchone())
        cash_days=[r[0] for r in c.execute('SELECT DISTINCT day FROM cash ORDER BY day')]
        purchases=[dict(r) for r in c.execute('SELECT * FROM purchases ORDER BY symbol,purchased,id')]
        watch_symbols={r[0] for r in c.execute('SELECT symbol FROM watch')}|{r['symbol'] for r in purchases}
        watch=[]
        for symbol in sorted(watch_symbols):
            lots=[p for p in purchases if p['symbol']==symbol]
            quantity=sum(p['quantity'] for p in lots)
            cost=sum(p['quantity']*p['cost'] for p in lots)/quantity if quantity else 0
            dates=[p['purchased'] for p in lots if p['purchased']]
            held_sessions=c.execute('SELECT COUNT(DISTINCT day) FROM cash WHERE day>=? AND day<=?',(min(dates),cash['latest'])).fetchone()[0] if dates and cash['latest'] else None
            watch.append(dict(symbol=symbol,quantity=quantity,cost=cost,first_purchase=min(dates) if dates else None,last_purchase=max(dates) if dates else None,held_sessions=held_sessions,missing_dates=sum(not p['purchased'] for p in lots),lots=len(lots)))
        equity_count=c.execute('SELECT COUNT(*) FROM equities').fetchone()[0]
        revision_row=c.execute("SELECT value FROM settings WHERE key='data_revision'").fetchone()
        dates=list(reversed(cash_days[-30:]))
        gaps=[d for d in dates if not c.execute("SELECT 1 FROM files WHERE day=? AND segment='fo'",(d,)).fetchone()]
    selected_day=as_of or cash['latest']
    if selected_day and selected_day not in cash_days:
        raise ValueError('Choose a stored cash-market date available in this dashboard copy.')
    results, available_days, revision=market_service.build_results(__import__(__name__),selected_day) if selected_day else ([],[],0)
    close_moves=market_service.market_price_moves(__import__(__name__),results,selected_day,cash['latest'])
    revision=revision or (int(revision_row[0]) if revision_row else 0)
    cloud=cloud_runtime.status(__import__(__name__))
    with connect() as c:
        files=[dict(r) for r in c.execute("SELECT day,segment,filename,rows,imported FROM files WHERE segment IN ('cash','fo') ORDER BY day DESC,segment")]
        fno_symbols=[r[0] for r in c.execute("""SELECT DISTINCT d.symbol FROM derivatives d
            JOIN equities e ON e.symbol=d.symbol
            WHERE d.day=? AND d.kind IN ('FUT','OPT') AND d.expiry>=d.day
            ORDER BY d.symbol""",(fo.get('latest'),))] if fo.get('latest') else []
    return dict(cash=cash,fo=fo,equity_count=equity_count,data_revision=revision,cloud=cloud,files=files,
        as_of=selected_day,market_dates=available_days,results=results,close_moves=close_moves,
        watch=watch,purchases=purchases,fo_missing_cash_dates=gaps,fno_symbols=fno_symbols,
        fno_symbols_date=fo.get('latest'),today=ist_today().isoformat(),job=dict(JOB),token=TOKEN)

class Handler(BaseHTTPRequestHandler):
    def handle(self):
        try:
            super().handle()
        except (ConnectionAbortedError,ConnectionResetError,BrokenPipeError):
            # A cancelled request has no client left to receive an error response.
            self.close_connection=True
    def log_message(self, format, *args):
        if self.path not in ('/api/job','/api/state'): super().log_message(format,*args)
    def send(self,status,body,kind='application/json'):
        data=json.dumps(body,allow_nan=False).encode() if kind=='application/json' else body
        compressed=kind=='application/json' and len(data)>2048 and 'gzip' in self.headers.get('Accept-Encoding','')
        if compressed:data=gzip.compress(data,compresslevel=5)
        self.send_response(status)
        self.send_header('Content-Type',kind+'; charset=utf-8')
        self.send_header('Content-Length',str(len(data)))
        self.send_header('Cache-Control','no-store')
        self.send_header('X-Content-Type-Options','nosniff')
        if compressed:
            self.send_header('Content-Encoding','gzip');self.send_header('Vary','Accept-Encoding')
        self.cors_headers()
        self.send_header('Content-Security-Policy',"default-src 'self'; style-src 'self'; script-src 'self'; connect-src 'self'; img-src 'self' data:; frame-ancestors 'none'")
        self.end_headers(); self.wfile.write(data)
    def cors_headers(self):
        origin=self.headers.get('Origin','')
        if HOSTED and origin in ACCESS.origins:
            self.send_header('Access-Control-Allow-Origin',origin)
            self.send_header('Vary','Origin')
            self.send_header('Access-Control-Expose-Headers','Content-Disposition')
    def do_OPTIONS(self):
        if not HOSTED or not ACCESS.origin_allowed(self.headers.get('Origin','')):return self.send(403,{'error':'Origin not allowed'})
        self.send_response(204);self.cors_headers()
        self.send_header('Access-Control-Allow-Methods','GET, POST, OPTIONS')
        self.send_header('Access-Control-Allow-Headers','Authorization, Content-Type, X-Local-Token, X-Filename')
        self.send_header('Content-Length','0');self.end_headers()
    def authorized(self):return not HOSTED or ACCESS.valid(self.headers.get('Authorization',''))
    def send_file(self,path,name):
        if not path.exists():return self.send(404,{'error':'Prepare the market file first.'})
        self.send_response(200);self.cors_headers()
        self.send_header('Content-Type','application/zip');self.send_header('Content-Length',str(path.stat().st_size))
        self.send_header('Content-Disposition','attachment; filename="'+name+'"')
        self.send_header('Cache-Control','no-store');self.send_header('X-Content-Type-Options','nosniff');self.end_headers()
        with path.open('rb') as f:__import__('shutil').copyfileobj(f,self.wfile,256*1024)
    def local(self):
        if HOSTED:return ACCESS.origin_allowed(self.headers.get('Origin',''))
        host=self.headers.get('Host','')
        return host in (f'127.0.0.1:{PORT}',f'localhost:{PORT}')
    def do_GET(self):
        if not self.local(): return self.send(403,{'error':'Local access only'})
        if self.path=='/health':return self.send(200,{'ok':True})
        if self.path=='/api/config':return self.send(200,{'hosted':HOSTED,'drive_configured':bool(os.environ.get('NSE_DRIVE_FILE_ID'))})
        if self.path.startswith('/api/') and not self.authorized():return self.send(401,{'error':'Sign in to your research dashboard.'})
        if self.path in ('/api/nse-session','/api/nse-session?refresh=1'):
            return self.send(200,nse_market_session(force=self.path.endswith('?refresh=1')))
        if self.path in ('/api/nse-indexes','/api/nse-indexes?refresh=1'):
            try:return self.send(200,nse_index_data(force=self.path.endswith('?refresh=1')))
            except ValueError as e:return self.send(503,{'error':str(e)})
        if self.path.startswith('/api/nse-quotes'):
            from urllib.parse import parse_qs,urlsplit
            try:
                params=parse_qs(urlsplit(self.path).query)
                symbols=params.get('symbols',[''])[0].split(',')
                return self.send(200,nse_equity_quotes(symbols,force=params.get('refresh',['0'])[0]=='1'))
            except ValueError as e:return self.send(400,{'error':str(e)})
        if self.path=='/api/symbols':
            with connect() as c:
                latest=c.execute('SELECT MAX(day) FROM cash').fetchone()[0]
                symbols=[r[0] for r in c.execute("SELECT DISTINCT symbol FROM cash WHERE day=? AND symbol IS NOT NULL AND TRIM(symbol)<>'' ORDER BY symbol COLLATE NOCASE",(latest,))] if latest else []
            return self.send(200,{'symbols':symbols,'as_of':latest})
        if self.path=='/api/cloud/file':return self.send_file(DATA/'cloud-market.zip','International Affairs.zip')
        if self.path=='/api/portfolio':return self.send(200,cloud_runtime.portfolio(__import__(__name__)))
        if self.path=='/api/reports':
            with connect() as c:
                files=[dict(r) for r in c.execute("SELECT day,segment,filename,rows,imported FROM files WHERE segment IN ('cash','fo') ORDER BY day DESC,segment")]
            return self.send(200,dict(files=files,count=len(files),latest=files[0]['day'] if files else None))
        from urllib.parse import parse_qs,urlsplit
        if urlsplit(self.path).path=='/api/filter-history':
            try:
                params=parse_qs(urlsplit(self.path).query)
                requested=day(params.get('as_of',[''])[0])
                sessions=int(params.get('sessions',['1'])[0])
                if JOB['running'] or not STATE_LOCK.acquire(False):
                    return self.send(200,{'loading':True,'job':dict(JOB)})
                try:
                    payload=market_service.filter_history(__import__(__name__),requested,sessions)
                    return self.send(200,payload)
                finally:STATE_LOCK.release()
            except ValueError as e:return self.send(400,{'error':str(e)})
            except Exception as e:
                traceback.print_exc()
                return self.send(500,{'error':'Could not load filter lookback data: '+str(e)})
        if urlsplit(self.path).path=='/api/state':
            if JOB['running']:
                return self.send(200,{'loading':True,'job':dict(JOB),'instance':TOKEN,'token':TOKEN})
            if not STATE_LOCK.acquire(False):
                return self.send(200,{'loading':True,'job':dict(JOB),'instance':TOKEN,'token':TOKEN})
            try:
                if JOB['running']:
                    return self.send(200,{'loading':True,'job':dict(JOB),'instance':TOKEN,'token':TOKEN})
                requested=parse_qs(urlsplit(self.path).query).get('as_of',[None])[0]
                payload=summary(day(requested) if requested else None)
                # A state request can read the empty database just before the
                # startup Drive restore atomically replaces it. If the restore
                # has finished by the time the response is assembled, read once
                # more so the browser receives the restored market state.
                if not payload['cash'].get('latest') and (payload.get('job',{}).get('message') or '').startswith('Saved Drive market file loaded'):
                    payload=summary(day(requested) if requested else None)
                return self.send(200,payload)
            except ValueError as e:return self.send(400,{'error':str(e)})
            except Exception as e:
                traceback.print_exc()
                return self.send(500,{'error':'Could not load dashboard state: '+str(e)})
            finally:STATE_LOCK.release()
        if urlsplit(self.path).path=='/api/symbol-history':
            try:
                symbol=parse_qs(urlsplit(self.path).query).get('symbol',[''])[0]
                return self.send(200,market_service.symbol_history(__import__(__name__),symbol))
            except ValueError as e:return self.send(404,{'error':str(e)})
        if self.path=='/api/job': return self.send(200,{**JOB,'instance':TOKEN})
        if self.path.startswith('/api/symbol?'):
            query=parse_qs(urlsplit(self.path).query)
            symbol=query.get('symbol',[''])[0].upper();requested=query.get('as_of',[None])[0]
            with connect() as c:
                prices=[dict(r) for r in c.execute('SELECT * FROM cash WHERE symbol=? AND day<=? ORDER BY day DESC LIMIT 90',(symbol,day(requested) if requested else '9999-12-31'))][::-1]
                d=prices[-1]['day'] if prices else ''
                chain=[dict(r) for r in c.execute("SELECT * FROM derivatives WHERE symbol=? AND day=? AND kind='OPT' AND expiry>? ORDER BY expiry,strike,side",(symbol,d,d))]
            return self.send(200,dict(prices=prices,chain=chain))
        files={'/':('index.html','text/html'),'/config.js':('config.js','text/javascript'),'/cloud-ui.js':('cloud-ui.js','text/javascript'),'/app.js':('app.js','text/javascript'),'/style.css':('style.css','text/css'),'/table-tools.js':('table-tools.js','text/javascript')}
        if self.path not in files: return self.send(404,{'error':'Not found'})
        file,kind=files[self.path]; return self.send(200,(ROOT/'static'/file).read_bytes(),kind)
    def do_POST(self):
        if self.path=='/api/login' and HOSTED:
            if not self.local():return self.send(403,{'error':'Origin not allowed'})
            try:
                length=int(self.headers.get('Content-Length','0'))
                if not 0<length<=4096:raise ValueError('Invalid sign-in request.')
                body=json.loads(self.rfile.read(length));token=ACCESS.login(body.get('password',''))
                return self.send(200,{'token':token})
            except (ValueError,TypeError):return self.send(401,{'error':'Sign-in failed. Check the password, or wait one minute after repeated attempts.'})
        if self.path=='/api/cloud/file':
            if not self.local():return self.send(403,{'error':'Download request origin is not allowed.'})
            try:
                length=int(self.headers.get('Content-Length','0'))
                if not 1<=length<=1024:raise ValueError('Invalid download request.')
                from urllib.parse import parse_qs
                form=parse_qs(self.rfile.read(length).decode('ascii','strict'))
                ticket=form.get('ticket',[''])[0]
            except (ValueError,UnicodeDecodeError):return self.send(400,{'error':'Invalid download request. Please start the download again.'})
            if not consume_download_ticket(ticket):return self.send(403,{'error':'The download link expired or was already used. Start the download again.'})
            return self.send_file(DATA/'cloud-market.zip','International Affairs.zip')
        if not self.authorized():return self.send(401,{'error':'Sign in to your research dashboard.'})
        if not self.local() or self.headers.get('X-Local-Token')!=TOKEN: return self.send(403,{'error':'Refresh the local dashboard and retry.'})
        try:
            length=int(self.headers.get('Content-Length','0'))
            if length>50_000_000: raise ValueError('File exceeds 50 MB limit')
            payload=self.rfile.read(length)
            if self.path=='/api/import':
                if JOB['running']: raise ValueError('Wait for the current task to finish.')
                from urllib.parse import unquote
                name=unquote(self.headers.get('X-Filename','upload.csv'))
                def import_action():
                    if payload[:2]==b'PK':
                        with zipfile.ZipFile(io.BytesIO(payload)) as archive:is_cloud='manifest.json' in archive.namelist()
                        if is_cloud:
                            if HOSTED:raise ValueError('Load the saved Drive copy online. Import a cloud update ZIP on the laptop to merge it into the master history.')
                            with tempfile.TemporaryDirectory(dir=DATA) as folder:
                                file=Path(folder)/'update.zip';file.write_bytes(payload);cloud_runtime.merge_snapshot(__import__(__name__),file)
                            return
                    seg,d,n=parse_file(payload,name)
                    log(f'Imported {n:,} {seg.upper()} records for {d}. Run analysis to refresh results.')
                run_job(import_action)
            else:
                body=json.loads(payload or b'{}')
                if self.path=='/api/cloud-download-ticket':
                    if not (DATA/'cloud-market.zip').exists():raise ValueError('Prepare the market file first.')
                    return self.send(200,{'ticket':create_download_ticket()})
                elif self.path=='/api/cloud-export':run_job(lambda:cloud_runtime.make_snapshot(__import__(__name__)))
                elif self.path=='/api/cloud-refresh':
                    if not HOSTED:raise ValueError('Drive restore is available in hosted mode. The laptop master is never replaced by a cloud snapshot.')
                    run_job(lambda:cloud_runtime.refresh_drive(__import__(__name__),body.get('discard_temporary') is True))
                elif self.path=='/api/portfolio':
                    if body.get('replace') is not True:raise ValueError('Confirm replacement of holdings before restoring a private backup.')
                    if not LOCK.acquire(False):raise ValueError('Wait for the current data task to finish.')
                    try:cloud_runtime.restore_portfolio(__import__(__name__),body['portfolio'])
                    finally:LOCK.release()
                elif self.path=='/api/download': run_job(lambda:market_service.download_reports(__import__(__name__),body['start'],body['end'],body.get('recheck_existing') is True))
                elif self.path=='/api/analyse': run_job(analyse)
                elif self.path=='/api/watch':
                    if not LOCK.acquire(False):raise ValueError('Wait for the current data task to finish.')
                    try:
                        save_position(body)
                    finally:LOCK.release()
                else: return self.send(404,{'error':'Unknown action'})
            return self.send(200,{'ok':True})
        except (ValueError,KeyError,sqlite3.Error) as e: return self.send(400,{'error':str(e)})

if __name__=='__main__':
    init()
    server=ThreadingHTTPServer(('0.0.0.0' if HOSTED else '127.0.0.1',PORT),Handler)
    url=f'http://127.0.0.1:{PORT}'
    print(f'NSE OI + PCR Dashboard: {url}\n'+('Hosted working copy; updates require export/upload to survive restart.' if HOSTED else 'Local only. Close this window to stop. No background downloads.'),flush=True)
    if not HOSTED and '--no-browser' not in __import__('sys').argv: webbrowser.open(url)
    if HOSTED:
        with connect() as c:empty=not c.execute('SELECT 1 FROM cash LIMIT 1').fetchone()
        if empty and os.environ.get('NSE_DRIVE_FILE_ID'):run_job(lambda:cloud_runtime.refresh_drive(__import__(__name__)))
    try: server.serve_forever()
    except KeyboardInterrupt: server.server_close()
