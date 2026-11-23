-- SmartTrack US13–US21: lesson attendance (sessions, records, change history).
-- Generated from academic.py MIGRATION_V3. Additive and idempotent: safe to run more than once.
-- Prefer `python3 app.py init-db`, which runs exactly these statements.
BEGIN;

CREATE TABLE IF NOT EXISTS attendance_sessions (
 id BIGSERIAL PRIMARY KEY,
 offering_id BIGINT NOT NULL REFERENCES course_offerings(id),
 lesson_date DATE NOT NULL,
 lesson_no SMALLINT NOT NULL DEFAULT 1 CHECK (lesson_no BETWEEN 1 AND 8),
 topic TEXT NOT NULL DEFAULT '',
 created_by BIGINT REFERENCES users(id), created_at BIGINT NOT NULL,
 updated_by BIGINT REFERENCES users(id), updated_at BIGINT NOT NULL,
 UNIQUE (offering_id, lesson_date, lesson_no));

CREATE TABLE IF NOT EXISTS attendance_records (
 id BIGSERIAL PRIMARY KEY,
 session_id BIGINT NOT NULL REFERENCES attendance_sessions(id),
 student_id BIGINT NOT NULL REFERENCES users(id),
 status TEXT NOT NULL CHECK (status IN ('present','absent','excused')),
 recorded_by BIGINT REFERENCES users(id), recorded_at BIGINT NOT NULL,
 updated_by BIGINT REFERENCES users(id), updated_at BIGINT NOT NULL,
 version INTEGER NOT NULL DEFAULT 1,
 UNIQUE (session_id, student_id));

CREATE TABLE IF NOT EXISTS attendance_revisions (
 id BIGSERIAL PRIMARY KEY,
 record_id BIGINT NOT NULL REFERENCES attendance_records(id),
 old_status TEXT NOT NULL, new_status TEXT NOT NULL,
 editor_id BIGINT REFERENCES users(id), edited_at BIGINT NOT NULL);

CREATE INDEX IF NOT EXISTS idx_attendance_sessions_offering ON attendance_sessions(offering_id, lesson_date);

CREATE INDEX IF NOT EXISTS idx_attendance_records_student ON attendance_records(student_id);

CREATE INDEX IF NOT EXISTS idx_attendance_revisions_record ON attendance_revisions(record_id);

CREATE INDEX IF NOT EXISTS idx_grades_assessment ON grades(assessment_id);

COMMIT;
