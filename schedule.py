"""SmartTrack stage 2: weekly timetable, dated class sessions, schedules and attendance entry from a scheduled class.

Model
  * class_slots    weekly pattern of one course offering (weekday, time, room, type, teaching weeks).
  * class_sessions dated classes generated from the slots. Week n covers the 7 days from semester start + 7(n-1); the
                   teaching period is `teaching_weeks` weeks from the start date (final exams are separate).
                   A session can be cancelled or moved; its id never changes, so attendance stays attached.
  * attendance_sessions.class_session_id links the attendance sheet (and its records and correction history) to the
    class. Attendance recorded before scheduling existed has no link and is left exactly as it was.
Rules
  * Conflicts (same teacher, same room, or a student who is on both rosters) are checked on the dated sessions whenever the
    timetable changes or a student is enrolled / withdrawn individually. The roster is the shared Stage 1 rule
    (performance.enrolled_sql). The error lists the overlapping classes.
  * Nothing is deleted or moved that has recorded attendance; such sessions are kept as recorded.
  * Students are "not marked" until the assigned teacher saves attendance. Future classes cannot be marked.
"""
import i18n
from i18n import gettext as _, ngettext as _n, pgettext as _c, N_
import re
from datetime import date, datetime, timedelta, timezone
from urllib.parse import urlencode

from fastapi import HTTPException, Request

import performance as perf
from academic import FormError, OFFERING_SQL, writable_reason

try:
    from psycopg.errors import UniqueViolation
except ImportError:  # Unit-test fallback when psycopg is unavailable
    class UniqueViolation(Exception):
        pass

WEEKDAYS = ['Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday']
SHORT_DAYS = [d[:3] for d in WEEKDAYS]
CLASS_TYPES = {'lecture': N_('Lecture'), 'practice': N_('Practice'), 'lab': N_('Lab'), 'seminar': N_('Seminar')}   # shown via class_type_label
PATTERNS = {'all': N_('Every week'), 'odd': N_('Odd weeks'), 'even': N_('Even weeks')}   # translated where shown
MIN_MINUTES, MAX_MINUTES = 15, 360
_UNSET = object()


# ---------------------------------------------------------------------------
# Pure rules (no database)
# ---------------------------------------------------------------------------
def parse_time(text, label='time'):
    try:
        return datetime.strptime((text or '').strip(), '%H:%M').time()
    except ValueError:
        raise ValueError(_('Enter the {field} as HH:MM (for example 09:00).', field=_(label)))


def minutes_of(t):
    return t.hour * 60 + t.minute


def fmt_t(t):
    return t.strftime('%H:%M')


def fmt_day(d, lang=None):
    """'Mon 01 Sep 2025' in English, 'пн 1 сен 2025' in Russian. Audit records pass lang='en'."""
    return i18n.format_date(d, '%a %d %b %Y', lang=lang)


def times_overlap(a_start, a_end, b_start, b_end):
    """Classes that merely touch (one ends at 10:30, the next starts at 10:30) do not overlap."""
    return a_start < b_end and b_start < a_end


def slot_weeks(week_from, week_to, pattern):
    return [w for w in range(week_from, week_to + 1) if pattern == 'all' or (pattern == 'odd') == (w % 2 == 1)]


def week_date(start, weekday, week_no):
    """Date of `weekday` (Mon=0) inside teaching week `week_no`, where week 1 starts on the semester start date."""
    return start + timedelta(days=7 * (week_no - 1) + (weekday - start.weekday()) % 7)


def week_of(start, d):
    return (d - start).days // 7 + 1


ALMATY = timezone(timedelta(hours=5))   # Asia/Almaty (UTC+5, no daylight saving)


def almaty_now():
    """Current local time in Almaty: the timetable's week, today's column and the ongoing class follow it."""
    return datetime.now(ALMATY)


def monday_of(d):
    return d - timedelta(days=d.weekday())


def norm_room(room):
    return re.sub(r'\s+', ' ', (room or '').strip()).casefold()


def _int(text, label):
    try:
        return int(str(text).strip())
    except ValueError:
        raise ValueError(_('{field} must be a whole number.', field=_(label)))


