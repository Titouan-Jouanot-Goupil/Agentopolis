-- Phase 2: projects, jobs, workers, events, and the git tasks the dispatcher runs.
-- The database is the only channel between the website, the dispatcher and
-- (later) the planner. Job containers never reach it.

CREATE TABLE projects (
    id             bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    name           text NOT NULL UNIQUE CHECK (name ~ '^[a-z0-9][a-z0-9-]{0,39}$'),
    repo_url       text,                    -- null for a project started empty
    credential     text,                    -- name of a saved git credential; null = none
    default_branch text,
    path           text NOT NULL,           -- /srv/city/projects/<name>
    install_cmd    text,                    -- previews (later phases)
    build_cmd      text,
    output_dir     text,
    status         text NOT NULL DEFAULT 'paused'
                   CHECK (status IN ('awaiting_approval', 'active', 'paused', 'archived')),
    repo_state     text NOT NULL DEFAULT 'pending'
                   CHECK (repo_state IN ('pending', 'ready', 'failed')),
    created_at     timestamptz NOT NULL DEFAULT now(),
    updated_at     timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE workers (
    id           bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    slug         text NOT NULL UNIQUE,      -- file name without .toml
    name         text NOT NULL,
    adapter      text NOT NULL,
    image        text NOT NULL,
    config_file  text NOT NULL,
    config       jsonb NOT NULL DEFAULT '{}',
    capabilities text[] NOT NULL DEFAULT '{}',
    max_running  int NOT NULL DEFAULT 1 CHECK (max_running >= 0),
    cost_class   text NOT NULL DEFAULT 'paid' CHECK (cost_class IN ('free', 'included', 'paid')),
    status       text NOT NULL DEFAULT 'idle'
                 CHECK (status IN ('idle', 'working', 'sleeping', 'disabled', 'locked', 'error', 'removed')),
    available_at timestamptz NOT NULL DEFAULT now(),
    resets_at    timestamptz,
    budget_left  numeric,
    last_error   text,
    file_mtime   double precision,
    updated_at   timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE jobs (
    id               bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    project_id       bigint NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    parent_id        bigint REFERENCES jobs(id) ON DELETE SET NULL,
    title            text NOT NULL,
    goal             text NOT NULL,
    context          text NOT NULL DEFAULT '',
    done_criteria    text NOT NULL DEFAULT '',
    depends_on       bigint[] NOT NULL DEFAULT '{}',   -- jobs that must be accepted first
    capability       text NOT NULL DEFAULT 'code'
                     CHECK (capability IN ('code', 'research', 'long_context', 'hard', 'cheap')),
    priority         int NOT NULL DEFAULT 0,
    status           text NOT NULL DEFAULT 'ready'
                     CHECK (status IN ('ready', 'waiting_input', 'claimed', 'in_review', 'accepted',
                                       'retry', 'split', 'failed', 'cancelled')),
    pause_reason     text CHECK (pause_reason IN ('quota', 'lease_expired', 'reboot', 'patching')),
    worker_id        bigint REFERENCES workers(id),
    container_id     text,
    lease_expires_at timestamptz,
    attempts         int NOT NULL DEFAULT 0,
    handoff_count    int NOT NULL DEFAULT 0,
    token_budget     int,
    branch           text,
    base_commit      text,
    workdir          text,
    report           jsonb,
    log_tail         text,
    last_error       text,
    planner_feedback text,
    started_at       timestamptz,
    finished_at      timestamptz,
    created_at       timestamptz NOT NULL DEFAULT now(),
    updated_at       timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX jobs_claimable ON jobs (priority DESC, id) WHERE status IN ('ready', 'retry');
CREATE INDEX jobs_project ON jobs (project_id, id);
CREATE INDEX jobs_claimed ON jobs (lease_expires_at) WHERE status = 'claimed';

CREATE TABLE events (
    id        bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    job_id    bigint REFERENCES jobs(id) ON DELETE CASCADE,
    worker_id bigint REFERENCES workers(id) ON DELETE SET NULL,
    at        timestamptz NOT NULL DEFAULT now(),
    kind      text NOT NULL,   -- claimed | step | heartbeat | quota_hit | handoff | report | review | ...
    payload   jsonb NOT NULL DEFAULT '{}'
);
CREATE INDEX events_job ON events (job_id, id);

-- Git work the website asks for and the dispatcher runs in a short-lived
-- container: check (ls-remote), clone, init (empty project); delete removes a
-- deleted project's folder.
CREATE TABLE git_tasks (
    id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    project_id  bigint REFERENCES projects(id) ON DELETE CASCADE,
    kind        text NOT NULL CHECK (kind IN ('check', 'clone', 'init', 'delete')),
    args        jsonb NOT NULL DEFAULT '{}',
    status      text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'running', 'done', 'failed')),
    output      text NOT NULL DEFAULT '',
    result      jsonb,
    error       text,
    created_at  timestamptz NOT NULL DEFAULT now(),
    finished_at timestamptz
);
CREATE INDEX git_tasks_pending ON git_tasks (id) WHERE status = 'pending';
