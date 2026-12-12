"""Single-owner hosted access. Tokens avoid third-party cookies on iPhone Safari."""
import base64,hashlib,hmac,json,os,secrets,threading,time
from urllib.parse import urlsplit

class Access:
    def __init__(self,enabled=False,env=None):
        env=os.environ if env is None else env
        self.enabled=enabled;self.password=env.get('NSE_DASHBOARD_PASSWORD','')
        self.key=env.get('NSE_SESSION_SECRET','').encode() or secrets.token_bytes(32)
        self.origins=set()
        for value in (env.get('NSE_ALLOWED_ORIGINS','')+','+env.get('RENDER_EXTERNAL_URL','')).split(','):
            value=value.strip().rstrip('/')
            if not value:continue
            u=urlsplit(value)
            if not u.hostname or u.path or u.query or u.fragment or u.username or (u.scheme!='https' and not (u.scheme=='http' and u.hostname in ('localhost','127.0.0.1'))):raise ValueError('Hosted origins must be HTTPS origins (loopback HTTP is allowed for local verification).')
            self.origins.add(value)
        if enabled and (len(self.password)<12 or not self.origins):raise ValueError('Hosted mode requires NSE_DASHBOARD_PASSWORD (at least 12 characters) and NSE_ALLOWED_ORIGINS / RENDER_EXTERNAL_URL.')
        if enabled and len(self.key)<32:raise ValueError('NSE_SESSION_SECRET must contain at least 32 characters when set.')
        self.attempts=[];self.lock=threading.Lock()
    def origin_allowed(self,origin):return not origin or origin.rstrip('/') in self.origins
    def login(self,password,now=None):
        now=int(time.time() if now is None else now)
        with self.lock:
            self.attempts=[t for t in self.attempts if t>now-60]
            if len(self.attempts)>=12:raise ValueError('Too many sign-in attempts. Wait one minute and retry.')
            if not secrets.compare_digest(str(password).encode(),self.password.encode()):
                self.attempts.append(now);raise ValueError('Password not recognised.')
        payload=base64.urlsafe_b64encode(json.dumps({'exp':now+12*3600,'nonce':secrets.token_hex(12)},separators=(',',':')).encode()).decode().rstrip('=')
        signature=hmac.new(self.key,payload.encode(),hashlib.sha256).hexdigest()
        return payload+'.'+signature
    def valid(self,authorization,now=None):
        if not self.enabled:return True
        try:
            prefix,token=authorization.split(' ',1)
            payload,signature=token.split('.')
            if prefix!='Bearer' or not hmac.compare_digest(signature,hmac.new(self.key,payload.encode(),hashlib.sha256).hexdigest()):return False
            data=json.loads(base64.urlsafe_b64decode(payload+'='*(-len(payload)%4)))
            return (time.time() if now is None else now)<data['exp']
        except (ValueError,KeyError,TypeError):return False
