"""Retakes redesign: absence above 30 % OR a confirmed final course grade below 50 % requires a retake at semester close;
read-only Retakes page; enrollment through the normal course enrollment keeps Pending/Enrolled in step.

Pure rules run without a database; the rest only against SMARTTRACK_TEST_DATABASE_URL (name must contain "test").
All names and emails are fictional.
"""
from decimal import Decimal

import pytest

import absence
import academic
import app
import gpa
import performance as perf
from helpers import q, q1, Session, ids
from test_stage2_schedule import ok
from test_stage3_absence_retake import (database, clean, world, full_schedule, mark_absent, grade, close_semester,  # noqa: F401
                                        reopen_semester, next_semester, execute)


# ======================================================================= pure rules (exact boundaries)
def absent_pct(pct):
    """(missed, total) minutes with exactly this absence percentage."""
    total = 10000
    return int(Decimal(pct) * total / 100), total


@pytest.mark.nodb
@pytest.mark.parametrize('absence_pct, grade_state, grade_pct, expected', [
    ('20', 'final', '85', None),
    ('30', 'final', '50', None),                        # exactly 30 % absence and exactly 50 % both pass
    ('30.01', 'final', '90', 'absence'),
    ('10', 'final', '49.99', 'grade'),
    ('40', 'final', '35', 'both'),
    ('0', 'final', '50', None),
    ('0', 'final', '0', 'grade'),                       # a confirmed final 0 % is a retake
    ('0', '', None, None),                              # no grade at all: never a grade retake
    ('0', 'provisional', '40', None),                   # provisional below 50 %: never a grade retake
    ('0', 'final', None, None),
    ('35', 'provisional', '20', 'absence'),             # absence still counts with a provisional grade
])
def test_retake_rule_boundaries(absence_pct, grade_state, grade_pct, expected):
    missed, total = absent_pct(absence_pct)
    exceeded = absence.retake_exceeded(missed, total)
    assert absence.retake_reason(exceeded, grade_state, Decimal(grade_pct) if grade_pct is not None else None) == expected


@pytest.mark.nodb
def test_exact_values_are_compared_before_display_rounding():
    assert absence.grade_failed('final', Decimal('49.995'))         # displays as 50% but is below 50 %
    assert not absence.grade_failed('final', Decimal('50.000'))
    assert absence.retake_exceeded(30001, 100000) and not absence.retake_exceeded(30000, 100000)


@pytest.mark.nodb
def test_gpa_keeps_the_letter_of_a_low_grade_retake_and_f_for_absence():
    base = {'state': 'final', 'final_grade': Decimal('45'), 'letter': 'FX'}
    assert gpa.course_grade(dict(base, outcome={'key': 'retake', 'reason': 'grade'})) == ('FX', Decimal('0.00'), '')
    assert gpa.course_grade(dict(base, outcome={'key': 'retake', 'reason': 'both'}))[2] == 'attendance'
    assert gpa.course_grade(dict(base, outcome={'key': 'retake', 'reason': 'absence'}))[0] == 'F'


# ======================================================================= closing a semester
def setup_close(w):
    """Ada: 33 % absence + 40 % grade (both). Ben: no absence, 45 % final (grade). Cy is in another group."""
    o = full_schedule(w)
    mark_absent(w, o, w.ada, 10)
    grade(w, o, w.ada, 40)
    grade(w, o, w.ben, 45)
    return o


