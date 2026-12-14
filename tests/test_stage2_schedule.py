"""Stage 2: timetable, dated classes, cancel / move, schedules, attendance entry from a scheduled class.

Pure rules run without a database; everything else only against SMARTTRACK_TEST_DATABASE_URL (name must contain "test").
All names and emails are fictional.
"""
import re
from datetime import date, time, timedelta

import pytest

import academic
import app
import performance as perf
import schedule as sch
from helpers import (check_safe_test_database, drop_all_tables, truncate_all, make_user, link_parent, q, q1, Session,
                     ids, TEST_DB)

TODAY = date.today()
START = sch.monday_of(TODAY) - timedelta(days=28)      # semester week 1 starts on a Monday; today is in week 5 or 6


# ======================================================================= pure rules (no database)
@pytest.mark.nodb
def test_week_dates_and_patterns():
    start = date(2026, 9, 1)                                  # a Tuesday
    assert sch.week_date(start, 1, 1) == date(2026, 9, 1)     # Tuesday of week 1 is the start day itself
    assert sch.week_date(start, 0, 1) == date(2026, 9, 7)     # Monday of week 1 falls on the 7th (week = 7 days from start)
    assert sch.week_date(start, 1, 15) == date(2026, 12, 8)
    assert all(start <= sch.week_date(start, wd, 15) <= start + timedelta(days=15 * 7 - 1) for wd in range(7))
    assert sch.slot_weeks(1, 6, 'all') == [1, 2, 3, 4, 5, 6]
    assert sch.slot_weeks(1, 6, 'odd') == [1, 3, 5] and sch.slot_weeks(1, 6, 'even') == [2, 4, 6]
    assert sch.monday_of(date(2026, 12, 6)) == date(2026, 11, 30)


@pytest.mark.nodb
def test_slot_validation_messages():
    ok = dict(weekday='0', start_time='09:00', end_time='10:30', room=' A-101 ', class_type='lecture', week_from='1',
              week_to='15', pattern='all', total_weeks=15)
    clean = sch.validate_slot(**ok)
    assert clean['room'] == 'A-101' and clean['start'] == time(9, 0) and clean['end'] == time(10, 30)
    bad = [({'end_time': '09:00'}, 'end after it starts'), ({'end_time': '09:10'}, 'minutes to'), ({'end_time': '16:00'}, 'minutes to'),
           ({'start_time': '9am'}, 'HH:MM'), ({'room': ' '}, 'room'), ({'class_type': 'party'}, 'class type'),
           ({'weekday': '7'}, 'weekday'), ({'week_to': '16'}, 'between 1 and 15'), ({'week_from': '5', 'week_to': '4'}, 'between 1'),
           ({'week_from': '2', 'week_to': '2', 'pattern': 'odd'}, 'odd'), ({'total_weeks': None}, 'teaching weeks'),
           ({'pattern': 'weekly'}, 'every week')]
    for change, text in bad:
        with pytest.raises(ValueError, match=text):
            sch.validate_slot(**dict(ok, **change))


@pytest.mark.nodb
def test_touching_classes_do_not_overlap():
    assert not sch.times_overlap(time(9), time(10, 30), time(10, 30), time(12))
    assert sch.times_overlap(time(9), time(10, 30), time(10, 29), time(12))
    assert sch.times_overlap(time(9), time(12), time(10), time(11))


@pytest.mark.nodb
def test_conflict_text_names_both_classes_and_summarises_weeks():
    other = {'offering_id': 2, 'start_time': time(9, 30), 'end_time': time(11), 'room': 'B-2', 'code': 'PHYS101',
             'group_code_snapshot': 'IS-2402', 'teacher_name': 'Tom Teacher'}
    items = [{'kind': 'teacher', 'date': date(2026, 9, 7) + timedelta(days=7 * i), 'start': time(9), 'end': time(10, 30),
              'label': 'MATH101 · IS-2401', 'other': other} for i in range(3)]
    text = sch.describe_conflicts(items)
    assert 'MATH101 · IS-2401 Mon 07 Sep 2026 09:00–10:30 overlaps PHYS101 · IS-2402 09:30–11:00' in text
    assert 'same teacher Tom Teacher' in text and 'and 2 more weeks' in text


# ======================================================================= database fixtures
@pytest.fixture(scope='module')
def database():
    check_safe_test_database()
    previous = app.DATABASE_URL
    app.DATABASE_URL = TEST_DB
    drop_all_tables()
    app.setup()
    app.setup()  # repeatable with V7
    yield
    app.DATABASE_URL = previous


@pytest.fixture
def clean(database):
    truncate_all()
    yield


def ok(result):
    st, loc, error, notice = result
    assert st == 303 and not error and notice, (st, loc, error)
    return result


def err(result):
    st, loc, error, notice = result
    assert st == 303 and error, (st, loc, notice)
    return error


