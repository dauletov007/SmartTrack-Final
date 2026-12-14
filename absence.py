"""SmartTrack stage 3: absence percentage, required retakes and recorded course outcomes.

Absence (per student, course offering and semester)
  absence % = unexcused missed contact time / total scheduled contact time x 100
  * Unit: scheduled minutes (class_sessions.end_time - start_time), so classes of different lengths are weighted correctly.
  * Total   = every non-cancelled class of the offering in the whole semester schedule, future classes included.
              A moved class is one row, so it counts once.
  * Missed  = minutes of classes for which the assigned teacher saved "Absent" for the student. Excused, Present and
              "not marked" never add to it, and neither do future classes (nobody can mark them).
  * The schedule counts only after an administrator confirms it is complete (course_offerings.schedule_confirmed_at).
      no classes                  -> "Schedule not set"        (no percentage, no retake)
      classes, not confirmed      -> "Schedule incomplete"     (figures shown, no percentage, no retake)
      confirmed                   -> percentage, and Retake required when it is MORE than 30 %.
  * The ratio is compared exactly (integers: missed x 10 > total x 3). Rounding is for display only, so 30.00 % is allowed
    and 30.01 % is not. 30 scheduled hours: 9 missed hours is allowed, 10 triggers a retake.
  * Attendance recorded before scheduling (no class link) is never used: such courses have no schedule, so they show
    "Schedule not set" and never create a retake.

Outcomes
  * While a semester is open, absence and Retake status are recalculated on every request, so an attendance correction or
    a schedule change updates them immediately and a retake disappears when the ratio falls to 30 % or less.
  * Closing a semester records one course_outcomes row per student and course (absence figures, numeric grade, final
    outcome, credits). The record is what everyone sees afterwards. Reopening the semester supersedes the rows (kept as
    history); closing again records them anew.
  * Retake required (recorded when the semester closes) = the whole subject must be repeated. Reasons:
      absence  - absence strictly above 30 % of a confirmed schedule (30.00 % is allowed)
      grade    - confirmed final course grade (Pre-Final 60 % + Final Exam 40 %) strictly below 50 % (50.00 % passes)
      both     - both at once (still one retake record)
    Missing or provisional grades never cause a grade retake. Exact Decimal values are compared, never rounded figures.
    The numeric grade stays visible next to the outcome. Credits are earned only by a successful (passed, no retake)
    attempt, and a subject's credits are earned once.
  * While the semester is open, absence above 30 % shows "At risk of retake"; it becomes "Retake required" when recorded.
  * Enrollment is done in the normal course enrollment (course page -> Students, or the group's section of the subject).
    sync_retakes() links a pending retake to the student's place in an active offering of the same subject in a later
    semester (status Enrolled) and returns it to Pending when that place ends. One retake row per recorded outcome, so no
    duplicates; the new offering starts with its own grades and attendance.
"""
from decimal import Decimal

from fastapi import Form, HTTPException, Request

from i18n import gettext as _, ngettext as _n, pgettext as _c, N_
import performance as perf
from academic import FormError, writable_reason

LIMIT_PCT = Decimal('30')
STATE_LABELS = {'not_set': N_('Schedule not set'), 'incomplete': N_('Schedule incomplete')}
OUTCOME_LABELS = {'retake': N_('Retake required'), 'passed': N_('Passed'), 'failed': N_('Failed'), 'no_final': N_('No final grade')}
REASON_LABELS = {'absence': N_('Excessive absence'), 'grade': N_('Low grade'), 'both': N_('Excessive absence and low grade')}
STATUS_LABELS = {'pending': N_('Pending'), 'enrolled': N_('Enrolled')}


# ---------------------------------------------------------------- pure rules
def retake_exceeded(missed, total):
    """Exact test of 'more than 30 %' (no rounding)."""
    return total > 0 and missed * 10 > total * 3


def grade_failed(grade_state, grade_pct):
    """A confirmed final course grade strictly below 50 %. Missing or provisional grades never count as failed."""
    return grade_state == 'final' and grade_pct is not None and Decimal(grade_pct) < perf.PASS_THRESHOLD


