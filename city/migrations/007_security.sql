-- Phase 7: the security service.
--
-- Trivy scans fill vulns; a patch run rebuilds outdated images, tests them on a
-- throwaway copy of the stack and rolls them out one service at a time, or
-- back. The website asks for a scan, a patch, a rollback or a backup through
-- security_tasks (the security container does the work; web has no Docker).

CREATE TABLE scans (
    id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    trigger     text NOT NULL DEFAULT '',          -- nightly | admin | cli | patch
    started_at  timestamptz NOT NULL DEFAULT now(),
    finished_at timestamptz,
    result      text CHECK (result IN ('ok', 'partial', 'failed')),
    summary     jsonb NOT NULL DEFAULT '{}',       -- {component: {CRITICAL: n, ..., error}}
    log         text NOT NULL DEFAULT ''
);

CREATE TABLE vulns (
    id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    component   text NOT NULL,                     -- vm | image:<name>
    package     text NOT NULL,
    installed   text NOT NULL DEFAULT '',
    fixed_in    text NOT NULL DEFAULT '',
    cve         text NOT NULL,
    severity    text NOT NULL CHECK (severity IN ('CRITICAL', 'HIGH', 'MEDIUM', 'LOW', 'UNKNOWN')),
    kind        text NOT NULL DEFAULT '',          -- debian, python-pkg, gobinary, ...
    title       text NOT NULL DEFAULT '',
    status      text NOT NULL DEFAULT 'open'
                CHECK (status IN ('open', 'patched', 'waiting_cooldown', 'needs_approval')),
    first_seen  timestamptz NOT NULL DEFAULT now(),
    last_seen   timestamptz NOT NULL DEFAULT now(),
    patched_at  timestamptz,
    UNIQUE (component, package, installed, cve)
);
CREATE INDEX vulns_not_patched ON vulns (component, severity) WHERE status <> 'patched';

CREATE TABLE patch_runs (
    id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    trigger     text NOT NULL DEFAULT '',          -- nightly | admin | cli | rollback
    started_at  timestamptz NOT NULL DEFAULT now(),
    finished_at timestamptz,
    images      jsonb NOT NULL DEFAULT '[]',       -- [{image, reasons, result, ...}]
    result      text CHECK (result IN ('ok', 'nothing', 'refused', 'rolled_back', 'failed')),
    log         text NOT NULL DEFAULT ''
);

CREATE TABLE security_tasks (
    id           bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    kind         text NOT NULL CHECK (kind IN ('scan', 'patch', 'rollback', 'backup')),
    status       text NOT NULL DEFAULT 'pending'
                 CHECK (status IN ('pending', 'running', 'done', 'failed', 'cancelled')),
    options      jsonb NOT NULL DEFAULT '{}',
    requested_by text NOT NULL DEFAULT '',
    error        text,
    created_at   timestamptz NOT NULL DEFAULT now(),
    started_at   timestamptz,
    finished_at  timestamptz
);
-- At most one task of each kind waiting or running.
CREATE UNIQUE INDEX security_tasks_one_open ON security_tasks (kind) WHERE status IN ('pending', 'running');

CREATE TABLE backups (
    id     bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    at     timestamptz NOT NULL DEFAULT now(),
    file   text NOT NULL DEFAULT '',
    bytes  bigint NOT NULL DEFAULT 0,
    result text NOT NULL CHECK (result IN ('ok', 'failed')),
    error  text
);

-- The pinned third-party tools: notify only. A new release shows with the end
-- of its 7-day cool-down; an admin bumps the pin in the repo.
CREATE TABLE tool_releases (
    tool          text PRIMARY KEY,
    images        text NOT NULL DEFAULT '',
    installed     text NOT NULL DEFAULT '',
    latest        text NOT NULL DEFAULT '',
    latest_at     timestamptz,
    cooldown_ends timestamptz,
    checked_at    timestamptz NOT NULL DEFAULT now(),
    error         text
);
