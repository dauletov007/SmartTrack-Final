"""SmartTrack US10–12 academic domain: courses, groups, semesters, assessments, grades.

The schema migration is additive and repeatable (safe to run `app.py init-db` many times).
It never drops tables or columns and preserves all US1–9 data and earlier US10–12 data.
"""
import i18n
from i18n import gettext as _, ngettext as _n, pgettext as _c, N_
import csv
import io
import re
import zipfile
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from typing import List
from urllib.parse import urlencode
from xml.etree import ElementTree as ET

from fastapi import Request, Form, HTTPException, UploadFile, File

try:
    from psycopg.errors import UniqueViolation
except ImportError:  # Unit-test fallback when psycopg is unavailable
    class UniqueViolation(Exception):
        pass


# ---------------------------------------------------------------------------
# Schema
# ---------------------------------------------------------------------------
# Version 1 tables (unchanged from the earlier US10–12 delivery, kept verbatim so
# existing databases are untouched by CREATE TABLE IF NOT EXISTS).
MIGRATION = [
"""CREATE TABLE IF NOT EXISTS subjects (
 id BIGSERIAL PRIMARY KEY, code TEXT NOT NULL UNIQUE, name TEXT NOT NULL,
 description TEXT NOT NULL DEFAULT '', archived_at BIGINT)""",
"""CREATE TABLE IF NOT EXISTS semesters (
 id BIGSERIAL PRIMARY KEY, label TEXT NOT NULL UNIQUE, start_date DATE NOT NULL,
 end_date DATE NOT NULL, status TEXT NOT NULL DEFAULT 'draft'
 CHECK (status IN ('draft','active','closed')), CHECK(end_date >= start_date))""",
"""CREATE TABLE IF NOT EXISTS academic_groups (
 id BIGSERIAL PRIMARY KEY, group_code TEXT NOT NULL UNIQUE, created_at BIGINT NOT NULL)""",
"""CREATE TABLE IF NOT EXISTS group_memberships (
 id BIGSERIAL PRIMARY KEY, student_id BIGINT NOT NULL REFERENCES users(id),
 group_id BIGINT REFERENCES academic_groups(id) ON DELETE SET NULL,
 group_code_snapshot TEXT NOT NULL, since_at BIGINT NOT NULL, until_at BIGINT,
 CHECK(until_at IS NULL OR until_at >= since_at))""",
"""CREATE UNIQUE INDEX IF NOT EXISTS one_current_group_per_student
 ON group_memberships(student_id) WHERE until_at IS NULL""",
"""CREATE TABLE IF NOT EXISTS group_join_requests (
 id BIGSERIAL PRIMARY KEY, student_id BIGINT NOT NULL REFERENCES users(id),
 group_id BIGINT NOT NULL REFERENCES academic_groups(id) ON DELETE CASCADE,
 status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending','approved','rejected')),
 created_at BIGINT NOT NULL, reviewed_by BIGINT REFERENCES users(id), reviewed_at BIGINT)""",
"""CREATE UNIQUE INDEX IF NOT EXISTS one_pending_join_request
 ON group_join_requests(student_id) WHERE status='pending'""",
"""CREATE TABLE IF NOT EXISTS course_offerings (
 id BIGSERIAL PRIMARY KEY, subject_id BIGINT NOT NULL REFERENCES subjects(id),
 semester_id BIGINT NOT NULL REFERENCES semesters(id),
 group_id BIGINT REFERENCES academic_groups(id) ON DELETE SET NULL,
 group_code_snapshot TEXT NOT NULL, teacher_id BIGINT REFERENCES users(id),
 created_at BIGINT NOT NULL, UNIQUE(subject_id, semester_id, group_id))""",
"""CREATE TABLE IF NOT EXISTS teacher_assignments_history (
 id BIGSERIAL PRIMARY KEY, offering_id BIGINT NOT NULL REFERENCES course_offerings(id),
 old_teacher_id BIGINT REFERENCES users(id), new_teacher_id BIGINT REFERENCES users(id),
 changed_by BIGINT REFERENCES users(id), changed_at BIGINT NOT NULL)""",
"""CREATE TABLE IF NOT EXISTS assessments (
 id BIGSERIAL PRIMARY KEY, offering_id BIGINT NOT NULL REFERENCES course_offerings(id),
 kind TEXT NOT NULL CHECK(kind IN ('assignment','exam')),
 title TEXT NOT NULL, max_score NUMERIC(9,2) NOT NULL CHECK(max_score > 0),
 created_by BIGINT REFERENCES users(id), created_at BIGINT NOT NULL)""",
"""CREATE TABLE IF NOT EXISTS grades (
 id BIGSERIAL PRIMARY KEY, assessment_id BIGINT NOT NULL REFERENCES assessments(id),
 student_id BIGINT NOT NULL REFERENCES users(id), score NUMERIC(9,2) NOT NULL CHECK(score >= 0),
 created_by BIGINT REFERENCES users(id), created_at BIGINT NOT NULL,
 updated_at BIGINT NOT NULL, version INTEGER NOT NULL DEFAULT 1,
 UNIQUE(assessment_id,student_id))""",
"""CREATE TABLE IF NOT EXISTS grade_revisions (
 id BIGSERIAL PRIMARY KEY, grade_id BIGINT NOT NULL REFERENCES grades(id),
 old_score NUMERIC(9,2) NOT NULL, new_score NUMERIC(9,2) NOT NULL,
 editor_id BIGINT REFERENCES users(id), edited_at BIGINT NOT NULL, reason TEXT NOT NULL DEFAULT '')""",
]

# Version 2: additive columns, constraints and indexes. Every statement is idempotent.
MIGRATION_V2 = [
# Semesters: one "current" semester; several semesters may be open (e.g. a reopened past term).
"ALTER TABLE semesters ADD COLUMN IF NOT EXISTS is_current BOOLEAN NOT NULL DEFAULT FALSE",
"ALTER TABLE semesters ADD COLUMN IF NOT EXISTS closed_at BIGINT",
"CREATE UNIQUE INDEX IF NOT EXISTS one_current_semester ON semesters((TRUE)) WHERE is_current",
"""UPDATE semesters SET is_current=TRUE WHERE id=(SELECT id FROM semesters WHERE status='active'
   ORDER BY start_date DESC, id DESC LIMIT 1) AND NOT EXISTS (SELECT 1 FROM semesters WHERE is_current)""",
# Groups are soft-deleted so memberships, offerings and grades keep a valid reference.
"ALTER TABLE academic_groups ADD COLUMN IF NOT EXISTS deleted_at BIGINT",
# Course offerings can be archived (read-only) instead of deleted.
"ALTER TABLE course_offerings ADD COLUMN IF NOT EXISTS status TEXT NOT NULL DEFAULT 'active'",
"ALTER TABLE course_offerings ADD COLUMN IF NOT EXISTS archived_at BIGINT",
"""DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname='course_offerings_status_check') THEN
   ALTER TABLE course_offerings ADD CONSTRAINT course_offerings_status_check CHECK (status IN ('active','archived'));
   END IF; END $$""",
"ALTER TABLE teacher_assignments_history ADD COLUMN IF NOT EXISTS reason TEXT NOT NULL DEFAULT ''",
# Assessment approval workflow. Assessments that already exist were used for grading,
# so they are recorded as approved; new assessments default to pending.
"ALTER TABLE assessments ADD COLUMN IF NOT EXISTS status TEXT NOT NULL DEFAULT 'approved'",
"ALTER TABLE assessments ALTER COLUMN status SET DEFAULT 'pending'",
"""DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname='assessments_status_check') THEN
   ALTER TABLE assessments ADD CONSTRAINT assessments_status_check CHECK (status IN ('draft','pending','approved','rejected'));
   END IF; END $$""",
"ALTER TABLE assessments ADD COLUMN IF NOT EXISTS scale TEXT NOT NULL DEFAULT 'points'",
"ALTER TABLE assessments ADD COLUMN IF NOT EXISTS reviewed_by BIGINT REFERENCES users(id)",
"ALTER TABLE assessments ADD COLUMN IF NOT EXISTS reviewed_at BIGINT",
"ALTER TABLE assessments ADD COLUMN IF NOT EXISTS review_note TEXT NOT NULL DEFAULT ''",
"ALTER TABLE assessments ADD COLUMN IF NOT EXISTS updated_at BIGINT",
"ALTER TABLE grades ADD COLUMN IF NOT EXISTS updated_by BIGINT REFERENCES users(id)",
"ALTER TABLE audit ADD COLUMN IF NOT EXISTS details TEXT NOT NULL DEFAULT ''",
# Lookup indexes.
"CREATE INDEX IF NOT EXISTS idx_offerings_teacher ON course_offerings(teacher_id)",
"CREATE INDEX IF NOT EXISTS idx_offerings_group ON course_offerings(group_id)",
"CREATE INDEX IF NOT EXISTS idx_memberships_group_current ON group_memberships(group_id) WHERE until_at IS NULL",
"CREATE INDEX IF NOT EXISTS idx_assessments_offering ON assessments(offering_id)",
"CREATE INDEX IF NOT EXISTS idx_grades_student ON grades(student_id)",
"CREATE INDEX IF NOT EXISTS idx_grade_revisions_grade ON grade_revisions(grade_id)",
]


# Version 3 (US13–US21): lesson attendance. Additive only; nothing existing is altered.
MIGRATION_V3 = [
"""CREATE TABLE IF NOT EXISTS attendance_sessions (
 id BIGSERIAL PRIMARY KEY,
 offering_id BIGINT NOT NULL REFERENCES course_offerings(id),
 lesson_date DATE NOT NULL,
 lesson_no SMALLINT NOT NULL DEFAULT 1 CHECK (lesson_no BETWEEN 1 AND 8),
 topic TEXT NOT NULL DEFAULT '',
 created_by BIGINT REFERENCES users(id), created_at BIGINT NOT NULL,
 updated_by BIGINT REFERENCES users(id), updated_at BIGINT NOT NULL,
 UNIQUE (offering_id, lesson_date, lesson_no))""",
"""CREATE TABLE IF NOT EXISTS attendance_records (
 id BIGSERIAL PRIMARY KEY,
 session_id BIGINT NOT NULL REFERENCES attendance_sessions(id),
 student_id BIGINT NOT NULL REFERENCES users(id),
 status TEXT NOT NULL CHECK (status IN ('present','absent','excused')),
 recorded_by BIGINT REFERENCES users(id), recorded_at BIGINT NOT NULL,
 updated_by BIGINT REFERENCES users(id), updated_at BIGINT NOT NULL,
 version INTEGER NOT NULL DEFAULT 1,
 UNIQUE (session_id, student_id))""",
"""CREATE TABLE IF NOT EXISTS attendance_revisions (
 id BIGSERIAL PRIMARY KEY,
 record_id BIGINT NOT NULL REFERENCES attendance_records(id),
 old_status TEXT NOT NULL, new_status TEXT NOT NULL,
 editor_id BIGINT REFERENCES users(id), edited_at BIGINT NOT NULL)""",
"CREATE INDEX IF NOT EXISTS idx_attendance_sessions_offering ON attendance_sessions(offering_id, lesson_date)",
"CREATE INDEX IF NOT EXISTS idx_attendance_records_student ON attendance_records(student_id)",
"CREATE INDEX IF NOT EXISTS idx_attendance_revisions_record ON attendance_revisions(record_id)",
"CREATE INDEX IF NOT EXISTS idx_grades_assessment ON grades(assessment_id)",
]


# Version 4 (final refinement): weighted grading (Pre-Final 60 % / Final Exam 40 %), no assessment approval.
# Additive only. Existing assessments keep every value, grade and revision; they get category NULL and weight NULL
# ("needs setup") instead of an invented weight, and the assigned teacher configures them. The legacy approval
# columns (status, reviewed_by, reviewed_at, review_note) are kept for history but are no longer read.
MIGRATION_V4 = [
"ALTER TABLE assessments ALTER COLUMN status SET DEFAULT 'approved'",
"ALTER TABLE assessments ADD COLUMN IF NOT EXISTS category TEXT",
"ALTER TABLE assessments ADD COLUMN IF NOT EXISTS description TEXT NOT NULL DEFAULT ''",
"ALTER TABLE assessments ADD COLUMN IF NOT EXISTS weight NUMERIC(5,2)",
"ALTER TABLE assessments ADD COLUMN IF NOT EXISTS updated_by BIGINT REFERENCES users(id)",
"""DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname='assessments_category_check') THEN
   ALTER TABLE assessments ADD CONSTRAINT assessments_category_check CHECK (category IS NULL OR category IN ('prefinal','final'));
   END IF; END $$""",
"""DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname='assessments_weight_check') THEN
   ALTER TABLE assessments ADD CONSTRAINT assessments_weight_check CHECK (COALESCE(
     (category IS NULL AND weight IS NULL) OR (category='final' AND weight=40)
     OR (category='prefinal' AND weight > 0 AND weight <= 60), FALSE));
   END IF; END $$""",
"CREATE UNIQUE INDEX IF NOT EXISTS one_final_exam_per_offering ON assessments(offering_id) WHERE category='final'",
"""CREATE TABLE IF NOT EXISTS assessment_revisions (
 id BIGSERIAL PRIMARY KEY,
 assessment_id BIGINT NOT NULL REFERENCES assessments(id),
 editor_id BIGINT REFERENCES users(id), edited_at BIGINT NOT NULL,
 changes TEXT NOT NULL DEFAULT '')""",
"CREATE INDEX IF NOT EXISTS idx_assessment_revisions_assessment ON assessment_revisions(assessment_id)",
]


# Version 5 (QA fixes): server-side requests of the student AI study assistant. Additive only.
# A row is a reservation ('pending') that becomes 'succeeded' or 'failed' after the provider call. It is bound to the
# student and the selected semester, so the dashboard can show the result after POST → 303 → GET without putting the
# advice into the URL or a cookie. Only a successful answer starts the one-minute limit.
MIGRATION_V5 = [
"""CREATE TABLE IF NOT EXISTS student_coach_requests (
 id BIGSERIAL PRIMARY KEY,
 student_id BIGINT NOT NULL REFERENCES users(id),
 semester_id BIGINT,
 status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','succeeded','failed')),
 advice TEXT NOT NULL DEFAULT '',
 titles TEXT NOT NULL DEFAULT '[]',
 created_at BIGINT NOT NULL,
 finished_at BIGINT)""",
"CREATE INDEX IF NOT EXISTS idx_student_coach_requests_student ON student_coach_requests(student_id, created_at)",
]


# Version 6 (university calendar, credits, individual enrollment). Additive only. Existing semesters and subjects get
# NULL for the new values ("not set") instead of invented ones; an administrator fills them in. Existing students keep
# their courses because the group roster stays the default; course_enrollments only adds individual placements.
MIGRATION_V6 = [
# Semester calendar: term, teaching weeks from start_date, and a separate final exam period. end_date stays the last
# day of the semester (teaching weeks + exam period).
"ALTER TABLE semesters ADD COLUMN IF NOT EXISTS term TEXT",
"ALTER TABLE semesters ADD COLUMN IF NOT EXISTS teaching_weeks SMALLINT",
"ALTER TABLE semesters ADD COLUMN IF NOT EXISTS exam_start DATE",
"ALTER TABLE semesters ADD COLUMN IF NOT EXISTS exam_end DATE",
"""DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname='semesters_calendar_check') THEN
   ALTER TABLE semesters ADD CONSTRAINT semesters_calendar_check CHECK (
     (term IS NULL OR term IN ('autumn','spring','other'))
     AND (teaching_weeks IS NULL OR teaching_weeks BETWEEN 1 AND 30)
     AND ((exam_start IS NULL) = (exam_end IS NULL))
     AND (exam_end IS NULL OR (exam_end >= exam_start AND exam_end <= end_date AND exam_start >= start_date)));
   END IF; END $$""",
# Subject: academic credits and planned contact hours are separate values (credits are not class hours).
"ALTER TABLE subjects ADD COLUMN IF NOT EXISTS credits NUMERIC(4,1)",
"ALTER TABLE subjects ADD COLUMN IF NOT EXISTS contact_hours NUMERIC(6,2)",
"""DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname='subjects_credits_check') THEN
   ALTER TABLE subjects ADD CONSTRAINT subjects_credits_check CHECK (
     (credits IS NULL OR (credits > 0 AND credits <= 60)) AND (contact_hours IS NULL OR (contact_hours > 0 AND contact_hours <= 2000)));
   END IF; END $$""",
# Individual enrollment of a student into one course offering (another group's section) without changing the
# student's academic group. subject_id/semester_id copy the offering's (which never change) so one active enrollment
# per student, subject and semester is enforced by a unique index. Withdrawn rows are kept as history.
"""CREATE TABLE IF NOT EXISTS course_enrollments (
 id BIGSERIAL PRIMARY KEY,
 offering_id BIGINT NOT NULL REFERENCES course_offerings(id),
 student_id BIGINT NOT NULL REFERENCES users(id),
 subject_id BIGINT NOT NULL REFERENCES subjects(id),
 semester_id BIGINT NOT NULL REFERENCES semesters(id),
 source TEXT NOT NULL DEFAULT 'individual' CHECK (source IN ('individual','retake')),
 status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active','withdrawn')),
 note TEXT NOT NULL DEFAULT '',
 created_by BIGINT REFERENCES users(id), created_at BIGINT NOT NULL,
 ended_by BIGINT REFERENCES users(id), ended_at BIGINT,
 CHECK ((status='active') = (ended_at IS NULL)))""",
"""CREATE UNIQUE INDEX IF NOT EXISTS one_active_enrollment_per_subject
 ON course_enrollments(student_id, subject_id, semester_id) WHERE status='active'""",
"CREATE INDEX IF NOT EXISTS idx_course_enrollments_offering ON course_enrollments(offering_id) WHERE status='active'",
]


