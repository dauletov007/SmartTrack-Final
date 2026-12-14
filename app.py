"""SmartTrack US1–12 — FastAPI + PostgreSQL. Python 3.9+."""
import os, re, hmac, time, json, ssl, secrets, hashlib, smtplib, logging, argparse, getpass
from contextlib import contextmanager
from datetime import datetime, timezone
from email.message import EmailMessage
from pathlib import Path
from fastapi import FastAPI, Request, Form, HTTPException
from fastapi.exception_handlers import http_exception_handler, request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from urllib.parse import urlencode, urlparse
from fastapi.responses import RedirectResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.middleware.sessions import SessionMiddleware
from starlette.exceptions import HTTPException as StarletteHTTPException
from psycopg import connect
from psycopg.rows import dict_row

import student_coach
import assistant
import i18n
from http import HTTPStatus
from i18n import gettext as _, ngettext as _n, pgettext as _c, N_

ROOT=Path(__file__).resolve().parent
DATABASE_URL=os.environ.get('DATABASE_URL','')
SECRET=os.environ.get('SESSION_SECRET','')
if not SECRET:
    fp=ROOT/'.session_secret'
    if not fp.exists():
        fp.write_text(secrets.token_urlsafe(64));fp.chmod(0o600)
    SECRET=fp.read_text().strip()
app=FastAPI(title='SmartTrack')
# LanguageMiddleware is added first so that it runs inside SessionMiddleware (it reads the language from the session).
app.add_middleware(i18n.LanguageMiddleware)
app.add_middleware(SessionMiddleware,secret_key=SECRET,same_site='lax',https_only=os.environ.get('COOKIE_SECURE')=='1',max_age=60*60*24)
app.mount('/static',StaticFiles(directory=ROOT/'static'),name='static')
tpl=Jinja2Templates(directory=str(ROOT/'templates'))
i18n.install(tpl.env)
from jinja2 import pass_context
from urllib.parse import quote
@pass_context
def _lang_url(ctx,code):
    """Link of the EN/RU switch: back to this page with its query string. A page rendered by a POST has no
    reloadable URL, so the switch then returns to the referring page instead."""
    req=ctx.get('request')
    if req is None or req.method!='GET':return '/lang/'+code
    here=req.url.path+('?'+req.url.query if req.url.query else '')
    return '/lang/%s?next=%s'%(code,quote(here,safe=''))
tpl.env.globals['lang_url']=_lang_url
def _class_type_label(code):
    from schedule import CLASS_TYPES
    label=CLASS_TYPES.get(code)
    return _c('class type',label) if label else (code or '')
tpl.env.globals['class_type_label']=_class_type_label
def _festive_logo(today=None):
    """Seasonal Santa hat on the logo, 1 December - 10 January inclusive (Almaty time, UTC+5). Cosmetic only."""
    from datetime import timedelta
    d=today or datetime.now(timezone(timedelta(hours=5))).date()
    return (d.month==12) or (d.month==1 and d.day<=10)
tpl.env.globals['festive_logo']=_festive_logo
def _fmt_time(ts):
    try:return datetime.fromtimestamp(int(ts)).strftime('%Y-%m-%d %H:%M')  # numeric: the same in both languages
    except (TypeError,ValueError,OverflowError,OSError):return '—'
def _fmt_num(v):
    from academic import fmt_num
    return fmt_num(v)
tpl.env.filters['dt']=_fmt_time
# Cache-busting: the URL of CSS/JS changes whenever their content changes, so browsers never keep an old copy.
tpl.env.globals['asset_v']=hashlib.sha256(b''.join((ROOT/'static'/n).read_bytes() for n in ('style.css','app.js'))).hexdigest()[:10]
tpl.env.filters['num']=_fmt_num
tpl.env.filters['num_pts']=_fmt_num  # weighted points, 2 decimals, trailing zeros stripped
def _fmt_pct(v):
    from performance import fmt_pct
    return fmt_pct(v)
tpl.env.filters['pct']=_fmt_pct
def _category(v):
    from performance import CATEGORY_LABELS
    return _(CATEGORY_LABELS.get(v,'Not configured'))
tpl.env.filters['category']=_category
logger=logging.getLogger('smarttrack')

def now(): return int(time.time())
def digest(x): return hashlib.sha256(x.encode()).hexdigest()
def pwd_hash(p):
    salt=secrets.token_bytes(16)
    return 'pbkdf2$600000$'+salt.hex()+'$'+hashlib.pbkdf2_hmac('sha256',p.encode(),salt,600000).hex()
def pwd_valid(p,stored):
    try:
        alg,count,salt,expected=stored.split('$')
        if alg!='pbkdf2' or not 100000<=int(count)<=2000000:return False
        return hmac.compare_digest(hashlib.pbkdf2_hmac('sha256',p.encode(),bytes.fromhex(salt),int(count)),bytes.fromhex(expected))
    except (ValueError,AttributeError,TypeError):return False

@contextmanager
def db():
    if not DATABASE_URL:raise RuntimeError('DATABASE_URL is required. Read README.md')
    with connect(DATABASE_URL,row_factory=dict_row) as conn:
        with conn.cursor() as cur:yield cur
        conn.commit()

def setup():
    with db() as c:
        c.execute('''CREATE TABLE IF NOT EXISTS users (
        id BIGSERIAL PRIMARY KEY,email TEXT NOT NULL UNIQUE,password_hash TEXT NOT NULL,
        full_name TEXT NOT NULL,role TEXT NOT NULL CHECK(role IN ('student','teacher','parent','admin')),
        verified BOOLEAN NOT NULL DEFAULT FALSE,teacher_status TEXT NOT NULL DEFAULT 'none',
        blocked BOOLEAN NOT NULL DEFAULT FALSE,session_version INTEGER NOT NULL DEFAULT 0,
        created_at BIGINT NOT NULL)''')
        c.execute('''CREATE TABLE IF NOT EXISTS profiles(user_id BIGINT PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
        university TEXT DEFAULT '',faculty TEXT DEFAULT '',major TEXT DEFAULT '',study_year TEXT DEFAULT '',
        department TEXT DEFAULT '',subjects TEXT DEFAULT '',position TEXT DEFAULT '',relationship TEXT DEFAULT '')''')
        c.execute('''CREATE TABLE IF NOT EXISTS codes(id BIGSERIAL PRIMARY KEY,user_id BIGINT REFERENCES users(id) ON DELETE CASCADE,
        purpose TEXT NOT NULL,code_hash TEXT NOT NULL,expires_at BIGINT NOT NULL,attempts INTEGER NOT NULL DEFAULT 0,
        consumed BOOLEAN NOT NULL DEFAULT FALSE,created_at BIGINT NOT NULL)''')
        c.execute('''CREATE TABLE IF NOT EXISTS invites(id BIGSERIAL PRIMARY KEY,student_id BIGINT NOT NULL REFERENCES users(id),
        code_hash TEXT NOT NULL UNIQUE,expires_at BIGINT NOT NULL,used_by BIGINT REFERENCES users(id),revoked BOOLEAN NOT NULL DEFAULT FALSE)''')
        c.execute('''CREATE TABLE IF NOT EXISTS parent_links(parent_id BIGINT REFERENCES users(id),student_id BIGINT REFERENCES users(id),
        linked_at BIGINT NOT NULL,PRIMARY KEY(parent_id,student_id))''')
        c.execute('''CREATE TABLE IF NOT EXISTS audit(id BIGSERIAL PRIMARY KEY,actor_id BIGINT REFERENCES users(id),
        action TEXT NOT NULL,target_id BIGINT,created_at BIGINT NOT NULL)''')
        c.execute('''CREATE TABLE IF NOT EXISTS login_attempts(email TEXT PRIMARY KEY,count INTEGER NOT NULL DEFAULT 0,
        last_at BIGINT NOT NULL)''')
        from academic import migrate
        migrate(c)

