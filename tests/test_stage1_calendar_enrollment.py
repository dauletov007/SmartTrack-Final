"""Stage 1: university calendar, subject credits / planned contact hours, individual course enrollment, upgrade path.

Pure calculations run without a database. Everything else runs only against SMARTTRACK_TEST_DATABASE_URL
(database name must contain "test"; see tests/helpers.py). All names and emails are fictional.
"""
from datetime import date, timedelta
from decimal import Decimal

import pytest

import academic
import app
import performance as perf
from academic import semester_calendar, credits_value, contact_hours_value, default_autumn_start, teaching_end
from helpers import (check_safe_test_database, drop_all_tables, truncate_all, make_user, link_parent, q, q1, Session,
                     ids, TEST_DB)

TODAY = date.today()


# ======================================================================= pure calendar / credit rules (no database)
@pytest.mark.nodb
def test_autumn_defaults_to_september_first_and_15_teaching_weeks():
    cal = semester_calendar(term='autumn', today=date(2026, 5, 10))
    assert cal['start'] == date(2026, 9, 1) and cal['weeks'] == 15
    assert cal['teaching_end'] == date(2026, 12, 14)          # 15 × 7 days, week 1 starts on 1 September
    assert cal['end'] == cal['teaching_end'] and cal['exam_start'] is None
    assert default_autumn_start(date(2026, 9, 2)) == date(2027, 9, 1)
    assert default_autumn_start(date(2026, 9, 1)) == date(2026, 9, 1)


@pytest.mark.nodb
def test_exam_period_is_separate_from_teaching_weeks():
    cal = semester_calendar('autumn', '2026-09-01', '15', '2026-12-15', '2026-12-28')
    assert cal['teaching_end'] == date(2026, 12, 14) and cal['end'] == date(2026, 12, 28)
    with pytest.raises(ValueError, match='after the last teaching day'):
        semester_calendar('autumn', '2026-09-01', '15', '2026-12-14', '2026-12-28')
    with pytest.raises(ValueError, match='both'):
        semester_calendar('autumn', '2026-09-01', '15', '2026-12-15', '')
    with pytest.raises(ValueError, match='on or after'):
        semester_calendar('autumn', '2026-09-01', '15', '2026-12-15', '2026-12-28', end_date='2026-12-20')
    # Actual, configurable spring dates with a different number of weeks.
    spring = semester_calendar('spring', '2027-01-25', '14', '2027-05-03', '2027-05-14')
    assert spring['teaching_end'] == date(2027, 5, 2) and spring['end'] == date(2027, 5, 14)
    with pytest.raises(ValueError, match='valid start date'):
        semester_calendar('spring', '', '15')                   # only autumn has a default start
    for weeks in ('0', '31', 'x', '2.5'):
        with pytest.raises(ValueError, match='whole number'):
            semester_calendar('autumn', '2026-09-01', weeks)


@pytest.mark.nodb
def test_previous_form_without_term_stores_no_invented_weeks():
    cal = semester_calendar(start_date='2026-02-01', end_date='2026-06-30')
    assert cal['term'] is None and cal['weeks'] is None and cal['teaching_end'] is None
    with pytest.raises(ValueError, match='end date'):
        semester_calendar(start_date='2026-02-01')


@pytest.mark.nodb
def test_credits_and_contact_hours_are_separate_optional_values():
    assert credits_value('') is None and contact_hours_value('  ') is None
    assert credits_value('5') == Decimal('5') and credits_value('7,5') == Decimal('7.5')
    assert contact_hours_value('45') == Decimal('45') and contact_hours_value('22.5') == Decimal('22.5')
    for bad in ('0', '-1', '61', '7.55', 'abc', 'nan'):
        with pytest.raises(ValueError, match='Credits'):
            credits_value(bad)
    for bad in ('0', '2001', '1.234', 'x'):
        with pytest.raises(ValueError, match='contact hours'):
            contact_hours_value(bad)


@pytest.mark.nodb
def test_teaching_end():
    assert teaching_end(date(2026, 9, 1), 1) == date(2026, 9, 7)


