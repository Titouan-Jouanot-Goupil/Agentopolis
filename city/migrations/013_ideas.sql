-- 0.9.11: per-project daily idea settings; jobs can be work or ideas.
ALTER TABLE projects ADD COLUMN ideas_enabled boolean NOT NULL DEFAULT false;
ALTER TABLE projects ADD COLUMN ideas_time text NOT NULL DEFAULT '09:00';
ALTER TABLE projects ADD COLUMN ideas_focus text NOT NULL DEFAULT 'both'
    CHECK (ideas_focus IN ('new', 'improve', 'both'));

ALTER TABLE jobs ADD COLUMN kind text NOT NULL DEFAULT 'work'
    CHECK (kind IN ('work', 'idea'));