# --- Email delivery ------------------------------------------------------------------------------------------------
# EMAIL_PROVIDER chooses the transport: 'brevo' or 'resend' (HTTPS API on port 443, works where SMTP ports are blocked,
# e.g. Render Free), 'smtp' (local use), or 'console' (DEVELOPMENT_EMAIL, local testing). Unset: the first one configured
# in that order. A failed delivery raises an exception whose text never contains the message body (one-time codes).
EMAIL_TIMEOUT=15
EMAIL_API_URLS={'brevo':'https://api.brevo.com/v3/smtp/email','resend':'https://api.resend.com/emails'}

class EmailError(RuntimeError):
    pass

def email_provider():
    chosen=os.getenv('EMAIL_PROVIDER','').strip().lower()
    if chosen:
        if chosen not in ('brevo','resend','smtp','console'):raise EmailError('Unknown EMAIL_PROVIDER %r (use brevo, resend, smtp or console)'%chosen)
        return chosen
    if os.getenv('BREVO_API_KEY'):return 'brevo'
    if os.getenv('RESEND_API_KEY'):return 'resend'
    if os.getenv('SMTP_HOST') and os.getenv('SMTP_USER') and os.getenv('SMTP_PASSWORD'):return 'smtp'
    if os.getenv('DEVELOPMENT_EMAIL')=='1':return 'console'
    return ''

def _post_json(url,headers,payload):
    import urllib.request, urllib.error
    req=urllib.request.Request(url,data=json.dumps(payload).encode('utf-8'),method='POST',
                               headers={'Content-Type':'application/json','Accept':'application/json','User-Agent':'SmartTrack',**headers})
    try:
        with urllib.request.urlopen(req,timeout=EMAIL_TIMEOUT) as r:
            if r.status>=300:raise EmailError('Email API answered HTTP %d'%r.status)
    except urllib.error.HTTPError as e:
        raise EmailError('Email API answered HTTP %d'%e.code) from None      # the response may echo the request: not kept
    except urllib.error.URLError as e:
        raise EmailError('Email API unreachable (%s)'%type(e.reason).__name__) from None

def _api_sender(provider):
    address=os.getenv('EMAIL_FROM','').strip()
    if not address:raise EmailError('Set EMAIL_FROM to the verified sender address for %s'%provider)
    return address,os.getenv('EMAIL_FROM_NAME','SmartTrack').strip() or 'SmartTrack'

def send_mail(to,subject,body,secret=False):
    """Send one plain-text email. secret=True: the body holds a one-time code; it is never printed or logged."""
    provider=email_provider()
    if provider=='brevo':
        key=os.getenv('BREVO_API_KEY','')
        if not key:raise EmailError('Set BREVO_API_KEY')
        address,name=_api_sender('Brevo')
        _post_json(EMAIL_API_URLS['brevo'],{'api-key':key},
                   {'sender':{'email':address,'name':name},'to':[{'email':to}],'subject':subject,'textContent':body})
    elif provider=='resend':
        key=os.getenv('RESEND_API_KEY','')
        if not key:raise EmailError('Set RESEND_API_KEY')
        address,name=_api_sender('Resend')
        _post_json(EMAIL_API_URLS['resend'],{'Authorization':'Bearer '+key},
                   {'from':'%s <%s>'%(name,address),'to':[to],'subject':subject,'text':body})
    elif provider=='smtp':
        host=os.getenv('SMTP_HOST','');user=os.getenv('SMTP_USER','');pw=os.getenv('SMTP_PASSWORD','')
        msg=EmailMessage();msg['From']=os.getenv('SMTP_FROM',user);msg['To']=to;msg['Subject']=subject;msg.set_content(body)
        with smtplib.SMTP(host,int(os.getenv('SMTP_PORT','587')),timeout=EMAIL_TIMEOUT) as s:
            s.starttls(context=ssl.create_default_context());s.login(user,pw);s.send_message(msg)
    elif provider=='console':
        if secret:
            print('\n[LOCAL TEST EMAIL] TO:',to,'\nSUBJECT:',subject,'\n(body hidden: it contains a one-time code; configure an email provider to receive it)\n',flush=True);return
        print('\n[LOCAL TEST EMAIL] TO:',to,'\nSUBJECT:',subject,'\n'+body+'\n',flush=True)
    else:raise EmailError('Email not configured: set BREVO_API_KEY or RESEND_API_KEY (HTTPS), SMTP credentials, or DEVELOPMENT_EMAIL=1 (local testing only)')

def issue_code(c,uid,purpose,minutes=10):
    c.execute('UPDATE codes SET consumed=TRUE WHERE user_id=%s AND purpose=%s AND NOT consumed',(uid,purpose))
    code=f'{secrets.randbelow(1000000):06d}'
    c.execute('INSERT INTO codes(user_id,purpose,code_hash,expires_at,created_at) VALUES(%s,%s,%s,%s,%s)',
              (uid,purpose,digest(f'{uid}:{purpose}:{code}'),now()+minutes*60,now()))
    return code

def use_code(c,uid,purpose,code):
    row=c.execute('SELECT * FROM codes WHERE user_id=%s AND purpose=%s AND NOT consumed ORDER BY id DESC LIMIT 1 FOR UPDATE',(uid,purpose)).fetchone()
    if not row or row['expires_at']<now() or row['attempts']>=5:return False
    c.execute('UPDATE codes SET attempts=attempts+1 WHERE id=%s',(row['id'],))
    if not hmac.compare_digest(row['code_hash'],digest(f'{uid}:{purpose}:{code.strip()}')):return False
    c.execute('UPDATE codes SET consumed=TRUE WHERE id=%s',(row['id'],));return True

def csrf(req):
    if not req.session.get('csrf'):req.session['csrf']=secrets.token_urlsafe(32)
    return req.session['csrf']
def guard(req,entered):
    if not entered or not hmac.compare_digest(req.session.get('csrf',''),entered):raise HTTPException(403,_('Invalid form token'))
def current(req):
    uid=req.session.get('uid')
    if not uid:return None
    with db() as c:u=c.execute('SELECT * FROM users WHERE id=%s',(uid,)).fetchone()
    if not u or u['blocked'] or not u['verified'] or u['session_version']!=req.session.get('sv'):return None
    if u['role']=='teacher' and u['teacher_status']!='approved':return None
    if req.session.get('demo') and not demo_login_allowed(u):
        req.session.clear();return None    # demo access expired or was withdrawn: sign in normally (with the emailed code)
    return u

def view(req,page,**extra):
    lang=i18n.get_language(); user=current(req)
    error=extra.pop('error','') or req.session.pop('academic_error','')
    notice=extra.pop('notice','') or req.session.pop('academic_notice','')
    draft=req.session.pop('academic_subject_draft',{}) if page=='academic_courses' else {}
    nav_counts,nav_children={},[]
    if user and DATABASE_URL:
        try:nav_counts,nav_children=_nav_context(user)
        except Exception:logger.exception('Navigation context unavailable')
    return tpl.TemplateResponse(request=req,name=page+'.html',context={
        'csrf':csrf(req),'lang':lang,'user':user,'error':error,'notice':notice,
        'subject_draft':draft,'nav_counts':nav_counts,'nav_children':nav_children,**extra})

def _nav_context(user):
    """Read-only sidebar data: attention counters (admin/teacher) and linked children (parent)."""
    with db() as c:
        if user['role']=='admin':
            row=c.execute("""SELECT (SELECT COUNT(*) FROM group_join_requests WHERE status='pending') pending_requests,
                (SELECT COUNT(*) FROM users WHERE role='teacher' AND verified AND teacher_status='pending_approval' AND NOT blocked) pending_teachers""").fetchone()
            return dict(row),[]
        if user['role']=='parent':
            kids=c.execute("""SELECT u.id,u.full_name FROM parent_links l JOIN users u ON u.id=l.student_id
                WHERE l.parent_id=%s AND u.role='student' ORDER BY u.full_name""",(user['id'],)).fetchall()
            return {},kids
    return {},[]

def _safe_back(req,explicit=None):
    """Local page to return to after a form error (never an external URL)."""
    if explicit and explicit.startswith('/') and not explicit.startswith('//'):return explicit
    referer=urlparse(req.headers.get('referer',''))
    if referer.path.startswith('/') and not referer.path.startswith('//') and referer.netloc in ('',req.url.netloc):
        return referer.path+('?'+referer.query if referer.query else '')
    return '/academic' if req.url.path.startswith('/academic') else '/dashboard'