def validate_slot(weekday, start_time, end_time, room, class_type, week_from, week_to, pattern, total_weeks):
    """Validate the slot form. Returns a clean dict or raises ValueError with a readable message."""
    wd = _int(weekday, N_('Weekday'))
    if not 0 <= wd <= 6:
        raise ValueError(_('Choose a weekday.'))
    start, end = parse_time(start_time, N_('start time')), parse_time(end_time, N_('end time'))
    length = minutes_of(end) - minutes_of(start)
    if length <= 0:
        raise ValueError(_('The class must end after it starts.'))
    if not MIN_MINUTES <= length <= MAX_MINUTES:
        raise ValueError(_('A class lasts {min} minutes to {max} hours.', min=MIN_MINUTES, max=MAX_MINUTES // 60))
    room = re.sub(r'\s+', ' ', (room or '').strip())
    if not 1 <= len(room) <= 40:
        raise ValueError(_('Enter the room (up to 40 characters), for example A-101 or Online.'))
    if class_type not in CLASS_TYPES:
        raise ValueError(_('Choose a class type: lecture, practice, lab or seminar.'))
    if pattern not in PATTERNS:
        raise ValueError(_('Choose every week, odd weeks or even weeks.'))
    wf, wt = _int(week_from, N_('First week')), _int(week_to, N_('Last week'))
    if not total_weeks:
        raise ValueError(_('Set the number of teaching weeks of the semester first (Semesters → Edit).'))
    if not 1 <= wf <= wt <= total_weeks:
        raise ValueError(_('Weeks must be between 1 and {n}, and the first week cannot be after the last.', n=total_weeks))
    if not slot_weeks(wf, wt, pattern):
        message = (N_('No odd week lies between week {first} and week {last}.') if pattern == 'odd'
                   else N_('No even week lies between week {first} and week {last}.'))
        raise ValueError(_(message, first=wf, last=wt))
    return {'weekday': wd, 'start': start, 'end': end, 'room': room, 'class_type': class_type, 'week_from': wf,
            'week_to': wt, 'pattern': pattern}


def offering_label(o):
    return '%s · %s' % (o.get('subject_code') or o.get('code'), o['group_code_snapshot'])


def describe_conflicts(conflicts, limit=4):
    """One readable sentence per distinct clash; repeating weekly clashes are summarised ("and 14 more weeks")."""
    groups = {}
    for cf in conflicts:
        o = cf['other']
        key = (cf['kind'], o['offering_id'], o['start_time'], o['end_time'], cf['start'], cf['end'], cf['date'].weekday(),
               tuple(cf.get('names', ())), o['room'] if cf['kind'] == 'room' else '')
        groups.setdefault(key, []).append(cf)
    lines = []
    for items in groups.values():
        first, o = items[0], items[0]['other']
        names = first.get('names', ())
        kind = first['kind']
        if kind == 'teacher':
            why = _('same teacher {name}', name=o['teacher_name'] or '')
        elif kind == 'room':
            why = _('same room {room}', room=o['room'])
        elif kind == 'student':
            why = _n('shared student {names}', 'shared students {names}', len(names),
                     names=', '.join(names[:3]) + (' …' if len(names) > 3 else ''))
        else:
            why = _('two classes of the same course at the same time')
        more = ' ' + _n('and {n} more week', 'and {n} more weeks', len(items) - 1) if len(items) > 1 else ''
        lines.append(_('{course} {day} {start}–{end} overlaps {other} {other_start}–{other_end}, room {room} ({why})',
                       course=first['label'], day=fmt_day(first['date']), start=fmt_t(first['start']), end=fmt_t(first['end']),
                       other='%s · %s' % (o['code'], o['group_code_snapshot']), other_start=fmt_t(o['start_time']),
                       other_end=fmt_t(o['end_time']), room=o['room'], why=why) + more)
    text = '; '.join(lines[:limit])
    if len(lines) > limit:
        text += '; ' + _n('and {n} more clash', 'and {n} more clashes', len(lines) - limit)
    return text


# ---------------------------------------------------------------------------
# Database helpers
# ---------------------------------------------------------------------------
SESSION_COLS = '''cs.id, cs.offering_id, cs.slot_id, cs.week_no, cs.session_date, cs.start_time, cs.end_time, cs.room,
    cs.class_type, cs.status, cs.moved, o.teacher_id, o.group_code_snapshot, sub.code, sub.name subject_name,
    t.full_name teacher_name'''
SESSION_FROM = '''
    FROM class_sessions cs JOIN course_offerings o ON o.id=cs.offering_id JOIN subjects sub ON sub.id=o.subject_id
    LEFT JOIN users t ON t.id=o.teacher_id'''
SESSION_ROWS = 'SELECT ' + SESSION_COLS + SESSION_FROM


def schedule_reason(o):
    """Why the timetable of an offering cannot be changed, or None. A draft semester can be prepared."""
    if o['semester_status'] == 'closed':
        return N_('The semester is closed. Its schedule is read-only.')
    if o['status'] != 'active':
        return N_('This course is archived. Its schedule is read-only.')
    if o['archived_at'] is not None:
        return N_('The subject is archived. Its schedule is read-only.')
    if o['group_id'] is None or o['group_deleted_at'] is not None:
        return N_('The group of this course was deleted. Its schedule is read-only.')
    return None


def lock_semester(c, semester_id):
    """Serialise timetable edits and enrollments of one semester, so two admins cannot create a clash together."""
    c.execute('SELECT 1 FROM semesters WHERE id=%s FOR UPDATE', (semester_id,))


def _others(c, semester_id, lo, hi, exclude_ids):
    return c.execute(SESSION_ROWS + ''' WHERE cs.status='scheduled' AND o.status='active' AND o.semester_id=%(sem)s
        AND cs.session_date BETWEEN %(lo)s AND %(hi)s AND NOT (cs.id = ANY(%(ex)s))''',
                     {'sem': semester_id, 'lo': lo, 'hi': hi, 'ex': exclude_ids}).fetchall()


def _names(c, conflicts):
    ids = {i for cf in conflicts for i in cf.get('student_ids', ())}
    names = {r['id']: r['full_name'] for r in c.execute('SELECT id,full_name FROM users WHERE id=ANY(%s)',
                                                        (list(ids) or [0],)).fetchall()}
    for cf in conflicts:
        if 'student_ids' in cf:
            cf['names'] = sorted(names.get(i, '?') for i in cf['student_ids'])
    return conflicts


def find_conflicts(c, offering, cands, exclude_ids=(), teacher=_UNSET, kinds=None):
    """Clashes of proposed classes of `offering` with the scheduled classes of other courses.

    cands: dicts with date, start, end, room (the proposed classes). exclude_ids: class_sessions that the change replaces.
    teacher: override of the course's teacher (teacher replacement). kinds: restrict to some of teacher/room/student."""
    if not cands:
        return []
    teacher_id = offering['teacher_id'] if teacher is _UNSET else teacher
    label = offering_label(offering)
    others = _others(c, offering['semester_id'], min(cd['date'] for cd in cands), max(cd['date'] for cd in cands),
                     list(exclude_ids) or [0])
    by_date = {}
    for r in others:
        by_date.setdefault(r['session_date'], []).append(r)
    rosters = {}

    def roster(oid):
        if oid not in rosters:
            rosters[oid] = {r['id'] for r in perf.offering_roster(c, oid)}
        return rosters[oid]

    mine = roster(offering['id'])
    out = []
    for cd in sorted(cands, key=lambda x: (x['date'], x['start'])):
        base = {'date': cd['date'], 'start': cd['start'], 'end': cd['end'], 'label': label}
        for r in by_date.get(cd['date'], []):
            if not times_overlap(cd['start'], cd['end'], r['start_time'], r['end_time']):
                continue
            if r['offering_id'] == offering['id']:
                if not kinds or 'same_course' in kinds:
                    out.append(dict(base, kind='same_course', other=r))
                continue
            if teacher_id and r['teacher_id'] == teacher_id and (not kinds or 'teacher' in kinds):
                out.append(dict(base, kind='teacher', other=r))
            if norm_room(cd.get('room')) and norm_room(cd['room']) == norm_room(r['room']) and (not kinds or 'room' in kinds):
                out.append(dict(base, kind='room', other=r))
            shared = mine & roster(r['offering_id'])
            if shared and (not kinds or 'student' in kinds):
                out.append(dict(base, kind='student', other=r, student_ids=sorted(shared)))
    return _names(c, out)


def student_conflicts(c, student_id, offering_id):
    """Clashes between the classes of `offering_id` and the other classes this student takes in the same semester.

    A student takes one section per subject, so the student's other sections of the same subject (the one they are leaving
    or returning from) are not counted."""
    o = c.execute(OFFERING_SQL, (offering_id,)).fetchone()
    if not o:
        return []
    lock_semester(c, o['semester_id'])
    mine = c.execute(SESSION_ROWS + " WHERE cs.status='scheduled' AND cs.offering_id=%s", (offering_id,)).fetchall()
    if not mine:
        return []
    others = c.execute(SESSION_ROWS + ''' JOIN semesters sm ON sm.id=o.semester_id
        WHERE cs.status='scheduled' AND o.status='active' AND o.semester_id=%(sem)s AND o.id<>%(oid)s
        AND o.subject_id<>%(subj)s AND sub.archived_at IS NULL AND ''' + perf.enrolled_sql('%(sid)s'),
                       {'sem': o['semester_id'], 'oid': offering_id, 'subj': o['subject_id'], 'sid': student_id}).fetchall()
    by_date = {}
    for r in others:
        by_date.setdefault(r['session_date'], []).append(r)
    label = offering_label(o)
    out = []
    for m in mine:
        for r in by_date.get(m['session_date'], []):
            if times_overlap(m['start_time'], m['end_time'], r['start_time'], r['end_time']):
                out.append({'kind': 'student', 'date': m['session_date'], 'start': m['start_time'], 'end': m['end_time'],
                            'label': label, 'other': r, 'student_ids': [student_id]})
    return _names(c, out)


def withdraw_conflicts(c, student_id, offering):
    """Clashes the student would have after returning to their own group's section of the same subject."""
    home = c.execute('''SELECT o2.id FROM course_offerings o2 JOIN group_memberships m ON m.group_id=o2.group_id
        AND m.student_id=%s AND m.until_at IS NULL WHERE o2.subject_id=%s AND o2.semester_id=%s AND o2.status='active'
        AND o2.id<>%s LIMIT 1''', (student_id, offering['subject_id'], offering['semester_id'], offering['id'])).fetchone()
    return student_conflicts(c, student_id, home['id']) if home else []


def teacher_conflicts(c, offering_id, teacher_id):
    """Clashes if `teacher_id` took over the classes of this course."""
    o = c.execute(OFFERING_SQL, (offering_id,)).fetchone()
    mine = c.execute("SELECT * FROM class_sessions WHERE offering_id=%s AND status='scheduled'", (offering_id,)).fetchall()
    cands = [{'date': r['session_date'], 'start': r['start_time'], 'end': r['end_time'], 'room': r['room']} for r in mine]
    lock_semester(c, o['semester_id'])
    return find_conflicts(c, o, cands, exclude_ids=[r['id'] for r in mine], teacher=teacher_id, kinds={'teacher'})


# ---------------------------------------------------------------------------
# Generating sessions from slots
# ---------------------------------------------------------------------------
def _desired(sem, slot):
    weeks = sem['teaching_weeks'] or 0
    if slot['status'] != 'active':
        return {}
    return {w: week_date(sem['start_date'], slot['weekday'], w)
            for w in slot_weeks(slot['week_from'], slot['week_to'], slot['week_pattern']) if w <= weeks}


def _existing(c, slot_id):
    return {r['week_no']: r for r in c.execute('''SELECT cs.*, EXISTS (SELECT 1 FROM attendance_sessions a
            WHERE a.class_session_id=cs.id) has_att FROM class_sessions cs WHERE cs.slot_id=%s FOR UPDATE OF cs''',
                                               (slot_id,)).fetchall()}


def _frozen(row):
    """A class that a timetable edit must not touch: attendance recorded, or moved by an administrator."""
    return row['has_att'] or row['moved']


def plan_candidates(sem, slot, existing):
    """Proposed placements that an edit of `slot` would create or change (frozen and cancelled classes are left alone)."""
    out, ids = [], []
    for w, d in _desired(sem, slot).items():
        row = existing.get(w)
        if row is not None and (_frozen(row) or row['status'] == 'cancelled'):
            continue
        out.append({'date': d, 'start': slot['start_time'], 'end': slot['end_time'], 'room': slot['room'], 'week_no': w})
        if row is not None:
            ids.append(row['id'])
    return out, ids


def sync_slot(c, slot, sem, uid, t):
    """Make the dated classes of one slot match the slot. Idempotent: a second call changes nothing.

    Returns counts: created, updated, removed, kept (classes with recorded attendance or moved by an admin that
    were deliberately left as they are)."""
    stats = {'created': 0, 'updated': 0, 'removed': 0, 'kept': 0}
    desired = _desired(sem, slot)
    existing = _existing(c, slot['id'])
    for w, d in desired.items():
        row = existing.get(w)
        if row is None:
            made = c.execute('''INSERT INTO class_sessions(offering_id,slot_id,week_no,session_date,start_time,end_time,room,
                    class_type,created_at,updated_by,updated_at) VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                ON CONFLICT (slot_id, week_no) WHERE slot_id IS NOT NULL DO NOTHING RETURNING id''',
                             (slot['offering_id'], slot['id'], w, d, slot['start_time'], slot['end_time'], slot['room'],
                              slot['class_type'], t, uid, t)).fetchone()
            stats['created'] += 1 if made else 0
            continue
        same = (row['session_date'], row['start_time'], row['end_time'], row['room'], row['class_type']) == (
            d, slot['start_time'], slot['end_time'], slot['room'], slot['class_type'])
        if _frozen(row):
            stats['kept'] += 0 if same else 1
            continue
        if not same:
            c.execute('''UPDATE class_sessions SET session_date=%s,start_time=%s,end_time=%s,room=%s,class_type=%s,
                updated_by=%s,updated_at=%s WHERE id=%s''', (d, slot['start_time'], slot['end_time'], slot['room'],
                                                             slot['class_type'], uid, t, row['id']))
            stats['updated'] += 1
    for w, row in existing.items():
        if w in desired:
            continue
        if row['has_att']:
            stats['kept'] += 1
        else:
            c.execute('DELETE FROM class_sessions WHERE id=%s', (row['id'],))
            stats['removed'] += 1
    return stats


def resync_semester(c, semester_id, uid, t):
    """After the semester dates changed: move every generated class to its new date (classes with attendance stay)."""
    sem = c.execute('SELECT * FROM semesters WHERE id=%s', (semester_id,)).fetchone()
    slots = c.execute('''SELECT sl.* FROM class_slots sl JOIN course_offerings o ON o.id=sl.offering_id
        WHERE o.semester_id=%s AND sl.status='active' ''', (semester_id,)).fetchall()
    total = {'created': 0, 'updated': 0, 'removed': 0, 'kept': 0}
    for slot in slots:
        for k, v in sync_slot(c, slot, sem, uid, t).items():
            total[k] += v
    return total


def free_lesson_no(c, offering_id, d, own_id=0):
    used = {r['lesson_no'] for r in c.execute('SELECT lesson_no FROM attendance_sessions WHERE offering_id=%s '
                                              'AND lesson_date=%s AND id<>%s', (offering_id, d, own_id)).fetchall()}
    return next((n for n in range(1, 9) if n not in used), None)


# ---------------------------------------------------------------------------
# Schedules for students and teachers
# ---------------------------------------------------------------------------
def _week_items(c, u, a, b):
    params = {'uid': u['id'], 'a': a, 'b': b}
    if u['role'] == 'teacher':
        extra = ('''(SELECT COUNT(*) FROM attendance_records r JOIN attendance_sessions x ON x.id=r.session_id
              WHERE x.class_session_id=cs.id) marked, ''' + perf.roster_count_sql() + ''' roster, NULL my_status''')
        where = 'o.teacher_id=%(uid)s'
    else:
        extra = ('''0 marked, 0 roster, (SELECT r.status FROM attendance_records r JOIN attendance_sessions x ON x.id=r.session_id
              WHERE x.class_session_id=cs.id AND r.student_id=%(uid)s) my_status''')
        where = ("sub.archived_at IS NULL AND sm.status<>'draft' AND " + perf.enrolled_sql('%(uid)s'))
    return c.execute('SELECT ' + SESSION_COLS + ''', cs.cancel_reason, cs.original_date, cs.original_start, cs.original_end,
        sm.status semester_status, ''' + extra + SESSION_FROM + ''' JOIN semesters sm ON sm.id=o.semester_id
        WHERE cs.session_date BETWEEN %(a)s AND %(b)s AND o.status='active' AND ''' + where
                     + ' ORDER BY cs.session_date, cs.start_time, sub.code', params).fetchall()


def schedule_for(c, u, week=None, today=None):
    """Today's classes and one week (Monday–Sunday) of classes for a teacher or student."""
    today = today or date.today()
    start = monday_of(week or today)
    items = _week_items(c, u, start, start + timedelta(days=6))
    days = []
    for i in range(7):
        d = start + timedelta(days=i)
        days.append({'date': d, 'label': fmt_day(d), 'is_today': d == today,
                     'items': [dict(x, future=d > today) for x in items if x['session_date'] == d]})
    return {'week_start': start, 'week_end': start + timedelta(days=6), 'days': days, 'today': today,
            'today_items': [dict(x, future=False) for x in _week_items(c, u, today, today)],
            'prev': start - timedelta(days=7), 'next': start + timedelta(days=7), 'is_current_week': start == monday_of(today)}


# ---------------------------------------------------------------------------
# Semester timetable (Schedule page): each recurring class once, grouped by weekday
# ---------------------------------------------------------------------------
def _scope(u, student_id=None):
    """SQL condition and params limiting offerings to what the viewer may see."""
    if u['role'] == 'admin':
        return 'TRUE', {}
    if u['role'] == 'teacher':
        return 'o.teacher_id=%(uid)s', {'uid': u['id']}
    sid = student_id if u['role'] == 'parent' else u['id']
    return 'sub.archived_at IS NULL AND ' + perf.enrolled_sql('%(uid)s'), {'uid': sid}


def timetable_semesters(c, u, student_id=None):
    """Semesters in which the viewer has scheduled courses (not drafts), newest first; admins see every semester."""
    if u['role'] == 'admin':
        return c.execute("SELECT * FROM semesters ORDER BY (status='closed'), start_date DESC, id DESC").fetchall()
    where, params = _scope(u, student_id)
    return c.execute('SELECT DISTINCT s.* FROM course_offerings o JOIN subjects sub ON sub.id=o.subject_id '
                     "JOIN semesters s ON s.id=o.semester_id WHERE o.status='active' AND s.status<>'draft' AND " + where +
                     ' ORDER BY s.start_date DESC, s.id DESC', params).fetchall()


def semester_timetable(c, u, semester_id, student_id=None, today=None):
    """Regular weekly classes of one semester (one row per active weekly slot), the date-specific changes (cancelled or
    moved classes, with their actual dates) and, for teachers, every dated class of each slot for attendance."""
    today = today or date.today()
    where, params = _scope(u, student_id)
    params = dict(params, sem=semester_id)
    slots = c.execute('''SELECT sl.id, sl.offering_id, sl.weekday, sl.start_time, sl.end_time, sl.room, sl.class_type,
            sl.week_from, sl.week_to, sl.week_pattern, sub.code, sub.name subject_name, o.group_code_snapshot,
            t.full_name teacher_name
        FROM class_slots sl JOIN course_offerings o ON o.id=sl.offering_id JOIN subjects sub ON sub.id=o.subject_id
        LEFT JOIN users t ON t.id=o.teacher_id
        WHERE sl.status='active' AND o.status='active' AND o.semester_id=%(sem)s AND ''' + where +
                      ' ORDER BY sl.weekday, sl.start_time, sub.code, o.group_code_snapshot', params).fetchall()
    marked = (''', (SELECT COUNT(*) FROM attendance_records r JOIN attendance_sessions x ON x.id=r.session_id
              WHERE x.class_session_id=cs.id) marked, ''' + perf.roster_count_sql() + ' roster, NULL my_status') if u['role'] == 'teacher' \
        else ', 0 marked, 0 roster, NULL my_status' if u['role'] == 'admin' \
        else (''', 0 marked, 0 roster, (SELECT r.status FROM attendance_records r JOIN attendance_sessions x ON x.id=r.session_id
              WHERE x.class_session_id=cs.id AND r.student_id=%(uid)s) my_status''')
    sessions = c.execute('SELECT ' + SESSION_COLS + ''', cs.cancel_reason, cs.original_date, cs.original_start, cs.original_end'''
                         + marked + SESSION_FROM + ''' WHERE o.semester_id=%(sem)s AND o.status='active' AND ''' + where +
                         ' ORDER BY cs.session_date, cs.start_time, sub.code', params).fetchall()
    sessions = [dict(x, future=x['session_date'] > today, is_today=x['session_date'] == today) for x in sessions]
    changes = [x for x in sessions if x['status'] == 'cancelled' or x['original_date'] is not None]
    by_slot = {}
    for x in sessions:
        by_slot.setdefault(x['slot_id'], []).append(x)
    active = {sl['id'] for sl in slots}
    days = []
    for i, name in enumerate(WEEKDAYS):
        items = [dict(sl, dated=by_slot.get(sl['id'], []) if u['role'] == 'teacher' else [])
                 for sl in slots if sl['weekday'] == i]
        if items:
            days.append({'weekday': i, 'name': name, 'items': items})
    other = [x for x in sessions if x['slot_id'] not in active] if u['role'] == 'teacher' else []
    return {'days': days, 'changes': changes, 'other': other, 'slots': len(slots), 'today': today,
            'today_items': [x for x in sessions if x['is_today']]}


# ---------------------------------------------------------------------------
# Weekly timetable grid (Schedule page): the actual dated classes of one week, placed by their real times
# ---------------------------------------------------------------------------
GRID_COLORS = 6


def _lanes(items):
    """Side-by-side lanes for overlapping classes of one day: each item gets `lane` and `lanes` (cluster width)."""
    items = sorted(items, key=lambda x: (x['start_min'], x['end_min']))
    cluster, ends, cluster_end = [], [], -1

    def close():
        for it in cluster:
            it['lanes'] = len(ends)
    for it in items:
        if cluster and it['start_min'] >= cluster_end:
            close()
            cluster, ends = [], []
        lane = next((i for i, e in enumerate(ends) if e <= it['start_min']), None)
        if lane is None:
            lane = len(ends)
            ends.append(it['end_min'])
        else:
            ends[lane] = it['end_min']
        it['lane'] = lane
        cluster.append(it)
        cluster_end = max(cluster_end, it['end_min'])
    close()
    return items


def default_week(sem, today):
    """Monday of the week to open: this week inside the semester, else its first (or last) week."""
    if sem is None:
        return monday_of(today)
    if today < sem['start_date']:
        return monday_of(sem['start_date'])
    if sem['end_date'] and today > sem['end_date']:
        return monday_of(sem['end_date'])
    return monday_of(today)


def parse_day(text):
    try:
        return date.fromisoformat(text) if text else None
    except ValueError:
        return None


def week_grid(c, u, sem, week=None, student_id=None, group_id=0, teacher_id=0, day=None, today=None, now_time=None):
    """One week (Monday first) of the real dated classes of semester `sem` that the viewer may see, laid out for a
    time grid. Cancelled and moved classes appear where they actually are. Nothing is generated or stored here."""
    now = almaty_now()
    today = today or now.date()
    now_time = now_time or now.time().replace(tzinfo=None)
    sem_end = sem['end_date'] or (sem['start_date'] + timedelta(days=7 * (sem.get('teaching_weeks') or 1)))
    in_sem = lambda m: m <= sem_end and m + timedelta(days=6) >= sem['start_date']
    start = monday_of(week) if week else default_week(sem, today)
    if not in_sem(start):
        start = default_week(sem, today)
    where, params = _scope(u, student_id)
    params = dict(params, sem=sem['id'], a=start, b=start + timedelta(days=6))
    if u['role'] == 'admin':
        if group_id:
            where += ' AND o.group_id=%(gid)s'
            params['gid'] = group_id
        if teacher_id:
            where += ' AND o.teacher_id=%(tid)s'
            params['tid'] = teacher_id
    rows = c.execute('SELECT ' + SESSION_COLS + ', cs.cancel_reason, cs.original_date, cs.original_start, cs.original_end, '
                     'o.subject_id' + SESSION_FROM + " WHERE o.semester_id=%(sem)s AND o.status='active' "
                     'AND cs.session_date BETWEEN %(a)s AND %(b)s AND ' + where +
                     ' ORDER BY cs.session_date, cs.start_time, sub.code, o.group_code_snapshot', params).fetchall()
    first, last = 8 * 60, 18 * 60
    for r in rows:
        first = min(first, minutes_of(r['start_time']) // 60 * 60)
        last = max(last, -(-minutes_of(r['end_time']) // 60) * 60)
    span = last - first
    items = []
    for r in rows:
        s, e = minutes_of(r['start_time']), minutes_of(r['end_time'])
        items.append(dict(r, start_min=s, end_min=e, top=round((s - first) * 100.0 / span, 3),
                          height=round(max(e - s, 20) * 100.0 / span, 3), color=r['subject_id'] % GRID_COLORS,
                          ongoing=(r['status'] == 'scheduled' and r['session_date'] == today
                                   and r['start_time'] <= now_time < r['end_time'])))
    show = 7 if any(x['session_date'].weekday() == 6 for x in items) else 6
    days = []
    for i in range(show):
        d = start + timedelta(days=i)
        days.append({'date': d, 'weekday': i, 'is_today': d == today,
                     'items': _lanes([x for x in items if x['session_date'] == d])})
    end = start + timedelta(days=show - 1)
    chosen = day if day and start <= day <= end else None
    if chosen is None:
        chosen = today if start <= today <= end else next((d['date'] for d in days if d['items']), start)
    week_no = (start - monday_of(sem['start_date'])).days // 7 + 1
    teaching = sem.get('teaching_weeks')
    this_week = default_week(sem, today)
    return {'week_start': start, 'week_end': end, 'days': days, 'count': len(items),
            'hours': [first + 60 * i for i in range(span // 60)], 'first': first, 'span': span, 'today': today,
            'day': chosen, 'day_items': next(d['items'] for d in days if d['date'] == chosen),
            'week_no': week_no if teaching and 1 <= week_no <= teaching else None,
            'this_week': this_week, 'is_this_week': start == this_week}


def entry_block(o, cs, today=None):
    """Why attendance cannot be recorded or corrected for this class right now, or None."""
    today = today or date.today()
    if cs['status'] == 'cancelled':
        return _('This class is cancelled. Attendance cannot be recorded for it.')
    reason = writable_reason(o)
    if reason:
        return _(reason.replace('Grades are', 'Attendance is'))
    if cs['session_date'] > today:
        return _('This class is on {date}. Attendance can be recorded from the day of the class.', date=fmt_day(cs['session_date']))
    return None


# ---------------------------------------------------------------------------
# Course → Attendance tab: pick a scheduled class and show its register (read-only until "Edit attendance")
# ---------------------------------------------------------------------------
def sheet_records(c, attendance_session_id):
    """Records of one attendance sheet by student id, with who changed them last and how often they were corrected."""
    if not attendance_session_id:
        return {}
    return {r['student_id']: r for r in c.execute('''SELECT r.*, u.full_name, ub.full_name updated_by_name,
            (SELECT COUNT(*) FROM attendance_revisions v WHERE v.record_id=r.id) changes
        FROM attendance_records r JOIN users u ON u.id=r.student_id LEFT JOIN users ub ON ub.id=r.updated_by
        WHERE r.session_id=%s''', (attendance_session_id,)).fetchall()}


def summary(roster, records):
    """Counts for the register: every roster student is Present, Absent, Excused or Not marked (never assumed)."""
    out = {'total': len(roster), 'present': 0, 'absent': 0, 'excused': 0}
    for s in roster:
        r = records.get(s['id'])
        if r and r['status'] in out:
            out[r['status']] += 1
    out['unmarked'] = out['total'] - out['present'] - out['absent'] - out['excused']
    return out


def pick_class(classes, session_id=0, day=None, today=None, now_time=None):
    """The class to open: the requested one, else the first class on the requested day, else today's ongoing (or most
    recently started, or first) class. None when nothing matches; no class is ever created here."""
    today = today or date.today()
    now_time = now_time or datetime.now().time()
    if session_id:
        hit = next((x for x in classes if x['id'] == session_id), None)
        if hit and (not day or hit['session_date'] == day):
            return hit
    if day:
        return next((x for x in classes if x['session_date'] == day), None)
    todays = [x for x in classes if x['session_date'] == today and x['status'] == 'scheduled']
    if not todays:
        return None
    ongoing = [x for x in todays if x['start_time'] <= now_time < x['end_time']]
    started = [x for x in todays if x['start_time'] <= now_time]
    return (ongoing or started[-1:] or todays)[0]


def course_attendance(c, u, o, roster, session_id=0, day=None, today=None):
    """Everything the course Attendance tab needs for a course with a timetable."""
    today = today or date.today()
    classes = c.execute('''SELECT cs.*, a.id attendance_id, a.updated_at att_updated_at,
            (SELECT COUNT(*) FROM attendance_records r WHERE r.session_id=a.id) marked,
            (SELECT COUNT(*) FROM attendance_records r WHERE r.session_id=a.id AND r.status='present') present,
            (SELECT COUNT(*) FROM attendance_records r WHERE r.session_id=a.id AND r.status='absent') absent,
            (SELECT COUNT(*) FROM attendance_records r WHERE r.session_id=a.id AND r.status='excused') excused
        FROM class_sessions cs LEFT JOIN attendance_sessions a ON a.class_session_id=cs.id
        WHERE cs.offering_id=%s ORDER BY cs.session_date, cs.start_time''', (o['id'],)).fetchall()
    selected = pick_class(classes, session_id, day, today)
    shown_day = selected['session_date'] if selected else (day or today)
    records = sheet_records(c, selected['attendance_id']) if selected else {}
    listed = {s['id'] for s in roster}
    history = c.execute('''SELECT v.old_status, v.new_status, v.edited_at, e.full_name editor_name, s.full_name student_name
        FROM attendance_revisions v JOIN attendance_records r ON r.id=v.record_id JOIN users s ON s.id=r.student_id
        LEFT JOIN users e ON e.id=v.editor_id WHERE r.session_id=%s ORDER BY v.id DESC''',
                        (selected['attendance_id'],)).fetchall() if selected and selected['attendance_id'] else []
    legacy = [x for x in perf.attendance_sessions(c, o['id']) if not x['class_session_id']]
    return {'classes': classes, 'selected': selected, 'day': shown_day, 'today': today,
            'day_classes': [x for x in classes if x['session_date'] == shown_day],
            'held': [x for x in reversed(classes) if x['session_date'] <= today],
            'upcoming': [x for x in classes if x['session_date'] > today],
            'previous': next((x for x in reversed(classes) if x['session_date'] < today and x['status'] == 'scheduled'), None),
            'next': next((x for x in classes if x['session_date'] > today and x['status'] == 'scheduled'), None),
            'records': records, 'former': [r for r in records.values() if r['student_id'] not in listed],
            'counts': summary(roster, records), 'corrections': history, 'legacy': legacy,
            'block': entry_block(o, selected, today) if selected else None,
            'min_date': classes[0]['session_date'] if classes else o['start_date'],
            'max_date': classes[-1]['session_date'] if classes else o['end_date']}


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------
def course_attendance_url(offering_id, session_id):
    return '/academic/offering/%d?tab=attendance&session=%d#register' % (offering_id, session_id)


def install_schedule(app, db, view, require, guard, now, audit, go):
    def notice(req, text):
        req.session['academic_notice'] = text

    def load_offering(c, oid, lock=False):
        o = c.execute(OFFERING_SQL + (' FOR UPDATE OF o' if lock else ''), (oid,)).fetchone()
        if not o:
            raise HTTPException(404, _('Course not found'))
        return o

    def editor_url(oid):
        return '/academic/schedule/%d' % oid

    def conflict_error(conflicts, back, prefix=N_('Not saved:')):
        raise FormError(409, _(prefix) + ' ' + describe_conflicts(conflicts), back)

    # ------------------------------------------------------------ admin: overview
    @app.get('/academic/schedule')
    def schedule_overview(req: Request, semester: int = 0, week: str = '', day: str = '', group: int = 0, teacher: int = 0):
        u = require(req, 'admin')
        with db() as c:
            semesters = c.execute('SELECT * FROM semesters ORDER BY (status=\'closed\'), start_date DESC, id DESC').fetchall()
            chosen = next((s for s in semesters if s['id'] == semester), None) or next((s for s in semesters if s['is_current']), None) \
                or (semesters[0] if semesters else None)
            rows = []
            if chosen:
                rows = c.execute('''SELECT o.id, o.schedule_confirmed_at, sub.code, sub.name, sub.contact_hours, o.group_code_snapshot, t.full_name teacher_name,
                    ''' + perf.roster_count_sql() + ''' students,
                    (SELECT COUNT(*) FROM class_slots sl WHERE sl.offering_id=o.id AND sl.status='active') slots,
                    (SELECT COUNT(*) FROM class_sessions cs WHERE cs.offering_id=o.id AND cs.status='scheduled') sessions,
                    (SELECT COALESCE(SUM(EXTRACT(EPOCH FROM (cs.end_time-cs.start_time))/60),0) FROM class_sessions cs
                       WHERE cs.offering_id=o.id AND cs.status='scheduled') minutes
                    FROM course_offerings o JOIN subjects sub ON sub.id=o.subject_id LEFT JOIN users t ON t.id=o.teacher_id
                    WHERE o.semester_id=%s AND o.status='active' ORDER BY sub.code, o.group_code_snapshot''', (chosen['id'],)).fetchall()
            grid = week_grid(c, u, chosen, parse_day(week), group_id=group, teacher_id=teacher, day=parse_day(day)) if chosen else None
            groups = c.execute('''SELECT DISTINCT g.id, g.group_code FROM course_offerings o JOIN academic_groups g ON g.id=o.group_id
                WHERE o.semester_id=%s AND o.status='active' ORDER BY g.group_code''', (chosen['id'],)).fetchall() if chosen else []
            teachers = c.execute('''SELECT DISTINCT t.id, t.full_name FROM course_offerings o JOIN users t ON t.id=o.teacher_id
                WHERE o.semester_id=%s AND o.status='active' ORDER BY t.full_name''', (chosen['id'],)).fetchall() if chosen else []
        return view(req, 'schedule_overview', heading=_('Schedule'), semesters=semesters, sem=chosen, rows=rows, grid=grid,
                    groups=groups, teachers=teachers, group=group, teacher=teacher)

    # ------------------------------------------------------------ admin: editor
    @app.get('/academic/schedule/{offering_id}')
    def schedule_editor(req: Request, offering_id: int):
        require(req, 'admin')
        with db() as c:
            o = load_offering(c, offering_id)
            sem = c.execute('SELECT * FROM semesters WHERE id=%s', (o['semester_id'],)).fetchone()
            slots = c.execute('''SELECT sl.*, (SELECT COUNT(*) FROM class_sessions cs WHERE cs.slot_id=sl.id) sessions
                FROM class_slots sl WHERE sl.offering_id=%s AND sl.status='active' ORDER BY sl.weekday, sl.start_time''',
                              (offering_id,)).fetchall()
            sessions = c.execute('''SELECT cs.*, EXISTS (SELECT 1 FROM attendance_sessions a WHERE a.class_session_id=cs.id) has_att,
                (SELECT COUNT(*) FROM attendance_records r JOIN attendance_sessions a ON a.id=r.session_id
                   WHERE a.class_session_id=cs.id) marked
                FROM class_sessions cs WHERE cs.offering_id=%s ORDER BY cs.session_date, cs.start_time''', (offering_id,)).fetchall()
            roster = perf.offering_roster(c, offering_id)
            planned = c.execute('SELECT contact_hours FROM subjects WHERE id=%s', (o['subject_id'],)).fetchone()['contact_hours']
        scheduled_min = sum(minutes_of(s['end_time']) - minutes_of(s['start_time']) for s in sessions if s['status'] == 'scheduled')
        teaching_end = sem['start_date'] + timedelta(days=sem['teaching_weeks'] * 7 - 1) if sem['teaching_weeks'] else None
        return view(req, 'schedule_editor', heading=_('Schedule'), offering=o, sem=sem, slots=slots, sessions=sessions,
                    students=len(roster), planned=planned, scheduled_min=scheduled_min, teaching_end=teaching_end,
                    reason=schedule_reason(o), weekdays=WEEKDAYS, class_types=CLASS_TYPES, patterns=PATTERNS)

    def slot_fields(form, sem, back):
        try:
            return validate_slot(form['weekday'], form['start_time'], form['end_time'], form['room'], form['class_type'],
                                 form['week_from'], form['week_to'], form['week_pattern'], sem['teaching_weeks'])
        except ValueError as e:
            raise FormError(400, str(e), back)

    @app.post('/academic/schedule/slot')
    async def save_slot(req: Request):
        """Create a weekly slot (slot_id empty) or change one, then generate/refresh its dated classes."""
        form = await req.form()
        guard(req, str(form.get('csrf_token', '')))
        u = require(req, 'admin')
        try:
            offering_id, slot_id = int(form.get('offering_id') or 0), int(form.get('slot_id') or 0)
        except ValueError:
            raise FormError(400, _('Choose a course.'), '/academic/schedule')
        back = editor_url(offering_id)
        data = {k: str(form.get(k, '')) for k in ('weekday', 'start_time', 'end_time', 'room', 'class_type', 'week_from',
                                                  'week_to', 'week_pattern')}
        t = now()
        try:
            with db() as c:
                o = load_offering(c, offering_id, lock=True)
                lock_semester(c, o['semester_id'])
                if schedule_reason(o):
                    raise FormError(409, _(schedule_reason(o)), back)
                sem = c.execute('SELECT * FROM semesters WHERE id=%s', (o['semester_id'],)).fetchone()
                f = slot_fields(data, sem, back)
                slot = c.execute("SELECT * FROM class_slots WHERE id=%s AND offering_id=%s AND status='active' FOR UPDATE",
                                 (slot_id, offering_id)).fetchone() if slot_id else None
                if slot_id and not slot:
                    raise FormError(404, _('That class slot no longer exists.'), back)
                dup = c.execute('''SELECT id FROM class_slots WHERE offering_id=%s AND weekday=%s AND start_time=%s AND week_from=%s
                    AND week_to=%s AND week_pattern=%s AND status='active' AND id<>%s''',
                                (offering_id, f['weekday'], f['start'], f['week_from'], f['week_to'], f['pattern'], slot_id)).fetchone()
                if dup:
                    notice(req, _('This slot already exists; nothing was added again.'))
                    return go(back)
                proposed = {'id': slot_id, 'offering_id': offering_id, 'status': 'active', 'weekday': f['weekday'],
                            'start_time': f['start'], 'end_time': f['end'], 'room': f['room'], 'class_type': f['class_type'],
                            'week_from': f['week_from'], 'week_to': f['week_to'], 'week_pattern': f['pattern']}
                cands, replaced = plan_candidates(sem, proposed, _existing(c, slot_id) if slot_id else {})
                conflicts = find_conflicts(c, o, cands, exclude_ids=replaced)
                if conflicts:
                    conflict_error(conflicts, back)
                if slot_id:
                    c.execute('''UPDATE class_slots SET weekday=%s,start_time=%s,end_time=%s,room=%s,class_type=%s,week_from=%s,
                        week_to=%s,week_pattern=%s,updated_by=%s,updated_at=%s WHERE id=%s''',
                              (f['weekday'], f['start'], f['end'], f['room'], f['class_type'], f['week_from'], f['week_to'],
                               f['pattern'], u['id'], t, slot_id))
                    sid = slot_id
                else:
                    with c.connection.transaction():
                        sid = c.execute('''INSERT INTO class_slots(offering_id,weekday,start_time,end_time,room,class_type,week_from,
                            week_to,week_pattern,created_by,created_at,updated_by,updated_at) VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                            RETURNING id''', (offering_id, f['weekday'], f['start'], f['end'], f['room'], f['class_type'],
                                              f['week_from'], f['week_to'], f['pattern'], u['id'], t, u['id'], t)).fetchone()['id']
                proposed['id'] = sid
                stats = sync_slot(c, proposed, sem, u['id'], t)
                audit(c, u['id'], 'schedule.slot_saved', sid, '%s: %s %s–%s %s, weeks %d–%d (%s): %d created, %d updated, %d removed' % (
                    offering_label(o), SHORT_DAYS[f['weekday']], fmt_t(f['start']), fmt_t(f['end']), f['room'], f['week_from'],
                    f['week_to'], f['pattern'], stats['created'], stats['updated'], stats['removed']))
        except UniqueViolation:
            notice(req, _('This slot already exists; nothing was added again.'))
            return go(back)
        msg = _n('Slot saved: {n} class created, {updated} updated, {removed} removed.',
                 'Slot saved: {n} classes created, {updated} updated, {removed} removed.',
                 stats['created'], updated=stats['updated'], removed=stats['removed'])
        if stats['kept']:
            msg += ' ' + _('{n} class(es) with recorded attendance or moved by an administrator were left as they are.', n=stats['kept'])
        notice(req, msg)
        return go(back)

    @app.post('/academic/schedule/slot/remove')
    async def remove_slot(req: Request):
        form = await req.form()
        guard(req, str(form.get('csrf_token', '')))
        u = require(req, 'admin')
        try:
            slot_id = int(form.get('slot_id') or 0)
        except ValueError:
            slot_id = 0
        with db() as c:
            slot = c.execute('SELECT * FROM class_slots WHERE id=%s FOR UPDATE', (slot_id,)).fetchone()
            if not slot:
                raise FormError(404, _('That class slot no longer exists.'), '/academic/schedule')
            back = editor_url(slot['offering_id'])
            o = load_offering(c, slot['offering_id'], lock=True)
            lock_semester(c, o['semester_id'])
            if slot['status'] == 'removed':
                notice(req, _('The slot was already removed.'))
                return go(back)
            if schedule_reason(o):
                raise FormError(409, _(schedule_reason(o)), back)
            sem = c.execute('SELECT * FROM semesters WHERE id=%s', (o['semester_id'],)).fetchone()
            c.execute("UPDATE class_slots SET status='removed',updated_by=%s,updated_at=%s WHERE id=%s", (u['id'], now(), slot_id))
            stats = sync_slot(c, dict(slot, status='removed'), sem, u['id'], now())
            audit(c, u['id'], 'schedule.slot_removed', slot_id, '%s: %s %s–%s: %d class(es) removed, %d kept with attendance' % (
                offering_label(o), SHORT_DAYS[slot['weekday']], fmt_t(slot['start_time']), fmt_t(slot['end_time']),
                stats['removed'], stats['kept']))
        msg = _('Slot removed with {removed} upcoming class(es).', removed=stats['removed'])
        if stats['kept']:
            msg += ' ' + _('{n} class(es) with recorded attendance were kept as recorded.', n=stats['kept'])
        notice(req, msg)
        return go(back)

    def load_session(c, session_id, lock=True):
        cs = c.execute('SELECT * FROM class_sessions WHERE id=%s' + (' FOR UPDATE' if lock else ''), (session_id,)).fetchone()
        if not cs:
            raise FormError(404, _('That class no longer exists.'), '/academic/schedule')
        return cs

    @app.post('/academic/schedule/session/status')
    async def session_status(req: Request):
        """Cancel a class or restore a cancelled one. Attendance already recorded stays attached."""
        form = await req.form()
        guard(req, str(form.get('csrf_token', '')))
        u = require(req, 'admin')
        action, reason = str(form.get('action', '')), str(form.get('reason', '')).strip()
        if action not in ('cancel', 'restore') or len(reason) > 200:
            raise FormError(400, _('Choose Cancel or Restore (reason up to 200 characters).'), '/academic/schedule')
        try:
            session_id = int(form.get('session_id') or 0)
        except ValueError:
            session_id = 0
        with db() as c:
            cs = load_session(c, session_id)
            back = editor_url(cs['offering_id'])
            o = load_offering(c, cs['offering_id'], lock=True)
            lock_semester(c, o['semester_id'])
            if schedule_reason(o):
                raise FormError(409, _(schedule_reason(o)), back)
            if action == 'cancel':
                if cs['status'] == 'cancelled':
                    notice(req, _('This class is already cancelled.'))
                    return go(back)
                c.execute("UPDATE class_sessions SET status='cancelled',cancel_reason=%s,updated_by=%s,updated_at=%s WHERE id=%s",
                          (reason, u['id'], now(), session_id))
                kept = c.execute('''SELECT COUNT(*) n FROM attendance_records r JOIN attendance_sessions a ON a.id=r.session_id
                    WHERE a.class_session_id=%s''', (session_id,)).fetchone()['n']
                audit(c, u['id'], 'schedule.session_cancelled', session_id, '%s %s %s–%s%s' % (
                    offering_label(o), fmt_day(cs['session_date'], 'en'), fmt_t(cs['start_time']), fmt_t(cs['end_time']),
                    ': ' + reason if reason else ''))
                msg = _('Class on {date} cancelled.', date=fmt_day(cs['session_date']))
                if kept:
                    msg += ' ' + _('{n} recorded mark(s) are kept.', n=kept)
                notice(req, msg)
            else:
                if cs['status'] == 'scheduled':
                    notice(req, _('This class is not cancelled.'))
                    return go(back)
                conflicts = find_conflicts(c, o, [{'date': cs['session_date'], 'start': cs['start_time'], 'end': cs['end_time'],
                                                   'room': cs['room']}], exclude_ids=[session_id])
                if conflicts:
                    conflict_error(conflicts, back, N_('Not restored:'))
                c.execute("UPDATE class_sessions SET status='scheduled',cancel_reason='',updated_by=%s,updated_at=%s WHERE id=%s",
                          (u['id'], now(), session_id))
                audit(c, u['id'], 'schedule.session_restored', session_id, '%s %s' % (offering_label(o), fmt_day(cs['session_date'], 'en')))
                notice(req, _('Class on {date} restored.', date=fmt_day(cs['session_date'])))
        return go(back)

    @app.post('/academic/schedule/session/move')
    async def move_session(req: Request):
        """Move one class to another date/time (and optionally room). The class keeps its id and its attendance."""
        form = await req.form()
        guard(req, str(form.get('csrf_token', '')))
        u = require(req, 'admin')
        try:
            session_id = int(form.get('session_id') or 0)
        except ValueError:
            session_id = 0
        with db() as c:
            cs = load_session(c, session_id)
            back = editor_url(cs['offering_id'])
            o = load_offering(c, cs['offering_id'], lock=True)
            lock_semester(c, o['semester_id'])
            if schedule_reason(o):
                raise FormError(409, _(schedule_reason(o)), back)
            if cs['status'] == 'cancelled':
                raise FormError(409, _('This class is cancelled. Restore it before moving it.'), back)
            sem = c.execute('SELECT * FROM semesters WHERE id=%s', (o['semester_id'],)).fetchone()
            try:
                new_date = date.fromisoformat(str(form.get('session_date', '')).strip())
                start, end = parse_time(form.get('start_time'), 'start time'), parse_time(form.get('end_time'), 'end time')
            except ValueError as e:
                raise FormError(400, (str(e) if 'HH:MM' in str(e) else _('Enter a valid date.')), back)
            length = minutes_of(end) - minutes_of(start)
            if not MIN_MINUTES <= length <= MAX_MINUTES:
                raise FormError(400, _('A class lasts {min} minutes to {max} hours and must end after it starts.', min=MIN_MINUTES, max=MAX_MINUTES // 60), back)
            if not sem['teaching_weeks']:
                raise FormError(409, _('Set the number of teaching weeks of the semester first.'), back)
            last = sem['start_date'] + timedelta(days=sem['teaching_weeks'] * 7 - 1)
            if not sem['start_date'] <= new_date <= last:
                raise FormError(400, _('Classes take place within the teaching weeks ({start_date} – {last}). The final exam period is separate.', start_date=sem['start_date'], last=last), back)
            room = re.sub(r'\s+', ' ', str(form.get('room', '')).strip()) or cs['room']
            if len(room) > 40:
                raise FormError(400, _('Room must be at most 40 characters.'), back)
            if (new_date, start, end, room) == (cs['session_date'], cs['start_time'], cs['end_time'], cs['room']):
                notice(req, _('The class is already at that time.'))
                return go(back)
            conflicts = find_conflicts(c, o, [{'date': new_date, 'start': start, 'end': end, 'room': room}], exclude_ids=[session_id])
            if conflicts:
                conflict_error(conflicts, back, N_('Not moved:'))
            orig = (cs['original_date'], cs['original_start'], cs['original_end']) if cs['moved'] else (
                cs['session_date'], cs['start_time'], cs['end_time'])
            back_home = (new_date, start, end) == orig
            c.execute('''UPDATE class_sessions SET session_date=%s,start_time=%s,end_time=%s,room=%s,moved=%s,original_date=%s,
                original_start=%s,original_end=%s,updated_by=%s,updated_at=%s WHERE id=%s''',
                      (new_date, start, end, room, not back_home, None if back_home else orig[0], None if back_home else orig[1],
                       None if back_home else orig[2], u['id'], now(), session_id))
            att = c.execute('SELECT id,lesson_no FROM attendance_sessions WHERE class_session_id=%s FOR UPDATE', (session_id,)).fetchone()
            if att:  # the attendance sheet follows the class
                no = att['lesson_no'] if not c.execute('''SELECT 1 FROM attendance_sessions WHERE offering_id=%s AND lesson_date=%s
                    AND lesson_no=%s AND id<>%s''', (cs['offering_id'], new_date, att['lesson_no'], att['id'])).fetchone() \
                    else free_lesson_no(c, cs['offering_id'], new_date, att['id'])
                if no is None:
                    raise FormError(409, _('No free lesson number on {new_date} for the attendance sheet.', new_date=new_date), back)
                c.execute('UPDATE attendance_sessions SET lesson_date=%s,lesson_no=%s,updated_by=%s,updated_at=%s WHERE id=%s',
                          (new_date, no, u['id'], now(), att['id']))
            audit(c, u['id'], 'schedule.session_moved', session_id, '%s: %s %s–%s → %s %s–%s' % (
                offering_label(o), fmt_day(cs['session_date'], 'en'), fmt_t(cs['start_time']), fmt_t(cs['end_time']),
                fmt_day(new_date, 'en'), fmt_t(start), fmt_t(end)))
        msg = _('Class moved to {date} {start}–{end}.', date=fmt_day(new_date), start=fmt_t(start), end=fmt_t(end))
        if att:
            msg += ' ' + _('Its attendance moved with it.')
        notice(req, msg)
        return go(back)

    # --------------------------------------------------- teacher / student: schedule
    @app.get('/academic/my-schedule')
    def my_schedule(req: Request, semester: int = 0, child: int = 0, week: str = '', day: str = ''):
        u = require(req)
        if u['role'] == 'admin':
            return go('/academic/schedule' + ('?' + urlencode({k: v for k, v in (('semester', semester), ('week', week)) if v})
                                              if semester or week else ''))
        kids, student = [], None
        with db() as c:
            if u['role'] == 'parent':
                kids = c.execute('''SELECT s.id, s.full_name FROM parent_links l JOIN users s ON s.id=l.student_id
                    WHERE l.parent_id=%s AND s.role='student' ORDER BY s.full_name, s.id''', (u['id'],)).fetchall()
                if not kids:
                    return view(req, 'message', heading=_('No linked child'),
                                message=_('Ask your student to create an invitation code in SmartTrack. Their schedule appears here.'),
                                next_url='/dashboard')
                student = next((k for k in kids if k['id'] == child), kids[0])
            semesters = timetable_semesters(c, u, student['id'] if student else None)
            sem = perf.pick_semester(c, semesters, semester)
            grid = week_grid(c, u, sem, parse_day(week), student['id'] if student else None, day=parse_day(day)) if sem else None
        return view(req, 'my_schedule', heading=_('Schedule'), semesters=semesters, sem=sem, grid=grid, kids=kids,
                    student=student)

    # ------------------------------------------------- teacher: attendance of a class
    def session_context(c, cs):
        o = load_offering(c, cs['offering_id'])
        att = c.execute('SELECT * FROM attendance_sessions WHERE class_session_id=%s', (cs['id'],)).fetchone()
        records = {}
        if att:
            for r in c.execute('''SELECT r.*, u.full_name, (SELECT COUNT(*) FROM attendance_revisions v WHERE v.record_id=r.id) changes
                FROM attendance_records r JOIN users u ON u.id=r.student_id WHERE r.session_id=%s''', (att['id'],)).fetchall():
                records[r['student_id']] = r
        return o, att, records

    @app.get('/academic/session/{session_id}')
    def session_page(req: Request, session_id: int):
        u = require(req)
        if u['role'] not in ('teacher', 'admin'):
            raise HTTPException(403, _('Not permitted'))
        with db() as c:
            cs = c.execute('SELECT * FROM class_sessions WHERE id=%s', (session_id,)).fetchone()
            if not cs:
                raise HTTPException(404, _('Class not found'))
            o, att, records = session_context(c, cs)
            if u['role'] == 'teacher' and o['teacher_id'] != u['id']:
                raise HTTPException(403, _('Only the teacher assigned to this course can open its classes.'))
        # The register lives in the course: My Courses → course → Attendance (read-only until "Edit attendance").
        return go(course_attendance_url(cs['offering_id'], session_id))

    @app.post('/academic/session/{session_id}/attendance')
    async def save_session_attendance(req: Request, session_id: int):
        """Record or correct attendance of one scheduled class. Only the assigned teacher; students left blank stay
        unmarked; repeated saves update the same sheet."""
        form = await req.form()
        guard(req, str(form.get('csrf_token', '')))
        u = require(req, 'teacher')
        back = '/academic/session/%d' % session_id
        marks, versions = {}, {}
        for key, value in form.multi_items():
            if key.startswith('status-'):
                try:
                    sid = int(key[7:])
                except ValueError:
                    raise FormError(400, _('The form is incomplete. Reload the page and try again.'), back)
                value = str(value).strip()
                if value:
                    if value not in perf.ATTENDANCE_STATUSES:
                        raise FormError(400, _('Only Present, Absent or Excused are allowed.'), back)
                    marks[sid] = value
            elif key.startswith('ver-'):
                try:
                    versions[int(key[4:])] = int(value)
                except ValueError:
                    raise FormError(400, _('The form is incomplete. Reload the page and try again.'), back)
        t = now()
        with db() as c:
            cs = c.execute('SELECT * FROM class_sessions WHERE id=%s FOR UPDATE', (session_id,)).fetchone()
            if not cs:
                raise FormError(404, _('That class no longer exists.'), '/academic/my-schedule')
            o = load_offering(c, cs['offering_id'], lock=True)
            if o['teacher_id'] != u['id']:
                raise HTTPException(403, _('Only the teacher assigned to this course can record attendance.'))
            back = course_attendance_url(cs['offering_id'], session_id)
            block = entry_block(o, cs)
            if block:
                raise FormError(409, _(block), back)
            if not marks:
                raise FormError(400, _('Choose Present, Absent or Excused for at least one student.'), back)
            on_roster = {s['id'] for s in perf.offering_roster(c, cs['offering_id'])}
            if any(sid not in on_roster for sid in marks):
                raise HTTPException(403, _('Student is not on this course roster.'))
            att = c.execute('SELECT * FROM attendance_sessions WHERE class_session_id=%s FOR UPDATE', (session_id,)).fetchone()
            first = att is None
            if first:
                no = free_lesson_no(c, cs['offering_id'], cs['session_date'])
                if no is None:
                    raise FormError(409, _('No free lesson number on {session_date} for this course.', session_date=cs['session_date']), back)
                att = c.execute('''INSERT INTO attendance_sessions(offering_id,lesson_date,lesson_no,topic,created_by,created_at,
                    updated_by,updated_at,class_session_id) VALUES(%s,%s,%s,'',%s,%s,%s,%s,%s) RETURNING id''',
                                (cs['offering_id'], cs['session_date'], no, u['id'], t, u['id'], t, session_id)).fetchone()
            created = changed = 0
            # Someone else saved this register after the form was opened: do not overwrite their marks.
            if versions:
                current = {r['student_id']: r['version'] for r in c.execute(
                    'SELECT student_id, version FROM attendance_records WHERE session_id=%s FOR UPDATE', (att['id'],)).fetchall()}
                if any(current.get(sid, 0) != ver for sid, ver in versions.items()):
                    raise FormError(409, _('This attendance was changed by someone else after you opened it. Nothing was saved; '
                                           'review the current marks and edit again.'), back)
            for sid, st in marks.items():
                rec = c.execute('SELECT id,status FROM attendance_records WHERE session_id=%s AND student_id=%s FOR UPDATE',
                                (att['id'], sid)).fetchone()
                if not rec:
                    c.execute('''INSERT INTO attendance_records(session_id,student_id,status,recorded_by,recorded_at,updated_by,updated_at)
                        VALUES(%s,%s,%s,%s,%s,%s,%s)''', (att['id'], sid, st, u['id'], t, u['id'], t))
                    created += 1
                elif rec['status'] != st:
                    c.execute('UPDATE attendance_records SET status=%s,version=version+1,updated_by=%s,updated_at=%s WHERE id=%s',
                              (st, u['id'], t, rec['id']))
                    c.execute('''INSERT INTO attendance_revisions(record_id,old_status,new_status,editor_id,edited_at)
                        VALUES(%s,%s,%s,%s,%s)''', (rec['id'], rec['status'], st, u['id'], t))
                    changed += 1
            if created or changed:
                c.execute('UPDATE attendance_sessions SET updated_by=%s,updated_at=%s WHERE id=%s', (u['id'], t, att['id']))
                counts = perf.count_statuses(marks.values())
                audit(c, u['id'], 'attendance.saved' if first else 'attendance.edited', att['id'],
                      '%s %s %s %s–%s: %d present, %d absent, %d excused' % (
                          o['subject_code'], o['group_code_snapshot'], cs['session_date'], fmt_t(cs['start_time']),
                          fmt_t(cs['end_time']), counts['present'], counts['absent'], counts['excused']))
        if not created and not changed:
            notice(req, _('No changes to save.'))
        else:
            notice(req, _n('Attendance saved: {n} new mark', 'Attendance saved: {n} new marks', created)
                   + (', ' + _('{n} corrected', n=changed) if changed else '') + '.')
        return go(back)
