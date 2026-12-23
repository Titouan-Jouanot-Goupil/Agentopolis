-- Who answers a person's questions, as the names of the workers left out. Empty: any worker may.
ALTER TABLE admins ADD COLUMN chat_off text[] NOT NULL DEFAULT '{}';     -- refused by the admins, for a member
ALTER TABLE admins ADD COLUMN chat_skip text[] NOT NULL DEFAULT '{}';    -- not wanted by the person
