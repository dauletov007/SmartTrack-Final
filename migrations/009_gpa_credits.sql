-- SmartTrack stage 4: GPA. Generated from academic.py MIGRATION_V9. Additive and idempotent.
-- credits_frozen keeps the credits of closed semesters so a later change of a subject's credits does not rewrite GPA history.
-- Prefer `python app.py init-db`, which runs exactly these statements (after versions 1-8).
BEGIN;

ALTER TABLE course_offerings ADD COLUMN IF NOT EXISTS credits_frozen NUMERIC(4,1);

UPDATE course_offerings o SET credits_frozen=sub.credits FROM subjects sub, semesters s
 WHERE sub.id=o.subject_id AND s.id=o.semester_id AND s.status='closed' AND o.credits_frozen IS NULL AND sub.credits IS NOT NULL;

COMMIT;