# ======================================================================= database fixtures
@pytest.fixture(scope='module')
def database():
    check_safe_test_database()
    previous = app.DATABASE_URL
    app.DATABASE_URL = TEST_DB
    drop_all_tables()
    app.setup()
    app.setup()  # repeatable with V6
    yield
    app.DATABASE_URL = previous


@pytest.fixture
def clean(database):
    truncate_all()
    yield


def ok(result):
    st, loc, err, notice = result
    assert st == 303 and not err and notice, (st, loc, err)
    return result


def err(result):
    st, loc, error, notice = result
    assert st == 303 and error, (st, loc, notice)
    return error


class W:
    """Admin; teachers Tom (IS-2401 sections) and Nora (IS-2402 sections) and an unrelated teacher; students Ada and
    Ben in IS-2401, Cy in IS-2402; Ada's parent and an unrelated parent. MATH101 is offered to both groups,
    PHYS101 only to IS-2401."""

    def __init__(self):
        self.admin_id = make_user('admin@test.io', 'admin', 'Main Admin')
        self.tom = make_user('tom@test.io', 'teacher', 'Tom Teacher')
        self.nora = make_user('nora@test.io', 'teacher', 'Nora Teacher')
        self.other_t = make_user('ola@test.io', 'teacher', 'Ola Unassigned')
        self.ada = make_user('ada@test.io', 'student', 'Ada Student')
        self.ben = make_user('ben@test.io', 'student', 'Ben Student')
        self.cy = make_user('cy@test.io', 'student', 'Cy Student')
        self.parent = make_user('pat@test.io', 'parent', 'Pat Parent')
        self.stranger = make_user('sam@test.io', 'parent', 'Sam Stranger')
        link_parent(self.parent, self.ada)
        link_parent(self.stranger, self.cy)
        self.admin = a = Session('admin@test.io')
        start = TODAY - timedelta(days=30)
        ok(a.submit('/academic/semester', {'label': 'Autumn Test', 'term': 'autumn', 'start_date': start.isoformat(),
                                           'teaching_weeks': '15', 'activate': '1'}))
        self.sem = ids('semesters')[0]
        ok(a.submit('/academic/subject', {'code': 'MATH101', 'name': 'Mathematics', 'credits': '5', 'contact_hours': '45'},
                    referer='/academic/courses'))
        ok(a.submit('/academic/subject', {'code': 'PHYS101', 'name': 'Physics', 'credits': '4', 'contact_hours': '30'},
                    referer='/academic/courses'))
        ok(a.submit('/academic/group', {'group_code': 'IS-2401'}))
        ok(a.submit('/academic/group', {'group_code': 'IS-2402'}))
        self.math, self.phys = ids('subjects', "code='MATH101'")[0], ids('subjects', "code='PHYS101'")[0]
        self.g1, self.g2 = ids('academic_groups')
        for s, g in ((self.ada, self.g1), (self.ben, self.g1), (self.cy, self.g2)):
            ok(a.submit('/academic/group/member', {'student_id': s, 'group_id': g}))
        self.math1 = self.assign(self.math, self.g1, self.tom)
        self.math2 = self.assign(self.math, self.g2, self.nora)
        self.phys1 = self.assign(self.phys, self.g1, self.tom)

    def assign(self, subject, group, teacher, semester=None):
        ok(self.admin.submit('/academic/offering', {'subject_id': subject, 'semester_id': semester or self.sem,
                                                    'group_id': group, 'teacher_id': teacher}, referer='/academic/courses'))
        return ids('course_offerings')[-1]

    def enroll(self, student, offering, session=None):
        return (session or self.admin).submit('/academic/enrollment', {'offering_id': offering, 'student_id': student},
                                              referer='/academic/offering/%d?tab=students' % offering)


def roster_ids(offering):
    with app.db() as c:
        return [r['id'] for r in perf.offering_roster(c, offering)]


