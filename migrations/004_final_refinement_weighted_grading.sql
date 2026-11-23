-- SmartTrack final refinement: weighted grading (Pre-Final 60% / Final Exam 40%), assessment approval retired.
-- Generated from academic.py MIGRATION_V4. Additive and idempotent: safe to run more than once.
-- Existing assessments keep all values, grades and revisions; they get category/weight NULL ("needs setup").
-- Prefer `python3 app.py init-db`, which runs exactly these statements (after versions 1–3).
BEGIN;

ALTER TABLE assessments ALTER COLUMN status SET DEFAULT 'approved';

ALTER TABLE assessments ADD COLUMN IF NOT EXISTS category TEXT;

ALTER TABLE assessments ADD COLUMN IF NOT EXISTS description TEXT NOT NULL DEFAULT '';

ALTER TABLE assessments ADD COLUMN IF NOT EXISTS weight NUMERIC(5,2);

ALTER TABLE assessments ADD COLUMN IF NOT EXISTS updated_by BIGINT REFERENCES users(id);

DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname='assessments_category_check') THEN
   ALTER TABLE assessments ADD CONSTRAINT assessments_category_check CHECK (category IS NULL OR category IN ('prefinal','final'));
   END IF; END $$;

DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname='assessments_weight_check') THEN
   ALTER TABLE assessments ADD CONSTRAINT assessments_weight_check CHECK (COALESCE(
     (category IS NULL AND weight IS NULL) OR (category='final' AND weight=40)
     OR (category='prefinal' AND weight > 0 AND weight <= 60), FALSE));
   END IF; END $$;

CREATE UNIQUE INDEX IF NOT EXISTS one_final_exam_per_offering ON assessments(offering_id) WHERE category='final';

CREATE TABLE IF NOT EXISTS assessment_revisions (
 id BIGSERIAL PRIMARY KEY,
 assessment_id BIGINT NOT NULL REFERENCES assessments(id),
 editor_id BIGINT REFERENCES users(id), edited_at BIGINT NOT NULL,
 changes TEXT NOT NULL DEFAULT '');

CREATE INDEX IF NOT EXISTS idx_assessment_revisions_assessment ON assessment_revisions(assessment_id);

COMMIT;