def test_close_records_reasons_without_duplicates_or_credits(clean):
    w = world()
    o = setup_close(w)
    # While open: absence above 30 % is "At risk of retake", a final grade below 50 % is not yet a retake.
    ada = Session('ada@test.io')
    assert 'At risk of retake' in ada.get('/dashboard').text
    ben_open = Session('ben@test.io').get('/dashboard').text
    assert 'Retake required' not in ben_open and 'At risk of retake' not in ben_open
    notice = ok(close_semester(w))[3]
    assert '2 retakes required' in notice
    out = {r['student_id']: r for r in q('SELECT * FROM course_outcomes WHERE offering_id=%s', (o,))}
    assert out[w.ada]['outcome'] == 'retake' and out[w.ada]['retake_reason'] == 'both'
    assert out[w.ben]['outcome'] == 'retake' and out[w.ben]['retake_reason'] == 'grade' and not out[w.ben]['retake_required']
    assert not out[w.ada]['credits_earned'] and not out[w.ben]['credits_earned']
    # One retake row per attempt, even when both conditions apply.
    assert q1('SELECT COUNT(*) n FROM retake_enrollments')['n'] == 2
    # Historical grades and attendance are kept.
    assert q1('SELECT COUNT(*) n FROM grades WHERE student_id=%s', (w.ben,))['n'] == 2
    with app.db() as c:
        rec = perf.student_record(c, w.ben, w.sem)
        assert absence.credits_earned(c, w.ben) == 0
    cr = next(cr for cr in rec['courses'] if cr['offering']['id'] == o)
    assert cr['percent'] == Decimal('45') and cr['outcome']['reason'] == 'grade' and cr in rec['retakes']
    # GPA: the low-grade attempt keeps its own failing letter (0.00 points), as before the new rule.
    letter, points, why = gpa.course_grade(cr)
    assert letter in ('FX', 'F') and points == 0 and why == ''
    ben = Session('ben@test.io')
    text = ben.get('/academic/my-grade-history').text
    assert 'Retake required' in text and 'Low grade' in text and 'Credits not earned' in text
    assert 'Final course grade 45% is below 50%' in ben.get('/dashboard').text
    assert 'Retake required' in Session('pat@test.io').get('/dashboard').text           # Ada's parent


def test_missing_and_provisional_grades_never_create_a_grade_retake(clean):
    w = world()
    o = full_schedule(w)
    grade(w, o, w.ada, 30)
    execute("DELETE FROM grades WHERE student_id=%s AND assessment_id IN (SELECT id FROM assessments WHERE category='final')", (w.ada,))
    ok(close_semester(w))
    row = q1('SELECT * FROM course_outcomes WHERE offering_id=%s AND student_id=%s', (o, w.ada))
    assert row['outcome'] == 'no_final' and row['retake_reason'] is None
    assert row['grade_state'] == 'provisional' and row['grade_pct'] == Decimal('30')
    ben = q1('SELECT * FROM course_outcomes WHERE offering_id=%s AND student_id=%s', (o, w.ben))
    assert ben['outcome'] == 'no_final' and q1('SELECT COUNT(*) n FROM retake_enrollments')['n'] == 0


def test_exactly_50_percent_passes_and_earns_credits(clean):
    w = world()
    o = full_schedule(w)
    mark_absent(w, o, w.ben, 9)                            # exactly 30 %
    grade(w, o, w.ben, 50)
    ok(close_semester(w))
    row = q1('SELECT * FROM course_outcomes WHERE offering_id=%s AND student_id=%s', (o, w.ben))
    assert row['outcome'] == 'passed' and row['credits_earned'] and row['retake_reason'] is None


# ======================================================================= enrollment keeps the status in step
def test_enrollment_moves_pending_to_enrolled_and_withdrawal_back(clean):
    w = world()
    setup_close(w)
    ok(close_semester(w))
    spring = next_semester(w)
    assert {r['status'] for r in q('SELECT status FROM retake_enrollments')} == {'pending'}
    # Another group's section: the admin enrolls Ben individually in the normal course enrollment.
    ok(w.admin.submit('/academic/offering', {'subject_id': w.phys, 'semester_id': spring, 'group_id': w.g2, 'teacher_id': w.nora},
                      referer='/academic/courses'))
    other = ids('course_offerings')[-1]
    notice = ok(w.enroll(w.ben, other))[3]
    assert 'as a retake of PHYS101' in notice
    rt = q1('SELECT * FROM retake_enrollments WHERE student_id=%s', (w.ben,))
    enr = q1("SELECT * FROM course_enrollments WHERE student_id=%s AND status='active'", (w.ben,))
    assert rt['status'] == 'enrolled' and rt['to_offering_id'] == other and rt['to_enrollment_id'] == enr['id']
    assert enr['source'] == 'retake' and 'Retake of PHYS101' in enr['note']
    # Ada is untouched (no automatic enrollment), and repeating the request creates nothing new.
    assert q1('SELECT status FROM retake_enrollments WHERE student_id=%s', (w.ada,))['status'] == 'pending'
    assert 'already enrolled' in ok(w.enroll(w.ben, other))[3]
    assert q1("SELECT COUNT(*) n FROM course_enrollments WHERE student_id=%s", (w.ben,))['n'] == 1
    # The primary group stays the same.
    assert q1('SELECT group_id FROM group_memberships WHERE student_id=%s AND until_at IS NULL', (w.ben,))['group_id'] == w.g1
    # Withdrawing the enrollment returns the retake to Pending.
    ok(w.admin.submit('/academic/enrollment/withdraw', {'enrollment_id': enr['id']}, referer='/academic/offering/%d?tab=students' % other))
    assert q1('SELECT status, to_offering_id FROM retake_enrollments WHERE student_id=%s', (w.ben,)) == {'status': 'pending', 'to_offering_id': None}


