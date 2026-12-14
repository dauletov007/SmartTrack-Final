"""US13–US21 tests: calculation unit tests (no DB) and PostgreSQL-backed acceptance/permission tests.

Database tests run only against SMARTTRACK_TEST_DATABASE_URL (name must contain "test"); see tests/helpers.py.
"""
import io
import re
import zipfile
from datetime import date, timedelta
from decimal import Decimal

import pytest

import app
import performance as perf
from helpers import (check_safe_test_database, drop_all_tables, truncate_all, make_user, link_parent, q, q1,
                     Session, ids, TEST_DB)

D = Decimal


# ======================================================================= database fixtures
@pytest.fixture(scope='module', autouse=True)
def database():
    check_safe_test_database()
    previous = app.DATABASE_URL
    app.DATABASE_URL = TEST_DB
    drop_all_tables()
    app.setup()
    app.setup()  # migrations stay repeatable with V3
    yield
    app.DATABASE_URL = previous


@pytest.fixture(autouse=True)
def clean(database):
    truncate_all()
    yield


TODAY = date.today()


class W:
    """Admin, teachers T1/T2, students in G1 (Alice, Bob) and G2 (Carol), parents. Course MATH101 for G1 taught by T1."""

    def __init__(self):
        self.admin_id = make_user('admin@test.io', 'admin', 'Main Admin')
        self.t1 = make_user('john@test.io', 'teacher', 'John Smith')
        self.t2 = make_user('mary@test.io', 'teacher', 'Mary Jones')
        self.s1 = make_user('alice@test.io', 'student', 'Alice Brown')
        self.s2 = make_user('bob@test.io', 'student', 'Bob Green')
        self.s3 = make_user('carol@test.io', 'student', 'Carol White')
        self.p1 = make_user('parent@test.io', 'parent', 'Paula Brown')
        self.p2 = make_user('other.parent@test.io', 'parent', 'Oscar White')
        link_parent(self.p1, self.s1)
        link_parent(self.p2, self.s3)
        self.admin = Session('admin@test.io')
        a = self.admin
        self.start, self.end = TODAY - timedelta(days=60), TODAY + timedelta(days=30)
        ok(a.submit('/academic/semester', {'label': 'Term A', 'start_date': self.start.isoformat(),
                                           'end_date': self.end.isoformat(), 'activate': '1'}))
        ok(a.submit('/academic/subject', {'code': 'MATH101', 'name': 'Mathematics'}))
        ok(a.submit('/academic/subject', {'code': 'CS201', 'name': 'Data Structures'}))
        ok(a.submit('/academic/group', {'group_code': 'SE-2401'}))
        ok(a.submit('/academic/group', {'group_code': 'SE-2402'}))
        self.sem = ids('semesters')[0]
        self.math, self.cs = ids('subjects', "code='MATH101'")[0], ids('subjects', "code='CS201'")[0]
        self.g1, self.g2 = ids('academic_groups')
        for s, g in ((self.s1, self.g1), (self.s2, self.g1), (self.s3, self.g2)):
            ok(a.submit('/academic/group/member', {'student_id': s, 'group_id': g}))
        self.off = self.assign(self.math, self.g1, self.t1)
        self.t = Session('john@test.io')

    def assign(self, subject, group, teacher):
        ok(self.admin.submit('/academic/offering', {'subject_id': subject, 'semester_id': self.sem, 'group_id': group,
                                                    'teacher_id': teacher}, referer='/academic/courses'))
        return ids('course_offerings')[-1]

    def assessment(self, title='Midterm', max_score='100', offering=None, teacher=None, weight='10', category='prefinal'):
        """Pre-Final assessment with equal weights by default, usable immediately (no approval)."""
        t = teacher or self.t
        ok(t.submit('/academic/assessment', {'offering_id': offering or self.off, 'category': category, 'title': title,
                                             'max_score': max_score, 'weight': weight}))
        return ids('assessments')[-1]

    def grade(self, aid, scores, teacher=None):
        t = teacher or self.t
        return t.submit('/academic/grades', {'assessment_id': aid, 'student_id': list(scores), 'score': [str(v) for v in scores.values()]})

    def attend(self, statuses, day, lesson=1, offering=None, teacher=None):
        t = teacher or self.t
        return t.submit('/academic/attendance', {'offering_id': offering or self.off, 'lesson_date': day.isoformat(),
                                                 'lesson_no': lesson, 'student_id': list(statuses), 'status': list(statuses.values())})


