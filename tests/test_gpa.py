"""Stage 4: letter grades, grade points and GPA. Pure rules run without a database; the rest only against
SMARTTRACK_TEST_DATABASE_URL (name must contain "test"). All names and emails are fictional."""
import re
from datetime import date, timedelta
from decimal import Decimal

import pytest

import app
import gpa
import performance as perf
from helpers import (check_safe_test_database, drop_all_tables, truncate_all, make_user, link_parent, q, q1, Session, TEST_DB)

D = Decimal


# ======================================================================= pure rules
BOUNDARIES = [(100, 'A', '4.00'), (95, 'A', '4.00'), ('94.99', 'A-', '3.67'), (90, 'A-', '3.67'), ('89.99', 'B+', '3.33'),
              (85, 'B+', '3.33'), (84, 'B', '3.00'), (80, 'B', '3.00'), (79, 'B-', '2.67'), (75, 'B-', '2.67'),
              (74, 'C+', '2.33'), (70, 'C+', '2.33'), (69, 'C', '2.00'), (65, 'C', '2.00'), (64, 'C-', '1.67'),
              (60, 'C-', '1.67'), ('59.99', 'D+', '1.33'), (55, 'D+', '1.33'), (54, 'D', '1.00'), (50, 'D', '1.00'),
              ('49.99', 'FX', '0.00'), (25, 'FX', '0.00'), ('24.99', 'F', '0.00'), (0, 'F', '0.00')]


@pytest.mark.nodb
@pytest.mark.parametrize('pct,letter,points', BOUNDARIES)
def test_every_band_boundary(pct, letter, points):
    assert gpa.letter_for(D(str(pct))) == letter and gpa.POINTS[letter] == D(points)


@pytest.mark.nodb
def test_fx_and_f_are_distinct_failing_letters_with_zero_points():
    assert gpa.letter_for(40) == 'FX' and gpa.letter_for(10) == 'F'
    assert gpa.POINTS['FX'] == gpa.POINTS['F'] == D('0.00')
    assert len(gpa.GRADE_TABLE) == 12 and [r[1] for r in gpa.GRADE_TABLE][-2:] == ['FX', 'F']


@pytest.mark.nodb
def test_display_rounding_only_at_the_end():
    # (4.00*5 + 2.67*3) / 8 = 3.50125 -> 3.50 ; the unrounded value is kept in the result
    rows = [dict(counts=True, points=D('4.00'), credits=D(5), code='M'), dict(counts=True, points=D('2.67'), credits=D(3), code='P')]
    g = gpa.gpa_of(rows)
    assert g['value'] == D('28.01') / 8 and g['text'] == '3.50'
    assert gpa.fmt_gpa(D('3.345')) == '3.35' and gpa.fmt_gpa(D('3.3449')) == '3.34'
    assert gpa.gpa_of([])['text'] == '—' and gpa.gpa_of([])['status'] == 'none'
    inc = gpa.gpa_of(rows + [dict(counts=True, points=D('3'), credits=None, code='X')])
    assert inc['status'] == 'incomplete' and inc['text'] == 'Incomplete' and inc['missing'] == ['X'] and inc['value'] is None


# ======================================================================= database fixtures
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


def ex(sql, args=()):
    with app.db() as c:
        c.execute(sql, args)


def one(sql, args=()):
    with app.db() as c:
        return c.execute(sql, args).fetchone()


