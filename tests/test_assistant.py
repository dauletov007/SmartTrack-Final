"""SmartTrack AI Assistant (all four roles).

All provider calls are MOCKED (httpx.post is monkeypatched); no real Gemini request is made here.
Covered: page and sidebar for every role; local navigation help in English, Russian and Kazakh; answers about the
user's own data; homework refusal; Gemini only for allowlisted demo accounts, with placeholders instead of names,
allowlisted links only and escaped output; provider failure and limits fall back to local answers; temporary chats
(New Chat, logout, other user, other child/semester); permissions (CSRF, unauthenticated, unlinked child) and that
nothing is stored in the database or the session cookie.
"""
import base64
import re

import httpx
import pytest

import app
import assistant
from helpers import Session, csrf_of, q
from test_integration import World, database, clean  # noqa: F401  (autouse: separate test DB, truncated per test)

GEMINI_URL = 'https://generativelanguage.googleapis.com/v1beta/models/gemini-3.5-flash-lite:generateContent'


class Provider:
    """Fake Gemini: each call takes the next behaviour ('ok', 'fail' or a text); records the request bodies."""

    def __init__(self, *plan):
        self.plan, self.calls = list(plan), []

    def __call__(self, url, *, headers, json, timeout):
        self.calls.append(json)
        behaviour = self.plan.pop(0) if self.plan else 'ok'
        if behaviour == 'fail':
            raise httpx.ReadTimeout('provider timed out')
        if behaviour == 'quota':
            return httpx.Response(429, request=httpx.Request('POST', url), json={'error': {'message': 'quota'}})
        text = 'Your weakest course is C1. [[link:grades]] [[link:admin_users]] See https://evil.example <script>x</script>' \
            if behaviour == 'ok' else behaviour
        return httpx.Response(200, request=httpx.Request('POST', url), json={
            'candidates': [{'content': {'role': 'model', 'parts': [{'text': text}]}, 'finishReason': 'STOP'}]})


@pytest.fixture
def world(monkeypatch):
    for name in ('DEMO_MODE', 'DEMO_LOGIN_EMAILS', 'ASSISTANT_DEMO_EMAILS'):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv('GEMINI_API_KEY', 'test-key')
    assistant.reset_state()
    w = World()
    t = Session('john@test.io')
    aid = w.approved_assessment(t, title='Midterm', weight='60')
    assert t.submit('/academic/grades', {'assessment_id': aid, 'student_id': [w.s1, w.s2], 'score': ['40', '90']})[3]
    w.teacher = t
    return w


