"""SmartTrack: the single grading service and the shared academic read queries.

Every page and report (gradebook, student grades, dashboard, parent views, warnings, PDF/XLSX reports,
class comparison, course summaries) uses these functions, so the same input always gives the same number.

SmartTrack grading policy (fixed for every course):
  * Pre-Final  = 60 % of the course grade, spread by the teacher over one or more Pre-Final assessments
                 (each has its own weight; together they may not exceed 60 %).
  * Final Exam = exactly one assessment per course with a fixed weight of 40 %.
  * Contribution of one assessment = score / max_score × weight.
  * Final course grade (points out of 100) = sum of all contributions. It exists only when the structure is
    complete (Pre-Final weights add up to 60 and a Final Exam exists) AND the student has a score for every
    assessment. A missing score is "not graded yet", never zero; a zero must be entered explicitly.
  * Provisional percentage (during the semester) = sum of contributions of the graded assessments
                 ÷ sum of their weights × 100. It is shown as "provisional", never as a final result,
                 and it drives progress charts and the low-performance warning until a final grade exists.
  * Course percentage used by charts and warnings = final grade when it exists, otherwise the provisional one.
  * Assessments without a category/weight (created before weighted grading) are listed but do not count
    until the assigned teacher configures them. A course with such items shows "structure incomplete".
  * Pass / Fail = Pass at 50 % or more, Fail below 50 %. Shown only for a final grade.
  * Letters (final grades only) follow the table in gpa.py (A, A-, B+ … D pass; FX and F fail), so a student is never
    both "Pass" and "FX"/"F".
  * Overall average = mean of the course percentages. Its letter/Pass are shown only when every course is final.
  * GPA = credit-weighted average of grade points, see gpa.py (Semester GPA and Cumulative GPA, student views only).
Attendance policy:
  * Attendance %         = Present / (Present + Absent) × 100. Excused is excluded from the denominator.
                            Present + Absent = 0 → N/A (never 100 %).
Absence (the primary figure shown to students, teachers and parents) and Retake: see absence.py. Absence = unexcused missed
  scheduled minutes / total scheduled minutes of a confirmed schedule; more than 30 % means Retake required. The Present /
  (Present + Absent) figure above stays as lesson counts only and no longer drives an alert.
Alerts (derived on every request from current data, so they can never be stale):
  * Low performance      = course percentage strictly below 60 % (independent of Pass/Fail: 55 % passes but warns).
  * Retake required      = absence strictly above 30 % of a confirmed schedule (replaces the old 80 % attendance warning).
All arithmetic uses Decimal so boundaries such as 49.99 / 50.00, 59.99 / 60.00 and 79.99 / 80.00 are exact.
"""
from i18n import N_, gettext as _
from datetime import date, datetime
from decimal import Decimal, InvalidOperation

import gpa as gpa_rules

PASS_THRESHOLD = Decimal('50')
LOW_GRADE_THRESHOLD = Decimal('60')
LOW_ATTENDANCE_THRESHOLD = Decimal('80')
PREFINAL_WEIGHT = Decimal('60')
FINAL_WEIGHT = Decimal('40')
CATEGORY_LABELS = {'prefinal': N_('Pre-Final'), 'final': N_('Final Exam')}   # translated where shown
ATTENDANCE_STATUSES = ('present', 'absent', 'excused')
HUNDRED = Decimal('100')
ZERO = Decimal('0')


# ---------------------------------------------------------------- pure calculations
def dec(value):
    if value is None:
        return None
    if isinstance(value, Decimal):
        return value
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None


def assessment_pct(score, max_score):
    """Percentage of one assessment, or None when ungraded or the maximum is not positive."""
    s, m = dec(score), dec(max_score)
    if s is None or m is None or m <= 0:
        return None
    return s / m * HUNDRED


def contribution(score, max_score, weight):
    """Weighted points of one assessment: score / max × weight. None when ungraded or without a weight."""
    pct, w = assessment_pct(score, max_score), dec(weight)
    if pct is None or w is None:
        return None
    return pct * w / HUNDRED


def mean(values):
    vals = [dec(v) for v in values if v is not None]
    return sum(vals, ZERO) / len(vals) if vals else None


def counts_toward_grade(a):
    """True for a categorised assessment with a weight and a positive maximum."""
    m, w = dec(a.get('max_score')), dec(a.get('weight'))
    return a.get('category') in CATEGORY_LABELS and w is not None and w > 0 and m is not None and m > 0


