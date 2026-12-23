-- The Usage page and the quota estimates read events by worker, kind and time.
CREATE INDEX events_worker_kind ON events (worker_id, kind, at);
