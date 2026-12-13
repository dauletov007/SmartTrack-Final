"""Exam-commission demo: four password-only demo accounts (admin, teacher, student, parent) on a separate, marked demo
database, ending automatically at DEMO_ACCESS_EXPIRES. Needs SMARTTRACK_TEST_DATABASE_URL; all accounts are fictional."""
import re

import pytest
from fastapi.testclient import TestClient

import app
import demo_data
from helpers import (check_safe_test_database, drop_all_tables, truncate_all, make_user, q, q1, Outbox, start_login,
                     submit_code, csrf_of, PASSWORD, TEST_DB)

DEMO_ADMIN = 'admin@smarttrack-demo.example'
FOUR = DEMO_ADMIN + ',teacher@smarttrack-demo.example,student@smarttrack-demo.example,parent@smarttrack-demo.example'
FUTURE = '2099-12-14T23:59:59+05:00'
PAST = '2020-12-14T23:59:59+05:00'


@pytest.fixture(scope='module', autouse=True)
def database():
    check_safe_test_database()
    previous = app.DATABASE_URL
    app.DATABASE_URL = TEST_DB
    drop_all_tables()
    app.setup()
    yield
    drop_all_tables()
    app.DATABASE_URL = previous


@pytest.fixture
def accounts(monkeypatch):
    with app.db() as c:
        c.execute('DROP TABLE IF EXISTS demo_environment')
    truncate_all()
    for name in ('DEMO_MODE', 'DEMO_LOGIN_EMAILS', 'DEMO_ACCESS_EXPIRES'):
        monkeypatch.delenv(name, raising=False)
    make_user(DEMO_ADMIN, 'admin', 'Demo Administrator')
    make_user('teacher@smarttrack-demo.example', 'teacher', 'Demo Teacher')
    make_user('student@smarttrack-demo.example', 'student', 'Demo Student')
    make_user('parent@smarttrack-demo.example', 'parent', 'Demo Parent')
    make_user('main.admin@university.test', 'admin', 'Main Admin')


def mark_demo_database():
    with app.db() as c:
        c.execute('CREATE TABLE IF NOT EXISTS demo_environment(created_at BIGINT NOT NULL, note TEXT NOT NULL)')
        c.execute("INSERT INTO demo_environment VALUES(%s,'test')", (app.now(),))


def commission(monkeypatch, emails=FOUR, expires=FUTURE):
    monkeypatch.setenv('DEMO_MODE', '1')
    monkeypatch.setenv('DEMO_LOGIN_EMAILS', emails)
    if expires is None:
        monkeypatch.delenv('DEMO_ACCESS_EXPIRES', raising=False)
    else:
        monkeypatch.setenv('DEMO_ACCESS_EXPIRES', expires)


def needs_code(email):
    with Outbox() as box:
        r = start_login(TestClient(app.app), email)
    return r.headers.get('location') == '/login/code' and len(box.messages) == 1


def password_only(email, password=PASSWORD):
    c = TestClient(app.app)
    with Outbox() as box:
        r = start_login(c, email, password)
    return (r.headers.get('location') == '/dashboard' and not box.messages, c)


def signed_in(client):
    return client.get('/dashboard', follow_redirects=False).status_code in (200, 303) and \
        'Login required' not in client.get('/profile').text


# ---------------------------------------------------------------- sign-in rules
@pytest.mark.parametrize('email', FOUR.split(','))
def test_all_four_commission_accounts_sign_in_with_password_only(accounts, monkeypatch, email):
    mark_demo_database()
    commission(monkeypatch)
    ok, c = password_only(email)
    assert ok and signed_in(c)


def test_demo_admin_gets_the_full_admin_interface(accounts, monkeypatch):
    mark_demo_database()
    commission(monkeypatch)
    ok, c = password_only(DEMO_ADMIN)
    assert ok
    page = c.get('/academic/admin').text
    for path in ('/academic/courses', '/academic/groups', '/academic/semesters', '/academic/schedule', '/academic/retakes',
                 '/academic/teachers', '/academic/assessments', '/academic/reports', '/admin/users', '/admin/activity', '/assistant', '/profile'):
        assert 'href="%s' % path in page, path
        assert c.get(path).status_code == 200, path


