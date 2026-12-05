-- SmartTrack QA fixes: server-side requests of the student AI study assistant (POST → 303 → GET, one-minute limit
-- only after a successful answer). Generated from academic.py MIGRATION_V5. Additive and idempotent.
-- Prefer `python app.py init-db`, which runs exactly these statements (after versions 1–4).
BEGIN;

CREATE TABLE IF NOT EXISTS student_coach_requests (
 id BIGSERIAL PRIMARY KEY,
 student_id BIGINT NOT NULL REFERENCES users(id),
 semester_id BIGINT,
 status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','succeeded','failed')),
 advice TEXT NOT NULL DEFAULT '',
 titles TEXT NOT NULL DEFAULT '[]',
 created_at BIGINT NOT NULL,
 finished_at BIGINT);

CREATE INDEX IF NOT EXISTS idx_student_coach_requests_student ON student_coach_requests(student_id, created_at);

COMMIT;
