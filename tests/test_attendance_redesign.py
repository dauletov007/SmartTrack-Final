"""Course → Attendance: session picker, read-only register by default, explicit "Edit attendance", individual marks,
confirmation summary, concurrency protection and the unchanged rules (future, cancelled, closed, other teachers).
PostgreSQL test database only; all data is fictional."""
from datetime import timedelta

import performance as perf
import app
from helpers import Session, q, q1, ids
from test_stage2_schedule import W, ok, err, TODAY, database, clean  # noqa: F401  (fixtures)


def tab(w, session=None, mode='', who='tom@test.io', extra=''):
    url = '/academic/offering/%d?tab=attendance' % w.math1 + ('&session=%d' % session if session else '') + \
          ('&mode=' + mode if mode else '') + extra
    return Session(who).get(url)


def register(page):
    return page.split('id="register"')[1].split('</section>')[0]


def test_register_is_read_only_until_edit_attendance(clean):
    w = W()
    ok(w.slot(w.math1, 0, '09:00', '10:30', 'A-101', 'lecture'))
    s = w.past_session(w.math1)
    ok(w.mark(s['id'], {w.ada: 'absent'}))
    page = tab(w, s['id']).text
    reg = register(page)
    assert 'type="radio"' not in reg and '<form' not in reg and 'Save attendance' not in reg
    assert 'href="/academic/offering/%d?tab=attendance&amp;session=%d&amp;mode=edit#register"' % (w.math1, s['id']) in reg
    assert 'Absent' in reg and 'Not marked' in reg and 'ben@test.io' in reg and 'Tom Teacher' in reg  # who changed it
    for label in ('Total students', 'Present', 'Excused'):
        assert label in reg
    # Picker: course, date, class time, room, class type and status of the chosen class.
    assert 'name="date"' in page and 'name="session"' in page and 'A-101' in page and 'Lecture' in page and 'Recorded' in page
    # Edit mode: one radio group per student, existing marks preselected, unmarked students left blank.
    reg = register(tab(w, s['id'], 'edit').text)
    assert reg.count('type="radio"') == 6 and reg.count('checked') == 1 and 'value="absent" checked' in reg
    assert 'Cancel' in reg and 'Save attendance' in reg and 'id="att-confirm"' in reg and 'Confirm attendance' in reg
    assert 'Mark all' not in reg and 'Reset' not in reg
    # Cancel returns to the read-only register without saving anything.
    assert 'href="/academic/offering/%d?tab=attendance&amp;session=%d#register" data-att-cancel' % (w.math1, s['id']) in reg
    assert q1('SELECT status FROM attendance_records')['status'] == 'absent'


def test_saving_returns_to_read_only_with_notice_and_log(clean):
    w = W()
    ok(w.slot(w.math1, 0, '09:00', '10:30'))
    s = w.past_session(w.math1)
    st, loc, error, notice = ok(w.mark(s['id'], {w.ada: 'present', w.ben: 'excused'}))
    assert loc == '/academic/offering/%d?tab=attendance&session=%d#register' % (w.math1, s['id'])
    assert '2 new marks' in notice
    reg = register(tab(w, s['id']).text)
    assert 'type="radio"' not in reg and 'Excused' in reg
    assert 'attendance.saved' in {r['action'] for r in q('SELECT action FROM audit')}
    # Editing an earlier class while the semester is open.
    ok(w.mark(s['id'], {w.ben: 'absent'}))
    assert q1('SELECT status FROM attendance_records WHERE student_id=%s', (w.ben,))['status'] == 'absent'
    assert 'attendance.edited' in {r['action'] for r in q('SELECT action FROM audit')}


def test_concurrent_change_is_not_overwritten(clean):
    w = W()
    ok(w.slot(w.math1, 0, '09:00', '10:30'))
    s = w.past_session(w.math1)
    tom = Session('tom@test.io')
    # Both forms were opened while Ada was unmarked (version 0); the first save wins, the second is refused.
    ok(tom.submit('/academic/session/%d/attendance' % s['id'], {'status-%d' % w.ada: 'present', 'ver-%d' % w.ada: '0'}))
    error = err(tom.submit('/academic/session/%d/attendance' % s['id'], {'status-%d' % w.ada: 'absent', 'ver-%d' % w.ada: '0'}))
    assert 'changed by someone else' in error
    assert q1('SELECT status, version FROM attendance_records') == {'status': 'present', 'version': 1}
    # With the current version the correction goes through.
    ok(tom.submit('/academic/session/%d/attendance' % s['id'], {'status-%d' % w.ada: 'absent', 'ver-%d' % w.ada: '1'}))
    assert q1('SELECT status FROM attendance_records')['status'] == 'absent'


