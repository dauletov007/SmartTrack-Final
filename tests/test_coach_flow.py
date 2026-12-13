"""Regression tests for the student AI study assistant (QA report for commit ce53efd).

The Gemini provider is always replaced by a local fake (httpx.post is monkeypatched); no real request is made.
Covered: failure → immediate retry → success → one-minute limit; F5 after POST → 303 → GET never calls the provider
again; parallel requests of one student call the provider once; finishing a request releases only its own
reservation; no PostgreSQL transaction or lock is held while the provider is called; nothing from the advice or the
student's data goes into the URL or the session cookie.
"""
import base64
import json
import threading
import time

import httpx
import pytest

import app
from helpers import Session, ids, q, q1
from test_integration import World, database, clean  # noqa: F401  (autouse: separate test DB, truncated per test)

ADVICE = 'Course 1: revise the first chapters with a weekly plan.'


GEMINI_URL = 'https://generativelanguage.googleapis.com/v1beta/models/gemini-3.5-flash-lite:generateContent'
DEMO_STUDENTS = 'alice@test.io,bob@test.io'   # the assistant only runs for allowlisted demo students


def ok_response(text=ADVICE):
    return httpx.Response(200, request=httpx.Request('POST', GEMINI_URL), json={
        'candidates': [{'content': {'role': 'model', 'parts': [{'text': text}]}, 'finishReason': 'STOP'}]})


class Provider:
    """Fake Gemini: each call takes the next behaviour ('ok' or 'fail'); records the calls."""

    def __init__(self, *plan):
        self.plan, self.calls, self.during_call = list(plan), [], []

    def __call__(self, url, *, headers, json, timeout):
        self.calls.append(json)
        # While the provider is called, the app must not hold a transaction or an advisory lock.
        with app.db() as c:
            self.during_call.append(c.execute("""SELECT
                (SELECT COUNT(*) FROM pg_stat_activity WHERE datname=current_database() AND pid<>pg_backend_pid()
                   AND state LIKE 'idle in transaction%%') open_tx,
                (SELECT COUNT(*) FROM pg_locks WHERE locktype='advisory' AND pid<>pg_backend_pid()) advisory""").fetchone())
        behaviour = self.plan.pop(0) if self.plan else 'ok'
        if behaviour == 'fail':
            raise httpx.ReadTimeout('provider timed out')
        return ok_response()


@pytest.fixture
def graded_world(monkeypatch):
    monkeypatch.setenv('GEMINI_API_KEY', 'test-key')
    monkeypatch.setenv('DEMO_MODE', '1')
    monkeypatch.setenv('DEMO_LOGIN_EMAILS', DEMO_STUDENTS)
    w = World()
    t = Session('john@test.io')
    aid = w.approved_assessment(t, title='Midterm', weight='60')
    assert t.submit('/academic/grades', {'assessment_id': aid, 'student_id': [w.s1, w.s2], 'score': ['40', '90']})[3]
    return w


def ask(session, semester):
    r = session.post('/dashboard?semester=%d' % semester)
    assert r.status_code == 303, r.status_code
    page = session.get(r.headers['location'])
    assert page.status_code == 200, page.status_code
    return r.headers['location'], page.text


def session_payload(session):
    cookie = session.client.cookies.get('session')
    data = cookie.split('.')[0]
    return base64.urlsafe_b64decode(data + '=' * (-len(data) % 4)).decode('utf-8', 'replace')


