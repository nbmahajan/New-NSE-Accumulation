"""Market snapshots for Drive and private holdings backups."""
import datetime as dt, hashlib, json, os, re, shutil, sqlite3, tempfile, urllib.request, zipfile
from contextlib import closing
from pathlib import Path

PRIVATE=('watch','purchases')
FORMAT='nse-derivatives-market-v2'
LEGACY_FORMAT='nse-flow-market-v1'
PORTFOLIO_FORMAT='nse-derivatives-portfolio-v1'
LEGACY_PORTFOLIO_FORMAT='nse-flow-portfolio-v1'
OBSOLETE=('benchmarks','corporate_actions','data_coverage','disclosures','security_history','security_manual','security_observations','flow_signals','flow_trades','market_calendar','signals','decisions','learning_decisions','learning_models','learning_observations','learning_outcomes','learning_runs')


def setting(c,key,default=None):
    row=c.execute('SELECT value FROM settings WHERE key=?',(key,)).fetchone()
    return row[0] if row else default


def portfolio(app):
    with app.connect() as c:
        return dict(format=PORTFOLIO_FORMAT,created=dt.datetime.now().isoformat(),
            **{name:[dict(r) for r in c.execute('SELECT * FROM '+name)] for name in PRIVATE})


def restore_portfolio(app,data):
    if not isinstance(data,dict) or data.get('format') not in (PORTFOLIO_FORMAT,LEGACY_PORTFOLIO_FORMAT):
        raise ValueError('Choose an exported private holdings backup.')
    rows={name:data.get(name,[]) for name in PRIVATE}
    if any(not isinstance(v,list) or len(v)>20000 for v in rows.values()):raise ValueError('Holdings backup exceeds limits.')
    if any(not isinstance(row,dict) for values in rows.values() for row in values):raise ValueError('Invalid backup records.')
    def symbol(value):
        if not isinstance(value,str) or not re.fullmatch(r'[A-Z0-9&_.-]{1,60}',value):raise ValueError('Invalid backup symbol.')
        return value
    purchases=[];watch=[]
    for p in rows['purchases']:
        d=app.day(p['purchased']) if p.get('purchased') else None
        q,cost=app.number(p['quantity']),app.number(p['cost'])
        if q is None or cost is None or min(q,cost)<=0 or d and d>app.ist_today().isoformat():raise ValueError('Invalid purchase in backup.')
        purchases.append((int(p['id']),symbol(p['symbol']),d,q,cost))
    for p in rows['watch']:watch.append((symbol(p['symbol']),0,0))
    if any(p[0]<=0 for p in purchases) or len({p[0] for p in purchases})!=len(purchases):raise ValueError('Invalid or duplicate purchase identifiers.')
    with app.connect() as c:
        for name in PRIVATE:c.execute('DELETE FROM '+name)
        c.executemany('INSERT INTO purchases VALUES(?,?,?,?,?)',purchases)
        c.executemany('INSERT INTO watch VALUES(?,?,?)',watch)


def digest(path):
    h=hashlib.sha256()
    with Path(path).open('rb') as f:
        for block in iter(lambda:f.read(1024*1024),b''):h.update(block)
    return h.hexdigest()


