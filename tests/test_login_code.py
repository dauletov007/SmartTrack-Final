"""Email login code (second step of every new login). PostgreSQL test database only; SMTP is MOCKED (see Outbox)."""
import logging
import re

import pytest
from fastapi.testclient import TestClient

import app
from helpers import (check_safe_test_database, drop_all_tables, truncate_all, make_user, q, q1, csrf_of, Outbox,
                     start_login, submit_code, Session, PASSWORD, TEST_DB)


@pytest.fixture(scope='module', autouse=True)
def database():
    check_safe_test_database()
    previous = app.DATABASE_URL
    app.DATABASE_URL = TEST_DB
    drop_all_tables()
    app.setup()
    yield
    app.DATABASE_URL = previous


@pytest.fixture(autouse=True)
def clean(database):
    truncate_all()
    yield


ROLES = [('admin', 'admin@test.io'), ('teacher', 'teacher@test.io'), ('student', 'student@test.io'),
         ('parent', 'parent@test.io')]


def login_codes(uid):
    return q("SELECT * FROM codes WHERE user_id=%s AND purpose='login' ORDER BY id", (uid,))


def pending(email, role='student'):
    """Password step done; returns (client, outbox-with-mail, uid)."""
    uid = make_user(email, role)
    c = TestClient(app.app)
    with Outbox() as box:
        r = start_login(c, email)
    assert r.status_code == 303 and r.headers['location'] == '/login/code'
    return c, box, uid


# ----------------------------------------------------------------------------------------------- all four roles
@pytest.mark.parametrize('role,email', ROLES)
def test_login_requires_code_for_every_role(role, email):
    uid = make_user(email, role)
    c = TestClient(app.app)
    with Outbox() as box:
        r = start_login(c, email)
        assert r.headers['location'] == '/login/code'
        assert len(box.messages) == 1 and box.messages[0]['to'] == email and box.messages[0]['secret'] is True
        # password alone is not a session
        assert c.get('/dashboard', follow_redirects=False).status_code in (303, 401, 403)
        r = submit_code(c, box.last_code())
    assert r.status_code == 303 and r.headers['location'] == '/dashboard'
    assert c.get('/dashboard').status_code == 200
    assert login_codes(uid)[0]['consumed']


def test_wrong_password_sends_no_code():
    make_user('s@test.io', 'student')
    c = TestClient(app.app)
    with Outbox() as box:
        r = start_login(c, 's@test.io', 'wrong-password')
    assert 'Invalid email or password' in r.text and box.messages == []


@pytest.mark.parametrize('kw', [dict(blocked=True), dict(verified=False), dict(role='teacher', teacher_status='pending_approval')])
def test_account_checks_run_before_any_code(kw):
    kw = dict(kw)
    role = kw.pop('role', 'student')
    make_user('x@test.io', role, **kw)
    c = TestClient(app.app)
    with Outbox() as box:
        r = start_login(c, 'x@test.io')
    assert box.messages == []
    assert r.status_code == 200 or r.headers['location'] != '/login/code'


# ----------------------------------------------------------------------------------------------- bad codes
def test_wrong_code_rejected_and_session_not_created():
    c, box, uid = pending('s@test.io')
    bad = '000000' if box.last_code() != '000000' else '111111'
    r = submit_code(c, bad)
    assert r.status_code == 200 and 'Wrong or expired code' in r.text
    assert c.get('/dashboard', follow_redirects=False).status_code != 200


def test_expired_code_rejected():
    c, box, uid = pending('s@test.io')
    q("SELECT 1")
    with app.db() as db:
        db.execute("UPDATE codes SET expires_at=%s WHERE user_id=%s AND purpose='login'", (app.now() - 1, uid))
    r = submit_code(c, box.last_code())
    assert r.status_code == 200 and 'Wrong or expired code' in r.text
    assert c.get('/dashboard', follow_redirects=False).status_code != 200


def test_code_is_short_lived():
    c, box, uid = pending('s@test.io')
    ttl = login_codes(uid)[0]['expires_at'] - login_codes(uid)[0]['created_at']
    assert ttl <= 300


def test_reused_code_rejected():
    c, box, uid = pending('s@test.io')
    code = box.last_code()
    assert submit_code(c, code).headers['location'] == '/dashboard'
    # A second login for the same account: the already-used code must not work again.
    other = TestClient(app.app)
    with Outbox() as box2:
        start_login(other, 's@test.io')
    with app.db() as db:                                  # make the used code the only candidate, as an attacker replaying it
        db.execute("UPDATE codes SET consumed=TRUE WHERE user_id=%s", (uid,))
    r = submit_code(other, code)
    assert r.status_code == 200 and 'Wrong or expired code' in r.text
    assert other.get('/dashboard', follow_redirects=False).status_code != 200