def test_the_main_admin_never_gets_password_only_access(accounts, monkeypatch):
    mark_demo_database()
    commission(monkeypatch, FOUR.replace(DEMO_ADMIN, 'main.admin@university.test'))     # listed, but not a .example address
    assert needs_code('main.admin@university.test')
    commission(monkeypatch)                                                            # not listed at all
    assert needs_code('main.admin@university.test')


def test_demo_admin_needs_a_code_outside_a_marked_demo_database(accounts, monkeypatch):
    commission(monkeypatch)                                       # a production database has no demo_environment marker
    assert needs_code(DEMO_ADMIN)
    assert password_only('student@smarttrack-demo.example')[0]    # existing student/teacher/parent demo mode is unchanged


def test_demo_admin_needs_a_code_without_an_expiry(accounts, monkeypatch):
    mark_demo_database()
    commission(monkeypatch, expires=None)
    assert needs_code(DEMO_ADMIN)


@pytest.mark.parametrize('expires', [PAST, 'tomorrow', '2026-12-14T23:59:59'])      # over, unreadable, no UTC offset
def test_expired_or_unreadable_expiry_requires_the_code_for_everyone(accounts, monkeypatch, expires):
    mark_demo_database()
    commission(monkeypatch, expires=expires)
    for email in FOUR.split(','):
        assert needs_code(email), email


def test_expiry_is_read_in_the_given_time_zone(accounts, monkeypatch):
    mark_demo_database()
    almaty_end = 1797274799.0                                     # 2026-12-14T23:59:59+05:00 == 18:59:59 UTC
    commission(monkeypatch, expires='2026-12-14T23:59:59+05:00')
    monkeypatch.setattr(app.time, 'time', lambda: almaty_end - 1)
    assert password_only(DEMO_ADMIN)[0]
    monkeypatch.setattr(app.time, 'time', lambda: almaty_end)
    assert needs_code(DEMO_ADMIN)


def test_five_listed_accounts_allow_nobody(accounts, monkeypatch):
    mark_demo_database()
    commission(monkeypatch, FOUR + ',someone@smarttrack-demo.example')
    for email in FOUR.split(','):
        assert needs_code(email), email


def test_demo_mode_off_restores_the_code_step(accounts, monkeypatch):
    mark_demo_database()
    commission(monkeypatch)
    monkeypatch.setenv('DEMO_MODE', '0')
    for email in FOUR.split(','):
        assert needs_code(email), email


def test_wrong_password_is_refused(accounts, monkeypatch):
    mark_demo_database()
    commission(monkeypatch)
    r = start_login(TestClient(app.app), DEMO_ADMIN, 'not-the-password')
    assert r.status_code == 200 and 'Invalid email or password' in r.text


# ---------------------------------------------------------------- sessions end with the access
def test_open_demo_sessions_are_signed_out_when_access_expires(accounts, monkeypatch):
    mark_demo_database()
    commission(monkeypatch)
    clients = {email: password_only(email)[1] for email in FOUR.split(',')}
    assert all(signed_in(c) for c in clients.values())
    monkeypatch.setenv('DEMO_ACCESS_EXPIRES', PAST)
    for email, c in clients.items():
        assert 'Login required' in c.get('/profile').text, email
        assert not signed_in(c)
    monkeypatch.setenv('DEMO_ACCESS_EXPIRES', FUTURE)              # the old cookie was cleared: it does not come back
    assert 'Login required' in clients[DEMO_ADMIN].get('/profile').text


def test_removing_an_account_from_the_list_signs_it_out(accounts, monkeypatch):
    mark_demo_database()
    commission(monkeypatch)
    c = password_only('teacher@smarttrack-demo.example')[1]
    commission(monkeypatch, DEMO_ADMIN)
    assert 'Login required' in c.get('/profile').text


def test_sessions_opened_with_the_emailed_code_are_not_affected(accounts, monkeypatch):
    mark_demo_database()
    commission(monkeypatch)
    c = TestClient(app.app)
    with Outbox() as box:
        assert start_login(c, 'main.admin@university.test').headers['location'] == '/login/code'
        assert submit_code(c, box.last_code()).headers['location'] == '/dashboard'
    monkeypatch.setenv('DEMO_ACCESS_EXPIRES', PAST)
    assert 'Login required' not in c.get('/profile').text