def ok(result):
    st, loc, err, notice = result
    assert st == 303 and not err and notice, (st, loc, err)
    return result


def day(n):
    return TODAY - timedelta(days=n)


# ======================================================================= US13 record attendance
def test_us13_teacher_records_edits_without_duplicates():
    w = W()
    page = w.t.get('/academic/offering/%d?tab=attendance' % w.off).text
    assert 'Edit attendance' in page and 'type="radio"' not in page          # read-only until Edit attendance
    page = w.t.get('/academic/offering/%d?tab=attendance&mode=edit' % w.off).text
    assert 'Save attendance' in page and 'Alice Brown' in page and 'Excused' in page and 'Late' not in page
    st, loc, err, notice = w.attend({w.s1: 'present', w.s2: 'absent'}, day(3))
    assert 'Attendance saved for' in notice and 'date=%s' % day(3).isoformat() in loc
    assert len(q('SELECT * FROM attendance_sessions')) == 1 and len(q('SELECT * FROM attendance_records')) == 2
    # Saving the same lesson again (edit) never duplicates the lesson or the records.
    st, loc, err, notice = w.attend({w.s1: 'present', w.s2: 'excused'}, day(3))
    assert 'updated: 1 change' in notice
    assert len(q('SELECT * FROM attendance_sessions')) == 1 and len(q('SELECT * FROM attendance_records')) == 2
    rec = q1('SELECT * FROM attendance_records WHERE student_id=%s', (w.s2,))
    assert rec['status'] == 'excused' and rec['version'] == 2
    assert q1('SELECT old_status,new_status,editor_id FROM attendance_revisions') == {'old_status': 'absent', 'new_status': 'excused', 'editor_id': w.t1}
    assert {r['action'] for r in q('SELECT action FROM audit')} >= {'attendance.saved', 'attendance.edited'}
    # Reopening the lesson shows saved statuses; persists for a new login session.
    page = Session('john@test.io').get('/academic/offering/%d?tab=attendance&date=%s&lesson=1&mode=edit' % (w.off, day(3).isoformat())).text
    assert re.search(r'name="status-%d" value="excused"[^>]*checked' % w.s2, page)
    # A second lesson on the same day is a separate lesson.
    ok(w.attend({w.s1: 'absent', w.s2: 'present'}, day(3), lesson=2))
    assert len(q('SELECT * FROM attendance_sessions')) == 2


def test_us13_browser_form_shape_is_accepted():
    w = W()
    r = w.t.post('/academic/attendance', {'offering_id': w.off, 'lesson_date': day(1).isoformat(), 'lesson_no': 1,
                                          'student_id': [w.s1, w.s2], 'status-%d' % w.s1: 'present', 'status-%d' % w.s2: 'absent'})
    assert r.status_code == 303
    assert {r['status'] for r in q('SELECT status FROM attendance_records')} == {'present', 'absent'}