def _wants_html(req):
    return 'text/html' in req.headers.get('accept','')

ERROR_TITLES={403:N_('Access denied'),404:N_('Not found'),409:N_('Action not available'),400:N_('Please check the form')}

@app.exception_handler(StarletteHTTPException)  # also catches unknown addresses (router 404/405)
async def friendly_academic_error(req:Request, exc:StarletteHTTPException):
    # Security denials keep their HTTP status. Correctable form problems (400/404/409/422)
    # on academic/admin forms go back to the page with a readable message instead of JSON.
    if req.method=='POST' and (req.url.path.startswith('/academic/') or req.url.path=='/admin/action' or req.url.path.startswith('/admin/users/')) and exc.status_code in (400,404,409,422):
        req.session['academic_error']=str(exc.detail)
        return RedirectResponse(_safe_back(req,getattr(exc,'back',None)),status_code=303)
    if _wants_html(req) and exc.status_code in ERROR_TITLES:
        login=exc.detail==_('Login required')
        # Bare HTTP errors carry Starlette's English phrase ("Not Found"); show it in the interface language.
        message=str(exc.detail) if exc.detail!=HTTPStatus(exc.status_code).phrase else _(ERROR_TITLES[exc.status_code])
        resp=view(req,'message',heading=_(ERROR_TITLES[exc.status_code]),message=message,
                  next_url='/login' if login else ('/academic' if req.session.get('uid') else '/'))
        resp.status_code=exc.status_code
        return resp
    return await http_exception_handler(req,exc)

@app.exception_handler(RequestValidationError)
async def friendly_validation_error(req:Request, exc:RequestValidationError):
    if req.method=='POST' and (req.url.path.startswith('/academic/') or req.url.path=='/admin/action' or req.url.path.startswith('/admin/users/')):
        req.session['academic_error']=_('Please fill in all required fields and try again.')
        return RedirectResponse(_safe_back(req),status_code=303)
    return await request_validation_exception_handler(req,exc)

def go(path):return RedirectResponse(path,status_code=303)
def require(req,role=None):
    u=current(req)
    if not u:raise HTTPException(403,_('Login required'))
    if role and u['role']!=role:raise HTTPException(403,_('Not permitted'))
    return u
def audit(c,uid,action,target=None,details=''):
    c.execute('INSERT INTO audit(actor_id,action,target_id,created_at,details) VALUES(%s,%s,%s,%s,%s)',(uid,action,target,now(),(details or '')[:500]))

@app.get('/')
def home(req:Request):return view(req,'home')
def clear_session(req):
    """Sign out (or end a session after a password change) but keep the visitor's interface language.
    The user's temporary assistant conversation is deleted as well."""
    assistant.drop_chat(req.session.get('assistant_chat'))
    language=req.session.get('lang');req.session.clear()
    if language in i18n.LANGUAGES:req.session['lang']=language

_LOCAL_PATH=re.compile(r'^/(?![/\\])[^\s\x00-\x1f]*$')
def local_target(value):
    """A same-site path with its query string, or None. Rejects absolute, scheme-relative (//, /\\) and odd URLs."""
    if not value or len(value)>2000:return None
    parsed=urlparse(value)
    if parsed.scheme or parsed.netloc or not _LOCAL_PATH.match(value):return None
    return value

@app.get('/lang/{lang}')
def setlang(req:Request,lang:str,next:str=''):
    """Switch the interface language and return to the same page, query string (tab, semester, filters) included."""
    if lang not in i18n.LANGUAGES:raise HTTPException(404)
    req.session['lang']=lang
    target=local_target(next)
    if not target:
        referer=urlparse(req.headers.get('referer',''))
        if referer.netloc in ('',req.url.netloc):
            target=local_target(referer.path+('?'+referer.query if referer.query else ''))
    if not target or target.split('?')[0].startswith('/lang/'):target='/'
    return go(target)
def email_step(path, email):
    return path + '?' + urlencode({'email': email})


def available_invitation(conn, code):
    return conn.execute("""SELECT inv.id, inv.student_id FROM invites inv
        JOIN users student ON student.id = inv.student_id
        WHERE inv.code_hash = %s AND NOT inv.revoked AND inv.used_by IS NULL AND inv.expires_at > %s
          AND student.role = 'student' AND NOT student.blocked AND student.verified
        FOR UPDATE OF inv""", (digest(code.strip()), now())).fetchone()


@app.get('/register')
def register_page(req:Request):return view(req,'register')
@app.post('/register')
def register(req:Request,full_name:str=Form(...),email:str=Form(...),password:str=Form(...),role:str=Form(...),invite_code:str=Form(''),csrf_token:str=Form(...)):
    guard(req,csrf_token);email=email.strip().lower();full_name=full_name.strip()
    if role not in ('student','teacher','parent') or not re.fullmatch(r'[^\s@]+@[^\s@]+\.[^\s@]+',email) or len(password)<8 or len(full_name)<2:
        return view(req,'register',error=_('Please check your name, email, password (8+ characters) and role.'))
    with db() as c:
        if c.execute('SELECT id FROM users WHERE email=%s',(email,)).fetchone():return view(req,'register',error=_('Email already registered.'))
        inv=None
        if role=='parent':
            inv=available_invitation(c, invite_code)
            if not inv:return view(req,'register',error=_('Invalid or expired student invitation.'))
        u=c.execute('INSERT INTO users(email,password_hash,full_name,role,teacher_status,created_at) VALUES(%s,%s,%s,%s,%s,%s) RETURNING id',
          (email,pwd_hash(password),full_name,role,'pending_email' if role=='teacher' else 'none',now())).fetchone()
        uid=u['id'];c.execute('INSERT INTO profiles(user_id) VALUES(%s)',(uid,))
        if inv:
            c.execute('UPDATE invites SET used_by=%s WHERE id=%s',(uid,inv['id']))
            c.execute('INSERT INTO parent_links(parent_id,student_id,linked_at) VALUES(%s,%s,%s)',(uid,inv['student_id'],now()))
        code=issue_code(c,uid,'email')
    try:send_mail(email,'SmartTrack — email verification',f'Your SmartTrack verification code is: {code}\nValid for 10 minutes. Do not share it.')
    except Exception:
        logger.exception('Registration email delivery failed')
        return view(req,'message',heading=_('Account created'),message=_('Email delivery failed. Check the email settings and use Resend code on the verification page.'),next_url=email_step('/verify', email))
    return go(email_step('/verify', email))
@app.get('/verify')
def verify_page(req:Request,email:str=''):return view(req,'verify',email=email)
@app.post('/verify')
def verify(req:Request,email:str=Form(...),code:str=Form(...),csrf_token:str=Form(...)):
    guard(req,csrf_token);email=email.strip().lower()
    with db() as c:
        u=c.execute('SELECT * FROM users WHERE email=%s',(email,)).fetchone()
        if not u or not use_code(c,u['id'],'email',code):return view(req,'verify',email=email,error=_('Wrong or expired code. Please try again.'))
        c.execute('UPDATE users SET verified=TRUE WHERE id=%s',(u['id'],))
        if u['role']=='teacher':
            approval=issue_code(c,u['id'],'teacher',1440)
            c.execute("UPDATE users SET teacher_status='pending_approval' WHERE id=%s",(u['id'],))
        else:approval=None
    if approval:
        admin=os.getenv('ADMIN_EMAIL','')
        if admin:
            try:send_mail(admin,'SmartTrack — teacher approval code',f'TEACHER REQUEST\nName: {u["full_name"]}\nEmail: {email}\nApproval code: {approval}\nValid: 24 hours. Only share with the teacher after checking their identity.')
            except Exception:logger.exception('Admin teacher code email failed')
        return go(email_step('/teacher-approval', email))
    return view(req,'message',heading=_('Email confirmed!'),message=_('You may now log in.'),next_url='/login')