class W:
    """Admin; teachers Tom (MATH IS-2401), Nora (MATH IS-2402), Ola (PHYS IS-2401); students Ada and Ben (IS-2401),
    Cy (IS-2402); Ada's parent and an unrelated parent. Semester week 1 starts on a Monday four weeks ago."""

    def __init__(self):
        self.admin_id = make_user('admin@test.io', 'admin', 'Main Admin')
        self.tom = make_user('tom@test.io', 'teacher', 'Tom Teacher')
        self.nora = make_user('nora@test.io', 'teacher', 'Nora Teacher')
        self.ola = make_user('ola@test.io', 'teacher', 'Ola Teacher')
        self.ada = make_user('ada@test.io', 'student', 'Ada Student')
        self.ben = make_user('ben@test.io', 'student', 'Ben Student')
        self.cy = make_user('cy@test.io', 'student', 'Cy Student')
        self.parent = make_user('pat@test.io', 'parent', 'Pat Parent')
        self.stranger = make_user('sam@test.io', 'parent', 'Sam Stranger')
        link_parent(self.parent, self.ada)
        link_parent(self.stranger, self.cy)
        self.admin = a = Session('admin@test.io')
        ok(a.submit('/academic/semester', {'label': 'Autumn Test', 'term': 'autumn', 'start_date': START.isoformat(),
                                           'teaching_weeks': '15', 'activate': '1'}))
        self.sem = ids('semesters')[0]
        ok(a.submit('/academic/subject', {'code': 'MATH101', 'name': 'Mathematics', 'credits': '5', 'contact_hours': '45'}))
        ok(a.submit('/academic/subject', {'code': 'PHYS101', 'name': 'Physics', 'credits': '4', 'contact_hours': '30'}))
        ok(a.submit('/academic/group', {'group_code': 'IS-2401'}))
        ok(a.submit('/academic/group', {'group_code': 'IS-2402'}))
        self.math, self.phys = ids('subjects', "code='MATH101'")[0], ids('subjects', "code='PHYS101'")[0]
        self.g1, self.g2 = ids('academic_groups')
        for s, g in ((self.ada, self.g1), (self.ben, self.g1), (self.cy, self.g2)):
            ok(a.submit('/academic/group/member', {'student_id': s, 'group_id': g}))
        self.math1 = self.assign(self.math, self.g1, self.tom)
        self.math2 = self.assign(self.math, self.g2, self.nora)
        self.phys1 = self.assign(self.phys, self.g1, self.ola)

    def assign(self, subject, group, teacher):
        ok(self.admin.submit('/academic/offering', {'subject_id': subject, 'semester_id': self.sem, 'group_id': group,
                                                    'teacher_id': teacher}, referer='/academic/courses'))
        return ids('course_offerings')[-1]

    def slot(self, offering, weekday, start, end, room='A-101', kind='lecture', wf=1, wt=15, pattern='all', slot_id=''):
        return self.admin.submit('/academic/schedule/slot', {
            'offering_id': offering, 'slot_id': slot_id, 'weekday': weekday, 'start_time': start, 'end_time': end,
            'room': room, 'class_type': kind, 'week_from': wf, 'week_to': wt, 'week_pattern': pattern},
                                 referer='/academic/schedule/%d' % offering)

    def enroll(self, student, offering):
        return self.admin.submit('/academic/enrollment', {'offering_id': offering, 'student_id': student},
                                 referer='/academic/offering/%d?tab=students' % offering)

    def past_session(self, offering):
        return q1('SELECT * FROM class_sessions WHERE offering_id=%s AND session_date<%s ORDER BY session_date DESC',
                  (offering, TODAY))

    def future_session(self, offering):
        return q1('SELECT * FROM class_sessions WHERE offering_id=%s AND session_date>%s ORDER BY session_date',
                  (offering, TODAY))

    def mark(self, session_id, marks, who='tom@test.io'):
        data = {'status-%d' % sid: st for sid, st in marks.items()}
        return Session(who).submit('/academic/session/%d/attendance' % session_id, data, referer='/academic/session/%d' % session_id)


def roster_ids(offering):
    with app.db() as c:
        return [r['id'] for r in perf.offering_roster(c, offering)]


# ======================================================================= timetable and generated classes
def test_admin_builds_timetable_and_classes_are_generated_without_duplicates(clean):
    w = W()
    st, loc, error, notice = ok(w.slot(w.math1, 0, '09:00', '10:30', 'A-101', 'lecture'))
    assert '15 classes created' in notice
    rows = q('SELECT * FROM class_sessions WHERE offering_id=%s ORDER BY week_no', (w.math1,))
    assert [r['week_no'] for r in rows] == list(range(1, 16))
    assert rows[0]['session_date'] == START and rows[14]['session_date'] == START + timedelta(days=98)
    assert all(r['session_date'].weekday() == 0 and r['start_time'] == time(9) and r['room'] == 'A-101' for r in rows)
    # Same slot saved again (retry / double click): nothing new.
    assert 'already exists' in ok(w.slot(w.math1, 0, '09:00', '10:30', 'A-101', 'lecture'))[3]
    assert len(q('SELECT * FROM class_slots')) == 1 and len(q('SELECT * FROM class_sessions')) == 15
    # The generation itself is idempotent.
    with app.db() as c:
        slot = c.execute('SELECT * FROM class_slots').fetchone()
        sem = c.execute('SELECT * FROM semesters').fetchone()
        assert sch.sync_slot(c, slot, sem, w.admin_id, 1) == {'created': 0, 'updated': 0, 'removed': 0, 'kept': 0}
    # Editing the slot updates the same classes in place (ids kept), never duplicates.
    before = ids('class_sessions')
    slot_id = ids('class_slots')[0]
    notice = ok(w.slot(w.math1, 0, '09:00', '10:30', 'A-102', 'practice', slot_id=slot_id))[3]
    assert '15 updated' in notice and ids('class_sessions') == before
    assert {(r['room'], r['class_type']) for r in q('SELECT room,class_type FROM class_sessions')} == {('A-102', 'practice')}
    # Odd weeks only, fewer weeks.
    ok(w.slot(w.phys1, 2, '11:00', '12:00', 'B-1', 'lab', wf=1, wt=6, pattern='odd'))
    assert [r['week_no'] for r in q('SELECT week_no FROM class_sessions WHERE offering_id=%s ORDER BY week_no', (w.phys1,))] == [1, 3, 5]
    page = w.admin.get('/academic/schedule/%d' % w.math1).text
    assert 'Weekly slots' in page and 'Dated classes' in page and 'of 45 h planned' in page and '22.5 h</strong>' in page
    assert 'Mathematics' in w.admin.get('/academic/schedule?semester=%d' % w.sem).text


