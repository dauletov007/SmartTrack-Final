"""Profile and email changes give visible feedback (QA audit: saving the profile used to jump to the Overview with no
message, and an invalid name or email was ignored silently). Fictional data; SMARTTRACK_TEST_DATABASE_URL only."""
import re

import pytest

import app
from helpers import check_safe_test_database, drop_all_tables, truncate_all, make_user, q1, Session, Outbox, TEST_DB


@pytest.fixture(scope='module')
def database():
    check_safe_test_database()
    previous = app.DATABASE_URL
    app.DATABASE_URL = TEST_DB
    drop_all_tables()
    app.setup()
    yield
    app.DATABASE_URL = previous


@pytest.fixture
def student(database):
    truncate_all()
    make_user('ada@test.io', 'student', 'Ada Student')
    return Session('ada@test.io')


def test_saving_the_profile_stays_on_profile_with_a_notice(student):
    st, loc, err, notice = student.submit('/profile', {'full_name': 'Ada Edited', 'university': 'Demo University'}, referer='/profile')
    assert st == 303 and loc == '/profile' and notice == 'Profile saved.' and not err
    row = q1("SELECT u.full_name, p.university FROM users u JOIN profiles p ON p.user_id=u.id WHERE u.email='ada@test.io'")
    assert (row['full_name'], row['university']) == ('Ada Edited', 'Demo University')
    page = student.get('/profile').text
    assert 'value="Ada Edited"' in page and 'value="Demo University"' in page


def test_invalid_name_is_explained_and_nothing_changes(student):
    st, loc, err, notice = student.submit('/profile', {'full_name': 'A', 'university': 'X'}, referer='/profile')
    assert loc == '/profile' and err == 'Full name must be 2 to 120 characters.' and not notice
    assert q1("SELECT full_name FROM users WHERE email='ada@test.io'")['full_name'] == 'Ada Student'


def test_profile_notice_follows_the_interface_language(student):
    student.client.get('/lang/ru', follow_redirects=False)
    st, loc, err, notice = student.submit('/profile', {'full_name': 'Ada Student'}, referer='/profile')
    assert notice == 'Профиль сохранён.'


def test_email_change_reports_invalid_input_and_success(student):
    st, loc, err, notice = student.submit('/profile/email', {'new_email': 'not-an-email'}, referer='/profile')
    assert err == 'Enter a valid email address.'
    with Outbox() as box:
        r = student.post('/profile/email', {'new_email': 'ada.new@test.io'}, referer='/profile')
        assert r.status_code == 303 and r.headers['location'] == '/change-email'
        code = re.search(r'\b(\d{6})\b', box.messages[-1]['body']).group(1)
        assert box.messages[-1]['to'] == 'ada.new@test.io'
    st, loc, err, notice = student.submit('/change-email', {'code': code}, referer='/change-email')
    assert loc == '/profile' and notice == 'Email changed to ada.new@test.io.'
    assert q1("SELECT email FROM users WHERE full_name='Ada Student'")['email'] == 'ada.new@test.io'


def test_disconnecting_a_parent_and_changing_the_password_are_confirmed(student):
    from helpers import link_parent
    pid = make_user('pat@test.io', 'parent', 'Pat Parent')
    link_parent(pid, q1("SELECT id FROM users WHERE email='ada@test.io'")['id'])
    st, loc, err, notice = student.submit('/unlink', {'other': pid}, referer='/profile')
    assert notice == 'Disconnected.' and not q1('SELECT 1 FROM parent_links')
    st, loc, err, notice = student.submit('/profile/password', {'old_password': 'password123', 'new_password': 'another-pass-1'}, referer='/profile')
    assert loc == '/login' and notice == 'Password changed. Log in with your new password.'