def test_picker_selects_today_or_says_there_is_no_class(clean):
    w = W()
    ok(w.slot(w.math1, TODAY.weekday(), '08:00', '09:00', 'A-1'))
    ok(w.slot(w.math1, TODAY.weekday(), '15:00', '16:00', 'A-2'))
    page = tab(w).text                                                    # today's class chosen automatically
    today_ids = ids('class_sessions', 'session_date=%s', (TODAY,))
    assert len(today_ids) == 2 and 'id="register"' in page
    picker = page.split('name="session"')[1].split('</select>')[0]
    assert picker.count('<option') == 2 and '08:00' in picker and '15:00' in picker   # pick the exact class by time
    other = TODAY - timedelta(days=1)
    page = tab(w, extra='&date=%s' % other.isoformat()).text
    assert 'No class on' in page and 'id="register"' not in page
    assert len(q('SELECT * FROM attendance_sessions')) == 0                # nothing created for an arbitrary date
    # History (newest first) and upcoming classes are kept apart.
    page = tab(w).text
    hist = page.split('id="attendance-history"')[1].split('</section>')[0]
    up = page.split('id="upcoming-classes"')[1].split('</section>')[0]
    assert TODAY.strftime('%d %b %Y') in hist and TODAY.strftime('%d %b %Y') not in up
    dates = [r['session_date'] for r in q('SELECT session_date FROM class_sessions WHERE session_date<=%s ORDER BY session_date DESC', (TODAY,))]
    assert hist.index(dates[0].strftime('%d %b %Y')) < hist.index(dates[-1].strftime('%d %b %Y'))


def test_rules_future_cancelled_closed_and_access(clean):
    w = W()
    ok(w.slot(w.math1, 0, '09:00', '10:30'))
    fut = w.future_session(w.math1)
    page = tab(w, fut['id'], 'edit').text
    assert 'type="radio"' not in register(page) and 'Edit attendance' not in page
    assert 'day of the class' in err(w.mark(fut['id'], {w.ada: 'present'}))
    past = w.past_session(w.math1)
    ok(w.admin.submit('/academic/schedule/session/status', {'session_id': past['id'], 'action': 'cancel', 'reason': 'x'},
                      referer='/academic/schedule/%d' % w.math1))
    assert 'cancelled' in err(w.mark(past['id'], {w.ada: 'present'}))
    assert 'Edit attendance' not in tab(w, past['id']).text
    # Other teachers, students and parents cannot open or save the register.
    for who in ('nora@test.io', 'ada@test.io', 'pat@test.io'):
        assert Session(who).get('/academic/session/%d' % past['id']).status_code == 403
        assert Session(who).post('/academic/session/%d/attendance' % past['id'], {'status-%d' % w.ada: 'present'}).status_code == 403
    assert 'Edit attendance' not in tab(w, past['id'], 'edit', who='admin@test.io').text
    ok(w.admin.submit('/academic/semester/status', {'semester_id': w.sem, 'status': 'closed'}))
    older = q1('SELECT * FROM class_sessions WHERE offering_id=%s AND session_date<%s AND status=%s ORDER BY session_date DESC',
               (w.math1, TODAY, 'scheduled'))
    assert 'closed' in err(w.mark(older['id'], {w.ada: 'present'}))
    assert 'type="radio"' not in tab(w, older['id'], 'edit').text


def test_sheet_without_timetable_starts_unmarked_and_needs_every_student(clean):
    w = W()
    page = tab(w, mode='edit').text                                       # no timetable: date-based sheet
    reg = register(page)
    assert reg.count('type="radio"') == 6 and 'checked' not in reg      # nobody is preselected as Present
    assert 'data-require-all' in reg and 'Every student must be marked' in reg
    assert 'type="radio"' not in register(tab(w).text)                    # read-only by default here too
    day = (TODAY - timedelta(days=2)).isoformat()
    tom = Session('tom@test.io')
    assert 'every student' in err(tom.submit('/academic/attendance', {'offering_id': w.math1, 'lesson_date': day, 'lesson_no': 1,
                                                                    'student_id': [w.ada, w.ben], 'status-%d' % w.ada: 'present'}))
    assert q('SELECT * FROM attendance_records') == []


def test_academic_calculations_are_unchanged(clean):
    w = W()
    ok(w.slot(w.math1, 0, '09:00', '10:30'))
    s = w.past_session(w.math1)
    ok(w.mark(s['id'], {w.ada: 'absent', w.ben: 'excused'}))
    with app.db() as c:
        rec = perf.student_record(c, w.ada, w.sem)
    assert rec['att'] == {'present': 0, 'absent': 1, 'excused': 0}
    page = Session('ada@test.io').get('/academic/my-attendance').text
    assert 'Classes recorded' in page and 'attendance-summary' in page
    assert Session('pat@test.io').get('/academic/parent/%d?tab=attendance' % w.ada).status_code == 200


def test_russian_attendance_interface(clean):
    w = W()
    ok(w.slot(w.math1, 0, '09:00', '10:30'))
    s = w.past_session(w.math1)
    tom = Session('tom@test.io')
    tom.client.get('/lang/ru?next=/dashboard')
    page = tom.get('/academic/offering/%d?tab=attendance&session=%d' % (w.math1, s['id'])).text
    for text in ('Журнал посещаемости', 'Редактировать посещаемость', 'Всего студентов', 'Не отмечен', 'История посещаемости'):
        assert text in page, text
    edit = tom.get('/academic/offering/%d?tab=attendance&session=%d&mode=edit' % (w.math1, s['id'])).text
    for text in ('Подтвердите посещаемость', 'Сохранить посещаемость', 'Присутствовал', 'Отсутствовал', 'Уважительная причина'):
        assert text in edit, text
    r = tom.client.get('/lang/en?next=' + '/academic/offering/%d%%3Ftab%%3Dattendance%%26session%%3D%d' % (w.math1, s['id']),
                       follow_redirects=False)
    assert r.headers['location'] == '/academic/offering/%d?tab=attendance&session=%d' % (w.math1, s['id'])   # session kept
