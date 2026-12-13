"""EN/RU localization tests: catalogs, plural rules, dates, the language switch, every role's pages,
messages, statuses, reports, and that stored data (names, codes, grades, audit rows) is never translated.

Database tests run only against SMARTTRACK_TEST_DATABASE_URL (name must contain "test"); see tests/helpers.py.
"""
import io
import json
import re
import string
import sys
from datetime import date, datetime
from html import unescape
from pathlib import Path

import pytest

import app
import i18n
from helpers import check_safe_test_database, drop_all_tables, truncate_all, make_user, q, q1, Session, ids, TEST_DB
from test_us13_21 import W, ok, day

ROOT = Path(app.ROOT)
sys.path.insert(0, str(ROOT / 'tools'))
import i18n_extract  # noqa: E402

RU = json.loads((ROOT / 'locales/ru.json').read_text(encoding='utf-8'))
EN = json.loads((ROOT / 'locales/en.json').read_text(encoding='utf-8'))
CYRILLIC = re.compile('[А-Яа-яЁё]')


def fields(text):
    return {f for _, f, _, _ in string.Formatter().parse(text) if f}


# ======================================================================= catalogs (no database)
def test_every_message_in_code_and_templates_has_a_russian_translation():
    keys = i18n_extract.catalog_keys()
    missing = sorted(k for k in keys if not k.startswith('@') and k not in RU)
    assert not missing, missing[:40]
    for key in (k[len('@plural:'):] for k in keys if k.startswith('@plural:')):
        assert isinstance(RU[key], list) and len(RU[key]) == 3, key


def test_dynamic_labels_are_translated():
    with i18n.use_language('ru'):
        for code in i18n.ROLE_LABELS:
            assert CYRILLIC.search(i18n.role_label(code)), code
        for code in i18n.AUDIT_AREAS:
            assert CYRILLIC.search(i18n.audit_area(code)), code
        for code in i18n.ACTION_LABELS:
            assert CYRILLIC.search(i18n.action_label(code)), code
        for code in ('approved', 'archived', 'blocked', 'closed', 'current', 'draft', 'pending', 'rejected', 'verified',
                     'active', 'open', 'pending_approval', 'pending_email', 'unverified'):
            assert CYRILLIC.search(i18n.status_label(code)), code
        for kind in ('Assignment', 'Exam'):
            assert CYRILLIC.search(i18n._c('assessment kind', kind)), kind
        for status in ('Present', 'Absent', 'Excused'):
            assert CYRILLIC.search(i18n._c('attendance', status)), status
        from schedule import CLASS_TYPES, PATTERNS
        for code in CLASS_TYPES:
            assert CYRILLIC.search(app._class_type_label(code)), code
        for label in PATTERNS.values():
            assert CYRILLIC.search(i18n._(label)), label


def test_catalog_entries_are_well_formed():
    for key, value in RU.items():
        if key.startswith('@'):
            continue
        message = key.split('|', 1)[1] if '|' in key and not key.startswith('{') else key
        forms = value if isinstance(value, list) else [value]
        assert all(isinstance(f, str) and f.strip() for f in forms), key
        for form in forms:
            assert fields(form) <= fields(message) | {'n'}, (key, form)
    assert all(k.startswith('@') or v == k.split('|', 1)[1] for k, v in EN.items()), 'en.json holds identities only'


def test_mandatory_terminology():
    expected = {
        'Administration': 'Администрирование', 'Teaching': 'Преподавание', 'Study': 'Обучение', 'Family': 'Семья',
        'Overview': 'Обзор', 'Courses': 'Курсы', 'My Courses': 'Мои курсы', 'Subject': 'Предмет', 'Groups': 'Группы',
        'Semesters': 'Семестры', 'Schedule': 'Расписание', 'Timetable': 'Расписание занятий',
        'Teachers': 'Преподаватели', 'Students': 'Студенты', 'Parents': 'Родители', 'Assessments': 'Оценочные задания',
        'Gradebook': 'Журнал оценок', 'Grades': 'Оценки', 'Attendance': 'Посещаемость', 'Absence': 'Пропуски',
        'Retakes': 'Повторное прохождение', 'Reports': 'Отчёты', 'Users': 'Пользователи', 'Activity log': 'Журнал действий',
        'Class Comparison': 'Сравнение групп', 'Child Performance': 'Успеваемость ребёнка', 'Profile': 'Профиль',
        'Pre-Final': 'Текущая успеваемость', 'Final Exam': 'Итоговый экзамен', 'Retake required': 'Требуется повторное прохождение',
        'Save': 'Сохранить', 'Cancel': 'Отмена', 'Confirm': 'Подтвердить', 'Delete': 'Удалить', 'Edit': 'Редактировать',
        'Apply': 'Применить', 'Search': 'Поиск', 'Log out': 'Выйти',
    }
    for en, ru in expected.items():
        assert RU.get(en) == ru, (en, RU.get(en))
    with i18n.use_language('ru'):
        assert [i18n._c('attendance', s) for s in ('Present', 'Absent', 'Excused')] == \
               ['Присутствовал', 'Отсутствовал', 'Уважительная причина']
        assert [i18n.status_label(s) for s in ('approved', 'verified', 'pending', 'archived')] == \
               ['Одобрено', 'Подтверждено', 'Ожидает рассмотрения', 'В архиве']