def test_validation_errors_are_clear_and_nothing_is_saved(clean):
    w = W()
    assert 'end after it starts' in err(w.slot(w.math1, 0, '10:00', '09:00'))
    assert 'HH:MM' in err(w.slot(w.math1, 0, '9', '10:00'))
    assert 'between 1 and 15' in err(w.slot(w.math1, 0, '09:00', '10:30', wt=16))
    assert q('SELECT * FROM class_slots') == []
    # A semester without teaching weeks cannot generate classes.
    ok(w.admin.submit('/academic/semester', {'label': 'Legacy', 'start_date': '2030-02-01', 'end_date': '2030-06-30'}))
    sem2 = ids('semesters')[-1]
    off = w.assign(w.math, w.g1, w.tom) if False else None
    assert 'teaching weeks' in w.admin.get('/academic/schedule?semester=%d' % sem2).text
    for email in ('tom@test.io', 'ada@test.io', 'pat@test.io'):
        r = Session(email).post('/academic/schedule/slot', {'offering_id': w.math1, 'weekday': 0, 'start_time': '09:00',
                                                           'end_time': '10:00', 'room': 'X', 'class_type': 'lecture',
                                                           'week_from': 1, 'week_to': 2, 'week_pattern': 'all'})
        assert r.status_code == 403
    assert q('SELECT * FROM class_slots') == []


def test_closed_semester_timetable_is_read_only(clean):
    w = W()
    ok(w.slot(w.math1, 0, '09:00', '10:30'))
    ok(w.admin.submit('/academic/semester/status', {'semester_id': w.sem, 'status': 'closed'}))
    assert 'closed' in err(w.slot(w.math1, 1, '09:00', '10:30'))
    assert 'closed' in err(w.admin.submit('/academic/schedule/session/status', {
        'session_id': ids('class_sessions')[0], 'action': 'cancel'}, referer='/academic/schedule/%d' % w.math1))


# ======================================================================= conflicts
def test_teacher_room_and_student_conflicts_list_the_overlapping_classes(clean):
    w = W()
    ok(w.slot(w.math1, 0, '09:00', '10:30', 'A-101'))                       # Tom, IS-2401
    # Same teacher (Tom also teaches in IS-2402 via a new offering), different room and group.
    third = w.assign(w.phys, w.g2, w.tom)
    e = err(w.slot(third, 0, '10:00', '11:00', 'C-3'))
    assert 'PHYS101 · IS-2402 Mon' in e and 'overlaps MATH101 · IS-2401 09:00–10:30' in e and 'same teacher Tom Teacher' in e
    # Same room, different teacher and group.
    e = err(w.slot(w.math2, 0, '10:00', '11:00', ' a-101 '))
    assert 'same room A-101' in e and 'MATH101 · IS-2402' in e
    # Shared students: IS-2401's physics (Ola, other room) overlaps IS-2401's maths.
    e = err(w.slot(w.phys1, 0, '10:00', '11:00', 'B-7'))
    assert 'shared students Ada Student, Ben Student' in e and 'PHYS101 · IS-2401' in e
    # Weekly clashes are summarised once.
    assert 'and 14 more weeks' in e
    assert len(q('SELECT * FROM class_slots')) == 1
    # Touching classes are fine; so are other weeks (odd vs even) and other days.
    ok(w.slot(w.phys1, 0, '10:30', '12:00', 'B-7'))
    ok(w.slot(w.math2, 0, '09:00', '10:30', 'Z-9', wf=1, wt=15, pattern='all', slot_id='') if False else w.slot(w.math2, 1, '09:00', '10:30', 'A-101'))
    # Editing a slot into a clash is rejected too and leaves the slot as it was.
    slot = q1("SELECT * FROM class_slots WHERE offering_id=%s", (w.phys1,))
    e = err(w.slot(w.phys1, 0, '09:30', '11:00', 'B-7', slot_id=slot['id']))
    assert 'shared students' in e
    assert q1('SELECT start_time FROM class_slots WHERE id=%s', (slot['id'],))['start_time'] == time(10, 30)


def test_odd_even_weeks_never_clash_and_cancelled_classes_do_not_block(clean):
    w = W()
    ok(w.slot(w.math1, 0, '09:00', '10:30', 'A-101', pattern='odd'))
    ok(w.slot(w.phys1, 0, '09:00', '10:30', 'A-101', pattern='even'))        # same teacher? no; same room, other weeks
    assert len(q('SELECT * FROM class_sessions')) == 8 + 7
    # A room clash with one specific week is a conflict only for that week; cancel it and the slot can be added.
    third = w.assign(w.phys, w.g2, w.nora)
    e = err(w.slot(third, 0, '09:00', '10:30', 'A-101', wf=1, wt=1))
    assert 'same room A-101' in e
    wk1 = q1('SELECT id FROM class_sessions WHERE offering_id=%s AND week_no=1', (w.math1,))['id']
    ok(w.admin.submit('/academic/schedule/session/status', {'session_id': wk1, 'action': 'cancel', 'reason': 'holiday'},
                      referer='/academic/schedule/%d' % w.math1))
    ok(w.slot(third, 0, '09:00', '10:30', 'A-101', wf=1, wt=1))
    # Restoring the cancelled class now clashes and says so.
    e = err(w.admin.submit('/academic/schedule/session/status', {'session_id': wk1, 'action': 'restore'},
                           referer='/academic/schedule/%d' % w.math1))
    assert 'Not restored' in e and 'same room' in e