class G:
    """Admin, students Ada and Ben, Ada's parent, a teacher. Three semesters (two closed, one current) and helpers to
    create subjects, offerings and final grades directly in the database."""

    def __init__(self):
        today = date.today()
        self.admin_id = make_user('admin@test.io', 'admin', 'Main Admin')
        self.teacher = make_user('tom@test.io', 'teacher', 'Tom Teacher')
        self.ada = make_user('ada@test.io', 'student', 'Ada Student')
        self.ben = make_user('ben@test.io', 'student', 'Ben Student')
        self.parent = make_user('pat@test.io', 'parent', 'Pat Parent')
        link_parent(self.parent, self.ada)
        self.group = one("INSERT INTO academic_groups(group_code,created_at) VALUES('IS-2401',1) RETURNING id")['id']
        for s in (self.ada, self.ben):
            ex("INSERT INTO group_memberships(student_id,group_id,group_code_snapshot,since_at) VALUES(%s,%s,'IS-2401',1)", (s, self.group))
        self.s1 = self.semester('Autumn A', today - timedelta(days=600), 'closed')
        self.s2 = self.semester('Spring B', today - timedelta(days=400), 'closed')
        self.s3 = self.semester('Autumn C', today - timedelta(days=30), 'active', current=True)

    def semester(self, label, start, status, current=False):
        return one('''INSERT INTO semesters(label,start_date,end_date,status,is_current) VALUES(%s,%s,%s,%s,%s) RETURNING id''',
                   (label, start, start + timedelta(days=150), status, current))['id']

    def subject(self, code, credits):
        return one('INSERT INTO subjects(code,name,credits) VALUES(%s,%s,%s) RETURNING id', (code, code + ' course', credits))['id']

    def offering(self, subject, semester):
        return one("INSERT INTO course_offerings(subject_id,semester_id,group_id,group_code_snapshot,teacher_id,created_at) "
                   "VALUES(%s,%s,%s,'IS-2401',%s,1) RETURNING id", (subject, semester, self.group, self.teacher))['id']

    def grade(self, offering, student, pre=None, fin=None):
        """Pre-Final (60 %) and Final Exam (40 %) scores out of 100; None leaves that assessment ungraded."""
        if not q('SELECT 1 x FROM assessments WHERE offering_id=%s', (offering,)):
            for title, cat, weight in (('Midterm', 'prefinal', 60), ('Final exam', 'final', 40)):
                ex("INSERT INTO assessments(offering_id,kind,title,max_score,category,weight,created_at) VALUES(%s,%s,%s,100,%s,%s,1)",
                   (offering, 'exam' if cat == 'final' else 'assignment', title, cat, weight))
        for a in q('SELECT id,category FROM assessments WHERE offering_id=%s', (offering,)):
            score = pre if a['category'] == 'prefinal' else fin
            if score is not None:
                ex('INSERT INTO grades(assessment_id,student_id,score,created_at,updated_at) VALUES(%s,%s,%s,1,1) '
                   'ON CONFLICT (assessment_id,student_id) DO UPDATE SET score=EXCLUDED.score', (a['id'], student, score))

    def take(self, code, credits, semester, pct, student=None, **kw):
        sid = one('SELECT id FROM subjects WHERE code=%s', (code,))
        subject = sid['id'] if sid else self.subject(code, credits)
        o = self.offering(subject, semester)
        self.grade(o, student or self.ada, pct, pct) if not kw else self.grade(o, student or self.ada, **kw)
        return o


def summary(student, semester):
    with app.db() as c:
        return gpa.student_gpa(c, student, semester)


# ======================================================================= calculation on real data
def test_unequal_credit_weights_semester_and_cumulative(clean):
    g = G()
    g.take('MATH101', 5, g.s1, 96)          # A  4.00 x 5 = 20.00
    g.take('PHYS101', 3, g.s1, 76)          # B- 2.67 x 3 =  8.01
    g.take('CHEM101', 2, g.s2, 82)          # B  3.00 x 2 =  6.00
    s = summary(g.ada, g.s1)
    assert s['semester']['value'] == D('28.01') / 8 and s['semester']['text'] == '3.50' and s['semester']['credits'] == 8
    assert s['cumulative']['value'] == D('34.01') / 10 and s['cumulative']['text'] == '3.40'
    assert summary(g.ada, g.s2)['semester']['text'] == '3.00'
    row = {r['code']: r for r in s['semester_rows']}
    assert (row['MATH101']['letter'], row['MATH101']['points'], row['MATH101']['credits']) == ('A', D('4.00'), D(5))
    assert row['PHYS101']['letter'] == 'B-' and row['PHYS101']['counts']


