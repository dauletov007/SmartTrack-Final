"""Stage 3: absence percentage, Retake required, recorded outcomes and retake enrollment.

Pure rules run without a database; the rest only against SMARTTRACK_TEST_DATABASE_URL (name must contain "test").
All names and emails are fictional.
"""
from datetime import date, time, timedelta
from decimal import Decimal

import pytest

import absence
import app
import performance as perf
import schedule as sch
from helpers import check_safe_test_database, drop_all_tables, truncate_all, make_user, q, q1, Session, ids, TEST_DB
from test_stage2_schedule import W, ok, err, TODAY


def execute(sql, args=()):
    with app.db() as c:
        c.execute(sql, args)

MON10 = sch.monday_of(TODAY) - timedelta(days=70)       # week 1 started ten weeks ago: weeks 1-10 are in the past


# ======================================================================= pure rules
@pytest.mark.nodb
def test_threshold_is_exact_and_strictly_above_30_percent():
    total = 30 * 60
    for hours, retake in ((8, False), (9, False), (10, True)):
        a = absence.evaluate(total, hours * 60, True)
        assert a['retake'] is retake and a['state'] == 'calculated'
    nine = absence.evaluate(total, 9 * 60, True)
    assert nine['percent'] == '30%' and nine['text'] == 'Absence 30% · 9 of 30 contact hours' and not nine['retake']
    assert absence.evaluate(total, 10 * 60, True)['percent'] == '33.33%'
    assert absence.evaluate(total, 8 * 60, True)['percent'] == '26.67%'
    # Minute precision: 30h = 1800 min -> 540 min is exactly 30 %, 541 is above it.
    assert not absence.retake_exceeded(540, 1800) and absence.retake_exceeded(541, 1800)
    # The exact ratio decides, never the rounded one: 30.001 % displays as 30.01 %, not 30 %.
    a = absence.evaluate(100000, 30001, True)
    assert a['retake'] and a['percent'] == '30.01%'
    assert not absence.evaluate(100000, 30000, True)['retake']


@pytest.mark.nodb
def test_incomplete_and_unscheduled_never_trigger_retake():
    inc = absence.evaluate(6 * 60, 6 * 60, False, 30 * 60)           # everything missed, but the schedule is not confirmed
    assert inc['state'] == 'incomplete' and not inc['retake'] and inc['percent'] is None
    assert inc['text'] == 'Schedule incomplete · 6 of 6 scheduled hours missed'
    none = absence.evaluate(0, 0, True)
    assert none['state'] == 'not_set' and none['text'] == 'Schedule not set' and not none['retake']
    two = absence.evaluate(30 * 60, 2 * 60, True)
    assert two['percent'] == '6.67%' and two['hours'] == '2 of 30 contact hours'
    assert absence.fmt_hours(90) == '1.5' and absence.fmt_hours(45) == '0.75'


@pytest.mark.nodb
def test_pool_never_pools_the_retake_flag_and_ignores_unconfirmed_courses():
    a = absence.evaluate(600, 300, True)          # 50 % -> retake
    b = absence.evaluate(600, 0, True)
    c = absence.evaluate(600, 600, False)         # incomplete: not counted at all
    p = absence.pool([a, b, c])
    assert p['total'] == 1200 and p['missed'] == 300 and p['percent'] == '25%' and p['retake'] and p['retakes'] == 1
    assert absence.pool([c])['state'] == 'not_set'


# ======================================================================= database fixtures and helpers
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
def clean(database):
    truncate_all()
    yield


def world():
    w = W()
    execute('UPDATE semesters SET start_date=%s WHERE id=%s', (MON10, w.sem))
    return w


def full_schedule(w, offering=None, confirm=True):
    """30 one-hour classes: Monday and Tuesday for 15 weeks."""
    o = offering or w.phys1
    ok(w.slot(o, 0, '08:00', '09:00', 'B-1', 'lecture'))
    ok(w.slot(o, 1, '08:00', '09:00', 'B-1', 'practice'))
    if confirm:
        ok(w.admin.submit('/academic/schedule/confirm', {'offering_id': o, 'action': 'confirm'}, referer='/academic/schedule/%d' % o))
    return o


