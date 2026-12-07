"""Email transports: HTTPS APIs (Brevo, Resend) for hosts that block SMTP ports, SMTP for local use, console for tests.
No real network traffic: urllib and smtplib are mocked. The database test needs SMARTTRACK_TEST_DATABASE_URL."""
import io
import json
import logging
import re
import urllib.error
import urllib.request

import pytest
from fastapi.testclient import TestClient

import app
from helpers import check_safe_test_database, drop_all_tables, truncate_all, make_user, csrf_of, start_login, TEST_DB

KEYS = ('EMAIL_PROVIDER', 'BREVO_API_KEY', 'RESEND_API_KEY', 'EMAIL_FROM', 'EMAIL_FROM_NAME', 'SMTP_HOST', 'SMTP_USER',
        'SMTP_PASSWORD', 'SMTP_FROM', 'DEVELOPMENT_EMAIL')


class FakeResponse:
    def __init__(self, status=201):
        self.status = status

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


@pytest.fixture
def env(monkeypatch):
    for k in KEYS:
        monkeypatch.delenv(k, raising=False)
    return monkeypatch


@pytest.fixture
def http(monkeypatch):
    """Capture HTTPS requests instead of sending them. Set http.error to an exception to simulate a failure."""
    class Capture:
        requests = []
        error = None
    cap = Capture()
    cap.requests = []

    def fake_urlopen(req, timeout=None):
        cap.requests.append({'url': req.full_url, 'headers': {k.lower(): v for k, v in req.header_items()},
                             'json': json.loads(req.data.decode()), 'timeout': timeout, 'method': req.get_method()})
        if cap.error:
            raise cap.error
        return FakeResponse()
    monkeypatch.setattr(urllib.request, 'urlopen', fake_urlopen)
    return cap


# ======================================================================= transport selection and payloads
@pytest.mark.nodb
def test_brevo_request(env, http):
    env.setenv('BREVO_API_KEY', 'xkeysib-test-key')
    env.setenv('EMAIL_FROM', 'sender@example.org')
    assert app.email_provider() == 'brevo'
    app.send_mail('ada@example.org', 'SmartTrack — login code', 'Your SmartTrack login code is: 123456', secret=True)
    r = http.requests[0]
    assert r['url'] == 'https://api.brevo.com/v3/smtp/email' and r['method'] == 'POST' and r['timeout'] == app.EMAIL_TIMEOUT
    assert r['headers']['api-key'] == 'xkeysib-test-key' and r['headers']['content-type'] == 'application/json'
    assert r['json'] == {'sender': {'email': 'sender@example.org', 'name': 'SmartTrack'}, 'to': [{'email': 'ada@example.org'}],
                         'subject': 'SmartTrack — login code', 'textContent': 'Your SmartTrack login code is: 123456'}


@pytest.mark.nodb
def test_resend_request(env, http):
    env.setenv('RESEND_API_KEY', 're_test_key')
    env.setenv('EMAIL_FROM', 'no-reply@example.org')
    env.setenv('EMAIL_FROM_NAME', 'SmartTrack Demo')
    assert app.email_provider() == 'resend'
    app.send_mail('ada@example.org', 'Subject', 'Body')
    r = http.requests[0]
    assert r['url'] == 'https://api.resend.com/emails' and r['headers']['authorization'] == 'Bearer re_test_key'
    assert r['json'] == {'from': 'SmartTrack Demo <no-reply@example.org>', 'to': ['ada@example.org'], 'subject': 'Subject', 'text': 'Body'}


@pytest.mark.nodb
def test_selection_order_and_explicit_choice(env):
    assert app.email_provider() == ''
    env.setenv('DEVELOPMENT_EMAIL', '1')
    assert app.email_provider() == 'console'
    for k, v in (('SMTP_HOST', 'smtp.example.org'), ('SMTP_USER', 'u'), ('SMTP_PASSWORD', 'p')):
        env.setenv(k, v)
    assert app.email_provider() == 'smtp'
    env.setenv('RESEND_API_KEY', 'r')
    assert app.email_provider() == 'resend'
    env.setenv('BREVO_API_KEY', 'b')
    assert app.email_provider() == 'brevo'
    env.setenv('EMAIL_PROVIDER', 'SMTP')
    assert app.email_provider() == 'smtp'                         # explicit choice wins (local use with keys present)
    env.setenv('EMAIL_PROVIDER', 'carrier-pigeon')
    with pytest.raises(app.EmailError, match='Unknown EMAIL_PROVIDER'):
        app.email_provider()


@pytest.mark.nodb
def test_missing_settings_are_clear_errors(env, http):
    with pytest.raises(app.EmailError, match='Email not configured'):
        app.send_mail('a@example.org', 's', 'b')
    env.setenv('BREVO_API_KEY', 'k')
    with pytest.raises(app.EmailError, match='EMAIL_FROM'):
        app.send_mail('a@example.org', 's', 'b')
    env.setenv('EMAIL_PROVIDER', 'resend')
    with pytest.raises(app.EmailError, match='RESEND_API_KEY'):
        app.send_mail('a@example.org', 's', 'b')
    assert http.requests == []