def grading_structure(assessments):
    """Configuration state of one course: Pre-Final allocation, Final Exam presence, unconfigured items."""
    pre = [a for a in assessments if a.get('category') == 'prefinal' and dec(a.get('weight')) is not None]
    allocated = sum((dec(a['weight']) for a in pre), ZERO)
    final = next((a for a in assessments if a.get('category') == 'final'), None)
    unconfigured = [a for a in assessments if a.get('category') not in CATEGORY_LABELS]
    return {'prefinal_allocated': allocated, 'prefinal_remaining': max(PREFINAL_WEIGHT - allocated, ZERO),
            'prefinal_count': len(pre), 'prefinal_complete': allocated == PREFINAL_WEIGHT,
            'final': final, 'has_final': final is not None, 'unconfigured': len(unconfigured),
            'total_weight': allocated + (FINAL_WEIGHT if final is not None else ZERO),
            'complete': allocated == PREFINAL_WEIGHT and final is not None}


def course_result(assessments):
    """Weighted result of one student in one course.

    assessments: dicts with category, weight, max_score and score (None = not graded yet).
    state: 'final' | 'provisional' | 'no_grades' (configured but nothing graded) |
           'not_configured' (only uncategorised assessments) | 'no_assessments'.
    """
    structure = grading_structure(assessments)
    counted = [a for a in assessments if counts_toward_grade(a)]
    graded = [a for a in counted if a.get('score') is not None]
    earned = sum((contribution(a['score'], a['max_score'], a['weight']) for a in graded), ZERO)
    graded_weight = sum((dec(a['weight']) for a in graded), ZERO)
    provisional = earned / graded_weight * HUNDRED if graded_weight > 0 else None
    final = earned if structure['complete'] and counted and len(graded) == len(counted) else None
    if final is not None:
        state = 'final'
    elif provisional is not None:
        state = 'provisional'
    elif counted:
        state = 'no_grades'
    elif assessments:
        state = 'not_configured'
    else:
        state = 'no_assessments'
    percent = final if final is not None else provisional
    prefinal = sum((contribution(a['score'], a['max_score'], a['weight']) for a in graded if a.get('category') == 'prefinal'), ZERO)
    return {'structure': structure, 'final_grade': final, 'provisional': provisional if final is None else None,
            'percent': percent, 'earned': earned if graded else None, 'graded_weight': graded_weight,
            'counted': len(counted), 'graded_counted': len(graded), 'state': state,
            'letter': letter_grade(final, prefinal), 'passed': passed(final), 'low_grade': is_low_grade(percent)}


def letter_grade(pct, prefinal_points=None):
    return gpa_rules.letter_for(dec(pct), prefinal_points)


def passed(pct):
    p = dec(pct)
    return None if p is None else p >= PASS_THRESHOLD


def attendance_pct(present, absent):
    total = (present or 0) + (absent or 0)
    if total == 0:
        return None
    return Decimal(present or 0) / Decimal(total) * HUNDRED


def is_low_grade(avg):
    a = dec(avg)
    return a is not None and a < LOW_GRADE_THRESHOLD


def is_low_attendance(pct):
    p = dec(pct)
    return p is not None and p < LOW_ATTENDANCE_THRESHOLD


def fmt_pct(value):
    """59.987 → '59.99%', 80 → '80%', None → 'N/A'."""
    v = dec(value)
    if v is None:
        return _('N/A')
    text = format(v.quantize(Decimal('0.01')), 'f')
    if '.' in text:
        text = text.rstrip('0').rstrip('.')
    return text + '%'


def count_statuses(statuses):
    out = {s: 0 for s in ATTENDANCE_STATUSES}
    for s in statuses:
        if s in out:
            out[s] += 1
    return out


def epoch_to_date(ts):
    try:
        return datetime.fromtimestamp(int(ts)).date()
    except (TypeError, ValueError, OverflowError, OSError):
        return None


# ---------------------------------------------------------------- read queries
OFFERING_COLUMNS = '''o.id, o.status, o.group_id, o.group_code_snapshot, o.semester_id, o.teacher_id, o.subject_id,
    sub.code, sub.name, sub.archived_at, sub.credits subject_credits, o.credits_frozen, s.label, s.status semester_status, s.start_date, s.end_date, s.is_current,
    t.full_name teacher_name'''
