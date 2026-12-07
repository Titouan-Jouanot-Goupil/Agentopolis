-- Phase 9: the city map and job views.

-- Restart a service from the City page: a task the dispatcher (which holds the
-- Docker socket) takes from the shared queue.
ALTER TABLE security_tasks DROP CONSTRAINT security_tasks_kind_check;
ALTER TABLE security_tasks ADD CONSTRAINT security_tasks_kind_check
    CHECK (kind IN ('scan', 'patch', 'rollback', 'backup',
                    'health', 'website', 'passive', 'attack', 'drills', 'restore', 'review',
                    'restart'));

-- Questions for you: a job the planner files with questions instead of work.
-- It waits (status waiting_input) until an admin answers on its page; the
-- answers become its report, and it goes to review for the planner.
ALTER TABLE jobs ADD COLUMN questions jsonb;

-- The job's changes, as the city measured them when it collected the branch.
CREATE TABLE job_diffs (
    job_id     bigint PRIMARY KEY REFERENCES jobs (id) ON DELETE CASCADE,
    diff       text NOT NULL,
    truncated  boolean NOT NULL DEFAULT false,
    head       text,
    updated_at timestamptz NOT NULL DEFAULT now()
);

-- Previews: each job's version of the site, built in a short-lived container
-- and served behind the admin login at /city/preview/<job>/<token>/.
CREATE TABLE previews (
    job_id       bigint PRIMARY KEY REFERENCES jobs (id) ON DELETE CASCADE,
    status       text NOT NULL DEFAULT 'pending'
                 CHECK (status IN ('pending', 'building', 'ready', 'failed')),
    head         text,
    log          text NOT NULL DEFAULT '',
    error        text,
    requested_by text NOT NULL DEFAULT '',
    created_at   timestamptz NOT NULL DEFAULT now(),
    started_at   timestamptz,
    finished_at  timestamptz
);
CREATE INDEX previews_pending ON previews (created_at) WHERE status = 'pending';

-- One-minute averages of each service's and worker's state and traffic, kept
-- 7 days, for the charts behind the City page's cards.
CREATE TABLE live_minutes (
    at     timestamptz NOT NULL,
    kind   text NOT NULL CHECK (kind IN ('service', 'worker')),
    name   text NOT NULL,
    state  text NOT NULL,
    rx_bps double precision NOT NULL DEFAULT 0,
    tx_bps double precision NOT NULL DEFAULT 0,
    cpu    double precision,
    mem    bigint,
    PRIMARY KEY (kind, name, at)
);
CREATE INDEX live_minutes_at ON live_minutes (at);

-- When each worker entered its current state, for "error for more than a
-- minute" (the banner, incident reports) and "time in the current state".
ALTER TABLE workers ADD COLUMN status_since timestamptz NOT NULL DEFAULT now();
CREATE FUNCTION workers_status_since() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.status IS DISTINCT FROM OLD.status THEN
        NEW.status_since := now();
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER workers_status_since BEFORE UPDATE ON workers
    FOR EACH ROW EXECUTE FUNCTION workers_status_since();

-- The dispatcher's live snapshot, rewritten every 2 seconds: unlogged, so it
-- writes no WAL (after a crash it is empty until the next sample).
CREATE UNLOGGED TABLE live_state (
    key        text PRIMARY KEY,
    value      jsonb NOT NULL,
    updated_at timestamptz NOT NULL DEFAULT now()
);
