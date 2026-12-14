"""Final refinement: weighted grading (Pre-Final 60 % / Final Exam 40 %), no assessment approval, permanent deletion of
assessments and users, navigation changes. PostgreSQL tests use only SMARTTRACK_TEST_DATABASE_URL."""
import re
from decimal import Decimal as D
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import app
from helpers import (check_safe_test_database, drop_all_tables, truncate_all, TEST_DB, Session, make_user, q, q1, ids,
                     PASSWORD, csrf_of)
from test_integration import World, grade_of

ROOT = Path(app.ROOT)


# ------------------------------------------------------------------ static checks (no database)
def test_public_homepage_has_no_demo_course():
    html = TestClient(app.app).get('/').text
    for fake in ('MATH101', 'Calculus', 'Midterm exam', 'Homework 1', 'Final project', 'Awaiting approval'):
        assert fake not in html, fake
    assert 'href="/register"' in html and 'href="/login"' in html and 'class="hero"' in html and 'class="preview"' in html
    ru = TestClient(app.app)
    ru.get('/lang/ru')
    assert 'Calculus' not in ru.get('/').text


def test_sidebars_without_redundant_links():
    shell = (ROOT / 'templates/app.html').read_text()
    teacher = shell.split("role == 'teacher'")[1].split('elif')[0]
    for gone in ("'Attendance'", "'Assessments'", "'Gradebook'"):
        assert gone not in teacher
    for kept in ("'Overview'", "'My Courses'", "'Reports'", "'Class Comparison'", "'Profile'"):
        assert kept in teacher
    parent = shell.split("role == 'parent'")[1].split('{%- else')[0]
    for kept in ("'Overview'", "'Child Performance'", "'Schedule'", "'AI Assistant'", "'Profile'"):   # parent navigation
        assert kept in parent
    for gone in ("'Grades'", "'Attendance'"):                     # now only tabs inside Child Performance
        assert gone not in parent
    student = shell.split("role == 'student'")[1].split('elif')[0]
    assert "'My Group'" not in student and '/academic/my-group' not in student


def test_no_approval_ui_left_in_templates():
    for f in (ROOT / 'templates').glob('*.html'):
        text = f.read_text()
        for gone in ('/academic/assessment/review', 'Submit for approval', 'Assessment approval', 'pending_assessments'):
            assert gone not in text, (f.name, gone)


# ------------------------------------------------------------------ database fixtures
@pytest.fixture(autouse=True)
def fresh_database(request):
    if 'nodb' in request.keywords:
        yield
        return
    check_safe_test_database()
    previous = app.DATABASE_URL
    app.DATABASE_URL = TEST_DB
    drop_all_tables()
    app.setup()
    truncate_all()
    yield
    app.DATABASE_URL = previous


for _name in ('test_public_homepage_has_no_demo_course', 'test_sidebars_without_redundant_links',
              'test_no_approval_ui_left_in_templates'):
    globals()[_name] = pytest.mark.nodb(globals()[_name])


def create(t, offering, title, max_score='100', weight='20', category='prefinal', description=''):
    return t.submit('/academic/assessment', {'offering_id': offering, 'category': category, 'title': title,
                                             'description': description, 'max_score': max_score, 'weight': weight})


def last_id():
    return ids('assessments')[-1]