def test_russian_plural_rules():
    assert [i18n.plural_index('ru', n) for n in (1, 2, 4, 5, 11, 12, 14, 21, 22, 25, 101, 111)] == \
           [0, 1, 1, 2, 2, 2, 2, 0, 1, 2, 0, 2]
    assert i18n.plural_index('ru', 1.5) == 1
    with i18n.use_language('ru'):
        out = [i18n._n('{n} student', '{n} students', n) for n in (1, 2, 5, 21)]
    assert out == ['1 студент', '2 студента', '5 студентов', '21 студент']
    with i18n.use_language('en'):
        assert [i18n._n('{n} student', '{n} students', n) for n in (1, 2)] == ['1 student', '2 students']


def test_missing_translation_falls_back_to_english_and_interpolates_safely():
    with i18n.use_language('ru'):
        assert i18n._('A message nobody translated, {name}', name='Demo') == 'A message nobody translated, Demo'
        assert i18n._('Hello {missing}') == 'Hello {missing}'          # no KeyError on an absent value
        assert i18n._c('nonexistent context', 'Open') == i18n._('Open')   # unknown context: plain translation
        assert i18n._c('nonexistent context', 'Zzz untranslated') == 'Zzz untranslated'
        assert i18n._n('{n} widget', '{n} widgets', 3) == '3 widgets'
    assert i18n.normalize('de') == 'en' and i18n.normalize('ru') == 'ru'


def test_dates_and_weekdays():
    d = date(2026, 9, 7)  # a Monday
    with i18n.use_language('ru'):
        assert i18n.weekday_name(0) == 'Понедельник' and i18n.weekday_name(0, short=True) == 'Пн'
        assert i18n.format_date(d, '%a %d %b %Y') == 'Пн 7 сен 2026'
        assert i18n.format_date(d, '%d %B %Y') == '7 сентября 2026'
        assert i18n.format_date(datetime(2026, 9, 7, 9, 5), '%d %b %Y %H:%M') == '7 сен 2026 09:05'
    with i18n.use_language('en'):
        assert i18n.format_date(d, '%a %d %b %Y') == 'Mon 07 Sep 2026'
    import schedule
    assert schedule.fmt_day(d, 'en') == 'Mon 07 Sep 2026'      # audit details stay English


def test_stored_system_text_is_translated_only_for_display():
    with i18n.use_language('ru'):
        assert i18n.stored_text('initial assignment') != 'initial assignment'
        assert i18n.stored_text('Moved after a conflict') == 'Moved after a conflict'   # user-entered: untouched
        out = i18n.revision_text('Name: Quiz → Quiz 2; Category: Pre-Final → Final Exam')
        assert 'Quiz → Quiz 2' in out and 'Итоговый экзамен' in out and 'Name' not in out


def test_no_language_ternaries_left_in_templates():
    for f in (ROOT / 'templates').glob('*.html'):
        # Only the EN/RU switch itself may look at the language (to mark the active option).
        for m in re.finditer(r"lang\s*==\s*'ru'", f.read_text()):
            line = f.read_text()[max(0, m.start() - 80):m.end() + 80]
            assert "'on'" in line or 'aria-current' in line, (f.name, line)



def test_no_english_words_glued_into_templates_outside_the_translator():
    """QA audit: '…% remaining' and a disabled '40% (fixed)' field stayed English on Russian pages."""
    for f in (ROOT / 'templates').glob('*.html'):
        text = f.read_text()
        # Concatenated literals may only be URL pieces ('?tab=…', '&mode=…', '#register').
        for m in re.finditer(r"~\s*'([^'\n{}]*)'", text):
            assert not re.search(r'[A-Za-z]{3,}', m.group(1)) or m.group(1)[:1] in '?&#/', (f.name, m.group(0))
        for m in re.finditer(r'<input[^>]*\bvalue="([^"{]*[A-Za-z]{3,}[^"{]*)"[^>]*\bdisabled', text):
            raise AssertionError((f.name, m.group(0)))