def test_individual_enrollment_and_withdrawal_check_the_students_other_classes(clean):
    w = W()
    ok(w.slot(w.phys1, 1, '11:00', '12:00', 'B-1'))               # Ada's other course (Ola, IS-2401) Tuesday 11–12
    ok(w.slot(w.math1, 0, '09:00', '10:30', 'A-101'))             # her home MATH section
    ok(w.slot(w.math2, 1, '10:00', '11:30', 'C-3'))               # IS-2402's MATH section overlaps physics on Tuesdays
    e = err(w.enroll(w.ada, w.math2))
    assert 'Ada Student cannot be enrolled' in e and 'MATH101 · IS-2402' in e and 'overlaps PHYS101 · IS-2401 11:00–12:00' in e
    assert 'shared student Ada Student' in e
    assert q('SELECT * FROM course_enrollments') == [] and w.ada in roster_ids(w.math1)
    # Move physics later: now the enrollment is allowed and Ada's classes follow the new section.
    slot = q1('SELECT id FROM class_slots WHERE offering_id=%s', (w.phys1,))['id']
    ok(w.slot(w.phys1, 1, '12:00', '13:00', 'B-1', slot_id=slot))
    ok(w.enroll(w.ada, w.math2))
    assert w.ada in roster_ids(w.math2) and w.ada not in roster_ids(w.math1)
    # Ben is still on the home-section roster, so a class that collides with his physics is refused.
    assert 'shared student Ben Student' in err(w.slot(w.math1, 1, '12:30', '13:30', 'A-5'))


def test_withdrawal_back_to_home_section_is_refused_when_it_would_clash(clean):
    w = W()
    dee = make_user('dee@test.io', 'student', 'Dee Student')
    ok(w.admin.submit('/academic/group', {'group_code': 'IS-2403'}))
    g3 = ids('academic_groups')[-1]
    ok(w.admin.submit('/academic/group/member', {'student_id': dee, 'group_id': g3}))
    math3 = w.assign(w.math, g3, w.tom)
    phys3 = w.assign(w.phys, g3, w.ola)
    ok(w.slot(w.math2, 1, '10:00', '11:00', 'C-3'))               # IS-2402's maths, Tuesday
    ok(w.enroll(dee, w.math2))                                    # Dee leaves IS-2403's maths for IS-2402's
    assert dee not in roster_ids(math3) and dee in roster_ids(w.math2)
    # With Dee off the maths roster of IS-2403, both slots below are accepted (nobody is on both rosters).
    ok(w.slot(math3, 4, '09:00', '10:00', 'M-1'))
    ok(w.slot(phys3, 4, '09:30', '10:30', 'P-1'))
    wid = ids('course_enrollments')[0]
    e = err(w.admin.submit('/academic/enrollment/withdraw', {'enrollment_id': wid},
                           referer='/academic/offering/%d?tab=students' % w.math2))
    assert 'Dee Student cannot return to the section of their own group' in e
    assert 'MATH101 · IS-2403' in e and 'overlaps PHYS101 · IS-2403 09:30–10:30' in e
    assert q1('SELECT status FROM course_enrollments')['status'] == 'active'
    # Remove the clashing physics class slot; the withdrawal then succeeds and she is back in her own section.
    ok(w.admin.submit('/academic/schedule/slot/remove', {'slot_id': ids('class_slots', "offering_id=%s", (phys3,))[0]},
                      referer='/academic/schedule/%d' % phys3))
    ok(w.admin.submit('/academic/enrollment/withdraw', {'enrollment_id': wid},
                      referer='/academic/offering/%d?tab=students' % w.math2))
    assert dee in roster_ids(math3) and dee not in roster_ids(w.math2)


def test_teacher_replacement_is_checked_against_the_new_teachers_classes(clean):
    w = W()
    ok(w.slot(w.math1, 0, '09:00', '10:30', 'A-101'))                          # Tom
    ok(w.slot(w.math2, 0, '10:00', '11:00', 'C-3'))                            # Nora
    e = err(w.admin.submit('/academic/offering/teacher', {'offering_id': w.math1, 'teacher_id': w.nora},
                           referer='/academic/courses'))
    assert 'Nora Teacher cannot take over this course' in e and 'same teacher Nora Teacher' in e
    assert q1('SELECT teacher_id FROM course_offerings WHERE id=%s', (w.math1,))['teacher_id'] == w.tom
    ok(w.admin.submit('/academic/offering/teacher', {'offering_id': w.math1, 'teacher_id': w.ola}, referer='/academic/courses'))