def retake_reason(absence_exceeded, grade_state, grade_pct):
    """'absence', 'grade', 'both' or None."""
    low = grade_failed(grade_state, grade_pct)
    if absence_exceeded and low:
        return 'both'
    return 'absence' if absence_exceeded else ('grade' if low else None)


def fmt_hours(minutes):
    h = (Decimal(minutes or 0) / 60).quantize(Decimal('0.01'))
    text = format(h, 'f')
    return text.rstrip('0').rstrip('.') if '.' in text else text


def fmt_ratio(missed, total):
    r = (Decimal(missed) * 100 / Decimal(total)).quantize(Decimal('0.01'))
    if r <= LIMIT_PCT and retake_exceeded(missed, total):
        r = Decimal('30.01')                      # never display a retake as "30%"
    return perf.fmt_pct(r)


def evaluate(total, missed, confirmed, planned_minutes=None):
    """The absence result of one student in one course. total/missed are scheduled minutes."""
    total, missed = int(total or 0), int(missed or 0)
    base = {'total': total, 'missed': missed, 'planned': planned_minutes, 'ratio': None, 'retake': False}
    if total <= 0:
        state = 'not_set'
    elif not confirmed:
        state = 'incomplete'
    else:
        state = 'calculated'
        base['ratio'] = Decimal(missed) * 100 / Decimal(total)
        base['retake'] = retake_exceeded(missed, total)
    base['state'] = state
    return finish(base)


def finish(a):
    """Add the display texts shared by every page."""
    # Recorded at semester close -> "Retake required"; still open -> "At risk of retake" (it can still change).
    a['retake_label'] = _('Retake required') if a.get('recorded') else _('At risk of retake')
    if a['state'] == 'calculated':
        a['percent'] = fmt_ratio(a['missed'], a['total'])
        a['hours'] = _('{missed} of {total} contact hours', missed=fmt_hours(a['missed']), total=fmt_hours(a['total']))
        a['text'] = _('Absence {percent} · {hours}', percent=a['percent'], hours=a['hours'])
        a['label'] = a['retake_label'] if a['retake'] else _('Within the 30% limit')
    else:
        a['percent'] = None
        a['label'] = _(STATE_LABELS[a['state']])
        a['hours'] = (_('{missed} of {total} scheduled hours missed', missed=fmt_hours(a['missed']), total=fmt_hours(a['total']))
                      if a['state'] == 'incomplete' else '')
        a['text'] = a['label'] + (' · ' + a['hours'] if a['hours'] else '')
    return a


def pool(results):
    """Combined absence of several courses (confirmed schedules only), for dashboards and group reports."""
    calc = [a for a in results if a and a['state'] == 'calculated']
    if not calc:
        return finish({'state': 'not_set', 'total': 0, 'missed': 0, 'planned': None, 'ratio': None, 'retake': False})
    total, missed = sum(a['total'] for a in calc), sum(a['missed'] for a in calc)
    out = evaluate(total, missed, True)
    out['retake'] = any(a['retake'] for a in calc)           # the flag is per course, never pooled
    out['retakes'] = sum(1 for a in calc if a['retake'])
    out['recorded'] = any(a.get('recorded') and a['retake'] for a in calc)
    return finish(out)


# ---------------------------------------------------------------- database reads
_MINUTES = 'EXTRACT(EPOCH FROM (cs.end_time - cs.start_time))/60'


def offering_figures(c, offering_ids):
    """oid -> total scheduled minutes of non-cancelled classes, planned minutes, confirmation and semester state."""
    rows = c.execute('''SELECT o.id, o.schedule_confirmed_at, o.schedule_confirmed_minutes, sub.contact_hours, s.status sem_status,
            COALESCE(SUM(''' + _MINUTES + ''') FILTER (WHERE cs.status='scheduled'), 0)::int total
        FROM course_offerings o JOIN subjects sub ON sub.id=o.subject_id JOIN semesters s ON s.id=o.semester_id
        LEFT JOIN class_sessions cs ON cs.offering_id=o.id
        WHERE o.id=ANY(%s) GROUP BY o.id, sub.contact_hours, s.status''', (list(offering_ids) or [0],)).fetchall()
    return {r['id']: r for r in rows}