def test_assigning_the_subject_to_the_students_group_enrolls_them(clean):
    w = world()
    setup_close(w)
    ok(close_semester(w))
    spring = next_semester(w, assign_for=w.g1)              # the admin assigns PHYS101 to IS-2401 next semester
    new = ids('course_offerings')[-1]
    rows = q('SELECT student_id, status, to_offering_id, to_enrollment_id FROM retake_enrollments ORDER BY student_id')
    assert [(r['status'], r['to_offering_id'], r['to_enrollment_id']) for r in rows] == [('enrolled', new, None)] * 2
    page = w.admin.get('/academic/retakes').text
    assert page.count('badge ok">Enrolled') == 2 and 'Spring Test' in page
    # Leaving the group ends that place: back to Pending.
    ok(w.admin.submit('/academic/group/member/remove', {'student_id': w.ben}, referer='/academic/groups'))
    assert q1('SELECT status FROM retake_enrollments WHERE student_id=%s', (w.ben,))['status'] == 'pending'
    assert spring


def test_reopen_is_still_blocked_by_an_enrolled_retake(clean):
    w = world()
    setup_close(w)
    ok(close_semester(w))
    next_semester(w, assign_for=w.g1)
    assert 'already placed in a retake offering' in (reopen_semester(w)[2] or '')


# ======================================================================= the Retakes page
def test_retakes_page_is_read_only_with_filters_and_summary(clean):
    w = world()
    setup_close(w)
    ok(close_semester(w))
    page = w.admin.get('/academic/retakes').text
    assert 'Students who exceeded the 30% absence limit or received a final course grade below 50% must repeat the subject.' in page
    table = page.split('id="retake-table"')[1].split('</table>')[0]
    for header in ('Student', 'Group', 'Subject', 'Semester', 'Credits', 'Absence %', 'Final grade %', 'Reason', 'Status'):
        assert '>%s</th>' % header in table, header
    assert '<form' not in table and '<select' not in table and '<button' not in table and 'Enroll in' not in page
    assert 'Excessive absence and low grade' in table and 'Low grade' in table and '33.33%' in table and '45%' in table
    assert table.count('retake-bad') == 3                  # Ada's absence and grade, Ben's grade
    summary = page.split('id="retake-summary"')[1].split('</section>')[0]
    assert [int(x) for x in __import__('re').findall(r'stat-value">(\d+)<', summary)] == [2, 2, 0, 2]
    # Filters.
    assert 'Ben Student' in w.admin.get('/academic/retakes?reason=grade').text.split('id="retake-table"')[1]
    assert 'Ada Student' not in w.admin.get('/academic/retakes?reason=grade').text.split('id="retake-table"')[1]
    assert 'No retakes match these filters' in w.admin.get('/academic/retakes?status=enrolled').text
    assert 'Ada Student' in w.admin.get('/academic/retakes?q=ada').text and 'Ben Student' not in w.admin.get('/academic/retakes?q=ada').text
    assert 'Ben Student' in w.admin.get('/academic/retakes?group=%d&semester=%d' % (w.g1, w.sem)).text
    assert 'No retakes match' in w.admin.get('/academic/retakes?group=%d' % w.g2).text
    # Unknown filter values are ignored, never an error.
    assert w.admin.get('/academic/retakes?reason=nope&status=x').status_code == 200
    # Admin overview counts pending retakes.
    assert 'Retakes pending enrollment' in w.admin.get('/academic/admin').text
    # Russian.
    w.admin.client.get('/lang/ru', headers={'referer': 'http://testserver/academic/retakes'})
    ru = w.admin.get('/academic/retakes').text
    assert 'Повторное прохождение' in ru or 'повторно' in ru
    assert 'Пропуски и низкая оценка' in ru and 'Низкая оценка' in ru and 'Ожидает' in ru
    w.admin.client.get('/lang/en', headers={'referer': 'http://testserver/academic/retakes'})


