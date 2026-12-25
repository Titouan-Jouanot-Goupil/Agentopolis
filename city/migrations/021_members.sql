-- Members (created from the CLI like admins): they only chat. Each question is a report-only
-- "chat" job any worker answers; members never reach any other page.
ALTER TABLE admins ADD COLUMN role text NOT NULL DEFAULT 'admin' CHECK (role IN ('admin', 'member'));
ALTER TABLE jobs DROP CONSTRAINT IF EXISTS jobs_kind_check;
ALTER TABLE jobs ADD CONSTRAINT jobs_kind_check CHECK (kind IN ('work', 'idea', 'review', 'chat'));
CREATE TABLE chat_messages (
    id         bigserial PRIMARY KEY,
    admin_id   bigint NOT NULL,                    -- admins.id (deleted with the admin: city/db.py admin_delete)
    author     text NOT NULL CHECK (author IN ('you', 'worker', 'city')),
    body       text NOT NULL,
    job_id     bigint,
    worker     text,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX chat_messages_admin ON chat_messages (admin_id, id);
