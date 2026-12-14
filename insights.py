"""SmartTrack US13–US21 routes: attendance, student attendance, reports, class comparison, parent child selector.

All checks are server-side and reuse the existing session, CSRF and role helpers passed in by app.py.
Every number is computed by performance.py so student, parent, teacher and admin views always agree.
"""
import i18n
from i18n import gettext as _, ngettext as _n, pgettext as _c
import re
from datetime import date, datetime
from typing import List

from fastapi import Form, HTTPException, Query, Request
from fastapi.responses import Response

import performance as perf
from academic import OFFERING_SQL, FormError, writable_reason
from charts import bar_chart, grouped_bar_chart
from html import escape as _esc
from markupsafe import Markup

STATUS_LABELS = {'present': 'Present', 'absent': 'Absent', 'excused': 'Excused'}


def install_insights(app, db, view, require, guard, now, audit, go):
    def notice(req, text):
        req.session['academic_notice'] = text

    def parse_date(text):
        try:
            return date.fromisoformat((text or '').strip())
        except ValueError:
            return None

    def roster(c, offering_id):
        return perf.offering_roster(c, offering_id)

    # ------------------------------------------------------------------ US13: record / edit attendance
    @app.post('/academic/attendance')
    async def save_attendance(req: Request, offering_id: int = Form(...), lesson_date: str = Form(''), lesson_no: int = Form(1),
                              topic: str = Form(''), student_id: List[int] = Form([]), status: List[str] = Form([]),
                              csrf_token: str = Form(...)):
        guard(req, csrf_token)
        u = require(req, 'teacher')
        if not status:
            # The browser form sends one radio group per student: status-<student id>.
            form = await req.form()
            status = [str(form.get('status-%d' % sid, '')) for sid in student_id]
        back = '/academic/offering/%d?tab=attendance' % offering_id
        d = parse_date(lesson_date)
        if d:
            back += '&date=%s&lesson=%d' % (d.isoformat(), lesson_no)
        with db() as c:
            o = c.execute(OFFERING_SQL + ' FOR UPDATE OF o', (offering_id,)).fetchone()
            if not o:
                raise HTTPException(404, _('Course not found'))
            if o['teacher_id'] != u['id']:
                raise HTTPException(403, _('Only the teacher currently assigned to this course can record attendance.'))
            reason = writable_reason(o)
            if reason:
                raise FormError(409, _(reason.replace('Grades are', 'Attendance is')), back)
            if not d:
                raise FormError(400, _('Choose a valid lesson date.'), back)
            if not o['start_date'] <= d <= o['end_date']:
                raise FormError(400, _('The lesson date must be within the semester ({start_date} – {end_date}).', start_date=o['start_date'], end_date=o['end_date']), back)
            if d > date.today():
                raise FormError(400, _('Attendance cannot be recorded for a future date.'), back)
            if not 1 <= lesson_no <= 8:
                raise FormError(400, _('Lesson number must be between 1 and 8.'), back)
            if c.execute("SELECT 1 FROM class_slots WHERE offering_id=%s AND status='active' LIMIT 1", (offering_id,)).fetchone():
                # A timetable exists: attendance belongs to scheduled classes. Only earlier, unlinked lessons stay correctable.
                old = c.execute('SELECT class_session_id FROM attendance_sessions WHERE offering_id=%s AND lesson_date=%s AND lesson_no=%s',
                                (offering_id, d, lesson_no)).fetchone()
                if not old or old['class_session_id'] is not None:
                    raise FormError(409, _('This course has a timetable. Record or correct attendance from the scheduled class (Schedule → the class).'), back)
            if len(topic) > 200:
                raise FormError(400, _('Topic must be at most 200 characters.'), back)
            if not student_id or len(student_id) != len(status):
                raise FormError(400, _('Choose Present, Absent or Excused for every student.'), back)
            if len(set(student_id)) != len(student_id):
                raise FormError(400, _('Each student can appear only once.'), back)
            if any(s not in perf.ATTENDANCE_STATUSES for s in status):
                raise FormError(400, _('Only Present, Absent or Excused are allowed — choose one for every student.'), back)
            on_roster = {s['id'] for s in roster(c, offering_id)}
            if any(sid not in on_roster for sid in student_id):
                raise HTTPException(403, _('Student is not on this course roster.'))
            t = now()
            # One lesson = (course offering, date, lesson number); saving again updates it instead of duplicating it.
            ss = c.execute('''INSERT INTO attendance_sessions(offering_id, lesson_date, lesson_no, topic, created_by, created_at, updated_by, updated_at)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s)
                ON CONFLICT (offering_id, lesson_date, lesson_no) DO UPDATE SET topic=EXCLUDED.topic,
                    updated_by=EXCLUDED.updated_by, updated_at=EXCLUDED.updated_at
                RETURNING id, (xmax = 0) inserted''', (offering_id, d, lesson_no, topic.strip(), u['id'], t, u['id'], t)).fetchone()
            form = await req.form()
            versions = {sid: str(form.get('ver-%d' % sid)) for sid in student_id if form.get('ver-%d' % sid) is not None}
            if versions:   # the register was saved by someone else after this form was opened: keep their marks
                current = {r['student_id']: str(r['version']) for r in c.execute(
                    'SELECT student_id, version FROM attendance_records WHERE session_id=%s', (ss['id'],)).fetchall()}
                if any(current.get(sid, '0') != v for sid, v in versions.items()):
                    raise FormError(409, _('This attendance was changed by someone else after you opened it. Nothing was saved; '
                                           'review the current marks and edit again.'), back)
            changed = created = 0
            for sid, st in zip(student_id, status):
                rec = c.execute('SELECT id, status FROM attendance_records WHERE session_id=%s AND student_id=%s FOR UPDATE',
                                (ss['id'], sid)).fetchone()
                if not rec:
                    c.execute('''INSERT INTO attendance_records(session_id, student_id, status, recorded_by, recorded_at, updated_by, updated_at)
                        VALUES (%s,%s,%s,%s,%s,%s,%s)''', (ss['id'], sid, st, u['id'], t, u['id'], t))
                    created += 1
                elif rec['status'] != st:
                    c.execute('UPDATE attendance_records SET status=%s, version=version+1, updated_by=%s, updated_at=%s WHERE id=%s',
                              (st, u['id'], t, rec['id']))
                    c.execute('INSERT INTO attendance_revisions(record_id, old_status, new_status, editor_id, edited_at) VALUES (%s,%s,%s,%s,%s)',
                              (rec['id'], rec['status'], st, u['id'], t))
                    changed += 1
            counts = perf.count_statuses(status)
            audit(c, u['id'], 'attendance.saved' if ss['inserted'] else 'attendance.edited', ss['id'],
                  '%s %s %s #%d: %d present, %d absent, %d excused' % (o['subject_code'], o['group_code_snapshot'], d, lesson_no,
                                                                         counts['present'], counts['absent'], counts['excused']))
        if ss['inserted']:
            msg = _('Attendance saved for {date} (lesson {lesson}): {n} student(s).', date=d.isoformat(), lesson=lesson_no, n=created)
        else:
            msg = _('Attendance for {date} (lesson {lesson}) updated: {n} change(s).', date=d.isoformat(), lesson=lesson_no,
                    n=changed + created)
        notice(req, msg)
        return go(back)

    @app.get('/academic/teacher/attendance')
    def teacher_attendance(req: Request):
        u = require(req, 'teacher')
        with db() as c:
            courses = c.execute('''SELECT o.id, o.status, sub.code, sub.name, s.label, s.status semester_status, o.group_code_snapshot,
                ''' + perf.roster_count_sql() + ''' students,
                (SELECT COUNT(*) FROM attendance_sessions ss WHERE ss.offering_id=o.id) lessons,
                (SELECT MAX(ss.lesson_date) FROM attendance_sessions ss WHERE ss.offering_id=o.id) last_lesson,
                (SELECT COUNT(*) FROM attendance_records r JOIN attendance_sessions ss ON ss.id=r.session_id
                   WHERE ss.offering_id=o.id AND r.status='present') present,
                (SELECT COUNT(*) FROM attendance_records r JOIN attendance_sessions ss ON ss.id=r.session_id
                   WHERE ss.offering_id=o.id AND r.status='absent') absent
                FROM course_offerings o JOIN subjects sub ON sub.id=o.subject_id JOIN semesters s ON s.id=o.semester_id
                WHERE o.teacher_id=%s ORDER BY (o.status='active' AND s.status='active') DESC, s.start_date DESC, sub.code''',
                                (u['id'],)).fetchall()
            import absence
            rows = []
            for r in courses:
                ids = [x['id'] for x in perf.offering_roster(c, r['id'])]
                res = absence.results(c, [r['id']], ids)
                rows.append(dict(r, absence=absence.pool(res.values()), retakes=sum(1 for a in res.values() if a['retake']),
                                 open=(r['status'] == 'active' and r['semester_status'] == 'active')))
        return view(req, 'teacher_attendance', heading=_('Attendance'), rows=rows, today=date.today().isoformat())

    # ------------------------------------------------------------------ US14 / US15 / US16: student views
    def student_filters(c, sid, semester, subject):
        semesters = perf.student_semesters(c, sid)
        sem = perf.pick_semester(c, semesters, semester)
        offerings = perf.student_offerings(c, sid, sem['id'] if sem else None) if sem else []
        subjects = sorted({(o['subject_id'], o['code'], o['name']) for o in offerings}, key=lambda x: x[1])
        subject = subject if any(s[0] == subject for s in subjects) else 0
        chosen = [o for o in offerings if not subject or o['subject_id'] == subject]
        return semesters, sem, subjects, subject, perf.build_record(c, sid, chosen)

    @app.get('/academic/my-attendance')
    def my_attendance(req: Request, semester: int = 0, subject: int = 0):
        u = require(req, 'student')
        with db() as c:
            semesters, sem, subjects, subject, rec = student_filters(c, u['id'], semester, subject)
        return view(req, 'student_attendance', heading=_('Attendance'), semesters=semesters, sem=sem, subjects=subjects,
                    subject=subject, rec=rec, status_labels=STATUS_LABELS)

    # Grades (US14): detailed grades with filters and per-subject summary (same URL as before).
    @app.get('/academic/my-grade-history')
    def my_grades(req: Request, semester: int = 0, subject: int = 0):
        u = require(req, 'student')
        with db() as c:
            semesters, sem, subjects, subject, rec = student_filters(c, u['id'], semester, subject)
            import gpa as gpa_rules
            gpa = gpa_rules.student_gpa(c, u['id'], sem['id'] if sem else None)       # always the signed-in student's own
        return view(req, 'academic_mygrades', heading=_('Grades'), semesters=semesters, sem=sem, subjects=subjects,
                    subject=subject, rec=rec, policy=policy_text(), gpa=gpa)

    # ------------------------------------------------------------------ US19: parent child selector
    @app.get('/academic/parent')
    def parent_select(req: Request, child: int = 0, tab: str = 'courses', semester: int = 0, subject: int = 0):
        parent = require(req, 'parent')
        with db() as c:
            kids = c.execute('''SELECT u.id FROM parent_links l JOIN users u ON u.id=l.student_id
                WHERE l.parent_id=%s AND u.role='student' ORDER BY u.full_name''', (parent['id'],)).fetchall()
        ids = [k['id'] for k in kids]
        if not ids:
            return view(req, 'message', heading=_('No linked child'),
                        message=_('Ask your student to create an invitation code in SmartTrack. Linked children appear here.'),
                        next_url='/dashboard')
        target = child if child in ids else ids[0]
        params = 'tab=%s' % (tab if tab in ('courses', 'grades', 'attendance', 'history') else 'courses')
        if semester:
            params += '&semester=%d' % semester
        if subject:
            params += '&subject=%d' % subject
        return go('/academic/parent/%d?%s' % (target, params))

    # ------------------------------------------------------------------ US20: reports
    def allowed_groups(c, u):
        if u['role'] == 'admin':
            return c.execute('''SELECT g.id group_id, g.group_code, g.deleted_at IS NOT NULL deleted FROM academic_groups g
                WHERE EXISTS (SELECT 1 FROM course_offerings o WHERE o.group_id=g.id) OR g.deleted_at IS NULL
                ORDER BY g.deleted_at IS NOT NULL, g.group_code''').fetchall()
        return [dict(r, group_code=r['group_code']) for r in perf.teacher_groups(c, u['id'])]

    def allowed_students(c, u, groups):
        if u['role'] == 'admin':
            return c.execute('''SELECT u.id, u.full_name, u.email,
                (SELECT g.group_code FROM group_memberships m JOIN academic_groups g ON g.id=m.group_id
                   WHERE m.student_id=u.id AND m.until_at IS NULL) group_code
                FROM users u WHERE u.role='student' ORDER BY u.full_name''').fetchall()
        seen, out = set(), []
        for g in groups:
            offs = perf.group_offerings(c, g['group_id'], None, u['id'])
            for s in perf.group_students(c, g['group_id'], [o['id'] for o in offs]):
                if s['id'] not in seen:
                    seen.add(s['id'])
                    out.append(dict(s, group_code=g['group_code']))
        return sorted(out, key=lambda s: s['full_name'])

    def report_semesters(c, u):
        if u['role'] == 'admin':
            return c.execute('SELECT * FROM semesters ORDER BY start_date DESC, id DESC').fetchall()
        return c.execute('''SELECT DISTINCT s.* FROM semesters s JOIN course_offerings o ON o.semester_id=s.id
            WHERE o.teacher_id=%s ORDER BY s.start_date DESC, s.id DESC''', (u['id'],)).fetchall()

    def staff(req):
        u = require(req)
        if u['role'] not in ('teacher', 'admin'):
            raise HTTPException(403, _('Not permitted'))
        return u

    @app.get('/academic/reports')
    def reports_page(req: Request):
        u = staff(req)
        with db() as c:
            groups = allowed_groups(c, u)
            students = allowed_students(c, u, groups)
            semesters = report_semesters(c, u)
            cur = perf.current_semester(c)
        return view(req, 'reports', heading=_('Reports'), groups=groups, students=students, semesters=semesters,
                    current=cur['id'] if cur and any(s['id'] == cur['id'] for s in semesters) else 0)

    @app.get('/academic/reports/download')
    def report_download(req: Request, scope: str = 'group', group_id: int = 0, student_id: int = 0, semester: int = 0,
                        format: str = 'pdf'):
        u = staff(req)
        if scope not in ('group', 'student') or format not in ('pdf', 'xlsx'):
            raise HTTPException(400, _('Choose a report type and a format (PDF or Excel).'))
        teacher_id = u['id'] if u['role'] == 'teacher' else None
        with db() as c:
            sem = c.execute('SELECT * FROM semesters WHERE id=%s', (semester,)).fetchone() if semester else None
            if semester and not sem:
                raise HTTPException(404, _('Semester not found'))
            sem_id = sem['id'] if sem else None
            if scope == 'group':
                if not any(g['group_id'] == group_id for g in allowed_groups(c, u)):
                    raise HTTPException(403, _('You can only generate reports for groups you are assigned to.'))
                g = c.execute('SELECT id, group_code, deleted_at FROM academic_groups WHERE id=%s', (group_id,)).fetchone()
                offerings = perf.group_offerings(c, group_id, sem_id, teacher_id)
                code = (offerings[0]['group_code_snapshot'] if offerings else g['group_code'].split('~')[0])
                summary = perf.group_summary(c, group_id, offerings)
                entries = summary['records']
                name, title = code, _('Group performance report — {name}', name=code)
            else:
                st = c.execute("SELECT id, full_name, email FROM users WHERE id=%s AND role='student'", (student_id,)).fetchone()
                if not st:
                    raise HTTPException(404, _('Student not found'))
                if teacher_id and not any(s['id'] == student_id for s in allowed_students(c, u, allowed_groups(c, u))):
                    raise HTTPException(403, _('You can only generate reports for students in your groups.'))
                rec = perf.student_record(c, student_id, sem_id, 0, teacher_id)
                summary, entries = None, [(st, rec)]
                name, title = st['full_name'], _('Student performance report — {name}', name=st['full_name'])
            audit(c, u['id'], 'report.generated', group_id if scope == 'group' else student_id,
                  '%s %s report (%s, %s)' % (scope, format.upper(), name, sem['label'] if sem else 'all semesters'))
        report = {'title': title, 'kind': scope, 'subject': name, 'semester': sem['label'] if sem else _('All semesters'),
                  'generated': datetime.now(), 'entries': entries, 'group_summary': summary, 'lang': i18n.get_language(),
                  'scope': _('Courses taught by {name}', name=u['full_name']) if teacher_id else _('All courses (administrator)')}
        import reports  # imported lazily so the rest of the app runs even before report dependencies are installed
        data = reports.build_pdf(report) if format == 'pdf' else reports.build_xlsx(report)
        fname = re.sub(r'[^A-Za-z0-9._-]+', '-', 'smarttrack-%s-%s-%s' % (scope, name, sem['label'] if sem else 'all-semesters')).strip('-')[:80]
        media = 'application/pdf' if format == 'pdf' else 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
        return Response(data, media_type=media, headers={
            'Content-Disposition': 'attachment; filename="%s.%s"' % (fname or 'report', format),
            'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff'})

    # ------------------------------------------------------------------ US21: compare groups
    @app.get('/academic/teacher/compare')
    def compare(req: Request, semester: int = 0, group: List[int] = Query([])):
        u = require(req, 'teacher')
        with db() as c:
            semesters = c.execute('''SELECT DISTINCT s.* FROM semesters s JOIN course_offerings o ON o.semester_id=s.id
                WHERE o.teacher_id=%s ORDER BY s.start_date DESC, s.id DESC''', (u['id'],)).fetchall()
            sem = perf.pick_semester(c, semesters, semester)
            groups = perf.teacher_groups(c, u['id'], sem['id']) if sem else []
            allowed = {g['group_id'] for g in groups}
            if any(gid not in allowed for gid in group):
                raise HTTPException(403, _('You can only compare groups you are assigned to.'))
            selected = [g for g in groups if g['group_id'] in set(group)]
            rows = []
            if len(selected) >= 2:
                for g in selected:
                    offs = perf.group_offerings(c, g['group_id'], sem['id'], u['id'])
                    s = perf.group_summary(c, g['group_id'], offs)
                    rows.append({'group': g, 'offerings': offs, 'students': len(s['students']), 'average': s['average'],
                                 'absence': s['absence'], 'retakes': s['retakes'], 'course_averages': s['course_averages']})
        charts = {}
        if rows:
            charts['grades'] = bar_chart([(r['group']['group_code'], r['average']) for r in rows], _('Average grade by group'))
            charts['absence'] = bar_chart([(r['group']['group_code'], r['absence']['ratio']) for r in rows], _('Absence by group'))
        return view(req, 'teacher_compare', heading=_('Class comparison'), semesters=semesters, sem=sem, groups=groups,
                    selected=[g['group_id'] for g in selected], rows=rows, charts=charts,
                    too_few=len(group) == 1 or (bool(group) and len(selected) < 2))