# ======================================================================= database-backed checks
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
def clean(request, database):
    if 'world' not in request.fixturenames:
        truncate_all()
    yield


@pytest.fixture(scope='module')
def world(database):
    truncate_all()
    w = W()
    aid = w.assessment('Demo Midterm', '100', weight='60')
    ok(w.grade(aid, {w.s1: '72.5', w.s2: '88'}))
    ok(w.attend({w.s1: 'present', w.s2: 'absent'}, day(2)))
    w.aid = aid
    w.student, w.parent = Session('alice@test.io'), Session('parent@test.io')
    w.sessions = {'admin': w.admin, 'teacher': w.t, 'student': w.student, 'parent': w.parent}
    yield w


def ru(session):
    r = session.client.get('/lang/ru?next=/dashboard', follow_redirects=False)
    assert r.status_code == 303
    return session


def en(session):
    session.client.get('/lang/en?next=/dashboard', follow_redirects=False)
    return session


def text_of(html):
    html = re.sub(r'<script.*?</script>|<style.*?</style>', ' ', html, flags=re.S)
    return unescape(re.sub(r'<[^>]+>', ' ', html))


PAGES = {
    'admin': ['/academic/admin', '/academic/courses', '/academic/courses?tab=subjects', '/academic/courses?tab=archived',
              '/academic/groups', '/academic/semesters', '/academic/schedule', '/academic/schedule/{off}',
              '/academic/retakes', '/academic/teachers', '/academic/assessments', '/academic/assessment/{aid}',
              '/academic/offering/{off}', '/academic/reports', '/admin/users', '/admin/users/{s3}/delete',
              '/admin/activity', '/profile'],
    'teacher': ['/dashboard', '/academic', '/academic/offering/{off}', '/academic/offering/{off}?tab=gradebook',
                '/academic/offering/{off}?tab=attendance', '/academic/assessment/{aid}', '/academic/teacher/assessments',
                '/academic/teacher/gradebook', '/academic/teacher/attendance', '/academic/reports',
                '/academic/teacher/compare', '/academic/my-schedule', '/profile'],
    'student': ['/dashboard', '/academic', '/academic/offering/{off}', '/academic/my-grade-history',
                '/academic/my-attendance', '/academic/my-group', '/academic/join', '/academic/my-schedule', '/profile'],
    'parent': ['/dashboard', '/academic/parent', '/academic/parent/{s1}', '/academic/parent/{s1}?tab=attendance',
               '/academic/my-schedule', '/profile'],
}
NAV_RU = {
    'admin': ['Обзор', 'Курсы', 'Группы', 'Семестры', 'Расписание', 'Преподаватели', 'Оценочные задания', 'Отчёты',
              'Пользователи', 'Журнал действий'],
    'teacher': ['Обзор', 'Мои курсы', 'Расписание', 'Отчёты', 'Сравнение групп', 'Профиль'],
    'student': ['Обзор', 'Мои курсы', 'Расписание', 'Оценки', 'Посещаемость', 'Профиль'],
    'parent': ['Обзор', 'Успеваемость ребёнка', 'Расписание', 'Профиль'],
}
# English interface words that must not survive on a Russian page (stored data never contains them here).
ENGLISH_UI = re.compile(r'\b(Overview|Courses|Schedule|Gradebook|Assessments|Attendance|Reports|Profile|Log out|Save|Cancel|'
                        r'Students|Teachers|Semesters|Groups|Search|Edit|Delete|Present|Absent|Excused|Status|Actions)\b')


@pytest.mark.parametrize('role', ['admin', 'teacher', 'student', 'parent'])
def test_every_role_page_renders_in_russian_and_english(world, role):
    s = world.sessions[role]
    try:
        ru(s)
        for path in PAGES[role]:
            path = path.format(off=world.off, aid=world.aid, s1=world.s1, s3=world.s3)
            r = s.get(path)
            assert r.status_code == 200, (path, r.status_code)
            assert '<html lang="ru"' in r.text, path
            body = text_of(r.text)
            leftover = set(ENGLISH_UI.findall(body))
            assert not leftover, (path, leftover)
        nav = text_of(s.get(PAGES[role][0]).text)
        for label in NAV_RU[role]:
            assert label in nav, (role, label)
        en(s)
        r = s.get(PAGES[role][0])
        assert '<html lang="en"' in r.text and 'Overview' in text_of(r.text)
        assert not CYRILLIC.search(text_of(r.text).replace('Русский', '').replace('RU', ''))
    finally:
        en(s)