def missed_minutes(c, offering_ids, student_ids):
    """(student, offering) -> minutes of non-cancelled classes the student was marked Absent in."""
    rows = c.execute('''SELECT r.student_id, cs.offering_id, COALESCE(SUM(''' + _MINUTES + '''), 0)::int missed
        FROM attendance_records r JOIN attendance_sessions a ON a.id=r.session_id
        JOIN class_sessions cs ON cs.id=a.class_session_id
        WHERE r.status='absent' AND cs.status='scheduled' AND cs.offering_id=ANY(%s) AND r.student_id=ANY(%s)
        GROUP BY r.student_id, cs.offering_id''', (list(offering_ids) or [0], list(student_ids) or [0])).fetchall()
    return {(r['student_id'], r['offering_id']): r['missed'] for r in rows}


def recorded_outcomes(c, offering_ids, student_ids):
    rows = c.execute('''SELECT * FROM course_outcomes WHERE superseded_at IS NULL AND offering_id=ANY(%s) AND student_id=ANY(%s)''',
                     (list(offering_ids) or [0], list(student_ids) or [0])).fetchall()
    return {(r['student_id'], r['offering_id']): r for r in rows}


def results(c, offering_ids, student_ids, live=False):
    """(student, offering) -> absence result. A closed semester shows its recorded outcome (live=True recalculates)."""
    offering_ids, student_ids = list(offering_ids), list(student_ids)
    figures = offering_figures(c, offering_ids)
    missed = missed_minutes(c, offering_ids, student_ids)
    recorded = {} if live else recorded_outcomes(c, offering_ids, student_ids)
    out = {}
    for sid in student_ids:
        for oid in offering_ids:
            f = figures.get(oid)
            if f is None:
                continue
            rec = recorded.get((sid, oid))
            if rec:
                a = {'state': rec['absence_state'], 'total': rec['total_minutes'], 'missed': rec['missed_minutes'],
                     'planned': None, 'ratio': None, 'retake': rec['retake_required']}
                if a['state'] == 'calculated':
                    a['ratio'] = Decimal(a['missed']) * 100 / Decimal(a['total'])
                a['recorded'] = True
            else:
                planned = int(f['contact_hours'] * 60) if f['contact_hours'] is not None else None
                a = evaluate(f['total'], missed.get((sid, oid), 0), f['schedule_confirmed_at'] is not None, planned)
                if f['sem_status'] == 'closed' and not live:
                    # Closed before outcomes were recorded (older data): never derive a retake from it.
                    a['retake'] = False
                a['recorded'] = False
            out[(sid, oid)] = finish(a)
    return out


def for_student(c, student_id, offering_ids, live=False):
    r = results(c, offering_ids, [student_id], live)
    return {oid: a for (sid, oid), a in r.items()}


def outcome_info(c, student_id, offering_ids):
    """oid -> recorded outcome row (closed semesters) and the retake link of the student."""
    rec = {oid: r for (sid, oid), r in recorded_outcomes(c, offering_ids, [student_id]).items()}
    links = {r['to_offering_id']: r for r in c.execute(
        '''SELECT rt.to_offering_id, o.semester_id, s.label FROM retake_enrollments rt
           JOIN course_outcomes oc ON oc.id=rt.outcome_id JOIN course_offerings o ON o.id=rt.from_offering_id
           JOIN semesters s ON s.id=o.semester_id
           WHERE rt.student_id=%s AND rt.status='enrolled' AND rt.to_offering_id=ANY(%s)''',
        (student_id, list(offering_ids) or [0])).fetchall()}
    return rec, links


def credits_earned(c, student_id):
    row = c.execute('''SELECT COALESCE(SUM(credits),0) total FROM (SELECT DISTINCT ON (subject_id) subject_id, credits
        FROM course_outcomes WHERE student_id=%s AND superseded_at IS NULL AND credits_earned
        ORDER BY subject_id, recorded_at) x''', (student_id,)).fetchone()
    return row['total']


