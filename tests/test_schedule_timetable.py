"""Schedule page: semester dropdown and a weekly time grid of the real dated classes (Monday first), with week
navigation, cancelled and moved classes where they actually are, and no attendance actions. PostgreSQL test database
only; all data is fictional."""
import re
from datetime import date, time, timedelta

import pytest

import app
import schedule as sch
from helpers import Session, q, q1, ids
from test_stage2_schedule import W, ok, TODAY, START, database, clean  # noqa: F401  (fixtures)

PAST_START = sch.monday_of(TODAY) - timedelta(days=7 * 40)
THIS_WEEK = sch.monday_of(TODAY)


def timetable(page):
    """The desktop grid (not the mobile day list)."""
    return page.split('id="timetable"')[1].split('<div class="tt-mobile">')[0]


def cards(page):
    return timetable(page).count('<article class="tt-card')


def column(page, d):
    return timetable(page).split('data-date="%s"' % d.isoformat())[1].split('class="tt-col')[0]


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


def test_current_week_of_current_semester_is_default_and_classes_sit_in_their_day(clean):
    w = W()
    ok(w.slot(w.math1, 0, '09:00', '10:30', 'A-101', 'lecture'))
    ok(w.slot(w.math1, 2, '11:00', '12:00', 'A-102', 'practice', 1, 15, 'odd'))
    ok(w.slot(w.phys1, 0, '13:00', '14:00', 'B-1', 'lab'))
    page = Session('ada@test.io').get('/academic/my-schedule').text
    assert selected_semester(page) == str(w.sem)
    week_no = (THIS_WEEK - START).days // 7 + 1
    assert 'Week %d' % week_no in page and THIS_WEEK.strftime('%d %b') in page
    expected = 3 if week_no % 2 else 2                                  # the odd-weeks class only in odd weeks
    assert cards(page) == expected                                      # real dated classes of this week, no duplicates
    monday = column(page, THIS_WEEK)
    assert monday.index('09:00') < monday.index('13:00') and 'A-101' in monday and 'B-1' in monday
    tt = timetable(page)
    for text in ('Mathematics', 'MATH101', '10:30', 'Lecture', 'Lab', 'Mon', 'Sat'):
        assert text in tt, text
    assert 'Sun' not in tt                                               # Sunday only when classes fall on it
    assert 'tt-day is-today' in tt or TODAY.weekday() == 6               # today's column is highlighted
    # Different durations give different heights; positions follow the real start time.
    heights = re.findall(r'top:([\d.]+)%;height:([\d.]+)%', monday)
    assert len(heights) == 2 and float(heights[0][1]) > float(heights[1][1])