def test_stored_data_is_never_translated(world):
    s = ru(world.t)
    try:
        page = text_of(s.get('/academic/offering/%d' % world.off).text + s.get('/academic/teacher/gradebook').text)
        for value in ('Mathematics', 'MATH101', 'SE-2401', 'Alice Brown', "Bob Green", 'Demo Midterm'):
            assert value in page, value
        grades = text_of(ru(world.student).get('/academic/my-grade-history').text + world.student.get('/dashboard').text)
        assert 'Demo Midterm' in grades and 'MATH101' in grades and 'GPA' in grades
        assert re.search(r'\b(A|A-|B\+|B|B-|C\+|C|C-|D\+|D|FX|F)\b', grades)
    finally:
        en(world.t), en(world.student)
    assert q1('SELECT name FROM subjects WHERE code=%s', ('MATH101',))['name'] == 'Mathematics'
    assert q1("SELECT title FROM assessments WHERE id=%s", (world.aid,))['title'] == 'Demo Midterm'


def test_language_switch_keeps_page_query_and_session():
    make_user('alice@test.io', 'student', 'Alice Brown')
    s = Session('alice@test.io')
    nxt = '/academic/my-grade-history?semester=3&course=7&tab=history'
    r = s.client.get('/lang/ru', params={'next': nxt}, follow_redirects=False)
    assert r.status_code == 303 and r.headers['location'] == nxt
    page = s.get('/profile')
    assert page.status_code == 200 and '<html lang="ru"' in page.text         # still signed in, language persists
    # Without ?next the same-site referer is used; a foreign referer is ignored.
    r = s.client.get('/lang/en', headers={'referer': 'http://testserver/academic/schedule?week=2'}, follow_redirects=False)
    assert r.headers['location'] == '/academic/schedule?week=2'
    r = s.client.get('/lang/en', headers={'referer': 'https://evil.example/x'}, follow_redirects=False)
    assert r.headers['location'] == '/'
    for bad in ('//evil.example/x', 'https://evil.example/', '/\\evil.example', 'javascript:alert(1)', '/lang/ru'):
        r = s.client.get('/lang/ru', params={'next': bad}, follow_redirects=False)
        assert r.status_code == 303 and r.headers['location'] == '/', bad
    assert s.client.get('/lang/de', follow_redirects=False).status_code == 404
    # The switch link on a page carries the current path and query.
    html = s.get('/academic/my-attendance?semester=0').text
    assert '/lang/en?next=%2Facademic%2Fmy-attendance%3Fsemester%3D0' in html


def test_language_survives_logout_and_login_pages_follow_it():
    make_user('alice@test.io', 'student', 'Alice Brown')
    s = ru(Session('alice@test.io'))
    s.post('/logout', referer='/dashboard')
    login = s.client.get('/login')
    assert '<html lang="ru"' in login.text and CYRILLIC.search(text_of(login.text))
    # Anonymous visitor: Russian login page; protected page redirects to login without losing the language
    from fastapi.testclient import TestClient
    c = TestClient(app.app)
    c.get('/lang/ru?next=/login')
    assert '<html lang="ru"' in c.get('/login').text


def test_validation_and_notice_messages_follow_the_language():
    w = W()
    ru(w.admin)
    st, loc, err, notice = w.admin.submit('/academic/subject', {'code': 'MATH101', 'name': 'Other'}, referer='/academic/courses')
    assert err and CYRILLIC.search(err) and 'MATH101' in err
    st, loc, err, notice = w.admin.submit('/academic/subject', {'code': 'PHYS1', 'name': 'Demo Physics'})
    assert notice and CYRILLIC.search(notice) and not err
    en(w.admin)
    st, loc, err, notice = w.admin.submit('/academic/subject', {'code': 'MATH101', 'name': 'Other'}, referer='/academic/courses')
    assert 'already exists' in err
    # Teacher grade entry: notices and validation in Russian; stored values unchanged
    aid = w.assessment('Quiz', '10')
    ru(w.t)
    st, loc, err, notice = w.grade(aid, {w.s1: '11'})
    assert err and CYRILLIC.search(err)
    st, loc, err, notice = w.grade(aid, {w.s1: '7.5'})
    assert notice and CYRILLIC.search(notice)
    assert float(q1('SELECT score FROM grades WHERE assessment_id=%s', (aid,))['score']) == 7.5
    en(w.t)