def test_failure_then_immediate_retry_then_success_then_limit(graded_world, monkeypatch):
    w = graded_world
    provider = Provider('fail', 'ok')
    monkeypatch.setattr(httpx, 'post', provider)
    alice = Session('alice@test.io')

    location, page = ask(alice, w.sem)                       # 1. provider fails
    assert location == '/assistant?semester=%d#student-coach' % w.sem
    assert 'The assistant is currently unavailable.' in page and 'What should I improve?' in page
    assert len(provider.calls) == 1
    assert q1('SELECT status FROM student_coach_requests')['status'] == 'failed'

    location, page = ask(alice, w.sem)                       # 2. immediate retry is allowed and succeeds
    assert len(provider.calls) == 2
    assert ADVICE in page and 'Course 1 · Mathematics' in page
    assert 'Wait one minute' not in page and 'unavailable' not in page

    for _ in range(3):                                       # 3. F5 on the GET page never calls the provider again
        again = alice.get(location)
        assert again.status_code == 200 and ADVICE in again.text
    assert len(provider.calls) == 2

    location, page = ask(alice, w.sem)                       # 4. a successful answer starts the one-minute limit
    assert 'Wait one minute before requesting more advice.' in page
    assert len(provider.calls) == 2
    assert alice.get(location).status_code == 200            # message is shown once; no 429 / 503 pages

    # The advice and the student's data never go to the URL or the client cookie.
    payload = session_payload(alice)
    for secret in (ADVICE, 'Mathematics', 'Alice', 'alice@test.io'):
        assert secret not in location and secret not in payload
    # No transaction or advisory lock was held during either provider call.
    assert all(row['open_tx'] == 0 and row['advisory'] == 0 for row in provider.during_call), provider.during_call
    # The stored result is bound to the student and the semester.
    assert ADVICE not in Session('bob@test.io').get('/assistant?semester=%d' % w.sem).text
    assert w.admin.submit('/academic/semester', {'label': 'Spring 2027', 'start_date': '2027-01-10',
                                                 'end_date': '2027-05-30', 'activate': '1'})[3]
    other = ids('semesters')[-1]
    w.assign(w.sub, w.g1, w.t1, semester=other)              # Alice now has a course in a second semester
    other_page = alice.get('/assistant?semester=%d' % other).text
    assert 'Spring 2027' in other_page and ADVICE not in other_page
    assert ADVICE in alice.get('/assistant?semester=%d' % w.sem).text


def test_limit_expires_after_one_minute(graded_world, monkeypatch):
    w = graded_world
    provider = Provider('ok', 'ok')
    monkeypatch.setattr(httpx, 'post', provider)
    alice = Session('alice@test.io')
    ask(alice, w.sem)
    assert 'Wait one minute' in ask(alice, w.sem)[1] and len(provider.calls) == 1
    with app.db() as c:                                      # pretend the success happened 61 seconds ago
        c.execute('UPDATE student_coach_requests SET finished_at=finished_at-61, created_at=created_at-61')
    assert ADVICE in ask(alice, w.sem)[1] and len(provider.calls) == 2


def test_parallel_requests_of_one_student_call_the_provider_once(graded_world, monkeypatch):
    w = graded_world
    started, release = threading.Event(), threading.Event()
    calls = []

    def slow_provider(url, *, headers, json, timeout):
        calls.append(json)
        started.set()
        assert release.wait(10)
        return ok_response()

    monkeypatch.setattr(httpx, 'post', slow_provider)
    first, second = Session('alice@test.io'), Session('alice@test.io')
    results = {}

    def run_first():
        results['first'] = first.post('/dashboard?semester=%d' % w.sem)

    thread = threading.Thread(target=run_first)
    thread.start()
    assert started.wait(10), 'first request never reached the provider'
    # While the first request waits for the provider, its reservation is committed and visible as 'pending'.
    assert q1('SELECT status FROM student_coach_requests')['status'] == 'pending'
    location, page = ask(second, w.sem)                      # parallel request of the same student
    assert 'Your previous request is still running.' in page
    # Another student is not blocked by Alice's reservation.
    bob_calls_before = len(calls)
    bob_thread = threading.Thread(target=lambda: results.__setitem__('bob', Session('bob@test.io').post('/dashboard?semester=%d' % w.sem)))
    bob_thread.start()
    time.sleep(0.5)
    release.set()
    thread.join(10)
    bob_thread.join(10)
    assert results['first'].status_code == 303 and results['bob'].status_code == 303
    assert len(calls) == bob_calls_before + 1 == 2           # Alice once, Bob once
    statuses = {r['student_id']: r['status'] for r in q('SELECT student_id, status FROM student_coach_requests')}
    assert statuses == {w.s1: 'succeeded', w.s2: 'succeeded'}
    assert ADVICE in first.get(results['first'].headers['location']).text


def test_finishing_releases_only_its_own_reservation(graded_world):
    w = graded_world
    with app.db() as c:
        mine = app.reserve_coach_request(c, w.s1, w.sem, ['Mathematics'])
        other = app.reserve_coach_request(c, w.s2, w.sem, ['Mathematics'])
    assert mine[0] == '' and other[0] == ''
    with app.db() as c:
        # Wrong student for the id: nothing is finished.
        assert app.finish_coach_request(c, other[1], w.s1, 'succeeded', 'x') is None
        assert app.finish_coach_request(c, mine[1], w.s1, 'failed', '') is not None
        # A finished reservation cannot be finished again (e.g. by a late duplicate).
        assert app.finish_coach_request(c, mine[1], w.s1, 'succeeded', 'late') is None
    rows = {r['id']: r for r in q('SELECT * FROM student_coach_requests')}
    assert rows[mine[1]]['status'] == 'failed' and rows[mine[1]]['advice'] == ''
    assert rows[other[1]]['status'] == 'pending'             # Bob's reservation is untouched
    with app.db() as c:
        assert app.reserve_coach_request(c, w.s2, w.sem, [])[0] == 'busy'
        assert app.reserve_coach_request(c, w.s1, w.sem, [])[0] == ''   # Alice's failure does not block her
        # A reservation left by a crashed worker stops blocking after COACH_PENDING_SECONDS.
        c.execute('UPDATE student_coach_requests SET created_at=created_at-%s WHERE id=%s',
                  (app.COACH_PENDING_SECONDS + 1, other[1]))
        assert app.reserve_coach_request(c, w.s2, w.sem, [])[0] == ''