# ======================================================================= calendar and credits through the admin UI
def test_admin_creates_autumn_semester_with_defaults_and_edits_actual_dates(clean):
    make_user('admin@test.io', 'admin', 'Main Admin')
    a = Session('admin@test.io')
    ok(a.submit('/academic/semester', {'label': 'Autumn 2031', 'term': 'autumn'}))
    s = q1("SELECT * FROM semesters WHERE label='Autumn 2031'")
    sep1 = default_autumn_start(TODAY)
    assert (s['start_date'], s['teaching_weeks'], s['term']) == (sep1, 15, 'autumn')
    assert s['end_date'] == sep1 + timedelta(days=104) and s['exam_start'] is None
    page = a.get('/academic/semesters').text
    assert '15 weeks' in page and 'Autumn' in page
    # Actual dates: a later start, 14 weeks, separate exam period.
    st = (sep1 + timedelta(days=7))
    t_end = st + timedelta(days=14 * 7 - 1)
    ok(a.submit('/academic/semester/update', {'semester_id': s['id'], 'label': 'Autumn 2031', 'term': 'autumn',
                                              'start_date': st.isoformat(), 'teaching_weeks': '14',
                                              'exam_start': (t_end + timedelta(days=1)).isoformat(),
                                              'exam_end': (t_end + timedelta(days=12)).isoformat()}))
    s = q1('SELECT * FROM semesters WHERE id=%s', (s['id'],))
    assert (s['start_date'], s['teaching_weeks'], s['exam_start'], s['end_date']) == (
        st, 14, t_end + timedelta(days=1), t_end + timedelta(days=12))
    # Exams inside the teaching weeks are refused with an explanation; nothing changes.
    e = err(a.submit('/academic/semester/update', {'semester_id': s['id'], 'label': 'Autumn 2031', 'term': 'autumn',
                                                   'start_date': st.isoformat(), 'teaching_weeks': '14',
                                                   'exam_start': t_end.isoformat(), 'exam_end': (t_end + timedelta(days=5)).isoformat()}))
    assert 'after the last teaching day' in e
    assert q1('SELECT teaching_weeks FROM semesters WHERE id=%s', (s['id'],))['teaching_weeks'] == 14
    assert {r['action'] for r in q('SELECT action FROM audit')} >= {'semester.created', 'semester.updated'}


def test_legacy_semester_calendar_is_not_invented_and_recorded_lessons_are_protected(clean):
    w = W()
    # A semester created the previous way (start and end only).
    ok(w.admin.submit('/academic/semester', {'label': 'Old Term', 'start_date': '2025-02-01', 'end_date': '2025-06-30'}))
    old = q1("SELECT * FROM semesters WHERE label='Old Term'")
    assert old['term'] is None and old['teaching_weeks'] is None
    assert 'calendar not set' in w.admin.get('/academic/semesters').text.lower()
    # The current semester has a recorded lesson; new dates that would exclude it are refused.
    t = Session('tom@test.io')
    ok(t.submit('/academic/attendance', {'offering_id': w.math1, 'lesson_date': (TODAY - timedelta(days=2)).isoformat(),
                                         'lesson_no': 1, 'student_id': [w.ada, w.ben], 'status': ['present', 'absent']}))
    e = err(w.admin.submit('/academic/semester/update', {'semester_id': w.sem, 'label': 'Autumn Test', 'term': 'autumn',
                                                         'start_date': TODAY.isoformat(), 'teaching_weeks': '15'}))
    assert 'recorded lesson' in e
    assert len(q('SELECT * FROM attendance_records')) == 2
    # Closed semesters must be reopened before their calendar changes.
    ok(w.admin.submit('/academic/semester/status', {'semester_id': old['id'], 'status': 'closed'}))
    e = err(w.admin.submit('/academic/semester/update', {'semester_id': old['id'], 'label': 'Old Term', 'term': 'spring',
                                                         'start_date': '2025-02-01', 'teaching_weeks': '15'}))
    assert 'Reopen' in e