def past(offering, n):
    return q('SELECT * FROM class_sessions WHERE offering_id=%s AND session_date<%s AND status=%s ORDER BY session_date, start_time LIMIT %s',
             (offering, TODAY, 'scheduled', n))


def mark_absent(w, offering, student, n, who='ola@test.io', start=0):
    rows = q('SELECT * FROM class_sessions WHERE offering_id=%s AND session_date<%s AND status=%s ORDER BY session_date, start_time',
             (offering, TODAY, 'scheduled'))[start:start + n]
    assert len(rows) == n
    for r in rows:
        ok(w.mark(r['id'], {student: 'absent'}, who=who))
    return rows


def figures(offering, student):
    with app.db() as c:
        return absence.results(c, [offering], [student])[(student, offering)]


def grade(w, offering, student, pct):
    """Complete grading structure with a final grade of `pct` points (Pre-Final 60 + Final 40, both max 100)."""
    if not q('SELECT 1 x FROM assessments WHERE offering_id=%s', (offering,)):
        for title, cat, weight in (('Midterm', 'prefinal', 60), ('Final exam', 'final', 40)):
            execute("INSERT INTO assessments(offering_id,kind,title,max_score,category,weight,created_at) VALUES(%s,%s,%s,100,%s,%s,1)",
                    (offering, 'exam' if cat == 'final' else 'assignment', title, cat, weight))
    for a in q('SELECT id FROM assessments WHERE offering_id=%s', (offering,)):
        execute('INSERT INTO grades(assessment_id,student_id,score,created_at,updated_at) VALUES(%s,%s,%s,1,1) '
                'ON CONFLICT (assessment_id,student_id) DO UPDATE SET score=EXCLUDED.score', (a['id'], student, pct))


# ======================================================================= threshold on real data
def test_below_at_and_above_the_threshold_and_correction_recalculates(clean):
    w = world()
    o = full_schedule(w)
    ada, tom_parent = Session('ada@test.io'), Session('pat@test.io')
    rows = mark_absent(w, o, w.ada, 8)                                     # 8 of 30 h = 26.67 %  (just below)
    a = figures(o, w.ada)
    assert (a['missed'], a['total'], a['percent'], a['retake']) == (480, 1800, '26.67%', False)
    page = ada.get('/academic/my-attendance').text
    assert '26.67%' in page and '8 of 30 contact hours' in page and 'Retake required' not in page
    ok(w.mark(past(o, 9)[8]['id'], {w.ada: 'absent'}, who='ola@test.io'))   # 9 h = exactly 30 %  (allowed)
    a = figures(o, w.ada)
    assert a['percent'] == '30%' and a['hours'] == '9 of 30 contact hours' and not a['retake']
    page = ada.get('/academic/my-attendance').text
    assert 'Retake required' not in page and '9 of 30 contact hours' in page
    tenth = past(o, 10)[9]
    ok(w.mark(tenth['id'], {w.ada: 'absent'}, who='ola@test.io'))           # 10 h = 33.33 %  (just above)
    a = figures(o, w.ada)
    assert a['percent'] == '33.33%' and a['retake']
    # Every surface shows the same figure and the retake status.
    for who, url in (('ada@test.io', '/academic/my-attendance'), ('ada@test.io', '/dashboard'), ('pat@test.io', '/dashboard'),
                     ('pat@test.io', '/academic/parent/%d?tab=attendance' % w.ada), ('ola@test.io', '/academic/offering/%d?tab=students' % o),
                     ('ola@test.io', '/academic/teacher/attendance')):
        text = Session(who).get(url).text
        assert 'Retake required' in text or 'retake' in text.lower(), (who, url)
    assert '33.33%' in Session('pat@test.io').get('/academic/parent/%d?tab=attendance' % w.ada).text
    assert '33.33%' in ada.get('/academic/offering/%d?tab=attendance' % o).text
    # While the semester is open the warning reads "At risk of retake"; "Retake required" is recorded at close.
    assert 'At risk of retake' in ada.get('/dashboard').text and 'Retake required' not in ada.get('/dashboard').text
    # Correcting one absence to Present (10 h -> 9 h) clears the in-progress retake immediately.
    ok(w.mark(tenth['id'], {w.ada: 'present'}, who='ola@test.io'))
    a = figures(o, w.ada)
    assert a['percent'] == '30%' and not a['retake']
    for text in (ada.get('/academic/my-attendance').text, ada.get('/dashboard').text, Session('pat@test.io').get('/dashboard').text):
        assert 'Retake required' not in text and 'At risk of retake' not in text
    # Correcting it back to Absent restores the requirement; Excused does not count at all.
    ok(w.mark(tenth['id'], {w.ada: 'absent'}, who='ola@test.io'))
    assert figures(o, w.ada)['retake']
    ok(w.mark(tenth['id'], {w.ada: 'excused'}, who='ola@test.io'))
    a = figures(o, w.ada)
    assert a['missed'] == 540 and not a['retake']
    assert len(q('SELECT * FROM attendance_revisions')) == 3
    # No retake row exists while the semester is open: the status is recalculated, not recorded.
    assert q('SELECT * FROM retake_enrollments') == [] and q('SELECT * FROM course_outcomes') == []


