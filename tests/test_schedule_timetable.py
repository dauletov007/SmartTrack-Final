"""Schedule page: semester dropdown and the semester's regular timetable (each recurring class once, by weekday),
date-specific changes and dated classes for attendance. PostgreSQL test database only; all data is fictional."""
import re
from datetime import timedelta

import pytest

import app
import schedule as sch
from helpers import Session, q, q1, ids
from test_stage2_schedule import W, ok, TODAY, database, clean  # noqa: F401  (fixtures)

PAST_START = sch.monday_of(TODAY) - timedelta(days=7 * 40)


def slots(page):
    return page.count('class="tt-slot"')


def timetable(page):
    return page.split('id="timetable"')[1].split('</section>')[0]


def changes(page):
    return page.split('id="changes"')[1].split('</section>')[0]


def selected_semester(page):
    sel = page.split('name="semester"')[1].split('</select>')[0]
    return re.search(r'<option value="(\d+)" selected', sel).group(1)


def past_semester(w):
    """An open earlier semester in which Tom taught IS-2401 Physics on Fridays in room P-9."""
    ok(w.admin.submit('/academic/semester', {'label': 'Spring Past', 'term': 'spring', 'start_date': PAST_START.isoformat(),
                                             'teaching_weeks': '15'}, referer='/academic/semesters'))
    sem = ids('semesters', "label='Spring Past'")[0]
    ok(w.admin.submit('/academic/semester/status', {'semester_id': sem, 'status': 'active'}, referer='/academic/semesters'))
    ok(w.admin.submit('/academic/offering', {'subject_id': w.phys, 'semester_id': sem, 'group_id': w.g1, 'teacher_id': w.tom},
                      referer='/academic/courses'))
    off = ids('course_offerings')[-1]
    ok(w.admin.submit('/academic/schedule/slot', {'offering_id': off, 'slot_id': '', 'weekday': 4, 'start_time': '15:00',
                                                  'end_time': '16:00', 'room': 'P-9', 'class_type': 'seminar', 'week_from': 1,
                                                  'week_to': 15, 'week_pattern': 'all'}, referer='/academic/schedule/%d' % off))
    return sem, off


def test_current_semester_is_default_and_each_recurring_class_is_shown_once(clean):
    w = W()
    ok(w.slot(w.math1, 0, '09:00', '10:30', 'A-101', 'lecture'))          # 15 dated classes
    ok(w.slot(w.math1, 2, '11:00', '12:00', 'A-102', 'practice', 1, 15, 'odd'))
    ok(w.slot(w.phys1, 0, '13:00', '14:00', 'B-1', 'lab'))
    assert len(q('SELECT id FROM class_sessions')) > 15
    page = Session('ada@test.io').get('/academic/my-schedule').text
    assert selected_semester(page) == str(w.sem) and 'Previous' not in page and 'This week' not in page
    tt = timetable(page)
    assert slots(page) == 3                                               # one row per weekly slot, not per date
    assert tt.index('Monday') < tt.index('Wednesday') and 'Tuesday' not in tt
    monday = tt.split('Monday')[1].split('Wednesday')[0]
    assert monday.index('09:00') < monday.index('13:00')
    for text in ('Mathematics', 'MATH101', '09:00', '10:30', 'A-101', 'Lecture', 'Practice', 'Lab', 'B-1'):
        assert text in tt, text
    for text in ('(odd)', '(even)', 'Odd weeks', 'Even weeks', 'Weeks 1'):   # no odd/even week labels
        assert text not in tt, text


def test_semester_dropdown_switches_the_timetable(clean):
    w = W()
    ok(w.slot(w.math1, 0, '09:00', '10:30', 'A-101'))
    past, _ = past_semester(w)
    for who in ('ada@test.io', 'tom@test.io', 'pat@test.io'):
        s = Session(who)
        now = s.get('/academic/my-schedule').text
        assert 'A-101' in now and 'P-9' not in now and selected_semester(now) == str(w.sem)
        then = s.get('/academic/my-schedule?semester=%d' % past).text
        assert selected_semester(then) == str(past) and 'P-9' in timetable(then) and 'Friday' in timetable(then)
        assert 'A-101' not in timetable(then) and 'Spring Past' in then
        assert 'id="today"' not in then                                   # Today only for the current semester
    # A semester the viewer has no classes in is not offered and falls back to the current one.
    nora = Session('nora@test.io').get('/academic/my-schedule?semester=%d' % past).text
    assert selected_semester(nora) == str(w.sem) and 'Spring Past' not in nora