@app.post('/resend')
def resend(req:Request,email:str=Form(...),purpose:str=Form('email'),csrf_token:str=Form(...)):
    guard(req,csrf_token);email=email.strip().lower()
    with db() as c:
        u=c.execute('SELECT * FROM users WHERE email=%s',(email,)).fetchone()
        if u and not u['verified'] and purpose=='email':
            recent=c.execute("SELECT created_at FROM codes WHERE user_id=%s AND purpose='email' ORDER BY id DESC LIMIT 1",(u['id'],)).fetchone()
            if recent and now()-recent['created_at']<60:return view(req,'verify',email=email,error=_('Wait 60 seconds before requesting another code.'))
            code=issue_code(c,u['id'],'email')
        else:code=None
    if code:
        try:send_mail(email,'SmartTrack — new verification code',f'Your code: {code}\nValid for 10 minutes.')
        except Exception:logger.exception('Resend failed')
    return view(req,'verify',email=email,notice=_('If eligible, a new code has been sent.'))
@app.get('/teacher-approval')
def teacher_approval_page(req:Request,email:str=''):return view(req,'teacher_approval',email=email)
@app.post('/teacher-approval')
def teacher_approval(req:Request,email:str=Form(...),code:str=Form(...),csrf_token:str=Form(...)):
    guard(req,csrf_token);email=email.strip().lower()
    with db() as c:
        u=c.execute('SELECT * FROM users WHERE email=%s AND role=%s AND verified=TRUE',(email,'teacher')).fetchone()
        if not u or u['teacher_status']!='pending_approval' or not use_code(c,u['id'],'teacher',code):
            return view(req,'teacher_approval',email=email,error=_('Invalid or expired approval code.'))
        c.execute("UPDATE users SET teacher_status='approved' WHERE id=%s",(u['id'],))
    return view(req,'message',heading=_('Teacher approved'),message=_('Your teacher account is now active. Please log in.'),next_url='/login')
@app.get('/login')
def login_page(req:Request):
    req.session.pop('pending',None)   # opening the form again abandons an unfinished code step
    return view(req,'login')

# --- Login code (second step of every new login) -------------------------------------------------------------------
# After a valid password and the usual account checks a one-time code goes to the account's verified email. The session
# is created only when the code is verified; until then the browser holds only a signed "pending" marker that grants
# nothing. Login codes use their own purpose ('login') so they can never be confused with registration ('email') or
# password reset ('reset') codes; issue_code() invalidates the previous code, use_code() makes a code single-use.
LOGIN_CODE_MINUTES=5          # short-lived
LOGIN_SEND_COOLDOWN=60        # seconds between resends
LOGIN_SENDS_PER_HOUR=5        # codes per account per hour (first send and resends together)
LOGIN_VERIFY_FAILS=5          # wrong codes per 15 minutes before verification is locked for the account
LOGIN_PENDING_SECONDS=600

def mask_email(email):
    name,_,domain=email.partition('@')
    return (name[:1]+'***' if len(name)>1 else name+'***')+'@'+domain

def send_login_code(u,resend=False):
    """Issue and email a login code. Returns 'sent', 'wait', 'limit' or 'failed'. The code is never logged."""
    with db() as c:
        last=c.execute("SELECT created_at FROM codes WHERE user_id=%s AND purpose='login' ORDER BY id DESC LIMIT 1",(u['id'],)).fetchone()
        if resend and last and now()-last['created_at']<LOGIN_SEND_COOLDOWN:return 'wait'
        sent=c.execute("SELECT COUNT(*) n FROM codes WHERE user_id=%s AND purpose='login' AND created_at>%s",(u['id'],now()-3600)).fetchone()['n']
        if sent>=LOGIN_SENDS_PER_HOUR:return 'limit'
        code=issue_code(c,u['id'],'login',LOGIN_CODE_MINUTES)
        code_id=c.execute("SELECT id FROM codes WHERE user_id=%s AND purpose='login' ORDER BY id DESC LIMIT 1",(u['id'],)).fetchone()['id']
    try:
        send_mail(u['email'],'SmartTrack — login code',f'Your SmartTrack login code is: {code}\nValid for {LOGIN_CODE_MINUTES} minutes and works once. If this was not you, change your password.',secret=True)
    except Exception as e:
        logger.error('Login code email delivery failed (%s)',str(e) if isinstance(e,EmailError) else type(e).__name__)   # never the code
        with db() as c:c.execute('DELETE FROM codes WHERE id=%s',(code_id,))      # an undelivered code must not count or stay valid
        return 'failed'
    return 'sent'

# --- Demo mode (defense / exam-commission demo only) ----------------------------------------------------------------
# Off by default. With DEMO_MODE=1 the accounts listed in DEMO_LOGIN_EMAILS (comma separated, at most four) sign in with
# their password alone. Every other account, and every account when the mode is off, still needs the emailed code. The
# password check and the blocked / unverified / unapproved-teacher checks run first, as always.
# DEMO_ACCESS_EXPIRES (ISO date-time with a UTC offset, e.g. 2026-12-14T23:59:59+05:00) ends password-only access at that
# moment; sessions opened that way are signed out on their next request. An unreadable value disables demo access.
# A listed administrator gets password-only access only when all of these hold, so the real Main Admin never can:
#   - the address is on a reserved .example domain (it can never be a real mailbox),
#   - DEMO_ACCESS_EXPIRES is set and still in the future,
#   - the database is a separate demo database, marked by demo_data.py (table demo_environment; production has none).
DEMO_MAX_ACCOUNTS=4
DEMO_ROLES=('student','teacher','parent')
DEMO_ADMIN_DOMAIN='.example'

def demo_expires():
    """Timestamp at which demo access ends; None when DEMO_ACCESS_EXPIRES is not set; 0 (already over) when unreadable."""
    raw=os.getenv('DEMO_ACCESS_EXPIRES','').strip()
    if not raw:return None
    try:
        moment=datetime.fromisoformat(raw)
        if moment.tzinfo is None:raise ValueError('no UTC offset')
        return moment.timestamp()
    except ValueError:
        logger.error('DEMO_ACCESS_EXPIRES is not an ISO date-time with a UTC offset; demo sign-in is disabled.');return 0

def demo_accounts():
    if os.getenv('DEMO_MODE','')!='1':return frozenset()
    ends=demo_expires()
    if ends is not None and time.time()>=ends:return frozenset()
    emails=frozenset(e.strip().lower() for e in os.getenv('DEMO_LOGIN_EMAILS','').split(',') if e.strip())
    if len(emails)>DEMO_MAX_ACCOUNTS:
        logger.error('DEMO_LOGIN_EMAILS lists more than %d accounts; demo sign-in is disabled.',DEMO_MAX_ACCOUNTS);return frozenset()
    return emails

if os.getenv('DEMO_MODE','')=='1':logger.warning('DEMO_MODE is on: up to %d allowlisted accounts sign in with a password only. Never enable it on the main site.',DEMO_MAX_ACCOUNTS)

def is_demo_database():
    """True only for a database prepared by demo_data.py (it creates the demo_environment marker table)."""
    with db() as c:
        if not c.execute("SELECT to_regclass('public.demo_environment') AS t").fetchone()['t']:return False
        return bool(c.execute('SELECT 1 FROM demo_environment LIMIT 1').fetchone())

def demo_login_allowed(u):
    email=u['email'].lower()
    if email not in demo_accounts():return False
    if u['role'] in DEMO_ROLES:return True
    return (u['role']=='admin' and email.endswith(DEMO_ADMIN_DOMAIN) and demo_expires() is not None and is_demo_database())

ASSISTANT_DEMO_MAX=10

def assistant_ai_allowed(u):
    """May this user's assistant questions go to Gemini (free tier)? Only on a demo deployment (DEMO_MODE=1) and only for
    the allowlisted demo accounts with fictional data: DEMO_LOGIN_EMAILS (any demo login) or ASSISTANT_DEMO_EMAILS
    (extra demo accounts of any role, e.g. a demo admin; this list does not change how anyone signs in).
    Everyone else gets the local assistant (knowledge base and their own data), which never calls an external service."""
    if os.getenv('DEMO_MODE','')!='1':return False
    extra=frozenset(e.strip().lower() for e in os.getenv('ASSISTANT_DEMO_EMAILS','').split(',') if e.strip())
    if len(extra)>ASSISTANT_DEMO_MAX:extra=frozenset()
    email=u['email'].lower()
    return email in demo_accounts() or email in extra