def test_only_admins_see_the_retakes_page(clean):
    w = world()
    for who in ('tom@test.io', 'ada@test.io', 'pat@test.io'):
        assert Session(who).get('/academic/retakes').status_code == 403
    assert w.admin.get('/academic/retakes').status_code == 200


# ======================================================================= existing data
def test_migration_backfills_reasons_only_and_is_idempotent(clean):
    w = world()
    setup_close(w)
    ok(close_semester(w))
    execute('UPDATE course_outcomes SET retake_reason=NULL')
    before = q('SELECT id, outcome, grade_pct, credits_earned FROM course_outcomes ORDER BY id')
    with app.db() as c:
        for _ in range(2):
            for statement in academic.MIGRATION_V11:
                c.execute(statement)
    reasons = {r['student_id']: r['retake_reason'] for r in q("SELECT student_id, retake_reason FROM course_outcomes WHERE outcome='retake'")}
    # Ada's retake came from absence and her grade is also below 50 % -> both. Ben's grade-only row was simulated as an
    # absence-era retake here, so the backfill can only say "absence" for it unless the grade is below 50 % -> both.
    assert reasons[w.ada] == 'both'
    assert q('SELECT id, outcome, grade_pct, credits_earned FROM course_outcomes ORDER BY id') == before


def test_reconcile_converts_old_failed_outcomes_once(clean):
    w = world()
    setup_close(w)
    ok(close_semester(w))
    # Simulate an outcome recorded by the old rule: final 45 % stored as "failed" with no retake row.
    execute("DELETE FROM retake_enrollments WHERE student_id=%s", (w.ben,))
    execute("UPDATE course_outcomes SET outcome='failed', retake_reason=NULL WHERE student_id=%s AND outcome='retake'", (w.ben,))
    assert q1("SELECT COUNT(*) n FROM course_outcomes WHERE student_id=%s AND outcome='failed'", (w.ben,))['n'] == 1
    grades_before = q('SELECT * FROM grades ORDER BY id')
    with app.db() as c:
        dry = absence.reconcile_history(c, 1, apply=False)
        c.connection.rollback()
    assert dry['outcomes'] == 1 and q1("SELECT COUNT(*) n FROM course_outcomes WHERE student_id=%s AND outcome='failed'", (w.ben,))['n'] == 1
    with app.db() as c:
        found = absence.reconcile_history(c, 1, apply=True)
    assert found == {'outcomes': 1, 'retakes': 1, 'linked': 0}
    row = q1("SELECT outcome, retake_reason, credits_earned FROM course_outcomes WHERE student_id=%s AND grade_pct < 50", (w.ben,))
    assert row == {'outcome': 'retake', 'retake_reason': 'grade', 'credits_earned': False}
    assert q1("SELECT COUNT(*) n FROM retake_enrollments WHERE student_id=%s", (w.ben,))['n'] == 1
    with app.db() as c:
        assert absence.reconcile_history(c, 2, apply=True) == {'outcomes': 0, 'retakes': 0, 'linked': 0}
    assert q('SELECT * FROM grades ORDER BY id') == grades_before
    assert q1("SELECT COUNT(*) n FROM audit WHERE action='retake.reconciled'")['n'] == 1