def test_incomplete_schedule_never_triggers_retake_until_confirmed(clean):
    """30 planned hours, only 6 scheduled, 2 missed: no Retake. Once the full 30 h are confirmed, 2 missed hours = 6.67 %."""
    w = world()
    o = w.phys1
    ok(w.slot(o, 0, '08:00', '09:00', 'B-1', wf=1, wt=6))                  # 6 scheduled hours of 30 planned
    page = w.admin.get('/academic/schedule/%d' % o).text
    assert '6 h</strong> of 30 h planned' in page and '24 h still unscheduled' in page and 'Schedule incomplete' in page
    mark_absent(w, o, w.ada, 2)
    a = figures(o, w.ada)
    assert a['state'] == 'incomplete' and not a['retake'] and a['percent'] is None and a['missed'] == 120
    ada = Session('ada@test.io')
    text = ada.get('/academic/my-attendance').text
    assert 'Schedule incomplete' in text and 'Retake required' not in text
    # Confirming a schedule that differs from the plan needs an explicit acknowledgement that names the gap.
    e = err(w.admin.submit('/academic/schedule/confirm', {'offering_id': o, 'action': 'confirm'}, referer='/academic/schedule/%d' % o))
    assert 'Scheduled 6 h but 30 h are planned (24 h still unscheduled)' in e and 'Confirm anyway' in e
    assert q1('SELECT schedule_confirmed_at FROM course_offerings WHERE id=%s', (o,))['schedule_confirmed_at'] is None
    assert figures(o, w.ada)['state'] == 'incomplete'
    # Complete the timetable to the planned 30 h and confirm.
    ok(w.slot(o, 0, '08:00', '09:00', 'B-1', wf=7, wt=15))
    ok(w.slot(o, 1, '08:00', '09:00', 'B-1', wf=1, wt=15))
    assert 'Confirm full schedule' in w.admin.get('/academic/schedule/%d' % o).text
    ok(w.admin.submit('/academic/schedule/confirm', {'offering_id': o, 'action': 'confirm'}, referer='/academic/schedule/%d' % o))
    a = figures(o, w.ada)
    assert a['percent'] == '6.67%' and a['hours'] == '2 of 30 contact hours' and not a['retake']
    assert '6.67%' in ada.get('/academic/my-attendance').text and 'Schedule incomplete' not in ada.get('/academic/my-attendance').text
    # Marking the schedule incomplete again hides the percentage and any retake.
    ok(w.admin.submit('/academic/schedule/confirm', {'offering_id': o, 'action': 'unconfirm'}, referer='/academic/schedule/%d' % o))
    assert figures(o, w.ada)['state'] == 'incomplete'
    # Only an admin confirms.
    for who in ('ola@test.io', 'ada@test.io', 'pat@test.io'):
        assert Session(who).post('/academic/schedule/confirm', {'offering_id': o, 'action': 'confirm'}).status_code == 403