def policy_text():
    return _('Course grade = Pre-Final (60%) + Final Exam (40%); each assessment contributes score ÷ max × weight. '
             'Until every assessment is graded, the percentage of graded work is shown as provisional (ungraded work is never '
             'counted as zero). Pass at 50% or more. Letters and grade points: A 95+ (4.00), A- 90 (3.67), B+ 85 (3.33), B 80 (3.00), B- 75 (2.67), C+ 70 (2.33), C 65 (2.00), C- 60 (1.67), D+ 55 (1.33), D 50 (1.00), FX 25–49 and F below 25 (0.00). '
             'Low-performance warning below 60%.')


# Assessment comparison colours: Pre-Final assessments in order (lime, soft blue, then further soft tones), Final Exam purple.
PREFINAL_COLOURS = ('#A9C95A', '#8DB4E2', '#7CC4B8', '#E3B868', '#E2A0A8', '#A7ADA2')
FINAL_COLOUR = '#B39DDB'


def assessment_comparison(rec):
    """Groups (subjects) and series (assessments by their real titles) for the selected semester. Only assessments that
    count toward the grade are used; Pre-Final ones keep their teacher-given titles in order and the Final Exam comes
    last. A series or subject with no graded result at all is left out. Percentages are score / max × 100."""
    keys, names, by_course = [], {}, []
    for cr in rec['courses']:
        row = {}
        for a in cr['assessments']:
            if not a['counted'] or a.get('category') not in ('prefinal', 'final'):
                continue
            key = '\x00final' if a['category'] == 'final' else ' '.join(a['title'].split()).casefold()
            if key not in names:
                names[key] = _('Final Exam') if a['category'] == 'final' else ' '.join(a['title'].split())
                keys.append(key)
            if key not in row or (row[key]['pct'] is None and a['pct'] is not None):
                row[key] = {'pct': a['pct'], 'score': a['score'], 'max': a['max_score']}
        if any(c['pct'] is not None for c in row.values()):
            by_course.append((cr['offering'], row))
    keys = [k for k in keys if k != '\x00final'] + [k for k in keys if k == '\x00final']
    keys = [k for k in keys if any(row.get(k, {}).get('pct') is not None for _o, row in by_course)]
    groups = [(o['code'], '%s (%s)' % (o['name'], o['code'])) for o, _r in by_course]
    series = [(names[k], FINAL_COLOUR if k == '\x00final' else PREFINAL_COLOURS[i % len(PREFINAL_COLOURS)],
               [row.get(k) for _o, row in by_course]) for i, k in enumerate(keys)]
    return groups, series


def assessment_chart(rec):
    """Legend plus a wide (desktop) and a compact (phone) grouped bar chart, or '' when nothing is graded yet."""
    groups, series = assessment_comparison(rec)
    if not groups or not series:
        return Markup('')
    title = _('Assessment Comparison by Subject')
    legend = ''.join('<span class="chart-key"><i style="background:%s"></i>%s</span>' % (colour, _esc(name))
                     for name, colour, _cells in series)
    if any(cell is not None and cell['pct'] is None for _n, _c, cells in series for cell in cells):
        legend += '<span class="chart-key muted">— %s</span>' % _esc(_('Not graded'))
    return Markup('<div class="chart-legend">%s</div><div class="chart-wide">%s</div><div class="chart-narrow">%s</div>'
                  % (legend, grouped_bar_chart(groups, series, title),
                     grouped_bar_chart(groups, series, title, width=380, height=230, compact=True)))


def dashboard_charts(rec):
    """Bar chart of subject averages and the assessment comparison chart for one student record."""
    bars = bar_chart([(cr['offering']['code'], cr['average']) for cr in rec['courses']], _('Average grade by subject'),
                     threshold=perf.LOW_GRADE_THRESHOLD)
    return bars, assessment_chart(rec)
