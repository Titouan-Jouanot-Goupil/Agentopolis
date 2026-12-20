-- Worker pre-review (city/dispatcher/prereview.py): a report-only review job of a free worker
-- checks each work job in review; its verdict is kept on the reviewed job.
ALTER TABLE jobs DROP CONSTRAINT IF EXISTS jobs_kind_check;
ALTER TABLE jobs ADD CONSTRAINT jobs_kind_check CHECK (kind IN ('work', 'idea', 'review'));
ALTER TABLE jobs ADD COLUMN pre_review jsonb;