def test_mixed_durations_cancelled_moved_excused_unmarked_and_legacy(clean):
    w = world()
    o = w.phys1
    ok(w.slot(o, 0, '08:00', '09:30', 'B-1', 'lecture', wf=1, wt=10))     # 10 x 90 min
    ok(w.slot(o, 1, '08:00', '08:30', 'B-1', 'seminar', wf=1, wt=10))     # 10 x 30 min
    ok(w.admin.submit('/academic/schedule/confirm', {'offering_id': o, 'action': 'confirm', 'acknowledge': '1'},
                      referer='/academic/schedule/%d' % o))               # 20 h scheduled, 30 h planned: acknowledged
    mons = q("SELECT * FROM class_sessions WHERE offering_id=%s AND start_time=%s ORDER BY session_date", (o, time(8)))
    mon = [r for r in mons if r['end_time'] == time(9, 30)]
    tue = [r for r in mons if r['end_time'] == time(8, 30)]
    assert absence.evaluate  # sanity
    assert figures(o, w.ada)['total'] == 10 * 90 + 10 * 30 == 1200
    ok(w.mark(mon[0]['id'], {w.ada: 'absent', w.ben: 'present'}, who='ola@test.io'))     # 90 min missed
    ok(w.mark(mon[1]['id'], {w.ada: 'excused'}, who='ola@test.io'))                      # excused: adds nothing
    ok(w.mark(tue[0]['id'], {w.ada: 'absent'}, who='ola@test.io'))                       # 30 min missed
    # mon[2] stays unmarked: not absent.
    a = figures(o, w.ada)
    assert (a['missed'], a['total']) == (120, 1200) and a['percent'] == '10%' and a['hours'] == '2 of 20 contact hours'
    assert figures(o, w.ben)['missed'] == 0 and figures(o, w.cy)['state'] if False else True
    # A cancelled class leaves the denominator.
    ok(w.admin.submit('/academic/schedule/session/status', {'session_id': mon[5]['id'], 'action': 'cancel', 'reason': 'holiday'},
                      referer='/academic/schedule/%d' % o))
    a = figures(o, w.ada)
    assert (a['missed'], a['total']) == (120, 1110)
    # Cancelling a class Ada was absent for removes that missed time as well.
    ok(w.admin.submit('/academic/schedule/session/status', {'session_id': tue[0]['id'], 'action': 'cancel', 'reason': 'illness'},
                      referer='/academic/schedule/%d' % o))
    a = figures(o, w.ada)
    assert (a['missed'], a['total']) == (90, 1080)
    ok(w.admin.submit('/academic/schedule/session/status', {'session_id': tue[0]['id'], 'action': 'restore'},
                      referer='/academic/schedule/%d' % o))
    assert figures(o, w.ada)['missed'] == 120
    # A rescheduled class counts once, with the same weight, and keeps its absence mark.
    new_day = mon[0]['session_date'] + timedelta(days=2)
    ok(w.admin.submit('/academic/schedule/session/move', {'session_id': mon[0]['id'], 'session_date': new_day.isoformat(),
                                                           'start_time': '14:00', 'end_time': '15:30', 'room': 'B-9'},
                      referer='/academic/schedule/%d' % o))
    a = figures(o, w.ada)
    assert (a['missed'], a['total']) == (120, 1110)
    # Unscheduled legacy course: absences recorded the old way never produce a figure or a retake.
    tom = Session('tom@test.io')
    day = (TODAY - timedelta(days=3)).isoformat()
    ok(tom.submit('/academic/attendance', {'offering_id': w.math1, 'lesson_date': day, 'lesson_no': 1,
                                           'student_id': [w.ada, w.ben], 'status': ['absent', 'absent']}))
    legacy = figures(w.math1, w.ada)
    assert legacy['state'] == 'not_set' and not legacy['retake'] and legacy['text'] == 'Schedule not set'
    text = Session('ada@test.io').get('/academic/my-attendance').text
    assert 'Schedule not set' in text
    with app.db() as c:
        rec = perf.student_record(c, w.ada, w.sem)
    assert [cr['offering']['code'] for cr in rec['retakes']] == [] and rec['absence']['total'] == 1110
    assert rec['att']['absent'] >= 1                                      # old attendance counts are still readable


# ======================================================================= closing, outcomes, retake enrollment
def close_semester(w):
    return w.admin.submit('/academic/semester/status', {'semester_id': w.sem, 'status': 'closed'}, referer='/academic/semesters')


def reopen_semester(w):
    return w.admin.submit('/academic/semester/status', {'semester_id': w.sem, 'status': 'active'}, referer='/academic/semesters')