def test_denials_stay_403_and_never_call_the_provider(graded_world, monkeypatch):
    w = graded_world
    provider = Provider()
    monkeypatch.setattr(httpx, 'post', provider)
    alice = Session('alice@test.io')
    assert alice.post('/dashboard', {'csrf_token': 'forged'}).status_code == 403
    for email in ('john@test.io', 'parent@test.io', 'admin@test.io'):
        assert Session(email).post('/dashboard?semester=%d' % w.sem).status_code == 403
    assert provider.calls == [] and q('SELECT * FROM student_coach_requests') == []


def test_deleting_a_student_removes_their_assistant_requests(graded_world, monkeypatch):
    w = graded_world
    monkeypatch.setattr(httpx, 'post', Provider('ok'))
    ask(Session('alice@test.io'), w.sem)
    page = w.admin.get('/admin/users/%d/delete' % w.s1).text
    assert 'AI study assistant requests' in page
    import re
    fp = re.search(r'name="fingerprint" value="([^"]+)"', page).group(1)
    assert w.admin.submit('/admin/users/delete', {'target_id': w.s1, 'fingerprint': fp, 'confirm': 'delete'},
                          referer='/admin/users')[3]
    assert q('SELECT * FROM student_coach_requests WHERE student_id=%s', (w.s1,)) == []


@pytest.mark.parametrize('mode, allowlist', [('0', DEMO_STUDENTS), ('1', 'bob@test.io'), ('1', '')])
def test_students_outside_the_demo_allowlist_never_reach_the_free_api(graded_world, monkeypatch, mode, allowlist):
    """Free-tier content may be used by the provider, so real (non-demo) student records are never sent."""
    w = graded_world
    provider = Provider()
    monkeypatch.setattr(httpx, 'post', provider)
    monkeypatch.setenv('DEMO_MODE', mode)
    monkeypatch.setenv('DEMO_LOGIN_EMAILS', allowlist)
    alice = Session('alice@test.io')                       # graded, but not an allowlisted demo student here
    page = alice.get('/assistant?semester=%d' % w.sem).text
    assert 'What should I improve?' not in page and 'AI study assistant' not in page
    location, page = ask(alice, w.sem)
    assert 'The assistant is currently unavailable.' in page
    assert provider.calls == [] and q('SELECT * FROM student_coach_requests') == []


def test_more_than_three_demo_accounts_disable_the_assistant(graded_world, monkeypatch):
    w = graded_world
    provider = Provider()
    monkeypatch.setattr(httpx, 'post', provider)
    alice = Session('alice@test.io')
    monkeypatch.setenv('DEMO_LOGIN_EMAILS', DEMO_STUDENTS + ',x@test.io,y@test.io')
    location, page = ask(alice, w.sem)
    assert 'The assistant is currently unavailable.' in page and provider.calls == []


def test_demo_student_request_uses_gemini_free_model(graded_world, monkeypatch):
    w = graded_world
    seen = []

    def provider(url, *, headers, json, timeout):
        seen.append((url, headers, json))
        return ok_response()

    monkeypatch.delenv('SMARTTRACK_AI_MODEL', raising=False)
    monkeypatch.setattr(httpx, 'post', provider)
    alice = Session('alice@test.io')
    assert 'What should I improve?' in alice.get('/assistant?semester=%d' % w.sem).text
    location, page = ask(alice, w.sem)
    assert ADVICE in page and 'Course 1 · Mathematics' in page
    [(url, headers, body)] = seen
    assert url == GEMINI_URL and 'test-key' not in url
    assert headers == {'x-goog-api-key': 'test-key'}
    assert 'English' in body['systemInstruction']['parts'][0]['text']
    assert json.loads(body['contents'][0]['parts'][0]['text'])[0]['course_number'] == 1
    assert 'Mathematics' not in json.dumps(body) and 'alice' not in json.dumps(body)


