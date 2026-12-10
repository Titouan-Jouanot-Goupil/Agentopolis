-- Automatic issue runs (0.9.13): the repo owner's open GitHub issues, and which planner run last took each one.
CREATE TABLE github_issues (
    repo               text NOT NULL,
    number             integer NOT NULL,
    title              text NOT NULL,
    body               text NOT NULL DEFAULT '',
    author             text NOT NULL,
    url                text NOT NULL,
    updated_at         timestamptz NOT NULL,
    state              text NOT NULL DEFAULT 'open' CHECK (state IN ('open', 'closed')),
    handled_updated_at timestamptz,
    handled_by         bigint,
    seen_at            timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (repo, number)
);

ALTER TABLE planner_reviews ADD COLUMN kind text NOT NULL DEFAULT 'jobs' CHECK (kind IN ('jobs', 'issues'));
ALTER TABLE planner_reviews ADD COLUMN issues integer[] NOT NULL DEFAULT '{}';