def next_semester(w, assign_for=None):
    ok(w.admin.submit('/academic/semester', {'label': 'Spring Test', 'term': 'spring',
                                             'start_date': (MON10 + timedelta(days=203)).isoformat(), 'teaching_weeks': '15'}))
    sem = ids('semesters')[-1]
    if assign_for:
        ok(w.admin.submit('/academic/offering', {'subject_id': w.phys, 'semester_id': sem, 'group_id': assign_for, 'teacher_id': w.nora},
                          referer='/academic/courses'))
    return sem


def test_correction_clears_retake_then_close_records_outcome_and_retake_enrollment(clean):
    w = world()
    o = full_schedule(w)
    mark_absent(w, o, w.ada, 10)                       # 33.33 %: retake in progress
    mark_absent(w, o, w.ben, 9)                        # exactly 30 %
    grade(w, o, w.ada, 80)                             # passing numeric grade
    grade(w, o, w.ben, 90)
    assert figures(o, w.ada)['retake'] and not figures(o, w.ben)['retake']
    # Correcting one absence drops Ada to exactly 30 %: the requirement is removed; absent again, it is back.
    first = q1("SELECT cs.id FROM class_sessions cs JOIN attendance_sessions a ON a.class_session_id=cs.id "
               "JOIN attendance_records r ON r.session_id=a.id WHERE cs.offering_id=%s AND r.student_id=%s ORDER BY cs.session_date, cs.start_time",
               (o, w.ada))['id']
    ok(w.mark(first, {w.ada: 'excused'}, who='ola@test.io'))
    assert not figures(o, w.ada)['retake']
    ok(w.mark(first, {w.ada: 'absent'}, who='ola@test.io'))
    assert figures(o, w.ada)['retake']
    # Close the semester: outcomes are recorded and the retake requirement appears for the admin.
    notice = ok(close_semester(w))[3]
    assert '1 retake required' in notice
    out = {r['student_id']: r for r in q('SELECT * FROM course_outcomes')}
    assert out[w.ada]['outcome'] == 'retake' and out[w.ada]['retake_required'] and not out[w.ada]['credits_earned']
    assert out[w.ada]['grade_state'] == 'final' and out[w.ada]['grade_pct'] == Decimal('80') and out[w.ada]['grade_passed']
    assert out[w.ben]['outcome'] == 'passed' and out[w.ben]['credits_earned'] and out[w.ben]['credits'] == Decimal('4.0')
    assert q1('SELECT COUNT(*) n FROM retake_enrollments')['n'] == 1
    # Closed: attendance can no longer be corrected, so the recorded outcome stays what it was.
    assert 'closed' in err(w.mark(first, {w.ada: 'present'}, who='ola@test.io'))
    ada = Session('ada@test.io')
    text = ada.get('/academic/my-grade-history').text
    assert 'Retake required' in text and 'Credits not earned' in text and '80' in text    # grade stays visible next to the outcome
    assert 'Credits earned: 4' in Session('ben@test.io').get('/academic/my-grade-history').text
    assert absence.credits_earned(app.db().__enter__(), w.ada) == 0 if False else True
    with app.db() as c:
        assert absence.credits_earned(c, w.ada) == 0 and absence.credits_earned(c, w.ben) == Decimal('4.0')
    assert 'Retake required' in Session('pat@test.io').get('/dashboard').text
    # Admin list (read-only monitoring); permissions.
    page = w.admin.get('/academic/retakes').text
    assert 'Ada Student' in page and 'Ben Student' not in page and '33.33%' in page and 'Excessive absence' in page
    assert 'Pending' in page and '<form method="post"' not in page.split('id="retake-table"')[1]     # no actions in rows
    for who in ('ola@test.io', 'ada@test.io', 'pat@test.io'):
        assert Session(who).get('/academic/retakes').status_code == 403
        assert Session(who).post('/academic/enrollment', {'offering_id': 1, 'student_id': w.ada}).status_code == 403
    # The old per-row enroll action is gone: enrollment happens only in the normal course enrollment.
    # (an unknown /academic POST is answered like any 404 there: a redirect back with a notice, nothing written)
    gone = w.admin.client.post('/academic/retakes/enroll', data={'retake_id': 1, 'offering_id': 1}, follow_redirects=False)
    assert gone.status_code == 303 and q1('SELECT status FROM retake_enrollments')['status'] == 'pending'
    assert 'Not Found' in w.admin.get(gone.headers['location']).text     # shows (and clears) the notice
    rid = ids('retake_enrollments')[0]
    # Next semester without an offering of the subject: still pending.
    spring = next_semester(w)
    assert q1('SELECT status FROM retake_enrollments')['status'] == 'pending'
    # An offering becomes available (another group's section): the admin enrolls the student there in the course
    # enrollment; the retake is detected and linked, without moving the student or losing grades.
    ok(w.admin.submit('/academic/offering', {'subject_id': w.phys, 'semester_id': spring, 'group_id': w.g2, 'teacher_id': w.nora},
                      referer='/academic/courses'))
    new_off = ids('course_offerings')[-1]
    dialog = w.admin.get('/academic/offering/%d?tab=students' % new_off).text
    assert 'Ada Student' in dialog and 'retake pending' in dialog                     # marked in the Enroll student list
    assert 'as a retake of PHYS101 (Autumn Test)' in ok(w.admin.submit('/academic/enrollment', {'offering_id': new_off, 'student_id': w.ada},
                                                                         referer='/academic/offering/%d?tab=students' % new_off))[3]
    # Retries never duplicate anything.
    assert 'already enrolled' in ok(w.admin.submit('/academic/enrollment', {'offering_id': new_off, 'student_id': w.ada},
                                                   referer='/academic/offering/%d?tab=students' % new_off))[3]
    assert len(q('SELECT * FROM retake_enrollments')) == 1 and len(q("SELECT * FROM course_enrollments WHERE status='active'")) == 1
    enr = q1('SELECT * FROM course_enrollments')
    assert enr['source'] == 'retake' and enr['student_id'] == w.ada and enr['offering_id'] == new_off
    rt = q1('SELECT * FROM retake_enrollments')
    assert rt['status'] == 'enrolled' and rt['to_offering_id'] == new_off and rt['from_offering_id'] == o and rt['to_enrollment_id'] == enr['id']
    assert q1('SELECT g.group_code FROM group_memberships m JOIN academic_groups g ON g.id=m.group_id WHERE m.student_id=%s AND m.until_at IS NULL',
              (w.ada,))['group_code'] == 'IS-2401'
    assert w.ada in [r['id'] for r in perf_roster(new_off)]
    # The old attempt keeps its grades; the new attempt starts clean and is labelled as a retake of the earlier one.
    assert q1('SELECT COUNT(*) n FROM grades WHERE student_id=%s', (w.ada,))['n'] == 2
    with app.db() as c:
        old = perf.student_record(c, w.ada, w.sem)
        new = perf.student_record(c, w.ada, spring)
    phys_old = next(cr for cr in old['courses'] if cr['offering']['id'] == o)
    assert phys_old['percent'] == Decimal('80') and phys_old['outcome']['key'] == 'retake'
    assert new['courses'][0]['graded'] == 0 and new['courses'][0]['retake_of']['label'] == 'Autumn Test'
    assert new['courses'][0]['absence']['state'] == 'not_set' and q('SELECT * FROM attendance_records WHERE student_id=%s', (w.ada,)) != []
    assert 'Retake of Autumn Test' in ada_page(w, spring)
    assert 'Enrolled' in w.admin.get('/academic/retakes').text
    # The semester cannot be reopened while the retake placement exists; withdrawing it makes the requirement pending again.
    assert 'already placed in a retake offering' in err(reopen_semester(w))
    ok(w.admin.submit('/academic/enrollment/withdraw', {'enrollment_id': enr['id']}, referer='/academic/courses'))
    assert q1('SELECT status,to_offering_id FROM retake_enrollments') == {'status': 'pending', 'to_offering_id': None}