# ------------------------------------------------------------------ assessment workflow
def test_teacher_creates_and_grades_immediately_then_edits():
    w = World()
    t = Session('john@test.io')
    st, loc, err, ok = create(t, w.offering, 'Midterm 1', description='Chapters 1–4\nNo calculators')
    assert not err and 'enter grades now' in ok and 'tab=grades' in loc and loc.endswith('#grading')
    aid = last_id()
    page = t.get(loc.split('#')[0]).text
    assert 'Save grades' in page and 'max score 100' in page and 'Alice Brown' in page
    assert '2 grade(s) saved' in t.submit('/academic/grades', {'assessment_id': aid, 'student_id': [w.s1, w.s2],
                                                                'score': ['80', '95']})[3]
    # Edit name, description, weight and maximum after grades exist.
    st, loc, err, ok = t.submit('/academic/assessment/update', {'assessment_id': aid, 'title': 'Midterm I', 'description': 'New',
                                                                'max_score': '120', 'weight': '25'})
    assert not err and 'updated' in ok
    a = q1('SELECT * FROM assessments WHERE id=%s', (aid,))
    assert a['title'] == 'Midterm I' and a['max_score'] == 120 and a['weight'] == 25 and a['updated_by'] == w.t1
    rev = q1('SELECT * FROM assessment_revisions WHERE assessment_id=%s', (aid,))
    assert 'Max score: 100 → 120' in rev['changes'] and 'Weight: 20% → 25%' in rev['changes'] and 'Name: Midterm 1 → Midterm I' in rev['changes']
    assert [g['score'] for g in q('SELECT score FROM grades ORDER BY id')] == [80, 95]          # grades untouched
    # Lowering the maximum below an existing score is refused with the reason; nothing changes.
    st, loc, err, ok = t.submit('/academic/assessment/update', {'assessment_id': aid, 'title': 'Midterm I', 'max_score': '90',
                                                                'weight': '25'})
    assert 'above 90' in err and "Bob O'Neil: 95" in err
    assert q1('SELECT max_score FROM assessments WHERE id=%s', (aid,))['max_score'] == 120
    assert [g['score'] for g in q('SELECT score FROM grades ORDER BY id')] == [80, 95]
    # Editing a saved grade keeps the revision history.
    g = grade_of(aid, w.s1)
    assert 'updated from 80 to 84' in t.submit('/academic/grade/edit', {'grade_id': g['id'], 'score': '84', 'version': 1,
                                                                       'reason': 'Re-marked'})[3]
    assert q1('SELECT old_score,new_score,reason FROM grade_revisions') == {'old_score': 80, 'new_score': 84, 'reason': 'Re-marked'}
    assert 'Re-marked' in t.get('/academic/grade/%d/history' % g['id']).text
    # Score above the (current) maximum is refused.
    assert 'between 0 and 120' in t.submit('/academic/grade/edit', {'grade_id': g['id'], 'score': '121', 'version': 2})[2]


def test_unauthorized_teacher_cannot_create_edit_delete_or_view():
    w = World()
    t1, t2 = Session('john@test.io'), Session('mary@test.io')
    create(t1, w.offering, 'Quiz')
    aid = last_id()
    assert t2.post('/academic/assessment/update', {'assessment_id': aid, 'title': 'Hacked', 'max_score': '5', 'weight': '5'}).status_code == 403
    assert t2.post('/academic/assessment/delete', {'assessment_id': aid, 'expected_grades': 0, 'confirm': 'delete'}).status_code == 403
    assert t2.get('/academic/assessment/%d' % aid).status_code == 403
    for email in ('alice@test.io', 'parent@test.io'):
        s = Session(email)
        assert s.post('/academic/assessment', {'offering_id': w.offering, 'category': 'prefinal', 'title': 'X', 'max_score': '5',
                                               'weight': '5'}).status_code == 403
        assert s.post('/academic/assessment/delete', {'assessment_id': aid, 'expected_grades': 0, 'confirm': 'delete'}).status_code == 403
        assert s.get('/academic/assessment/%d' % aid).status_code == 403
    # Admin does not create or edit assessments.
    assert w.admin.post('/academic/assessment/update', {'assessment_id': aid, 'title': 'A', 'max_score': '5', 'weight': '5'}).status_code == 403
    # CSRF is required.
    assert t1.post('/academic/assessment/delete', {'assessment_id': aid, 'expected_grades': 0, 'confirm': 'delete',
                                                   'csrf_token': 'forged'}).status_code == 403
    assert q1('SELECT title FROM assessments')['title'] == 'Quiz'