def test_us13_validation_and_permissions():
    w = W()
    back = '/academic/offering/%d' % w.off
    assert 'Only Present, Absent or Excused' in w.attend({w.s1: 'late', w.s2: 'present'}, day(1))[2]
    assert 'future' in w.attend({w.s1: 'present'}, TODAY + timedelta(days=1))[2]
    assert 'within the semester' in w.attend({w.s1: 'present'}, w.start - timedelta(days=1))[2]
    assert w.t.post('/academic/attendance', {'offering_id': w.off, 'lesson_date': day(1).isoformat(), 'student_id': [w.s3],
                                             'status': ['present']}).status_code == 403            # not on the roster
    for email in ('mary@test.io', 'alice@test.io', 'parent@test.io', 'admin@test.io'):
        assert Session(email).post('/academic/attendance', {'offering_id': w.off, 'lesson_date': day(1).isoformat(),
                                                            'student_id': [w.s1], 'status': ['absent']}).status_code == 403, email
    assert w.t.post('/academic/attendance', {'offering_id': w.off, 'lesson_date': day(1).isoformat(), 'student_id': [w.s1],
                                             'status': ['absent'], 'csrf_token': 'forged'}).status_code == 403
    assert q('SELECT * FROM attendance_records') == []
    # Closed semester: read-only, existing records kept.
    ok(w.attend({w.s1: 'present'}, day(2)))
    ok(w.admin.submit('/academic/semester/status', {'semester_id': w.sem, 'status': 'closed'}))
    assert 'closed' in w.attend({w.s1: 'absent'}, day(2))[2]
    assert q1('SELECT status FROM attendance_records')['status'] == 'present'
    assert 'Save Attendance' not in w.t.get(back + '?tab=attendance').text
    # Database constraint also blocks other statuses and duplicate rows.
    with pytest.raises(Exception):
        with app.db() as c:
            c.execute("UPDATE attendance_records SET status='late'")
    with pytest.raises(Exception):
        with app.db() as c:
            r = q1('SELECT * FROM attendance_records')
            c.execute('INSERT INTO attendance_records(session_id,student_id,status,recorded_at,updated_at) VALUES(%s,%s,%s,1,1)',
                      (r['session_id'], r['student_id'], 'absent'))


# ======================================================================= US14 view grades
def test_us14_grades_table_filters_summary_and_isolation():
    w = W()
    cs_off = w.assign(w.cs, w.g1, w.t2)
    tm = Session('mary@test.io')
    a1 = w.assessment('Homework', '20', weight='30')
    a2 = w.assessment('Midterm', '100', weight='30')
    fin = w.assessment('Final', '100', category='final')   # exists but not graded: must not count as zero
    ok(w.grade(a1, {w.s1: '18', w.s2: '5'}))
    ok(w.grade(a2, {w.s1: '50', w.s2: '30'}))
    a3 = w.assessment('Lab', '50', offering=cs_off, teacher=tm)
    ok(w.grade(a3, {w.s1: '45'}, teacher=tm))
    alice = Session('alice@test.io')
    page = alice.get('/academic/my-grade-history').text
    summary = page.split('id="subject-summary"')[1].split('</table>')[0]
    # MATH provisional: (90% × 30 + 50% × 30) / 60 = 70%; CS provisional 90%; overall mean = 80%.
    # Nothing is final yet, so no letter and no Pass/Fail is shown.
    assert '70%' in summary and '90%' in summary and '80%' in summary and 'provisional' in summary
    assert '>C+<' not in summary and '>A<' not in summary and 'In progress' in summary and '>Pass<' not in summary
    # Grading the Final Exam completes MATH: 27 + 15 + 0.7 × 40 = 70 / 100 → C+, Pass.
    ok(w.grade(fin, {w.s1: '70'}))
    summary = alice.get('/academic/my-grade-history').text.split('id="subject-summary"')[1].split('</table>')[0]
    assert '>70</span> <span class="score-max">/ 100' in summary and '>C+<' in summary and '>Pass<' in summary
    table = page.split('id="grade-table"')[1].split('</table>')[0]
    for text in ('Homework', 'Midterm', 'Final', 'Not graded', 'Lab', '18', '20', '45', '50'):
        assert text in table, text
    assert '25%' not in table and 'Bob' not in page            # Bob's 5/20 = 25% never shown to Alice
    # Subject filter
    page = alice.get('/academic/my-grade-history?subject=%d' % w.cs).text
    table = page.split('id="grade-table"')[1].split('</table>')[0]
    assert 'Lab' in table and 'Midterm' not in table
    # Semester filter: another semester without data -> no foreign data; unknown semester falls back safely
    assert alice.get('/academic/my-grade-history?semester=999999').status_code == 200
    # Student without courses gets an empty state
    make_user('dan@test.io', 'student', 'Dan Kim')
    assert 'not enrolled in any course' in Session('dan@test.io').get('/academic/my-grade-history').text
    for email in ('john@test.io', 'parent@test.io'):
        assert Session(email).get('/academic/my-grade-history').status_code == 403


