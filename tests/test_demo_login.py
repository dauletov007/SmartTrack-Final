"""Demo mode: password-only sign-in for an explicit allowlist of up to four accounts (student, teacher, parent; an admin
only on a marked demo database, see test_commission_demo.py).
Needs SMARTTRACK_TEST_DATABASE_URL (name must contain "test"). Accounts are fictional; SMTP is mocked."""
import logging

import pytest
from fastapi.testclient import TestClient

import app
from helpers import (check_safe_test_database, drop_all_tables, truncate_all, make_user, q, csrf_of, Outbox, start_login,
                     submit_code, PASSWORD, TEST_DB)

ALLOWED = 'student@demo.test,teacher@demo.test,parent@demo.test'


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
def accounts(database, monkeypatch):
    truncate_all()
    monkeypatch.delenv('DEMO_MODE', raising=False)
    monkeypatch.delenv('DEMO_LOGIN_EMAILS', raising=False)
    make_user('student@demo.test', 'student')
    make_user('teacher@demo.test', 'teacher')
    make_user('parent@demo.test', 'parent')
    make_user('other-student@demo.test', 'student')
    make_user('admin@demo.test', 'admin')
    yield


def demo_on(monkeypatch, emails=ALLOWED):
    monkeypatch.setenv('DEMO_MODE', '1')
    monkeypatch.setenv('DEMO_LOGIN_EMAILS', emails)


def signed_in(client):
    return client.get('/dashboard', follow_redirects=False).status_code == 200


@pytest.mark.parametrize('email', ['student@demo.test', 'teacher@demo.test', 'parent@demo.test'])
def test_allowlisted_accounts_sign_in_with_password_only(monkeypatch, email):
    demo_on(monkeypatch)
    c = TestClient(app.app)
    with Outbox() as box:
        r = start_login(c, email)
    assert r.status_code == 303 and r.headers['location'] == '/dashboard'
    assert box.messages == [] and q("SELECT 1 FROM codes WHERE purpose='login'") == []   # no code sent or stored
    assert signed_in(c)


def test_wrong_password_still_fails_in_demo_mode(monkeypatch):
    demo_on(monkeypatch)
    c = TestClient(app.app)
    r = start_login(c, 'student@demo.test', 'not-the-password')
    assert r.status_code == 200 and 'Invalid email or password' in r.text and not signed_in(c)


@pytest.mark.parametrize('email', ['other-student@demo.test', 'admin@demo.test'])
def test_accounts_outside_the_allowlist_still_need_a_code(monkeypatch, email):
    demo_on(monkeypatch)
    c = TestClient(app.app)
    with Outbox() as box:
        r = start_login(c, email)
        assert r.headers['location'] == '/login/code' and len(box.messages) == 1
        assert not signed_in(c)
        assert submit_code(c, box.last_code()).headers['location'] == '/dashboard'


def test_an_admin_can_never_be_allowlisted(monkeypatch):
    demo_on(monkeypatch, ALLOWED + ',admin@demo.test')            # listed, but an admin outside a marked demo database
    c = TestClient(app.app)
    with Outbox():
        assert start_login(c, 'admin@demo.test').headers['location'] == '/login/code'
    demo_on(monkeypatch, 'admin@demo.test,student@demo.test')
    c = TestClient(app.app)
    with Outbox() as box:
        assert start_login(c, 'admin@demo.test').headers['location'] == '/login/code'
        assert start_login(c, 'student@demo.test').headers['location'] == '/dashboard'      # the student entry still works


@pytest.mark.parametrize('mode', [None, '0', '', 'true', 'yes'])
@pytest.mark.parametrize('email', ['student@demo.test', 'teacher@demo.test', 'parent@demo.test'])
def test_demo_mode_off_restores_the_code_step(monkeypatch, mode, email):
    monkeypatch.setenv('DEMO_LOGIN_EMAILS', ALLOWED)
    if mode is not None:
        monkeypatch.setenv('DEMO_MODE', mode)
    c = TestClient(app.app)
    with Outbox() as box:
        r = start_login(c, email)
        assert r.headers['location'] == '/login/code' and len(box.messages) == 1 and not signed_in(c)
        assert submit_code(c, box.last_code()).headers['location'] == '/dashboard'


def test_demo_mode_without_an_allowlist_or_with_too_many_accounts_allows_nobody(monkeypatch):
    monkeypatch.setenv('DEMO_MODE', '1')
    # Five entries is one more than DEMO_MAX_ACCOUNTS (four): the whole list is refused.
    for emails in (None, '', ' , ', ALLOWED + ',other-student@demo.test,extra@demo.test'):
        if emails is None:
            monkeypatch.delenv('DEMO_LOGIN_EMAILS', raising=False)
        else:
            monkeypatch.setenv('DEMO_LOGIN_EMAILS', emails)
        c = TestClient(app.app)
        with Outbox():
            assert start_login(c, 'student@demo.test').headers['location'] == '/login/code'


def test_same_session_flips_back_when_mode_is_switched_off(monkeypatch):
    demo_on(monkeypatch)
    assert start_login(TestClient(app.app), 'parent@demo.test').headers['location'] == '/dashboard'
    monkeypatch.setenv('DEMO_MODE', '0')
    with Outbox():
        assert start_login(TestClient(app.app), 'parent@demo.test').headers['location'] == '/login/code'


def test_existing_account_checks_still_apply_to_demo_accounts(monkeypatch):
    demo_on(monkeypatch)
    app_db = app.db
    with app_db() as db:
        db.execute("UPDATE users SET blocked=TRUE WHERE email='student@demo.test'")
        db.execute("UPDATE users SET verified=FALSE WHERE email='parent@demo.test'")
        db.execute("UPDATE users SET teacher_status='pending_approval' WHERE email='teacher@demo.test'")
    for email in ('student@demo.test', 'parent@demo.test', 'teacher@demo.test'):
        c = TestClient(app.app)
        r = start_login(c, email)
        assert not signed_in(c) and r.headers.get('location') != '/dashboard'


def test_no_password_or_code_in_logs_and_no_demo_text_in_public_pages(monkeypatch, caplog, capsys):
    demo_on(monkeypatch)
    c = TestClient(app.app)
    with caplog.at_level(logging.DEBUG):
        start_login(c, 'student@demo.test')
        start_login(TestClient(app.app), 'student@demo.test', 'wrong-password-xyz')
    out = capsys.readouterr()
    for text in (caplog.text, out.out, out.err):
        assert PASSWORD not in text and 'wrong-password-xyz' not in text
    page = TestClient(app.app).get('/login').text
    assert 'student@demo.test' not in page and PASSWORD not in page