def assistant_key(u):
    return student_coach.api_key() if assistant_ai_allowed(u) else ''

def pending_login(req):
    p=req.session.get('pending')
    if not isinstance(p,dict) or now()-int(p.get('at',0))>LOGIN_PENDING_SECONDS:
        req.session.pop('pending',None);return None
    return p

def login_code_view(req,u,**extra):
    return view(req,'login_code',masked=mask_email(u['email']),**extra)

@app.post('/login')
def login(req:Request,email:str=Form(...),password:str=Form(...),csrf_token:str=Form(...)):
    guard(req,csrf_token);email=email.strip().lower()
    req.session.pop('pending',None)
    with db() as c:
        a=c.execute('SELECT * FROM login_attempts WHERE email=%s',(email,)).fetchone()
        if a and a['count']>=5 and now()-a['last_at']<900:return view(req,'login',error=_('Too many attempts. Try again in 15 minutes.'))
        u=c.execute('SELECT * FROM users WHERE email=%s',(email,)).fetchone()
        valid=bool(u and pwd_valid(password,u['password_hash']))
        if not valid:
            c.execute('INSERT INTO login_attempts(email,count,last_at) VALUES(%s,1,%s) ON CONFLICT(email) DO UPDATE SET count=CASE WHEN login_attempts.last_at<%s THEN 1 ELSE login_attempts.count+1 END,last_at=%s',(email,now(),now()-900,now()))
            return view(req,'login',error=_('Invalid email or password.'))
        c.execute('DELETE FROM login_attempts WHERE email=%s',(email,))
    if u['blocked']:return view(req,'login',error=_('This account is blocked.'))
    if not u['verified']:return go(email_step('/verify', email))
    if u['role']=='teacher' and u['teacher_status']!='approved':return go(email_step('/teacher-approval', email))
    if demo_login_allowed(u):
        language=req.session.get('lang','en');req.session.clear();req.session['uid']=u['id'];req.session['sv']=u['session_version'];req.session['lang']=language
        req.session['demo']=True      # password-only session: ends when demo access ends (see current())
        return go('/dashboard')
    result=send_login_code(u)
    if result=='failed':return view(req,'login',error=_('We could not send the login code. You are not signed in. Please try again in a moment.'))
    if result=='limit':return view(req,'login',error=_('Too many login codes were requested. Try again in an hour.'))
    req.session['pending']={'uid':u['id'],'sv':u['session_version'],'at':now()}
    return go('/login/code')

@app.get('/login/code')
def login_code_page(req:Request):
    p=pending_login(req)
    if not p:return go('/login')
    with db() as c:u=c.execute('SELECT email FROM users WHERE id=%s',(p['uid'],)).fetchone()
    if not u:return go('/login')
    return login_code_view(req,u)

@app.post('/login/code')
def login_code(req:Request,code:str=Form(...),csrf_token:str=Form(...)):
    guard(req,csrf_token);p=pending_login(req)
    if not p:return go('/login')
    key=f"logincode:{p['uid']}"
    with db() as c:
        u=c.execute('SELECT * FROM users WHERE id=%s',(p['uid'],)).fetchone()
        if not u or u['blocked'] or not u['verified'] or u['session_version']!=p['sv'] or (u['role']=='teacher' and u['teacher_status']!='approved'):
            req.session.pop('pending',None);return view(req,'login',error=_('Please log in again.'))
        a=c.execute('SELECT * FROM login_attempts WHERE email=%s',(key,)).fetchone()
        if a and a['count']>=LOGIN_VERIFY_FAILS and now()-a['last_at']<900:
            return login_code_view(req,u,error=_('Too many wrong codes. Try again in 15 minutes.'))
        if not use_code(c,u['id'],'login',code):
            c.execute('INSERT INTO login_attempts(email,count,last_at) VALUES(%s,1,%s) ON CONFLICT(email) DO UPDATE SET count=CASE WHEN login_attempts.last_at<%s THEN 1 ELSE login_attempts.count+1 END,last_at=%s',(key,now(),now()-900,now()))
            return login_code_view(req,u,error=_('Wrong or expired code. Check the latest email or request a new code.'))
        c.execute('DELETE FROM login_attempts WHERE email=%s',(key,))
    language=req.session.get('lang','en');req.session.clear();req.session['uid']=u['id'];req.session['sv']=u['session_version'];req.session['lang']=language
    return go('/dashboard')

@app.post('/login/code/resend')
def login_code_resend(req:Request,csrf_token:str=Form(...)):
    guard(req,csrf_token);p=pending_login(req)
    if not p:return go('/login')
    with db() as c:u=c.execute('SELECT * FROM users WHERE id=%s',(p['uid'],)).fetchone()
    if not u or u['blocked'] or not u['verified'] or u['session_version']!=p['sv']:
        req.session.pop('pending',None);return go('/login')
    result=send_login_code(u,resend=True)
    if result=='sent':return login_code_view(req,u,notice=_('A new code was sent. Earlier codes no longer work.'))
    if result=='wait':return login_code_view(req,u,error=_('Wait {n} seconds before requesting another code.',n=LOGIN_SEND_COOLDOWN))
    if result=='limit':return login_code_view(req,u,error=_('Too many codes were requested. Try again in an hour.'))
    return login_code_view(req,u,error=_('We could not send the code. Please try again in a moment.'))
@app.post('/logout')
def logout(req:Request,csrf_token:str=Form(...)):
    guard(req,csrf_token);clear_session(req);return go('/')
@app.get('/dashboard')
def dashboard(req:Request,semester:int=0,child:int=0):
    """The Overview page: academic performance only (no schedule, no AI card)."""
    u=require(req)
    if u['role']=='admin':return go('/academic/admin')
    from academic import overview_data
    with db() as c:
        p=c.execute('SELECT * FROM profiles WHERE user_id=%s',(u['id'],)).fetchone()
        overview=overview_data(c,u,semester,child)
    return view(req,'dashboard',page_title=_('Overview'),profile=p,**overview)


def assistant_context(c, u, semester=0, child=0):
    """The user's own authorised data for the assistant, the placeholder names (kept local) and the page selectors.
    ctx identifies the conversation context: a change of child or semester starts a new temporary chat."""
    import academic
    page = {'perf_semesters': [], 'perf_semester': None, 'children': [], 'child': None}
    if u['role'] == 'student':
        o = academic.student_overview(c, u['id'], semester)
        data, names = assistant.student_data(o)
        page.update(perf_semesters=o['perf_semesters'], perf_semester=o['perf_semester'])
        ctx = ('student', o['perf_semester']['id'] if o['perf_semester'] else 0)
    elif u['role'] == 'parent':
        kids = c.execute('''SELECT u.id,u.full_name FROM parent_links l JOIN users u ON u.id=l.student_id
            WHERE l.parent_id=%s AND u.role='student' ORDER BY u.full_name''', (u['id'],)).fetchall()
        sel = next((k for k in kids if k['id'] == child), kids[0] if kids else None)     # linked children only
        page.update(children=kids, child=sel)
        if sel:
            o = academic.student_overview(c, sel['id'], semester)
            data, names = assistant.student_data(o)
            page.update(perf_semesters=o['perf_semesters'], perf_semester=o['perf_semester'])
            ctx = ('parent', sel['id'], o['perf_semester']['id'] if o['perf_semester'] else 0)
        else:
            data, names, ctx = None, {}, ('parent', 0, 0)
    elif u['role'] == 'teacher':
        data, names = assistant.teacher_data(academic.teacher_overview(c, u['id']))
        ctx = ('teacher',)
    else:
        data, names = assistant.admin_data(c)
        ctx = ('admin',)
    return ctx, data, names, page


