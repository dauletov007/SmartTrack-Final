"""US13–US21 calculation unit tests (no database needed): grading policy, attendance formula, alerts, charts, report files."""
import io
import zipfile
from datetime import date
from decimal import Decimal

import pytest

import performance as perf
from charts import bar_chart, line_chart

D = Decimal


# ======================================================================= unit tests (pure calculations)
@pytest.mark.parametrize('present,absent,expected', [(8, 2, D(80)), (10, 0, D(100)), (0, 5, D(0)), (3, 1, D(75)), (0, 0, None)])
def test_attendance_formula(present, absent, expected):
    assert perf.attendance_pct(present, absent) == expected


def test_excused_never_counts_and_only_excused_is_na():
    c = perf.count_statuses(['present'] * 8 + ['absent'] * 2 + ['excused'] * 3)
    assert perf.attendance_pct(c['present'], c['absent']) == 80
    c = perf.count_statuses(['excused', 'excused'])
    assert perf.attendance_pct(c['present'], c['absent']) is None
    assert perf.fmt_pct(None) == 'N/A'


def A(cat, weight, max_score, score, id=1):
    return {'id': id, 'category': cat, 'weight': None if weight is None else D(str(weight)), 'max_score': D(str(max_score)),
            'score': None if score is None else D(str(score))}


def test_weighted_final_grade_matches_the_policy_example():
    items = [A('prefinal', 20, 100, 80), A('prefinal', 20, 100, 90), A('prefinal', 20, 50, 40), A('final', 40, 100, 75)]
    r = perf.course_result(items)
    assert r['state'] == 'final' and r['final_grade'] == D(80) and r['provisional'] is None
    assert [perf.contribution(a['score'], a['max_score'], a['weight']) for a in items] == [D(16), D(18), D(16), D(30)]
    assert r['passed'] is True and r['letter'] == 'B' and not r['low_grade']
    assert perf.assessment_pct(5, 0) is None and perf.mean([D(80), None, D(60)]) == D(70)


def test_missing_grade_is_not_zero_and_result_stays_provisional():
    items = [A('prefinal', 20, 100, 80), A('prefinal', 40, 100, None), A('final', 40, 100, 50)]
    r = perf.course_result(items)
    assert r['state'] == 'provisional' and r['final_grade'] is None and r['passed'] is None and r['letter'] is None
    assert r['earned'] == D(36) and r['graded_weight'] == D(60) and r['provisional'] == D(60)   # (16 + 20) / 60
    zero = perf.course_result([A('prefinal', 20, 100, 80), A('prefinal', 40, 100, 0), A('final', 40, 100, 50)])
    assert zero['state'] == 'final' and zero['final_grade'] == D(36) and zero['passed'] is False   # explicit zero counts


def test_incomplete_structure_never_gives_a_final_grade():
    # Every assessment graded, but Pre-Final has only 45 of 60 % → provisional, not a misleading final grade.
    r = perf.course_result([A('prefinal', 45, 100, 100), A('final', 40, 100, 100)])
    assert r['state'] == 'provisional' and r['final_grade'] is None and r['provisional'] == D(100)
    assert r['structure']['prefinal_allocated'] == D(45) and r['structure']['prefinal_remaining'] == D(15)
    assert not r['structure']['complete']
    no_final = perf.grading_structure([A('prefinal', 60, 10, 5)])
    assert no_final['prefinal_complete'] and not no_final['has_final'] and not no_final['complete']


def test_unconfigured_legacy_assessments_do_not_count():
    r = perf.course_result([A(None, None, 100, 90)])
    assert r['state'] == 'not_configured' and r['percent'] is None and r['structure']['unconfigured'] == 1
    r = perf.course_result([A(None, None, 100, 10), A('prefinal', 30, 20, 15)])
    assert r['provisional'] == D(75)                                       # only the configured item counts
    assert perf.course_result([])['state'] == 'no_assessments'