# ---------------------------------------------------------------- semester close / reopen
def record_outcomes(c, semester_id, actor_id, ts):
    """Record the outcome of every student on every roster of the semester. Safe to repeat (one live row per student and course)."""
    counts = {'outcomes': 0, 'retakes': 0}
    # GPA credits of a closed semester are fixed from now on (a later change of the subject's credits does not rewrite them).
    c.execute('''UPDATE course_offerings o SET credits_frozen=sub.credits FROM subjects sub
        WHERE sub.id=o.subject_id AND o.semester_id=%s AND sub.credits IS NOT NULL''', (semester_id,))
    students = c.execute('''SELECT DISTINCT u.id FROM users u JOIN course_offerings o ON o.semester_id=%s
        WHERE u.role='student' AND ''' + perf.enrolled_sql('u.id') + ' ORDER BY u.id', (semester_id,)).fetchall()
    for st in students:
        rec = perf.student_record(c, st['id'], semester_id, live=True)
        for cr in rec['courses']:
            o = cr['offering']
            if not perf.on_roster(c, o['id'], st['id']):
                continue
            a = cr['absence']
            # cr['percent'] is the exact Decimal course grade (never the rounded display value).
            reason = retake_reason(a['retake'], cr['state'], cr['percent'])
            if reason:
                outcome = 'retake'
            elif cr['state'] == 'final':
                outcome = 'passed'
            else:
                outcome = 'no_final'
            subject = c.execute('SELECT credits FROM subjects WHERE id=%s', (o['subject_id'],)).fetchone()
            earned = outcome == 'passed' and not c.execute(
                '''SELECT 1 FROM course_outcomes WHERE student_id=%s AND subject_id=%s AND credits_earned
                   AND superseded_at IS NULL AND offering_id<>%s''', (st['id'], o['subject_id'], o['id'])).fetchone()
            row = c.execute('''INSERT INTO course_outcomes(offering_id,student_id,subject_id,semester_id,absence_state,missed_minutes,
                    total_minutes,retake_required,grade_state,grade_pct,grade_passed,outcome,retake_reason,credits,credits_earned,
                    recorded_at,recorded_by)
                VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT (offering_id, student_id)
                WHERE superseded_at IS NULL DO NOTHING RETURNING id''',
                            (o['id'], st['id'], o['subject_id'], semester_id, a['state'], a['missed'], a['total'], a['retake'],
                             cr['state'], cr['percent'], cr['passed'], outcome, reason, subject['credits'], earned, ts,
                             actor_id)).fetchone()
            if row:
                counts['outcomes'] += 1
                if outcome == 'retake':
                    c.execute('''INSERT INTO retake_enrollments(outcome_id,student_id,subject_id,from_offering_id,created_at)
                        VALUES(%s,%s,%s,%s,%s) ON CONFLICT (outcome_id) DO NOTHING''',
                              (row['id'], st['id'], o['subject_id'], o['id'], ts))
                    counts['retakes'] += 1
    # A student already placed in a later offering of the subject is shown as Enrolled straight away.
    sync_retakes(c, ts, actor_id, [st['id'] for st in students])
    return counts


def sync_retakes(c, ts, actor_id=None, student_ids=None):
    """Keep retake status in step with real enrollment. Never enrolls anyone.

    Pending  -> Enrolled when the student is on the roster of an active offering of the same subject (matched by student
                and subject id) in a semester that starts after the failed one and is not closed.
    Enrolled -> Pending when that place has ended (withdrawn, group change) while its semester is still open.
    Returns the number of rows changed."""
    where, params = '', {}
    if student_ids is not None:
        where, params = ' AND rt.student_id=ANY(%(ids)s)', {'ids': list(student_ids) or [0]}
    changed = 0
    rows = c.execute('''SELECT rt.id, rt.status, rt.student_id, rt.subject_id, rt.to_offering_id, s.start_date, ts.status to_sem_status
        FROM retake_enrollments rt JOIN course_outcomes oc ON oc.id=rt.outcome_id JOIN semesters s ON s.id=oc.semester_id
        LEFT JOIN course_offerings tto ON tto.id=rt.to_offering_id LEFT JOIN semesters ts ON ts.id=tto.semester_id
        WHERE rt.status IN ('pending','enrolled') AND oc.superseded_at IS NULL''' + where + ' ORDER BY rt.id FOR UPDATE OF rt',
                     params).fetchall()
    for r in rows:
        if r['status'] == 'enrolled':
            if r['to_sem_status'] == 'closed' or perf.on_roster(c, r['to_offering_id'], r['student_id']):
                continue
            c.execute("UPDATE retake_enrollments SET status='pending',to_offering_id=NULL,to_enrollment_id=NULL,"
                      "enrolled_by=NULL,enrolled_at=NULL WHERE id=%s", (r['id'],))
            changed += 1
            continue
        for o in c.execute('''SELECT o.id FROM course_offerings o JOIN semesters s ON s.id=o.semester_id
                WHERE o.subject_id=%s AND o.status='active' AND s.status<>'closed' AND s.start_date > %s
                ORDER BY s.start_date, o.id''', (r['subject_id'], r['start_date'])).fetchall():
            if perf.on_roster(c, o['id'], r['student_id']):
                e = c.execute("SELECT id FROM course_enrollments WHERE offering_id=%s AND student_id=%s AND status='active'",
                              (o['id'], r['student_id'])).fetchone()
                c.execute("UPDATE retake_enrollments SET status='enrolled',to_offering_id=%s,to_enrollment_id=%s,enrolled_by=%s,"
                          "enrolled_at=%s WHERE id=%s", (o['id'], e['id'] if e else None, actor_id, ts, r['id']))
                changed += 1
                break
    return changed