def test_same_pending_session_cannot_use_code_twice():
    c, box, uid = pending('s@test.io')
    code = box.last_code()
    assert submit_code(c, code).status_code == 303
    c.post('/logout', data={'csrf_token': csrf_of(c.get('/dashboard').text)}, follow_redirects=False)
    # no pending marker survives login, so a replay goes back to the login form
    r = c.post('/login/code', data={'code': code, 'csrf_token': csrf_of(c.get('/login').text)}, follow_redirects=False)
    assert r.status_code == 303 and r.headers['location'] == '/login'


# ----------------------------------------------------------------------------------------------- resend
def test_resend_invalidates_old_code():
    c, box, uid = pending('s@test.io')
    old = box.last_code()
    with app.db() as db:                                            # skip the 60 s cooldown
        db.execute("UPDATE codes SET created_at=created_at-120 WHERE user_id=%s", (uid,))
    with Outbox() as box2:
        page = c.get('/login/code')
        r = c.post('/login/code/resend', data={'csrf_token': csrf_of(page.text)})
        assert 'A new code was sent' in r.text and len(box2.messages) == 1
        new = box2.last_code()
    if new != old:
        r = submit_code(c, old)
        assert r.status_code == 200 and 'Wrong or expired code' in r.text
    r = submit_code(c, new)
    assert r.headers['location'] == '/dashboard'


def test_resend_cooldown():
    c, box, uid = pending('s@test.io')
    with Outbox() as box2:
        r = c.post('/login/code/resend', data={'csrf_token': csrf_of(c.get('/login/code').text)})
    assert 'Wait 60 seconds' in r.text and box2.messages == []


def test_hourly_send_limit():
    make_user('s@test.io', 'student')
    c = TestClient(app.app)
    with Outbox() as box:
        for i in range(app.LOGIN_SENDS_PER_HOUR):
            assert start_login(c, 's@test.io').headers['location'] == '/login/code'
        r = start_login(c, 's@test.io')
    assert r.status_code == 200 and 'Too many login codes' in r.text
    assert len(box.messages) == app.LOGIN_SENDS_PER_HOUR


def test_verify_attempts_locked_after_five_wrong_codes():
    c, box, uid = pending('s@test.io')
    good = box.last_code()
    bad = '000000' if good != '000000' else '111111'
    for _ in range(app.LOGIN_VERIFY_FAILS):
        submit_code(c, bad)
    r = submit_code(c, good)                                        # even the right code is refused while locked
    assert r.status_code == 200 and 'Too many wrong codes' in r.text
    assert c.get('/dashboard', follow_redirects=False).status_code != 200


# ----------------------------------------------------------------------------------------------- SMTP failure
@pytest.mark.parametrize('role,email', ROLES)
def test_smtp_failure_keeps_user_signed_out(role, email, caplog):
    uid = make_user(email, role)
    c = TestClient(app.app)
    with caplog.at_level(logging.DEBUG), Outbox(fail=True):
        r = start_login(c, email)
    assert r.status_code == 200 and 'could not send the login code' in r.text and 'not signed in' in r.text
    assert login_codes(uid) == []                                   # undelivered code is not left valid
    assert c.get('/login/code', follow_redirects=False).headers['location'] == '/login'
    assert c.get('/dashboard', follow_redirects=False).status_code != 200
    with Outbox() as box:                                           # retry works
        assert start_login(c, email).headers['location'] == '/login/code'
        assert submit_code(c, box.last_code()).headers['location'] == '/dashboard'


def test_smtp_failure_on_resend_shows_retry_message():
    c, box, uid = pending('s@test.io')
    with app.db() as db:
        db.execute("UPDATE codes SET created_at=created_at-120 WHERE user_id=%s", (uid,))
    with Outbox(fail=True):
        r = c.post('/login/code/resend', data={'csrf_token': csrf_of(c.get('/login/code').text)})
    assert 'could not send the code' in r.text
    assert c.get('/dashboard', follow_redirects=False).status_code != 200


# ----------------------------------------------------------------------------------------------- protected pages
@pytest.mark.parametrize('path', ['/dashboard', '/academic', '/admin/users', '/profile', '/performance'])
def test_direct_access_before_verification(path):
    c, box, uid = pending('a@test.io', 'admin')
    r = c.get(path, headers={'accept': 'text/html'}, follow_redirects=False)
    assert r.status_code in (303, 401, 403, 404) and r.status_code != 200
    assert r.status_code != 404 or path == '/performance'


def test_no_pending_means_no_code_page():
    c = TestClient(app.app)
    r = c.get('/login/code', follow_redirects=False)
    assert r.status_code == 303 and r.headers['location'] == '/login'


def test_opening_login_form_abandons_pending_step():
    c, box, uid = pending('s@test.io')
    c.get('/login')
    assert c.get('/login/code', follow_redirects=False).headers['location'] == '/login'


# ----------------------------------------------------------------------------------------------- refresh / navigation
def test_refresh_and_navigation_send_no_new_code():
    make_user('s@test.io', 'student')
    s = Session('s@test.io')
    before = len(q('SELECT id FROM codes'))
    with Outbox() as box:
        for path in ['/dashboard', '/dashboard', '/academic', '/profile', '/dashboard']:
            s.get(path)
    assert box.messages == [] and len(q('SELECT id FROM codes')) == before


