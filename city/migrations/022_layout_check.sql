-- The layout check (city/tester/layout.py) is a test the website and the CLI can ask for.
ALTER TABLE security_tasks DROP CONSTRAINT security_tasks_kind_check;
ALTER TABLE security_tasks ADD CONSTRAINT security_tasks_kind_check
    CHECK (kind IN ('scan', 'patch', 'rollback', 'backup',
                    'health', 'website', 'passive', 'attack', 'drills', 'restore', 'review', 'layout',
                    'restart', 'full_stop'));