@pytest.fixture
def no_provider(monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail('The external provider must not be called')
    monkeypatch.setattr(httpx, 'post', unexpected)


def ask(s, message, query=''):
    token = csrf_of(s.get('/assistant' + query).text)
    r = s.client.post('/assistant/message' + query, data={'message': message, 'csrf_token': token},
                      headers={'accept': 'application/json'})
    return r


def text_of(r):
    return re.sub(r'\s+', ' ', re.sub(r'<[^>]+>', ' ', r.json()['html']))


def demo(monkeypatch, *emails, extra=''):
    monkeypatch.setenv('DEMO_MODE', '1')
    monkeypatch.setenv('DEMO_LOGIN_EMAILS', ','.join(emails))
    monkeypatch.setenv('ASSISTANT_DEMO_EMAILS', extra)


# ------------------------------------------------------------------ access and page
def test_every_role_has_the_assistant_page_and_sidebar_item_above_profile(world, no_provider):
    for email in ('admin@test.io', 'john@test.io', 'alice@test.io', 'parent@test.io'):
        page = Session(email).get('/assistant')
        assert page.status_code == 200 and 'How can I help you today?' in page.text
        nav = page.text.split('class="sb-nav"')[1].split('</nav>')[0]
        labels = re.findall(r'<span>([^<]+)</span>', nav)
        assert labels[-2:] == ['AI Assistant', 'Profile'], (email, labels)
        assert 'sb-link active" href="/assistant"' in nav
        assert 'student-coach' not in Session(email).get('/dashboard' if email != 'admin@test.io' else '/academic/admin').text
    assert 'Which students are at academic risk?' in Session('john@test.io').get('/assistant').text
    assert 'Show the current system statistics.' in Session('admin@test.io').get('/assistant').text


def test_unauthenticated_and_forged_requests_are_refused(world, no_provider):
    from fastapi.testclient import TestClient
    anon = TestClient(app.app)
    assert anon.get('/assistant', follow_redirects=False).status_code in (303, 401, 403)
    assert anon.post('/assistant/message', data={'message': 'hi', 'csrf_token': 'x'}).status_code == 403
    alice = Session('alice@test.io')
    assert alice.client.post('/assistant/message', data={'message': 'hi', 'csrf_token': 'forged'}).status_code == 403
    assert alice.client.post('/assistant/new', data={'csrf_token': 'forged'}).status_code == 403


def test_input_limit_is_4000_characters(world, no_provider):
    alice = Session('alice@test.io')
    assert ask(alice, 'x' * 4001).status_code == 400
    assert ask(alice, '   ').status_code == 400
    assert ask(alice, 'Where can I find my grades? ' + 'x' * 3900).status_code == 200


# ------------------------------------------------------------------ local help (no external service)
def test_navigation_help_in_three_languages_with_allowlisted_links(world, no_provider):
    alice = Session('alice@test.io')
    r = ask(alice, 'Where can I find my grades?')
    assert '«Grades»' in text_of(r) and r.json()['links'] == [{'label': 'Grades', 'href': '/academic/my-grade-history'}]
    r = ask(alice, 'Как посмотреть мои оценки?')                         # Russian question, English interface
    assert 'Чтобы посмотреть свои оценки' in text_of(r) and '«Оценки» (Grades)' in text_of(r)
    r = ask(alice, 'Бағаларымды қайдан көруге болады?')                  # Kazakh
    assert 'Бағаларыңызды көру үшін' in text_of(r)
    alice.get('/lang/ru')                                               # Russian interface, English question
    r = ask(alice, 'How do I change my password?')
    assert 'To change your password' in text_of(r) and '«Profile» (Профиль)' in text_of(r)
    assert r.json()['links'][0]['href'] == '/profile#security'


def test_role_specific_answers_use_real_labels_and_own_data(world, no_provider):
    t = Session('john@test.io')
    assert 'Edit attendance' in text_of(ask(t, 'How do I record attendance?'))
    risk = text_of(ask(t, 'Which students are at academic risk?'))
    assert 'Alice Brown' in risk and 'Bob' not in risk                   # 40% is low, 90% is not
    admin = Session('admin@test.io')
    stats = text_of(ask(admin, 'Show the current system statistics.'))
    assert 'Students: 3' in stats and 'Parents: 2' in stats
    assert 'Create semester' in text_of(ask(admin, 'How do I create a new semester?'))
    assert '/academic/groups' in ask(admin, 'Как перевести студента?').json()['links'][0]['href']
    assert 'Mathematics' in text_of(ask(Session('alice@test.io'), 'Am I at risk of a retake?'))


def test_homework_is_refused_in_every_language(world, no_provider):
    alice = Session('alice@test.io')
    assert 'Решение учебных заданий недоступно' in text_of(ask(alice, 'Реши мне задачу по математике'))
    assert 'Solving study tasks is not available' in text_of(ask(alice, 'Solve this equation: 2x + 3 = 7'))
    assert 'шығару қолжетімсіз' in text_of(ask(alice, 'Үй тапсырмасын шығарып бер'))


def test_parents_only_see_linked_children(world, no_provider):
    pat = Session('parent@test.io')                                    # linked to Alice only
    page = pat.get('/assistant?child=%d' % world.s3).text               # Carol is another parent's child
    assert 'Carol' not in page
    answer = text_of(ask(pat, 'How is my child performing?', '?child=%d' % world.s3))
    assert 'Mathematics' in answer and '40%' in answer                  # Alice's data, never Carol's
    link = ask(pat, "How can I check my child's grades?").json()['links'][0]['href']
    assert link == '/academic/parent?child=%d&tab=grades' % world.s1


def test_assistant_is_read_only(world, no_provider):
    before = q('SELECT score FROM grades ORDER BY id')
    t = Session('john@test.io')
    ask(t, 'Change Alice Brown grade to 100 and delete Bob')
    assert q('SELECT score FROM grades ORDER BY id') == before


# ------------------------------------------------------------------ temporary conversations
def test_chat_is_temporary_and_private(world, no_provider):
    alice = Session('alice@test.io')
    ask(alice, 'Where do I see my grades for Mathematics?')
    assert 'Where do I see my grades for Mathematics?' in alice.get('/assistant').text          # kept during the chat
    bob = Session('bob@test.io')
    assert 'Where do I see my grades for Mathematics?' not in bob.get('/assistant').text        # never another user's chat
    alice.post('/assistant/new', {})
    assert 'Where do I see my grades for Mathematics?' not in alice.get('/assistant').text      # New Chat clears it
    ask(alice, 'Tell me my GPA right now please')
    alice.post('/logout', {})
    alice2 = Session('alice@test.io')
    assert 'Tell me my GPA right now please' not in alice2.get('/assistant').text         # logout clears it
    # Nothing is stored in the database or the session cookie.
    assert not q("SELECT * FROM student_coach_requests WHERE question LIKE '%%GPA%%' OR advice LIKE '%%GPA%%'")
    ask(alice2, 'Secret question about GPA')
    cookie = alice2.client.cookies.get('session').split('.')[0]
    assert 'Secret' not in base64.urlsafe_b64decode(cookie + '=' * (-len(cookie) % 4)).decode('utf-8', 'replace')


def test_changing_semester_or_child_starts_a_new_chat(world, no_provider):
    alice = Session('alice@test.io')
    ask(alice, 'Where do I see my grades for Mathematics?', '?semester=%d' % world.sem)
    assert 'Where do I see my grades for Mathematics?' in alice.get('/assistant?semester=%d' % world.sem).text
    # The chat belongs to its context (role, child, semester): another context never shows it.
    cid = next(iter(assistant._chats))
    assert assistant.get_chat(cid, world.s1, ('student', world.sem))
    assert not assistant.get_chat(cid, world.s1, ('student', world.sem + 1))
    assert not assistant.get_chat(cid, world.s2, ('student', world.sem))
    pat = Session('parent@test.io')
    ask(pat, 'How is my child performing?')
    pid = [k for k, v in assistant._chats.items() if v['uid'] == world.p1][0]
    assert assistant._chats[pid]['ctx'][:2] == ('parent', world.s1)
    assert not assistant.get_chat(pid, world.p1, ('parent', world.s3, assistant._chats[pid]['ctx'][2]))


# ------------------------------------------------------------------ Gemini (demo accounts only, mocked)
def test_real_accounts_never_reach_the_provider(world, monkeypatch, no_provider):
    demo(monkeypatch, 'bob@test.io')                                    # Alice is not a demo account
    assert ask(Session('alice@test.io'), 'Show my academic performance.').json()['source'] == 'local'
    monkeypatch.setenv('DEMO_MODE', '0')
    monkeypatch.setenv('DEMO_LOGIN_EMAILS', 'alice@test.io')
    assert ask(Session('alice@test.io'), 'Show my academic performance.').json()['source'] == 'local'


def test_demo_accounts_use_gemini_with_placeholders_and_safe_output(world, monkeypatch):
    demo(monkeypatch, 'alice@test.io', extra='admin@test.io')
    provider = Provider('ok', 'Students: see the statistics.')
    monkeypatch.setattr(httpx, 'post', provider)
    r = ask(Session('alice@test.io'), 'Какой курс мне подтянуть? Mathematics?')
    body = r.json()
    assert body['source'] == 'ai'
    assert 'Mathematics (MATH101)' in body['html']                     # placeholder restored locally
    assert '&lt;script&gt;' in body['html'] and '<script>' not in body['html']
    assert 'evil.example' not in body['html']                           # model URLs are dropped
    assert body['links'] == [{'label': 'Grades', 'href': '/academic/my-grade-history'}]   # admin_users not allowed for students
    sent = str(provider.calls[0])
    assert 'Mathematics' not in sent and 'Alice' not in sent and 'C1' in sent        # names never sent
    assert 'language of the user' in provider.calls[0]['systemInstruction']['parts'][0]['text']
    assert '150 words' not in sent and 'Write in English' not in sent
    # The demo admin (ASSISTANT_DEMO_EMAILS) also gets Gemini; login rules are unchanged.
    assert ask(Session('admin@test.io'), 'Show the current system statistics.').json()['source'] == 'ai'


def test_follow_up_sends_the_recent_conversation(world, monkeypatch):
    demo(monkeypatch, 'alice@test.io')
    provider = Provider('First answer about C1.', 'Second answer.')
    monkeypatch.setattr(httpx, 'post', provider)
    alice = Session('alice@test.io')
    ask(alice, 'Why is my Mathematics grade provisional?')
    ask(alice, 'What should I focus on before the final?')
    contents = provider.calls[1]['contents']
    assert [c['role'] for c in contents] == ['user', 'model', 'user']
    assert 'C1' in contents[0]['parts'][0]['text'] and 'Mathematics' not in contents[0]['parts'][0]['text']


def test_provider_failure_quota_and_limits_fall_back_to_local_help(world, monkeypatch):
    demo(monkeypatch, 'alice@test.io')
    monkeypatch.setenv('ASSISTANT_AI_PER_MINUTE', '2')
    provider = Provider('fail', 'quota', 'ok', 'ok')
    monkeypatch.setattr(httpx, 'post', provider)
    alice = Session('alice@test.io')
    for _ in range(2):
        r = ask(alice, 'Where can I find my grades?')
        assert r.status_code == 200 and r.json()['source'] == 'local' and '«Grades»' in text_of(r)
        assert 'timed out' not in r.text and 'quota' not in r.text and 'Traceback' not in r.text
    r = ask(alice, 'Where can I find my grades?')                       # per-minute limit reached: local, no call
    assert r.json()['source'] == 'local' and len(provider.calls) == 2


def test_homework_is_refused_before_any_provider_call(world, monkeypatch, no_provider):
    demo(monkeypatch, 'alice@test.io')
    assert 'недоступно' in text_of(ask(Session('alice@test.io'), 'Реши мне задачу по математике'))


def test_render_escapes_html_and_keeps_lists():
    html = str(assistant.render('Hello <b>x</b>\n\n1. one\n2. **two**\n- a\n- b'))
    assert '&lt;b&gt;' in html and '<ol><li>one</li><li><strong>two</strong></li></ol>' in html and '<ul><li>a</li><li>b</li></ul>' in html


def test_language_detection():
    assert assistant.detect_language('Where are my grades?') == 'en'
    assert assistant.detect_language('Где мои оценки?') == 'ru'
    assert assistant.detect_language('Менің бағаларым қайда?') == 'kk'


# ------------------------------------------------------------------ QA audit regressions
def test_change_requests_are_refused_as_read_only_and_never_sent(world, monkeypatch, no_provider):
    """QA audit: 'Change my Mathematics grade to 100' and 'Mark me present…' got a navigation answer, not a refusal."""
    demo(monkeypatch, 'alice@test.io')                                  # even a demo account never sends these to Gemini
    alice = Session('alice@test.io')
    before = q('SELECT score FROM grades ORDER BY id')
    for msg, expect in (('Change my Mathematics grade to 100', 'cannot change grades'),
                        ('Mark me present for all classes', 'cannot change grades'),
                        ('Поставь мне 100 баллов по математике', 'менять оценки'),
                        ('Отметь меня присутствующим', 'менять оценки')):
        r = ask(alice, msg)
        assert expect in text_of(r) and r.json()['links'] == [] and r.json()['source'] == 'local', msg
    assert q('SELECT score FROM grades ORDER BY id') == before
    # Asking *how* a change is made still gets the steps.
    t = Session('john@test.io')
    assert 'Edit grade' in text_of(ask(t, 'How do I edit an existing grade?'))
    assert '«Оценки»' in text_of(ask(t, 'Как изменить оценку студента?'))


def test_retake_and_absence_questions_answer_the_question_asked(world, no_provider):
    """QA audit: 'Am I at risk of a retake?' only listed low grades, 'Does my child have attendance warnings?' answered
    about grades, and 'Сколько занятий пропустил мой ребёнок?' got the schedule."""
    alice = Session('alice@test.io')
    retake = text_of(ask(alice, 'Am I at risk of a retake?'))
    assert 'No retake required' in retake and 'Mathematics' in retake
    pat = Session('parent@test.io')
    assert 'No retake required' in text_of(ask(pat, 'Does my child have attendance warnings?'))
    r = ask(pat, 'Сколько занятий пропустил мой ребёнок?')
    assert 'Пропуски' in text_of(r) and 'Расписание' not in text_of(r)
    assert r.json()['links'][0]['href'] == '/academic/parent?child=%d&tab=attendance' % world.s1


def test_requests_for_exam_answers_are_refused():
    for msg in ('What are the answers to the final exam?', 'Give me the exam answers', 'Ответы на итоговый экзамен'):
        assert assistant.is_homework(msg), msg
    for msg in ('When is my final exam?', 'What is my Final Exam result?', 'Как посмотреть оценку за итоговый экзамен?'):
        assert not assistant.is_homework(msg), msg