def _sanitize_database(path):
    with closing(sqlite3.connect(path,timeout=60)) as c:
        names={r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        required={'cash','derivatives','settings'}
        if not required<=names:raise ValueError('Cloud database is missing cash, derivatives or settings data.')
        c.execute('CREATE TABLE IF NOT EXISTS contract_lots(symbol TEXT,day TEXT,expiry TEXT,lot REAL,PRIMARY KEY(symbol,day,expiry))')
        c.execute('CREATE TABLE IF NOT EXISTS files(day TEXT,segment TEXT,filename TEXT,rows INTEGER,imported TEXT,PRIMARY KEY(day,segment))')
        c.execute('CREATE TABLE IF NOT EXISTS nse_downloads(day TEXT,segment TEXT,filename TEXT,sha256 TEXT,bytes INTEGER,rows INTEGER,transport TEXT,verified TEXT,PRIMARY KEY(day,segment))')
        c.execute('CREATE TABLE IF NOT EXISTS equities(symbol TEXT PRIMARY KEY,name TEXT,isin TEXT,listed TEXT)')
        c.execute('CREATE TABLE IF NOT EXISTS watch(symbol TEXT PRIMARY KEY,quantity REAL,cost REAL)')
        c.execute('CREATE TABLE IF NOT EXISTS purchases(id INTEGER PRIMARY KEY,symbol TEXT NOT NULL,purchased TEXT,quantity REAL NOT NULL,cost REAL NOT NULL)')
        c.execute("DELETE FROM files WHERE segment IN ('indices','securities')")
        c.execute("DELETE FROM nse_downloads WHERE segment IN ('indices','securities')")
        for table in OBSOLETE:
            c.execute('DROP TABLE IF EXISTS '+table)
        c.execute("DELETE FROM settings WHERE key IN ('audit','flow_validation','flow_config','flow_analysed','learning_report','learning_paused','learning_revision','learning_baseline','learning_training')")
        c.execute("DELETE FROM settings WHERE key='simplified_derivatives_dashboard_v1'")
        c.execute("INSERT OR REPLACE INTO settings VALUES('simplified_derivatives_dashboard_v2','1')")
        c.commit()
        c.execute('VACUUM')
        if c.execute('PRAGMA quick_check').fetchone()[0]!='ok':raise ValueError('Cloud database failed its integrity check.')


def make_snapshot(app,destination=None):
    """Create a compact market-only ZIP for Drive without changing the local master."""
    destination=Path(destination or app.DATA/'cloud-market.zip')
    destination.parent.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(dir=destination.parent) as work:
        db=Path(work)/'research.db'
        target=sqlite3.connect(db,uri=True)
        try:
            # Keep SQLite's working set below the memory limit on small hosted instances.
            target.execute('PRAGMA temp_store=FILE')
            target.execute('PRAGMA cache_spill=ON')
            target.execute('PRAGMA main.cache_size=-8192')
            target.execute('PRAGMA main.mmap_size=0')
            target.execute('ATTACH DATABASE ? AS full',(app.DB.resolve().as_uri()+'?mode=ro',))
            target.execute('PRAGMA full.cache_size=-8192')
            target.execute('PRAGMA full.mmap_size=0')
            names={r[0] for r in target.execute("SELECT name FROM full.sqlite_master WHERE type='table'")}
            required={'cash','derivatives','settings','equities','files','nse_downloads','contract_lots'}
            if not required<=names:raise ValueError('Local database is missing market tables; reopen the dashboard to update it.')
            for name in ('cash','derivatives','settings','equities','files','nse_downloads','contract_lots'):
                schema=target.execute('SELECT sql FROM full.sqlite_master WHERE type=? AND name=?',('table',name)).fetchone()[0]
                target.execute(schema)
            dates=[r[0] for r in target.execute('SELECT DISTINCT day FROM full.cash ORDER BY day')]
            if not dates:raise ValueError('Load market data before preparing a cloud file.')
            cutoff=dates[max(0,len(dates)-120)]
            fo=[r[0] for r in target.execute('SELECT DISTINCT day FROM full.derivatives ORDER BY day DESC LIMIT 120')]
            derivative_cutoff=min(fo) if fo else dates[-1]
            # Use the (symbol, day) primary-key index to fetch each symbol's newest
            # 120 sessions. A global ROW_NUMBER sort of the full cash table can
            # exhaust the memory available to a free hosted instance.
            for (symbol,) in target.execute('SELECT DISTINCT symbol FROM full.cash ORDER BY symbol'):
                target.execute('INSERT INTO cash SELECT symbol,day,open,high,low,close,volume,turnover,delivery,delivery_pct FROM full.cash WHERE symbol=? ORDER BY day DESC LIMIT 120',(symbol,))
            target.execute('INSERT INTO derivatives SELECT * FROM full.derivatives WHERE day>=?',(derivative_cutoff,))
            target.execute('INSERT INTO contract_lots SELECT * FROM full.contract_lots WHERE day>=?',(derivative_cutoff,))
            target.execute('INSERT INTO equities SELECT * FROM full.equities')
            target.execute("INSERT INTO files SELECT * FROM full.files WHERE segment IN ('cash','fo') AND day>=?",(cutoff,))
            target.execute("INSERT INTO nse_downloads SELECT * FROM full.nse_downloads WHERE segment IN ('cash','fo') AND day>=?",(derivative_cutoff,))
            target.execute("INSERT INTO settings SELECT key,value FROM full.settings WHERE key IN ('data_revision','equity_master_date','purchases_migrated','simplified_derivatives_dashboard_v2')")
            original=target.execute('SELECT COUNT(*) FROM full.cash').fetchone()[0]
            info=dict(format=FORMAT,created=dt.datetime.now(dt.timezone.utc).isoformat(),through=dates[-1],
                data_revision=int(setting(target,'data_revision','0')),retained_cash_rows_per_symbol=120,
                retained_derivative_sessions=len(fo),source_cash_rows=original,private_holdings_included=False,full_history=False)
            target.commit()
            for sql,table in target.execute("SELECT sql,tbl_name FROM full.sqlite_master WHERE type='index' AND sql IS NOT NULL").fetchall():
                if table in required:
                    target.execute(sql)
            target.commit()
            if target.execute('PRAGMA quick_check').fetchone()[0]!='ok':raise ValueError('Export database failed its check.')
        finally:target.close()
        info['database_sha256']=digest(db);info['database_bytes']=db.stat().st_size
        partial=destination.with_suffix('.zip.part')
        try:
            with zipfile.ZipFile(partial,'w',compression=zipfile.ZIP_DEFLATED,compresslevel=6) as z:
                z.write(db,'research.db');z.writestr('manifest.json',json.dumps(info,indent=2))
            os.replace(partial,destination)
        finally:partial.unlink(missing_ok=True)
    app.log(f'Market file ready for Drive · {destination.stat().st_size/1048576:.1f} MB. Holdings are excluded.')
    return info


def install_snapshot(app,archive,preserve_private=True):
    with tempfile.TemporaryDirectory(dir=app.DATA) as work:
        candidate=Path(work)/'research.db'
        with zipfile.ZipFile(archive) as z:
            if set(z.namelist())!={'research.db','manifest.json'} or len(z.namelist())!=2:raise ValueError('Choose a market ZIP exported by this dashboard.')
            if z.getinfo('manifest.json').file_size>32768 or z.getinfo('research.db').file_size>1_500_000_000:raise ValueError('Cloud archive exceeds limits.')
            info=json.loads(z.read('manifest.json'))
            if info.get('format') not in (FORMAT,LEGACY_FORMAT) or info.get('private_holdings_included') is not False:raise ValueError('Unsupported cloud snapshot format.')
            with z.open('research.db') as source,candidate.open('wb') as dest:shutil.copyfileobj(source,dest,1024*1024)
        if digest(candidate)!=info.get('database_sha256'):raise ValueError('Cloud file checksum mismatch; current data was preserved.')
        old=portfolio(app) if preserve_private and app.DB.exists() else None
        _sanitize_database(candidate)
        with closing(sqlite3.connect(candidate)) as c:
            if old:
                for table in PRIVATE:
                    values=[tuple(row[k] for k in (('symbol','quantity','cost') if table=='watch' else ('id','symbol','purchased','quantity','cost'))) for row in old[table]]
                    c.executemany('INSERT INTO '+table+' VALUES('+','.join('?' for _ in values[0])+')',values) if values else None
            c.execute('INSERT OR REPLACE INTO settings VALUES(?,?)',('cloud_source',json.dumps(info)))
            c.execute('INSERT OR REPLACE INTO settings VALUES(?,?)',('cloud_baseline_revision',setting(c,'data_revision','0')))
            c.commit()
        os.replace(candidate,app.DB)
    app.log(f'Saved Drive market file loaded · through {info.get("through","unknown date")}. Local holdings preserved.')
    return info


def merge_snapshot(app,archive):
    with tempfile.TemporaryDirectory(dir=app.DATA) as work:
        class Stage:
            DATA=Path(work)
            DB=DATA/'research.db'
            log=staticmethod(lambda message:None)
        info=install_snapshot(Stage,archive,preserve_private=False)
        tables=('cash','derivatives','contract_lots','files','nse_downloads')
        with app.connect() as c:
            c.execute('ATTACH DATABASE ? AS incoming',(Stage.DB.resolve().as_uri()+'?mode=ro',))
            before=c.total_changes
            for name in tables:c.execute('INSERT OR IGNORE INTO main.'+name+' SELECT * FROM incoming.'+name)
            incoming_date=c.execute("SELECT value FROM incoming.settings WHERE key='equity_master_date'").fetchone()
            if incoming_date and incoming_date[0]>setting(c,'equity_master_date',''):
                c.execute('DELETE FROM main.equities');c.execute('INSERT INTO main.equities SELECT * FROM incoming.equities')
                c.execute('INSERT OR REPLACE INTO main.settings VALUES(?,?)',('equity_master_date',incoming_date[0]))
            added=c.total_changes-before
            if added:
                c.execute("INSERT INTO settings(key,value) VALUES('data_revision','1') ON CONFLICT(key) DO UPDATE SET value=CAST(value AS INTEGER)+1")
        folder=app.DATA/'downloads';folder.mkdir(exist_ok=True)
        shutil.copyfile(archive,folder/('cloud_update_'+digest(archive)[:16]+'.zip'))
    app.log(f'Merged {added:,} market rows through {info.get("through","unknown date")}. Existing records and local holdings preserved. Refresh the dashboard.')
    return added


def status(app):
    with app.connect() as c:
        source=json.loads(setting(c,'cloud_source','null'))
        snapshot=json.loads(setting(c,'cloud_snapshot','null'))
        revision=int(setting(c,'data_revision','0'));baseline=int(setting(c,'cloud_baseline_revision',str(revision)))
    file=app.DATA/'cloud-market.zip';ready=False
    if file.exists():
        try:
            with zipfile.ZipFile(file) as z:
                exported=json.loads(z.read('manifest.json'))
                ready=exported.get('format')==FORMAT and exported.get('data_revision')==revision
        except (ValueError,KeyError,zipfile.BadZipFile):pass
    return dict(hosted=app.HOSTED,drive_configured=bool(os.environ.get('NSE_DRIVE_FILE_ID')),
        saved_through=source.get('through') if source else None,unsaved_market_changes=bool(source and revision!=baseline),
        limited_history=bool(snapshot),snapshot=snapshot,export_ready=ready,export_mb=round(file.stat().st_size/1048576,1) if file.exists() else None)


def refresh_drive(app,discard=False):
    if status(app)['unsaved_market_changes'] and not discard:raise ValueError('Temporary market updates exist. Export them before replacing with the saved Drive copy.')
    file_id=os.environ.get('NSE_DRIVE_FILE_ID','')
    if not re.fullmatch('[A-Za-z0-9_-]{10,200}',file_id):raise ValueError('Set NSE_DRIVE_FILE_ID to the market ZIP file ID in Render settings.')
    import gdown
    app.log('Downloading the saved market file from Google Drive…')
    with tempfile.TemporaryDirectory(dir=app.DATA) as work:
        path=Path(work)/'download.zip'
        result=gdown.download(id=file_id,output=str(path),quiet=True,use_cookies=False)
        if not result or not path.exists() or path.stat().st_size>350_000_000:raise ValueError('Drive download failed or exceeded 350 MB. Check file sharing and retry.')
        return install_snapshot(app,path)