def assistant_links(keys, u, ui_lang, child_id):
    out = []
    for k in dict.fromkeys(keys):
        link = assistant.route_link(k, u['role'], ui_lang, child_id)
        if link:
            out.append({'label': link[0], 'href': link[1]})
    return out[:3]


def assistant_turns(turns):
    return [dict(t, html=assistant.render(t['text'])) for t in turns]


def chat_id(req):
    cid = req.session.get('assistant_chat')
    if not cid:
        cid = req.session['assistant_chat'] = assistant.new_chat_id()
    return cid


@app.get('/assistant')
def assistant_page(req: Request, semester: int = 0, child: int = 0):
    """The AI Assistant for every role. Conversations are temporary (memory only) and private to the user and context."""
    u = require(req)
    with db() as c:
        ctx, data, names, page = assistant_context(c, u, semester, child)
    turns = assistant.get_chat(req.session.get('assistant_chat'), u['id'], ctx)
    response = view(req, 'assistant', page_title=_('AI Assistant'), turns=assistant_turns(turns),
                    suggestions=[_(q) for q in assistant.SUGGESTIONS[u['role']]], max_input=assistant.MAX_INPUT,
                    ai_enabled=bool(assistant_key(u)), **page)
    response.headers['Cache-Control'] = 'no-store'
    return response


@app.post('/assistant/message')
def assistant_message(req: Request, csrf_token: str = Form(...), message: str = Form(''), semester: int = 0, child: int = 0):
    """Answer one message. Read-only: it only reads the user's own authorised data. Gemini is used for allowlisted demo
    accounts only; otherwise, and whenever Gemini fails or a limit is reached, the local assistant answers."""
    u = require(req)
    guard(req, csrf_token)
    text = message.replace('\r\n', '\n').strip()
    wants_json = 'application/json' in req.headers.get('accept', '')
    back = '/assistant' + ('?' + '&'.join(p for p in (('semester=%d' % semester) if semester else '', ('child=%d' % child) if child else '') if p) if (semester or child) else '')
    if not text or len(text) > assistant.MAX_INPUT:
        if wants_json:
            return JSONResponse({'error': _('Enter a message of up to {n} characters.', n=assistant.MAX_INPUT)}, status_code=400)
        return go(back)
    ui_lang = req.session.get('lang') if req.session.get('lang') in i18n.LANGUAGES else 'en'
    lang = assistant.detect_language(text)
    with db() as c:
        ctx, data, names, page = assistant_context(c, u, semester, child)
    cid = chat_id(req)
    history = assistant.get_chat(cid, u['id'], ctx)
    child_id = page['child']['id'] if page['child'] else None
    key = assistant_key(u)
    answer, links, source = None, [], 'local'
    if assistant.is_homework(text) or assistant.is_change_request(text):
        answer, links = assistant.local_answer(text, u['role'], lang, ui_lang, data, names)   # refusal; never sent to a provider
    elif key and data is not None and assistant.allow_ai_call(u['id']):
        try:
            answer, links = assistant.ask_gemini(key, u['role'], ui_lang, data, names, history, text)
            source = 'ai'
        except student_coach.CoachUnavailable:
            logger.warning('Assistant provider unavailable; answered locally')      # no content is logged
    if answer is None:
        answer, links = assistant.local_answer(text, u['role'], lang, ui_lang, data, names)
    link_items = assistant_links(links, u, ui_lang, child_id)
    assistant.add_turns(cid, u['id'], ctx, {'role': 'user', 'text': text},
                        {'role': 'assistant', 'text': answer, 'links': link_items, 'source': source})
    if wants_json:
        return JSONResponse({'html': str(assistant.render(answer)), 'links': link_items, 'source': source},
                            headers={'Cache-Control': 'no-store'})
    return go(back + '#chat-end')


@app.post('/assistant/new')
def assistant_new(req: Request, csrf_token: str = Form(...), semester: int = 0, child: int = 0):
    """New Chat: forget the temporary conversation and start another one."""
    require(req)
    guard(req, csrf_token)
    assistant.drop_chat(req.session.get('assistant_chat'))
    req.session['assistant_chat'] = assistant.new_chat_id()
    params = '&'.join(p for p in (('semester=%d' % semester) if semester else '', ('child=%d' % child) if child else '') if p)
    return go('/assistant' + ('?' + params if params else ''))

@app.get('/admin/users')
def admin_users(req:Request,q:str='',role:str='',status:str=''):
    """US1–9 user administration (moved from the admin dashboard into its own page)."""
    require(req,'admin')
    with db() as c:
        users=c.execute('SELECT id,full_name,email,role,teacher_status,verified,blocked,created_at FROM users ORDER BY id DESC LIMIT 1000').fetchall()
        stats={row['role']:row['count'] for row in c.execute('SELECT role,COUNT(*) AS count FROM users GROUP BY role').fetchall()}
    ql=q.strip().lower()
    def keep(x):
        if ql and ql not in x['full_name'].lower() and ql not in x['email'].lower():return False
        if role and x['role']!=role:return False
        if status=='blocked' and not x['blocked']:return False
        if status=='unverified' and x['verified']:return False
        if status=='pending' and not (x['role']=='teacher' and x['teacher_status']!='approved'):return False
        if status=='active' and (x['blocked'] or not x['verified']):return False
        return True
    return view(req,'admin_users',page_title=_('Users'),users=[x for x in users if keep(x)],total=len(users),stats=stats,
                f={'q':q,'role':role,'status':status})

@app.get('/admin/activity')
def admin_activity(req:Request,q:str='',area:str='',page:int=1):
    require(req,'admin')
    page=max(page,1);per=50
    with db() as c:
        rows=c.execute('''SELECT a.*,u.full_name actor,u.email actor_email,t.full_name target_name FROM audit a
            LEFT JOIN users u ON u.id=a.actor_id
            LEFT JOIN users t ON t.id=a.target_id AND a.action IN ('block','unblock','revoke_teacher','reject_teacher','issue_teacher','approve_teacher','change_role','user.deleted')
            WHERE (%s='' OR a.action LIKE %s) AND (%s='' OR a.action ILIKE %s OR a.details ILIKE %s OR u.full_name ILIKE %s OR u.email ILIKE %s)
            ORDER BY a.id DESC LIMIT %s OFFSET %s''',
            (area,area+'%',q,'%'+q+'%','%'+q+'%','%'+q+'%','%'+q+'%',per+1,(page-1)*per)).fetchall()
    return view(req,'admin_activity',page_title=_('Activity log'),rows=rows[:per],has_more=len(rows)>per,pageno=page,f={'q':q,'area':area})
@app.post('/invite')
def invite(req:Request,csrf_token:str=Form(...)):
    guard(req,csrf_token);u=require(req,'student');code='ST-'+secrets.token_urlsafe(12)
    with db() as c:c.execute('INSERT INTO invites(student_id,code_hash,expires_at) VALUES(%s,%s,%s)',(u['id'],digest(code),now()+7*86400))
    return view(req,'invite',invite_code=code)
@app.post('/invite/revoke')
def revoke_invite(req:Request,id:int=Form(...),csrf_token:str=Form(...)):
    guard(req,csrf_token);u=require(req,'student')
    with db() as c:c.execute('UPDATE invites SET revoked=TRUE WHERE id=%s AND student_id=%s',(id,u['id']))
    return go('/profile#parents')
@app.post('/invite/accept')
def accept_invitation(req: Request, invite_code: str = Form(''), csrf_token: str = Form(...)):
    guard(req, csrf_token)
    parent = require(req, 'parent')
    with db() as c:
        invitation = available_invitation(c, invite_code)
        if not invitation:
            req.session['academic_error'] = _('Invalid or expired student invitation.')
        else:
            linked = c.execute("""INSERT INTO parent_links(parent_id, student_id, linked_at)
                VALUES (%s, %s, %s) ON CONFLICT DO NOTHING RETURNING student_id""",
                               (parent['id'], invitation['student_id'], now())).fetchone()
            if linked:
                c.execute('UPDATE invites SET used_by=%s WHERE id=%s', (parent['id'], invitation['id']))
                req.session['academic_notice'] = _('Student linked successfully.')
            else:
                req.session['academic_notice'] = _('This student is already linked.')
    return go('/profile#children')


