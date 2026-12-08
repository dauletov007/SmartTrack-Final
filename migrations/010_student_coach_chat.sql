-- SmartTrack: chat of the student AI study assistant. Generated from academic.py MIGRATION_V10. Additive and idempotent.
-- A request row with a question is one chat turn of that student and semester; rows without a question are unchanged.
-- Prefer `python app.py init-db`, which runs exactly these statements (after versions 1-9).
BEGIN;

ALTER TABLE student_coach_requests ADD COLUMN IF NOT EXISTS question TEXT;

COMMIT;
