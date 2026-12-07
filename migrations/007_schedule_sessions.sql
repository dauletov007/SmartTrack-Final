-- SmartTrack stage 2: weekly class slots, dated class sessions (cancel / move) and the link from attendance sheets to
-- scheduled classes. Generated from academic.py MIGRATION_V7. Additive and idempotent: safe to run more than once.
-- Existing attendance stays as recorded (class_session_id NULL); no sessions or durations are invented for it.
-- Prefer `python app.py init-db`, which runs exactly these statements (after versions 1-6).
BEGIN;

CREATE TABLE IF NOT EXISTS class_slots (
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
 CHECK (end_time > start_time), CHECK (week_from >= 1 AND week_to >= week_from AND week_to <= 30));

CREATE UNIQUE INDEX IF NOT EXISTS one_active_slot
 ON class_slots(offering_id, weekday, start_time, week_from, week_to, week_pattern) WHERE status='active';

CREATE INDEX IF NOT EXISTS idx_class_slots_offering ON class_slots(offering_id);

CREATE TABLE IF NOT EXISTS class_sessions (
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
 CHECK (end_time > start_time));

CREATE UNIQUE INDEX IF NOT EXISTS one_session_per_slot_week ON class_sessions(slot_id, week_no) WHERE slot_id IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_class_sessions_offering ON class_sessions(offering_id, session_date);

CREATE INDEX IF NOT EXISTS idx_class_sessions_date ON class_sessions(session_date);

ALTER TABLE attendance_sessions ADD COLUMN IF NOT EXISTS class_session_id BIGINT REFERENCES class_sessions(id);

CREATE UNIQUE INDEX IF NOT EXISTS one_attendance_per_class_session ON attendance_sessions(class_session_id) WHERE class_session_id IS NOT NULL;

COMMIT;