# ======================================================================= US15 view attendance
def test_us15_attendance_percentages_excused_and_updates():
    w = W()
    ok(w.attend({w.s1: 'present', w.s2: 'present'}, day(5)))
    ok(w.attend({w.s1: 'present', w.s2: 'absent'}, day(4)))
    ok(w.attend({w.s1: 'excused', w.s2: 'absent'}, day(3)))
    ok(w.attend({w.s1: 'absent', w.s2: 'present'}, day(2)))
    alice = Session('alice@test.io')
    page = alice.get('/academic/my-attendance').text
    summary = page.split('id="attendance-summary"')[1].split('</table>')[0]
    # Legacy attendance (no timetable): counts stay readable, but there is no schedule, so no absence figure and no retake.
    assert 'Schedule not set' in summary and '66.67%' not in summary and 'Retake required' not in summary
    lessons = page.split('id="attendance-table"')[1].split('</table>')[0]
    assert lessons.count('<tr><td') == 4 and 'Excused' in lessons and 'Absent' in lessons
    # Edits are reflected immediately
    ok(w.attend({w.s1: 'present', w.s2: 'present'}, day(2)))
    after = alice.get('/academic/my-attendance').text.split('id="attendance-summary"')[1].split('</table>')[0]
    assert '<td class="num">3</td>' in after              # present count follows the new lesson immediately
    # Only excused -> never a division error
    make_user('eve@test.io', 'student', 'Eve Novak')
    ok(w.admin.submit('/academic/group/member', {'student_id': ids('users', "email='eve@test.io'")[0], 'group_id': w.g1}))
    eve = ids('users', "email='eve@test.io'")[0]
    ok(w.attend({eve: 'excused', w.s1: 'present', w.s2: 'present'}, day(1)))
    summary = Session('eve@test.io').get('/academic/my-attendance').text.split('id="attendance-summary"')[1].split('</table>')[0]
    assert 'Schedule not set' in summary and 'Traceback' not in summary
    # Course page tab for the student shows the same number; other students and roles are blocked
    assert '100%' in alice.get('/academic/offering/%d?tab=attendance' % w.off).text
    assert Session('carol@test.io').get('/academic/offering/%d?tab=attendance' % w.off).status_code == 403
    assert Session('parent@test.io').get('/academic/my-attendance').status_code == 403


