-- The Usage page and the quota estimates read events by worker, kind and time.
CREATE INDEX events_worker_kind ON events (worker_id, kind, at);

-- A phone gets the city's alerts as long as the admin who registered it has an account.
ALTER TABLE push_subscriptions ADD COLUMN admin_id bigint REFERENCES admins(id) ON DELETE CASCADE;