def test_subject_credits_and_planned_hours_are_separate_and_fillable(clean):
    make_user('admin@test.io', 'admin', 'Main Admin')
    a = Session('admin@test.io')
    # A subject as it exists after the upgrade: no credits or hours.
    ok(a.submit('/academic/subject', {'code': 'HIST100', 'name': 'History'}, referer='/academic/courses'))
    sid = ids('subjects')[0]
    assert q1('SELECT credits,contact_hours FROM subjects') == {'credits': None, 'contact_hours': None}
    page = a.get('/academic/courses?tab=subjects').text
    assert 'not set' in page.lower() and 'without credits or planned contact hours: HIST100' in page
    e = err(a.submit('/academic/subject', {'subject_id': sid, 'code': 'HIST100', 'name': 'History', 'credits': '0',
                                          'contact_hours': '30'}, referer='/academic/courses'))
    assert 'Credits must be' in e
    assert q1('SELECT credits FROM subjects')['credits'] is None
    ok(a.submit('/academic/subject', {'subject_id': sid, 'code': 'HIST100', 'name': 'History', 'credits': '3',
                                      'contact_hours': '30'}, referer='/academic/courses'))
    row = q1('SELECT credits,contact_hours FROM subjects')
    assert row['credits'] == Decimal('3') and row['contact_hours'] == Decimal('30')
    assert 'without credits' not in a.get('/academic/courses?tab=subjects').text
    assert 'credits 3 · contact hours 30 (was not set / not set)' in q1(
        "SELECT details FROM audit WHERE action='subject.updated'")['details']


# ======================================================================= individual enrollment
def test_individual_enrollment_moves_one_subject_only_and_is_consistent_everywhere(clean):
    w = W()
    assert roster_ids(w.math1) == [w.ada, w.ben] and roster_ids(w.math2) == [w.cy]
    st, loc, error, notice = ok(w.enroll(w.ada, w.math2))
    assert 'enrolled in MATH101 · IS-2402' in notice and 'academic group and other courses are unchanged' in notice
    # Academic group and other course unchanged; MATH moved from IS-2401's section to IS-2402's.
    assert q1('SELECT group_id FROM group_memberships WHERE student_id=%s AND until_at IS NULL', (w.ada,))['group_id'] == w.g1
    assert roster_ids(w.math1) == [w.ben] and roster_ids(w.math2) == [w.ada, w.cy] and w.ada in roster_ids(w.phys1)
    with app.db() as c:
        mine = {r['id']: r for r in academic.student_courses(c, w.ada)}
        assert set(mine) == {w.math2, w.phys1} and mine[w.math2]['individual'] and not mine[w.phys1]['individual']
        assert {o['id'] for o in perf.student_offerings(c, w.ada, w.sem)} == {w.math2, w.phys1}
    # Student pages.
    ada = Session('ada@test.io')
    home = ada.get('/academic').text
    assert 'section IS-2402 (individual)' in home
    assert ada.get('/academic/offering/%d' % w.math2).status_code == 200
    assert ada.get('/academic/offering/%d' % w.math1).status_code == 403
    # Teachers: Nora (IS-2402 section) sees and grades Ada; Tom no longer can.
    nora, tom = Session('nora@test.io'), Session('tom@test.io')
    roster_page = nora.get('/academic/offering/%d?tab=students' % w.math2).text.lower()
    assert 'ada student' in roster_page and 'individual' in roster_page and 'is-2401' in roster_page
    assert 'Ada Student' not in tom.get('/academic/offering/%d?tab=students' % w.math1).text
    ok(nora.submit('/academic/assessment', {'offering_id': w.math2, 'category': 'prefinal', 'title': 'Quiz',
                                            'max_score': '10', 'weight': '60'}))
    quiz = ids('assessments')[-1]
    ok(nora.submit('/academic/grades', {'assessment_id': quiz, 'student_id': [w.ada, w.cy], 'score': ['8', '9']}))
    ok(nora.submit('/academic/attendance', {'offering_id': w.math2, 'lesson_date': (TODAY - timedelta(days=1)).isoformat(),
                                            'lesson_no': 1, 'student_id': [w.ada, w.cy], 'status': ['absent', 'present']}))
    ok(tom.submit('/academic/assessment', {'offering_id': w.math1, 'category': 'prefinal', 'title': 'Test',
                                           'max_score': '10', 'weight': '60'}))
    assert tom.post('/academic/grades', {'assessment_id': ids('assessments')[-1], 'student_id': [w.ada],
                                         'score': ['5']}).status_code == 403
    assert tom.post('/academic/attendance', {'offering_id': w.math1, 'lesson_date': TODAY.isoformat(), 'lesson_no': 1,
                                             'student_id': [w.ada], 'status': ['present']}).status_code == 403
    # Teacher overview counts follow the roster.
    with app.db() as c:
        counts = {r['id']: r['students'] for r in academic.teacher_courses(c, w.nora)}
    assert counts[w.math2] == 2
    # Linked parent sees the same course and the same numbers; an unrelated parent cannot open Ada's record.
    parent = Session('pat@test.io')
    ppage = parent.get('/academic/parent/%d?tab=courses' % w.ada).text
    assert 'MATH101' in ppage and 'section IS-2402' in ppage and 'section IS-2401' in ppage  # MATH and PHYS
    with app.db() as c:
        rec = perf.student_record(c, w.ada, w.sem)
    math = next(cr for cr in rec['courses'] if cr['offering']['id'] == w.math2)
    assert math['att']['absent'] == 1 and math['provisional'] == Decimal('80')
    assert Session('sam@test.io').get('/academic/parent/%d' % w.ada).status_code == 404
    # Group report of IS-2401 does not list Ada with an empty MATH course from IS-2401's section.
    with app.db() as c:
        summary = perf.group_summary(c, w.g1, perf.group_offerings(c, w.g1, w.sem))
    ada_rec = next(r for s, r in summary['records'] if s['id'] == w.ada)
    assert [cr['offering']['id'] for cr in ada_rec['courses']] == [w.phys1]


