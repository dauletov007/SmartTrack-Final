-- SmartTrack stage 3: absence and retakes. Generated from academic.py MIGRATION_V8. Additive and idempotent.
-- Existing courses stay unscheduled/unconfirmed, so no absence figure or retake is derived from historical data.
-- Prefer `python app.py init-db`, which runs exactly these statements (after versions 1-7).
BEGIN;

ALTER TABLE course_offerings ADD COLUMN IF NOT EXISTS schedule_confirmed_at BIGINT;

ALTER TABLE course_offerings ADD COLUMN IF NOT EXISTS schedule_confirmed_by BIGINT REFERENCES users(id);

ALTER TABLE course_offerings ADD COLUMN IF NOT EXISTS schedule_confirmed_minutes INTEGER;

CREATE TABLE IF NOT EXISTS course_outcomes (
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
 recorded_at BIGINT NOT NULL, recorded_by BIGINT REFERENCES users(id), superseded_at BIGINT);

CREATE UNIQUE INDEX IF NOT EXISTS one_live_outcome ON course_outcomes(offering_id, student_id) WHERE superseded_at IS NULL;

CREATE INDEX IF NOT EXISTS idx_course_outcomes_student ON course_outcomes(student_id, subject_id);

CREATE TABLE IF NOT EXISTS retake_enrollments (
 id BIGSERIAL PRIMARY KEY,
 outcome_id BIGINT NOT NULL UNIQUE REFERENCES course_outcomes(id),
 student_id BIGINT NOT NULL REFERENCES users(id),
 subject_id BIGINT NOT NULL REFERENCES subjects(id),
 from_offering_id BIGINT NOT NULL REFERENCES course_offerings(id),
 to_offering_id BIGINT REFERENCES course_offerings(id),
 to_enrollment_id BIGINT REFERENCES course_enrollments(id),
 status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','enrolled','void')),
 created_at BIGINT NOT NULL, enrolled_by BIGINT REFERENCES users(id), enrolled_at BIGINT,
 CHECK ((status='enrolled') = (to_offering_id IS NOT NULL)));

CREATE INDEX IF NOT EXISTS idx_retake_student ON retake_enrollments(student_id);

CREATE INDEX IF NOT EXISTS idx_retake_to_offering ON retake_enrollments(to_offering_id);

COMMIT;