# ======================================================================= US16 + US17 dashboard and alerts
def test_us16_dashboard_metrics_charts_and_semesters():
    w = W()
    cs_off = w.assign(w.cs, w.g1, w.t2)
    tm = Session('mary@test.io')
    a1, a2 = w.assessment('Quiz', '10'), w.assessment('Midterm', '100')   # equal weights → provisional mean
    ok(w.grade(a1, {w.s1: '9'}))
    ok(w.grade(a2, {w.s1: '70'}))
    a3 = w.assessment('Lab', '50', offering=cs_off, teacher=tm)
    ok(w.grade(a3, {w.s1: '20'}, teacher=tm))
    ok(w.attend({w.s1: 'present', w.s2: 'present'}, day(3)))
    ok(w.attend({w.s1: 'absent', w.s2: 'present'}, day(2)))
    page = Session('alice@test.io').get('/dashboard').text
    # MATH = (90×10 + 70×10)/20 = 80% provisional; CS = 40%; overall = 60% (provisional); attendance 50%; 2 subjects
    assert 'Average grade' in page and '60%' in page and 'Active courses' in page
    assert 'MATH101=80%' in page and 'CS201=40%' in page          # bar chart values match the database
    # Assessment comparison: real percentages per subject and assessment title (MATH Quiz 9/10, Midterm 70/100; CS Lab 20/50)
    assert 'Assessment Comparison by Subject' in page and 'Grade trend' not in page and '<polyline' not in page
    assert 'MATH101|Quiz=90%' in page and 'MATH101|Midterm=70%' in page and 'CS201|Lab=40%' in page
    assert 'Course performance' in page and 'Pre-Final' in page and 'provisional' in page
    assert re.search(r'Absence</span><span class="stat-value"[^>]*>—<', page) and 'Schedule not set' in page
    # A previous semester with no data renders an empty state
    ok(w.admin.submit('/academic/semester', {'label': 'Old term', 'start_date': (w.start - timedelta(days=200)).isoformat(),
                                             'end_date': (w.start - timedelta(days=100)).isoformat()}))
    old = ids('semesters', "label='Old term'")[0]
    page = Session('alice@test.io').get('/dashboard?semester=%d' % old).text
    assert 'MATH101=80%' in page                                   # not her semester -> stays on the default
    with app.db() as c:                                             # give Alice a graded course in the old term
        o = c.execute('''INSERT INTO course_offerings(subject_id,semester_id,group_id,group_code_snapshot,teacher_id,created_at)
            VALUES(%s,%s,%s,'SE-2401',%s,1) RETURNING id''', (w.cs, old, w.g1, w.t2)).fetchone()['id']
        a = c.execute("INSERT INTO assessments(offering_id,kind,title,max_score,status,created_at) VALUES(%s,'exam','Old exam',100,'approved',1) RETURNING id", (o,)).fetchone()['id']
        c.execute('INSERT INTO grades(assessment_id,student_id,score,created_at,updated_at) VALUES(%s,%s,95,1,1)', (a, w.s1))
    page = Session('alice@test.io').get('/dashboard?semester=%d' % old).text
    # A legacy (uncategorised) assessment is listed but not turned into a result until a teacher configures it.
    assert 'CS201=95%' not in page and 'MATH101=80%' not in page and 'Old term' in page
    with app.db() as c:
        c.execute("UPDATE assessments SET category='prefinal', weight=60 WHERE id=%s", (a,))
    page = Session('alice@test.io').get('/dashboard?semester=%d' % old).text
    assert 'CS201=95%' in page


def test_us16_empty_dashboard():
    W()
    page = Session('carol@test.io').get('/dashboard').text
    assert ('No grades in this semester yet' in page or 'No courses in this semester' in page) and '<polyline' not in page
    assert 'No assessment results in this semester yet' in page or 'No courses in this semester' in page
    assert re.search(r'id="gpa-semester".*?<span class="stat-value">—</span>', page, re.S)     # no GPA, never 0.00


def test_us17_low_performance_alert_boundaries_and_updates():
    w = W()
    aid = w.assessment('Midterm', '100')
    ok(w.grade(aid, {w.s1: '59.99', w.s2: '60'}))
    alice, bob = Session('alice@test.io'), Session('bob@test.io')
    page = alice.get('/dashboard').text
    assert 'Low performance warning: Mathematics' in page and '59.99%' in page
    assert 'Low performance warning' not in bob.get('/dashboard').text           # exactly 60% -> no warning
    g = q1('SELECT * FROM grades WHERE student_id=%s', (w.s1,))
    ok(w.t.submit('/academic/grade/edit', {'grade_id': g['id'], 'score': '60', 'version': g['version']}))
    assert 'Low performance warning' not in alice.get('/dashboard').text
    ok(w.t.submit('/academic/grade/edit', {'grade_id': g['id'], 'score': '41', 'version': g['version'] + 1}))
    page = alice.get('/dashboard').text
    assert 'Low performance warning: Mathematics' in page and '41%' in page
    assert 'Low performance warning' not in bob.get('/dashboard').text           # never another student's alert


