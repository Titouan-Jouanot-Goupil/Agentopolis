-- Audit days (city/audits.py) start planner runs of their own kind; the first check refused them.
ALTER TABLE planner_reviews DROP CONSTRAINT planner_reviews_kind_check;
ALTER TABLE planner_reviews ADD CONSTRAINT planner_reviews_kind_check
    CHECK (kind IN ('jobs', 'issues', 'audit'));
