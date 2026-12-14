"""Assessment Comparison by Subject (student and parent Overview) and the five-item parent sidebar."""
import re
from datetime import timedelta
from decimal import Decimal as D

import app
import insights
from charts import grouped_bar_chart
from helpers import Session, link_parent, ids
from test_us13_21 import W, ok, database, clean  # noqa: F401  (fixtures: test database, clean tables)


def course(code, name, assessments):
    return {'offering': {'code': code, 'name': name},
            'assessments': [dict({'counted': True, 'category': 'prefinal', 'score': None, 'max_score': D(100), 'pct': None}, **a)
                            for a in assessments]}


def chart_values(html):
    return dict(v.split('=') for v in re.search(r'data-values="([^"]*)"', html).group(1).split(';') if v)


# ----------------------------------------------------------------------------------------- pure data and rendering
def test_series_use_real_titles_final_exam_last_and_skip_empty_series_and_subjects():
    rec = {'courses': [
        course('MATH101', 'Mathematics', [
            {'title': 'Final exam', 'category': 'final', 'score': D(36), 'max_score': D(40), 'pct': D(90)},
            {'title': 'Midterm 1', 'score': D(15), 'max_score': D(20), 'pct': D(75)},
            {'title': 'Midterm 2', 'score': None, 'pct': None}]),                     # exists, not graded yet
        course('PHYS101', 'Physics', [
            {'title': 'Lab report', 'score': D(0), 'max_score': D(10), 'pct': D(0)},  # a real zero
            {'title': 'midterm  1', 'score': D(13), 'max_score': D(20), 'pct': D(65)}]),
        course('HIST101', 'History', [{'title': 'Essay', 'score': None, 'pct': None}]),  # nothing graded: left out
        course('ART101', 'Art', [{'title': 'Legacy', 'counted': False, 'score': D(9), 'pct': D(90)}]),  # not counted
    ]}
    groups, series = insights.assessment_comparison(rec)
    assert [g[0] for g in groups] == ['MATH101', 'PHYS101'] and groups[0][1] == 'Mathematics (MATH101)'
    # Pre-Final titles in order (same title, different spacing/case = one series), Final Exam last; "Essay" and
    # "Midterm 2" have no graded result anywhere, so they are not series.
    assert [s[0] for s in series] == ['Midterm 1', 'Lab report', 'Final Exam']
    assert series[-1][1] == insights.FINAL_COLOUR and series[0][1] == insights.PREFINAL_COLOURS[0]
    cells = {name: c for name, _colour, c in series}
    assert [c and c['pct'] for c in cells['Midterm 1']] == [D(75), D(65)]
    assert cells['Lab report'][0] is None and cells['Lab report'][1]['pct'] == D(0)
    assert cells['Final Exam'][1] is None                                          # Physics has no final yet


def test_zero_is_a_bar_and_missing_is_a_dash():
    groups = [('MATH101', 'Mathematics (MATH101)')]
    series = [('Midterm 1', '#A9C95A', [{'pct': D(0), 'score': D(0), 'max': D(20)}]),
              ('Midterm 2', '#8DB4E2', [{'pct': None, 'score': None, 'max': D(20)}]),
              ('Quiz', '#7CC4B8', [None])]
    svg = str(grouped_bar_chart(groups, series, 'x'))
    assert chart_values(svg) == {'MATH101|Midterm 1': '0%', 'MATH101|Midterm 2': '—'}
    assert 'Mathematics (MATH101) · Midterm 1: 0% (0 / 20)' in svg and '>0%<' in svg
    assert 'Mathematics (MATH101) · Midterm 2: Not graded' in svg and '>—<' in svg
    assert svg.count('<rect') == 2                     # zero bar + invisible hit area for the missing one; none for Quiz
    assert str(grouped_bar_chart([], series)) == '' and str(grouped_bar_chart(groups, [])) == ''


# ----------------------------------------------------------------------------------------- pages
def overview_chart(page):
    section = page.split('id="assessment-comparison"')[1].split('</section>')[0]
    return section


def test_student_chart_custom_titles_final_exam_zero_missing_and_privacy():
    w = W()
    m1, m2 = w.assessment('Midterm 1', '20'), w.assessment('Project', '50')
    fin = w.assessment('Final exam', '40', category='final', weight='40')
    ok(w.grade(m1, {w.s1: '15', w.s2: '20'}))
    ok(w.grade(m2, {w.s1: '0'}))                        # a real zero for Alice; Bob's Project is not graded
    ok(w.grade(fin, {w.s1: '36'}))
    alice = overview_chart(Session('alice@test.io').get('/dashboard').text)
    assert 'Assessment Comparison by Subject' in Session('alice@test.io').get('/dashboard').text
    assert chart_values(alice) == {'MATH101|Midterm 1': '75%', 'MATH101|Project': '0%', 'MATH101|Final Exam': '90%'}
    assert 'chart-legend' in alice and 'Midterm 1' in alice and 'Final Exam' in alice and '(36 / 40)' in alice
    assert 'chart-wide' in alice and 'chart-narrow' in alice
    bob = overview_chart(Session('bob@test.io').get('/dashboard').text)
    # Bob has no graded Project and no Final Exam yet: only his available result is shown.
    assert chart_values(bob) == {'MATH101|Midterm 1': '100%'}
    assert 'Midterm 1: 75%' not in bob and '(15 / 20)' not in bob and '(36 / 40)' not in bob   # only his own results
    carol = Session('carol@test.io').get('/dashboard').text                                # not in MATH101
    assert 'No assessment results in this semester yet' in carol or 'No courses in this semester' in carol
    assert '(15 / 20)' not in carol and 'MATH101|' not in carol