# ======================================================================= US18 + US19 parent
def test_us18_parent_alerts_follow_absence_not_old_attendance_rate():
    """The old Present-rate warning (below 80%) is gone. Parents are alerted only by Retake required (absence above 30% of a
    confirmed schedule; see test_stage3_absence_retake.py). Attendance recorded without a timetable never alerts."""
    w = W()
    for n, (a, b) in enumerate([('present', 'present'), ('absent', 'present'), ('absent', 'present'), ('absent', 'present')]):
        ok(w.attend({w.s1: a, w.s2: b}, day(10 - n)))                     # 25% present would have warned before
    p = Session('parent@test.io')
    dash = p.get('/dashboard').text
    assert 'Attendance warning' not in dash and 'Retake required' not in dash and 'Alice Brown' in dash
    child = p.get('/academic/parent/%d' % w.s1).text
    assert 'Attendance warning' not in child and 'Retake required' not in child
    other = Session('other.parent@test.io')
    assert 'Alice Brown' not in other.get('/dashboard').text
    assert other.get('/academic/parent/%d' % w.s1).status_code == 404


def test_us19_child_selector_filters_consistency_and_unlink():
    w = W()
    link_parent(w.p1, w.s2)                                  # Paula has two children
    aid = w.assessment('Midterm', '100')
    ok(w.grade(aid, {w.s1: '72.5', w.s2: '91'}))
    ok(w.attend({w.s1: 'present', w.s2: 'absent'}, day(2)))
    p = Session('parent@test.io')
    r = p.client.get('/academic/parent?child=%d&tab=grades' % w.s2, follow_redirects=False)
    assert r.headers['location'].startswith('/academic/parent/%d?tab=grades' % w.s2)
    page = p.get('/academic/parent/%d?tab=grades' % w.s2).text
    assert 'Bob Green' in page and '91' in page and '72.5' not in page
    assert 'value="%d"' % w.s1 in page.split('id="f-child"')[1].split('</select>')[0]       # selector lists both children
    assert 'value="%d"' % w.s3 not in page.split('id="f-child"')[1].split('</select>')[0]
    # Same numbers as the student's own page (shared calculation)
    sp = Session('alice@test.io').get('/academic/my-grade-history').text.split('id="subject-summary"')[1].split('</table>')[0]
    pp = p.get('/academic/parent/%d?tab=grades' % w.s1).text.split('id="subject-summary"')[1].split('</table>')[0]
    assert re.findall(r'\d+(?:\.\d+)?%', sp) == re.findall(r'\d+(?:\.\d+)?%', pp)
    att = p.get('/academic/parent/%d?tab=attendance' % w.s2).text
    assert 'id="attendance-table"' in att and 'Absent' in att and 'Schedule not set' in att
    assert p.get('/academic/parent/%d?tab=grades&subject=%d' % (w.s1, w.cs)).status_code == 200
    # Selecting an unlinked child via the selector falls back to a linked child; direct URL is refused
    r = p.client.get('/academic/parent?child=%d' % w.s3, follow_redirects=False)
    assert '/academic/parent/%d' % w.s3 not in r.headers['location']
    assert p.get('/academic/parent/%d' % w.s3).status_code == 404
    p.post('/unlink', {'other': w.s2})
    assert p.get('/academic/parent/%d?tab=grades' % w.s2).status_code == 404
    assert 'Bob Green' not in p.get('/dashboard').text
    none = make_user('lonely@test.io', 'parent', 'No Child')
    assert 'No linked child' in Session('lonely@test.io').get('/academic/parent').text


# ======================================================================= US20 reports
def _xlsx(content):
    import openpyxl
    return openpyxl.load_workbook(io.BytesIO(content))


