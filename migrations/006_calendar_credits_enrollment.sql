-- SmartTrack stage 1: university calendar (term, teaching weeks, final exam period), subject credits and planned
-- contact hours, individual course enrollment. Generated from academic.py MIGRATION_V6. Additive and idempotent.
-- Existing semesters/subjects get NULL ("not set") for the new values; nothing is invented. Existing students keep their
-- courses: the academic group stays the default roster and course_enrollments only adds individual placements.
-- Prefer `python app.py init-db`, which runs exactly these statements (after versions 1–5).
BEGIN;

ALTER TABLE semesters ADD COLUMN IF NOT EXISTS term TEXT;

ALTER TABLE semesters ADD COLUMN IF NOT EXISTS teaching_weeks SMALLINT;

ALTER TABLE semesters ADD COLUMN IF NOT EXISTS exam_start DATE;

ALTER TABLE semesters ADD COLUMN IF NOT EXISTS exam_end DATE;

DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname='semesters_calendar_check') THEN
   ALTER TABLE semesters ADD CONSTRAINT semesters_calendar_check CHECK (
     (term IS NULL OR term IN ('autumn','spring','other'))
     AND (teaching_weeks IS NULL OR teaching_weeks BETWEEN 1 AND 30)
     AND ((exam_start IS NULL) = (exam_end IS NULL))
     AND (exam_end IS NULL OR (exam_end >= exam_start AND exam_end <= end_date AND exam_start >= start_date)));
   END IF; END $$;

ALTER TABLE subjects ADD COLUMN IF NOT EXISTS credits NUMERIC(4,1);

ALTER TABLE subjects ADD COLUMN IF NOT EXISTS contact_hours NUMERIC(6,2);

DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname='subjects_credits_check') THEN
   ALTER TABLE subjects ADD CONSTRAINT subjects_credits_check CHECK (
     (credits IS NULL OR (credits > 0 AND credits <= 60)) AND (contact_hours IS NULL OR (contact_hours > 0 AND contact_hours <= 2000)));
   END IF; END $$;

CREATE TABLE IF NOT EXISTS course_enrollments (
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
 CHECK ((status='active') = (ended_at IS NULL)));

CREATE UNIQUE INDEX IF NOT EXISTS one_active_enrollment_per_subject
 ON course_enrollments(student_id, subject_id, semester_id) WHERE status='active';

CREATE INDEX IF NOT EXISTS idx_course_enrollments_offering ON course_enrollments(offering_id) WHERE status='active';

COMMIT;