def pending_retake(c, student_id, subject_id, semester_start):
    """The student's pending retake of this subject from a semester before `semester_start`, or None."""
    return c.execute('''SELECT rt.id, sub.code, s.label FROM retake_enrollments rt JOIN course_outcomes oc ON oc.id=rt.outcome_id
        JOIN semesters s ON s.id=oc.semester_id JOIN subjects sub ON sub.id=rt.subject_id
        WHERE rt.student_id=%s AND rt.subject_id=%s AND rt.status='pending' AND oc.superseded_at IS NULL AND s.start_date < %s
        ORDER BY s.start_date LIMIT 1''', (student_id, subject_id, semester_start)).fetchone()


def reconcile_history(c, ts, apply=False):
    """Older closed semesters recorded a final grade below 50 % as 'failed' (no retake). Record those as retakes with
    reason 'grade', create their retake rows and link any existing later enrollment. Grades, attendance, credits and
    the outcome's figures are not changed. Idempotent: a second run finds nothing. With apply=False the caller rolls back."""
    rows = c.execute('''SELECT oc.id, oc.student_id, oc.subject_id, oc.offering_id, oc.grade_state, oc.grade_pct
        FROM course_outcomes oc WHERE oc.superseded_at IS NULL AND oc.outcome='failed' ''').fetchall()
    found = {'outcomes': 0, 'retakes': 0, 'linked': 0}
    touched = set()
    for r in rows:
        if not grade_failed(r['grade_state'], r['grade_pct']):
            continue
        c.execute("UPDATE course_outcomes SET outcome='retake', retake_reason='grade' WHERE id=%s", (r['id'],))
        found['outcomes'] += 1
        new = c.execute('''INSERT INTO retake_enrollments(outcome_id,student_id,subject_id,from_offering_id,created_at)
            VALUES(%s,%s,%s,%s,%s) ON CONFLICT (outcome_id) DO NOTHING RETURNING id''',
                        (r['id'], r['student_id'], r['subject_id'], r['offering_id'], ts)).fetchone()
        if new:
            found['retakes'] += 1
        touched.add(r['student_id'])
    if touched:
        found['linked'] = sync_retakes(c, ts, None, sorted(touched))
    if apply and found['outcomes']:
        c.execute('INSERT INTO audit(actor_id,action,target_id,created_at,details) VALUES(NULL,%s,NULL,%s,%s)',
                  ('retake.reconciled', ts, '%d closed outcome(s) with a final grade below 50%% recorded as retakes' % found['outcomes']))
    return found


def reopen_blocker(c, semester_id):
    row = c.execute('''SELECT COUNT(*) n FROM retake_enrollments rt JOIN course_outcomes oc ON oc.id=rt.outcome_id
        WHERE oc.semester_id=%s AND rt.status='enrolled' AND oc.superseded_at IS NULL''', (semester_id,)).fetchone()
    if row['n']:
        return _n('{n} student is already placed in a retake offering from this semester. Withdraw those enrollments first; '
                  'reopening recalculates the recorded outcomes.',
                  '{n} students are already placed in a retake offering from this semester. Withdraw those enrollments first; '
                  'reopening recalculates the recorded outcomes.', row['n'])
    return None