# Version 7 (stage 2: schedule). Additive only. class_slots are weekly patterns of one course offering; class_sessions
# are the dated classes generated from them (week_no counts teaching weeks from the semester start). A session can be
# cancelled or moved without losing its identity, so attendance recorded for it stays attached:
# attendance_sessions.class_session_id links the attendance sheet to the scheduled class. Attendance recorded before
# scheduling existed has no link and stays exactly as it was.
MIGRATION_V7 = [
"""CREATE TABLE IF NOT EXISTS class_slots (
 id BIGSERIAL PRIMARY KEY,
 offering_id BIGINT NOT NULL REFERENCES course_offerings(id),
 weekday SMALLINT NOT NULL CHECK (weekday BETWEEN 0 AND 6),
 start_time TIME NOT NULL, end_time TIME NOT NULL,
 room TEXT NOT NULL,
 class_type TEXT NOT NULL CHECK (class_type IN ('lecture','practice','lab','seminar')),
 week_from SMALLINT NOT NULL, week_to SMALLINT NOT NULL,
 week_pattern TEXT NOT NULL DEFAULT 'all' CHECK (week_pattern IN ('all','odd','even')),
 status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active','removed')),
 created_by BIGINT REFERENCES users(id), created_at BIGINT NOT NULL,
 updated_by BIGINT REFERENCES users(id), updated_at BIGINT NOT NULL,
 CHECK (end_time > start_time), CHECK (week_from >= 1 AND week_to >= week_from AND week_to <= 30))""",
"""CREATE UNIQUE INDEX IF NOT EXISTS one_active_slot
 ON class_slots(offering_id, weekday, start_time, week_from, week_to, week_pattern) WHERE status='active'""",
"CREATE INDEX IF NOT EXISTS idx_class_slots_offering ON class_slots(offering_id)",
"""CREATE TABLE IF NOT EXISTS class_sessions (
 id BIGSERIAL PRIMARY KEY,
 offering_id BIGINT NOT NULL REFERENCES course_offerings(id),
 slot_id BIGINT REFERENCES class_slots(id),
 week_no SMALLINT,
 session_date DATE NOT NULL, start_time TIME NOT NULL, end_time TIME NOT NULL,
 room TEXT NOT NULL,
 class_type TEXT NOT NULL CHECK (class_type IN ('lecture','practice','lab','seminar')),
 status TEXT NOT NULL DEFAULT 'scheduled' CHECK (status IN ('scheduled','cancelled')),
 cancel_reason TEXT NOT NULL DEFAULT '',
 moved BOOLEAN NOT NULL DEFAULT FALSE,
 original_date DATE, original_start TIME, original_end TIME,
 created_at BIGINT NOT NULL, updated_by BIGINT REFERENCES users(id), updated_at BIGINT NOT NULL,
 CHECK (end_time > start_time))""",
# One dated session per slot and teaching week: regenerating the timetable can never duplicate a session.
"CREATE UNIQUE INDEX IF NOT EXISTS one_session_per_slot_week ON class_sessions(slot_id, week_no) WHERE slot_id IS NOT NULL",
"CREATE INDEX IF NOT EXISTS idx_class_sessions_offering ON class_sessions(offering_id, session_date)",
"CREATE INDEX IF NOT EXISTS idx_class_sessions_date ON class_sessions(session_date)",
"ALTER TABLE attendance_sessions ADD COLUMN IF NOT EXISTS class_session_id BIGINT REFERENCES class_sessions(id)",
"CREATE UNIQUE INDEX IF NOT EXISTS one_attendance_per_class_session ON attendance_sessions(class_session_id) WHERE class_session_id IS NOT NULL",
]


# Version 8 (stage 3: absence and retakes). Additive only. A course's weekly schedule counts for absence only once an
# administrator confirms it is complete (schedule_confirmed_*). course_outcomes records, when a semester is closed, the
# absence figures, the grade state and the course outcome of each student; reopening the semester supersedes them
# (kept as history) so they are recalculated on the next close. retake_enrollments is the admin's list of required
# retakes: one row per recorded outcome (unique), linked to the next-semester enrollment once an admin places the student.
MIGRATION_V8 = [
"ALTER TABLE course_offerings ADD COLUMN IF NOT EXISTS schedule_confirmed_at BIGINT",
"ALTER TABLE course_offerings ADD COLUMN IF NOT EXISTS schedule_confirmed_by BIGINT REFERENCES users(id)",
"ALTER TABLE course_offerings ADD COLUMN IF NOT EXISTS schedule_confirmed_minutes INTEGER",
"""CREATE TABLE IF NOT EXISTS course_outcomes (
 id BIGSERIAL PRIMARY KEY,
 offering_id BIGINT NOT NULL REFERENCES course_offerings(id),
 student_id BIGINT NOT NULL REFERENCES users(id),
 subject_id BIGINT NOT NULL REFERENCES subjects(id),
 semester_id BIGINT NOT NULL REFERENCES semesters(id),
 absence_state TEXT NOT NULL CHECK (absence_state IN ('not_set','incomplete','calculated')),
 missed_minutes INTEGER NOT NULL DEFAULT 0, total_minutes INTEGER NOT NULL DEFAULT 0,
 retake_required BOOLEAN NOT NULL DEFAULT FALSE,
 grade_state TEXT NOT NULL DEFAULT '', grade_pct NUMERIC(7,3), grade_passed BOOLEAN,
 outcome TEXT NOT NULL CHECK (outcome IN ('retake','passed','failed','no_final')),
 credits NUMERIC(4,1), credits_earned BOOLEAN NOT NULL DEFAULT FALSE,
 recorded_at BIGINT NOT NULL, recorded_by BIGINT REFERENCES users(id), superseded_at BIGINT)""",
"CREATE UNIQUE INDEX IF NOT EXISTS one_live_outcome ON course_outcomes(offering_id, student_id) WHERE superseded_at IS NULL",
"CREATE INDEX IF NOT EXISTS idx_course_outcomes_student ON course_outcomes(student_id, subject_id)",
"""CREATE TABLE IF NOT EXISTS retake_enrollments (
 id BIGSERIAL PRIMARY KEY,
 outcome_id BIGINT NOT NULL UNIQUE REFERENCES course_outcomes(id),
 student_id BIGINT NOT NULL REFERENCES users(id),
 subject_id BIGINT NOT NULL REFERENCES subjects(id),
 from_offering_id BIGINT NOT NULL REFERENCES course_offerings(id),
 to_offering_id BIGINT REFERENCES course_offerings(id),
 to_enrollment_id BIGINT REFERENCES course_enrollments(id),
 status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','enrolled','void')),
 created_at BIGINT NOT NULL, enrolled_by BIGINT REFERENCES users(id), enrolled_at BIGINT,
 CHECK ((status='enrolled') = (to_offering_id IS NOT NULL)))""",
"CREATE INDEX IF NOT EXISTS idx_retake_student ON retake_enrollments(student_id)",
"CREATE INDEX IF NOT EXISTS idx_retake_to_offering ON retake_enrollments(to_offering_id)",
]

# Version 9 (stage 4: GPA). Additive only. GPA uses the credits of the course attempt, so a later change of a subject's
# credits must not rewrite history: credits_frozen keeps the credits of a course whose semester is closed. Existing closed
# semesters are frozen once with the credits the subject has now; unknown (NULL) credits stay NULL, never invented.
MIGRATION_V9 = [
"ALTER TABLE course_offerings ADD COLUMN IF NOT EXISTS credits_frozen NUMERIC(4,1)",
"""UPDATE course_offerings o SET credits_frozen=sub.credits FROM subjects sub, semesters s
 WHERE sub.id=o.subject_id AND s.id=o.semester_id AND s.status='closed' AND o.credits_frozen IS NULL AND sub.credits IS NOT NULL""",
]

# Version 10: chat of the student AI study assistant. Additive only. A request row with a question is one chat turn
# (question and answer) of that student and semester; rows without a question stay "What should I improve?" requests.
MIGRATION_V10 = [
"ALTER TABLE student_coach_requests ADD COLUMN IF NOT EXISTS question TEXT",
]


# Version 11: retake reasons. Additive only. A subject must be repeated when, at semester close, absence is above 30 %
# or the confirmed final course grade is below 50 % (or both). retake_reason ('absence', 'grade', 'both') says which; it is
# NULL for every outcome that is not a retake. Existing retakes (all created by the absence rule) get 'absence', or 'both'
# when their recorded final grade is also below 50 %. Only the new column is filled; no grade, attendance or outcome changes.
# Older closed outcomes recorded as 'failed' (final grade below 50 %) are NOT converted here: an administrator does that
# explicitly with `python app.py reconcile-retakes` (dry run first), see docs/retakes.md.
MIGRATION_V11 = [
"ALTER TABLE course_outcomes ADD COLUMN IF NOT EXISTS retake_reason TEXT",
"""UPDATE course_outcomes SET retake_reason = CASE WHEN grade_state='final' AND grade_pct < 50 THEN 'both' ELSE 'absence' END
 WHERE outcome='retake' AND retake_reason IS NULL""",
]


def migrate(c):
    for statement in (MIGRATION + MIGRATION_V2 + MIGRATION_V3 + MIGRATION_V4 + MIGRATION_V5 + MIGRATION_V6
                      + MIGRATION_V7 + MIGRATION_V8 + MIGRATION_V9 + MIGRATION_V10 + MIGRATION_V11):
        c.execute(statement)


# ---------------------------------------------------------------------------
# Validation helpers
# ---------------------------------------------------------------------------
class FormError(HTTPException):
    """A user-correctable form problem. The app shows it as a message on `back`."""
    def __init__(self, status_code, detail, back=None):
        super().__init__(status_code, detail)
        self.back = back


MAX_POINTS = Decimal('10000')


def score_value(s, maximum):
    """Parse a score: numeric, 0..maximum, up to two decimals. Comma decimals accepted."""
    try:
        text = str(s).strip().replace(',', '.')
        if not text:
            raise ValueError
        v = Decimal(text)
        if not v.is_finite() or v.as_tuple().exponent < -2 or not 0 <= v <= Decimal(str(maximum)):
            raise ValueError
        return v
    except (InvalidOperation, ValueError, TypeError):
        raise HTTPException(400, _('Score must be a number between 0 and {maximum} (up to two decimals).', maximum=fmt_num(maximum)))


def max_score_value(s):
    try:
        text = str(s).strip().replace(',', '.')
        v = Decimal(text)
        if not v.is_finite() or v.as_tuple().exponent < -2 or not 0 < v <= MAX_POINTS:
            raise ValueError
        return v
    except (InvalidOperation, ValueError, TypeError):
        raise HTTPException(400, _('Maximum score must be a number above 0 and at most 10000 (up to two decimals).'))


def weight_value(s):
    """Pre-Final weight in percent of the course grade: above 0, at most 60, up to two decimals."""
    try:
        v = Decimal(str(s).strip().replace(',', '.').rstrip('%').strip())
        if not v.is_finite() or v.as_tuple().exponent < -2 or not 0 < v <= Decimal('60'):
            raise ValueError
        return v
    except (InvalidOperation, ValueError, TypeError):
        raise HTTPException(400, _('Weight must be a number above 0 and at most 60 (percent of the course grade).'))


def fmt_num(v):
    """82.50 -> 82.5, 100.00 -> 100."""
    if v is None:
        return ''
    try:
        d = Decimal(str(v))
    except InvalidOperation:
        return str(v)
    text = format(d.quantize(Decimal('0.01')), 'f')
    return text.rstrip('0').rstrip('.') if '.' in text else text