def test_us20_reports_pdf_xlsx_scope_and_values():
    w = W()
    aid = w.assessment('Midterm', '100', weight='60')
    fin = w.assessment('Final', '100', category='final')
    ok(w.grade(aid, {w.s1: '72.5', w.s2: '88'}))
    ok(w.grade(fin, {w.s1: '72.5', w.s2: '88'}))
    ok(w.attend({w.s1: 'present', w.s2: 'absent'}, day(2)))
    url = '/academic/reports/download?scope=%s&group_id=%d&student_id=%d&semester=%d&format=%s'
    r = w.t.client.get(url % ('group', w.g1, 0, w.sem, 'pdf'))
    assert r.status_code == 200 and r.headers['content-type'] == 'application/pdf' and r.content.startswith(b'%PDF-')
    assert 'attachment;' in r.headers['content-disposition'] and r.headers['cache-control'] == 'no-store'
    r = w.t.client.get(url % ('group', w.g1, 0, w.sem, 'xlsx'))
    assert r.status_code == 200 and 'spreadsheetml' in r.headers['content-type']
    wb = _xlsx(r.content)
    assert wb.sheetnames == ['Summary', 'Grades', 'Attendance']
    rows = [[c.value for c in row] for row in wb['Summary'].iter_rows()]
    alice = next(rw for rw in rows if rw[0] == 'Alice Brown')
    assert alice[2] == 'MATH101' and alice[9] == 72.5 and alice[10] == 'Final' and alice[11] == 'C+' and alice[12] == 'Pass'
    assert alice[16] is None and alice[17] == 'Schedule not set'      # unscheduled: no absence figure
    bob = next(rw for rw in rows if rw[0] == 'Bob Green')
    assert bob[9] == 88.0 and bob[11] == 'B+' and bob[14] == 1 and bob[16] is None
    grades = [[c.value for c in row] for row in wb['Grades'].iter_rows(min_row=2)]
    assert ['Alice Brown', 'MATH101', 'Mathematics', 'Midterm', 'Pre-Final'] == grades[0][:5] and grades[0][6:9] == [72.5, 100.0, 72.5]
    assert grades[0][9:11] == [60.0, 43.5]                    # weight and weighted points (72.5% × 60)
    att = [[c.value for c in row] for row in wb['Attendance'].iter_rows(min_row=2)]
    assert len(att) == 2 and {a[5] for a in att} == {'Present', 'Absent'}
    # Individual student report (teacher) in both formats
    r = w.t.client.get(url % ('student', 0, w.s1, w.sem, 'pdf'))
    assert r.status_code == 200 and r.content.startswith(b'%PDF-')
    r = w.t.client.get(url % ('student', 0, w.s1, 0, 'xlsx'))
    assert _xlsx(r.content)['Summary']['B2'].value == 'Individual student report'
    # Teacher scope: no report for a group/student outside their courses; students/parents never
    assert w.t.client.get(url % ('group', w.g2, 0, w.sem, 'pdf')).status_code == 403
    assert w.t.client.get(url % ('student', 0, w.s3, w.sem, 'pdf')).status_code == 403
    for email in ('alice@test.io', 'parent@test.io'):
        assert Session(email).client.get(url % ('group', w.g1, 0, w.sem, 'pdf')).status_code == 403
    assert w.t.client.get(url % ('group', w.g1, 0, w.sem, 'docx')).status_code == 400
    # Admin can report on any group, including an empty one
    r = w.admin.client.get(url % ('group', w.g2, 0, w.sem, 'pdf'))
    assert r.status_code == 200 and r.content.startswith(b'%PDF-')
    r = w.admin.client.get(url % ('group', w.g2, 0, w.sem, 'xlsx'))
    assert 'Carol White' in [c.value for c in _xlsx(r.content)['Summary']['A']]
    assert 'report.generated' in {x['action'] for x in q('SELECT action FROM audit')}
    page = w.t.get('/academic/reports').text
    assert 'SE-2401' in page and 'SE-2402' not in page and 'Carol' not in page


