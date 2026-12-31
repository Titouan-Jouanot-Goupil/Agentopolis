-- Files sent with a chat message, by the person or by the worker that answered. data goes after
-- 30 days (the message keeps saying what was sent); deleting the message or the account deletes them.
CREATE TABLE chat_files (
    id         bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    message_id bigint NOT NULL REFERENCES chat_messages(id) ON DELETE CASCADE,
    name       text NOT NULL,
    size       integer NOT NULL,
    data       bytea,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX chat_files_message ON chat_files (message_id);