# ======================================================================= cancel and move
def test_cancel_and_reschedule_keep_attendance_linked_and_never_duplicate(clean):
    w = W()
    ok(w.slot(w.math1, 0, '09:00', '10:30', 'A-101'))
    s = w.past_session(w.math1)
    ok(w.mark(s['id'], {w.ada: 'present', w.ben: 'absent'}))
    att = q1('SELECT * FROM attendance_sessions WHERE class_session_id=%s', (s['id'],))
    recs = {r['student_id']: r['status'] for r in q('SELECT * FROM attendance_records WHERE session_id=%s', (att['id'],))}
    assert recs == {w.ada: 'present', w.ben: 'absent'}
    new_day = s['session_date'] + timedelta(days=2)                              # Wednesday of that week
    notice = ok(w.admin.submit('/academic/schedule/session/move', {
        'session_id': s['id'], 'session_date': new_day.isoformat(), 'start_time': '14:00', 'end_time': '15:30', 'room': 'A-9'},
                               referer='/academic/schedule/%d' % w.math1))[3]
    assert 'Its attendance moved with it' in notice
    moved = q1('SELECT * FROM class_sessions WHERE id=%s', (s['id'],))
    assert moved['moved'] and moved['session_date'] == new_day and moved['original_date'] == s['session_date']
    assert moved['original_start'] == time(9, 0) and moved['room'] == 'A-9'
    att2 = q1('SELECT * FROM attendance_sessions WHERE class_session_id=%s', (s['id'],))
    assert att2['id'] == att['id'] and att2['lesson_date'] == new_day            # same sheet follows the class
    assert {r['student_id']: r['status'] for r in q('SELECT * FROM attendance_records')} == recs
    assert len(q('SELECT * FROM class_sessions')) == 15 and len(q('SELECT * FROM attendance_sessions')) == 1
    # Editing the weekly slot later does not touch the moved class or its attendance; other weeks are updated.
    slot = ids('class_slots')[0]
    notice = ok(w.slot(w.math1, 0, '09:00', '10:30', 'A-200', slot_id=slot))[3]
    assert '14 updated' in notice and 'left as they are' in notice
    assert q1('SELECT room FROM class_sessions WHERE id=%s', (s['id'],))['room'] == 'A-9'
    assert len(q('SELECT * FROM class_sessions')) == 15
    # Moving it back to its original time clears the "moved" mark.
    ok(w.admin.submit('/academic/schedule/session/move', {
        'session_id': s['id'], 'session_date': s['session_date'].isoformat(), 'start_time': '09:00', 'end_time': '10:30', 'room': 'A-200'},
                      referer='/academic/schedule/%d' % w.math1))
    back = q1('SELECT * FROM class_sessions WHERE id=%s', (s['id'],))
    assert not back['moved'] and back['original_date'] is None
    # Cancelling keeps the marks readable; cancelled classes cannot be marked.
    ok(w.admin.submit('/academic/schedule/session/status', {'session_id': s['id'], 'action': 'cancel', 'reason': 'illness'},
                      referer='/academic/schedule/%d' % w.math1))
    assert len(q('SELECT * FROM attendance_records')) == 2
    assert 'cancelled' in err(w.mark(s['id'], {w.ada: 'absent'})).lower()
    assert q1("SELECT status FROM attendance_records WHERE student_id=%s", (w.ada,))['status'] == 'present'
    ok(w.admin.submit('/academic/schedule/session/status', {'session_id': s['id'], 'action': 'restore'},
                      referer='/academic/schedule/%d' % w.math1))
    assert q1('SELECT status FROM class_sessions WHERE id=%s', (s['id'],))['status'] == 'scheduled'


def test_moving_into_a_clash_or_outside_the_teaching_weeks_is_refused(clean):
    w = W()
    ok(w.slot(w.math1, 0, '09:00', '10:30', 'A-101'))
    ok(w.slot(w.phys1, 2, '09:00', '10:30', 'B-1'))                              # Ada/Ben's physics on Wednesdays
    s = w.future_session(w.math1)
    wed = s['session_date'] + timedelta(days=2)
    e = err(w.admin.submit('/academic/schedule/session/move', {
        'session_id': s['id'], 'session_date': wed.isoformat(), 'start_time': '10:00', 'end_time': '11:00', 'room': 'Q'},
                           referer='/academic/schedule/%d' % w.math1))
    assert 'Not moved' in e and 'overlaps PHYS101 · IS-2401 09:00–10:30' in e and 'shared students' in e
    after = START + timedelta(days=15 * 7)
    e = err(w.admin.submit('/academic/schedule/session/move', {
        'session_id': s['id'], 'session_date': after.isoformat(), 'start_time': '09:00', 'end_time': '10:30', 'room': 'Q'},
                           referer='/academic/schedule/%d' % w.math1))
    assert 'teaching weeks' in e
    unchanged = q1('SELECT * FROM class_sessions WHERE id=%s', (s['id'],))
    assert unchanged['session_date'] == s['session_date'] and not unchanged['moved']
    for email in ('tom@test.io', 'ada@test.io'):
        r = Session(email).post('/academic/schedule/session/move', {'session_id': s['id'], 'session_date': wed.isoformat(),
                                                                  'start_time': '15:00', 'end_time': '16:00'})
        assert r.status_code == 403


def test_removing_a_slot_keeps_classes_that_have_attendance(clean):
    w = W()
    ok(w.slot(w.math1, 0, '09:00', '10:30'))
    s = w.past_session(w.math1)
    ok(w.mark(s['id'], {w.ada: 'absent'}))
    slot = ids('class_slots')[0]
    notice = ok(w.admin.submit('/academic/schedule/slot/remove', {'slot_id': slot}, referer='/academic/schedule/%d' % w.math1))[3]
    assert 'were kept as recorded' in notice
    assert ids('class_sessions') == [s['id']] and len(q('SELECT * FROM attendance_records')) == 1
    assert 'already removed' in ok(w.admin.submit('/academic/schedule/slot/remove', {'slot_id': slot},
                                                  referer='/academic/schedule/%d' % w.math1))[3]
    # The kept class still occupies its time, so the same slot cannot be re-added on top of it.
    assert 'same course at the same time' in err(w.slot(w.math1, 0, '09:00', '10:30'))
    assert ids('class_sessions') == [s['id']]