# ======================================================================= US21 class comparison
def test_us21_compare_groups_values_permissions_and_edge_cases():
    w = W()
    url = '/academic/teacher/compare?semester=%d' % w.sem
    assert 'At least two groups are needed' in w.t.get(url).text           # only one group so far
    cs2 = w.assign(w.cs, w.g2, w.t1)                                           # different subject in SE-2402
    a1 = w.assessment('Midterm', '100')
    ok(w.grade(a1, {w.s1: '80', w.s2: '60'}))                                 # course avg mean(80, 60) = 70
    a2 = w.assessment('Lab', '50', offering=cs2)
    ok(w.grade(a2, {w.s3: '45'}))                                             # 90
    ok(w.attend({w.s1: 'present', w.s2: 'absent'}, day(2)))                   # SE-2401: 50%
    ok(w.attend({w.s3: 'excused'}, day(2), offering=cs2))                     # SE-2402: N/A (only excused)
    page = w.t.get(url + '&group=%d&group=%d' % (w.g1, w.g2)).text
    table = page.split('id="comparison-table"')[1].split('</table>')[0]
    row1 = table.split('SE-2401')[1].split('</tr>')[0]
    row2 = table.split('SE-2402')[1].split('</tr>')[0]
    assert 'MATH101' in row1 and '>2<' in row1 and '70%' in row1 and 'Schedule not set' in row1
    assert 'CS201' in row2 and '>1<' in row2 and '90%' in row2 and 'Schedule not set' in row2
    assert 'SE-2401=70%' in page and 'SE-2402=90%' in page                   # grade chart matches table
    assert 'SE-2401=N/A' in page and 'SE-2402=N/A' in page                   # absence chart matches table (no schedules)
    assert 'Select at least two groups' in w.t.get(url + '&group=%d' % w.g1).text
    assert w.t.get(url + '&group=%d&group=999999' % w.g1).status_code == 403
    tm = Session('mary@test.io')
    assert tm.get(url + '&group=%d&group=%d' % (w.g1, w.g2)).status_code == 403
    for email in ('alice@test.io', 'parent@test.io', 'admin@test.io'):
        assert Session(email).get(url).status_code == 403


def test_us21_group_without_results_is_safe():
    w = W()
    w.assign(w.cs, w.g2, w.t1)
    page = w.t.get('/academic/teacher/compare?semester=%d&group=%d&group=%d' % (w.sem, w.g1, w.g2)).text
    assert 'SE-2401=N/A' in page and 'SE-2402=N/A' in page and 'id="comparison-table"' in page


# ======================================================================= regression: earlier stories unaffected
def test_regression_grade_entry_edit_history_still_work_with_attendance():
    w = W()
    aid = w.assessment('Midterm', '100')
    ok(w.grade(aid, {w.s1: '70'}))
    g = q1('SELECT * FROM grades')
    ok(w.t.submit('/academic/grade/edit', {'grade_id': g['id'], 'score': '75', 'version': 1, 'reason': 'Recount'}))
    ok(w.attend({w.s1: 'present', w.s2: 'present'}, day(1)))
    assert q1('SELECT score FROM grades')['score'] == D('75.00') and len(q('SELECT * FROM grade_revisions')) == 1
    assert 'Recount' in Session('alice@test.io').get('/academic/grade/%d/history' % g['id']).text


def test_parent_sidebar_attendance_item_opens_the_attendance_tab():
    w = W()
    ok(w.attend({w.s1: 'present', w.s2: 'present'}, day(3)))
    ok(w.attend({w.s1: 'absent', w.s2: 'present'}, day(2)))
    p = Session('parent@test.io')
    page = p.get('/academic/parent/%d?tab=attendance' % w.s1).text
    nav = page.split('class="sb-nav"')[1].split('</nav>')[0]
    labels = re.findall(r'<span>([^<]+)</span>', nav)
    # Attendance is no longer a separate sidebar item: it is a tab of Child Performance, which stays highlighted.
    assert labels == ['Overview', 'Child Performance', 'Schedule', 'AI Assistant', 'Profile']
    assert re.search(r'sb-link active" href="[^"]*\?tab=courses"[^>]*>.*?<span>Child Performance</span>', nav, re.S)
    assert len(re.findall(r'sb-link active', nav)) == 1
    # The Attendance tab, its percentages, history and US18 warnings are unchanged.
    tabs = page.split('class="tabs"')[1].split('</nav>')[0]
    for tab in ('Courses', 'Grades', 'Attendance', 'Grade history'):
        assert tab in tabs
    assert 'id="attendance-summary"' in page and 'id="attendance-table"' in page and 'Schedule not set' in page
    assert 'Retake required' not in page and 'Retake required' not in p.get('/dashboard').text