@app.post('/unlink')
def unlink(req:Request,other:int=Form(...),csrf_token:str=Form(...)):
    guard(req,csrf_token);u=require(req)
    with db() as c:
        if u['role']=='student':c.execute('DELETE FROM parent_links WHERE student_id=%s AND parent_id=%s',(u['id'],other))
        elif u['role']=='parent':c.execute('DELETE FROM parent_links WHERE parent_id=%s AND student_id=%s',(u['id'],other))
        else:raise HTTPException(403)
    req.session['academic_notice']=_('Disconnected.')
    return go('/profile#parents' if u['role']=='student' else '/profile#children')
@app.get('/profile')
def profile_page(req:Request):
    u=require(req)
    from academic import current_group_row, current_semester_row
    group=None;semester=None;links=[];invites=[]
    with db() as c:
        p=c.execute('SELECT * FROM profiles WHERE user_id=%s',(u['id'],)).fetchone()
        if u['role']=='student':
            group=current_group_row(c,u['id']);semester=current_semester_row(c)
            links=c.execute('SELECT u.id,u.full_name,u.email,l.linked_at FROM parent_links l JOIN users u ON u.id=l.parent_id WHERE l.student_id=%s ORDER BY u.full_name',(u['id'],)).fetchall()
            invites=c.execute('SELECT id,expires_at,used_by,revoked FROM invites WHERE student_id=%s ORDER BY id DESC LIMIT 10',(u['id'],)).fetchall()
        elif u['role']=='parent':
            links=c.execute('''SELECT u.id,u.full_name,u.email,p.university,l.linked_at,
                (SELECT g.group_code FROM group_memberships m JOIN academic_groups g ON g.id=m.group_id
                   WHERE m.student_id=u.id AND m.until_at IS NULL) group_code
                FROM parent_links l JOIN users u ON u.id=l.student_id LEFT JOIN profiles p ON p.user_id=u.id
                WHERE l.parent_id=%s AND u.role='student' ORDER BY u.full_name''',(u['id'],)).fetchall()
    return view(req,'profile',profile=p,group=group,semester=semester,links=links,invites=invites)
@app.post('/profile')
def profile_save(req:Request,full_name:str=Form(...),university:str=Form(''),faculty:str=Form(''),major:str=Form(''),study_year:str=Form(''),department:str=Form(''),subjects:str=Form(''),position:str=Form(''),relationship:str=Form(''),csrf_token:str=Form(...)):
    guard(req,csrf_token);u=require(req)
    if not 2<=len(full_name.strip())<=120:
        req.session['academic_error']=_('Full name must be 2 to 120 characters.');return go('/profile')
    vals=[v.strip()[:200] for v in (university,faculty,major,study_year,department,subjects,position,relationship)]
    with db() as c:
        c.execute('UPDATE users SET full_name=%s WHERE id=%s',(full_name.strip(),u['id']))
        c.execute('''INSERT INTO profiles(user_id,university,faculty,major,study_year,department,subjects,position,relationship)
        VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT(user_id) DO UPDATE SET university=excluded.university,faculty=excluded.faculty,major=excluded.major,study_year=excluded.study_year,department=excluded.department,subjects=excluded.subjects,position=excluded.position,relationship=excluded.relationship''',(u['id'],*vals))
    req.session['academic_notice']=_('Profile saved.')
    return go('/profile')
@app.post('/profile/password')
def change_password(req:Request,old_password:str=Form(...),new_password:str=Form(...),csrf_token:str=Form(...)):
    guard(req,csrf_token);u=require(req)
    if len(new_password)<8 or not pwd_valid(old_password,u['password_hash']):return view(req,'message',heading=_('Password unchanged'),message=_('Current password incorrect or new password too short.'),next_url='/profile')
    with db() as c:c.execute('UPDATE users SET password_hash=%s,session_version=session_version+1 WHERE id=%s',(pwd_hash(new_password),u['id']))
    clear_session(req);req.session['academic_notice']=_('Password changed. Log in with your new password.');return go('/login')
@app.post('/profile/email')
def change_email_request(req:Request,new_email:str=Form(...),csrf_token:str=Form(...)):
    guard(req,csrf_token);u=require(req);new_email=new_email.strip().lower()
    if not re.fullmatch(r'[^\s@]+@[^\s@]+\.[^\s@]+',new_email):
        req.session['academic_error']=_('Enter a valid email address.');return go('/profile#security')
    with db() as c:
        if c.execute('SELECT id FROM users WHERE email=%s',(new_email,)).fetchone():return view(req,'message',heading=_('Email unavailable'),message=_('Address already registered.'),next_url='/profile')
        code=issue_code(c,u['id'],'change_email');req.session['new_email']=new_email
    try:send_mail(new_email,'SmartTrack — confirm new email',f'Your email change code: {code}\nValid for 10 minutes.')
    except Exception:logger.exception('Change-email delivery failed')
    return go('/change-email')
@app.get('/change-email')
def change_email_page(req:Request):require(req);return view(req,'change_email')
@app.post('/change-email')
def change_email(req:Request,code:str=Form(...),csrf_token:str=Form(...)):
    guard(req,csrf_token);u=require(req);new_email=req.session.get('new_email')
    if not new_email:return go('/profile')
    with db() as c:
        if not use_code(c,u['id'],'change_email',code):return view(req,'change_email',error=_('Invalid or expired code.'))
        if c.execute('SELECT id FROM users WHERE email=%s',(new_email,)).fetchone():return go('/profile')
        c.execute('UPDATE users SET email=%s WHERE id=%s',(new_email,u['id']))
    req.session.pop('new_email',None);req.session['academic_notice']=_('Email changed to {email}.',email=new_email);return go('/profile')
@app.get('/forgot')
def forgot_page(req:Request):return view(req,'forgot')
@app.post('/forgot')
def forgot(req:Request,email:str=Form(...),csrf_token:str=Form(...)):
    guard(req,csrf_token);email=email.lower().strip()
    with db() as c:
        u=c.execute('SELECT * FROM users WHERE email=%s AND verified=TRUE',(email,)).fetchone()
        code=issue_code(c,u['id'],'reset') if u else None
    if code:
        try:send_mail(email,'SmartTrack — password reset',f'Your password reset code is: {code}\nExpires in 10 minutes.')
        except Exception:logger.exception('Reset email delivery failed')
    return go(email_step('/reset', email))
@app.get('/reset')
def reset_page(req:Request,email:str=''):return view(req,'reset',email=email)
@app.post('/reset')
def reset(req:Request,email:str=Form(...),code:str=Form(...),password:str=Form(...),csrf_token:str=Form(...)):
    guard(req,csrf_token)
    with db() as c:
        u=c.execute('SELECT * FROM users WHERE email=%s',(email.lower().strip(),)).fetchone()
        if not u or len(password)<8 or not use_code(c,u['id'],'reset',code):return view(req,'reset',email=email,error=_('Invalid code or password (minimum 8 characters).'))
        c.execute('UPDATE users SET password_hash=%s,session_version=session_version+1 WHERE id=%s',(pwd_hash(password),u['id']))
    clear_session(req);req.session['academic_notice']=_('Password changed. Log in with your new password.');return go('/login')