# ------------------------------------------------------------------ weighted structure
def test_prefinal_limit_and_single_final_exam():
    w = World()
    t = Session('john@test.io')
    assert not create(t, w.offering, 'Midterm 1', weight='20')[2]
    assert not create(t, w.offering, 'Midterm 2', weight='25')[2]
    page = t.get('/academic/offering/%d?tab=prefinal' % w.offering).text
    assert 'Pre-Final: <strong>45 / 60</strong> allocated. 15 remaining' in page and 'Incomplete' in page
    err = create(t, w.offering, 'Too much', weight='15.01')[2]
    assert 'cannot exceed 60%' in err and 'remaining: 15%' in err
    for bad in ('0', '-5', '61', '12.345'):
        assert 'Weight must be' in create(t, w.offering, 'Bad', weight=bad)[2]
    assert not create(t, w.offering, 'Activities', max_score='50', weight='15')[2]
    m2 = ids('assessments', "title='Midterm 2'")[0]
    assert 'cannot exceed 60%' in t.submit('/academic/assessment/update', {'assessment_id': m2, 'title': 'Midterm 2',
                                                                           'max_score': '100', 'weight': '26'})[2]
    # Final Exam: weight is always 40 %, whatever is posted; only one per course.
    assert not create(t, w.offering, 'Final Exam', weight='99', category='final')[2]
    fin = q1("SELECT * FROM assessments WHERE category='final'")
    assert fin['weight'] == 40 and fin['kind'] == 'exam'
    assert 'already has a Final Exam' in create(t, w.offering, 'Second final', category='final')[2]
    t.submit('/academic/assessment/update', {'assessment_id': fin['id'], 'title': 'Final', 'max_score': '80', 'weight': '10'})
    fin = q1("SELECT * FROM assessments WHERE category='final'")
    assert fin['weight'] == 40 and fin['max_score'] == 80 and fin['title'] == 'Final'
    assert len(ids('assessments', "category='final'")) == 1
    page = t.get('/academic/offering/%d?tab=final' % w.offering).text
    assert '40% (fixed)' in page and 'Create Final Exam' not in page
    assert 'Complete — 100%' in t.get('/academic/offering/%d?tab=prefinal' % w.offering).text


def test_weighted_results_everywhere_and_updates_after_changes():
    w = World()
    t = Session('john@test.io')
    create(t, w.offering, 'Midterm 1', '100', '20'); m1 = last_id()
    create(t, w.offering, 'Midterm 2', '100', '20'); m2 = last_id()
    create(t, w.offering, 'Class Activities', '50', '20'); ca = last_id()
    create(t, w.offering, 'Final Exam', '100', category='final'); fe = last_id()
    for aid, score in ((m1, '80'), (m2, '90'), (ca, '40')):
        t.submit('/academic/grades', {'assessment_id': aid, 'student_id': [w.s1], 'score': [score]})
    alice = Session('alice@test.io')
    # Final Exam not graded yet → provisional (16+18+16)/60 = 83.33 %, no Pass/Fail, no letter.
    page = alice.get('/academic/my-grade-history').text
    summary = page.split('id="subject-summary"')[1].split('</table>')[0]
    assert '83.33%' in summary and 'provisional' in summary and 'In progress' in summary and '>B<' not in summary
    t.submit('/academic/grades', {'assessment_id': fe, 'student_id': [w.s1], 'score': ['75']})
    # 16 + 18 + 16 + 30 = 80 / 100, B, Pass — the policy example.
    summary = alice.get('/academic/my-grade-history').text.split('id="subject-summary"')[1].split('</table>')[0]
    assert '>80</span> <span class="score-max">/ 100' in summary and '>B<' in summary and '>Pass<' in summary
    gb = t.get('/academic/offering/%d?tab=grades' % w.offering).text.split('id="gradebook"')[1].split('</table>')[0]
    alice_row = gb.split('Alice Brown')[1].split('</tr>')[0]
    assert '>80</span>' in alice_row and 'Pass' in alice_row
    bob_row = gb.split("Bob O&#39;Neil")[1].split('</tr>')[0]
    assert 'N/A' in bob_row and 'No grades' in bob_row                  # missing grades are not zero
    parent = Session('parent@test.io').get('/academic/parent/%d?tab=courses' % w.s1).text
    assert '>80</span>' in parent and 'Pass' in parent
    assert 'MATH101=80%' in alice.get('/dashboard').text
    # Changing a weight changes the result: Midterm 1 25 %, Activities 15 % → 20 + 18 + 12 + 30 = 80 still; then
    # a score edit: Final 75 → 50 → 70 / 100.
    t.submit('/academic/assessment/update', {'assessment_id': ca, 'title': 'Class Activities', 'max_score': '50', 'weight': '15'})
    t.submit('/academic/assessment/update', {'assessment_id': m1, 'title': 'Midterm 1', 'max_score': '100', 'weight': '25'})
    g = grade_of(fe, w.s1)
    t.submit('/academic/grade/edit', {'grade_id': g['id'], 'score': '50', 'version': 1})
    assert 'MATH101=70%' in alice.get('/dashboard').text
    # Changing a maximum score changes the percentage: Activities max 50 → 40 makes 40/40 = 100 % → +3 points.
    t.submit('/academic/assessment/update', {'assessment_id': ca, 'title': 'Class Activities', 'max_score': '40', 'weight': '15'})
    assert 'MATH101=73%' in alice.get('/dashboard').text


