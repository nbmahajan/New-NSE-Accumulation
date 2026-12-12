"""Build the public Render static frontend; never copy data, secrets or source backups."""
import json,os,shutil
from pathlib import Path
from urllib.parse import urlsplit

def build(destination=None,api_url=None):
    root=Path(__file__).resolve().parent
    destination=Path(destination or root/'dist');destination.mkdir(parents=True,exist_ok=True)
    api=(api_url if api_url is not None else os.environ.get('NSE_API_BASE_URL',os.environ.get('VITE_API_URL',''))).strip().rstrip('/')
    u=urlsplit(api)
    if api and (not u.hostname or u.username or u.path or u.query or u.fragment or (u.scheme!='https' and not (u.scheme=='http' and u.hostname in ('localhost','127.0.0.1')))):raise ValueError('Use the backend HTTPS origin as NSE_API_BASE_URL.')
    for name in ('index.html','style.css','table-tools.js','cloud-ui.js','app.js'):
        shutil.copyfile(root/'static'/name,destination/name)
    (destination/'config.js').write_text('window.RESEARCH_API_BASE='+json.dumps(api)+';\n',encoding='utf-8')
    page=(destination/'index.html').read_text(encoding='utf-8')
    csp="default-src 'self'; style-src 'self'; script-src 'self'; img-src 'self' data:; connect-src 'self'"+(' '+api if api else '')+"; object-src 'none'; base-uri 'self'"
    page=page.replace('<head>','<head><meta http-equiv="Content-Security-Policy" content="'+csp+'">')
    (destination/'index.html').write_text(page,encoding='utf-8')
    return destination

if __name__=='__main__':print('Static frontend ready:',build())