@app.post('/admin/action')
def admin_action(req:Request,target_id:int=Form(...),action:str=Form(...),role:str=Form(''),next:str=Form(''),csrf_token:str=Form(...)):
    guard(req,csrf_token);admin=require(req,'admin')
    with db() as c:
        target=c.execute('SELECT * FROM users WHERE id=%s FOR UPDATE',(target_id,)).fetchone()
        if not target or target['role']=='admin':raise HTTPException(403,_('Admin cannot be modified'))
        if action=='block':c.execute('UPDATE users SET blocked=TRUE,session_version=session_version+1 WHERE id=%s',(target_id,))
        elif action=='unblock':c.execute('UPDATE users SET blocked=FALSE WHERE id=%s',(target_id,))
        elif action=='revoke_teacher' and target['role']=='teacher':c.execute("UPDATE users SET teacher_status='pending_approval',session_version=session_version+1 WHERE id=%s",(target_id,))
        elif action=='approve_teacher' and target['role']=='teacher' and target['verified'] and target['teacher_status']!='approved':
            # Direct approval after the administrator has checked the teacher's identity.
            c.execute("UPDATE codes SET consumed=TRUE WHERE user_id=%s AND purpose='teacher' AND NOT consumed",(target_id,))
            c.execute("UPDATE users SET teacher_status='approved' WHERE id=%s",(target_id,))
        elif action=='reject_teacher' and target['role']=='teacher':c.execute("UPDATE users SET teacher_status='rejected',session_version=session_version+1 WHERE id=%s",(target_id,))
        elif action=='issue_teacher' and target['role']=='teacher' and target['verified']:
            code=issue_code(c,target_id,'teacher',1440)
            c.execute("UPDATE users SET teacher_status='pending_approval' WHERE id=%s",(target_id,))
            email=os.getenv('ADMIN_EMAIL','')
            if email:
                try:send_mail(email,'SmartTrack — teacher approval code',f'Teacher: {target["full_name"]}\nEmail: {target["email"]}\nCode: {code}\nValid for 24 hours. Share only after checking identity.')
                except Exception:logger.exception('Teacher approval email failed')
        elif action=='change_role' and role in ('student','parent'):
            c.execute('UPDATE users SET role=%s,teacher_status=%s,session_version=session_version+1 WHERE id=%s',(role,'none',target_id))
            c.execute('DELETE FROM parent_links WHERE parent_id=%s OR student_id=%s',(target_id,target_id))
        else:raise HTTPException(400,_('This action is not available for this account.'))
        audit(c,admin['id'],action,target_id,target['email'])
    if action=='approve_teacher':req.session['academic_notice']=_('{name} is now an approved teacher.',name=target['full_name'])
    return go(next if (next.startswith('/academic') or next.startswith('/admin/')) and not next.startswith('//') else '/admin/users')

@app.get('/admin/users/{user_id}/delete')
def delete_user_page(req:Request,user_id:int):
    """Confirmation for permanent deletion, built from the current database state."""
    admin=require(req,'admin')
    from user_deletion import deletion_plan
    with db() as c:
        target=c.execute('SELECT id,full_name,email,role,teacher_status,verified,blocked,created_at FROM users WHERE id=%s',(user_id,)).fetchone()
        if not target:raise HTTPException(404,_('User not found'))
        plan=deletion_plan(c,target,admin['id'])
    return view(req,'admin_user_delete',page_title=_('Delete user'),target=target,plan=plan)
@app.post('/admin/users/delete')
def delete_user_action(req:Request,target_id:int=Form(...),fingerprint:str=Form(''),confirm:str=Form(''),csrf_token:str=Form(...)):
    """Permanent deletion. Authorisation, blockers and affected records are re-checked inside the transaction."""
    guard(req,csrf_token);admin=require(req,'admin')
    from user_deletion import deletion_plan, delete_user
    back='/admin/users/%d/delete'%target_id
    with db() as c:
        target=c.execute('SELECT * FROM users WHERE id=%s FOR UPDATE',(target_id,)).fetchone()
        if not target:raise HTTPException(404,_('User not found. It may already have been deleted.'))
        plan=deletion_plan(c,target,admin['id'])
        if plan['blockers']:
            req.session['academic_error']=_('Not deleted:')+' '+' '.join(plan['blocker_text'])
            return go(back)
        if confirm!='delete':
            req.session['academic_error']=_('Deletion was not confirmed. Nothing was deleted.')
            return go(back)
        if fingerprint!=plan['fingerprint']:
            req.session['academic_error']=_('The records of this user changed after the confirmation was shown. Nothing was deleted — review the summary and confirm again.')
            return go(back)
        delete_user(c,target_id)
        summary=', '.join('%s: %d'%(k,v) for k,v in sorted(plan['owned'].items()) if v)
        audit(c,admin['id'],'user.deleted',target_id,'%s <%s> (%s) permanently deleted. Removed: %s'%(target['full_name'],target['email'],target['role'],summary or 'account only'))
    req.session['academic_notice']=_('{name} ({email}) was permanently deleted.',name=target['full_name'],email=target['email'])
    return go('/admin/users')

def create_admin(email):
    email=email.strip().lower();password=getpass.getpass('Admin password (8+ chars): ')
    if len(password)<8:raise ValueError('At least 8 characters')
    with db() as c:
        if c.execute("SELECT id FROM users WHERE role='admin'").fetchone():raise ValueError('Main Admin already exists')
        u=c.execute("INSERT INTO users(email,password_hash,full_name,role,verified,created_at) VALUES(%s,%s,%s,'admin',TRUE,%s) RETURNING id",(email,pwd_hash(password),'Main Admin',now())).fetchone()
        c.execute('INSERT INTO profiles(user_id) VALUES(%s)',(u['id'],))
    print('Admin created successfully.')
from academic import install as install_academic
install_academic(app,db,view,require,guard,now,audit,go)
from insights import install_insights, dashboard_charts
install_insights(app,db,view,require,guard,now,audit,go)
from schedule import install_schedule
install_schedule(app,db,view,require,guard,now,audit,go)
from absence import install_absence
install_absence(app,db,view,require,guard,now,audit,go)
tpl.env.globals['dashboard_charts']=dashboard_charts
from charts import bar_chart as _bar_chart
tpl.env.globals['bar_chart']=_bar_chart

def check_schema():
    """Warn loudly if `python3 app.py init-db` has not been run after upgrading."""
    if not DATABASE_URL:return
    try:
        with db() as c:
            ok=c.execute("SELECT 1 FROM information_schema.columns WHERE table_name='assessments' AND column_name='status'").fetchone() and \
               c.execute("SELECT 1 FROM information_schema.tables WHERE table_name='attendance_records'").fetchone() and \
               c.execute("SELECT 1 FROM information_schema.columns WHERE table_name='assessments' AND column_name='weight'").fetchone() and \
               c.execute("SELECT 1 FROM information_schema.tables WHERE table_name='student_coach_requests'").fetchone() and \
               c.execute("SELECT 1 FROM information_schema.tables WHERE table_name='course_enrollments'").fetchone() and \
               c.execute("SELECT 1 FROM information_schema.columns WHERE table_name='subjects' AND column_name='contact_hours'").fetchone() and \
               c.execute("SELECT 1 FROM information_schema.tables WHERE table_name='class_sessions'").fetchone() and \
               c.execute("SELECT 1 FROM information_schema.columns WHERE table_name='course_offerings' AND column_name='credits_frozen'").fetchone() and \
               c.execute("SELECT 1 FROM information_schema.columns WHERE table_name='student_coach_requests' AND column_name='question'").fetchone() and \
               c.execute("SELECT 1 FROM information_schema.columns WHERE table_name='course_outcomes' AND column_name='retake_reason'").fetchone()
        if not ok:
            logger.error('SmartTrack database schema is out of date. Back up the database, then run: /usr/bin/python3 app.py init-db')
            print('\n*** SmartTrack: database schema is out of date. Back up, then run: /usr/bin/python3 app.py init-db ***\n',flush=True)
    except Exception:
        logger.exception('Could not check the database schema')
app.router.on_startup.append(check_schema)

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('command',choices=['init-db','create-admin','reconcile-retakes'])
    p.add_argument('--apply',action='store_true',help='reconcile-retakes: write the changes (default: dry run, nothing is written)')
    a=p.parse_args()
    setup()
    if a.command=='create-admin':create_admin(input('Admin email: '))
    elif a.command=='reconcile-retakes':
        import absence
        with db() as c:
            found=absence.reconcile_history(c,int(time.time()),apply=a.apply)
            if not a.apply:c.connection.rollback()
        print(('Applied: ' if a.apply else 'Dry run, nothing written (add --apply to write): ')+
              '%(outcomes)d closed outcome(s) with a final grade below 50%% to record as retakes, %(retakes)d retake record(s) '
              'to create, %(linked)d of them already enrolled in a later offering of the subject.'%found)
    else:print('PostgreSQL tables are ready.')