def test_pass_fail_boundaries_and_warning_through_the_app():
    w = World()
    t = Session('john@test.io')
    create(t, w.offering, 'Coursework', '100', '60'); pre = last_id()
    create(t, w.offering, 'Final Exam', '100', category='final'); fin = last_id()
    # Alice 49.99 → Fail + warning; Bob 55 → Pass + warning.
    t.submit('/academic/grades', {'assessment_id': pre, 'student_id': [w.s1, w.s2], 'score': ['49.99', '55']})
    t.submit('/academic/grades', {'assessment_id': fin, 'student_id': [w.s1, w.s2], 'score': ['49.99', '55']})
    alice = Session('alice@test.io').get('/academic/my-grade-history').text
    assert '>49.99</span>' in alice and '>Fail<' in alice and '>FX<' in alice and 'Low performance warning' in alice
    bob = Session('bob@test.io').get('/academic/my-grade-history').text
    assert '>55</span>' in bob and '>Pass<' in bob and '>D+<' in bob and 'Low performance warning' in bob
    g = grade_of(pre, w.s1); t.submit('/academic/grade/edit', {'grade_id': g['id'], 'score': '50', 'version': 1})
    g = grade_of(fin, w.s1); t.submit('/academic/grade/edit', {'grade_id': g['id'], 'score': '50', 'version': 1})
    alice = Session('alice@test.io').get('/academic/my-grade-history').text
    assert '>50</span>' in alice and '>Pass<' in alice and '>Fail<' not in alice
    g = grade_of(pre, w.s2); t.submit('/academic/grade/edit', {'grade_id': g['id'], 'score': '60', 'version': 1})
    g = grade_of(fin, w.s2); t.submit('/academic/grade/edit', {'grade_id': g['id'], 'score': '60', 'version': 1})
    assert 'Low performance warning' not in Session('bob@test.io').get('/dashboard').text