def test_week_navigation_stays_inside_the_semester(clean):
    w = W()
    ok(w.slot(w.math1, 0, '09:00', '10:30', 'A-101'))
    s = Session('ada@test.io')
    first = s.get('/academic/my-schedule?week=%s' % START.isoformat()).text
    assert 'Week 1' in first and cards(first) == 1 and START.strftime('%d %b') in first
    # No week buttons: no Previous/Next/Today links and no link to another week; the badge is plain text.
    for text in ('Previous week', 'Next week', 'aria-disabled'):
        assert text not in first, text
    assert 'week=%s' % (START + timedelta(days=7)).isoformat() not in first
    assert 'week=%s' % (START - timedelta(days=7)).isoformat() not in first
    assert re.search(r'<span class="badge plain">Week 1</span>', first)
    # The mobile day links keep their week, so a week given in the address still opens.
    assert 'Week 2' in s.get('/academic/my-schedule?week=%s' % (START + timedelta(days=7)).isoformat()).text
    # A week outside the semester falls back to the current week; with no week given, the current week opens.
    out = s.get('/academic/my-schedule?week=1990-01-01').text
    assert 'Week %d' % ((THIS_WEEK - START).days // 7 + 1) in out
    assert 'Week %d' % ((THIS_WEEK - START).days // 7 + 1) in s.get('/academic/my-schedule').text
    # Mobile day list: the chosen day and its classes in time order.
    mobile = s.get('/academic/my-schedule?week=%s&day=%s' % (START.isoformat(), START.isoformat())).text.split('<div class="tt-mobile">')[1]
    assert 'aria-current="date"' in mobile and 'A-101' in mobile


def test_semester_dropdown_switches_the_timetable(clean):
    w = W()
    ok(w.slot(w.math1, 0, '09:00', '10:30', 'A-101'))
    past, _ = past_semester(w)
    for who in ('ada@test.io', 'tom@test.io', 'pat@test.io'):
        s = Session(who)
        now = s.get('/academic/my-schedule').text
        assert 'A-101' in timetable(now) and 'P-9' not in now and selected_semester(now) == str(w.sem)
        then = s.get('/academic/my-schedule?semester=%d' % past).text   # a finished semester opens its last week
        assert selected_semester(then) == str(past) and 'Spring Past' in then and 'A-101' not in timetable(then)
        first = s.get('/academic/my-schedule?semester=%d&week=%s' % (past, PAST_START.isoformat())).text
        assert 'P-9' in timetable(first) and 'Fri' in timetable(first)
    # A semester the viewer has no classes in is not offered and falls back to the current one.
    nora = Session('nora@test.io').get('/academic/my-schedule?semester=%d' % past).text
    assert selected_semester(nora) == str(w.sem) and 'Spring Past' not in nora


def test_roles_see_only_their_own_classes_and_no_attendance_actions(clean):
    w = W()
    ok(w.slot(w.math1, 0, '09:00', '10:30', 'A-101'))                    # Tom, IS-2401 (Ada, Ben)
    ok(w.slot(w.math2, 1, '09:00', '10:30', 'C-3'))                      # Nora, IS-2402 (Cy)
    ok(w.slot(w.phys1, 3, '12:00', '13:00', 'B-1'))                      # Ola, IS-2401
    cases = {'ada@test.io': (('A-101', 'B-1'), ('C-3',)), 'tom@test.io': (('A-101',), ('C-3', 'B-1')),
             'nora@test.io': (('C-3',), ('A-101', 'B-1')), 'cy@test.io': (('C-3',), ('A-101', 'B-1')),
             'pat@test.io': (('A-101', 'B-1'), ('C-3',)), 'sam@test.io': (('C-3',), ('A-101', 'B-1'))}
    for who, (seen, hidden) in cases.items():
        page = Session(who).get('/academic/my-schedule').text
        tt = timetable(page)
        assert all(x in tt for x in seen) and not any(x in tt for x in hidden), who
        # View only: no attendance buttons, counters or dated-class lists on the Schedule page.
        for text in ('/academic/session/', 'marked', 'Dated classes', 'Take attendance', 'type="radio"'):
            assert text not in page, (who, text)
    tom = timetable(Session('tom@test.io').get('/academic/my-schedule').text)
    assert 'Group IS-2401' in tom and 'Tom Teacher' not in tom               # teachers see the group
    ada = timetable(Session('ada@test.io').get('/academic/my-schedule').text)
    assert 'Tom Teacher' in ada and 'Ola Teacher' in ada                      # students see the teacher
    # A parent cannot pick another family's child: the request falls back to the linked child.
    pat = Session('pat@test.io').get('/academic/my-schedule?child=%d' % w.cy).text
    assert 'C-3' not in pat and 'Ada Student' in pat
    assert Session('nora@test.io').get('/academic/session/%d' % w.past_session(w.math1)['id']).status_code == 403


def test_admin_keeps_controls_filters_and_switches_semesters(clean):
    w = W()
    ok(w.slot(w.math1, 0, '09:00', '10:30', 'A-101'))
    ok(w.slot(w.math2, 0, '09:30', '11:00', 'C-3'))                      # overlaps in time, other group and room
    past, off = past_semester(w)
    page = w.admin.get('/academic/schedule').text
    assert selected_semester(page) == str(w.sem)
    assert 'href="/academic/schedule/%d"' % w.math1 in page and 'Timetable' in page   # existing controls kept
    tt = timetable(page)
    assert cards(page) == 2 and 'IS-2401' in tt and 'IS-2402' in tt and 'Tom Teacher' in tt and 'Nora Teacher' in tt
    # Overlapping classes share the column side by side instead of hiding each other.
    assert len(re.findall(r'width:calc\(50\.0% - 4px\)', column(page, THIS_WEEK))) == 2
    # QA audit: lanes keep a readable minimum width (the grid scrolls inside its card instead of squeezing classes
    # into slivers); a day without overlaps keeps the ordinary minimum.
    cols = re.search(r'class="tt" style="[^"]*grid-template-columns:58px([^"]*)"', page).group(1)
    assert cols.split()[0] == 'minmax(184px,1fr)' and set(cols.split()[1:]) == {'minmax(88px,1fr)'}
    assert '<div class="tt-scroll">' in page
    g1 = w.admin.get('/academic/schedule?group=%d' % w.g1).text
    assert 'A-101' in timetable(g1) and 'C-3' not in timetable(g1)
    nora = w.admin.get('/academic/schedule?teacher=%d' % w.nora).text
    assert 'C-3' in timetable(nora) and 'A-101' not in timetable(nora)
    then = w.admin.get('/academic/schedule?semester=%d&week=%s' % (past, PAST_START.isoformat())).text
    assert 'P-9' in timetable(then) and 'A-101' not in timetable(then) and 'href="/academic/schedule/%d"' % off in then
    # The editor and its rules are unchanged: a conflicting slot is still refused.
    st, loc, error, notice = w.slot(w.math1, 0, '10:00', '11:00', 'A-101')
    assert error and 'overlaps' in error


def test_cancelled_and_moved_classes_appear_where_they_actually_are(clean):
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
        base = '/academic/schedule' if who == 'admin@test.io' else '/academic/my-schedule'
        s = w.admin if who == 'admin@test.io' else Session(who)
        wk1 = s.get(base + '?week=%s' % first['session_date'].isoformat()).text
        day = column(wk1, first['session_date'])
        assert 'is-cancelled' in day and 'Cancelled' in day and 'holiday' in day and cards(wk1) == 1, who
        wk2 = s.get(base + '?week=%s' % second['session_date'].isoformat()).text
        assert 'A-101' not in column(wk2, second['session_date']), who      # not shown at its old date
        moved = column(wk2, new_day)
        assert 'Moved' in moved and '14:00' in moved and 'A-9' in moved, who
        assert 'from ' + second['session_date'].strftime('%a %d %b') in moved and cards(wk2) == 1, who


def test_teacher_records_attendance_from_the_course_not_the_schedule(clean):
    w = W()
    ok(w.slot(w.math1, 0, '09:00', '10:30', 'A-101'))
    tom = Session('tom@test.io')
    assert '/academic/session/' not in tom.get('/academic/my-schedule').text
    past = w.past_session(w.math1)
    course = tom.get('/academic/offering/%d?tab=attendance&session=%d' % (w.math1, past['id'])).text
    assert 'Edit attendance' in course and 'id="attendance-history"' in course
    ok(w.mark(past['id'], {w.ada: 'absent', w.ben: 'present'}))
    assert q1('SELECT COUNT(*) n FROM attendance_records')['n'] == 2
    # The old class link still works and opens the class inside the course.
    r = tom.client.get('/academic/session/%d' % past['id'], follow_redirects=False)
    assert r.status_code == 303 and r.headers['location'] == '/academic/offering/%d?tab=attendance&session=%d#register' % (w.math1, past['id'])


def test_grid_layout_unit():
    items = [{'start_min': 540, 'end_min': 630}, {'start_min': 570, 'end_min': 660}, {'start_min': 660, 'end_min': 720}]
    out = sch._lanes([dict(x) for x in items])
    assert [(x['lane'], x['lanes']) for x in out] == [(0, 2), (1, 2), (0, 1)]
    sem = {'start_date': date(2026, 9, 1), 'end_date': date(2026, 12, 20)}
    assert sch.default_week(sem, date(2026, 8, 1)) == date(2026, 8, 31)
    assert sch.default_week(sem, date(2027, 1, 10)) == date(2026, 12, 14)
    assert sch.default_week(sem, date(2026, 10, 8)) == date(2026, 10, 5)
    classes = [{'id': 1, 'session_date': date(2026, 10, 5), 'start_time': time(9), 'end_time': time(10), 'status': 'scheduled'},
               {'id': 2, 'session_date': date(2026, 10, 5), 'start_time': time(12), 'end_time': time(13), 'status': 'scheduled'}]
    today = date(2026, 10, 5)
    assert sch.pick_class(classes, today=today, now_time=time(12, 30))['id'] == 2      # ongoing class
    assert sch.pick_class(classes, today=today, now_time=time(11))['id'] == 1          # most recently started
    assert sch.pick_class(classes, today=today, now_time=time(8))['id'] == 1           # first class of the day
    assert sch.pick_class(classes, today=date(2026, 10, 6)) is None                    # no class today: nothing invented
    assert sch.pick_class(classes, 2, today=date(2026, 10, 6))['id'] == 2


def test_russian_labels(clean):
    w = W()
    ok(w.slot(w.math1, 0, '09:00', '10:30', 'A-101'))
    for who in ('ada@test.io', 'tom@test.io', 'pat@test.io'):
        s = Session(who)
        s.client.get('/lang/ru', headers={'referer': 'http://testserver/academic/my-schedule'})
        page = s.get('/academic/my-schedule?week=%s' % START.isoformat()).text
        for text in ('Расписание', 'Семестр', 'Пн', 'Лекция', 'Неделя 1'):
            assert text in page, (who, text)
        assert 'Предыдущая неделя' not in page and 'Следующая неделя' not in page   # no week buttons
        assert 'A-101' in page and 'MATH101' in page                     # stored values unchanged
    en = Session('ada@test.io').get('/academic/my-schedule?week=%s' % START.isoformat()).text
    for text in ('Schedule', 'Semester', 'Mon', 'Lecture', 'Week 1'):
        assert text in en
    assert 'Previous week' not in en


def test_week_follows_almaty_time_and_turns_over_on_monday(clean, monkeypatch):
    """The week shown, its dates and week number come from the Almaty calendar date, never from fixed values."""
    from datetime import datetime as _dt
    w = W()
    ok(w.slot(w.math1, 0, '09:00', '10:30', 'A-101'))
    s = Session('ada@test.io')
    sunday = START + timedelta(days=6 - START.weekday() + 7)            # Sunday of week 2
    def at(moment):
        monkeypatch.setattr(sch, 'almaty_now', lambda: moment)
        return s.get('/academic/my-schedule').text
    # Sunday 23:30 in Almaty (18:30 UTC): still week 2.
    late_sunday = at(_dt.combine(sunday, time(23, 30), sch.ALMATY))
    monday2 = sch.monday_of(sunday)
    assert 'Week 2' in late_sunday and monday2.strftime('%d %b') in late_sunday
    # 00:10 on Monday in Almaty is still Sunday in UTC, but the timetable already shows week 3 and its dates.
    early_monday = at(_dt.combine(sunday + timedelta(days=1), time(0, 10), sch.ALMATY))
    monday3 = sunday + timedelta(days=1)
    assert 'Week 3' in early_monday and 'Week 2' not in early_monday
    head = early_monday.split('class="tt-scroll"')[1]
    assert monday3.strftime('%d %b') in head and (monday3 + timedelta(days=5)).strftime('%d %b') in head
    assert 'tt-day is-today' in head                                    # Monday's column is today's
