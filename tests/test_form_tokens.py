"""Regression: every POST form a signed-in user can reach must carry the session's own CSRF token.

Production bug (PR #11): the attendance register imported the form macros without the request context, so its form
rendered an empty csrf_token and saving attendance failed with "403 Invalid form token". Other tests did not notice
because the test client adds the session token to every POST itself. These tests read the token from the rendered
form only, the way a browser does. Fictional data only; runs only against SMARTTRACK_TEST_DATABASE_URL.
"""
import html
import re
from urllib.parse import urljoin, urlparse

import pytest

import app
from helpers import check_safe_test_database, drop_all_tables, truncate_all, q, q1, Session, TEST_DB
from test_stage2_schedule import W, ok, TODAY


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
def world(database):
    truncate_all()
    w = W()
    ok(w.slot(w.math1, 0, '09:00', '10:30', room='A-101'))
    ok(w.slot(w.phys1, 2, '11:00', '12:30', room='B-201'))
    t = Session('tom@test.io')
    ok(t.submit('/academic/assessment', {'offering_id': w.math1, 'category': 'prefinal', 'title': 'Quiz 1',
                                         'max_score': '100', 'weight': '60'}))
    return w


FORM = re.compile(r'<form\b([^>]*)>(.*?)</form>', re.S | re.I)
SKIP = ('/logout', '/lang/', '/download', '/export', '.pdf', '.xlsx', '/static/')


def post_forms(page):
    for attrs, body in FORM.findall(page):
        if re.search(r'method\s*=\s*"?post', attrs, re.I):
            action = re.search(r'action="([^"]*)"', attrs)
            token = re.search(r'name="csrf_token"\s+value="([^"]*)"', body)
            yield (action.group(1) if action else '?'), (token.group(1) if token else None)


def crawl(s, start, limit=80):
    """Breadth-first walk over same-site links a signed-in user sees; returns {path: html}."""
    seen, queue, pages = set(), list(start), {}
    while queue and len(pages) < limit:
        path = queue.pop(0)
        if path in seen or any(x in path for x in SKIP):
            continue
        seen.add(path)
        r = s.client.get(path, headers={'accept': 'text/html'}, follow_redirects=True)
        if r.status_code != 200 or 'text/html' not in r.headers.get('content-type', ''):
            continue
        pages[path] = r.text
        for href in re.findall(r'href="([^"#]+)', r.text):
            href = html.unescape(href)
            u = urlparse(urljoin('http://testserver' + path, href))
            if u.netloc == 'testserver' and u.path.startswith('/'):
                queue.append(u.path + ('?' + u.query if u.query else ''))
    return pages


@pytest.mark.parametrize('email', ['admin@test.io', 'tom@test.io', 'ada@test.io', 'pat@test.io'])
def test_every_post_form_carries_the_session_token(world, email):
    s = Session(email)
    past = world.past_session(world.math1)
    start = ['/dashboard', '/profile', '/assistant', '/academic', '/academic/my-schedule']
    if email == 'tom@test.io':        # the attendance register in edit mode is where the production bug was
        start += ['/academic/offering/%d?tab=attendance&session=%d&mode=edit' % (world.math1, past['id']),
                  '/academic/offering/%d?tab=grades' % world.math1]
    pages = crawl(s, start)
    assert len(pages) > 5
    bad, forms = [], 0
    for path, page in pages.items():
        for action, token in post_forms(page):
            forms += 1
            if token != s.token:
                bad.append('%s -> %s: %r' % (path, action, token))
    assert forms > 0
    assert not bad, 'POST forms without the session token:\n' + '\n'.join(bad)


def test_attendance_saves_with_the_token_rendered_in_its_own_form(world):
    """Submit exactly what the browser would: the token from the attendance form, not one injected by the test."""
    past = world.past_session(world.math1)
    s = Session('tom@test.io')
    page = s.get('/academic/offering/%d?tab=attendance&session=%d&mode=edit' % (world.math1, past['id'])).text
    form = re.search(r'<form[^>]*data-att-form[^>]*>(.*?)</form>', page, re.S).group(1)
    token = re.search(r'name="csrf_token"\s+value="([^"]*)"', form).group(1)
    assert token
    data = {'csrf_token': token, 'return': 'course', 'status-%d' % world.ada: 'present'}
    data.update({k: v for k, v in re.findall(r'name="(ver-\d+)" value="(\d+)"', form)})
    r = s.client.post('/academic/session/%d/attendance' % past['id'], data=data, follow_redirects=False,
                      headers={'accept': 'text/html'})
    assert r.status_code == 303, r.text[:200]
    assert q1('''SELECT r.status FROM attendance_records r JOIN attendance_sessions a ON a.id=r.session_id
                 WHERE a.class_session_id=%s AND r.student_id=%s''', (past['id'], world.ada))['status'] == 'present'


def test_missing_or_wrong_token_is_still_rejected(world):
    past = world.past_session(world.math1)
    s = Session('tom@test.io')
    for token in ('', 'not-the-token'):
        r = s.client.post('/academic/session/%d/attendance' % past['id'], data={'csrf_token': token, 'status-%d' % world.ada: 'present'},
                          follow_redirects=False, headers={'accept': 'text/html'})
        assert r.status_code == 403
    assert not q('SELECT 1 FROM attendance_records')


@pytest.mark.nodb
def test_shared_form_macros_are_always_imported_with_the_request_context():
    """ui.csrf_input() reads the session token from the template context; an import without context renders an
    empty token (the PR #11 bug). Every template must import _ui.html with context."""
    from pathlib import Path
    bad = [p.name for p in Path(app.ROOT, 'templates').glob('*.html')
           if re.search(r"""\{%-?\s*import\s+['"]_ui\.html['"]\s+as\s+\w+\s*-?%\}""", p.read_text())]
    assert not bad, bad