def test_legacy_assessment_is_configured_by_the_teacher():
    w = World()
    with app.db() as c:   # an assessment created before weighted grading (category / weight NULL)
        aid = c.execute("""INSERT INTO assessments(offering_id,kind,title,max_score,status,created_by,created_at)
            VALUES(%s,'exam','Old midterm',100,'pending',%s,1) RETURNING id""", (w.offering, w.t1)).fetchone()['id']
        c.execute('INSERT INTO grades(assessment_id,student_id,score,created_at,updated_at) VALUES(%s,%s,70,1,1)', (aid, w.s1))
    t = Session('john@test.io')
    page = t.get('/academic/offering/%d?tab=prefinal' % w.offering).text
    assert 'Needs setup' in page and 'Old midterm' in page and 'Configure' in page
    assert 'N/A' in Session('alice@test.io').get('/academic/my-grade-history').text   # not silently a final grade
    assert 'Choose Pre-Final or Final Exam' in t.submit('/academic/assessment/update', {
        'assessment_id': aid, 'title': 'Old midterm', 'max_score': '100'})[2]
    assert not t.submit('/academic/assessment/update', {'assessment_id': aid, 'category': 'prefinal', 'title': 'Old midterm',
                                                       'max_score': '100', 'weight': '30'})[2]
    a = q1('SELECT * FROM assessments')
    assert a['category'] == 'prefinal' and a['weight'] == 30 and grade_of(aid, w.s1)['score'] == 70
    assert 'Category: not configured → Pre-Final' in q1('SELECT changes FROM assessment_revisions')['changes']
    assert 'MATH101=70%' in Session('alice@test.io').get('/dashboard').text


# ------------------------------------------------------------------ assessment deletion
def test_teacher_deletes_assessment_with_grades_and_history():
    w = World()
    t = Session('john@test.io')
    create(t, w.offering, 'Midterm 1'); aid = last_id()
    create(t, w.offering, 'Midterm 2'); keep = last_id()
    t.submit('/academic/grades', {'assessment_id': aid, 'student_id': [w.s1, w.s2], 'score': ['50', '60']})
    t.submit('/academic/grades', {'assessment_id': keep, 'student_id': [w.s1], 'score': ['70']})
    g = grade_of(aid, w.s1)
    t.submit('/academic/grade/edit', {'grade_id': g['id'], 'score': '55', 'version': 1})
    t.submit('/academic/assessment/update', {'assessment_id': aid, 'title': 'Midterm 1', 'max_score': '100', 'weight': '25'})
    t.submit('/academic/attendance', {'offering_id': w.offering, 'lesson_date': '2026-09-02', 'lesson_no': 1,
                                      'student_id': [w.s1, w.s2], 'status': ['present', 'absent']})
    attendance_before = q('SELECT * FROM attendance_records ORDER BY id')
    # The confirmation dialog shows the current grade count.
    page = t.get('/academic/offering/%d?tab=prefinal' % w.offering).text
    assert 'data-set-del_title="Midterm 1" data-set-del_count="2"' in page and 'cannot be undone' in page
    assert 'Delete Permanently' in page
    # Not confirmed / stale count → nothing deleted.
    assert 'not confirmed' in t.submit('/academic/assessment/delete', {'assessment_id': aid, 'expected_grades': 2})[2]
    err = t.submit('/academic/assessment/delete', {'assessment_id': aid, 'expected_grades': 1, 'confirm': 'delete'})[2]
    assert 'now has 2 grade(s), not 1' in err and q1('SELECT 1 x FROM assessments WHERE id=%s', (aid,))
    st, loc, err, ok = t.submit('/academic/assessment/delete', {'assessment_id': aid, 'expected_grades': 2, 'confirm': 'delete'})
    assert not err and 'permanently deleted' in ok and '2 grade(s)' in ok
    assert q('SELECT * FROM assessments WHERE id=%s', (aid,)) == []
    assert q('SELECT * FROM grades WHERE assessment_id=%s', (aid,)) == []
    assert q('SELECT * FROM grade_revisions') == [] and q('SELECT * FROM assessment_revisions WHERE assessment_id=%s', (aid,)) == []
    assert grade_of(keep, w.s1)['score'] == 70                          # unrelated grades stay
    assert q('SELECT * FROM attendance_records ORDER BY id') == attendance_before
    assert len(q('SELECT * FROM course_offerings')) == 1 and len(q('SELECT * FROM users')) == 8
    assert 'assessment.deleted' in {r['action'] for r in q('SELECT action FROM audit')}
    assert 'MATH101=70%' in Session('alice@test.io').get('/dashboard').text   # statistics recalculated
    # Deleting the Final Exam leaves the course without one until a new one is created.
    create(t, w.offering, 'Final Exam', category='final'); fe = last_id()
    ok = t.submit('/academic/assessment/delete', {'assessment_id': fe, 'expected_grades': 0, 'confirm': 'delete'})[3]
    assert 'no Final Exam until a new one is created' in ok
    assert 'Create Final Exam' in t.get('/academic/offering/%d?tab=final' % w.offering).text
    assert not create(t, w.offering, 'Final Exam v2', category='final')[2]