# --- Chat in the same card -------------------------------------------------------------------------------------------

class Chat:
    """Fake Gemini for chat: answers 'Answer N', or fails when the next planned behaviour is 'fail'."""

    def __init__(self, *plan):
        self.plan, self.calls = list(plan), []

    def __call__(self, url, *, headers, json, timeout):
        self.calls.append(json)
        if (self.plan.pop(0) if self.plan else 'ok') == 'fail':
            raise httpx.ReadTimeout('provider timed out')
        return ok_response('Answer %d' % len(self.calls))


def chat(session, semester, question):
    return session.post('/dashboard/chat?semester=%d' % semester, {'question': question})


def sent(session, semester, question):
    """Send a question that reaches the provider: POST → 303 → GET of the Overview card."""
    r = chat(session, semester, question)
    assert r.status_code == 303, (r.status_code, r.text[:300])
    assert r.headers['location'] == '/assistant?semester=%d#student-coach' % semester
    page = session.get(r.headers['location'])
    assert page.status_code == 200
    return page.text


def end_cooldown():
    with app.db() as c:
        c.execute('UPDATE student_coach_requests SET finished_at=finished_at-61, created_at=created_at-61')


def texts(call):
    return [(m['role'], m['parts'][0]['text']) for m in call['contents']]


def test_chat_question_and_answer_appear_in_the_card(graded_world, monkeypatch):
    w = graded_world
    provider = Chat()
    monkeypatch.setattr(httpx, 'post', provider)
    alice = Session('alice@test.io')
    page = alice.get('/assistant?semester=%d' % w.sem).text
    assert 'What should I improve?' in page and 'name="question"' in page and '>Send<' in page

    page = sent(alice, w.sem, 'Why is my Mathematics grade provisional?')
    assert 'Why is my Mathematics grade provisional?' in page and 'Answer 1' in page
    assert 'Course 1 · Mathematics' in page and 'What should I improve?' in page   # the button stays
    [call] = provider.calls
    # The selected semester's aggregates go in the instructions; the course title is replaced by its number.
    instructions = call['systemInstruction']['parts'][0]['text']
    assert '"grade_state": "provisional"' in instructions and 'English' in instructions
    assert texts(call) == [('user', 'Why is my course 1 grade provisional?')]
    assert 'Mathematics' not in json.dumps(call) and 'alice' not in json.dumps(call)
    row = q1('SELECT student_id, semester_id, status, question, advice FROM student_coach_requests')
    assert (row['student_id'], row['semester_id'], row['status']) == (w.s1, w.sem, 'succeeded')
    assert (row['question'], row['advice']) == ('Why is my Mathematics grade provisional?', 'Answer 1')
    assert 'Answer 1' not in session_payload(alice) and 'provisional' not in session_payload(alice)
    # The button still works as before, and its request carries no chat history.
    end_cooldown()
    location, page = ask(alice, w.sem)
    assert 'Answer 2' in page
    assert json.loads(provider.calls[-1]['contents'][0]['parts'][0]['text'])[0]['course_number'] == 1
    assert len(provider.calls[-1]['contents']) == 1


def test_follow_up_uses_the_recent_conversation_and_the_language(graded_world, monkeypatch):
    w = graded_world
    provider = Chat()
    monkeypatch.setattr(httpx, 'post', provider)
    alice = Session('alice@test.io')
    sent(alice, w.sem, 'Why is my Mathematics grade provisional?')
    end_cooldown()
    alice.get('/lang/ru')
    page = sent(alice, w.sem, 'What should I focus on before the final?')
    assert 'Answer 1' in page and 'Answer 2' in page and 'Отправить' in page and 'Помощник' in page
    follow_up = provider.calls[1]
    assert texts(follow_up) == [('user', 'Why is my course 1 grade provisional?'), ('model', 'Answer 1'),
                                ('user', 'What should I focus on before the final?')]
    assert 'Russian' in follow_up['systemInstruction']['parts'][0]['text']
    assert '"final_exam_percent_needed_to_pass"' in follow_up['systemInstruction']['parts'][0]['text']


def test_only_the_most_recent_messages_are_sent(graded_world, monkeypatch):
    w = graded_world
    provider = Chat()
    monkeypatch.setattr(httpx, 'post', provider)
    alice = Session('alice@test.io')
    for n in range(1, 6):
        sent(alice, w.sem, 'Question %d' % n)
        end_cooldown()
    last = texts(provider.calls[-1])
    assert len(last) == 7                                  # 3 earlier questions and answers + the new question
    assert last[0] == ('user', 'Question 2') and last[-1] == ('user', 'Question 5')
    assert last[-2] == ('model', 'Answer 4')


