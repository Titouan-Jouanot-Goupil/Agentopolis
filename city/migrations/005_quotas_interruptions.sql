-- Phase 5: quotas, sleeping workers and interrupted jobs.
--
-- A worker that hits its quota sleeps until workers.available_at (= resets_at).
-- quota_hits counts quota errors in a row and sets the next back-off when the
-- error gives no reset time; wake_check asks for one tiny test request before
-- the worker takes jobs again (back-off only: a known reset time needs none).
ALTER TABLE workers ADD COLUMN quota_hits int NOT NULL DEFAULT 0;
ALTER TABLE workers ADD COLUMN wake_check boolean NOT NULL DEFAULT false;

-- A job whose container was killed from outside (exit 137 or 143, no report)
-- goes back to ready with pause_reason 'killed'. interruptions counts that in a
-- row, so a job that keeps dying ends as failed instead of looping.
ALTER TABLE jobs ADD COLUMN interruptions int NOT NULL DEFAULT 0;
ALTER TABLE jobs DROP CONSTRAINT jobs_pause_reason_check;
ALTER TABLE jobs ADD CONSTRAINT jobs_pause_reason_check
    CHECK (pause_reason IN ('quota', 'lease_expired', 'reboot', 'patching', 'killed'));
