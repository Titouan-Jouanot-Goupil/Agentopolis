-- Phase 8: the tester.
--
-- Plain scripts break and probe the city on a schedule: health checks, website
-- checks, scans, attack scans on a throwaway copy, crash drills and backup
-- restore tests. Each run is a test_runs row; what a run finds is a findings
-- row, open until a later run of the same source no longer finds it.

-- Crash drills run jobs of their own, claimed only by the drill workers.
ALTER TABLE jobs DROP CONSTRAINT jobs_capability_check;
ALTER TABLE jobs ADD CONSTRAINT jobs_capability_check
    CHECK (capability IN ('code', 'research', 'long_context', 'hard', 'cheap', 'drill'));

-- oom: the container hit its memory cap (only it stops; the job goes back to ready).
-- unreachable: the worker lost its network (it sleeps a little; the job goes back).
ALTER TABLE jobs DROP CONSTRAINT jobs_pause_reason_check;
ALTER TABLE jobs ADD CONSTRAINT jobs_pause_reason_check
    CHECK (pause_reason IN ('quota', 'lease_expired', 'reboot', 'patching', 'killed', 'handoff',
                            'oom', 'unreachable'));

-- The tester takes its work from the same queue as the security service: the
-- website's "Run now" buttons and the tester CLI add a task, each service
-- claims only its own kinds.
ALTER TABLE security_tasks DROP CONSTRAINT security_tasks_kind_check;
ALTER TABLE security_tasks ADD CONSTRAINT security_tasks_kind_check
    CHECK (kind IN ('scan', 'patch', 'rollback', 'backup',
                    'health', 'website', 'passive', 'attack', 'drills', 'restore', 'review'));

CREATE TABLE test_runs (
    id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    kind        text NOT NULL,                     -- health | website | passive | attack | drills | restore | review | drill:<name>
    trigger     text NOT NULL DEFAULT '',          -- schedule | asked by <who> | boot
    started_at  timestamptz NOT NULL DEFAULT now(),
    finished_at timestamptz,
    result      text CHECK (result IN ('ok', 'findings', 'failed', 'skipped')),
    summary     jsonb NOT NULL DEFAULT '{}',
    log         text NOT NULL DEFAULT ''
);
CREATE INDEX test_runs_kind ON test_runs (kind, id DESC);

CREATE TABLE findings (
    id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    source      text NOT NULL,                     -- health | website | passive | attack | restore | review | drills
    key         text NOT NULL,                     -- stable within its source: header:x-frame-options
    severity    text NOT NULL CHECK (severity IN ('critical', 'high', 'medium', 'low', 'info')),
    title       text NOT NULL,
    detail      text NOT NULL DEFAULT '',
    status      text NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'resolved')),
    first_seen  timestamptz NOT NULL DEFAULT now(),
    last_seen   timestamptz NOT NULL DEFAULT now(),
    resolved_at timestamptz,
    reported_at timestamptz,                       -- the status report that announced it
    UNIQUE (source, key)
);
CREATE INDEX findings_open ON findings (severity) WHERE status = 'open';