def test_admin_lists_views_and_deletes_any_assessment():
    w = World()
    t = Session('john@test.io')
    create(t, w.offering, 'Quiz', '10', '10'); aid = last_id()
    t.submit('/academic/grades', {'assessment_id': aid, 'student_id': [w.s1, w.s2], 'score': ['7', '9']})
    page = w.admin.get('/academic/assessments').text
    for text in ('Quiz', 'Mathematics', 'John Smith', 'Pre-Final', '10%', 'View details', 'Delete'):
        assert text in page, text
    assert 'data-set-del_count="2"' in page
    for gone in ('Approve', 'Reject', 'Pending'):
        assert gone not in page.split('<main')[1]
    assert 'Quiz' not in w.admin.get('/academic/assessments?category=final').text.split('<main')[1]
    detail = w.admin.get('/academic/assessment/%d' % aid).text
    assert 'Alice Brown' in detail and '>7 / 10<' in detail and '2 (0 grade revisions)' in detail
    assert t.get('/academic/assessment/%d' % aid).status_code == 200      # assigned teacher can view details too
    st, loc, err, ok = w.admin.submit('/academic/assessment/delete', {'assessment_id': aid, 'expected_grades': 2,
                                                                      'confirm': 'delete', 'next': '/academic/assessments'})
    assert loc == '/academic/assessments' and 'permanently deleted' in ok
    assert q('SELECT * FROM assessments') == [] and q('SELECT * FROM grades') == []
    # Admin may delete in a closed semester; the teacher may not (read-only).
    create(t, w.offering, 'Quiz 2', '10', '10'); a2 = last_id()
    w.admin.submit('/academic/semester/status', {'semester_id': w.sem, 'status': 'closed'})
    assert 'closed' in t.submit('/academic/assessment/delete', {'assessment_id': a2, 'expected_grades': 0, 'confirm': 'delete'})[2]
    assert 'closed' in create(t, w.offering, 'Late')[2]
    assert w.admin.submit('/academic/assessment/delete', {'assessment_id': a2, 'expected_grades': 0, 'confirm': 'delete'})[3]


# ------------------------------------------------------------------ user deletion
def remaining_user_references(uid):
    import user_deletion
    with app.db() as c:
        refs = user_deletion.user_foreign_keys(c)
        return {(tbl, col): c.execute('SELECT COUNT(*) n FROM "%s" WHERE "%s"=%%s' % (tbl, col), (uid,)).fetchone()['n']
                for tbl, col, _ in refs}


def delete_user(admin, uid):
    page = admin.get('/admin/users/%d/delete' % uid).text
    fp = re.search(r'name="fingerprint" value="([^"]+)"', page)
    return page, (admin.submit('/admin/users/delete', {'target_id': uid, 'fingerprint': fp.group(1) if fp else '',
                                                       'confirm': 'delete'}, referer='/admin/users') if fp else None)


