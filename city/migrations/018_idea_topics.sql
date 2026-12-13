-- Daily ideas can rotate through project-specific topics.
ALTER TABLE projects ADD COLUMN ideas_topics text[] NOT NULL DEFAULT '{}';
ALTER TABLE projects ADD COLUMN ideas_per_day int NOT NULL DEFAULT 1
    CHECK (ideas_per_day BETWEEN 1 AND 5);
ALTER TABLE projects ADD COLUMN ideas_next_topic int NOT NULL DEFAULT 0
    CHECK (ideas_next_topic >= 0);