def test_roles_see_only_their_own_classes(clean):
    w = W()
    ok(w.slot(w.math1, 0, '09:00', '10:30', 'A-101'))                    # Tom, IS-2401 (Ada, Ben)
    ok(w.slot(w.math2, 1, '09:00', '10:30', 'C-3'))                      # Nora, IS-2402 (Cy)
    ok(w.slot(w.phys1, 3, '12:00', '13:00', 'B-1'))                      # Ola, IS-2401
    cases = {'ada@test.io': (('A-101', 'B-1'), ('C-3',)), 'tom@test.io': (('A-101',), ('C-3', 'B-1')),
             'nora@test.io': (('C-3',), ('A-101', 'B-1')), 'cy@test.io': (('C-3',), ('A-101', 'B-1')),
             'pat@test.io': (('A-101', 'B-1'), ('C-3',)), 'sam@test.io': (('C-3',), ('A-101', 'B-1'))}
    for who, (seen, hidden) in cases.items():
        tt = timetable(Session(who).get('/academic/my-schedule').text)
        assert all(x in tt for x in seen) and not any(x in tt for x in hidden), who
    # A parent cannot pick another family's child: the request falls back to the linked child.
    pat = Session('pat@test.io').get('/academic/my-schedule?child=%d' % w.cy).text
    assert 'C-3' not in pat and 'Ada Student' in pat
    # Teachers do not see other teachers' dated classes; students and parents get no attendance links.
    for who in ('ada@test.io', 'pat@test.io'):
        assert '/academic/session/' not in Session(who).get('/academic/my-schedule').text
    assert Session('nora@test.io').get('/academic/session/%d' % w.past_session(w.math1)['id']).status_code == 403


def test_admin_keeps_controls_and_switches_semesters(clean):
    w = W()
    ok(w.slot(w.math1, 0, '09:00', '10:30', 'A-101'))
    ok(w.slot(w.math2, 1, '14:00', '15:00', 'C-3'))
    past, off = past_semester(w)
    page = w.admin.get('/academic/schedule').text
    assert selected_semester(page) == str(w.sem)
    assert 'href="/academic/schedule/%d"' % w.math1 in page and 'Timetable' in page   # existing controls kept
    tt = timetable(page)
    assert slots(page) == 2 and 'IS-2401' in tt and 'IS-2402' in tt and 'Tom Teacher' in tt and 'Nora Teacher' in tt
    then = w.admin.get('/academic/schedule?semester=%d' % past).text
    assert 'P-9' in timetable(then) and 'A-101' not in timetable(then) and 'href="/academic/schedule/%d"' % off in then
    # The editor and its rules are unchanged: a conflicting slot is still refused.
    st, loc, error, notice = w.slot(w.math1, 0, '10:00', '11:00', 'A-101')
    assert error and 'overlaps' in error


def test_cancelled_and_moved_classes_keep_their_actual_dates(clean):
    w = W()
    ok(w.slot(w.math1, 0, '09:00', '10:30', 'A-101'))
    first, second = q('SELECT * FROM class_sessions WHERE offering_id=%s AND session_date>%s ORDER BY session_date LIMIT 2',
                      (w.math1, TODAY))
    ok(w.admin.submit('/academic/schedule/session/status', {'session_id': first['id'], 'action': 'cancel', 'reason': 'holiday'},
                      referer='/academic/schedule/%d' % w.math1))
    new_day = second['session_date'] + timedelta(days=2)
    ok(w.admin.submit('/academic/schedule/session/move', {'session_id': second['id'], 'session_date': new_day.isoformat(),
                                                          'start_time': '14:00', 'end_time': '15:30', 'room': 'A-9'},
                      referer='/academic/schedule/%d' % w.math1))
    for who in ('ada@test.io', 'pat@test.io', 'tom@test.io', 'admin@test.io'):
        page = (w.admin.get('/academic/schedule') if who == 'admin@test.io' else Session(who).get('/academic/my-schedule')).text
        ch = changes(page)
        assert 'Cancelled' in ch and 'holiday' in ch and first['session_date'].strftime('%a %d %b %Y') in ch, who
        assert 'Moved' in ch and new_day.strftime('%a %d %b %Y') in ch and '14:00' in ch and 'A-9' in ch, who
        assert 'moved from ' + second['session_date'].strftime('%a %d %b') in ch, who
        assert slots(page) == 1, who                                      # the regular class is still listed once


def test_teacher_picks_a_dated_class_and_records_attendance(clean):
    w = W()
    ok(w.slot(w.math1, 0, '09:00', '10:30', 'A-101'))
    tom = Session('tom@test.io')
    page = tom.get('/academic/my-schedule').text
    dated = [int(x) for x in re.findall(r'href="/academic/session/(\d+)"', timetable(page))]
    assert sorted(dated) == ids('class_sessions', 'offering_id=%s', (w.math1,))   # every dated class is reachable
    past = w.past_session(w.math1)
    assert past['id'] in dated
    ok(w.mark(past['id'], {w.ada: 'absent', w.ben: 'present'}))
    assert q1('SELECT COUNT(*) n FROM attendance_records')['n'] == 2
    page = tom.get('/academic/my-schedule').text
    assert '2 / 2 marked' in page
    back = tom.get('/academic/session/%d' % past['id']).text
    assert 'href="/academic/my-schedule?semester=%d"' % w.sem in back


def test_russian_labels(clean):
    w = W()
    ok(w.slot(w.math1, 0, '09:00', '10:30', 'A-101'))
    for who in ('ada@test.io', 'tom@test.io', 'pat@test.io'):
        s = Session(who)
        s.client.get('/lang/ru', headers={'referer': 'http://testserver/academic/my-schedule'})
        page = s.get('/academic/my-schedule').text
        for text in ('Расписание', 'Семестр', 'Понедельник', 'Лекция', 'Изменения в расписании'):
            assert text in page, (who, text)
    en = Session('ada@test.io').get('/academic/my-schedule').text
    for text in ('Schedule', 'Semester', 'Monday', 'Lecture', 'Changes to the timetable'):
        assert text in en