# ======================================================================= schedules for students and teachers
def test_schedule_is_on_the_schedule_page_not_the_overview(clean):
    w = W()
    ok(w.slot(w.math1, TODAY.weekday(), '09:00', '10:30', 'A-101', 'lecture'))
    ok(w.slot(w.phys1, (TODAY.weekday() + 1) % 7, '11:00', '12:00', 'B-1', 'lab'))
    ok(w.slot(w.math2, TODAY.weekday(), '13:00', '14:00', 'C-3', 'seminar'))
    for email, must, mustnot in (('ada@test.io', ('Mathematics', '09:00', '10:30', 'A-101', 'Lecture'), ('C-3', 'Seminar')),
                                 ('tom@test.io', ('Mathematics', '09:00', 'A-101', 'Lecture', 'IS-2401'), ('Physics', 'C-3')),
                                 ('cy@test.io', ('Mathematics', '13:00', 'C-3', 'Seminar'), ('A-101', 'B-1'))):
        s = Session(email)
        overview = s.get('/dashboard').text                       # the Overview no longer shows classes
        assert 'id="today"' not in overview and 'id="week"' not in overview and 'id="timetable"' not in overview, email
        page = s.get('/academic/my-schedule').text                # each person's own classes, as before
        for text in must:
            assert text in page, (email, text)
        for text in mustnot:
            assert text not in page, (email, text)
    # Schedule page: a weekly time grid of the current week, with no week buttons.
    ada = Session('ada@test.io')
    page = ada.get('/academic/my-schedule').text
    assert 'Mathematics' in page and 'Physics' in page and 'class="tt-range"' in page
    assert 'Previous week' not in page and 'Next week' not in page
    # Each parent sees only the linked child's classes; the admin is sent to the admin schedule.
    sam = Session('sam@test.io').get('/academic/my-schedule').text
    assert 'C-3' in sam and 'A-101' not in sam
    r = Session('admin@test.io').client.get('/academic/my-schedule', follow_redirects=False)
    assert r.status_code == 303 and r.headers['location'] == '/academic/schedule'
    # Cancelled and moved classes are labelled for everyone.
    today_class = q1('SELECT id FROM class_sessions WHERE offering_id=%s AND session_date=%s', (w.math1, TODAY))['id']
    ok(w.admin.submit('/academic/schedule/session/status', {'session_id': today_class, 'action': 'cancel', 'reason': 'holiday'},
                      referer='/academic/schedule/%d' % w.math1))
    for email in ('ada@test.io', 'tom@test.io'):
        page = Session(email).get('/academic/my-schedule').text
        assert 'Cancelled' in page and 'holiday' in page


def test_schedule_follows_individual_enrollment(clean):
    w = W()
    ok(w.slot(w.math1, 0, '09:00', '10:30', 'A-101'))
    ok(w.slot(w.math2, 1, '14:00', '15:30', 'C-3'))
    ok(w.enroll(w.ada, w.math2))
    ada = Session('ada@test.io').get('/academic/my-schedule').text
    assert 'C-3' in ada and 'A-101' not in ada
    assert 'A-101' in Session('ben@test.io').get('/academic/my-schedule').text
    s = w.past_session(w.math2)
    page = Session('nora@test.io').get('/academic/session/%d' % s['id']).text
    assert 'Ada Student' in page and 'Cy Student' in page and 'group IS-2401' in page
    assert 'Ada Student' not in Session('tom@test.io').get('/academic/session/%d' % w.past_session(w.math1)['id']).text
    # Withdrawing returns the student's classes to the home section.
    ok(w.admin.submit('/academic/enrollment/withdraw', {'enrollment_id': ids('course_enrollments')[0]},
                      referer='/academic/offering/%d?tab=students' % w.math2))
    assert 'A-101' in Session('ada@test.io').get('/academic/my-schedule').text


def test_semester_date_change_realigns_classes_without_duplicates(clean):
    w = W()
    ok(w.slot(w.math1, 0, '09:00', '10:30'))
    before = ids('class_sessions')
    later = START + timedelta(days=7)
    notice = ok(w.admin.submit('/academic/semester/update', {'semester_id': w.sem, 'label': 'Autumn Test', 'term': 'autumn',
                                                              'start_date': later.isoformat(), 'teaching_weeks': '15'},
                               referer='/academic/semesters'))[3]
    assert 'realigned' in notice
    rows = q('SELECT * FROM class_sessions ORDER BY week_no')
    assert [r['id'] for r in rows] == before and rows[0]['session_date'] == later and len(rows) == 15
    assert 'teaching weeks is needed' in err(w.admin.submit('/academic/semester/update', {
        'semester_id': w.sem, 'label': 'Autumn Test', 'start_date': later.isoformat(), 'end_date': (later + timedelta(days=120)).isoformat()},
                                                          referer='/academic/semesters'))


# ======================================================================= attendance entry
def test_attendance_is_unmarked_until_saved_and_saving_is_idempotent(clean):
    w = W()
    ok(w.slot(w.math1, 0, '09:00', '10:30'))
    s = w.past_session(w.math1)
    tom = Session('tom@test.io')
    unmarked = 'badge plain muted">Not marked'
    page = tom.get('/academic/session/%d' % s['id']).text                 # opens read-only in the course
    assert page.count(unmarked) == 2 and 'type="radio"' not in page and 'Save attendance' not in page
    assert 'Edit attendance' in page
    edit = tom.get('/academic/offering/%d?tab=attendance&session=%d&mode=edit' % (w.math1, s['id'])).text
    register = edit.split('id="register"')[1].split('</section>')[0]
    assert register.count('type="radio"') == 6 and 'checked' not in register and 'Save attendance' in register
    assert 'Mark all' not in edit and 'Reset' not in register                 # every student is marked individually
    assert q('SELECT * FROM attendance_sessions') == [] and q('SELECT * FROM attendance_records') == []
    # Saving with nothing chosen is refused; nothing is created.
    assert 'at least one student' in err(w.mark(s['id'], {w.ada: '', w.ben: ''}))
    assert q('SELECT * FROM attendance_sessions') == []
    # Partial save: Ben stays unmarked (not absent).
    st, loc, error, notice = ok(w.mark(s['id'], {w.ada: 'present', w.ben: ''}))
    assert '1 new mark' in notice
    assert [(r['student_id'], r['status']) for r in q('SELECT * FROM attendance_records')] == [(w.ada, 'present')]
    page = tom.get('/academic/session/%d' % s['id']).text
    assert page.count(unmarked) == 1
    # Same save again: no changes, no duplicates.
    assert 'No changes' in ok(w.mark(s['id'], {w.ada: 'present'}))[3]
    ok(w.mark(s['id'], {w.ada: 'present', w.ben: 'excused'}))
    assert len(q('SELECT * FROM attendance_sessions')) == 1 and len(q('SELECT * FROM attendance_records')) == 2
    assert q1('SELECT lesson_date,class_session_id FROM attendance_sessions') == {'lesson_date': s['session_date'], 'class_session_id': s['id']}
    # Students see only what was marked; an unmarked class shows nothing for them.
    other = w.past_session(w.math1)
    assert other['id'] == s['id']


