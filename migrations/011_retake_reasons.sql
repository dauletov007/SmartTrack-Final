-- SmartTrack: retake reasons. Generated from academic.py MIGRATION_V11. Additive and idempotent.
-- Adds course_outcomes.retake_reason and fills it only for existing retakes ('absence', or 'both' when the recorded final
-- grade is also below 50 %). No grade, attendance, outcome or enrollment is changed.
-- Older 'failed' outcomes are converted separately and explicitly: python app.py reconcile-retakes (dry run first).
-- Prefer `python app.py init-db`, which runs exactly these statements (after versions 1-10).
BEGIN;

ALTER TABLE course_outcomes ADD COLUMN IF NOT EXISTS retake_reason TEXT;

UPDATE course_outcomes SET retake_reason = CASE WHEN grade_state='final' AND grade_pct < 50 THEN 'both' ELSE 'absence' END
 WHERE outcome='retake' AND retake_reason IS NULL;

COMMIT;