def supersede_outcomes(c, semester_id, ts):
    c.execute('''UPDATE retake_enrollments SET status='void' WHERE status='pending' AND outcome_id IN
        (SELECT id FROM course_outcomes WHERE semester_id=%s AND superseded_at IS NULL)''', (semester_id,))
    c.execute('UPDATE course_outcomes SET superseded_at=%s WHERE semester_id=%s AND superseded_at IS NULL', (ts, semester_id))


# ---------------------------------------------------------------- routes
def next_semester(c, semester):
    return c.execute('SELECT * FROM semesters WHERE start_date > %s OR (start_date = %s AND id > %s) '
                     'ORDER BY start_date, id LIMIT 1', (semester['start_date'], semester['start_date'], semester['id'])).fetchone()


def install_absence(app, db, view, require, guard, now, audit, go):
    def notice(req, text):
        req.session['academic_notice'] = text

    @app.post('/academic/schedule/confirm')
    def confirm_schedule(req: Request, offering_id: int = Form(...), action: str = Form('confirm'),
                         acknowledge: str = Form(''), csrf_token: str = Form(...)):
        guard(req, csrf_token)
        u = require(req, 'admin')
        back = '/academic/schedule/%d' % offering_id
        with db() as c:
            from schedule import OFFERING_SQL, schedule_reason, minutes_of
            o = c.execute(OFFERING_SQL + ' FOR UPDATE OF o', (offering_id,)).fetchone()
            if not o:
                raise HTTPException(404, _('Course not found'))
            reason = schedule_reason(o)
            if reason:
                raise FormError(409, _(reason), back)
            if action == 'unconfirm':
                c.execute('UPDATE course_offerings SET schedule_confirmed_at=NULL,schedule_confirmed_by=NULL,'
                          'schedule_confirmed_minutes=NULL WHERE id=%s', (offering_id,))
                audit(c, u['id'], 'schedule.unconfirmed', offering_id, o['subject_code'])
                notice(req, _('Schedule is no longer confirmed. Absence shows "Schedule incomplete" until it is confirmed again.'))
                return go(back)
            if action != 'confirm':
                raise FormError(400, _('Invalid schedule action.'), back)
            fig = offering_figures(c, [offering_id])[offering_id]
            if fig['total'] <= 0:
                raise FormError(409, _('There are no scheduled classes yet. Add the weekly slots before confirming.'), back)
            if fig['schedule_confirmed_at'] and fig['schedule_confirmed_minutes'] == fig['total']:
                notice(req, _('The schedule is already confirmed.'))
                return go(back)
            planned = fig['contact_hours']
            gap = None
            if planned is None:
                gap = N_('Planned contact hours are not set for this subject.')
                gap_values = {}
            elif int(planned * 60) != fig['total']:
                gap = (N_('Scheduled {scheduled} h but {planned} h are planned ({diff} h still unscheduled).')
                       if int(planned * 60) > fig['total'] else
                       N_('Scheduled {scheduled} h but {planned} h are planned ({diff} h over the plan).'))
                gap_values = {'scheduled': fmt_hours(fig['total']), 'planned': fmt_hours(int(planned * 60)),
                              'diff': fmt_hours(abs(int(planned * 60) - fig['total']))}
            if gap and not acknowledge:
                raise FormError(409, _(gap, **gap_values) + ' ' + _('Tick "Confirm anyway" to confirm this schedule as complete.'), back)
            if gap:
                gap = gap.format(**gap_values)   # the audit record keeps the English text
            c.execute('UPDATE course_offerings SET schedule_confirmed_at=%s,schedule_confirmed_by=%s,schedule_confirmed_minutes=%s '
                      'WHERE id=%s', (now(), u['id'], fig['total'], offering_id))
            audit(c, u['id'], 'schedule.confirmed', offering_id, '%s: %s h%s' % (
                o['subject_code'], fmt_hours(fig['total']), ' (%s)' % gap if gap else ''))
        notice(req, _('Schedule confirmed: {total} scheduled contact hours. Absence is now calculated for this course.', total=fmt_hours(fig['total'])))
        return go(back)

    @app.get('/academic/retakes')
    def retakes_page(req: Request, semester: int = 0, group: int = 0, reason: str = '', status: str = '', q: str = ''):
        """Read-only monitoring of required retakes. Enrollment happens in the normal course enrollment."""
        require(req, 'admin')
        reason = reason if reason in REASON_LABELS else ''
        status = status if status in STATUS_LABELS else ''
        q = q.strip()[:100]
        with db() as c:
            sync_retakes(c, now())          # safety net: status always matches the real enrollment
            rows = c.execute('''SELECT rt.id, rt.status, rt.student_id, rt.subject_id,
                    oc.missed_minutes, oc.total_minutes, oc.absence_state, oc.retake_required, oc.grade_pct, oc.grade_state,
                    oc.semester_id, COALESCE(oc.retake_reason, 'absence') reason, COALESCE(oc.credits, sub.credits) credits,
                    st.full_name, st.email, sub.code, sub.name, s.label, s.start_date,
                    (SELECT g.id FROM group_memberships m JOIN academic_groups g ON g.id=m.group_id
                       WHERE m.student_id=rt.student_id AND m.until_at IS NULL) group_id,
                    (SELECT g.group_code FROM group_memberships m JOIN academic_groups g ON g.id=m.group_id
                       WHERE m.student_id=rt.student_id AND m.until_at IS NULL) home_group,
                    no.group_code_snapshot to_group, ns.label to_label
                FROM retake_enrollments rt JOIN course_outcomes oc ON oc.id=rt.outcome_id
                JOIN users st ON st.id=rt.student_id JOIN subjects sub ON sub.id=rt.subject_id
                JOIN semesters s ON s.id=oc.semester_id
                LEFT JOIN course_offerings no ON no.id=rt.to_offering_id LEFT JOIN semesters ns ON ns.id=no.semester_id
                WHERE rt.status<>'void' AND oc.superseded_at IS NULL
                ORDER BY (rt.status='enrolled'), s.start_date DESC, st.full_name, sub.code''').fetchall()
            semesters = c.execute('''SELECT DISTINCT s.id, s.label, s.start_date FROM retake_enrollments rt
                JOIN course_outcomes oc ON oc.id=rt.outcome_id JOIN semesters s ON s.id=oc.semester_id
                WHERE rt.status<>'void' AND oc.superseded_at IS NULL ORDER BY s.start_date DESC''').fetchall()
            groups = c.execute('SELECT id, group_code FROM academic_groups WHERE deleted_at IS NULL ORDER BY group_code').fetchall()
        needle = q.casefold()
        items = []
        for r in rows:
            if (semester and r['semester_id'] != semester) or (group and r['group_id'] != group) \
                    or (reason and r['reason'] != reason) or (status and r['status'] != status):
                continue
            if needle and needle not in r['full_name'].casefold() and needle not in r['email'].casefold():
                continue
            calc = r['absence_state'] == 'calculated' and r['total_minutes'] > 0
            a = finish({'state': 'calculated', 'total': r['total_minutes'], 'missed': r['missed_minutes'], 'planned': None,
                        'ratio': None, 'retake': retake_exceeded(r['missed_minutes'], r['total_minutes']), 'recorded': True}) if calc else None
            items.append(dict(r, absence=a, absence_over=bool(a and a['retake']),
                              grade_final=r['grade_state'] == 'final' and r['grade_pct'] is not None,
                              grade_low=grade_failed(r['grade_state'], r['grade_pct'])))
        summary = {'total': len(items), 'pending': sum(1 for i in items if i['status'] == 'pending'),
                   'enrolled': sum(1 for i in items if i['status'] == 'enrolled'),
                   'students': len({i['student_id'] for i in items})}
        f = {'semester': semester, 'group': group, 'reason': reason, 'status': status, 'q': q}
        return view(req, 'retakes', heading=_('Retakes'), items=items, summary=summary, f=f, semesters=semesters,
                    groups=groups, reasons=REASON_LABELS, statuses=STATUS_LABELS)
