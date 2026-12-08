"""Gemini response handling of the student AI study assistant. No database and no real request (httpx.post is faked)."""
import httpx
import pytest

import student_coach

pytestmark = pytest.mark.nodb

SUMMARY = [{'course_number': 1, 'grade_percent': 40.0}]


def reply(status=200, **body):
    def post(url, *, headers, json, timeout):
        return httpx.Response(status, request=httpx.Request('POST', url), json=body)
    return post


def candidate(parts, finish='STOP'):
    return {'candidates': [{'content': {'role': 'model', 'parts': parts}, 'finishReason': finish}]}


def test_api_key_is_read_from_gemini_api_key(monkeypatch):
    monkeypatch.setenv('GEMINI_API_KEY', '  k-123  ')
    monkeypatch.setenv('OPENAI_API_KEY', 'old')
    assert student_coach.api_key() == 'k-123'
    monkeypatch.delenv('GEMINI_API_KEY')
    assert student_coach.api_key() == ''


def test_text_parts_are_joined_and_thought_parts_skipped(monkeypatch):
    monkeypatch.setattr(httpx, 'post', reply(**candidate([
        {'text': 'internal reasoning', 'thought': True}, {'text': 'Course 1: revise.'}, {'text': 'Plan weekly.'}])))
    assert student_coach.generate_advice(SUMMARY, 'en', 'k') == 'Course 1: revise.\nPlan weekly.'


def test_russian_is_requested_for_the_russian_interface(monkeypatch):
    bodies = []

    def post(url, *, headers, json, timeout):
        bodies.append(json)
        return reply(**candidate([{'text': 'Курс 1: повторите.'}]))(url, headers=headers, json=json, timeout=timeout)

    monkeypatch.setattr(httpx, 'post', post)
    assert student_coach.generate_advice(SUMMARY, 'ru', 'k') == 'Курс 1: повторите.'
    assert 'Write in Russian' in bodies[0]['systemInstruction']['parts'][0]['text']
    assert bodies[0]['generationConfig']['maxOutputTokens'] > 0


@pytest.mark.parametrize('body', [
    {'promptFeedback': {'blockReason': 'SAFETY'}},                     # blocked prompt: no candidates
    candidate([{'text': 'Course 1: rev'}], finish='MAX_TOKENS'),      # cut off
    candidate([{'text': 'x'}], finish='SAFETY'),
    candidate([{'text': '   '}]),                                      # empty answer
    candidate([{'text': 'only thoughts', 'thought': True}]),
    candidate([]),
    {'candidates': [{'finishReason': 'STOP'}]},                        # no content
    {},
])
def test_unusable_answers_raise_coach_unavailable(monkeypatch, body):
    monkeypatch.setattr(httpx, 'post', reply(**body))
    with pytest.raises(student_coach.CoachUnavailable):
        student_coach.generate_advice(SUMMARY, 'en', 'k')


@pytest.mark.parametrize('status', [400, 403, 429, 500, 503])
def test_http_errors_including_the_free_tier_limit_raise_coach_unavailable(monkeypatch, status):
    monkeypatch.setattr(httpx, 'post', reply(status, error={'code': status, 'status': 'RESOURCE_EXHAUSTED'}))
    with pytest.raises(student_coach.CoachUnavailable):
        student_coach.generate_advice(SUMMARY, 'en', 'k')


def test_network_errors_and_invalid_json_raise_coach_unavailable(monkeypatch):
    def timeout(*args, **kwargs):
        raise httpx.ConnectTimeout('down')
    monkeypatch.setattr(httpx, 'post', timeout)
    with pytest.raises(student_coach.CoachUnavailable):
        student_coach.generate_advice(SUMMARY, 'en', 'k')

    def not_json(url, *, headers, json, timeout):
        return httpx.Response(200, request=httpx.Request('POST', url), text='<html>')
    monkeypatch.setattr(httpx, 'post', not_json)
    with pytest.raises(student_coach.CoachUnavailable):
        student_coach.generate_advice(SUMMARY, 'en', 'k')


@pytest.mark.parametrize('value, expected', [
    ('', 'gemini-3.5-flash-lite'),
    ('gemini-3.1-flash-lite', 'gemini-3.1-flash-lite'),
    ('../../v1/files', 'gemini-3.5-flash-lite'),          # never lets the setting change the request path
    ('gemini?key=x', 'gemini-3.5-flash-lite'),
])
def test_model_setting(monkeypatch, value, expected):
    monkeypatch.setenv('SMARTTRACK_AI_MODEL', value)
    urls = []

    def post(url, *, headers, json, timeout):
        urls.append(url)
        return reply(**candidate([{'text': 'ok'}]))(url, headers=headers, json=json, timeout=timeout)

    monkeypatch.setattr(httpx, 'post', post)
    student_coach.generate_advice(SUMMARY, 'en', 'k')
    assert urls == ['https://generativelanguage.googleapis.com/v1beta/models/%s:generateContent' % expected]


def test_course_titles_in_questions_become_course_numbers():
    titles = ['Mathematics', 'Applied Mathematics', 'C++']
    assert student_coach.anonymise('mathematics vs APPLIED MATHEMATICS and C++?', titles) == \
        'course 1 vs course 2 and course 3?'
    assert student_coach.anonymise('Mathematical logic', titles) == 'Mathematical logic'


def test_chat_reply_limits_question_and_history(monkeypatch):
    bodies = []

    def post(url, *, headers, json, timeout):
        bodies.append(json)
        return reply(**candidate([{'text': 'ok'}]))(url, headers=headers, json=json, timeout=timeout)

    monkeypatch.setattr(httpx, 'post', post)
    history = [('Q%d' % n, 'A%d ' % n + 'y' * 5000) for n in range(1, 6)]
    assert student_coach.chat_reply(SUMMARY, ['Mathematics'], history, 'z' * 900, 'en', 'k') == 'ok'
    contents = bodies[0]['contents']
    assert [m['role'] for m in contents] == ['user', 'model'] * 3 + ['user']
    assert contents[0]['parts'][0]['text'] == 'Q3'
    assert all(len(m['parts'][0]['text']) <= student_coach.HISTORY_TEXT_MAX for m in contents[:-1])
    assert len(contents[-1]['parts'][0]['text']) == student_coach.QUESTION_MAX_CHARS
    assert '"course_number": 1' in bodies[0]['systemInstruction']['parts'][0]['text']