def test_unfinished_courses_are_excluded_and_no_results_shows_dash(clean):
    g = G()
    g.take('MATH101', 5, g.s1, 90)                                   # A-  3.67
    g.take('PHYS101', 4, g.s1, None, pre=50)                         # Final Exam not graded yet: unfinished
    s = summary(g.ada, g.s1)
    assert s['semester']['text'] == '3.67' and s['semester']['courses'] == 1
    assert {r['code']: r['status'] for r in s['semester_rows']} == {'MATH101': 'counts', 'PHYS101': 'unfinished'}
    only_open = summary(g.ada, g.s3)
    assert only_open['semester']['text'] == '—' and only_open['semester']['status'] == 'none'
    assert summary(g.ben, g.s1)['cumulative']['text'] == '—'          # no courses at all


def test_finalized_failures_count_as_zero_points(clean):
    g = G()
    g.take('MATH101', 4, g.s1, 100)                                  # A  4.00 x 4 = 16
    g.take('PHYS101', 4, g.s1, 40)                                   # FX 0.00 x 4 = 0
    g.take('CHEM101', 2, g.s1, 10)                                   # F  0.00 x 2 = 0
    s = summary(g.ada, g.s1)
    assert s['semester']['text'] == '1.60' and s['semester']['courses'] == 3          # 16 / 10
    rows = {r['code']: r for r in s['semester_rows']}
    assert rows['PHYS101']['letter'] == 'FX' and rows['CHEM101']['letter'] == 'F'
    assert rows['PHYS101']['points'] == 0 and rows['PHYS101']['counts']


def test_missing_credits_make_the_gpa_incomplete_until_an_admin_fills_them(clean):
    g = G()
    g.take('MATH101', 5, g.s1, 100)
    g.take('PHYS101', None, g.s1, 80)                                # credits unknown: never guessed
    s = summary(g.ada, g.s1)
    assert s['semester']['status'] == 'incomplete' and s['semester']['text'] == 'Incomplete' and s['semester']['missing'] == ['PHYS101']
    assert s['cumulative']['status'] == 'incomplete'
    assert one('SELECT credits FROM subjects WHERE code=%s', ('PHYS101',))['credits'] is None
    ex("UPDATE subjects SET credits=3 WHERE code='PHYS101'")
    s = summary(g.ada, g.s1)
    assert s['semester']['text'] == '3.63' and s['semester']['status'] == 'ok'        # (20 + 9) / 8 = 3.625


def test_repeated_subject_uses_only_the_latest_finalized_attempt(clean):
    g = G()
    g.take('MATH101', 5, g.s1, 100)
    g.take('PHYS101', 4, g.s1, 30)                                   # FX, 0.00
    assert summary(g.ada, g.s1)['cumulative']['text'] == '2.22'      # 20 / 9
    phys = one("SELECT id FROM subjects WHERE code='PHYS101'")['id']
    second = g.offering(phys, g.s2)
    g.grade(second, g.ada, 100, 100)
    s = summary(g.ada, g.s2)
    assert s['cumulative']['text'] == '4.00' and s['semester']['text'] == '4.00'      # 36 / 9, the failed attempt is replaced
    old = [r for r in summary(g.ada, g.s1)['semester_rows'] if r['code'] == 'PHYS101'][0]
    assert old['status'] == 'replaced' and old['replaced_by'] == 'Spring B' and not old['counts']
    # A later attempt that is not finalized yet replaces nothing.
    ex('DELETE FROM grades WHERE assessment_id IN (SELECT id FROM assessments WHERE offering_id=%s)', (second,))
    g.grade(second, g.ada, 70, None)
    assert summary(g.ada, g.s2)['cumulative']['text'] == '2.22'
    # A repeated attempt with a lower grade still replaces the better one (most recent grade).
    g.grade(second, g.ada, 60, 60)
    assert summary(g.ada, g.s2)['cumulative']['text'] == '2.96'       # (20 + 1.67 x 4) / 9 = 2.964