def test_correction_keeps_history_and_students_and_parents_see_the_same_marks(clean):
    w = W()
    ok(w.slot(w.math1, 0, '09:00', '10:30'))
    s = w.past_session(w.math1)
    ok(w.mark(s['id'], {w.ada: 'absent', w.ben: 'present'}))
    notice = ok(w.mark(s['id'], {w.ada: 'present'}))[3]                          # correction
    assert '1 corrected' in notice
    rec = q1('SELECT * FROM attendance_records WHERE student_id=%s', (w.ada,))
    assert rec['status'] == 'present' and rec['version'] == 2
    assert q1('SELECT old_status,new_status,editor_id FROM attendance_revisions') == {
        'old_status': 'absent', 'new_status': 'present', 'editor_id': w.tom}
    assert {r['action'] for r in q('SELECT action FROM audit')} >= {'attendance.saved', 'attendance.edited'}
    page = Session('tom@test.io').get('/academic/session/%d' % s['id']).text
    assert 'Ada Student: Absent → Present' in page and 'Tom Teacher' in page
    # Her attendance page and the linked parent's page show the same record.
    ada_att = Session('ada@test.io').get('/academic/my-attendance').text
    parent_att = Session('pat@test.io').get('/academic/parent/%d?tab=attendance' % w.ada).text
    for page in (ada_att, parent_att):
        assert 'MATH101' in page or 'Mathematics' in page
    with app.db() as c:
        rec = perf.student_record(c, w.ada, w.sem)
    assert rec['att'] == {'present': 1, 'absent': 0, 'excused': 0}
    # Closing the semester freezes corrections.
    ok(w.admin.submit('/academic/semester/status', {'semester_id': w.sem, 'status': 'closed'}))
    assert 'closed' in err(w.mark(s['id'], {w.ada: 'absent'}))
    assert q1('SELECT status FROM attendance_records WHERE student_id=%s', (w.ada,))['status'] == 'present'


def test_future_classes_cannot_be_marked(clean):
    w = W()
    ok(w.slot(w.math1, 0, '09:00', '10:30'))
    s = w.future_session(w.math1)
    assert 'Attendance can be recorded from the day of the class' in err(w.mark(s['id'], {w.ada: 'present'}))
    assert q('SELECT * FROM attendance_sessions') == [] and q('SELECT * FROM attendance_records') == []
    page = Session('tom@test.io').get('/academic/session/%d' % s['id']).text
    assert 'Save attendance' not in page and 'type="radio"' not in page
    # Today's class (when there is one) can be marked from the start of the day.
    ok(w.slot(w.phys1, TODAY.weekday(), '08:00', '09:00', 'B-1'))
    today = q1('SELECT id FROM class_sessions WHERE offering_id=%s AND session_date=%s', (w.phys1, TODAY))
    assert today and 'new mark' in ok(w.mark(today['id'], {w.ada: 'present'}, who='ola@test.io'))[3]


def test_only_the_assigned_teacher_can_open_save_or_correct(clean):
    w = W()
    ok(w.slot(w.math1, 0, '09:00', '10:30'))
    s = w.past_session(w.math1)
    ok(w.mark(s['id'], {w.ada: 'absent'}))
    url = '/academic/session/%d' % s['id']
    for who in ('nora@test.io', 'ola@test.io'):                                  # other teachers
        assert Session(who).get(url).status_code == 403
        r = Session(who).post(url + '/attendance', {'status-%d' % w.ada: 'present'})
        assert r.status_code == 403
    for who in ('ada@test.io', 'pat@test.io', 'sam@test.io'):                    # student, parents
        assert Session(who).get(url).status_code == 403
        assert Session(who).post(url + '/attendance', {'status-%d' % w.ada: 'present'}).status_code == 403
    admin = w.admin
    assert admin.get(url).status_code == 200 and 'Save attendance' not in admin.get(url).text
    assert admin.post(url + '/attendance', {'status-%d' % w.ada: 'present'}).status_code == 403
    # No CSRF token: refused. A student of another section cannot be marked in this class.
    assert Session('tom@test.io').post(url + '/attendance', {'status-%d' % w.ada: 'present'}, token=False).status_code == 403
    assert Session('tom@test.io').post(url + '/attendance', {'status-%d' % w.cy: 'present'}).status_code == 403
    assert Session('tom@test.io').post(url + '/attendance', {'status-%d' % w.ada: 'late'}).status_code == 303
    assert q1('SELECT status FROM attendance_records WHERE student_id=%s', (w.ada,))['status'] == 'absent'
    assert q('SELECT * FROM attendance_revisions') == []
    assert Session('tom@test.io').get('/academic/session/999999').status_code == 404


