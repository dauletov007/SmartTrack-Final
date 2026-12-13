"""Permanent user deletion (admin only) with an explicit, role-aware foreign-key policy.

Every column that references users(id) is classified below:

* OWNED  — rows that belong to the deleted person and mean nothing without them. They are deleted:
           profile, one-time codes, the student's invitations, parent-child links, the student's group memberships
           and join requests, the student's own grades (with their revision history) and the student's own attendance
           records (with their revision history).
* DETACH — rows that belong to someone else or to shared academic history (courses, other students' grades, attendance
           lessons, assessments, audit entries). Only the reference to the deleted user is cleared (set to NULL); the row
           itself and its data stay. Past courses keep their grades but show "No teacher".
* BLOCK  — situations where deleting would damage shared academic records or the administration of the system:
           the administrator's own account, the last active administrator, and a teacher still assigned to an active
           course in an open/draft semester (reassign it first with Teachers → Replace teacher).

Before anything is deleted the catalog is inspected: if any foreign key to users(id) exists that this policy does not
know (for example a table added by a future migration), the deletion is refused with the exact table and column.
Everything runs in one transaction; any error rolls back the whole operation. Sessions are signed cookies that hold
the user id; once the row is gone `app.current()` finds no user, so every session of that account stops working, and
BIGSERIAL ids are never reused.
"""
import hashlib
import json

from i18n import N_, gettext

# (table, column) → policy. 'owned' rows are deleted, 'detach' references are set to NULL.
POLICY = {
    ('profiles', 'user_id'): 'owned',
    ('codes', 'user_id'): 'owned',
    ('invites', 'student_id'): 'owned',
    ('invites', 'used_by'): 'detach',
    ('parent_links', 'parent_id'): 'owned',
    ('parent_links', 'student_id'): 'owned',
    ('audit', 'actor_id'): 'detach',
    ('group_memberships', 'student_id'): 'owned',
    ('group_join_requests', 'student_id'): 'owned',
    ('group_join_requests', 'reviewed_by'): 'detach',
    ('course_offerings', 'teacher_id'): 'detach',          # only past courses; active ones block (see plan)
    ('teacher_assignments_history', 'old_teacher_id'): 'detach',
    ('teacher_assignments_history', 'new_teacher_id'): 'detach',
    ('teacher_assignments_history', 'changed_by'): 'detach',
    ('assessments', 'created_by'): 'detach',
    ('assessments', 'reviewed_by'): 'detach',
    ('assessments', 'updated_by'): 'detach',
    ('assessment_revisions', 'editor_id'): 'detach',
    ('grades', 'student_id'): 'owned',
    ('grades', 'created_by'): 'detach',
    ('grades', 'updated_by'): 'detach',
    ('grade_revisions', 'editor_id'): 'detach',
    ('attendance_sessions', 'created_by'): 'detach',
    ('attendance_sessions', 'updated_by'): 'detach',
    ('attendance_records', 'student_id'): 'owned',
    ('attendance_records', 'recorded_by'): 'detach',
    ('attendance_records', 'updated_by'): 'detach',
    ('attendance_revisions', 'editor_id'): 'detach',
    ('student_coach_requests', 'student_id'): 'owned',
    ('course_enrollments', 'student_id'): 'owned',
    ('course_enrollments', 'created_by'): 'detach',
    ('course_enrollments', 'ended_by'): 'detach',
    ('class_slots', 'created_by'): 'detach',
    ('class_slots', 'updated_by'): 'detach',
    ('class_sessions', 'updated_by'): 'detach',
    ('course_offerings', 'schedule_confirmed_by'): 'detach',
    ('course_outcomes', 'student_id'): 'owned',
    ('course_outcomes', 'recorded_by'): 'detach',
    ('retake_enrollments', 'student_id'): 'owned',
    ('retake_enrollments', 'enrolled_by'): 'detach',
}

# Human-readable labels for the confirmation summary.
OWNED_LABELS = [
    ('profile', N_('Profile')),
    ('codes', N_('Verification / reset codes')),
    ('invites', N_('Parent invitations created')),
    ('parent_links', N_('Parent–child links')),
    ('memberships', N_('Group memberships (current and past)')),
    ('join_requests', N_('Group join requests')),
    ('grades', N_('Own grades')),
    ('grade_revisions', N_('Revision history of own grades')),
    ('attendance', N_('Own attendance records')),
    ('attendance_revisions', N_('Revision history of own attendance')),
    ('coach_requests', N_('AI study assistant requests')),
    ('enrollments', N_('Individual course enrollments')),
]
DETACH_LABELS = [
    ('past_courses', N_('Past courses taught (kept; they will show "No teacher")')),
    ('entered_grades', N_('Grades entered or edited for other students (kept)')),
    ('grade_edits', N_('Grade corrections made (kept)')),
    ('assessments', N_('Assessments created or edited (kept)')),
    ('lessons', N_('Attendance lessons / records taken (kept)')),
    ('teacher_history', N_('Teacher-assignment history entries (kept)')),
    ('audit', N_('Activity-log entries by this user (kept without the name)')),
    ('other', N_('Other references (kept)')),
]