def test_attendance_statuses_confirm_dialogs_and_counters_in_russian():
    w = W()
    ok(w.attend({w.s1: 'present', w.s2: 'excused'}, day(1)))
    s = ru(Session('alice@test.io'))
    att = text_of(s.get('/academic/my-attendance').text)
    assert 'Присутствовал' in att and 'Present' not in att
    t = ru(w.t)
    home = text_of(t.get('/academic').text)
    assert '2 студента' in home
    pages = ''.join(ru(w.admin).get(p).text for p in ('/admin/users', '/academic/courses', '/academic/semesters'))
    confirms = re.findall(r'data-confirm="([^"]+)"', pages)
    assert confirms and all(CYRILLIC.search(unescape(c)) for c in confirms)
    assert {r['status'] for r in q('SELECT status FROM attendance_records')} == {'present', 'excused'}  # codes unchanged


def test_activity_log_is_labelled_at_display_without_touching_stored_rows():
    w = W()
    before = q('SELECT id, action, details FROM audit ORDER BY id')
    page = text_of(ru(w.admin).get('/admin/activity').text)
    with i18n.use_language('ru'):
        assert i18n.action_label('subject.created') in page
    assert 'subject.created' not in page or i18n.action_label('subject.created') in page
    assert q('SELECT id, action, details FROM audit ORDER BY id') == before    # display only; nothing rewritten


def test_schedule_editor_uses_localized_weekdays_and_class_types():
    w = W()
    html = text_of(ru(w.admin).get('/academic/schedule/%d' % w.off).text)
    assert 'Понедельник' in html and 'Monday' not in html


def test_error_pages_follow_the_language():
    from fastapi.testclient import TestClient
    c = TestClient(app.app)
    c.get('/lang/ru?next=/login')
    r = c.get('/academic/no-such-page', headers={'accept': 'text/html'})
    assert r.status_code == 404 and CYRILLIC.search(text_of(r.text))


def _xlsx(content):
    import openpyxl
    return openpyxl.load_workbook(io.BytesIO(content))


def test_reports_in_both_languages_keep_values_and_numbers():
    w = W()
    aid = w.assessment('Demo Midterm', '100', weight='60')
    ok(w.grade(aid, {w.s1: '72.5', w.s2: '88'}))
    ok(w.attend({w.s1: 'present', w.s2: 'absent'}, day(2)))
    url = '/academic/reports/download?scope=group&group_id=%d&student_id=0&semester=%d&format=%%s' % (w.g1, w.sem)
    wb_en = _xlsx(w.t.client.get(url % 'xlsx').content)
    assert wb_en.sheetnames == ['Summary', 'Grades', 'Attendance']
    ru(w.t)
    r = w.t.client.get(url % 'xlsx')
    assert r.status_code == 200
    wb = _xlsx(r.content)
    assert wb.sheetnames == ['Сводка', 'Оценки', 'Посещаемость']
    headers = [c.value for c in next(wb['Оценки'].iter_rows())]
    assert all(CYRILLIC.search(str(h)) for h in headers if h), headers
    grades = [[c.value for c in row] for row in wb['Оценки'].iter_rows(min_row=2)]
    assert grades[0][:4] == ['Alice Brown', 'MATH101', 'Mathematics', 'Demo Midterm']
    assert grades[0][6] == 72.5 and isinstance(grades[0][6], float)                 # numbers stay numeric
    att = [[c.value for c in row] for row in wb['Посещаемость'].iter_rows(min_row=2)]
    assert {a[5] for a in att} == {'Присутствовал', 'Отсутствовал'}
    summary = [[c.value for c in row] for row in wb['Сводка'].iter_rows()]
    alice = next(rw for rw in summary if rw[0] == 'Alice Brown')
    assert alice[2] == 'MATH101' and alice[9] == 72.5
    pdf = w.t.client.get(url % 'pdf')
    assert pdf.status_code == 200 and pdf.content.startswith(b'%PDF-') and b'DejaVu' in pdf.content
    en(w.t)
    PdfReader = pytest.importorskip('pypdf').PdfReader   # text check only where pypdf is installed (not a dependency)
    text = ''.join(p.extract_text() for p in PdfReader(io.BytesIO(pdf.content)).pages)
    assert CYRILLIC.search(text) and 'Alice Brown' in text and 'MATH101' in text
