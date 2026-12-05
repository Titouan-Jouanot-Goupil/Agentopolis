-- Phase 1: admins, their sessions, and every login attempt.

CREATE TABLE admins (
    id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    name          text NOT NULL UNIQUE,
    password_hash text NOT NULL,           -- Argon2 only
    created_at    timestamptz NOT NULL,
    updated_at    timestamptz NOT NULL
);

CREATE TABLE sessions (
    token_hash bytea PRIMARY KEY,          -- HMAC of the cookie value
    admin_id   bigint NOT NULL REFERENCES admins(id) ON DELETE CASCADE,
    csrf       text NOT NULL,
    created_at timestamptz NOT NULL,
    last_seen  timestamptz NOT NULL
);
CREATE INDEX sessions_last_seen ON sessions (last_seen);

CREATE TABLE login_attempts (
    id     bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    at     timestamptz NOT NULL,
    name   text NOT NULL,
    ip     text NOT NULL,
    result text NOT NULL CHECK (result IN ('ok', 'bad', 'locked'))
);
CREATE INDEX login_attempts_name_at ON login_attempts (name, at);
CREATE INDEX login_attempts_ip_at ON login_attempts (ip, at);