def test_refreshing_code_page_sends_no_new_code():
    c, box, uid = pending('s@test.io')
    with Outbox() as box2:
        c.get('/login/code'); c.get('/login/code')
    assert box2.messages == [] and len(login_codes(uid)) == 1


# ----------------------------------------------------------------------------------------------- separation of purposes
def test_login_code_is_not_a_reset_or_registration_code():
    c, box, uid = pending('s@test.io')
    code = box.last_code()
    with app.db() as db:
        assert not app.use_code(db, uid, 'reset', code)
        assert not app.use_code(db, uid, 'email', code)
    assert submit_code(c, code).headers['location'] == '/dashboard'


def test_reset_and_registration_codes_cannot_log_in():
    uid = make_user('s@test.io', 'student')
    with app.db() as db:
        reset = app.issue_code(db, uid, 'reset')
        reg = app.issue_code(db, uid, 'email')
    c = TestClient(app.app)
    with Outbox() as box:
        start_login(c, 's@test.io')
    for wrong in (reset, reg):
        if wrong != box.last_code():
            assert 'Wrong or expired code' in submit_code(c, wrong).text
    # the reset and registration codes were not consumed by the failed login attempts
    assert [r['consumed'] for r in q("SELECT consumed FROM codes WHERE user_id=%s AND purpose IN ('reset','email')", (uid,))] == [False, False]


def test_login_does_not_invalidate_reset_code():
    uid = make_user('s@test.io', 'student')
    with app.db() as db:
        reset = app.issue_code(db, uid, 'reset')
    c = TestClient(app.app)
    with Outbox() as box:
        start_login(c, 's@test.io')
        submit_code(c, box.last_code())
    with app.db() as db:
        assert app.use_code(db, uid, 'reset', reset)


def test_registration_verification_and_password_reset_still_work():
    c = TestClient(app.app)
    with Outbox() as box:
        r = c.post('/register', data={'full_name': 'New Student', 'email': 'new@test.io', 'password': PASSWORD,
                                      'role': 'student', 'csrf_token': csrf_of(c.get('/register').text)}, follow_redirects=False)
        assert r.status_code == 303 and len(box.messages) == 1
        code = re.search(r'(\d{6})', box.messages[0]['body']).group(1)
    r = c.post('/verify', data={'email': 'new@test.io', 'code': code, 'csrf_token': csrf_of(c.get('/verify?email=new@test.io').text)})
    assert 'Email confirmed' in r.text
    with Outbox() as box:                                           # password reset
        c.post('/forgot', data={'email': 'new@test.io', 'csrf_token': csrf_of(c.get('/forgot').text)}, follow_redirects=False)
        reset = re.search(r'(\d{6})', box.messages[0]['body']).group(1)
    r = c.post('/reset', data={'email': 'new@test.io', 'code': reset, 'password': 'another-pass-9',
                               'csrf_token': csrf_of(c.get('/reset?email=new@test.io').text)}, follow_redirects=False)
    assert r.status_code == 303 and r.headers['location'] == '/login'
    assert 'Password changed. Log in with your new password.' in c.get('/login').text   # QA audit: visible confirmation
    with Outbox() as box:                                           # and the new password logs in through the code step
        assert start_login(c, 'new@test.io', 'another-pass-9').headers['location'] == '/login/code'
        assert submit_code(c, box.last_code()).headers['location'] == '/dashboard'


# ----------------------------------------------------------------------------------------------- never log the code
def test_code_never_logged_or_printed(capsys, caplog, monkeypatch):
    """Uses the real send_mail in development mode (no SMTP): the code must not reach stdout, stderr or logs."""
    monkeypatch.setenv('DEVELOPMENT_EMAIL', '1')
    for v in ('SMTP_HOST', 'SMTP_USER', 'SMTP_PASSWORD'):
        monkeypatch.delenv(v, raising=False)
    uid = make_user('s@test.io', 'student')
    c = TestClient(app.app)
    with caplog.at_level(logging.DEBUG):
        r = start_login(c, 's@test.io')
    assert r.headers['location'] == '/login/code'
    # Recover the code from the database only to prove it is absent from output: brute-force the 6-digit space.
    row = login_codes(uid)[0]
    code = next(f'{n:06d}' for n in range(10 ** 6) if app.digest(f'{uid}:login:{n:06d}') == row['code_hash'])
    out = capsys.readouterr()
    assert code not in out.out and code not in out.err and code not in caplog.text
    assert '[LOCAL TEST EMAIL]' in out.out and 'body hidden' in out.out


def test_smtp_failure_log_has_no_code(caplog):
    uid = make_user('s@test.io', 'student')
    c = TestClient(app.app)
    with caplog.at_level(logging.DEBUG), Outbox(fail=True):
        start_login(c, 's@test.io')
    assert not re.search(r'\b\d{6}\b', caplog.text)