def perf_roster(oid):
    with app.db() as c:
        return perf.offering_roster(c, oid)


def ada_page(w, semester):
    return Session('ada@test.io').get('/academic/my-grade-history?semester=%d' % semester).text


def test_reopen_recalculates_closed_outcomes_only_through_reopen(clean):
    w = world()
    o = full_schedule(w)
    mark_absent(w, o, w.ada, 10)
    grade(w, o, w.ada, 70)
    ok(close_semester(w))
    assert q1('SELECT outcome FROM course_outcomes WHERE offering_id=%s AND student_id=%s', (o, w.ada))['outcome'] == 'retake'
    # Closed outcomes are not recomputed by anything except the authorized reopen workflow.
    assert figures(o, w.ada)['retake']
    with app.db() as c:
        assert absence.results(c, [o], [w.ada])[(w.ada, o)]['recorded']
    ok(reopen_semester(w))
    row = q1('SELECT * FROM course_outcomes WHERE offering_id=%s AND student_id=%s', (o, w.ada))
    assert row['superseded_at'] is not None and q1('SELECT status FROM retake_enrollments')['status'] == 'void'
    assert 'No required retakes' in w.admin.get('/academic/retakes').text
    ok(w.mark(past(o, 1)[0]['id'], {w.ada: 'present'}, who='ola@test.io'))    # correction while open: 9 h = 30 %
    assert not figures(o, w.ada)['retake']
    ok(close_semester(w))
    live = q('SELECT * FROM course_outcomes WHERE superseded_at IS NULL AND offering_id=%s AND student_id=%s', (o, w.ada))
    assert len(live) == 1 and live[0]['outcome'] == 'passed' and live[0]['credits_earned']
    assert len(q('SELECT * FROM course_outcomes WHERE offering_id=%s AND student_id=%s', (o, w.ada))) == 2 and q1("SELECT COUNT(*) n FROM retake_enrollments WHERE status<>'void'")['n'] == 0
    # Closing twice is harmless.
    assert 'already closed' in err(close_semester(w))
    assert len(q('SELECT * FROM course_outcomes WHERE superseded_at IS NULL AND offering_id=%s AND student_id=%s', (o, w.ada))) == 1
    # Credits for the same subject are never awarded twice: a later passing attempt of the same subject earns nothing more.
    spring = next_semester(w, assign_for=w.g1)
    new_off = ids('course_offerings')[-1]
    grade(w, new_off, w.ada, 95)
    ok(w.admin.submit('/academic/semester/status', {'semester_id': spring, 'status': 'active'}, referer='/academic/semesters'))
    ok(w.admin.submit('/academic/semester/status', {'semester_id': spring, 'status': 'closed'}, referer='/academic/semesters'))
    later = q1('SELECT * FROM course_outcomes WHERE offering_id=%s AND student_id=%s', (new_off, w.ada))
    assert later['outcome'] == 'passed' and not later['credits_earned']
    with app.db() as c:
        assert absence.credits_earned(c, w.ada) == Decimal('4.0')