def read_student_emails(filename, data):
    if len(data) > 1024 * 1024:
        raise HTTPException(400, _('File must be smaller than 1MB.'))
    filename = (filename or '').lower()
    if filename.endswith('.csv'):
        try:
            rows = list(csv.reader(io.StringIO(data.decode('utf-8-sig'))))
        except (UnicodeDecodeError, csv.Error):
            raise HTTPException(400, _('CSV must be UTF-8.'))
        values = [x[0].strip().lower() for x in rows if x and x[0].strip()]
    elif filename.endswith('.xlsx'):
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as z:
                if len(z.namelist()) > 100 or sum(f.file_size for f in z.infolist()) > 8 * 1024 * 1024:
                    raise ValueError('Oversized spreadsheet')
                ns = {'m': 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'}
                strings = []
                if 'xl/sharedStrings.xml' in z.namelist():
                    root = ET.fromstring(z.read('xl/sharedStrings.xml'))
                    strings = [''.join(t.text or '' for t in x.findall('.//m:t', ns)) for x in root.findall('m:si', ns)]
                sheets = sorted((n for n in z.namelist() if re.fullmatch(r'xl/worksheets/sheet\d+\.xml', n)),
                                key=lambda n: int(re.search(r'(\d+)\.xml$', n).group(1)))
                if not sheets:
                    raise ValueError('No worksheet')
                root = ET.fromstring(z.read(sheets[0]))
                values = []
                for row in root.findall('.//m:sheetData/m:row', ns):
                    cell = next((x for x in row.findall('m:c', ns) if re.fullmatch(r'A\d+', x.attrib.get('r', 'A1'))), None)
                    if cell is None:
                        continue
                    value = cell.find('m:v', ns)
                    if cell.attrib.get('t') == 'inlineStr':
                        txt = ''.join(n.text or '' for n in cell.findall('.//m:t', ns))
                    else:
                        txt = value.text if value is not None else ''
                        if cell.attrib.get('t') == 's':
                            txt = strings[int(txt)]
                    if txt and txt.strip():
                        values.append(txt.strip().lower())
        except (ValueError, KeyError, IndexError, ET.ParseError, zipfile.BadZipFile):
            raise HTTPException(400, _('Invalid XLSX file.'))
    else:
        raise HTTPException(400, _('Use a CSV or XLSX file with student emails in the first column.'))
    values = [v for v in values if v not in ('email', 'e-mail', 'student email', 'student_email')]
    if len(values) > 500 or not values:
        raise HTTPException(400, _('Import 1–500 student emails.'))
    if len(set(values)) != len(values):
        raise HTTPException(400, _('The file contains duplicate emails. No changes saved.'))
    bad = [v for v in values if not re.fullmatch(r'[^\s@]+@[^\s@]+\.[^\s@]+', v)]
    if bad:
        raise HTTPException(400, _('Invalid email in file: {items}. No changes saved.', items=', '.join(bad[:5])))
    return values


def normalize_subject_code(code):
    """Accept common course-code separators while storing a predictable identifier."""
    return re.sub(r'\s+', '-', (code or '').strip().upper())


def subject_form_error(name, code, description):
    """Return a field-specific message instead of a raw invalid-form response."""
    if not 2 <= len(name) <= 120:
        return _('Subject name must have 2–120 characters.')
    if not re.fullmatch(r'[A-Z0-9_.+\-]{2,32}', code):
        return _('Code must have 2–32 Latin letters, numbers, spaces, or . _ + - (for example CS101 or MATH-102).')
    if len(description) > 2000:
        return _('Description must be at most 2000 characters.')
    return None


# ---------------------------------------------------------------------------
# University calendar and credits
# ---------------------------------------------------------------------------
TERMS = {'autumn': N_('Autumn'), 'spring': N_('Spring'), 'other': N_('Other')}  # shown with _()
DEFAULT_TEACHING_WEEKS = 15


def default_autumn_start(today):
    """September 1 of the coming autumn (this year's if it has not passed yet)."""
    sep1 = date(today.year, 9, 1)
    return sep1 if today <= sep1 else date(today.year + 1, 9, 1)


def teaching_end(start, weeks):
    """Last day of the teaching weeks: week 1 starts on `start`."""
    return start + timedelta(days=int(weeks) * 7 - 1)


def _opt_date(text, name):
    text = (text or '').strip()
    if not text:
        return None
    try:
        return date.fromisoformat(text)
    except ValueError:
        raise ValueError(name)


def semester_calendar(term='', start_date='', teaching_weeks='', exam_start='', exam_end='', end_date='', today=None):
    """Validate the semester form and fill in defaults. Returns a dict or raises ValueError with a readable message.

    * Autumn defaults to September 1; every term with a type defaults to 15 teaching weeks.
    * The final exam period is separate: it starts after the last teaching day.
    * end_date (last day of the semester) defaults to the end of the exam period, else of the teaching weeks.
    * Without a term or teaching weeks (the previous form), only start and end dates are stored (nothing invented).
    """
    term = (term or '').strip().lower()
    if term and term not in TERMS:
        raise ValueError(_('Choose Autumn, Spring or Other as the term.'))
    start = _opt_date(start_date, _('Enter a valid start date.'))
    if start is None:
        if term != 'autumn':
            raise ValueError(_('Enter a valid start date.'))
        start = default_autumn_start(today or date.today())
    weeks_text = str(teaching_weeks or '').strip()
    if weeks_text:
        if not weeks_text.isdigit() or not 1 <= int(weeks_text) <= 30:
            raise ValueError(_('Teaching weeks must be a whole number from 1 to 30.'))
        weeks = int(weeks_text)
    else:
        weeks = DEFAULT_TEACHING_WEEKS if term else None
    ex_start, ex_end = _opt_date(exam_start, _('Enter a valid exam start date.')), _opt_date(exam_end, _('Enter a valid exam end date.'))
    if (ex_start is None) != (ex_end is None):
        raise ValueError(_('Enter both the first and the last day of the final exam period, or leave both empty.'))
    t_end = teaching_end(start, weeks) if weeks else None
    if ex_start:
        if ex_end < ex_start:
            raise ValueError(_('The exam period must end on or after it starts.'))
        if t_end and ex_start <= t_end:
            raise ValueError(_('The final exam period must start after the last teaching day ({date}). Exams are not part '
                               'of the {n} teaching weeks.', date=t_end.isoformat(), n=weeks))
        if ex_start < start:
            raise ValueError(_('The exam period cannot start before the semester.'))
    end = _opt_date(end_date, _('Enter a valid end date.'))
    if end is None:
        end = ex_end or t_end
        if end is None:
            raise ValueError(_('Enter the end date, or the number of teaching weeks.'))
    if end < start:
        raise ValueError(_('End date must be on or after the start date.'))
    latest = max(d for d in (start, t_end, ex_end) if d)
    if end < latest:
        raise ValueError((_('The semester end date ({end}) must be on or after {latest} (end of the exam period).', end=end.isoformat(), latest=latest.isoformat())
                          if latest == ex_end else
                          _('The semester end date ({end}) must be on or after {latest} (end of the teaching weeks).', end=end.isoformat(), latest=latest.isoformat())))
    return {'term': term or None, 'start': start, 'weeks': weeks, 'exam_start': ex_start, 'exam_end': ex_end, 'end': end,
            'teaching_end': t_end}


def calendar_info(s):
    """Display data for a semester row: teaching period and exam period, or what is still missing."""
    weeks = s.get('teaching_weeks')
    return {'term': TERMS.get(s.get('term') or '', None), 'weeks': weeks,
            'teaching_end': teaching_end(s['start_date'], weeks) if weeks else None,
            'exam_start': s.get('exam_start'), 'exam_end': s.get('exam_end'), 'complete': bool(weeks)}


def _decimal_field(text, label, maximum, places):
    text = str(text or '').strip().replace(',', '.')
    if not text:
        return None
    try:
        v = Decimal(text)
        if not v.is_finite() or v.as_tuple().exponent < -places or not 0 < v <= maximum:
            raise ValueError
        return v
    except (InvalidOperation, ValueError):
        raise ValueError(_n('{label} must be a number above 0 and at most {maximum} (up to {n} decimal), or empty if not known yet.',
                            '{label} must be a number above 0 and at most {maximum} (up to {n} decimals), or empty if not known yet.',
                            places, label=_(label), maximum=maximum))


def credits_value(text):
    """Academic credits (e.g. ECTS): optional, above 0, at most 60, one decimal."""
    return _decimal_field(text, 'Credits', Decimal('60'), 1)


def contact_hours_value(text):
    """Planned contact hours for the whole semester: optional, above 0, at most 2000, two decimals."""
    return _decimal_field(text, 'Planned contact hours', Decimal('2000'), 2)


def writable_reason(o):
    """Why grades/assessments of an offering are read-only, or None when editable."""
    if o.get('semester_status') == 'closed':
        return N_('The semester is closed. Grades are read-only.')
    if o.get('semester_status') != 'active':
        return N_('The semester is not open yet. An administrator must open it before grading.')
    if o.get('status', 'active') != 'active':
        return N_('This course is archived. Grades are read-only.')
    if o.get('archived_at') is not None:
        return N_('The subject is archived. Grades are read-only.')
    if o.get('group_id') is None or o.get('group_deleted_at') is not None:
        return N_('The group of this course was deleted. Grades are read-only.')
    return None


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------
OFFERING_SQL = '''SELECT o.*, s.status semester_status, s.label semester_label, s.label,
    s.start_date, s.end_date, sub.name subject_name, sub.code subject_code, sub.description,
    sub.archived_at, g.group_code, g.deleted_at group_deleted_at, t.full_name teacher_name
    FROM course_offerings o JOIN semesters s ON s.id=o.semester_id
    JOIN subjects sub ON sub.id=o.subject_id
    LEFT JOIN academic_groups g ON g.id=o.group_id
    LEFT JOIN users t ON t.id=o.teacher_id WHERE o.id=%s'''

APPROVED_TEACHER_SQL = ("SELECT id,full_name FROM users WHERE id=%s AND role='teacher' AND verified "
                        "AND teacher_status='approved' AND NOT blocked")


# ---------------------------------------------------------------------------
# Read-only queries shared by pages
# ---------------------------------------------------------------------------
def student_courses(c, student_id):
    """Active courses the student is currently on the roster of: their group's sections, except subjects where an
    administrator placed them individually in another group's section (shown with `individual` set)."""
    import performance as perf
    return c.execute('''SELECT o.id,sub.code,sub.name,s.label,s.status semester_status,s.is_current,
        o.group_code_snapshot,t.full_name teacher_name,
        (SELECT COUNT(*) FROM assessments a WHERE a.offering_id=o.id) assessments,
        EXISTS (SELECT 1 FROM course_enrollments e WHERE e.offering_id=o.id AND e.student_id=%(sid)s
           AND e.status='active') individual
        FROM course_offerings o
        JOIN subjects sub ON sub.id=o.subject_id JOIN semesters s ON s.id=o.semester_id
        LEFT JOIN users t ON t.id=o.teacher_id
        WHERE o.status='active' AND sub.archived_at IS NULL AND ''' + perf.enrolled_sql('%(sid)s') + '''
        ORDER BY s.is_current DESC, s.start_date DESC, sub.code''', {'sid': student_id}).fetchall()

def student_grades(c, student_id):
    """Every grade of the student, including earlier groups and closed semesters."""
    return c.execute('''SELECT g.id grade_id,g.score,g.version,g.updated_at,a.id assessment_id,a.title,a.kind,a.category,
        a.weight,a.max_score,
        o.id offering_id,sub.code,sub.name,s.label,o.group_code_snapshot,t.full_name teacher_name,
        (SELECT COUNT(*) FROM grade_revisions r WHERE r.grade_id=g.id) revisions
        FROM grades g JOIN assessments a ON a.id=g.assessment_id
        JOIN course_offerings o ON o.id=a.offering_id JOIN subjects sub ON sub.id=o.subject_id
        JOIN semesters s ON s.id=o.semester_id LEFT JOIN users t ON t.id=o.teacher_id
        WHERE g.student_id=%s ORDER BY s.start_date DESC, sub.code, a.id''', (student_id,)).fetchall()

def student_course_detail(c, student_id, offering_ids):
    """Assessments of the given offerings with this student's score (or none)."""
    if not offering_ids:
        return {}
    rows = c.execute('''SELECT a.id,a.offering_id,a.title,a.kind,a.category,a.weight,a.description,a.max_score,
        g.id grade_id,g.score,g.updated_at,
        (SELECT COUNT(*) FROM grade_revisions r WHERE r.grade_id=g.id) revisions
        FROM assessments a LEFT JOIN grades g ON g.assessment_id=a.id AND g.student_id=%s
        WHERE a.offering_id=ANY(%s) ORDER BY (a.category IS NULL), (a.category='final'), a.id''', (student_id, list(offering_ids))).fetchall()
    out = {}
    for r in rows:
        out.setdefault(r['offering_id'], []).append(r)
    return out



def current_semester_row(c):
    return c.execute('SELECT * FROM semesters WHERE is_current LIMIT 1').fetchone()


def current_group_row(c, student_id):
    return c.execute('''SELECT g.id,g.group_code,m.since_at FROM group_memberships m JOIN academic_groups g ON g.id=m.group_id
        WHERE m.student_id=%s AND m.until_at IS NULL''', (student_id,)).fetchone()


def teacher_courses(c, teacher_id):
    import performance as perf
    rows = c.execute('''SELECT o.id,o.status,sub.code,sub.name,sub.archived_at,s.label,s.status semester_status,
        o.group_code_snapshot,g.deleted_at group_deleted_at,o.group_id,
        ''' + perf.roster_count_sql() + ''' students,
        (SELECT COUNT(*) FROM assessments a WHERE a.offering_id=o.id) assessments,
        (SELECT COALESCE(SUM(a.weight),0) FROM assessments a WHERE a.offering_id=o.id AND a.category='prefinal') prefinal_weight,
        EXISTS (SELECT 1 FROM assessments a WHERE a.offering_id=o.id AND a.category='final') has_final,
        (SELECT COUNT(*) FROM assessments a WHERE a.offering_id=o.id AND a.category IS NULL) unconfigured,
        (SELECT COUNT(*) FROM grades gr JOIN assessments a ON a.id=gr.assessment_id WHERE a.offering_id=o.id) grade_count
        FROM course_offerings o JOIN subjects sub ON sub.id=o.subject_id JOIN semesters s ON s.id=o.semester_id
        LEFT JOIN academic_groups g ON g.id=o.group_id WHERE o.teacher_id=%s
        ORDER BY (o.status='active' AND s.status<>'closed') DESC, s.start_date DESC, sub.code''', (teacher_id,)).fetchall()
    return [dict(r, structure_complete=structure_complete(r)) for r in rows]


def structure_complete(row):
    """Course row from teacher_courses(): Pre-Final weights total 60 and a Final Exam exists."""
    import performance as perf
    return Decimal(str(row['prefinal_weight'])) == perf.PREFINAL_WEIGHT and bool(row['has_final'])


def course_rows(rec, gpa=None):
    """Course performance table rows: Pre-Final and Final Exam points come from the graded, counted assessments of
    each course (None while nothing in that part is graded, never zero); grade points from the GPA rules."""
    points = {r['offering']['id']: r for r in (gpa or {}).get('semester_rows', [])}
    rows = []
    for cr in rec['courses']:
        parts = {}
        for key in ('prefinal', 'final'):
            got = [a['contribution'] for a in cr['assessments'] if a['category'] == key and a['graded'] and a['counted']]
            parts[key] = sum(got) if got else None
        g = points.get(cr['offering']['id'])
        rows.append({'cr': cr, 'prefinal': parts['prefinal'], 'final': parts['final'],
                     'points': g['points'] if g else None})
    return rows


def recent_grades(rec, n=6):
    """Latest recorded grades of a student record (graded assessments only), newest first."""
    items = [(cr, a) for cr in rec['courses'] for a in cr['assessments'] if a['graded']]
    items.sort(key=lambda x: x[1].get('updated_at') or x[1].get('graded_at') or 0, reverse=True)
    return items[:n]


def student_overview(c, sid, semester=0):
    """Academic summary of one student for the selected (default: current) semester."""
    import performance as perf
    import gpa as gpa_rules
    semesters = perf.student_semesters(c, sid)
    sem = perf.pick_semester(c, semesters, semester)
    rec = perf.student_record(c, sid, sem['id']) if sem else perf.build_record(c, sid, [])
    gpa = gpa_rules.student_gpa(c, sid, sem['id'] if sem else None)
    active = sum(1 for cr in rec['courses'] if cr['offering']['status'] == 'active' and cr['offering']['semester_status'] != 'closed')
    return {'perf_semesters': semesters, 'perf_semester': sem, 'perf': rec, 'gpa': gpa, 'active_courses': active,
            'course_rows': course_rows(rec, gpa), 'recent': recent_grades(rec)}


def offering_stats(c, offerings):
    """Per-course and per-group averages and at-risk students over the current rosters of the given offerings.
    Course average = mean of the students' course percentages (final or provisional; students without graded work
    are skipped, never counted as zero). Risk flags are the existing ones (low grade below 60%, absence above 30%)."""
    import performance as perf
    by_course, by_group, low, absent, students = [], {}, [], [], {}
    att = {'present': 0, 'absent': 0, 'excused': 0}
    rosters = [(o, perf.offering_roster(c, o['id'])) for o in offerings]
    # One record per student over all of their listed courses (each course is still computed on its own), instead of
    # one per student and course: the admin overview otherwise ran thousands of queries with ~200 users.
    per_student = {}
    for o, roster in rosters:
        for s in roster:
            per_student.setdefault(s['id'], []).append(o)
    records = {}
    for sid, offs in per_student.items():
        for cr in perf.build_record(c, sid, offs)['courses']:
            records[(sid, cr['offering']['id'])] = cr
    for o, roster in rosters:
        avgs = []
        for s in roster:
            cr = records[(s['id'], o['id'])]
            flags = students.setdefault(s['id'], set())
            for k in att:
                att[k] += cr['att'][k]
            if cr['average'] is not None:
                avgs.append(cr['average'])
            if cr['low_grade']:
                low.append({'student': s, 'offering': o, 'cr': cr})
                flags.add('grade')
            if cr['low_attendance']:
                absent.append({'student': s, 'offering': o, 'cr': cr})
                flags.add('attendance')
        by_course.append({'offering': o, 'students': len(roster), 'average': perf.mean(avgs), 'graded': len(avgs)})
        by_group.setdefault(o['group_code_snapshot'] or '—', []).extend(avgs)
    risk = {'ok': sum(1 for f in students.values() if not f), 'grade': sum(1 for f in students.values() if f == {'grade'}),
            'attendance': sum(1 for f in students.values() if f == {'attendance'}),
            'both': sum(1 for f in students.values() if len(f) == 2)}
    return {'by_course': by_course,
            'by_group': [{'group': k, 'average': perf.mean(v), 'graded': len(v)} for k, v in sorted(by_group.items())],
            'student_total': len(students), 'at_risk': sum(1 for f in students.values() if f), 'risk': risk,
            'average': perf.mean([r['average'] for r in by_course if r['average'] is not None]),
            'low_students': low, 'absent_students': absent, 'att': att,
            'attendance': perf.attendance_pct(att['present'], att['absent'])}


def active_offerings(c, ids):
    import performance as perf
    return c.execute('SELECT ' + perf.OFFERING_COLUMNS + ' ' + perf.OFFERING_FROM +
                     ' WHERE o.id=ANY(%(ids)s) ORDER BY sub.code, o.group_code_snapshot', {'ids': ids or [0]}).fetchall()


def teacher_overview(c, tid):
    """Teaching summary over the teacher's own active courses (open semesters) only."""
    import performance as perf
    rows = teacher_courses(c, tid)
    active = [r for r in rows if r['status'] == 'active' and r['semester_status'] != 'closed']
    ids = [r['id'] for r in active]
    offerings = active_offerings(c, ids)
    out = offering_stats(c, offerings)
    missing = c.execute('''SELECT a.id,a.title,a.category,a.max_score,o.id offering_id,sub.code,sub.name,o.group_code_snapshot,
            ''' + perf.roster_count_sql() + ''' roster,
            (SELECT COUNT(*) FROM grades g WHERE g.assessment_id=a.id) graded
            FROM assessments a JOIN course_offerings o ON o.id=a.offering_id JOIN subjects sub ON sub.id=o.subject_id
            WHERE o.id=ANY(%(ids)s) AND a.max_score>0 ORDER BY a.id''', {'ids': ids or [0]}).fetchall()
    missing = [dict(m, missing=m['roster'] - m['graded']) for m in missing if m['roster'] > m['graded']]
    missing.sort(key=lambda m: -m['missing'])
    activity = c.execute('''SELECT a.action,a.details,a.created_at FROM audit a
        WHERE a.actor_id=%s AND (a.action LIKE 'grade.%%' OR a.action LIKE 'assessment.%%')
        ORDER BY a.id DESC LIMIT 8''', (tid,)).fetchall()
    out.update({'courses': active, 'group_total': len({o['group_id'] for o in offerings if o['group_id']}),
                'missing': missing[:8], 'missing_total': len(missing), 'activity': activity})
    return out


def overview_data(c, u, semester=0, child=0):
    """Data for the role overview on /dashboard (read-only)."""
    out = {'semester': current_semester_row(c)}
    if u['role'] == 'teacher':
        out.update(teacher_overview(c, u['id']))
    elif u['role'] == 'student':
        out['group'] = current_group_row(c, u['id'])
        out.update(student_overview(c, u['id'], semester))
    elif u['role'] == 'parent':
        kids = c.execute('''SELECT u.id,u.full_name,u.email FROM parent_links l JOIN users u ON u.id=l.student_id
            WHERE l.parent_id=%s AND u.role='student' ORDER BY u.full_name''', (u['id'],)).fetchall()
        out['children'] = kids
        # Only a linked child can be selected; anything else falls back to the first linked child.
        sel = next((k for k in kids if k['id'] == child), kids[0] if kids else None)
        out['child'] = sel
        if sel:
            out['child_group'] = current_group_row(c, sel['id'])
            out.update(student_overview(c, sel['id'], semester))
    return out


def install(app, db, view, require, guard, now, audit, go):
    def admin(req):
        return require(req, 'admin')

    def do_audit(c, u, action, target, details=''):
        if details:
            audit(c, u['id'], action, target, details)
        else:
            audit(c, u['id'], action, target)

    def notice(req, text):
        req.session['academic_notice'] = text

    def load_offering(c, oid, lock=False):
        o = c.execute(OFFERING_SQL + (' FOR UPDATE OF o' if lock else ''), (oid,)).fetchone()
        if not o:
            raise HTTPException(404, _('Course not found'))
        return o

    def teacher_offering(c, oid, uid, lock=False):
        o = load_offering(c, oid, lock)
        if o['teacher_id'] != uid:
            raise HTTPException(403, _('Only the teacher currently assigned to this course can do this.'))
        return o

    def ensure_writable(o, back):
        reason = writable_reason(o)
        if reason:
            raise FormError(409, _(reason), back)

    def roster(c, offering_id):
        import performance as perf
        return perf.offering_roster(c, offering_id)

    def on_roster(c, offering_id, student_id):
        import performance as perf
        return perf.on_roster(c, offering_id, student_id)

    def sync_retakes(c, u, student_ids=None):
        """Pending/Enrolled status of retakes follows the real enrollment (see absence.sync_retakes)."""
        import absence
        absence.sync_retakes(c, now(), u['id'] if u else None, student_ids)

    def set_membership(c, student_id, group_id, timestamp):
        """Add or transfer a student. Returns 'added', 'transferred' or 'unchanged'."""
        st = c.execute("SELECT id FROM users WHERE id=%s AND role='student' AND NOT blocked", (student_id,)).fetchone()
        grp = c.execute('SELECT group_code FROM academic_groups WHERE id=%s AND deleted_at IS NULL', (group_id,)).fetchone()
        if not st or not grp:
            raise FormError(400, _('Choose an active student and an existing group.'))
        cur = c.execute('SELECT id,group_id FROM group_memberships WHERE student_id=%s AND until_at IS NULL FOR UPDATE',
                        (student_id,)).fetchone()
        if cur and cur['group_id'] == group_id:
            return 'unchanged'
        if cur:
            c.execute('UPDATE group_memberships SET until_at=%s WHERE id=%s', (timestamp, cur['id']))
        c.execute('INSERT INTO group_memberships(student_id,group_id,group_code_snapshot,since_at) VALUES(%s,%s,%s,%s)',
                  (student_id, group_id, grp['group_code'], timestamp))
        sync_retakes(c, None, [student_id])        # the new group's section of a subject to repeat counts as the retake
        return 'transferred' if cur else 'added'

    def current_semester(c):
        return c.execute('SELECT * FROM semesters WHERE is_current LIMIT 1').fetchone()

    def back_url(path, **params):
        params = {k: v for k, v in params.items() if v}
        return path + ('?' + urlencode(params) if params else '')

    # ----------------------------------------------------------------- home
    @app.get('/academic')
    def academic_home(req: Request):
        u = require(req)
        if u['role'] == 'admin':
            return go('/academic/admin')
        with db() as c:
            sem = current_semester(c)
            ctx = {'semester': sem, 'rows': [], 'children': [], 'group': None, 'past': [], 'pending_request': None}
            if u['role'] == 'teacher':
                rows = teacher_courses(c, u['id'])
                ctx['rows'] = [r for r in rows if r['status'] == 'active' and r['semester_status'] != 'closed']
                ctx['past'] = [r for r in rows if not (r['status'] == 'active' and r['semester_status'] != 'closed')]
            elif u['role'] == 'student':
                ctx['group'] = c.execute('''SELECT g.id,g.group_code FROM group_memberships m JOIN academic_groups g ON g.id=m.group_id
                    WHERE m.student_id=%s AND m.until_at IS NULL''', (u['id'],)).fetchone()
                ctx['pending_request'] = c.execute('''SELECT r.id,g.group_code FROM group_join_requests r JOIN academic_groups g ON g.id=r.group_id
                    WHERE r.student_id=%s AND r.status='pending' ''', (u['id'],)).fetchone()
                ctx['rows'] = student_courses(c, u['id'])
                ctx['grades'] = student_grades(c, u['id'])
            elif u['role'] == 'parent':
                ctx['children'] = c.execute('''SELECT child.id,child.full_name,child.email,
                    (SELECT g.group_code FROM group_memberships m JOIN academic_groups g ON g.id=m.group_id
                       WHERE m.student_id=child.id AND m.until_at IS NULL) group_code
                    FROM parent_links l JOIN users child ON child.id=l.student_id
                    WHERE l.parent_id=%s AND child.role='student' ORDER BY child.full_name''', (u['id'],)).fetchall()
            else:
                raise HTTPException(403)
        return view(req, 'academic_home', heading=_('My Courses'), **ctx)

    def parent_grade_revisions(c, student_id, semester_id, subject_id):
        return c.execute("""SELECT r.*,u.full_name editor_name,a.title,a.max_score,sub.code,sub.name,g.id grade_id
            FROM grade_revisions r JOIN grades g ON g.id=r.grade_id JOIN assessments a ON a.id=g.assessment_id
            JOIN course_offerings o ON o.id=a.offering_id JOIN subjects sub ON sub.id=o.subject_id
            LEFT JOIN users u ON u.id=r.editor_id
            WHERE g.student_id=%s AND o.semester_id=%s AND (%s=0 OR o.subject_id=%s)
            ORDER BY r.edited_at DESC, r.id DESC""", (student_id, semester_id, subject_id, subject_id)).fetchall()

    # --------------------------------------------------------------- parent
    @app.get('/academic/parent/{student_id}')
    def parent_student_academics(req: Request, student_id: int, tab: str = 'courses', semester: int = 0, subject: int = 0):
        import performance as perf
        parent = require(req, 'parent')
        with db() as c:
            child = c.execute('''SELECT u.id,u.full_name,u.email FROM parent_links l
                JOIN users u ON u.id=l.student_id
                WHERE l.parent_id=%s AND l.student_id=%s AND u.role='student' ''',
                              (parent['id'], student_id)).fetchone()
            if not child:
                # Do not reveal another student's existence or academic records.
                raise HTTPException(404, _('Linked student not found'))
            group = c.execute('''SELECT g.group_code FROM group_memberships m JOIN academic_groups g ON g.id=m.group_id
                WHERE m.student_id=%s AND m.until_at IS NULL''', (student_id,)).fetchone()
            semesters = perf.student_semesters(c, student_id)
            sem = perf.pick_semester(c, semesters, semester)
            offerings = perf.student_offerings(c, student_id, sem['id']) if sem else []
            subjects = sorted({(o['subject_id'], o['code'], o['name']) for o in offerings}, key=lambda x: x[1])
            subject = subject if any(x[0] == subject for x in subjects) else 0
            rec = perf.build_record(c, student_id, [o for o in offerings if not subject or o['subject_id'] == subject])
            revisions = parent_grade_revisions(c, student_id, sem['id'], subject) if sem else []
        return view(req, 'academic_parent', heading=child['full_name'], child=child, group=group, semester=sem,
                    semesters=semesters, subjects=subjects, subject=subject, rec=rec, revisions=revisions,
                    tab=tab if tab in ('courses', 'grades', 'attendance', 'history') else 'courses')

    # ---------------------------------------------------------------- admin
    @app.get('/academic/setup')
    def retired_setup(req: Request):
        admin(req)
        return go('/academic/admin')

    @app.get('/academic/admin')
    def academic_admin(req: Request):
        import performance as perf
        admin(req)
        with db() as c:
            one = lambda q: c.execute(q).fetchone()['n']
            counts = {
                'subjects': one('SELECT COUNT(*) AS n FROM subjects WHERE archived_at IS NULL'),
                'offerings': one("SELECT COUNT(*) AS n FROM course_offerings WHERE status='active'"),
                'groups': one('SELECT COUNT(*) AS n FROM academic_groups WHERE deleted_at IS NULL'),
                'students': one('''SELECT COUNT(*) AS n FROM group_memberships m JOIN academic_groups g ON g.id=m.group_id
                                  WHERE m.until_at IS NULL AND g.deleted_at IS NULL'''),
                'unassigned': one('''SELECT COUNT(*) AS n FROM users u WHERE u.role='student' AND NOT u.blocked AND NOT EXISTS
                                  (SELECT 1 FROM group_memberships m WHERE m.student_id=u.id AND m.until_at IS NULL)'''),
                'students_total': one("SELECT COUNT(*) AS n FROM users WHERE role='student' AND NOT blocked"),
                'semesters': one('SELECT COUNT(*) AS n FROM semesters'),
                'teachers': one("SELECT COUNT(*) AS n FROM users WHERE role='teacher' AND verified AND teacher_status='approved' AND NOT blocked"),
                'pending_teachers': one("SELECT COUNT(*) AS n FROM users WHERE role='teacher' AND verified AND teacher_status='pending_approval' AND NOT blocked"),
                'pending_requests': one("SELECT COUNT(*) AS n FROM group_join_requests WHERE status='pending'"),
                'parents': one("SELECT COUNT(*) AS n FROM users WHERE role='parent' AND NOT blocked"),
                'retakes': one('''SELECT COUNT(*) AS n FROM retake_enrollments rt JOIN course_outcomes oc ON oc.id=rt.outcome_id
                                  WHERE rt.status='pending' AND oc.superseded_at IS NULL'''),
            }
            sem = current_semester(c)
            # Active courses of open semesters with neither weekly slots nor dated classes.
            unscheduled = c.execute('''SELECT o.id,sub.code,sub.name,o.group_code_snapshot,s.label
                FROM course_offerings o JOIN subjects sub ON sub.id=o.subject_id JOIN semesters s ON s.id=o.semester_id
                WHERE o.status='active' AND s.status<>'closed'
                AND NOT EXISTS (SELECT 1 FROM class_slots cl WHERE cl.offering_id=o.id AND cl.status='active')
                AND NOT EXISTS (SELECT 1 FROM class_sessions cs WHERE cs.offering_id=o.id)
                ORDER BY sub.code, o.group_code_snapshot''').fetchall()
            analytics = offering_stats(c, active_offerings(c, [r['id'] for r in c.execute(
                "SELECT o.id FROM course_offerings o WHERE o.status='active' AND o.semester_id=%s",
                (sem['id'] if sem else 0,)).fetchall()]))
            offerings = c.execute('''SELECT o.id,sub.code,sub.name,s.label,s.status semester_status,o.group_code_snapshot,
                t.full_name teacher_name,
                ''' + perf.roster_count_sql() + ''' students,
                (SELECT COUNT(*) FROM assessments a WHERE a.offering_id=o.id) assessments
                FROM course_offerings o JOIN subjects sub ON sub.id=o.subject_id
                JOIN semesters s ON s.id=o.semester_id LEFT JOIN users t ON t.id=o.teacher_id
                WHERE o.status='active' ORDER BY o.id DESC LIMIT 8''').fetchall()
            events = c.execute('''SELECT a.*,u.full_name actor FROM audit a LEFT JOIN users u ON u.id=a.actor_id
                ORDER BY a.id DESC LIMIT 10''').fetchall()
        return view(req, 'academic_admin', heading=_('Overview'), section='overview', counts=counts, semester=sem,
                    offerings=offerings, events=events, unscheduled=unscheduled, analytics=analytics)

    @app.get('/academic/courses')
    def courses(req: Request, q: str = '', semester: int = 0, group: int = 0, teacher: int = 0, status: str = '',
                sq: str = '', sstatus: str = 'active', tab: str = 'courses'):
        import performance as perf
        admin(req)
        with db() as c:
            subjects_all = c.execute('SELECT * FROM subjects ORDER BY code').fetchall()
            subjects = [s for s in subjects_all
                        if (not sq or sq.lower() in s['code'].lower() or sq.lower() in s['name'].lower())
                        and (sstatus == 'all' or (sstatus == 'archived') == (s['archived_at'] is not None))]
            groups = c.execute('SELECT * FROM academic_groups WHERE deleted_at IS NULL ORDER BY group_code').fetchall()
            semesters = c.execute('SELECT * FROM semesters ORDER BY start_date DESC, id DESC').fetchall()
            teachers = c.execute("""SELECT id,full_name,email FROM users WHERE role='teacher' AND verified
                AND teacher_status='approved' AND NOT blocked ORDER BY full_name""").fetchall()
            like = '%' + q + '%'
            rows = c.execute('''SELECT o.id,o.status,sub.code,sub.name,sub.archived_at,s.label,s.status semester_status,
                    o.group_code_snapshot,g.deleted_at group_deleted_at,t.full_name teacher_name,t.id teacher_id,
                    (t.teacher_status='approved' AND NOT t.blocked) teacher_ok,o.semester_id,o.group_id,
                    ''' + perf.roster_count_sql() + ''' student_count,
                    (SELECT COUNT(*) FROM assessments a WHERE a.offering_id=o.id) assessment_count
                    FROM course_offerings o JOIN subjects sub ON sub.id=o.subject_id
                    JOIN semesters s ON s.id=o.semester_id LEFT JOIN academic_groups g ON g.id=o.group_id
                    LEFT JOIN users t ON t.id=o.teacher_id
                    WHERE (%s='' OR sub.name ILIKE %s OR sub.code ILIKE %s OR o.group_code_snapshot ILIKE %s)
                    AND (%s=0 OR s.id=%s) AND (%s=0 OR o.group_id=%s) AND (%s=0 OR o.teacher_id=%s)
                    AND (%s='' OR (%s='archived' AND (o.status='archived' OR sub.archived_at IS NOT NULL))
                         OR (%s IN ('active','draft','closed') AND s.status=%s AND o.status='active'))
                    ORDER BY s.start_date DESC, sub.code, o.group_code_snapshot''',
                             (q, like, like, like, semester, semester, group, group, teacher, teacher,
                              status, status, status, status)).fetchall()
        missing = []
        if not [s for s in subjects_all if not s['archived_at']]:
            missing.append('subject')
        if not [s for s in semesters if s['status'] != 'closed']:
            missing.append('open semester')
        if not groups:
            missing.append('group')
        if not teachers:
            missing.append('approved teacher')
        return view(req, 'academic_courses', heading=_('Courses'), section='courses', tab=tab if tab in ('courses', 'subjects', 'archived') else 'courses',
                    subjects=subjects, subjects_all=subjects_all, groups=groups, semesters=semesters,
                    teachers=teachers, rows=rows, missing=missing,
                    f={'q': q, 'semester': semester, 'group': group, 'teacher': teacher, 'status': status,
                       'sq': sq, 'sstatus': sstatus})

    @app.post('/academic/subject')
    def save_subject(req: Request, name: str = Form(''), code: str = Form(''), description: str = Form(''),
                     subject_id: int = Form(0), csrf_token: str = Form(...), credits: str = Form(''),
                     contact_hours: str = Form('')):
        guard(req, csrf_token)
        u = admin(req)
        # Optional fields may be omitted by direct callers (a FastAPI default object is then passed).
        credits, contact_hours = (v if isinstance(v, str) else '' for v in (credits, contact_hours))
        name = name.strip()
        code = normalize_subject_code(code)
        description = description.strip()
        error = subject_form_error(name, code, description)
        draft = {'name': name[:120], 'code': code[:32], 'description': description[:2000], 'id': subject_id,
                 'credits': credits.strip()[:10], 'contact_hours': contact_hours.strip()[:10]}
        if not error:
            try:
                credit_val, hours_val = credits_value(credits), contact_hours_value(contact_hours)
            except ValueError as e:
                error = str(e)
        if error:
            req.session['academic_subject_draft'] = draft
            raise FormError(400, error, '/academic/courses')
        try:
            with db() as c:
                duplicate = c.execute('SELECT id FROM subjects WHERE code=%s AND id<>%s', (code, subject_id)).fetchone()
                if duplicate:
                    req.session['academic_subject_draft'] = draft
                    raise FormError(409, _('Subject code {code} already exists. Choose a different code or edit the existing subject.', code=code),
                                    '/academic/courses')
                if subject_id:
                    old = c.execute('SELECT credits,contact_hours FROM subjects WHERE id=%s FOR UPDATE', (subject_id,)).fetchone()
                    if not old:
                        raise FormError(404, _('Subject no longer exists.'), '/academic/courses')
                    c.execute('UPDATE subjects SET name=%s,code=%s,description=%s,credits=%s,contact_hours=%s WHERE id=%s',
                              (name, code, description, credit_val, hours_val, subject_id))
                    sid = subject_id
                else:
                    old = None
                    row = c.execute('INSERT INTO subjects(code,name,description,credits,contact_hours) VALUES(%s,%s,%s,%s,%s) '
                                    'RETURNING id', (code, name, description, credit_val, hours_val)).fetchone()
                    sid = row['id']
                details = '%s · credits %s · contact hours %s' % (code, fmt_num(credit_val) or 'not set',
                                                                  fmt_num(hours_val) or 'not set')
                if old and (old['credits'], old['contact_hours']) != (credit_val, hours_val):
                    details += ' (was %s / %s)' % (fmt_num(old['credits']) or 'not set', fmt_num(old['contact_hours']) or 'not set')
                do_audit(c, u, 'subject.updated' if subject_id else 'subject.created', sid, details)
        except UniqueViolation:
            req.session['academic_subject_draft'] = draft
            raise FormError(409, _('Subject code {code} is already in use. Please choose another code.', code=code), '/academic/courses')
        req.session.pop('academic_subject_draft', None)
        notice(req, _('Subject {code} saved.', code=code))
        return go('/academic/courses')

    @app.post('/academic/subject/archive')
    def archive_subject(req: Request, subject_id: int = Form(...), restore: str = Form('false'), csrf_token: str = Form(...)):
        guard(req, csrf_token)
        u = admin(req)
        restore_flag = restore.lower() in ('1', 'true', 'on', 'yes')
        with db() as c:
            row = c.execute('UPDATE subjects SET archived_at=%s WHERE id=%s RETURNING id,code',
                            (None if restore_flag else now(), subject_id)).fetchone()
            if not row:
                raise FormError(404, _('Subject not found.'), '/academic/courses')
            do_audit(c, u, 'subject.restored' if restore_flag else 'subject.archived', subject_id, row['code'])
        notice(req, _('Subject {code} restored.', code=row['code']) if restore_flag else
               _('Subject {code} archived; its grades stay in history.', code=row['code']))
        return go('/academic/courses')

    @app.post('/academic/offering')
    def assign_course(req: Request, subject_id: int = Form(0), semester_id: int = Form(0),
                      group_id: List[int] = Form([]), teacher_id: List[int] = Form([]), csrf_token: str = Form(...)):
        guard(req, csrf_token)
        u = admin(req)
        back = '/academic/courses'
        if not subject_id or not semester_id or not group_id or not teacher_id:
            raise FormError(400, _('Select a subject, semester, group and teacher.'), back)
        if len(group_id) != len(teacher_id) or len(set(group_id)) != len(group_id) or len(group_id) > 100:
            raise FormError(400, _('Specify one distinct group and one teacher per assignment.'), back)
        created = []
        try:
            with db() as c:
                subject = c.execute('SELECT id,code,name FROM subjects WHERE id=%s AND archived_at IS NULL', (subject_id,)).fetchone()
                if not subject:
                    raise FormError(400, _('Choose an active (not archived) subject.'), back)
                sem = c.execute('SELECT id,label,status FROM semesters WHERE id=%s', (semester_id,)).fetchone()
                if not sem:
                    raise FormError(400, _('Choose a semester.'), back)
                if sem['status'] == 'closed':
                    raise FormError(409, _('Semester {semester} is closed. Reopen it or choose another semester.', semester=sem['label']), back)
                for gid, tid in zip(group_id, teacher_id):
                    grp = c.execute('SELECT id,group_code FROM academic_groups WHERE id=%s AND deleted_at IS NULL', (gid,)).fetchone()
                    t = c.execute(APPROVED_TEACHER_SQL, (tid,)).fetchone()
                    if not grp:
                        raise FormError(400, _('Choose an existing group.'), back)
                    if not t:
                        raise FormError(400, _('Choose an approved teacher.'), back)
                    dup = c.execute('SELECT id,status FROM course_offerings WHERE subject_id=%s AND semester_id=%s AND group_id=%s',
                                    (subject_id, semester_id, gid)).fetchone()
                    if dup:
                        if dup['status'] == 'archived':
                            raise FormError(409, _('Course already exists: {code} is already assigned to {group} in {semester} (it is archived — restore it from the list instead).', code=subject['code'], group=grp['group_code'], semester=sem['label']), back)
                        raise FormError(409, _('Course already exists: {code} is already assigned to {group} in {semester}.', code=subject['code'], group=grp['group_code'], semester=sem['label']), back)
                    row = c.execute('''INSERT INTO course_offerings(subject_id,semester_id,group_id,group_code_snapshot,teacher_id,created_at)
                            VALUES(%s,%s,%s,%s,%s,%s) RETURNING id''',
                                    (subject_id, semester_id, gid, grp['group_code'], tid, now())).fetchone()
                    c.execute('''INSERT INTO teacher_assignments_history(offering_id,old_teacher_id,new_teacher_id,changed_by,changed_at,reason)
                            VALUES(%s,NULL,%s,%s,%s,'initial assignment')''', (row['id'], tid, u['id'], now()))
                    do_audit(c, u, 'offering.created', row['id'],
                             '%s / %s / %s / %s' % (subject['code'], grp['group_code'], sem['label'], t['full_name']))
                    created.append('%s → %s (%s)' % (subject['code'], grp['group_code'], t['full_name']))
                sync_retakes(c, u)                 # group members who must repeat this subject are now enrolled in it
        except UniqueViolation:
            raise FormError(409, _('Course already exists for this subject, group and semester.'), back)
        notice(req, _('Course assigned: {items}.', items='; '.join(created)))
        return go('/academic/courses')

    @app.post('/academic/offering/teacher')
    def replace_teacher(req: Request, offering_id: int = Form(...), teacher_id: int = Form(0), reason: str = Form(''),
                        next: str = Form(''), csrf_token: str = Form(...)):
        guard(req, csrf_token)
        u = admin(req)
        back = next if next.startswith('/academic') and not next.startswith('//') else '/academic/courses'
        with db() as c:
            o = c.execute('SELECT id,teacher_id,group_code_snapshot FROM course_offerings WHERE id=%s FOR UPDATE',
                          (offering_id,)).fetchone()
            teacher = c.execute(APPROVED_TEACHER_SQL, (teacher_id,)).fetchone()
            if not o:
                raise FormError(404, _('Course not found.'), back)
            if not teacher:
                raise FormError(400, _('Choose an approved teacher.'), back)
            if o['teacher_id'] == teacher_id:
                raise FormError(409, _('{name} already teaches this course.', name=teacher['full_name']), back)
            import schedule as sch
            clash = sch.teacher_conflicts(c, offering_id, teacher_id)
            if clash:
                raise FormError(409, _('{name} cannot take over this course: {conflicts}', name=teacher['full_name'], conflicts=sch.describe_conflicts(clash)), back)
            c.execute('UPDATE course_offerings SET teacher_id=%s WHERE id=%s', (teacher_id, offering_id))
            c.execute('''INSERT INTO teacher_assignments_history(offering_id,old_teacher_id,new_teacher_id,changed_by,changed_at,reason)
                VALUES(%s,%s,%s,%s,%s,%s)''', (offering_id, o['teacher_id'], teacher_id, u['id'], now(), reason.strip()[:300]))
            do_audit(c, u, 'offering.teacher_replaced', offering_id, 'new teacher: %s' % teacher['full_name'])
        notice(req, _('Teacher replaced. Existing grades are kept; the previous teacher can no longer edit them.'))
        return go(back)

    @app.post('/academic/teacher/reassign')
    def reassign_all(req: Request, from_teacher_id: int = Form(0), to_teacher_id: int = Form(0), csrf_token: str = Form(...)):
        """Teacher replacement across all active, non-closed courses of one teacher."""
        guard(req, csrf_token)
        u = admin(req)
        back = '/academic/teachers'
        if not from_teacher_id or not to_teacher_id or from_teacher_id == to_teacher_id:
            raise FormError(400, _('Choose two different teachers.'), back)
        with db() as c:
            teacher = c.execute(APPROVED_TEACHER_SQL, (to_teacher_id,)).fetchone()
            if not teacher:
                raise FormError(400, _('The new teacher must be approved.'), back)
            rows = c.execute('''SELECT o.id FROM course_offerings o JOIN semesters s ON s.id=o.semester_id
                WHERE o.teacher_id=%s AND o.status='active' AND s.status<>'closed' FOR UPDATE OF o''', (from_teacher_id,)).fetchall()
            if not rows:
                raise FormError(409, _('That teacher has no active courses to reassign.'), back)
            import schedule as sch
            for r in rows:
                clash = sch.teacher_conflicts(c, r['id'], to_teacher_id)
                if clash:
                    raise FormError(409, _('{name} cannot take over all courses: {conflicts}', name=teacher['full_name'], conflicts=sch.describe_conflicts(clash)), back)
                c.execute('UPDATE course_offerings SET teacher_id=%s WHERE id=%s', (to_teacher_id, r['id']))
                c.execute('''INSERT INTO teacher_assignments_history(offering_id,old_teacher_id,new_teacher_id,changed_by,changed_at,reason)
                    VALUES(%s,%s,%s,%s,%s,'bulk replacement')''', (r['id'], from_teacher_id, to_teacher_id, u['id'], now()))
                do_audit(c, u, 'offering.teacher_replaced', r['id'], 'new teacher: %s' % teacher['full_name'])
        notice(req, _('{n} course(s) reassigned to {name}.', n=len(rows), name=teacher['full_name']))
        return go(back)

    @app.post('/academic/offering/status')
    def offering_status(req: Request, offering_id: int = Form(...), status: str = Form(...), csrf_token: str = Form(...)):
        guard(req, csrf_token)
        u = admin(req)
        if status not in ('active', 'archived'):
            raise FormError(400, _('Invalid course status.'), '/academic/courses')
        with db() as c:
            row = c.execute('UPDATE course_offerings SET status=%s,archived_at=%s WHERE id=%s RETURNING id',
                            (status, now() if status == 'archived' else None, offering_id)).fetchone()
            if not row:
                raise FormError(404, _('Course not found.'), '/academic/courses')
            do_audit(c, u, 'offering.' + ('archived' if status == 'archived' else 'restored'), offering_id)
            sync_retakes(c, u)
        notice(req, (_('Course archived. Its grades remain in history.') if status == 'archived' else _('Course restored.')))
        return go('/academic/courses')

    # ---------------------------------------------------- individual enrollment
    def enroll_student(c, u, offering_id, student_id, back, source='individual', note=''):
        """Place one student into one course offering without changing their academic group or other courses.

        Returns ('created', row) or ('unchanged', message). Raises FormError with an explanation when not allowed.
        Safe to repeat: the same request twice never creates a second enrollment (unique index + re-check)."""
        import performance as perf
        o = load_offering(c, offering_id, lock=True)
        reason = definable_reason(o)
        if reason:
            raise FormError(409, _(reason.replace('Assessments are read-only', 'Students cannot be enrolled')), back)
        st = c.execute("SELECT id,full_name FROM users WHERE id=%s AND role='student' AND NOT blocked FOR UPDATE",
                       (student_id,)).fetchone()
        if not st:
            raise FormError(400, _('Choose an active student.'), back)
        course = '%s · %s (%s)' % (o['subject_code'], o['group_code_snapshot'], o['label'])
        same = c.execute('''SELECT e.id,e.offering_id,o.group_code_snapshot FROM course_enrollments e
            JOIN course_offerings o ON o.id=e.offering_id
            WHERE e.student_id=%s AND e.subject_id=%s AND e.semester_id=%s AND e.status='active' ''',
                         (student_id, o['subject_id'], o['semester_id'])).fetchone()
        if same and same['offering_id'] == offering_id:
            return 'unchanged', '%s is already enrolled in %s.' % (st['full_name'], course)
        if same:
            raise FormError(409, _('{name} is already enrolled in {course} for {semester} (section {group}). Withdraw that enrollment first; a student takes a subject only once per semester.', name=st['full_name'], course=o['subject_code'], semester=o['label'], group=same['group_code_snapshot']), back)
        if perf.on_roster(c, offering_id, student_id):
            sync_retakes(c, u, [student_id])
            return 'unchanged', '%s is already on the roster of %s through group %s.' % (
                st['full_name'], course, o['group_code_snapshot'])
        import schedule as sch
        import absence
        # A student who must repeat this subject: the enrollment is the retake (linked to the earlier attempt).
        owed = absence.pending_retake(c, student_id, o['subject_id'], o['start_date'])
        if owed and source == 'individual':
            source, note = 'retake', (note or 'Retake of %s (%s)' % (owed['code'], owed['label']))
        clash = sch.student_conflicts(c, student_id, offering_id)
        if clash:
            raise FormError(409, _('{name} cannot be enrolled in {course}: {conflicts}', name=st['full_name'], course=course, conflicts=sch.describe_conflicts(clash)), back)
        try:
            with c.connection.transaction():  # savepoint: a concurrent duplicate is reported, not raised as a 500
                row = c.execute('''INSERT INTO course_enrollments(offering_id,student_id,subject_id,semester_id,source,note,
                    created_by,created_at) VALUES(%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id''',
                                (offering_id, student_id, o['subject_id'], o['semester_id'], source, note[:300],
                                 u['id'], now())).fetchone()
        except UniqueViolation:
            return 'unchanged', '%s is already enrolled in %s for %s.' % (st['full_name'], o['subject_code'], o['label'])
        do_audit(c, u, 'enrollment.created', row['id'], '%s → %s%s' % (st['full_name'], course,
                                                                     ' (%s)' % source if source != 'individual' else ''))
        sync_retakes(c, u, [student_id])
        if owed:
            return 'created', _('{name} enrolled in {course} as a retake of {code} ({semester}). The retake is now Enrolled; '
                                'the earlier attempt and its grades are kept.', name=st['full_name'], course=course,
                                code=owed['code'], semester=owed['label'])
        return 'created', '%s enrolled in %s. Their academic group and other courses are unchanged.' % (st['full_name'], course)

    app.state.enroll_student = enroll_student

    @app.post('/academic/enrollment')
    def create_enrollment(req: Request, offering_id: int = Form(0), student_id: int = Form(0), note: str = Form(''),
                          csrf_token: str = Form(...)):
        guard(req, csrf_token)
        u = admin(req)
        back = '/academic/offering/%d?tab=students' % offering_id if offering_id else '/academic/courses'
        if not offering_id or not student_id:
            raise FormError(400, _('Choose a student and a course.'), back)
        with db() as c:
            _ignored, message = enroll_student(c, u, offering_id, student_id, back, note=note.strip())
        notice(req, message)
        return go(back)

    @app.post('/academic/enrollment/withdraw')
    def withdraw_enrollment(req: Request, enrollment_id: int = Form(...), csrf_token: str = Form(...)):
        """End an individual enrollment. The row, grades and attendance stay as history; the student returns to their
        own group's section of the subject if there is one."""
        guard(req, csrf_token)
        u = admin(req)
        with db() as c:
            e = c.execute('''SELECT e.*,st.full_name,o.group_code_snapshot,sub.code FROM course_enrollments e
                JOIN users st ON st.id=e.student_id JOIN course_offerings o ON o.id=e.offering_id
                JOIN subjects sub ON sub.id=e.subject_id WHERE e.id=%s FOR UPDATE OF e''', (enrollment_id,)).fetchone()
            if not e:
                raise FormError(404, _('Enrollment not found.'), '/academic/courses')
            back = '/academic/offering/%d?tab=students' % e['offering_id']
            if e['status'] != 'active':
                notice(req, _('{name} was already withdrawn from this section.', name=e['full_name']))
                return go(back)
            o = load_offering(c, e['offering_id'])
            if o['semester_status'] == 'closed':
                raise FormError(409, _('The semester is closed. Enrollments are kept as recorded.'), back)
            import schedule as sch
            clash = sch.withdraw_conflicts(c, e['student_id'], o)
            if clash:
                raise FormError(409, _('{name} cannot return to the section of their own group: {conflicts}', name=e['full_name'], conflicts=sch.describe_conflicts(clash)), back)
            c.execute("UPDATE course_enrollments SET status='withdrawn',ended_at=%s,ended_by=%s WHERE id=%s",
                      (now(), u['id'], enrollment_id))
            # A retake placement that is withdrawn goes back to "pending" (unless the student is still on another
            # section of the subject, e.g. their own group's), so the admin can place the student again.
            sync_retakes(c, u, [e['student_id']])
            do_audit(c, u, 'enrollment.withdrawn', enrollment_id, '%s from %s · %s' % (e['full_name'], e['code'],
                                                                                    e['group_code_snapshot']))
        notice(req, _('{name} withdrawn from {code} · {group}. Grades and attendance recorded here are kept.', name=e['full_name'], code=e['code'], group=e['group_code_snapshot']))
        return go(back)

    # ------------------------------------------------------------ semesters
    @app.get('/academic/semesters')
    def semesters_page(req: Request):
        admin(req)
        with db() as c:
            rows = c.execute('''SELECT s.*,(SELECT COUNT(*) FROM course_offerings o WHERE o.semester_id=s.id) courses
                FROM semesters s ORDER BY s.start_date DESC, s.id DESC''').fetchall()
            events = c.execute('''SELECT a.*,u.full_name actor FROM audit a LEFT JOIN users u ON u.id=a.actor_id
                WHERE a.action LIKE 'semester.%%' ORDER BY a.id DESC LIMIT 10''').fetchall()
        rows = [dict(r, cal=calendar_info(r)) for r in rows]
        return view(req, 'academic_semesters', heading=_('Semesters'), section='semesters', rows=rows, events=events,
                    autumn_start=default_autumn_start(date.today()), default_weeks=DEFAULT_TEACHING_WEEKS, terms=TERMS)

    def calendar_from_form(back, **fields):
        try:
            return semester_calendar(**fields)
        except ValueError as e:
            raise FormError(400, str(e), back)

    def calendar_text(cal, display=False):
        # The audit log stores the English text; notices show it in the interface language.
        tr = _ if display else (lambda m, **v: m.format(**v))
        parts = ['%s – %s' % (cal['start'], cal['end'])]
        if cal['weeks']:
            parts.append(tr('{n} teaching weeks to {date}', n=cal['weeks'], date=cal['teaching_end']))
        if cal['exam_start']:
            parts.append(tr('exams {start} – {end}', start=cal['exam_start'], end=cal['exam_end']))
        return ', '.join(parts)

    @app.post('/academic/semester')
    def create_semester(req: Request, label: str = Form(''), start_date: str = Form(''), end_date: str = Form(''),
                        term: str = Form(''), teaching_weeks: str = Form(''), exam_start: str = Form(''),
                        exam_end: str = Form(''), activate: str = Form(''), csrf_token: str = Form(...)):
        guard(req, csrf_token)
        u = admin(req)
        back = '/academic/semesters'
        label = label.strip()
        if not 2 <= len(label) <= 80:
            raise FormError(400, _('Semester name must have 2–80 characters.'), back)
        cal = calendar_from_form(back, term=term, start_date=start_date, teaching_weeks=teaching_weeks,
                                 exam_start=exam_start, exam_end=exam_end, end_date=end_date)
        try:
            with db() as c:
                if c.execute('SELECT 1 FROM semesters WHERE lower(label)=lower(%s)', (label,)).fetchone():
                    raise FormError(409, _('Semester "{semester}" already exists.', semester=label), back)
                status = 'active' if activate else 'draft'
                row = c.execute('''INSERT INTO semesters(label,start_date,end_date,status,term,teaching_weeks,exam_start,exam_end)
                    VALUES(%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id''',
                                (label, cal['start'], cal['end'], status, cal['term'], cal['weeks'], cal['exam_start'],
                                 cal['exam_end'])).fetchone()
                if activate and not current_semester(c):
                    c.execute('UPDATE semesters SET is_current=TRUE WHERE id=%s', (row['id'],))
                do_audit(c, u, 'semester.created', row['id'], '%s: %s' % (label, calendar_text(cal)))
        except UniqueViolation:
            raise FormError(409, _('Semester "{semester}" already exists.', semester=label), back)
        notice(req, _('Semester {semester} created and opened.', semester=label) if activate else
               _('Semester {semester} created as draft.', semester=label))
        return go(back)

    @app.post('/academic/semester/update')
    def update_semester(req: Request, semester_id: int = Form(...), label: str = Form(''), start_date: str = Form(''),
                        end_date: str = Form(''), term: str = Form(''), teaching_weeks: str = Form(''),
                        exam_start: str = Form(''), exam_end: str = Form(''), csrf_token: str = Form(...)):
        """Set the actual calendar of a semester (also for semesters created before the calendar existed)."""
        guard(req, csrf_token)
        u = admin(req)
        back = '/academic/semesters'
        label = label.strip()
        if not 2 <= len(label) <= 80:
            raise FormError(400, _('Semester name must have 2–80 characters.'), back)
        cal = calendar_from_form(back, term=term, start_date=start_date, teaching_weeks=teaching_weeks,
                                 exam_start=exam_start, exam_end=exam_end, end_date=end_date)
        try:
            with db() as c:
                s = c.execute('SELECT * FROM semesters WHERE id=%s FOR UPDATE', (semester_id,)).fetchone()
                if not s:
                    raise FormError(404, _('Semester not found.'), back)
                if s['status'] == 'closed':
                    raise FormError(409, _('{semester} is closed. Reopen it before changing its calendar.', semester=s['label']), back)
                if c.execute('SELECT 1 FROM semesters WHERE lower(label)=lower(%s) AND id<>%s', (label, semester_id)).fetchone():
                    raise FormError(409, _('Semester "{semester}" already exists.', semester=label), back)
                # Recorded lessons are never moved or deleted: the new dates must still contain them.
                outside = c.execute('''SELECT MIN(ss.lesson_date) first, MAX(ss.lesson_date) last, COUNT(*) n
                    FROM attendance_sessions ss JOIN course_offerings o ON o.id=ss.offering_id
                    WHERE o.semester_id=%s AND (ss.lesson_date < %s OR ss.lesson_date > %s)''',
                                    (semester_id, cal['start'], cal['end'])).fetchone()
                if outside['n']:
                    raise FormError(409, _('Not saved: {n} recorded lesson(s) between {first} and {last} would fall outside {start} – {end}. Choose dates that include them.', n=outside['n'], first=outside['first'], last=outside['last'], start=cal['start'], end=cal['end']), back)
                c.execute('''UPDATE semesters SET label=%s,start_date=%s,end_date=%s,term=%s,teaching_weeks=%s,
                    exam_start=%s,exam_end=%s WHERE id=%s''', (label, cal['start'], cal['end'], cal['term'], cal['weeks'],
                                                             cal['exam_start'], cal['exam_end'], semester_id))
                import schedule as sch
                has_classes = c.execute('''SELECT 1 FROM class_sessions cs JOIN course_offerings o ON o.id=cs.offering_id
                    WHERE o.semester_id=%s LIMIT 1''', (semester_id,)).fetchone()
                moved = None
                if has_classes:
                    if not cal['weeks']:
                        raise FormError(409, _('Classes are scheduled in this semester, so the number of teaching weeks is needed.'), back)
                    moved = sch.resync_semester(c, semester_id, u['id'], now())
                do_audit(c, u, 'semester.updated', semester_id, '%s: %s' % (label, calendar_text(cal)))
        except UniqueViolation:
            raise FormError(409, _('Semester "{semester}" already exists.', semester=label), back)
        text = _('Semester {semester} saved: {cal}.', semester=label, cal=calendar_text(cal, display=True))
        if moved:
            text += ' ' + _('Scheduled classes were realigned ({updated} updated, {removed} removed, {kept} with attendance kept).',
                            updated=moved['updated'] + moved['created'], removed=moved['removed'], kept=moved['kept'])
        notice(req, text)
        return go(back)

    @app.post('/academic/semester/status')
    def semester_status(req: Request, semester_id: int = Form(...), status: str = Form(...), csrf_token: str = Form(...)):
        """status: active (open/reopen), closed, current (make the current semester)."""
        guard(req, csrf_token)
        u = admin(req)
        back = '/academic/semesters'
        if status not in ('active', 'closed', 'current'):
            raise FormError(400, _('Invalid semester action.'), back)
        recorded = {'retakes': 0}
        with db() as c:
            s = c.execute('SELECT * FROM semesters WHERE id=%s FOR UPDATE', (semester_id,)).fetchone()
            if not s:
                raise FormError(404, _('Semester not found.'), back)
            if status == 'current':
                if s['status'] == 'closed':
                    raise FormError(409, _('Reopen the semester before making it current.'), back)
                c.execute('UPDATE semesters SET is_current=FALSE WHERE is_current AND id<>%s', (semester_id,))
                c.execute("UPDATE semesters SET is_current=TRUE,status='active' WHERE id=%s", (semester_id,))
                action, msg = 'semester.set_current', N_('{semester} is now the current semester.')
            elif status == 'closed':
                if s['status'] == 'closed':
                    raise FormError(409, _('Semester is already closed.'), back)
                c.execute("UPDATE semesters SET status='closed',closed_at=%s WHERE id=%s", (now(), semester_id))
                import absence
                recorded = absence.record_outcomes(c, semester_id, u['id'], now())
                action, msg = 'semester.closed', N_('{semester} closed. Its grades are now read-only.')
            else:
                if s['status'] == 'active':
                    raise FormError(409, _('Semester is already open.'), back)
                import absence
                reason = absence.reopen_blocker(c, semester_id)
                if reason:
                    raise FormError(409, _(reason), back)
                absence.supersede_outcomes(c, semester_id, now())
                c.execute("UPDATE semesters SET status='active',closed_at=NULL WHERE id=%s", (semester_id,))
                if not current_semester(c):
                    c.execute('UPDATE semesters SET is_current=TRUE WHERE id=%s', (semester_id,))
                action = 'semester.reopened' if s['status'] == 'closed' else 'semester.opened'
                msg = N_('{semester} reopened. Grade editing is available again.') if s['status'] == 'closed' else N_('{semester} opened for grading.')
            do_audit(c, u, action, semester_id, '%s: %s → %s' % (s['label'], s['status'], status))
        text = _(msg, semester=s['label'])
        if status == 'closed' and recorded['retakes']:
            text += ' ' + _n('{n} retake required (see Retakes).', '{n} retakes required (see Retakes).', recorded['retakes'])
        notice(req, text)
        return go(back)

    # --------------------------------------------------------------- groups
    @app.get('/academic/groups')
    def groups_page(req: Request, g: int = 0, tab: str = 'groups'):
        admin(req)
        with db() as c:
            groups = c.execute('''SELECT g.id,g.group_code,COUNT(m.id) members,
                (SELECT COUNT(*) FROM course_offerings o WHERE o.group_id=g.id AND o.status='active') courses
                FROM academic_groups g LEFT JOIN group_memberships m ON m.group_id=g.id AND m.until_at IS NULL
                WHERE g.deleted_at IS NULL GROUP BY g.id ORDER BY g.group_code''').fetchall()
            students = c.execute('''SELECT u.id,u.full_name,u.email,gr.group_code FROM users u
                LEFT JOIN group_memberships m ON m.student_id=u.id AND m.until_at IS NULL
                LEFT JOIN academic_groups gr ON gr.id=m.group_id
                WHERE u.role='student' AND NOT u.blocked ORDER BY gr.group_code NULLS FIRST,u.full_name''').fetchall()
            members = c.execute('''SELECT m.student_id,m.group_id,m.since_at,u.full_name,u.email FROM group_memberships m
                JOIN users u ON u.id=m.student_id WHERE m.until_at IS NULL ORDER BY u.full_name''').fetchall()
            requests = c.execute('''SELECT r.id,r.student_id,r.group_id,r.created_at,u.full_name,u.email,g.group_code,
                (SELECT cg.group_code FROM group_memberships m JOIN academic_groups cg ON cg.id=m.group_id
                   WHERE m.student_id=r.student_id AND m.until_at IS NULL) current_group
                FROM group_join_requests r JOIN users u ON u.id=r.student_id JOIN academic_groups g ON g.id=r.group_id
                WHERE r.status='pending' ORDER BY r.created_at''').fetchall()
            transfers = c.execute('''SELECT m.student_id,u.full_name,m.group_code_snapshot old_code,m.until_at,
                (SELECT n.group_code_snapshot FROM group_memberships n WHERE n.student_id=m.student_id AND n.since_at>=m.until_at
                   ORDER BY n.id LIMIT 1) new_code
                FROM group_memberships m JOIN users u ON u.id=m.student_id WHERE m.until_at IS NOT NULL
                ORDER BY m.until_at DESC LIMIT 8''').fetchall()
        selected = next((x for x in groups if x['id'] == g), None) if g else None
        return view(req, 'academic_groups', heading=_('Groups'), section='groups', groups=groups, students=students,
                    tab=tab if tab in ('groups', 'requests', 'transfers') else 'groups',
                    members=members, requests=requests, transfers=transfers, selected=selected)

    @app.post('/academic/group')
    def create_group(req: Request, group_code: str = Form(''), csrf_token: str = Form(...)):
        guard(req, csrf_token)
        u = admin(req)
        code = re.sub(r'\s+', '-', group_code.strip().upper())
        back = '/academic/groups'
        if not re.fullmatch(r'[A-Z0-9_-]{2,32}', code):
            raise FormError(400, _('Group code must have 2–32 Latin letters, numbers, - or _ (for example SE-2401).'), back)
        try:
            with db() as c:
                if c.execute('SELECT 1 FROM academic_groups WHERE group_code=%s', (code,)).fetchone():
                    raise FormError(409, _('Group {code} already exists.', code=code), back)
                row = c.execute('INSERT INTO academic_groups(group_code,created_at) VALUES(%s,%s) RETURNING id',
                                (code, now())).fetchone()
                do_audit(c, u, 'group.created', row['id'], code)
        except UniqueViolation:
            raise FormError(409, _('Group {code} already exists.', code=code), back)
        notice(req, _('Group {code} created.', code=code))
        return go('/academic/groups?g=%d' % row['id'])

    @app.post('/academic/group/member')
    def add_member(req: Request, student_id: int = Form(0), group_id: int = Form(0), csrf_token: str = Form(...)):
        guard(req, csrf_token)
        u = admin(req)
        back = '/academic/groups?g=%d' % group_id if group_id else '/academic/groups'
        if not student_id or not group_id:
            raise FormError(400, _('Choose a student and a group.'), back)
        with db() as c:
            result = set_membership(c, student_id, group_id, now())
            if result != 'unchanged':
                do_audit(c, u, 'group.member_' + result, student_id, 'group #%d' % group_id)
            c.execute("UPDATE group_join_requests SET status='approved',reviewed_by=%s,reviewed_at=%s WHERE student_id=%s AND status='pending'",
                      (u['id'], now(), student_id))
        notice(req, {'added': _('Student added to the group.'), 'transferred': _('Student transferred. Earlier grades are kept.'),
                     'unchanged': _('Student is already in this group.')}[result])
        return go(back)

    @app.post('/academic/group/member/remove')
    def remove_member(req: Request, student_id: int = Form(...), csrf_token: str = Form(...)):
        guard(req, csrf_token)
        u = admin(req)
        with db() as c:
            row = c.execute('UPDATE group_memberships SET until_at=%s WHERE student_id=%s AND until_at IS NULL RETURNING group_id',
                            (now(), student_id)).fetchone()
            if not row:
                raise FormError(404, _('The student is not in a group.'), '/academic/groups')
            do_audit(c, u, 'group.member_removed', student_id, 'group #%s' % row['group_id'])
            sync_retakes(c, u, [student_id])
        notice(req, _('Student removed from the group. Their grades are kept.'))
        return go('/academic/groups?g=%s' % row['group_id'])

    @app.post('/academic/group/import')
    async def import_students(req: Request, group_id: int = Form(0), upload: UploadFile = File(None), csrf_token: str = Form(...)):
        guard(req, csrf_token)
        u = admin(req)
        back = '/academic/groups?g=%d' % group_id if group_id else '/academic/groups'
        if upload is None or not upload.filename:
            raise FormError(400, _('Choose a CSV or XLSX file.'), back)
        try:
            values = read_student_emails(upload.filename, await upload.read(1024 * 1024 + 1))
        except HTTPException as e:
            raise FormError(400, e.detail, back)
        with db() as c:
            g = c.execute('SELECT id,group_code FROM academic_groups WHERE id=%s AND deleted_at IS NULL', (group_id,)).fetchone()
            if not g:
                raise FormError(404, _('Choose an existing group.'), back)
            students = c.execute("SELECT id,email FROM users WHERE role='student' AND NOT blocked AND email=ANY(%s)",
                                 (values,)).fetchall()
            found = {x['email']: x['id'] for x in students}
            unknown = [v for v in values if v not in found]
            if unknown:
                raise FormError(400, _('Not registered student accounts: {items}. No changes saved.', items=', '.join(unknown[:5]) + (' …' if len(unknown) > 5 else '')), back)
            stats = {'added': 0, 'transferred': 0, 'unchanged': 0}
            for email in values:
                stats[set_membership(c, found[email], group_id, now())] += 1
            do_audit(c, u, 'group.bulk_import', group_id, '%(added)d added, %(transferred)d transferred' % stats)
        notice(req, _('Import into {group}: {added} added, {transferred} transferred, {unchanged} already members.', group=g['group_code'], added=stats['added'], transferred=stats['transferred'], unchanged=stats['unchanged']))
        return go(back)

    @app.post('/academic/group/delete')
    def delete_group(req: Request, group_id: int = Form(...), csrf_token: str = Form(...)):
        """Soft delete: the group disappears from active lists; history and grades are preserved."""
        guard(req, csrf_token)
        u = admin(req)
        with db() as c:
            row = c.execute('SELECT id,group_code FROM academic_groups WHERE id=%s AND deleted_at IS NULL FOR UPDATE',
                            (group_id,)).fetchone()
            if not row:
                raise FormError(404, _('Group not found.'), '/academic/groups')
            t = now()
            c.execute('UPDATE group_memberships SET until_at=%s WHERE group_id=%s AND until_at IS NULL', (t, group_id))
            c.execute("UPDATE group_join_requests SET status='rejected',reviewed_by=%s,reviewed_at=%s WHERE group_id=%s AND status='pending'",
                      (u['id'], t, group_id))
            c.execute("UPDATE course_offerings SET status='archived',archived_at=%s WHERE group_id=%s AND status='active'", (t, group_id))
            # Free the code for reuse; snapshots keep the original code on memberships and courses.
            c.execute("UPDATE academic_groups SET deleted_at=%s,group_code=group_code||'~deleted-'||id WHERE id=%s", (t, group_id))
            do_audit(c, u, 'group.deleted', group_id, row['group_code'])
            sync_retakes(c, u)
        notice(req, _('Group {group} deleted. Its courses were archived; all grades remain in history.', group=row['group_code']))
        return go('/academic/groups')

    @app.get('/academic/join')
    def join_page(req: Request):
        return my_group(req)

    @app.get('/academic/my-group')
    def my_group(req: Request):
        """Groups are assigned by administrators only; the student's current group is shown in the profile."""
        require(req, 'student')
        return go('/profile#academic')

    @app.post('/academic/group/request')
    def join_request(req: Request, group_id: int = Form(0), csrf_token: str = Form(...)):
        guard(req, csrf_token)
        require(req, 'student')
        # Students no longer choose or change their own group: assignment and transfers are made by administrators.
        # Requests sent before this change stay in group_join_requests for administrators to review.
        raise FormError(403, _('Academic groups are assigned by an administrator. Contact an administrator to change your group.'), '/profile#academic')

    @app.post('/academic/group/requests/review')
    def review_requests(req: Request, ids: List[int] = Form([]), decision: str = Form(''), csrf_token: str = Form(...)):
        guard(req, csrf_token)
        u = admin(req)
        back = '/academic/groups'
        if decision not in ('approved', 'rejected'):
            raise FormError(400, _('Choose Approve or Reject.'), back)
        if not ids or len(ids) > 500:
            raise FormError(400, _('Select at least one request.'), back)
        with db() as c:
            rows = c.execute("SELECT id,student_id,group_id FROM group_join_requests WHERE id=ANY(%s) AND status='pending' FOR UPDATE",
                             (list(set(ids)),)).fetchall()
            if len(rows) != len(set(ids)):
                raise FormError(409, _('Some requests were already processed. Reload and try again.'), back)
            for r in rows:
                if decision == 'approved':
                    set_membership(c, r['student_id'], r['group_id'], now())
                c.execute('UPDATE group_join_requests SET status=%s,reviewed_by=%s,reviewed_at=%s WHERE id=%s',
                          (decision, u['id'], now(), r['id']))
                do_audit(c, u, 'group.request_' + decision, r['id'])
        notice(req, _('{n} request(s) approved.', n=len(rows)) if decision == 'approved' else _('{n} request(s) rejected.', n=len(rows)))
        return go(back)

    # ------------------------------------------------------------- teachers
    @app.get('/academic/teachers')
    def teachers_page(req: Request):
        import performance as perf
        admin(req)
        with db() as c:
            rows = c.execute('''SELECT u.id,u.full_name,u.email,u.teacher_status,u.blocked,u.verified,
                COUNT(o.id) FILTER (WHERE o.status='active' AND s.status<>'closed') active_courses,
                COUNT(DISTINCT o.group_id) FILTER (WHERE o.status='active' AND s.status<>'closed') active_groups,
                COALESCE(SUM(''' + perf.roster_count_sql() + ''')
                   FILTER (WHERE o.status='active' AND s.status<>'closed'),0) students
                FROM users u LEFT JOIN course_offerings o ON o.teacher_id=u.id
                LEFT JOIN semesters s ON s.id=o.semester_id
                WHERE u.role='teacher' GROUP BY u.id ORDER BY (u.teacher_status='approved') DESC,u.full_name''').fetchall()
            courses = c.execute('''SELECT o.id,o.teacher_id,o.status,sub.code,sub.name,s.label,s.status semester_status,o.group_code_snapshot
                FROM course_offerings o JOIN subjects sub ON sub.id=o.subject_id JOIN semesters s ON s.id=o.semester_id
                WHERE o.status='active' ORDER BY s.start_date DESC,sub.code''').fetchall()
            history = c.execute('''SELECT h.*,sub.code,o.group_code_snapshot,ot.full_name old_name,nt.full_name new_name
                FROM teacher_assignments_history h JOIN course_offerings o ON o.id=h.offering_id
                JOIN subjects sub ON sub.id=o.subject_id LEFT JOIN users ot ON ot.id=h.old_teacher_id
                LEFT JOIN users nt ON nt.id=h.new_teacher_id WHERE h.old_teacher_id IS NOT NULL
                ORDER BY h.id DESC LIMIT 10''').fetchall()
        approved = [r for r in rows if r['teacher_status'] == 'approved' and not r['blocked'] and r['verified']]
        others = [r for r in rows if r not in approved]
        by_teacher = {}
        for o in courses:
            by_teacher.setdefault(o['teacher_id'], []).append(o)
        return view(req, 'academic_teachers', heading=_('Teachers'), section='teachers', approved=approved, others=others,
                    by_teacher=by_teacher, history=history)

    # ---------------------------------------------------- assessments (admin list)
    ASSESSMENT_LIST_SQL = """SELECT a.*,sub.code,sub.name,s.label,s.status semester_status,o.group_code_snapshot,o.status offering_status,
        o.teacher_id,t.full_name teacher_name,(SELECT COUNT(*) FROM grades g WHERE g.assessment_id=a.id) grade_count
        FROM assessments a JOIN course_offerings o ON o.id=a.offering_id JOIN subjects sub ON sub.id=o.subject_id
        JOIN semesters s ON s.id=o.semester_id LEFT JOIN users t ON t.id=o.teacher_id"""

    @app.get('/academic/assessments')
    def assessments_page(req: Request, category: str = 'all', q: str = '', semester: int = 0):
        admin(req)
        if category not in ('all', 'prefinal', 'final', 'unconfigured'):
            category = 'all'
        like = '%' + q.strip() + '%'
        with db() as c:
            rows = c.execute(ASSESSMENT_LIST_SQL + """ WHERE (%(cat)s='all' OR (%(cat)s='unconfigured' AND a.category IS NULL)
                    OR a.category=%(cat)s)
                AND (%(q)s='' OR a.title ILIKE %(like)s OR sub.code ILIKE %(like)s OR sub.name ILIKE %(like)s
                     OR o.group_code_snapshot ILIKE %(like)s OR t.full_name ILIKE %(like)s)
                AND (%(sem)s=0 OR o.semester_id=%(sem)s)
                ORDER BY s.start_date DESC, sub.code, o.group_code_snapshot, (a.category IS NULL), (a.category='final'), a.id
                LIMIT 500""", {'cat': category, 'q': q.strip(), 'like': like, 'sem': semester}).fetchall()
            counts = {r['k']: r['n'] for r in c.execute("""SELECT COALESCE(category,'unconfigured') k, COUNT(*) n
                FROM assessments GROUP BY 1""").fetchall()}
            semesters = c.execute('SELECT id,label FROM semesters ORDER BY start_date DESC, id DESC').fetchall()
        counts['all'] = sum(counts.values())
        return view(req, 'academic_assessments', heading=_('Assessments'), section='assessments', rows=rows,
                    category=category, counts=counts, semesters=semesters, f={'q': q, 'semester': semester})

    # -------------------------------------------------------- student grades
    # ----------------------------------------------------- course / gradebook
    @app.get('/academic/offering/{offering_id}')
    def offering_page(req: Request, offering_id: int, assessment: int = 0, tab: str = '', date: str = '', lesson: int = 1,
                     session: int = 0, mode: str = ''):
        import performance as perf
        u = require(req)
        if u['role'] not in ('admin', 'teacher', 'student'):
            raise HTTPException(403, _('Not permitted'))
        with db() as c:
            o = load_offering(c, offering_id)
            if u['role'] == 'teacher' and o['teacher_id'] != u['id']:
                raise HTTPException(403, _('Only the teacher currently assigned to this course can open it.'))
            if u['role'] == 'student':
                member = on_roster(c, offering_id, u['id']) and o['status'] == 'active'
                has_grades = c.execute('''SELECT 1 FROM grades g JOIN assessments a ON a.id=g.assessment_id
                    WHERE a.offering_id=%s AND g.student_id=%s
                    UNION SELECT 1 FROM attendance_records r JOIN attendance_sessions ss ON ss.id=r.session_id
                    WHERE ss.offering_id=%s AND r.student_id=%s LIMIT 1''', (offering_id, u['id'], offering_id, u['id'])).fetchone()
                if not member and not has_grades:
                    raise HTTPException(403, _('You are not enrolled in this course.'))
                own = student_course_detail(c, u['id'], [offering_id]).get(offering_id, [])
                course = perf.build_record(c, u['id'], [dict(o, code=o['subject_code'], name=o['subject_name'])])['courses'][0]
                return view(req, 'academic_offering', heading=o['subject_name'], offering=o, own=own, staff=False, course=course,
                            readonly_reason=writable_reason(o),
                            tab=tab if tab in ('overview', 'assessments', 'grades', 'attendance') else 'overview')
            students = roster(c, offering_id)
            assessments = c.execute('''SELECT a.*,(SELECT COUNT(*) FROM grades g WHERE g.assessment_id=a.id) grade_count,
                (SELECT COUNT(*) FROM grades g WHERE g.assessment_id=a.id AND g.student_id=ANY(%s)) roster_grade_count,
                (SELECT COUNT(*) FROM assessment_revisions r WHERE r.assessment_id=a.id) edits
                FROM assessments a WHERE a.offering_id=%s
                ORDER BY (a.category IS NULL), (a.category='final'), a.id''',
                                    ([s['id'] for s in students], offering_id)).fetchall()
            grades = c.execute('''SELECT gr.*,u.full_name student_name,
                (SELECT COUNT(*) FROM grade_revisions r WHERE r.grade_id=gr.id) revisions
                FROM grades gr JOIN assessments a ON a.id=gr.assessment_id JOIN users u ON u.id=gr.student_id
                WHERE a.offering_id=%s''', (offering_id,)).fetchall()
            roster_ids = {s['id'] for s in students}
            former = c.execute('''SELECT DISTINCT u.id,u.full_name,u.email FROM grades gr JOIN assessments a ON a.id=gr.assessment_id
                JOIN users u ON u.id=gr.student_id WHERE a.offering_id=%s ORDER BY u.full_name''', (offering_id,)).fetchall()
            former = [s for s in former if s['id'] not in roster_ids]
            # Why a student with records here is no longer on the roster: moved to another section of this subject
            # (individual enrollment) or left the academic group.
            moved = {r['student_id']: r['group_code_snapshot'] for r in c.execute('''SELECT e.student_id,eo.group_code_snapshot
                FROM course_enrollments e JOIN course_offerings eo ON eo.id=e.offering_id
                WHERE e.status='active' AND e.subject_id=%s AND e.semester_id=%s AND e.offering_id<>%s''',
                                                                                  (o['subject_id'], o['semester_id'], offering_id)).fetchall()}
            withdrawn = {r['student_id'] for r in c.execute('''SELECT student_id FROM course_enrollments
                WHERE offering_id=%s AND status='withdrawn' ''', (offering_id,)).fetchall()}
            former = [dict(s, moved_to=moved.get(s['id']), withdrawn=s['id'] in withdrawn) for s in former]
            enrollments, candidates = [], []
            if u['role'] == 'admin' and tab == 'students':
                enrollments = c.execute('''SELECT e.*,st.full_name,st.email,cb.full_name created_by_name,eb.full_name ended_by_name
                    FROM course_enrollments e JOIN users st ON st.id=e.student_id LEFT JOIN users cb ON cb.id=e.created_by
                    LEFT JOIN users eb ON eb.id=e.ended_by WHERE e.offering_id=%s ORDER BY e.status, e.id DESC''',
                                        (offering_id,)).fetchall()
                # Students who must repeat this subject (pending retake from an earlier semester) are listed first.
                candidates = c.execute('''SELECT u.id,u.full_name,u.email,
                    (SELECT g.group_code FROM group_memberships m JOIN academic_groups g ON g.id=m.group_id
                       WHERE m.student_id=u.id AND m.until_at IS NULL) home_group,
                    EXISTS (SELECT 1 FROM retake_enrollments rt JOIN course_outcomes oc ON oc.id=rt.outcome_id
                       JOIN semesters rs ON rs.id=oc.semester_id WHERE rt.student_id=u.id AND rt.subject_id=%s
                       AND rt.status='pending' AND oc.superseded_at IS NULL AND rs.start_date < %s) retake_pending
                    FROM users u WHERE u.role='student' AND NOT u.blocked AND NOT (u.id=ANY(%s))
                    ORDER BY retake_pending DESC, u.full_name, u.id''',
                                       (o['subject_id'], o['start_date'], list(roster_ids))).fetchall()
            teacher_history = c.execute('''SELECT h.*,ot.full_name old_name,nt.full_name new_name FROM teacher_assignments_history h
                LEFT JOIN users ot ON ot.id=h.old_teacher_id LEFT JOIN users nt ON nt.id=h.new_teacher_id
                WHERE h.offering_id=%s ORDER BY h.id DESC''', (offering_id,)).fetchall()
            # US13: attendance tab (lesson list + sheet for the chosen date and lesson number).
            att = None
            if tab == 'attendance':
                import datetime as _dt
                today = _dt.date.today()
                try:
                    chosen = _dt.date.fromisoformat(date) if date else min(max(today, o['start_date']), o['end_date'])
                except ValueError:
                    chosen = min(max(today, o['start_date']), o['end_date'])
                lesson = lesson if 1 <= lesson <= 8 else 1
                sheet, records = perf.attendance_sheet(c, offering_id, chosen, lesson)
                listed = {s['id'] for s in students}
                former_att = [dict(student_id=r['student_id'], full_name=r['full_name'], status=r['status'])
                              for r in records.values() if r['student_id'] not in listed]
                classes = c.execute('''SELECT cs.*, (SELECT COUNT(*) FROM attendance_records r JOIN attendance_sessions x ON x.id=r.session_id
                    WHERE x.class_session_id=cs.id) marked FROM class_sessions cs WHERE cs.offering_id=%s
                    ORDER BY cs.session_date, cs.start_time''', (offering_id,)).fetchall()
                import schedule as sch
                has_timetable = bool(classes) or bool(c.execute(
                    "SELECT 1 FROM class_slots WHERE offering_id=%s AND status='active' LIMIT 1", (offering_id,)).fetchone())
                records = sch.sheet_records(c, sheet['id']) if sheet else {}
                att = {'sessions': perf.attendance_sessions(c, offering_id), 'date': chosen, 'lesson': lesson,
                       'classes': classes, 'has_timetable': has_timetable,
                       'session': sheet, 'records': records, 'former': former_att, 'today': today,
                       'counts': sch.summary(students, records),
                       'legacy_view': bool(has_timetable and date and sheet and not sheet['class_session_id']),
                       'edit': mode == 'edit' and u['role'] == 'teacher',
                       'max_date': min(today, o['end_date']), 'min_date': o['start_date']}
                if has_timetable and not att['legacy_view']:
                    try:
                        day = _dt.date.fromisoformat(date) if date else None
                    except ValueError:
                        day = None
                    att['course'] = sch.course_attendance(c, u, o, students, session, day, today)
        maxima = {a['id']: a['max_score'] for a in assessments}
        grades = [dict(g, pct=perf.assessment_pct(g['score'], maxima.get(g['assessment_id']))) for g in grades]
        gmap = {'%s:%s' % (g['assessment_id'], g['student_id']): g for g in grades}
        # Weighted course result per student, from the single grading service (no template calculations).
        results = {}
        for s in students + former:
            items = [dict(a, score=(gmap.get('%s:%s' % (a['id'], s['id'])) or {}).get('score')) for a in assessments]
            results[s['id']] = perf.course_result(items)
        structure = perf.grading_structure(assessments)
        import absence
        with db() as c:
            absent = {sid: a for (sid, _), a in absence.results(c, [offering_id], [x['id'] for x in students + former]).items()}
        selected = next((a for a in assessments if a['id'] == assessment), None)
        reason = writable_reason(o)
        is_teacher = u['role'] == 'teacher'
        if tab == 'assessments':
            tab = 'prefinal'
        tab = tab if tab in ('students', 'prefinal', 'final', 'grades', 'attendance') else ('grades' if assessment else 'students')
        return view(req, 'academic_offering', heading=o['subject_name'], offering=o, staff=True, students=students, tab=tab, att=att, absent=absent,
                    former=former, assessments=assessments, gmap=gmap, selected=selected, results=results,
                    structure=structure, prefinal=[a for a in assessments if a['category'] == 'prefinal'],
                    final=structure['final'], legacy=[a for a in assessments if not a['category']],
                    teacher_history=teacher_history, readonly_reason=reason, enrollments=enrollments, candidates=candidates,
                    can_enroll=u['role'] == 'admin' and definable_reason(o) is None,
                    can_grade=is_teacher and reason is None, can_delete_admin=u['role'] == 'admin',
                    can_define=is_teacher and definable_reason(o) is None)

    # ------------------------------------------------------------ assessments
    def definable_reason(o):
        """Why the assessment structure of an offering cannot be changed by its teacher, or None.
        Unlike grading, a draft (not yet open) semester is allowed so teachers can prepare the course."""
        if o['semester_status'] == 'closed':
            return N_('The semester is closed. Assessments are read-only.')
        if o['status'] != 'active':
            return N_('This course is archived. Assessments are read-only.')
        if o['archived_at'] is not None:
            return N_('The subject is archived. Assessments are read-only.')
        if o['group_id'] is None or o['group_deleted_at'] is not None:
            return N_('The group of this course was deleted. Assessments are read-only.')
        return None

    def assessment_fields(title, description, max_score, back):
        title, description = title.strip(), description.strip().replace('\r\n', '\n')
        if not 1 <= len(title) <= 160:
            raise FormError(400, _('Assessment name must have 1–160 characters.'), back)
        if len(description) > 2000:
            raise FormError(400, _('Description must be at most 2000 characters.'), back)
        try:
            max_val = max_score_value(max_score)
        except HTTPException as e:
            raise FormError(400, e.detail, back)
        return title, description, max_val

    def prefinal_weight(c, offering_id, raw, exclude_id, back):
        """Validate a Pre-Final weight against the fixed 60 % Pre-Final total (offering row must be locked)."""
        import performance as perf
        try:
            w = weight_value(raw)
        except HTTPException as e:
            raise FormError(400, e.detail, back)
        used = c.execute("""SELECT COALESCE(SUM(weight),0) n FROM assessments WHERE offering_id=%s AND category='prefinal'
            AND id<>%s""", (offering_id, exclude_id or 0)).fetchone()['n']
        used = Decimal(str(used))
        if used + w > perf.PREFINAL_WEIGHT:
            raise FormError(400, _('Pre-Final weights cannot exceed 60%. Already allocated: {used}%, remaining: {remaining}%, requested: {w}%.', used=fmt_num(used), remaining=fmt_num(perf.PREFINAL_WEIGHT - used), w=fmt_num(w)), back)
        return w

    def tab_url(offering_id, category):
        return '/academic/offering/%d?tab=%s' % (offering_id, 'final' if category == 'final' else 'prefinal')

    @app.post('/academic/assessment')
    def create_assessment(req: Request, offering_id: int = Form(...), category: str = Form('prefinal'), title: str = Form(''),
                          description: str = Form(''), max_score: str = Form(''), weight: str = Form(''),
                          csrf_token: str = Form(...)):
        """Create a Pre-Final assessment or the Final Exam. It is usable for grading immediately (no approval)."""
        import performance as perf
        guard(req, csrf_token)
        u = require(req, 'teacher')
        if category not in ('prefinal', 'final'):
            category = 'prefinal'
        back = tab_url(offering_id, category)
        title, description, max_val = assessment_fields(title, description, max_score, back)
        try:
            with db() as c:
                o = teacher_offering(c, offering_id, u['id'], lock=True)  # lock serialises the 60 % / one-final checks
                if definable_reason(o):
                    raise FormError(409, _(definable_reason(o)), back)
                if category == 'final':
                    if c.execute("SELECT 1 FROM assessments WHERE offering_id=%s AND category='final'", (offering_id,)).fetchone():
                        raise FormError(409, _('This course already has a Final Exam. Edit it instead of creating another one.'), back)
                    w = perf.FINAL_WEIGHT
                else:
                    w = prefinal_weight(c, offering_id, weight, None, back)
                a = c.execute('''INSERT INTO assessments(offering_id,kind,category,title,description,max_score,weight,scale,status,
                        created_by,updated_by,created_at,updated_at)
                    VALUES(%s,%s,%s,%s,%s,%s,%s,'points','approved',%s,%s,%s,%s) RETURNING id''',
                              (offering_id, 'exam' if category == 'final' else 'assignment', category, title, description,
                               max_val, w, u['id'], u['id'], now(), now())).fetchone()
                do_audit(c, u, 'assessment.created', a['id'], '%s (%s, max %s, weight %s%%) in %s %s' % (
                    title, perf.CATEGORY_LABELS[category], fmt_num(max_val), fmt_num(w), o['subject_code'], o['group_code_snapshot']))
        except UniqueViolation:
            raise FormError(409, _('This course already has a Final Exam. Edit it instead of creating another one.'), back)
        writable = writable_reason(o) is None
        notice(req, _('{category} "{title}" created.', category=_(perf.CATEGORY_LABELS[category]), title=title) + ' ' +
               (_('You can enter grades now.') if writable else _('Grades can be entered once the semester is open.')))
        return go(back_url('/academic/offering/%d' % offering_id, tab='grades', assessment=a['id']) + '#grading'
                  if writable else back)

    @app.post('/academic/assessment/update')
    def update_assessment(req: Request, assessment_id: int = Form(...), category: str = Form(''), title: str = Form(''),
                          description: str = Form(''), max_score: str = Form(''), weight: str = Form(''),
                          csrf_token: str = Form(...)):
        """Edit name, description, maximum and (Pre-Final) weight — also after grades exist. Legacy assessments without a
        category are configured here (category + weight). Every change is kept in assessment_revisions."""
        import performance as perf
        guard(req, csrf_token)
        u = require(req, 'teacher')
        try:
            with db() as c:
                a = c.execute('SELECT * FROM assessments WHERE id=%s', (assessment_id,)).fetchone()
                if not a:
                    raise HTTPException(404, _('Assessment not found'))
                o = teacher_offering(c, a['offering_id'], u['id'], lock=True)
                a = c.execute('SELECT * FROM assessments WHERE id=%s FOR UPDATE', (assessment_id,)).fetchone()
                if not a:
                    raise FormError(404, _('Assessment no longer exists.'), '/academic/offering/%d' % o['id'])
                new_cat = a['category'] or category
                back = tab_url(o['id'], a['category'] or 'prefinal')
                if definable_reason(o):
                    raise FormError(409, _(definable_reason(o)), back)
                if new_cat not in ('prefinal', 'final'):
                    raise FormError(400, _('Choose Pre-Final or Final Exam for this assessment.'), back)
                title, description, max_val = assessment_fields(title, description, max_score, back)
                # A lower maximum must not invalidate saved scores: nothing is clamped or deleted.
                too_high = c.execute('''SELECT u.full_name,g.score FROM grades g JOIN users u ON u.id=g.student_id
                    WHERE g.assessment_id=%s AND g.score > %s ORDER BY g.score DESC, u.full_name''', (assessment_id, max_val)).fetchall()
                if too_high:
                    raise FormError(409, _('Maximum score not changed: {n} saved score(s) are above {max_val} ({items}). Correct those grades first or choose a higher maximum.', n=len(too_high), max_val=fmt_num(max_val), items=', '.join(
                                        '%s: %s' % (r['full_name'], fmt_num(r['score'])) for r in too_high[:5])), back)
                if new_cat == 'final':
                    if not a['category'] and c.execute('''SELECT 1 FROM assessments WHERE offering_id=%s AND category='final'
                            AND id<>%s''', (o['id'], assessment_id)).fetchone():
                        raise FormError(409, _('This course already has a Final Exam. Configure this assessment as Pre-Final.'), back)
                    w = perf.FINAL_WEIGHT
                else:
                    w = prefinal_weight(c, o['id'], weight, assessment_id, back)
                changes = []   # stored in English (revision history, audit); shown translated via i18n.revision_text
                for label, old, new in (('Category', perf.CATEGORY_LABELS.get(a['category'], 'not configured'), perf.CATEGORY_LABELS[new_cat]),
                                        ('Name', a['title'], title), ('Max score', fmt_num(a['max_score']), fmt_num(max_val)),
                                        ('Weight', fmt_num(a['weight']) + '%' if a['weight'] is not None else 'none', fmt_num(w) + '%')):
                    if old != new:
                        changes.append('%s: %s → %s' % (label, old, new))
                if a['description'] != description:
                    changes.append('Description changed')
                if not changes:
                    notice(req, _('No changes to save.'))
                    return go(back)
                c.execute('''UPDATE assessments SET category=%s,kind=%s,title=%s,description=%s,max_score=%s,weight=%s,
                    updated_at=%s,updated_by=%s WHERE id=%s''', (new_cat, 'exam' if new_cat == 'final' else 'assignment', title,
                                                                    description, max_val, w, now(), u['id'], assessment_id))
                text = '; '.join(changes)
                c.execute('INSERT INTO assessment_revisions(assessment_id,editor_id,edited_at,changes) VALUES(%s,%s,%s,%s)',
                          (assessment_id, u['id'], now(), text))
                do_audit(c, u, 'assessment.updated', assessment_id, '%s: %s' % (title, text))
        except UniqueViolation:
            raise FormError(409, _('This course already has a Final Exam.'), back)
        notice(req, _('"{title}" updated ({text}). Results are recalculated automatically.', title=title,
                      text=i18n.revision_text(text)))
        return go(tab_url(o['id'], new_cat))

    def deletion_target(c, u, assessment_id, lock=False):
        """Load an assessment for deletion and check permission: admin anywhere, teacher only for their own writable course."""
        a = c.execute('SELECT id,offering_id FROM assessments WHERE id=%s', (assessment_id,)).fetchone()
        if not a:
            raise HTTPException(404, _('Assessment not found'))
        o = load_offering(c, a['offering_id'], lock)
        if u['role'] == 'teacher':
            if o['teacher_id'] != u['id']:
                raise HTTPException(403, _('Only the teacher currently assigned to this course can delete its assessments.'))
            if definable_reason(o):
                raise FormError(409, _(definable_reason(o)), '/academic/offering/%d' % o['id'])
        elif u['role'] != 'admin':
            raise HTTPException(403, _('Not permitted'))
        a = c.execute('SELECT * FROM assessments WHERE id=%s' + (' FOR UPDATE' if lock else ''), (assessment_id,)).fetchone()
        if not a:
            raise FormError(404, _('Assessment no longer exists.'), '/academic/offering/%d' % o['id'])
        return a, o

    def assessment_impact(c, assessment_id):
        return c.execute('''SELECT (SELECT COUNT(*) FROM grades WHERE assessment_id=%(a)s) grades,
            (SELECT COUNT(*) FROM grade_revisions r JOIN grades g ON g.id=r.grade_id WHERE g.assessment_id=%(a)s) grade_revisions,
            (SELECT COUNT(*) FROM assessment_revisions WHERE assessment_id=%(a)s) edits''', {'a': assessment_id}).fetchone()

    @app.post('/academic/assessment/delete')
    def delete_assessment(req: Request, assessment_id: int = Form(...), expected_grades: int = Form(-1),
                          confirm: str = Form(''), next: str = Form(''), csrf_token: str = Form(...)):
        """Permanent deletion of one assessment with its grades and their revision history (one transaction)."""
        guard(req, csrf_token)
        u = require(req)
        if u['role'] not in ('teacher', 'admin'):
            raise HTTPException(403, _('Not permitted'))
        with db() as c:
            a, o = deletion_target(c, u, assessment_id, lock=True)
            default_back = tab_url(o['id'], a['category']) if u['role'] == 'teacher' else '/academic/assessments'
            back = next if next.startswith('/academic') and not next.startswith('//') else default_back
            if confirm != 'delete':
                raise FormError(400, _('Deletion was not confirmed. Nothing was deleted.'), back)
            impact = assessment_impact(c, assessment_id)
            if impact['grades'] != expected_grades:
                raise FormError(409, _('"{title}" now has {grades} grade(s), not {expected_grades} as shown when you confirmed. Nothing was deleted — review the assessment and confirm again.', title=a['title'], grades=impact['grades'], expected_grades=expected_grades), back)
            c.execute('''DELETE FROM grade_revisions WHERE grade_id IN (SELECT id FROM grades WHERE assessment_id=%s)''',
                      (assessment_id,))
            c.execute('DELETE FROM grades WHERE assessment_id=%s', (assessment_id,))
            c.execute('DELETE FROM assessment_revisions WHERE assessment_id=%s', (assessment_id,))
            c.execute('DELETE FROM assessments WHERE id=%s', (assessment_id,))
            do_audit(c, u, 'assessment.deleted', assessment_id, '%s (%s) in %s %s %s: %d grade(s), %d grade revision(s) deleted' % (
                a['title'], {'prefinal': 'Pre-Final', 'final': 'Final Exam'}.get(a['category'], 'not configured'),
                o['subject_code'], o['group_code_snapshot'], o['label'], impact['grades'], impact['grade_revisions']))
        text = _('"{title}" and {grades} grade(s) were permanently deleted.', title=a['title'], grades=impact['grades'])
        if a['category'] == 'final':
            text += ' ' + _('The course has no Final Exam until a new one is created.')
        notice(req, text)
        return go(back)

    @app.get('/academic/assessment/{assessment_id}')
    def assessment_detail(req: Request, assessment_id: int):
        """Details of one assessment: definition, grades with weighted contribution, edit history."""
        import performance as perf
        u = require(req)
        if u['role'] not in ('teacher', 'admin'):
            raise HTTPException(403, _('Not permitted'))
        with db() as c:
            a = c.execute(ASSESSMENT_LIST_SQL + ' WHERE a.id=%s', (assessment_id,)).fetchone()
            if not a:
                raise HTTPException(404, _('Assessment not found'))
            if u['role'] == 'teacher' and a['teacher_id'] != u['id']:
                raise HTTPException(403, _('Only the teacher currently assigned to this course can open it.'))
            o = load_offering(c, a['offering_id'])
            grades = c.execute('''SELECT g.*,st.full_name student_name,st.email,
                (SELECT COUNT(*) FROM grade_revisions r WHERE r.grade_id=g.id) revisions
                FROM grades g JOIN users st ON st.id=g.student_id WHERE g.assessment_id=%s ORDER BY st.full_name''',
                               (assessment_id,)).fetchall()
            edits = c.execute('''SELECT r.*,e.full_name editor_name FROM assessment_revisions r LEFT JOIN users e ON e.id=r.editor_id
                WHERE r.assessment_id=%s ORDER BY r.id DESC''', (assessment_id,)).fetchall()
            creator = c.execute('SELECT full_name FROM users WHERE id=%s', (a['created_by'],)).fetchone() if a['created_by'] else None
            impact = assessment_impact(c, assessment_id)
        rows = [dict(g, pct=perf.assessment_pct(g['score'], a['max_score']),
                     contribution=perf.contribution(g['score'], a['max_score'], a['weight'])) for g in grades]
        can_delete = u['role'] == 'admin' or definable_reason(o) is None
        return view(req, 'academic_assessment', heading=a['title'], a=a, offering=o, grades=rows, edits=edits, creator=creator,
                    impact=impact, can_delete=can_delete)

    # ------------------------------------------------------------------ grades
    def grade_context(c, assessment_id, uid, back_default='/academic'):
        a = c.execute('SELECT * FROM assessments WHERE id=%s', (assessment_id,)).fetchone()
        if not a:
            raise FormError(404, _('Assessment not found.'), back_default)
        back = back_url('/academic/offering/%d' % a['offering_id'], tab='grades', assessment=a['id'])
        o = teacher_offering(c, a['offering_id'], uid, lock=True)
        ensure_writable(o, back)
        return a, o, back

    def insert_grade(c, a, student_id, value, uid):
        row = c.execute('''INSERT INTO grades(assessment_id,student_id,score,created_by,updated_by,created_at,updated_at)
            VALUES(%s,%s,%s,%s,%s,%s,%s) ON CONFLICT (assessment_id,student_id) DO NOTHING RETURNING id''',
                        (a['id'], student_id, value, uid, uid, now(), now())).fetchone()
        return row

    @app.post('/academic/grades')
    def enter_grades(req: Request, assessment_id: int = Form(...), student_id: List[int] = Form([]),
                     score: List[str] = Form([]), csrf_token: str = Form(...)):
        """Batch entry for one assessment. All-or-nothing: any invalid value saves nothing."""
        guard(req, csrf_token)
        u = require(req, 'teacher')
        with db() as c:
            a, o, back = grade_context(c, assessment_id, u['id'])
            if len(student_id) != len(score):
                raise FormError(400, _('Form is incomplete. Reload the page and try again.'), back)
            names = {s['id']: s['full_name'] for s in roster(c, o['id'])}
            entries, errors = [], []
            for sid, raw in zip(student_id, score):
                if not str(raw).strip():
                    continue
                if sid not in names:
                    raise HTTPException(403, _('Student is not on this course roster.'))
                try:
                    entries.append((sid, score_value(raw, a['max_score'])))
                except HTTPException:
                    errors.append('%s: "%s"' % (names[sid], raw))
            if errors:
                raise FormError(400, _('Not saved. Scores must be numbers from 0 to {max_score} — check {items}.', max_score=fmt_num(a['max_score']), items='; '.join(errors)), back)
            if not entries:
                raise FormError(400, _('Enter at least one score.'), back)
            for sid, value in entries:
                row = insert_grade(c, a, sid, value, u['id'])
                if not row:
                    raise FormError(409, _('{name} already has a grade for this assessment. Use Edit instead. Nothing was saved.', name=names[sid]), back)
                do_audit(c, u, 'grade.created', row['id'], '%s: %s' % (a['title'], value))
        notice(req, _('{n} grade(s) saved.', n=len(entries)))
        return go(back)

    @app.post('/academic/grade')
    def enter_grade(req: Request, assessment_id: int = Form(...), student_id: int = Form(...), score: str = Form(''),
                    csrf_token: str = Form(...)):
        guard(req, csrf_token)
        u = require(req, 'teacher')
        with db() as c:
            a, o, back = grade_context(c, assessment_id, u['id'])
            if not on_roster(c, o['id'], student_id):
                raise HTTPException(403, _('Student is not on this course roster.'))
            try:
                value = score_value(score, a['max_score'])
            except HTTPException as e:
                raise FormError(400, e.detail, back)
            row = insert_grade(c, a, student_id, value, u['id'])
            if not row:
                raise FormError(409, _('Grade already exists. Use Edit Grade.'), back)
            do_audit(c, u, 'grade.created', row['id'], '%s: %s' % (a['title'], value))
        notice(req, _('Grade saved.'))
        return go(back)

    @app.post('/academic/grade/edit')
    def edit_grade(req: Request, grade_id: int = Form(...), score: str = Form(''), version: int = Form(0),
                   reason: str = Form(''), csrf_token: str = Form(...)):
        guard(req, csrf_token)
        u = require(req, 'teacher')
        with db() as c:
            grade = c.execute('''SELECT gr.*,a.offering_id,a.max_score,a.title FROM grades gr
                    JOIN assessments a ON a.id=gr.assessment_id WHERE gr.id=%s FOR UPDATE OF gr''', (grade_id,)).fetchone()
            if not grade:
                raise HTTPException(404, _('Grade not found'))
            back = back_url('/academic/offering/%d' % grade['offering_id'], tab='grades', assessment=grade['assessment_id'])
            o = teacher_offering(c, grade['offering_id'], u['id'], lock=True)
            ensure_writable(o, back)
            if len(reason) > 500:
                raise FormError(400, _('Reason must be at most 500 characters.'), back)
            if grade['version'] != version:
                raise FormError(409, _('This grade was changed by someone else (now {score}). Review it and try again.', score=fmt_num(grade['score'])), back)
            try:
                value = score_value(score, grade['max_score'])
            except HTTPException as e:
                raise FormError(400, e.detail, back)
            if value == grade['score']:
                notice(req, _('Score unchanged.'))
                return go(back)
            updated = c.execute('''UPDATE grades SET score=%s,version=version+1,updated_at=%s,updated_by=%s
                WHERE id=%s AND version=%s RETURNING id''', (value, now(), u['id'], grade_id, version)).fetchone()
            if not updated:
                raise FormError(409, _('This grade was changed by someone else. Reload and try again.'), back)
            c.execute('INSERT INTO grade_revisions(grade_id,old_score,new_score,editor_id,edited_at,reason) VALUES(%s,%s,%s,%s,%s,%s)',
                      (grade_id, grade['score'], value, u['id'], now(), reason.strip()))
            do_audit(c, u, 'grade.edited', grade_id, '%s → %s' % (fmt_num(grade['score']), fmt_num(value)))
        notice(req, _('Grade updated from {old} to {new}.', old=fmt_num(grade['score']), new=fmt_num(value)))
        return go(back)

    @app.get('/academic/grade/{grade_id}/history')
    def grade_history(req: Request, grade_id: int):
        u = require(req)
        with db() as c:
            g = c.execute('''SELECT gr.*,a.title,a.kind,a.category,a.max_score,a.offering_id,o.teacher_id,sub.code,sub.name,s.label,
                  st.full_name student_name,cr.full_name creator_name FROM grades gr
                  JOIN assessments a ON a.id=gr.assessment_id JOIN course_offerings o ON o.id=a.offering_id
                  JOIN subjects sub ON sub.id=o.subject_id JOIN semesters s ON s.id=o.semester_id
                  JOIN users st ON st.id=gr.student_id LEFT JOIN users cr ON cr.id=gr.created_by WHERE gr.id=%s''',
                          (grade_id,)).fetchone()
            if not g:
                raise HTTPException(404, _('Grade not found'))
            if u['role'] == 'teacher' and g['teacher_id'] != u['id']:
                raise HTTPException(403, _('Not permitted'))
            if u['role'] == 'student' and g['student_id'] != u['id']:
                raise HTTPException(403, _('Not permitted'))
            if u['role'] == 'parent':
                linked = c.execute('SELECT 1 FROM parent_links WHERE parent_id=%s AND student_id=%s',
                                   (u['id'], g['student_id'])).fetchone()
                if not linked:
                    raise HTTPException(404, _('Linked grade not found'))
            if u['role'] not in ('admin', 'student', 'teacher', 'parent'):
                raise HTTPException(403)
            rows = c.execute('''SELECT r.*,u.full_name editor_name FROM grade_revisions r LEFT JOIN users u ON u.id=r.editor_id
                    WHERE grade_id=%s ORDER BY r.id DESC''', (grade_id,)).fetchall()
        back = ('/academic/parent/%d' % g['student_id'] if u['role'] == 'parent'
                else '/academic/offering/%d' % g['offering_id'])
        return view(req, 'academic_history', heading=_('Grade history'), rows=rows, grade=g, grade_id=grade_id, back=back)

    # --------------------------------------------------- teacher read-only pages
    @app.get('/academic/teacher/assessments')
    def teacher_assessments(req: Request, category: str = 'all'):
        """All assessments of the teacher's courses (no longer in the sidebar; managed from each course)."""
        u = require(req, 'teacher')
        if category not in ('all', 'prefinal', 'final', 'unconfigured'):
            category = 'all'
        with db() as c:
            rows = c.execute('''SELECT a.*,sub.code,sub.name,o.group_code_snapshot,s.label,s.status semester_status,o.status offering_status,
                (SELECT COUNT(*) FROM grades g WHERE g.assessment_id=a.id) grade_count
                FROM assessments a JOIN course_offerings o ON o.id=a.offering_id JOIN subjects sub ON sub.id=o.subject_id
                JOIN semesters s ON s.id=o.semester_id WHERE o.teacher_id=%s
                ORDER BY s.start_date DESC, sub.code, (a.category IS NULL), (a.category='final'), a.id''', (u['id'],)).fetchall()
        counts = {'all': len(rows)}
        for r in rows:
            k = r['category'] or 'unconfigured'
            counts[k] = counts.get(k, 0) + 1
        keep = [r for r in rows if category == 'all' or (r['category'] or 'unconfigured') == category]
        return view(req, 'teacher_assessments', heading=_('Assessments'), category=category, counts=counts, rows=keep)

    @app.get('/academic/teacher/gradebook')
    def teacher_gradebook(req: Request):
        u = require(req, 'teacher')
        with db() as c:
            courses = teacher_courses(c, u['id'])
            recent = c.execute('''SELECT g.id,g.score,g.updated_at,g.version,a.title,a.max_score,a.id assessment_id,
                st.full_name student_name,sub.code,o.id offering_id,o.group_code_snapshot
                FROM grades g JOIN assessments a ON a.id=g.assessment_id JOIN course_offerings o ON o.id=a.offering_id
                JOIN subjects sub ON sub.id=o.subject_id JOIN users st ON st.id=g.student_id
                WHERE o.teacher_id=%s ORDER BY g.updated_at DESC, g.id DESC LIMIT 15''', (u['id'],)).fetchall()
        return view(req, 'teacher_gradebook', heading=_('Gradebook'), courses=courses, recent=recent)