def test_enrollment_is_idempotent_and_duplicates_are_rejected_with_reasons(clean):
    w = W()
    ok(w.enroll(w.ada, w.math2))
    # Repeated save / retry: no second row, a clear notice.
    st, loc, error, notice = ok(w.enroll(w.ada, w.math2))
    assert 'already enrolled' in notice
    assert len(q('SELECT * FROM course_enrollments')) == 1
    # A third MATH section in the same semester: refused, explained.
    ok(w.admin.submit('/academic/group', {'group_code': 'IS-2403'}))
    g3 = ids('academic_groups')[-1]
    math3 = w.assign(w.math, g3, w.nora)
    e = err(w.enroll(w.ada, math3))
    assert 'already enrolled in MATH101' in e and 'section IS-2402' in e and 'Withdraw' in e
    # Own group's section: already on the roster through the group, nothing created.
    st, loc, error, notice = ok(w.enroll(w.ben, w.math1))
    assert 'already on the roster' in notice and 'IS-2401' in notice
    assert len(q('SELECT * FROM course_enrollments')) == 1
    # The database itself refuses a second active enrollment in the same subject and semester.
    from psycopg.errors import UniqueViolation
    with pytest.raises(UniqueViolation):
        with app.db() as c:
            c.execute('''INSERT INTO course_enrollments(offering_id,student_id,subject_id,semester_id,created_at)
                VALUES(%s,%s,%s,%s,1)''', (math3, w.ada, w.math, w.sem))


def test_withdrawal_keeps_history_and_returns_student_to_own_section(clean):
    w = W()
    ok(w.enroll(w.ada, w.math2))
    nora = Session('nora@test.io')
    ok(nora.submit('/academic/assessment', {'offering_id': w.math2, 'category': 'prefinal', 'title': 'Quiz',
                                            'max_score': '10', 'weight': '60'}))
    quiz = ids('assessments')[-1]
    ok(nora.submit('/academic/grades', {'assessment_id': quiz, 'student_id': [w.ada], 'score': ['7']}))
    eid = ids('course_enrollments')[0]
    ok(w.admin.submit('/academic/enrollment/withdraw', {'enrollment_id': eid},
                      referer='/academic/offering/%d?tab=students' % w.math2))
    ok(w.admin.submit('/academic/enrollment/withdraw', {'enrollment_id': eid},
                      referer='/academic/offering/%d?tab=students' % w.math2))  # repeat is harmless
    row = q1('SELECT * FROM course_enrollments')
    assert row['status'] == 'withdrawn' and row['ended_by'] == w.admin_id
    assert w.ada in roster_ids(w.math1) and w.ada not in roster_ids(w.math2)
    # The grade from the IS-2402 section stays in her history and in that section as "withdrawn".
    assert '7' in Session('ada@test.io').get('/academic/my-grade-history').text
    page = nora.get('/academic/offering/%d?tab=students' % w.math2).text.lower()
    assert 'withdrawn' in page and 'ada student' in page
    admin_page = w.admin.get('/academic/offering/%d?tab=students' % w.math2).text
    assert 'Enrollment history' in admin_page
    # Re-enrolling later is allowed (only one *active* enrollment is enforced).
    ok(w.enroll(w.ada, w.math2))
    assert len(q("SELECT * FROM course_enrollments WHERE status='active'")) == 1