def test_retake_required_counts_as_f_and_keeps_the_numeric_grade(clean):
    g = G()
    g.take('MATH101', 5, g.s1, 100)
    o = g.take('PHYS101', 5, g.s1, 85)                               # passing grade, but more than 30 % absence
    ex('''INSERT INTO course_outcomes(offering_id,student_id,subject_id,semester_id,absence_state,missed_minutes,total_minutes,
          retake_required,grade_state,grade_pct,grade_passed,outcome,credits,credits_earned,recorded_at)
          SELECT %s,%s,subject_id,semester_id,'calculated',600,1800,TRUE,'final',85,TRUE,'retake',5,FALSE,1 FROM course_offerings WHERE id=%s''',
       (o, g.ada, o))
    s = summary(g.ada, g.s1)
    row = {r['code']: r for r in s['semester_rows']}['PHYS101']
    assert row['letter'] == 'F' and row['points'] == 0 and row['reason'] == 'attendance' and row['counts']
    assert row['percent'] == D(85)                                    # numeric grade stays visible
    assert s['semester']['text'] == '2.00'                            # 20 / 10
    # Taking the subject again later: the new attempt decides, the retake attempt is replaced.
    phys = one("SELECT id FROM subjects WHERE code='PHYS101'")['id']
    g.grade(g.offering(phys, g.s2), g.ada, 88, 88)                    # B+ 3.33
    assert summary(g.ada, g.s2)['cumulative']['text'] == '3.67'       # (20 + 16.65) / 10 = 3.665


def test_prefinal_below_16_turns_fx_into_f(clean):
    g = G()
    g.take('MATH101', 4, g.s1, None, pre=15, fin=30)                 # 9 + 12 = 21 -> F
    g.take('PHYS101', 4, g.s1, None, pre=40, fin=20)                 # 24 + 8 = 32 -> FX
    rows = {r['code']: r['letter'] for r in summary(g.ada, g.s1)['semester_rows']}
    assert rows == {'MATH101': 'F', 'PHYS101': 'FX'}


def test_closed_semester_keeps_its_credits_when_the_subject_changes_later(clean):
    g = G()
    g.take('MATH101', 5, g.s3, 100)                                  # open semester, A
    g.take('PHYS101', 3, g.s3, 76)                                   # open semester, B-
    admin = Session('admin@test.io')
    before = summary(g.ada, g.s3)['semester']['text']
    assert before == '3.50'
    r = admin.submit('/academic/semester/status', {'semester_id': g.s3, 'status': 'closed'}, referer='/academic/semesters')
    assert r[0] == 303 and not r[2]
    assert [x['credits_frozen'] for x in q("SELECT credits_frozen FROM course_offerings ORDER BY id")] == [D(5), D(3)]
    rec = admin.submit('/academic/subject', {'subject_id': one("SELECT id FROM subjects WHERE code='MATH101'")['id'],
                                             'code': 'MATH101', 'name': 'MATH101 course', 'credits': '2', 'contact_hours': ''})
    assert rec[0] == 303 and one("SELECT credits FROM subjects WHERE code='MATH101'")['credits'] == D(2)
    assert summary(g.ada, g.s3)['semester']['text'] == before         # history preserved: still 5 credits
    # A new open semester uses the new value.
    spring = g.semester('Spring D', date.today() + timedelta(days=200), 'active')
    g.offering(one("SELECT id FROM subjects WHERE code='MATH101'")['id'], spring)
    g.grade(one('SELECT MAX(id) id FROM course_offerings')['id'], g.ben, 100, 100)
    assert summary(g.ben, spring)['cumulative']['text'] == '4.00'


def test_migration_freezes_existing_closed_semesters_once_without_inventing_credits(clean):
    g = G()
    g.take('MATH101', 5, g.s1, 90)
    g.take('NOCR101', None, g.s1, 90)
    ex('ALTER TABLE course_offerings DROP COLUMN credits_frozen')
    app.setup()
    app.setup()                                                      # repeatable
    rows = {r['code']: r['credits_frozen'] for r in q('SELECT sub.code,o.credits_frozen FROM course_offerings o JOIN subjects sub ON sub.id=o.subject_id')}
    assert rows == {'MATH101': D(5), 'NOCR101': None}
    ex("UPDATE subjects SET credits=9 WHERE code='MATH101'")
    app.setup()
    assert one("SELECT credits_frozen FROM course_offerings WHERE credits_frozen IS NOT NULL")['credits_frozen'] == D(5)