def test_different_maximum_scores_and_weight_changes():
    base = [A('prefinal', 30, 20, 10), A('prefinal', 30, 50, 50), A('final', 40, 80, 60)]
    assert perf.course_result(base)['final_grade'] == D(15) + D(30) + D(30)
    changed = [A('prefinal', 10, 20, 10), A('prefinal', 50, 50, 50), A('final', 40, 80, 60)]
    assert perf.course_result(changed)['final_grade'] == D(5) + D(50) + D(30)


@pytest.mark.parametrize('pct,letter,passed', [
    (D(100), 'A', True), (D(95), 'A', True), (D('94.99'), 'A-', True), (D(90), 'A-', True), (D('89.99'), 'B+', True),
    (D(85), 'B+', True), (D(84), 'B', True), (D(80), 'B', True), (D(79), 'B-', True), (D(75), 'B-', True),
    (D(74), 'C+', True), (D(70), 'C+', True), (D(69), 'C', True), (D(65), 'C', True), (D(64), 'C-', True),
    (D(60), 'C-', True), (D('59.99'), 'D+', True), (D(55), 'D+', True), (D(54), 'D', True), (D('50.00'), 'D', True),
    (D('49.99'), 'FX', False), (D(25), 'FX', False), (D('24.99'), 'F', False), (D(0), 'F', False)])
def test_letter_scale_and_pass(pct, letter, passed):
    assert perf.letter_grade(pct) == letter and perf.passed(pct) is passed
    assert (letter in ('F', 'FX')) == (passed is False)    # never Pass and a failing letter at the same time
    assert perf.letter_grade(None) is None and perf.passed(None) is None


def test_fx_becomes_f_when_prefinal_is_below_16():
    assert perf.letter_grade(30, D(15)) == 'F' and perf.letter_grade(30, D(16)) == 'FX'
    assert perf.letter_grade(55, D(15)) == 'D+'            # only the FX band is affected
    low = perf.course_result([A('prefinal', 60, 100, 15), A('final', 40, 100, 30)])
    assert low['final_grade'] == D('21') and low['letter'] == 'F'
    fx = perf.course_result([A('prefinal', 60, 100, 40), A('final', 40, 100, 20)])
    assert fx['final_grade'] == D('32') and fx['letter'] == 'FX'


def test_pass_fail_and_low_performance_warning_are_independent():
    fail = perf.course_result([A('prefinal', 60, 100, 49), A('final', 40, 100, 49)])
    assert fail['final_grade'] == D(49) and fail['passed'] is False and fail['low_grade']
    warn = perf.course_result([A('prefinal', 60, 100, 55), A('final', 40, 100, 55)])
    assert warn['passed'] is True and warn['low_grade'] and warn['letter'] == 'D+'
    ok = perf.course_result([A('prefinal', 60, 100, 60), A('final', 40, 100, 60)])
    assert ok['passed'] is True and not ok['low_grade']
    edge = perf.course_result([A('prefinal', 60, 10000, '4999.9'), A('final', 40, 10000, '4999.9')])
    assert edge['final_grade'] == D('49.999') and edge['passed'] is False


def test_alert_thresholds_are_strict():
    assert perf.is_low_grade(D('59.99')) and not perf.is_low_grade(D('60.00')) and not perf.is_low_grade(D(75))
    assert not perf.is_low_grade(None)
    assert perf.is_low_attendance(D('79.99')) and not perf.is_low_attendance(D('80.00')) and not perf.is_low_attendance(D(90))
    assert not perf.is_low_attendance(None)


def test_fmt_pct():
    assert perf.fmt_pct(D('59.987')) == '59.99%' and perf.fmt_pct(D(80)) == '80%' and perf.fmt_pct(D('66.6666')) == '66.67%'


def test_charts_render_real_values_and_na():
    svg = str(bar_chart([('MATH', D('72.5')), ('CS', None)], 'x', threshold=60))
    assert svg.startswith('<svg') and 'MATH=72.5%' in svg and 'CS=N/A' in svg and 'N/A' in svg
    line = str(line_chart(['a', 'b'], [('r', [D(50), D(90)])], 'y'))
    assert '<polyline' in line and '50%;90%' in line