def user_foreign_keys(c):
    """All (table, column, nullable) pairs with a foreign key to users(id), read from the PostgreSQL catalog."""
    return [(r['tbl'], r['col'], r['nullable']) for r in c.execute("""
        SELECT cl.relname tbl, a.attname col, NOT a.attnotnull nullable
        FROM pg_constraint co JOIN pg_class cl ON cl.oid=co.conrelid
        JOIN pg_namespace ns ON ns.oid=cl.relnamespace
        JOIN pg_attribute a ON a.attrelid=co.conrelid AND a.attnum = ANY(co.conkey)
        WHERE co.contype='f' AND co.confrelid='users'::regclass AND ns.nspname=current_schema()
        ORDER BY 1, 2""").fetchall()]


def _n(c, sql, args):
    return c.execute(sql, args).fetchone()['n']


def deletion_plan(c, target, actor_id):
    """Counts of affected records and the reasons (if any) why the user cannot be deleted."""
    uid = target['id']
    p = {'uid': uid}
    blockers = []
    if uid == actor_id:
        blockers.append(N_('You cannot delete your own account while you are signed in with it.'))
    if target['role'] == 'admin':
        others = _n(c, "SELECT COUNT(*) n FROM users WHERE role='admin' AND id<>%(uid)s AND verified AND NOT blocked", p)
        if others == 0:
            blockers.append(N_('This is the last active administrator. Create or activate another administrator first.'))
    active = c.execute("""SELECT sub.code, o.group_code_snapshot, s.label FROM course_offerings o
        JOIN subjects sub ON sub.id=o.subject_id JOIN semesters s ON s.id=o.semester_id
        WHERE o.teacher_id=%(uid)s AND o.status='active' AND s.status<>'closed' ORDER BY sub.code""", p).fetchall()
    if active:
        blockers.append((N_('{name} is still assigned to {n} active course(s): {courses}. Reassign them first '
                            '(Teachers → Replace teacher), so no running course is left without a teacher.'),
                         {'name': target['full_name'], 'n': len(active),
                          'courses': ', '.join('%s %s (%s)' % (r['code'], r['group_code_snapshot'], r['label']) for r in active[:6])}))
    unknown = []
    for tbl, col, nullable in user_foreign_keys(c):
        policy = POLICY.get((tbl, col))
        if policy is None or (policy == 'detach' and not nullable):
            rows = _n(c, 'SELECT COUNT(*) n FROM "%s" WHERE "%s"=%%(uid)s' % (tbl, col), p)
            if rows:
                unknown.append('%s.%s (%d row%s)' % (tbl, col, rows, '' if rows == 1 else 's'))
    if unknown:
        blockers.append((N_('Records in {tables} reference this user and have no safe deletion rule. Nothing can be deleted.'),
                         {'tables': ', '.join(unknown)}))
    owned = {
        'profile': _n(c, 'SELECT COUNT(*) n FROM profiles WHERE user_id=%(uid)s', p),
        'codes': _n(c, 'SELECT COUNT(*) n FROM codes WHERE user_id=%(uid)s', p),
        'invites': _n(c, 'SELECT COUNT(*) n FROM invites WHERE student_id=%(uid)s', p),
        'parent_links': _n(c, 'SELECT COUNT(*) n FROM parent_links WHERE parent_id=%(uid)s OR student_id=%(uid)s', p),
        'memberships': _n(c, 'SELECT COUNT(*) n FROM group_memberships WHERE student_id=%(uid)s', p),
        'join_requests': _n(c, 'SELECT COUNT(*) n FROM group_join_requests WHERE student_id=%(uid)s', p),
        'grades': _n(c, 'SELECT COUNT(*) n FROM grades WHERE student_id=%(uid)s', p),
        'grade_revisions': _n(c, '''SELECT COUNT(*) n FROM grade_revisions r JOIN grades g ON g.id=r.grade_id
                                   WHERE g.student_id=%(uid)s''', p),
        'attendance': _n(c, 'SELECT COUNT(*) n FROM attendance_records WHERE student_id=%(uid)s', p),
        'attendance_revisions': _n(c, '''SELECT COUNT(*) n FROM attendance_revisions v JOIN attendance_records r ON r.id=v.record_id
                                        WHERE r.student_id=%(uid)s''', p),
        'coach_requests': _n(c, 'SELECT COUNT(*) n FROM student_coach_requests WHERE student_id=%(uid)s', p),
        'enrollments': _n(c, 'SELECT COUNT(*) n FROM course_enrollments WHERE student_id=%(uid)s', p),
    }
    detach = {
        'past_courses': _n(c, 'SELECT COUNT(*) n FROM course_offerings WHERE teacher_id=%(uid)s', p),
        'entered_grades': _n(c, '''SELECT COUNT(*) n FROM grades WHERE student_id<>%(uid)s
                                  AND (created_by=%(uid)s OR updated_by=%(uid)s)''', p),
        'grade_edits': _n(c, '''SELECT COUNT(*) n FROM grade_revisions r JOIN grades g ON g.id=r.grade_id
                               WHERE r.editor_id=%(uid)s AND g.student_id<>%(uid)s''', p),
        'assessments': _n(c, '''SELECT COUNT(*) n FROM assessments WHERE created_by=%(uid)s OR reviewed_by=%(uid)s
                               OR updated_by=%(uid)s''', p),
        'lessons': _n(c, '''SELECT (SELECT COUNT(*) FROM attendance_sessions WHERE created_by=%(uid)s OR updated_by=%(uid)s)
                           + (SELECT COUNT(*) FROM attendance_records WHERE student_id<>%(uid)s
                              AND (recorded_by=%(uid)s OR updated_by=%(uid)s)) n''', p),
        'teacher_history': _n(c, '''SELECT COUNT(*) n FROM teacher_assignments_history WHERE old_teacher_id=%(uid)s
                                   OR new_teacher_id=%(uid)s OR changed_by=%(uid)s''', p),
        'audit': _n(c, 'SELECT COUNT(*) n FROM audit WHERE actor_id=%(uid)s', p),
        'other': _n(c, '''SELECT (SELECT COUNT(*) FROM invites WHERE used_by=%(uid)s)
                         + (SELECT COUNT(*) FROM group_join_requests WHERE reviewed_by=%(uid)s AND student_id<>%(uid)s)
                         + (SELECT COUNT(*) FROM assessment_revisions WHERE editor_id=%(uid)s)
                         + (SELECT COUNT(*) FROM attendance_revisions WHERE editor_id=%(uid)s) n''', p),
    }
    # Blockers are kept as (message, values): the fingerprint uses the English text, the page shows the translation.
    blocker_text = [gettext(b[0], **b[1]) if isinstance(b, tuple) else gettext(b) for b in blockers]
    blockers = [b[0].format(**b[1]) if isinstance(b, tuple) else b for b in blockers]
    state = {'user': [target['id'], target['email'], target['role']], 'owned': owned, 'detach': detach, 'blockers': blockers}
    fingerprint = hashlib.sha256(json.dumps(state, sort_keys=True).encode()).hexdigest()[:24]
    return {'owned': owned, 'detach': detach, 'blockers': blockers, 'blocker_text': blocker_text, 'fingerprint': fingerprint,
            'owned_rows': [(gettext(label), owned[k]) for k, label in OWNED_LABELS if owned[k]],
            'detach_rows': [(gettext(label), detach[k]) for k, label in DETACH_LABELS if detach[k]]}


