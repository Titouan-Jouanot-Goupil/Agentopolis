-- Phase 3: the Workers page. Test and login containers requested by the
-- website and run by the dispatcher; the typed PAID confirmation; tracked spend
-- of paid workers against their monthly cap.

CREATE TABLE worker_tasks (
    id           bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    worker_id    bigint NOT NULL REFERENCES workers(id) ON DELETE CASCADE,
    kind         text NOT NULL CHECK (kind IN ('test', 'login', 'logout')),
    status       text NOT NULL DEFAULT 'pending'
                 CHECK (status IN ('pending', 'running', 'done', 'failed', 'cancelled')),
    output       text NOT NULL DEFAULT '',
    result       jsonb,
    error        text,
    requested_by text NOT NULL DEFAULT '',
    created_at   timestamptz NOT NULL DEFAULT now(),
    started_at   timestamptz,
    finished_at  timestamptz
);
CREATE INDEX worker_tasks_pending ON worker_tasks (id) WHERE status = 'pending';
CREATE INDEX worker_tasks_worker ON worker_tasks (worker_id, kind, id);
-- At most one test and one login waiting or running per worker.
CREATE UNIQUE INDEX worker_tasks_one_open ON worker_tasks (worker_id, kind)
    WHERE status IN ('pending', 'running');

-- Small pieces of city state the website may change. The first lock of paid
-- workers needs both allow_paid_workers = true in settings.toml (which no
-- container can write) and the row 'paid_unlock' here (typed PAID).
CREATE TABLE city_state (
    key        text PRIMARY KEY,
    value      jsonb NOT NULL,
    updated_at timestamptz NOT NULL DEFAULT now()
);

-- What paid workers spent, for their monthly cap. A paid run that reports no
-- cost is recorded as the whole cap (estimated = true): unknown means stop.
CREATE TABLE spend (
    id        bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    worker_id bigint NOT NULL REFERENCES workers(id) ON DELETE CASCADE,
    job_id    bigint REFERENCES jobs(id) ON DELETE SET NULL,
    task_id   bigint REFERENCES worker_tasks(id) ON DELETE SET NULL,
    at        timestamptz NOT NULL DEFAULT now(),
    eur       numeric(12, 4) NOT NULL CHECK (eur >= 0),
    estimated boolean NOT NULL,
    note      text NOT NULL DEFAULT ''
);
CREATE INDEX spend_worker_at ON spend (worker_id, at);