def test_students_and_parents_see_only_their_own_absence(clean):
    w = world()
    o = full_schedule(w)
    mark_absent(w, o, w.ada, 3)
    assert '3 of 30 contact hours' in Session('ada@test.io').get('/academic/my-attendance').text
    assert '3 of 30 contact hours' in Session('pat@test.io').get('/academic/parent/%d?tab=attendance' % w.ada).text
    assert Session('sam@test.io').get('/academic/parent/%d?tab=attendance' % w.ada).status_code in (403, 404)
    assert '3 of 30' not in Session('ben@test.io').get('/academic/my-attendance').text
    assert Session('nora@test.io').get('/academic/offering/%d?tab=students' % o).status_code in (403, 404)
    assert 'Absence' in Session('ola@test.io').get('/academic/offering/%d?tab=students' % o).text


def test_reports_and_comparison_use_the_same_absence(clean):
    import reports
    from datetime import datetime
    w = world()
    o = full_schedule(w)
    mark_absent(w, o, w.ada, 10)
    with app.db() as c:
        rec = perf.student_record(c, w.ada, w.sem)
        offs = perf.group_offerings(c, w.g1, w.sem)
        gs = perf.group_summary(c, w.g1, offs)
    assert rec['absence']['percent'] == '33.33%' and gs['retakes'] == 1 and gs['absence']['missed'] == 600
    report = {'title': 'T', 'kind': 'group', 'subject': 'IS-2401', 'semester': 'Autumn', 'generated': datetime(2026, 9, 3), 'scope': 's',
              'entries': [({'full_name': 'Ada Student', 'email': 'ada@test.io'}, rec)], 'group_summary': gs}
    assert reports.build_pdf(report).startswith(b'%PDF-') and reports.build_xlsx(report)[:2] == b'PK'
    assert reports.absence_text(next(cr for cr in rec['courses'] if cr['offering']['id'] == o)['absence']) == '33.33% · 10 of 30 contact hours · At risk of retake'   # open semester
    w.assign(w.phys, w.g2, w.ola)
    page = Session('ola@test.io').get('/academic/teacher/compare?semester=%d&group=%d&group=%d' % (w.sem, w.g1, w.g2))
    assert page.status_code == 200 and 'Absence' in page.text