# ======================================================================= pages and permissions
def test_dashboard_and_grades_show_gpa_in_english_and_russian(clean):
    g = G()
    g.take('MATH101', 5, g.s1, 96)
    g.take('PHYS101', 3, g.s1, 76)
    g.take('CHEM101', 2, g.s3, 82)
    ada = Session('ada@test.io')
    dash = ada.get('/dashboard').text
    assert 'Semester GPA' in dash and 'Cumulative GPA' in dash
    assert re.search(r'id="gpa-semester".*?<span class="stat-value">3\.00</span>', dash, re.S)
    assert re.search(r'id="gpa-cumulative".*?<span class="stat-value">3\.40</span>', dash, re.S)      # (20+8.01+6)/10 = 3.401
    page = ada.get('/academic/my-grade-history?semester=%d' % g.s1).text
    assert 'id="gpa-table"' in page and 'Grade points' in page and 'Counts toward GPA' in page
    assert re.search(r'id="gpa-semester".*?<span class="stat-value">3\.50</span>', page, re.S)
    assert 'MATH101' in page and 'class="strong">A</span>' in page
    ada.client.get('/lang/ru', headers={'referer': 'http://testserver/dashboard'})
    ru = ada.get('/dashboard').text
    assert 'GPA семестра' in ru and 'Совокупный GPA' in ru
    ru_page = ada.get('/academic/my-grade-history?semester=%d' % g.s1).text
    assert 'Учитывается в GPA' in ru_page and 'Баллы' in ru_page


def test_incomplete_and_empty_gpa_are_visible_on_the_dashboard(clean):
    g = G()
    g.take('PHYS101', None, g.s1, 80)
    ada, ben = Session('ada@test.io'), Session('ben@test.io')
    page = ada.get('/academic/my-grade-history?semester=%d' % g.s1).text
    assert 'Incomplete' in page and 'Credits missing for PHYS101' in page and 'Credits not set' in page
    assert re.search(r'id="gpa-cumulative".*?<span class="stat-value">—</span>', ben.get('/dashboard').text, re.S)


def test_students_see_only_their_own_gpa_and_other_roles_see_none(clean):
    g = G()
    g.take('MATH101', 5, g.s1, 100)                                  # Ada 4.00
    g.take('PHYS101', 4, g.s1, 55, student=g.ben)                    # Ben D+ 1.33
    ada, ben = Session('ada@test.io'), Session('ben@test.io')
    spoof = ben.get('/academic/my-grade-history?student_id=%d&semester=%d' % (g.ada, g.s1)).text
    assert 'Ada Student' not in spoof
    assert re.search(r'id="gpa-semester".*?<span class="stat-value">1\.33</span>', spoof, re.S)     # Ben's own GPA, not Ada's 4.00
    assert re.search(r'id="gpa-cumulative".*?<span class="stat-value">1\.33</span>', ben.get('/dashboard?semester=%d' % g.s1).text, re.S)
    assert re.search(r'id="gpa-cumulative".*?<span class="stat-value">4\.00</span>', ada.get('/dashboard').text, re.S)
    for who in ('pat@test.io', 'tom@test.io', 'admin@test.io'):
        s = Session(who)
        assert s.get('/academic/my-grade-history').status_code in (302, 303, 403)
    for who in ('tom@test.io', 'admin@test.io'):
        assert 'Cumulative GPA' not in Session(who).get('/dashboard').text
    # The parent Overview shows the GPA of the linked child only (Ada 4.00), never another student's (Ben 1.33).
    pat = Session('pat@test.io').get('/dashboard?semester=%d' % g.s1).text
    assert re.search(r'id="gpa-cumulative".*?<span class="stat-value">4\.00</span>', pat, re.S) and 'Ben' not in pat
    parent_page = Session('pat@test.io').get('/academic/parent/%d?tab=grades' % g.ada).text
    assert 'Cumulative GPA' not in parent_page and 'GPA' not in re.sub(r'<[^>]+>', ' ', parent_page).replace('Grade Point', '')
