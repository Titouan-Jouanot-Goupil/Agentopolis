-- Issue runs: keep the latest owner-authored comments for follow-up requests.
ALTER TABLE github_issues
    ADD COLUMN owner_comments jsonb NOT NULL DEFAULT '[]';
