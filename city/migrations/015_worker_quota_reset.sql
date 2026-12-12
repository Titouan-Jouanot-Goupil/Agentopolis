-- Keep the most recent time a sleeping quota window was cleared.
ALTER TABLE workers ADD COLUMN last_quota_reset_at timestamptz;