OFFERING_FROM = '''FROM course_offerings o JOIN subjects sub ON sub.id=o.subject_id
    JOIN semesters s ON s.id=o.semester_id LEFT JOIN users t ON t.id=o.teacher_id'''

def enrolled_sql(student, o='o'):
    """SQL condition: the student (an SQL expression such as 'u.id' or '%(sid)s') is currently on the roster of
    offering alias `o`.

    Roster rule (the single definition used by gradebook, attendance, student, parent, admin views and reports):
      * an active individual enrollment (course_enrollments) in this offering, or
      * current membership of the offering's academic group (the default bulk roster), unless the student has an
        active individual enrollment in another offering of the same subject in the same semester (they were placed
        in another group's section for that one subject).
    """
    return ("(EXISTS (SELECT 1 FROM course_enrollments e WHERE e.offering_id={o}.id AND e.student_id={s} "
            "AND e.status='active') "
            "OR (EXISTS (SELECT 1 FROM group_memberships m WHERE m.student_id={s} AND m.group_id={o}.group_id "
            "AND m.until_at IS NULL) "
            "AND NOT EXISTS (SELECT 1 FROM course_enrollments e WHERE e.student_id={s} AND e.status='active' "
            "AND e.subject_id={o}.subject_id AND e.semester_id={o}.semester_id AND e.offering_id<>{o}.id)))"
            ).format(o=o, s=student)


def roster_count_sql(o='o'):
    """SQL expression: number of active (not blocked) students currently on the roster of offering alias `o`."""
    return "(SELECT COUNT(*) FROM users ru WHERE ru.role='student' AND NOT ru.blocked AND %s)" % enrolled_sql('ru.id', o)


def offering_roster(c, offering_id):
    """Current roster of one offering: active students, how they are enrolled (enrollment_id is set for an individual
    enrollment) and their own academic group, which can differ from the section's group."""
    return c.execute('''SELECT u.id, u.email, u.full_name,
            (SELECT e.id FROM course_enrollments e WHERE e.offering_id=o.id AND e.student_id=u.id
               AND e.status='active') enrollment_id,
            (SELECT e.source FROM course_enrollments e WHERE e.offering_id=o.id AND e.student_id=u.id
               AND e.status='active') enrollment_source,
            (SELECT g.group_code FROM group_memberships m JOIN academic_groups g ON g.id=m.group_id
               WHERE m.student_id=u.id AND m.until_at IS NULL) home_group
        FROM course_offerings o JOIN users u ON u.role='student' AND NOT u.blocked
        WHERE o.id=%(oid)s AND ''' + enrolled_sql('u.id') + ' ORDER BY u.full_name, u.id',
                     {'oid': offering_id}).fetchall()


def on_roster(c, offering_id, student_id):
    return c.execute("SELECT 1 FROM course_offerings o JOIN users u ON u.id=%(sid)s AND u.role='student' "
                     "AND NOT u.blocked WHERE o.id=%(oid)s AND " + enrolled_sql('%(sid)s'),
                     {'oid': offering_id, 'sid': student_id}).fetchone() is not None


# A student "takes" a course offering when they are currently on its roster (active course; see enrolled_sql) or have
# any grade or attendance record in it (history survives transfers, enrollment changes, archived courses, deleted groups).
STUDENT_OFFERING_RULE = '''(
    (o.status='active' AND sub.archived_at IS NULL AND ''' + enrolled_sql('%(sid)s') + ''')
    OR EXISTS (SELECT 1 FROM grades g JOIN assessments a ON a.id=g.assessment_id
        WHERE a.offering_id=o.id AND g.student_id=%(sid)s)
    OR EXISTS (SELECT 1 FROM attendance_records r JOIN attendance_sessions ss ON ss.id=r.session_id
        WHERE ss.offering_id=o.id AND r.student_id=%(sid)s))'''


def current_semester(c):
    return c.execute('SELECT * FROM semesters WHERE is_current LIMIT 1').fetchone()


def student_semesters(c, sid):
    return c.execute('SELECT DISTINCT s.* FROM course_offerings o JOIN subjects sub ON sub.id=o.subject_id '
                     'JOIN semesters s ON s.id=o.semester_id WHERE ' + STUDENT_OFFERING_RULE +
                     ' ORDER BY s.start_date DESC, s.id DESC', {'sid': sid}).fetchall()