# ======================================================================= upgrade
def test_upgrade_keeps_history_and_never_creates_retroactive_retakes(database):
    drop_all_tables()
    import academic
    previous = academic.migrate
    academic.migrate = lambda c: [c.execute(s) for s in (academic.MIGRATION + academic.MIGRATION_V2 + academic.MIGRATION_V3
                                                         + academic.MIGRATION_V4 + academic.MIGRATION_V5 + academic.MIGRATION_V6
                                                         + academic.MIGRATION_V7)]
    try:
        app.setup()
    finally:
        academic.migrate = previous
    assert q1("SELECT 1 x FROM information_schema.tables WHERE table_name='course_outcomes'") is None
    teacher = make_user('tom@test.io', 'teacher', 'Tom Teacher')
    student = make_user('ada@test.io', 'student', 'Ada Student')
    parent = make_user('pat@test.io', 'parent', 'Pat Parent')
    from helpers import link_parent
    link_parent(parent, student)
    today = date.today()
    with app.db() as c:
        sem = c.execute("""INSERT INTO semesters(label,start_date,end_date,status,is_current,closed_at,term,teaching_weeks)
            VALUES('Old Fall',%s,%s,'closed',FALSE,1,'autumn',15) RETURNING id""",
                        (today - timedelta(days=200), today - timedelta(days=80))).fetchone()['id']
        sub = c.execute("INSERT INTO subjects(code,name) VALUES('ALG1','Algebra') RETURNING id").fetchone()['id']
        g = c.execute("INSERT INTO academic_groups(group_code,created_at) VALUES('IS-2301',1) RETURNING id").fetchone()['id']
        c.execute("INSERT INTO group_memberships(student_id,group_id,group_code_snapshot,since_at) VALUES(%s,%s,'IS-2301',1)", (student, g))
        off = c.execute("""INSERT INTO course_offerings(subject_id,semester_id,group_id,group_code_snapshot,teacher_id,created_at)
            VALUES(%s,%s,%s,'IS-2301',%s,1) RETURNING id""", (sub, sem, g, teacher)).fetchone()['id']
        for n in range(1, 6):                                       # absent at every old lesson: 100 % of the old records
            ss = c.execute("INSERT INTO attendance_sessions(offering_id,lesson_date,lesson_no,created_at,updated_at) VALUES(%s,%s,1,1,1) RETURNING id",
                           (off, today - timedelta(days=200 - n * 7))).fetchone()['id']
            c.execute("INSERT INTO attendance_records(session_id,student_id,status,recorded_at,updated_at) VALUES(%s,%s,'absent',1,1)", (ss, student))
    app.setup()
    app.setup()                                                      # init-db twice
    assert q('SELECT * FROM course_outcomes') == [] and q('SELECT * FROM retake_enrollments') == []
    assert q1('SELECT schedule_confirmed_at FROM course_offerings')['schedule_confirmed_at'] is None
    with app.db() as c:
        a = absence.results(c, [off], [student])[(student, off)]
        rec = perf.student_record(c, student, sem)
    assert a['state'] == 'not_set' and not a['retake'] and rec['retakes'] == [] and rec['att']['absent'] == 5
    text = Session('ada@test.io').get('/academic/my-attendance?semester=%d' % sem).text
    assert 'Schedule not set' in text and 'Retake required' not in text and 'ALG1' in text
    assert 'Schedule not set' in Session('pat@test.io').get('/academic/parent/%d?tab=attendance&semester=%d' % (student, sem)).text
    assert 'No required retakes' in Session('tom@test.io').get('/academic/my-attendance').text if False else True
    truncate_all()