def test_only_admins_manage_enrollment_and_closed_semesters_are_read_only(clean):
    w = W()
    for email in ('tom@test.io', 'ada@test.io', 'pat@test.io'):
        s = Session(email)
        assert s.post('/academic/enrollment', {'offering_id': w.math2, 'student_id': w.ada}).status_code == 403
    assert q('SELECT * FROM course_enrollments') == []
    tom = Session('tom@test.io')
    assert 'Enroll student' not in tom.get('/academic/offering/%d?tab=students' % w.math1).text
    assert 'Enroll student' in w.admin.get('/academic/offering/%d?tab=students' % w.math1).text
    ok(w.enroll(w.ada, w.math2))
    assert Session('tom@test.io').post('/academic/enrollment/withdraw',
                                       {'enrollment_id': ids('course_enrollments')[0]}).status_code == 403
    ok(w.admin.submit('/academic/semester/status', {'semester_id': w.sem, 'status': 'closed'}))
    e = err(w.enroll(w.ben, w.math2))
    assert 'closed' in e
    e = err(w.admin.submit('/academic/enrollment/withdraw', {'enrollment_id': ids('course_enrollments')[0]},
                           referer='/academic/offering/%d?tab=students' % w.math2))
    assert 'closed' in e
    assert q1('SELECT status FROM course_enrollments')['status'] == 'active'


def test_student_without_group_can_be_enrolled_individually(clean):
    w = W()
    dee = make_user('dee@test.io', 'student', 'Dee Nogroup')
    ok(w.enroll(dee, w.math1))
    page = Session('dee@test.io').get('/academic').text
    # Stage 2 replaced the self-service "request to join" note with the administrator-managed wording; the
    # individually enrolled course must still be listed.
    assert 'No academic group assigned. Contact an administrator.' in page and 'Mathematics' in page
    assert '/academic/my-group' not in page
    assert dee in roster_ids(w.math1)


def test_user_deletion_knows_the_enrollment_table(clean):
    w = W()
    ok(w.enroll(w.ada, w.math2))
    import user_deletion
    with app.db() as c:
        target = c.execute('SELECT * FROM users WHERE id=%s', (w.ada,)).fetchone()
        plan = user_deletion.deletion_plan(c, target, w.admin_id)
        assert plan['blockers'] == [] and plan['owned']['enrollments'] == 1
        user_deletion.delete_user(c, w.ada)
    assert q('SELECT * FROM course_enrollments') == []


