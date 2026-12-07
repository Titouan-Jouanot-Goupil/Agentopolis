-- 0.9.6: pull requests, build checks, automatic reviews.

-- The admin's per-project switch: the planner may ask the city to push a branch
-- and open a pull request (merge request) on the project's remote. Off by default.
ALTER TABLE projects ADD COLUMN allow_pull_requests boolean NOT NULL DEFAULT false;

-- A push: the city builds the branch (when the project has a build command),
-- pushes it with the project's saved credential and opens the pull request.
ALTER TABLE git_tasks DROP CONSTRAINT git_tasks_kind_check;
ALTER TABLE git_tasks ADD CONSTRAINT git_tasks_kind_check
    CHECK (kind IN ('check', 'clone', 'init', 'delete', 'push'));

-- Automatic reviews: the dispatcher starts a headless planner run when jobs
-- reach review. One row per run; 'busy' means the admin was using the planner,
-- 'limit' that the Pro limits were reached (sleep_until: the reset).
CREATE TABLE planner_reviews (
    id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    jobs        bigint[] NOT NULL DEFAULT '{}',
    status      text NOT NULL DEFAULT 'running'
                CHECK (status IN ('running', 'done', 'failed', 'busy', 'limit')),
    summary     text NOT NULL DEFAULT '',
    error       text,
    turns       integer,
    sleep_until timestamptz,
    started_at  timestamptz NOT NULL DEFAULT now(),
    finished_at timestamptz
);
CREATE INDEX planner_reviews_started ON planner_reviews (started_at);