@pytest.mark.nodb
@pytest.mark.parametrize('error,text', [
    (urllib.error.HTTPError('https://api.brevo.com/v3/smtp/email', 401, 'Unauthorized', {}, io.BytesIO(b'{"echo":"123456"}')), 'HTTP 401'),
    (urllib.error.URLError(TimeoutError('timed out')), 'unreachable (TimeoutError)')])
def test_api_failures_raise_without_the_message_body(env, http, error, text):
    env.setenv('BREVO_API_KEY', 'k')
    env.setenv('EMAIL_FROM', 'sender@example.org')
    http.error = error
    with pytest.raises(app.EmailError) as exc:
        app.send_mail('a@example.org', 'SmartTrack — login code', 'Your SmartTrack login code is: 123456', secret=True)
    assert text in str(exc.value) and '123456' not in str(exc.value) and exc.value.__cause__ is None


@pytest.mark.nodb
def test_smtp_is_kept_for_local_use(env, monkeypatch):
    sent = []

    class FakeSMTP:
        def __init__(self, host, port, timeout):
            sent.append(('connect', host, port, timeout))

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def starttls(self, context):
            sent.append('starttls')

        def login(self, user, pw):
            sent.append(('login', user))

        def send_message(self, msg):
            sent.append(('send', msg['To'], msg['From'], msg['Subject']))
    monkeypatch.setattr(app.smtplib, 'SMTP', FakeSMTP)
    for k, v in (('SMTP_HOST', 'smtp.example.org'), ('SMTP_USER', 'me@example.org'), ('SMTP_PASSWORD', 'app-password'),
                 ('SMTP_PORT', '2525')):
        env.setenv(k, v)
    app.send_mail('ada@example.org', 'Hello', 'Body')
    assert sent == [('connect', 'smtp.example.org', 2525, app.EMAIL_TIMEOUT), 'starttls', ('login', 'me@example.org'),
                    ('send', 'ada@example.org', 'me@example.org', 'Hello')]


@pytest.mark.nodb
def test_console_never_prints_a_secret_body(env, capsys):
    env.setenv('DEVELOPMENT_EMAIL', '1')
    app.send_mail('a@example.org', 'Login code', 'Your SmartTrack login code is: 654321', secret=True)
    app.send_mail('a@example.org', 'Notice', 'visible body')
    out = capsys.readouterr().out
    assert '654321' not in out and 'body hidden' in out and 'visible body' in out


# ======================================================================= end to end through the HTTPS transport (database)
@pytest.fixture
def database():
    check_safe_test_database()
    previous = app.DATABASE_URL
    app.DATABASE_URL = TEST_DB
    drop_all_tables()
    app.setup()
    truncate_all()
    yield
    app.DATABASE_URL = previous


def last_code(http):
    return re.search(r'(\d{6})', http.requests[-1]['json']['textContent']).group(1)


def test_login_registration_and_reset_work_over_https(database, env, http, caplog):
    env.setenv('BREVO_API_KEY', 'k')
    env.setenv('EMAIL_FROM', 'sender@example.org')
    c = TestClient(app.app)
    r = c.post('/register', data={'full_name': 'New Student', 'email': 'new@example.org', 'password': 'password123',
                                  'role': 'student', 'csrf_token': csrf_of(c.get('/register').text)}, follow_redirects=False)
    assert r.status_code == 303 and http.requests[-1]['json']['to'] == [{'email': 'new@example.org'}]
    r = c.post('/verify', data={'email': 'new@example.org', 'code': last_code(http),
                                'csrf_token': csrf_of(c.get('/verify?email=new@example.org').text)})
    assert 'Email confirmed' in r.text
    c.post('/forgot', data={'email': 'new@example.org', 'csrf_token': csrf_of(c.get('/forgot').text)}, follow_redirects=False)
    assert 'password reset' in http.requests[-1]['json']['subject']
    r = c.post('/reset', data={'email': 'new@example.org', 'code': last_code(http), 'password': 'another-pass-9',
                               'csrf_token': csrf_of(c.get('/reset?email=new@example.org').text)}, follow_redirects=False)
    assert r.headers['location'] == '/login'
    assert start_login(c, 'new@example.org', 'another-pass-9').headers['location'] == '/login/code'
    assert 'login code' in http.requests[-1]['json']['subject']
    page = c.get('/login/code')
    r = c.post('/login/code', data={'code': last_code(http), 'csrf_token': csrf_of(page.text)}, follow_redirects=False)
    assert r.headers['location'] == '/dashboard'
    # A rejected API key: the user stays signed out, sees the retry message, and the log names the HTTP status only.
    http.error = urllib.error.HTTPError(app.EMAIL_API_URLS['brevo'], 401, 'Unauthorized', {}, io.BytesIO(b''))
    other = TestClient(app.app)
    with caplog.at_level(logging.ERROR):
        r = start_login(other, 'new@example.org', 'another-pass-9')
    assert r.status_code == 200 and 'could not send the login code' in r.text
    assert other.get('/dashboard', follow_redirects=False).status_code != 200
    assert 'HTTP 401' in caplog.text and not re.search(r'\b\d{6}\b', caplog.text)