# ---------------------------------------------------------------- demo data builder
def test_builder_refuses_a_database_that_is_not_a_demo_database(accounts):
    before = q1('SELECT count(*) AS n FROM users')['n']
    with pytest.raises(demo_data.SeedError, match='not a SmartTrack demo database'):
        demo_data.prepare_database(app, reset=True)
    assert q1('SELECT count(*) AS n FROM users')['n'] == before


def test_builder_requires_a_strong_password():
    for weak in ('', 'short1', 'onlyletterslong', '123456789012'):
        with pytest.raises(demo_data.SeedError):
            demo_data.check_password(weak)
    demo_data.check_password('Demo-Commission-2026x')


def test_builder_makes_one_consistent_fictional_dataset(monkeypatch):
    """The four accounts share one dataset: the teacher's mark reaches the student, the parent and the admin."""
    with app.db() as c:
        c.execute('DROP TABLE IF EXISTS demo_environment')
    drop_all_tables()                                              # an empty database, as on a new demo server
    secret = 'Demo-Commission-2026x'
    sent = app.send_mail
    demo_data.prepare_database(app, reset=False)
    counts = demo_data.build(app, secret, students_per_group=4, log=lambda *a: None)
    app.send_mail = sent
    assert app.is_demo_database()
    assert counts['retake_enrollments'] >= 1 and counts['attendance_records'] > 0 and counts['grades'] > 0
    users = q('SELECT email, password_hash FROM users')
    assert all(u['email'].endswith('@smarttrack-demo.example') for u in users)          # fictional addresses only
    assert all(secret not in u['password_hash'] for u in users)                         # stored hashed, never in plain text
    assert q('SELECT 1 FROM codes') == [] and q('SELECT 1 FROM login_attempts') == []   # nothing left from the build
    commission(monkeypatch)
    logins = {e.split('@')[0]: password_only(e, secret) for e in FOUR.split(',')}
    assert all(ok for ok, _c in logins.values())                  # the commission password signs every account in
    s = {k: c for k, (_ok, c) in logins.items()}
    assert all(signed_in(c) for c in s.values())
    assert start_login(TestClient(app.app), 'student01@smarttrack-demo.example', secret).status_code == 200
    student = q1("SELECT id FROM users WHERE email='student@smarttrack-demo.example'")['id']
    kids = q("SELECT s.email FROM parent_links l JOIN users s ON s.id=l.student_id JOIN users p ON p.id=l.parent_id "
             "WHERE p.email='parent@smarttrack-demo.example'")
    assert 'student@smarttrack-demo.example' in [k['email'] for k in kids]
    off = q1('''SELECT o.id FROM course_offerings o JOIN users t ON t.id=o.teacher_id JOIN semesters sm ON sm.id=o.semester_id
        JOIN group_memberships gm ON gm.group_id=o.group_id AND gm.until_at IS NULL
        WHERE t.email='teacher@smarttrack-demo.example' AND sm.is_current AND gm.student_id=%s''', (student,))['id']
    final = q1("SELECT id FROM assessments WHERE offering_id=%s AND category='final'", (off,))['id']
    teacher = s['teacher']
    token = csrf_of(teacher.get('/academic/offering/%d?tab=grades' % off).text)
    r = teacher.post('/academic/grades', data={'assessment_id': final, 'student_id': [student], 'score': ['90'],
                                               'csrf_token': token}, follow_redirects=False)
    assert r.status_code == 303
    assert float(q1('SELECT score FROM grades WHERE assessment_id=%s AND student_id=%s', (final, student))['score']) == 90
    assert 'Final Exam' in s['student'].get('/academic/my-grade-history').text
    assert 'Final Exam' in s['parent'].get('/academic/parent/%d?tab=grades' % student).text
    assert 'Final Exam' in s['admin'].get('/admin/activity').text or 'grade' in s['admin'].get('/admin/activity').text.lower()
    for client in s.values():
        assert client.get('/assistant').status_code == 200
    # A second run without --reset refuses; with --reset it rebuilds only because the marker is there.
    with pytest.raises(demo_data.SeedError, match='already filled'):
        demo_data.prepare_database(app, reset=False)