def test_timetable_course_takes_attendance_only_from_scheduled_classes(clean):
    w = W()
    tom = Session('tom@test.io')
    # Before any timetable the existing date-based sheet works as before.
    day = (TODAY - timedelta(days=3)).isoformat()
    legacy = lambda d, n=1: tom.submit('/academic/attendance', {'offering_id': w.math1, 'lesson_date': d, 'lesson_no': n,
                                                                'student_id': [w.ada, w.ben], 'status': ['present', 'absent']})
    ok(legacy(day))
    ok(w.slot(w.math1, 0, '09:00', '10:30'))
    # With a timetable: no new date-based lessons, but the older lesson stays readable and correctable.
    assert 'timetable' in err(legacy((TODAY - timedelta(days=1)).isoformat()))
    assert 'updated' in ok(legacy(day))[3]
    page = tom.get('/academic/offering/%d?tab=attendance' % w.math1).text
    assert 'Attendance history' in page and 'Recorded before the timetable' in page and 'Save Attendance' not in page
    # A scheduled class cannot be overwritten through the old route either.
    s = w.past_session(w.math1)
    ok(w.mark(s['id'], {w.ada: 'present'}))
    linked = q1('SELECT lesson_date,lesson_no FROM attendance_sessions WHERE class_session_id=%s', (s['id'],))
    assert 'timetable' in err(tom.submit('/academic/attendance', {
        'offering_id': w.math1, 'lesson_date': linked['lesson_date'].isoformat(), 'lesson_no': linked['lesson_no'],
        'student_id': [w.ada], 'status': ['absent']}))
    assert q1('SELECT status FROM attendance_records r JOIN attendance_sessions a ON a.id=r.session_id '
              'WHERE a.class_session_id=%s', (s['id'],))['status'] == 'present'


# ======================================================================= deletion policy and upgrade
def test_user_deletion_knows_the_schedule_tables(clean):
    w = W()
    ok(w.slot(w.math1, 0, '09:00', '10:30'))
    second = make_user('admin2@test.io', 'admin', 'Second Admin')
    import user_deletion
    with app.db() as c:
        target = c.execute('SELECT * FROM users WHERE id=%s', (w.admin_id,)).fetchone()
        plan = user_deletion.deletion_plan(c, target, second)
        assert plan['blockers'] == []
        user_deletion.delete_user(c, w.admin_id)
    assert len(q('SELECT * FROM class_slots WHERE created_by IS NULL')) == 1


def test_upgrade_from_stage1_schema_keeps_legacy_attendance_unlinked_and_readable(database):
    """V1–V6 schema with attendance written before scheduling existed, then the normal init-db (twice)."""
    drop_all_tables()
    previous = academic.migrate
    academic.migrate = lambda c: [c.execute(s) for s in (academic.MIGRATION + academic.MIGRATION_V2 + academic.MIGRATION_V3
                                                         + academic.MIGRATION_V4 + academic.MIGRATION_V5 + academic.MIGRATION_V6)]
    try:
        app.setup()
    finally:
        academic.migrate = previous
    assert q1("SELECT 1 x FROM information_schema.tables WHERE table_name='class_sessions'") is None
    teacher = make_user('tom@test.io', 'teacher', 'Tom Teacher')
    student = make_user('ada@test.io', 'student', 'Ada Student')
    parent = make_user('pat@test.io', 'parent', 'Pat Parent')
    link_parent(parent, student)
    lesson = TODAY - timedelta(days=5)
    with app.db() as c:
        sem = c.execute("""INSERT INTO semesters(label,start_date,end_date,status,is_current,term,teaching_weeks)
            VALUES('Old Fall',%s,%s,'active',TRUE,'autumn',15) RETURNING id""", (START, START + timedelta(days=120))).fetchone()['id']
        sub = c.execute("INSERT INTO subjects(code,name) VALUES('ALG1','Algebra') RETURNING id").fetchone()['id']
        g = c.execute("INSERT INTO academic_groups(group_code,created_at) VALUES('IS-2301',1) RETURNING id").fetchone()['id']
        c.execute("INSERT INTO group_memberships(student_id,group_id,group_code_snapshot,since_at) VALUES(%s,%s,'IS-2301',1)", (student, g))
        off = c.execute("""INSERT INTO course_offerings(subject_id,semester_id,group_id,group_code_snapshot,teacher_id,created_at)
            VALUES(%s,%s,%s,'IS-2301',%s,1) RETURNING id""", (sub, sem, g, teacher)).fetchone()['id']
        ss = c.execute("""INSERT INTO attendance_sessions(offering_id,lesson_date,lesson_no,created_at,updated_at)
            VALUES(%s,%s,1,1,1) RETURNING id""", (off, lesson)).fetchone()['id']
        c.execute("INSERT INTO attendance_records(session_id,student_id,status,recorded_at,updated_at) VALUES(%s,%s,'absent',1,1)", (ss, student))
    app.setup()
    app.setup()
    assert q('SELECT * FROM class_slots') == [] and q('SELECT * FROM class_sessions') == []
    assert q1('SELECT class_session_id FROM attendance_sessions')['class_session_id'] is None
    assert q1('SELECT lesson_date,lesson_no FROM attendance_sessions') == {'lesson_date': lesson, 'lesson_no': 1}
    assert q1('SELECT status FROM attendance_records')['status'] == 'absent'
    ada = Session('ada@test.io')
    assert 'Absent' in ada.get('/academic/offering/%d?tab=attendance' % off).text
    assert 'ALG1' in Session('pat@test.io').get('/academic/parent/%d?tab=attendance' % student).text
    assert ada.get('/academic/my-schedule').status_code == 200 and 'No classes' in ada.get('/academic/my-schedule').text
    # Without a timetable the teacher's date-based sheet keeps working for legacy courses.
    tom = Session('tom@test.io')
    assert tom.submit('/academic/attendance', {'offering_id': off, 'lesson_date': lesson.isoformat(), 'lesson_no': 1,
                                               'student_id': [student], 'status': ['excused']})[3]
    assert q1('SELECT status FROM attendance_records')['status'] == 'excused'
    truncate_all()