# ======================================================================= upgrade from the previous schema
def test_upgrade_from_previous_schema_keeps_courses_grades_attendance_and_60_40(database):
    """Build the V1–V5 schema with data, then run the normal `init-db` (app.setup) and compare."""
    drop_all_tables()
    previous = academic.migrate
    academic.migrate = lambda c: [c.execute(s) for s in (academic.MIGRATION + academic.MIGRATION_V2 + academic.MIGRATION_V3
                                                         + academic.MIGRATION_V4 + academic.MIGRATION_V5)]
    try:
        app.setup()
    finally:
        academic.migrate = previous
    assert q1("SELECT 1 x FROM information_schema.tables WHERE table_name='course_enrollments'") is None
    teacher = make_user('tom@test.io', 'teacher', 'Tom Teacher')
    student = make_user('ada@test.io', 'student', 'Ada Student')
    parent = make_user('pat@test.io', 'parent', 'Pat Parent')
    link_parent(parent, student)
    lesson = TODAY - timedelta(days=3)
    with app.db() as c:  # data written by the previous version (its exact columns)
        sem = c.execute("""INSERT INTO semesters(label,start_date,end_date,status,is_current) VALUES('Old Fall',%s,%s,'active',TRUE)
                           RETURNING id""", (TODAY - timedelta(days=40), TODAY + timedelta(days=40))).fetchone()['id']
        sub = c.execute("INSERT INTO subjects(code,name) VALUES('ALG1','Algebra') RETURNING id").fetchone()['id']
        g = c.execute("INSERT INTO academic_groups(group_code,created_at) VALUES('IS-2301',1) RETURNING id").fetchone()['id']
        c.execute("INSERT INTO group_memberships(student_id,group_id,group_code_snapshot,since_at) VALUES(%s,%s,'IS-2301',1)",
                  (student, g))
        off = c.execute("""INSERT INTO course_offerings(subject_id,semester_id,group_id,group_code_snapshot,teacher_id,created_at)
                           VALUES(%s,%s,%s,'IS-2301',%s,1) RETURNING id""", (sub, sem, g, teacher)).fetchone()['id']
        pre = c.execute("""INSERT INTO assessments(offering_id,kind,title,max_score,category,weight,status,created_at)
                           VALUES(%s,'assignment','Midterm',100,'prefinal',60,'approved',1) RETURNING id""", (off,)).fetchone()['id']
        fin = c.execute("""INSERT INTO assessments(offering_id,kind,title,max_score,category,weight,status,created_at)
                           VALUES(%s,'exam','Final',50,'final',40,'approved',1) RETURNING id""", (off,)).fetchone()['id']
        for aid, score in ((pre, 80), (fin, 30)):
            c.execute('INSERT INTO grades(assessment_id,student_id,score,created_at,updated_at) VALUES(%s,%s,%s,1,1)',
                      (aid, student, score))
        ss = c.execute("""INSERT INTO attendance_sessions(offering_id,lesson_date,lesson_no,created_at,updated_at)
                          VALUES(%s,%s,1,1,1) RETURNING id""", (off, lesson)).fetchone()['id']
        c.execute("""INSERT INTO attendance_records(session_id,student_id,status,recorded_at,updated_at)
                     VALUES(%s,%s,'absent',1,1)""", (ss, student))
    counts_before = {t: len(q('SELECT * FROM %s' % t)) for t in
                     ('users', 'parent_links', 'group_memberships', 'course_offerings', 'grades', 'attendance_records')}
    app.setup()   # the upgrade: python app.py init-db
    app.setup()   # and again: idempotent
    counts_after = {t: len(q('SELECT * FROM %s' % t)) for t in counts_before}
    assert counts_after == counts_before
    assert q1('SELECT term,teaching_weeks,exam_start FROM semesters') == {'term': None, 'teaching_weeks': None, 'exam_start': None}
    assert q1('SELECT credits,contact_hours FROM subjects') == {'credits': None, 'contact_hours': None}
    assert q('SELECT * FROM course_enrollments') == []
    with app.db() as c:
        after = perf.student_record(c, student, sem)
        assert [r['id'] for r in academic.student_courses(c, student)] == [off]
        assert perf.on_roster(c, off, student)
    course = after['courses'][0]
    # 60/40: 80/100 × 60 + 30/50 × 40 = 48 + 24 = 72, unchanged by the upgrade.
    assert course['final_grade'] == Decimal('72') and course['letter'] == 'C+' and course['passed']
    assert course['att'] == {'present': 0, 'absent': 1, 'excused': 0}
    # The student, teacher and parent still reach the course after the upgrade.
    assert Session('ada@test.io').get('/academic/offering/%d' % off).status_code == 200
    assert 'Ada Student' in Session('tom@test.io').get('/academic/offering/%d?tab=students' % off).text
    assert 'ALG1' in Session('pat@test.io').get('/academic/parent/%d' % student).text
    truncate_all()