def test_failure_keeps_the_conversation_and_the_question_for_a_retry(graded_world, monkeypatch):
    w = graded_world
    provider = Chat('ok', 'fail', 'ok')
    monkeypatch.setattr(httpx, 'post', provider)
    alice = Session('alice@test.io')
    sent(alice, w.sem, 'Why is my Mathematics grade provisional?')
    end_cooldown()
    page = sent(alice, w.sem, 'What should I focus on before the final?')
    assert 'The assistant is currently unavailable.' in page and 'Not answered' in page
    assert 'Answer 1' in page                                                     # earlier turn kept
    assert '>What should I focus on before the final?</textarea>' in page          # ready to send again
    page = sent(alice, w.sem, 'What should I focus on before the final?')         # immediate retry: no limit
    assert 'Answer 3' in page and 'Not answered' not in page
    assert page.count('What should I focus on before the final?') == 1             # no duplicate after the retry
    assert texts(provider.calls[2])[:2] == [('user', 'Why is my course 1 grade provisional?'), ('model', 'Answer 1')]
    assert len(texts(provider.calls[2])) == 3                                      # the failed turn is not history


def test_limit_busy_and_invalid_questions_are_not_lost(graded_world, monkeypatch):
    w = graded_world
    provider = Chat()
    monkeypatch.setattr(httpx, 'post', provider)
    alice = Session('alice@test.io')
    sent(alice, w.sem, 'First question')
    r = chat(alice, w.sem, 'Second question within a minute')                    # shared one-minute limit
    assert r.status_code == 200 and 'Wait one minute' in r.text
    assert '>Second question within a minute</textarea>' in r.text
    too_long = 'x' * 501
    r = chat(alice, w.sem, too_long)
    assert r.status_code == 200 and 'Enter a question of up to 500 characters.' in r.text and too_long in r.text
    assert chat(alice, w.sem, '   ').status_code == 200
    assert len(provider.calls) == 1 and q1('SELECT COUNT(*) n FROM student_coach_requests')['n'] == 1


def test_conversation_is_private_to_the_student_and_the_semester(graded_world, monkeypatch):
    w = graded_world
    monkeypatch.setattr(httpx, 'post', Chat())
    alice, bob = Session('alice@test.io'), Session('bob@test.io')
    sent(alice, w.sem, 'Alice private question')
    assert 'Alice private question' not in bob.get('/assistant?semester=%d' % w.sem).text
    page = sent(bob, w.sem, 'Bob question')
    assert 'Alice private question' not in page and 'Answer 1' not in page and 'Answer 2' in page
    with app.db() as c:                                     # the same turn under another semester is not shown here
        c.execute('UPDATE student_coach_requests SET semester_id=semester_id+1000 WHERE student_id=%s', (w.s1,))
    assert 'Alice private question' not in alice.get('/assistant?semester=%d' % w.sem).text


@pytest.mark.parametrize('mode, allowlist', [('0', DEMO_STUDENTS), ('1', 'bob@test.io')])
def test_chat_is_blocked_for_non_demo_students(graded_world, monkeypatch, mode, allowlist):
    w = graded_world
    provider = Chat()
    monkeypatch.setattr(httpx, 'post', provider)
    monkeypatch.setenv('DEMO_MODE', mode)
    monkeypatch.setenv('DEMO_LOGIN_EMAILS', allowlist)
    alice = Session('alice@test.io')
    assert 'name="question"' not in alice.get('/assistant?semester=%d' % w.sem).text
    r = chat(alice, w.sem, 'Why is my Mathematics grade provisional?')
    assert r.status_code == 200 and 'The assistant is currently unavailable.' in r.text
    assert provider.calls == [] and q('SELECT * FROM student_coach_requests') == []


def test_chat_denials_stay_403(graded_world, monkeypatch):
    w = graded_world
    provider = Chat()
    monkeypatch.setattr(httpx, 'post', provider)
    alice = Session('alice@test.io')
    assert alice.post('/dashboard/chat', {'csrf_token': 'forged', 'question': 'Hi'}).status_code == 403
    for email in ('john@test.io', 'parent@test.io', 'admin@test.io'):
        assert chat(Session(email), w.sem, 'Hi').status_code == 403
    assert provider.calls == [] and q('SELECT * FROM student_coach_requests') == []