def pick_semester(c, semesters, requested=0):
    """Requested semester if it is in the list; else the current semester; else the most recent one."""
    ids = {s['id']: s for s in semesters}
    if requested and requested in ids:
        return ids[requested]
    cur = current_semester(c)
    if cur and cur['id'] in ids:
        return ids[cur['id']]
    return semesters[0] if semesters else None


def student_offerings(c, sid, semester_id=None, teacher_id=None, group_id=None):
    sql = 'SELECT ' + OFFERING_COLUMNS + ' ' + OFFERING_FROM + ' WHERE ' + STUDENT_OFFERING_RULE
    params = {'sid': sid}
    if semester_id:
        sql += ' AND o.semester_id=%(sem)s'
        params['sem'] = semester_id
    if teacher_id:
        sql += ' AND o.teacher_id=%(tid)s'
        params['tid'] = teacher_id
    if group_id:
        sql += ' AND o.group_id=%(gid)s'
        params['gid'] = group_id
    return c.execute(sql + ' ORDER BY sub.code, o.id', params).fetchall()


def course_record(offering, assessments, lessons):
    """Summary of one student in one course. assessments: rows with category/weight/max_score/score; lessons: rows with status."""
    items = []
    for a in assessments:
        graded = a['score'] is not None
        items.append({**a, 'pct': assessment_pct(a['score'], a['max_score']) if graded else None, 'graded': graded,
                      'counted': counts_toward_grade(a),
                      'contribution': contribution(a['score'], a['max_score'], a['weight']) if graded else None,
                      'date': epoch_to_date(a.get('graded_at'))})
    result = course_result(assessments)
    counts = count_statuses(l['status'] for l in lessons)
    att = attendance_pct(counts['present'], counts['absent'])
    # 'average' is the course percentage used everywhere (final grade when it exists, else provisional).
    import absence
    # Absence and outcome are filled in by build_record (they need the schedule); the default is "no schedule".
    return dict(result, offering=offering, assessments=items, graded=sum(1 for i in items if i['graded']),
                total=len(items), average=result['percent'], lessons=lessons, att=counts, attendance=att,
                low_attendance=False, retake_of=None,
                absence=absence.finish({'state': 'not_set', 'total': 0, 'missed': 0, 'planned': None, 'ratio': None, 'retake': False}),
                outcome={'key': 'in_progress', 'recorded': False, 'credits': None, 'credits_earned': False, 'reason': None})


def build_record(c, sid, offerings, live=False):
    """Full academic record of one student for the given offerings (one query each for grades and attendance)."""
    ids = [o['id'] for o in offerings]
    grades, lessons = {}, {}
    if ids:
        for r in c.execute('''SELECT a.id, a.offering_id, a.title, a.kind, a.category, a.weight, a.description, a.max_score,
                g.id grade_id, g.score,
                g.created_at graded_at, g.updated_at,
                (SELECT COUNT(*) FROM grade_revisions rv WHERE rv.grade_id=g.id) revisions
                FROM assessments a LEFT JOIN grades g ON g.assessment_id=a.id AND g.student_id=%s
                WHERE a.offering_id=ANY(%s) AND a.max_score > 0
                ORDER BY (a.category IS NULL), (a.category='final'), a.id''', (sid, ids)).fetchall():
            grades.setdefault(r['offering_id'], []).append(r)
        for r in c.execute('''SELECT ss.offering_id, ss.lesson_date, ss.lesson_no, ss.topic, r.status, r.updated_at
                FROM attendance_records r JOIN attendance_sessions ss ON ss.id=r.session_id
                WHERE ss.offering_id=ANY(%s) AND r.student_id=%s
                ORDER BY ss.lesson_date, ss.lesson_no''', (ids, sid)).fetchall():
            lessons.setdefault(r['offering_id'], []).append(r)
    courses = [course_record(o, grades.get(o['id'], []), lessons.get(o['id'], [])) for o in offerings]
    import absence
    ab = absence.for_student(c, sid, ids, live) if ids else {}
    recorded, links = absence.outcome_info(c, sid, ids) if ids and not live else ({}, {})
    for cr in courses:
        oid = cr['offering']['id']
        a = ab.get(oid) or absence.finish({'state': 'not_set', 'total': 0, 'missed': 0, 'planned': None, 'ratio': None, 'retake': False})
        cr['absence'] = a
        # The single attendance warning is Retake required (more than 30 % absence). It replaces the old 80 % rule.
        cr['low_attendance'] = a['retake']
        r = recorded.get(oid)
        cr['outcome'] = ({'key': r['outcome'], 'recorded': True, 'credits': r['credits'], 'credits_earned': r['credits_earned'],
                          'reason': r.get('retake_reason') or ('absence' if r['outcome'] == 'retake' else None)}
                         if r else {'key': 'retake' if a['retake'] else 'in_progress', 'recorded': False,
                                    'credits': None, 'credits_earned': False, 'reason': 'absence' if a['retake'] else None})
        cr['retake_of'] = links.get(oid)
    return summarize(courses)