def test_admin_deletes_student_and_parent_permanently():
    w = World()
    t = Session('john@test.io')
    create(t, w.offering, 'Quiz'); aid = last_id()
    t.submit('/academic/grades', {'assessment_id': aid, 'student_id': [w.s1, w.s2], 'score': ['50', '60']})
    g = grade_of(aid, w.s1)
    t.submit('/academic/grade/edit', {'grade_id': g['id'], 'score': '55', 'version': 1})
    t.submit('/academic/attendance', {'offering_id': w.offering, 'lesson_date': '2026-09-02', 'lesson_no': 1,
                                      'student_id': [w.s1, w.s2], 'status': ['present', 'absent']})
    alice = Session('alice@test.io')
    alice.post('/invite', {})
    bob_grade = grade_of(aid, w.s2)
    page, result = delete_user(w.admin, w.s1)
    for text in ('Alice Brown', 'alice@test.io', 'Student', 'Own grades', 'Own attendance records', 'Parent–child links',
                 'cannot be undone', 'Delete Permanently', 'Cancel'):
        assert text in page, text
    st, loc, err, ok = result
    assert loc == '/admin/users' and 'permanently deleted' in ok and not err
    assert q('SELECT * FROM users WHERE id=%s', (w.s1,)) == []
    assert all(n == 0 for n in remaining_user_references(w.s1).values())
    assert grade_of(aid, w.s2) == bob_grade                              # other students untouched
    assert len(q('SELECT * FROM attendance_records')) == 1 and len(q('SELECT * FROM assessments')) == 1
    assert 'Alice Brown' not in w.admin.get('/admin/users').text
    # Her old session no longer works and she cannot log in again.
    assert alice.get('/dashboard').status_code == 403
    c = TestClient(app.app)
    r = c.post('/login', data={'email': 'alice@test.io', 'password': PASSWORD, 'csrf_token': csrf_of(c.get('/login').text)})
    assert 'Invalid email or password' in r.text
    assert 'user.deleted' in {a['action'] for a in q('SELECT action FROM audit')}
    # Parent of Carol
    st, loc, err, ok = delete_user(w.admin, w.p2)[1]
    assert ok and q('SELECT * FROM parent_links WHERE parent_id=%s', (w.p2,)) == []
    assert q1('SELECT id FROM users WHERE id=%s', (w.s3,))                 # the child stays


def test_teacher_deletion_rules_and_blockers():
    w = World()
    t = Session('john@test.io')
    create(t, w.offering, 'Quiz'); aid = last_id()
    t.submit('/academic/grades', {'assessment_id': aid, 'student_id': [w.s1], 'score': ['50']})
    # Assigned to an active course → blocked with the exact reason; nothing changes.
    page, result = delete_user(w.admin, w.t1)
    assert 'cannot be deleted' in page and 'active course(s): MATH101 SE-2401' in page and result is None
    r = w.admin.submit('/admin/users/delete', {'target_id': w.t1, 'fingerprint': 'x', 'confirm': 'delete'})
    assert 'Not deleted' in r[2] and q1('SELECT id FROM users WHERE id=%s', (w.t1,))
    # After closing the semester the course is history: the teacher can be deleted; course and grades stay.
    w.admin.submit('/academic/semester/status', {'semester_id': w.sem, 'status': 'closed'})
    page, (st, loc, err, ok) = delete_user(w.admin, w.t1)
    assert 'Past courses taught' in page and ok
    assert q1('SELECT teacher_id FROM course_offerings')['teacher_id'] is None
    assert grade_of(aid, w.s1)['score'] == 50 and grade_of(aid, w.s1)['created_by'] is None
    assert q1('SELECT created_by FROM assessments')['created_by'] is None
    assert all(n == 0 for n in remaining_user_references(w.t1).values())
    assert 'No teacher' in w.admin.get('/academic/offering/%d' % w.offering).text