def test_semester_switching_and_parent_child_switching():
    w = W()
    m1 = w.assessment('Midterm 1', '100')
    ok(w.grade(m1, {w.s1: '80'}))
    # An earlier semester with a different course for Alice.
    ok(w.admin.submit('/academic/semester', {'label': 'Old term', 'start_date': (w.start - timedelta(days=200)).isoformat(),
                                             'end_date': (w.start - timedelta(days=100)).isoformat()}))
    old = ids('semesters', "label='Old term'")[0]
    with app.db() as c:
        o = c.execute('''INSERT INTO course_offerings(subject_id,semester_id,group_id,group_code_snapshot,teacher_id,created_at)
            VALUES(%s,%s,%s,'SE-2401',%s,1) RETURNING id''', (w.cs, old, w.g1, w.t2)).fetchone()['id']
        a = c.execute("""INSERT INTO assessments(offering_id,kind,title,max_score,status,created_at,category,weight)
            VALUES(%s,'exam','Old quiz',10,'approved',1,'prefinal',60) RETURNING id""", (o,)).fetchone()['id']
        c.execute('INSERT INTO grades(assessment_id,student_id,score,created_at,updated_at) VALUES(%s,%s,7,1,1)', (a, w.s1))
    alice = Session('alice@test.io')
    assert chart_values(overview_chart(alice.get('/dashboard').text)) == {'MATH101|Midterm 1': '80%'}
    assert chart_values(overview_chart(alice.get('/dashboard?semester=%d' % old).text)) == {'CS201|Old quiz': '70%'}
    # Parent with two linked children: the chart follows the selected child; an unrelated parent sees neither.
    link_parent(w.p1, w.s3)
    ok(w.grade(w.assessment('Essay', '10', offering=w.assign(w.cs, w.g2, w.t2), teacher=Session('mary@test.io')),
               {w.s3: '5'}, teacher=Session('mary@test.io')))
    paula = Session('parent@test.io')
    assert chart_values(overview_chart(paula.get('/dashboard?child=%d' % w.s1).text)) == {'MATH101|Midterm 1': '80%'}
    assert chart_values(overview_chart(paula.get('/dashboard?child=%d' % w.s3).text)) == {'CS201|Essay': '50%'}
    other = Session('other.parent@test.io').get('/dashboard?child=%d' % w.s1).text
    assert 'MATH101|Midterm 1' not in other


def test_russian_chart_title_and_legend():
    w = W()
    ok(w.grade(w.assessment('Midterm 1', '100'), {w.s1: '80'}))
    ok(w.grade(w.assessment('Final exam', '100', category='final', weight='40'), {w.s1: '90'}))
    alice = Session('alice@test.io')
    page = alice.get('/lang/ru?next=/dashboard').text
    assert 'Сравнение оценочных заданий по предметам' in page and 'Итоговый экзамен' in page and 'Midterm 1' in page
    assert 'Динамика оценок' not in page
    bob = Session('bob@test.io').get('/lang/ru?next=/dashboard').text       # enrolled in MATH101, nothing graded
    assert 'В этом семестре пока нет результатов оценочных заданий' in overview_chart(bob)


def test_parent_sidebar_has_five_items_and_tabs_still_work():
    w = W()
    p = Session('parent@test.io')
    for path in ('/dashboard', '/academic/parent/%d?tab=grades' % w.s1, '/academic/parent/%d?tab=attendance' % w.s1):
        page = p.get(path)
        assert page.status_code == 200
        nav = page.text.split('class="sb-nav"')[1].split('</nav>')[0]
        assert re.findall(r'<span>([^<]+)</span>', nav) == ['Overview', 'Child Performance', 'Schedule', 'AI Assistant', 'Profile']
    ru = p.get('/lang/ru?next=/dashboard').text.split('class="sb-nav"')[1].split('</nav>')[0]
    assert re.findall(r'<span>([^<]+)</span>', ru) == ['Обзор', 'Успеваемость ребёнка', 'Расписание', 'AI-ассистент', 'Профиль']
    # Student navigation is unchanged.
    nav = Session('alice@test.io').get('/dashboard').text.split('class="sb-nav"')[1].split('</nav>')[0]
    assert re.findall(r'<span>([^<]+)</span>', nav) == ['Overview', 'My Courses', 'Schedule', 'Grades', 'Attendance', 'AI Assistant', 'Profile']