def summarize(courses):
    overall = mean(cr['average'] for cr in courses)
    all_final = bool(courses) and all(cr['state'] == 'final' for cr in courses)
    present = sum(cr['att']['present'] for cr in courses)
    absent = sum(cr['att']['absent'] for cr in courses)
    excused = sum(cr['att']['excused'] for cr in courses)
    att = attendance_pct(present, absent)
    ranked = sorted([cr for cr in courses if cr['average'] is not None], key=lambda cr: (-cr['average'], cr['offering']['code']))
    # Trend: every graded assessment that counts, with the running weighted (provisional) percentage.
    trend, earned, weight = [], ZERO, ZERO
    graded = sorted(((a['date'], a, cr) for cr in courses for a in cr['assessments']
                     if a['graded'] and a['counted'] and a['pct'] is not None),
                    key=lambda t: (t[0] or date.min, t[1]['id']))
    for d, a, cr in graded:
        earned += a['contribution']
        weight += dec(a['weight'])
        trend.append({'date': d, 'label': '%s %s' % (cr['offering']['code'], a['title']), 'pct': a['pct'],
                      'running': earned / weight * HUNDRED if weight > 0 else None})
    return {'courses': courses, 'average': overall, 'final': all_final,
            'letter': letter_grade(overall) if all_final else None, 'passed': passed(overall) if all_final else None,
            'attendance': att, 'att': {'present': present, 'absent': absent, 'excused': excused},
            'absence': __import__('absence').pool([cr['absence'] for cr in courses]),
            'subjects': len(courses), 'graded_subjects': len(ranked),
            # Best and weakest never overlap: up to two each, from the top and bottom halves.
            'best': ranked[:max(1, min(2, len(ranked) // 2))] if ranked else [],
            'weakest': list(reversed(ranked[-min(2, len(ranked) // 2):])) if len(ranked) >= 2 else [],
            'grade_alerts': [cr for cr in courses if cr['low_grade']],
            'attendance_alerts': [cr for cr in courses if cr['low_attendance']],
            # Recorded retakes (absence and/or grade) plus open-semester absence above 30 % (at risk).
            'retakes': [cr for cr in courses if cr['outcome']['key'] == 'retake'],
            'trend': trend}


def student_record(c, sid, semester_id=None, subject_id=0, teacher_id=None, group_id=None, live=False):
    offerings = student_offerings(c, sid, semester_id, teacher_id, group_id)
    if subject_id:
        offerings = [o for o in offerings if o['subject_id'] == subject_id]
    return build_record(c, sid, offerings, live)


# ---------------------------------------------------------------- groups (reports, comparison)
def group_offerings(c, group_id, semester_id=None, teacher_id=None):
    sql = 'SELECT ' + OFFERING_COLUMNS + ' ' + OFFERING_FROM + ' WHERE o.group_id=%(gid)s'
    params = {'gid': group_id}
    if semester_id:
        sql += ' AND o.semester_id=%(sem)s'
        params['sem'] = semester_id
    if teacher_id:
        sql += ' AND o.teacher_id=%(tid)s'
        params['tid'] = teacher_id
    return c.execute(sql + ' ORDER BY sub.code, o.id', params).fetchall()


def group_students(c, group_id, offering_ids):
    """Current members of the group, students individually enrolled in these offerings, and anyone with
    grades/attendance in them (e.g. transferred later)."""
    return c.execute('''SELECT DISTINCT u.id, u.full_name, u.email FROM users u WHERE u.role='student' AND (
            EXISTS (SELECT 1 FROM group_memberships m WHERE m.student_id=u.id AND m.group_id=%(gid)s AND m.until_at IS NULL)
            OR EXISTS (SELECT 1 FROM course_enrollments e WHERE e.student_id=u.id AND e.status='active'
                       AND e.offering_id=ANY(%(ids)s))
            OR EXISTS (SELECT 1 FROM grades g JOIN assessments a ON a.id=g.assessment_id
                       WHERE g.student_id=u.id AND a.offering_id=ANY(%(ids)s))
            OR EXISTS (SELECT 1 FROM attendance_records r JOIN attendance_sessions ss ON ss.id=r.session_id
                       WHERE r.student_id=u.id AND ss.offering_id=ANY(%(ids)s)))
        ORDER BY u.full_name, u.id''', {'gid': group_id, 'ids': offering_ids or [0]}).fetchall()


def group_summary(c, group_id, offerings):
    """Group average = mean of course averages; course average = mean of the students' course percentages in that course
    (final grade or provisional weighted percentage; students without graded work are skipped). Attendance = pooled Present / (Present + Absent) over all students."""
    ids = [o['id'] for o in offerings]
    students = group_students(c, group_id, ids)
    records = []
    for s in students:
        # Only the sections this student takes (a student moved to another group's section for one subject is not
        # counted with an empty course here).
        taken = {r['id'] for r in c.execute('SELECT o.id FROM course_offerings o JOIN subjects sub ON sub.id=o.subject_id '
                                            'WHERE o.id=ANY(%(ids)s) AND ' + STUDENT_OFFERING_RULE,
                                            {'ids': ids or [0], 'sid': s['id']}).fetchall()}
        records.append((s, build_record(c, s['id'], [o for o in offerings if o['id'] in taken])))
    course_avgs = []
    for o in offerings:
        avgs = [cr['average'] for _, rec in records for cr in rec['courses'] if cr['offering']['id'] == o['id']]
        course_avgs.append((o, mean(avgs)))
    present = sum(rec['att']['present'] for _, rec in records)
    absent = sum(rec['att']['absent'] for _, rec in records)
    avg = mean(a for _, a in course_avgs)
    return {'students': students, 'records': records, 'course_averages': course_avgs, 'average': avg,
            'absence': __import__('absence').pool([cr['absence'] for _, rec in records for cr in rec['courses']]),
            'retakes': sum(len(rec['retakes']) for _, rec in records),
            'attendance': attendance_pct(present, absent),
            'att': {'present': present, 'absent': absent,
                    'excused': sum(rec['att']['excused'] for _, rec in records)}}


def teacher_groups(c, teacher_id, semester_id=None):
    sql = '''SELECT o.group_id, MIN(o.group_code_snapshot) group_code, BOOL_OR(g.deleted_at IS NOT NULL) deleted,
             STRING_AGG(DISTINCT sub.code, ', ') subjects, COUNT(*) courses
             FROM course_offerings o JOIN subjects sub ON sub.id=o.subject_id
             LEFT JOIN academic_groups g ON g.id=o.group_id
             WHERE o.teacher_id=%s AND o.group_id IS NOT NULL'''
    params = [teacher_id]
    if semester_id:
        sql += ' AND o.semester_id=%s'
        params.append(semester_id)
    return c.execute(sql + ' GROUP BY o.group_id ORDER BY group_code', params).fetchall()


# ---------------------------------------------------------------- attendance (teacher)
def attendance_sessions(c, offering_id):
    return c.execute('''SELECT ss.*, COUNT(r.id) FILTER (WHERE r.status='present') present,
            COUNT(r.id) FILTER (WHERE r.status='absent') absent, COUNT(r.id) FILTER (WHERE r.status='excused') excused,
            u.full_name updated_by_name FROM attendance_sessions ss
            LEFT JOIN attendance_records r ON r.session_id=ss.id LEFT JOIN users u ON u.id=ss.updated_by
            WHERE ss.offering_id=%s GROUP BY ss.id, u.full_name ORDER BY ss.lesson_date DESC, ss.lesson_no DESC''',
                     (offering_id,)).fetchall()


def attendance_sheet(c, offering_id, lesson_date, lesson_no):
    ss = c.execute('SELECT * FROM attendance_sessions WHERE offering_id=%s AND lesson_date=%s AND lesson_no=%s',
                   (offering_id, lesson_date, lesson_no)).fetchone()
    records = {}
    if ss:
        for r in c.execute('''SELECT r.*, u.full_name, (SELECT COUNT(*) FROM attendance_revisions v WHERE v.record_id=r.id) changes
                FROM attendance_records r JOIN users u ON u.id=r.student_id WHERE r.session_id=%s''', (ss['id'],)).fetchall():
            records[r['student_id']] = r
    return ss, records