def delete_user(c, uid):
    """Apply the policy. The caller holds a transaction and has checked deletion_plan() has no blockers."""
    p = {'uid': uid}
    # 1. Records owned by the user (children first, so no foreign key is ever left dangling).
    c.execute('''DELETE FROM grade_revisions WHERE grade_id IN (SELECT id FROM grades WHERE student_id=%(uid)s)''', p)
    c.execute('DELETE FROM grades WHERE student_id=%(uid)s', p)
    c.execute('''DELETE FROM attendance_revisions WHERE record_id IN
                 (SELECT id FROM attendance_records WHERE student_id=%(uid)s)''', p)
    c.execute('DELETE FROM attendance_records WHERE student_id=%(uid)s', p)
    c.execute('DELETE FROM student_coach_requests WHERE student_id=%(uid)s', p)
    c.execute('DELETE FROM retake_enrollments WHERE student_id=%(uid)s', p)
    c.execute('DELETE FROM course_outcomes WHERE student_id=%(uid)s', p)
    c.execute('DELETE FROM course_enrollments WHERE student_id=%(uid)s', p)
    c.execute('DELETE FROM group_join_requests WHERE student_id=%(uid)s', p)
    c.execute('DELETE FROM group_memberships WHERE student_id=%(uid)s', p)
    c.execute('DELETE FROM parent_links WHERE parent_id=%(uid)s OR student_id=%(uid)s', p)
    c.execute('UPDATE invites SET used_by=NULL WHERE used_by=%(uid)s', p)
    c.execute('DELETE FROM invites WHERE student_id=%(uid)s', p)
    c.execute('DELETE FROM codes WHERE user_id=%(uid)s', p)
    c.execute('DELETE FROM profiles WHERE user_id=%(uid)s', p)
    # 2. Shared records: keep the row, clear the reference.
    for (tbl, col), policy in sorted(POLICY.items()):
        if policy == 'detach' and (tbl, col) != ('invites', 'used_by'):
            c.execute('UPDATE "%s" SET "%s"=NULL WHERE "%s"=%%(uid)s' % (tbl, col, col), p)
    # 3. The account itself (and its login throttle entry).
    row = c.execute('DELETE FROM users WHERE id=%(uid)s RETURNING email', p).fetchone()
    if row:
        c.execute('DELETE FROM login_attempts WHERE email=%s', (row['email'],))
    return row is not None
