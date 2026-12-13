"""QA audit: the admin Overview built one academic record per student *and course* (about 1,300 records and
2.7 s with ~200 users). It now builds one record per student over all their listed courses."""
import pytest

import academic
import performance as perf


@pytest.mark.nodb
def test_offering_stats_builds_one_record_per_student(monkeypatch):
    offerings = [{'id': 1, 'group_code_snapshot': 'G1'}, {'id': 2, 'group_code_snapshot': 'G1'}, {'id': 3, 'group_code_snapshot': 'G2'}]
    rosters = {1: [{'id': 10}, {'id': 11}], 2: [{'id': 10}, {'id': 11}], 3: [{'id': 12}]}
    calls = []

    def record(c, sid, offs):
        calls.append((sid, [o['id'] for o in offs]))
        return {'courses': [{'offering': o, 'average': perf.dec(50 + sid + o['id']), 'low_grade': sid == 11 and o['id'] == 2,
                             'low_attendance': sid == 12, 'att': {'present': 1, 'absent': 0, 'excused': 0}} for o in offs]}
    monkeypatch.setattr(perf, 'offering_roster', lambda c, oid: rosters[oid])
    monkeypatch.setattr(perf, 'build_record', record)
    out = academic.offering_stats(None, offerings)
    assert sorted(calls) == [(10, [1, 2]), (11, [1, 2]), (12, [3])]
    assert [(b['offering']['id'], b['students'], b['average']) for b in out['by_course']] == [
        (1, 2, perf.mean([perf.dec(61), perf.dec(62)])), (2, 2, perf.mean([perf.dec(62), perf.dec(63)])), (3, 1, perf.dec(65))]
    assert [(x['student']['id'], x['offering']['id']) for x in out['low_students']] == [(11, 2)]
    assert [(x['student']['id'], x['offering']['id']) for x in out['absent_students']] == [(12, 3)]
    assert out['risk'] == {'ok': 1, 'grade': 1, 'attendance': 1, 'both': 0} and out['att']['present'] == 5


@pytest.mark.nodb
def test_low_grade_warning_speaks_to_the_parent_about_the_child():
    """QA audit: the parent Overview showed the child's warning as 'Your current result…', as if the parent were the student."""
    import app
    import i18n
    macro = app.tpl.env.get_template('_perf.html').module.grade_warnings
    rec = {'grade_alerts': [{'offering': {'name': 'Programming Basics', 'code': 'CS101', 'teacher_name': 'Teacher Erlan'},
                             'state': 'provisional', 'average': perf.dec(57)}]}
    student = str(macro(rec))
    parent = str(macro(rec, 'Aru Demo 000'))
    assert 'Your current (provisional) result' in student and 'Aru Demo 000' not in student
    assert 'Aru Demo 000' in parent and 'Your ' not in parent and 'The current (provisional) result' in parent
    with i18n.use_language('ru'):
        assert 'Текущий (предварительный) результат' in str(macro(rec, 'Aru Demo 000'))