def test_reports_build_valid_files_without_database():
    import reports
    from datetime import datetime
    off = {'id': 1, 'code': 'MATH101', 'name': 'Математика', 'group_code_snapshot': 'SE-1', 'label': 'Fall',
           'teacher_name': 'Иван'}
    rec = perf.summarize([perf.course_record(off, [{'id': 1, 'title': 'Exam', 'kind': 'exam', 'category': 'final', 'weight': D(40),
                                                    'max_score': D(100), 'score': D(80),
                                                    'grade_id': 1, 'graded_at': 1790000000, 'revisions': 0}],
                                             [{'lesson_date': date(2026, 9, 2), 'lesson_no': 1, 'status': 'present'}])])
    report = {'title': 'T', 'kind': 'student', 'subject': 'Алия', 'semester': 'Fall', 'generated': datetime(2026, 9, 3),
              'scope': 's', 'entries': [({'full_name': 'Алия', 'email': 'a@x'}, rec)], 'group_summary': None}
    pdf = reports.build_pdf(report)
    assert pdf.startswith(b'%PDF-') and pdf.rstrip().endswith(b'%%EOF')
    xlsx = reports.build_xlsx(report)
    assert zipfile.is_zipfile(io.BytesIO(xlsx))


def _group_report(rec):
    from datetime import datetime
    return {'title': 'T', 'kind': 'group', 'subject': 'IS-2401', 'semester': 'Autumn', 'generated': datetime(2026, 9, 3), 'scope': 's',
            'entries': [({'full_name': 'Алия Очень-Длинная-Фамилия', 'email': 'a@x'}, rec)],
            'group_summary': {'average': D(80), 'absence': rec['absence'], 'retakes': 0, 'students': [1]}}


@pytest.mark.parametrize('lang', ['en', 'ru'])
def test_report_tables_fit_inside_the_page(monkeypatch, lang):
    """QA audit: the Russian group PDF's summary table ran past the right page edge."""
    import i18n
    import reports
    from reportlab.lib.units import mm
    built = []

    class Recording(reports.Table):
        def __init__(self, *a, **k):
            super().__init__(*a, **k)
            built.append(self)
    monkeypatch.setattr(reports, 'Table', Recording)
    off = {'id': 1, 'code': 'MATH101', 'name': 'Математика и очень длинное название предмета', 'group_code_snapshot': 'IS-2401',
           'label': 'Autumn', 'teacher_name': 'Иван'}
    rec = perf.summarize([perf.course_record(off, [{'id': 1, 'title': 'Midterm', 'kind': 'quiz', 'category': 'prefinal', 'weight': D(30),
                                                    'max_score': D(100), 'score': D(64), 'grade_id': 1, 'graded_at': 1790000000,
                                                    'revisions': 0}],
                                             [{'lesson_date': date(2026, 9, 2), 'lesson_no': 1, 'status': 'excused'}])])
    token = i18n.set_language(lang)
    try:
        for report, page_width in ((_group_report(rec), 297), (dict(_group_report(rec), kind='student', group_summary=None), 210)):
            built.clear()
            assert reports.build_pdf(report).startswith(b'%PDF-')
            assert built
            for t in built:
                assert sum(t._colWidths) <= (page_width - 32) * mm + 0.01, (report['kind'], t._colWidths)
    finally:
        i18n.reset_language(token)


def test_report_grading_policy_matches_the_gpa_table():
    """QA audit: the PDF/Excel policy line said A≥90 … E≥50 F<50, which is not the scale grades are given on."""
    import gpa
    import reports
    scale = reports.grade_scale_text()
    assert scale == 'A≥95 A-≥90 B+≥85 B≥80 B-≥75 C+≥70 C≥65 C-≥60 D+≥55 D≥50 FX≥25 F<25'
    for floor, letter, _p in gpa.GRADE_TABLE[:-1]:
        assert gpa.letter_for(floor) == letter and '%s≥%s' % (letter, reports.num(floor)) in scale
    policy = dict(reports.report_info({'kind': 'group', 'subject': 'x', 'semester': 'x', 'scope': 'x', 'generated': __import__('datetime').datetime(2026, 1, 1)}))['Grading policy']
    assert scale in policy and 'E≥50' not in policy