def test_admin_cannot_delete_self_last_admin_or_be_deleted_by_others():
    w = World()
    page, result = delete_user(w.admin, w.admin_id)
    assert 'your own account' in page and 'last active administrator' in page and result is None
    assert 'Not deleted' in w.admin.submit('/admin/users/delete', {'target_id': w.admin_id, 'confirm': 'delete'})[2]
    assert q1('SELECT id FROM users WHERE id=%s', (w.admin_id,))
    # Non-admins cannot delete accounts or open the confirmation.
    for email in ('john@test.io', 'alice@test.io', 'parent@test.io'):
        s = Session(email)
        assert s.get('/admin/users/%d/delete' % w.s2).status_code == 403
        assert s.post('/admin/users/delete', {'target_id': w.s2, 'confirm': 'delete'}).status_code == 403
    # Forged CSRF token
    assert w.admin.post('/admin/users/delete', {'target_id': w.s2, 'confirm': 'delete', 'csrf_token': 'forged'}).status_code == 403
    assert len(q('SELECT * FROM users')) == 8
    # A second admin can be deleted by the first (not the last one).
    second = make_user('admin2@test.io', 'admin', 'Second Admin')
    assert delete_user(w.admin, second)[1][3]
    # A stale confirmation (records changed after it was shown) is refused.
    page = w.admin.get('/admin/users/%d/delete' % w.s2).text
    fp = re.search(r'name="fingerprint" value="([^"]+)"', page).group(1)
    tt = Session('john@test.io')
    create(tt, w.offering, 'Quiz'); tt.submit('/academic/grades', {'assessment_id': last_id(), 'student_id': [w.s2], 'score': ['5']})
    err = w.admin.submit('/admin/users/delete', {'target_id': w.s2, 'fingerprint': fp, 'confirm': 'delete'})[2]
    assert 'changed after the confirmation' in err and q1('SELECT id FROM users WHERE id=%s', (w.s2,))
    # Users page offers the action; block/unblock is unchanged.
    html = w.admin.get('/admin/users').text
    assert '/admin/users/%d/delete' % w.s2 in html and 'value="block"' in html


def test_unknown_foreign_key_blocks_user_deletion():
    w = World()
    with app.db() as c:
        c.execute('CREATE TABLE extra_notes (id BIGSERIAL PRIMARY KEY, author BIGINT NOT NULL REFERENCES users(id))')
        c.execute('INSERT INTO extra_notes(author) VALUES(%s)', (w.s2,))
    page, result = delete_user(w.admin, w.s2)
    assert 'extra_notes.author (1 row)' in page and result is None
    assert q1('SELECT id FROM users WHERE id=%s', (w.s2,))


# ------------------------------------------------------------------ navigation
def test_teacher_navigation_and_parent_attendance_tab():
    w = World()
    t = Session('john@test.io')
    nav = t.get('/academic').text.split('class="sb-nav"')[1].split('</nav>')[0]
    assert 'Gradebook' not in nav and '/academic/teacher/attendance' not in nav and '/academic/teacher/assessments' not in nav
    assert '/academic' in nav and 'Class Comparison' in nav and 'Reports' in nav
    for path in ('/academic/teacher/attendance', '/academic/teacher/assessments', '/academic/teacher/gradebook'):
        assert t.get(path).status_code == 200                            # routes still work
    t.submit('/academic/attendance', {'offering_id': w.offering, 'lesson_date': '2026-09-02', 'lesson_no': 1,
                                      'student_id': [w.s1, w.s2], 'status': ['absent', 'present']})
    p = Session('parent@test.io')
    nav = p.get('/dashboard').text.split('class="sb-nav"')[1].split('</nav>')[0]
    assert re.findall(r'<span>([^<]+)</span>', nav) == ['Overview', 'Child Performance', 'Schedule', 'AI Assistant', 'Profile']
    page = p.get('/academic/parent/%d?tab=attendance' % w.s1).text
    # The Attendance and Grades tabs still work and keep Child Performance highlighted in the sidebar.
    for tab_page in (page, p.get('/academic/parent/%d?tab=grades' % w.s1).text):
        tab_nav = tab_page.split('class="sb-nav"')[1].split('</nav>')[0]
        assert re.findall(r'class="sb-link active"[^>]*>.*?<span>([^<]+)</span>', tab_nav, re.S) == ['Child Performance']
    assert 'attendance-summary' in page and 'Schedule not set' in page and 'Retake required' not in page      # unscheduled legacy attendance: no absence figure, no alert
