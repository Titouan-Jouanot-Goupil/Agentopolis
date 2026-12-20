-- Full stop: the website asks the security service to stop every city container
-- until a wake time (city/fullstop.py); a host timer starts the city again.
ALTER TABLE security_tasks DROP CONSTRAINT security_tasks_kind_check;
ALTER TABLE security_tasks ADD CONSTRAINT security_tasks_kind_check
    CHECK (kind IN ('scan', 'patch', 'rollback', 'backup',
                    'health', 'website', 'passive', 'attack', 'drills', 'restore', 'review',
                    'restart', 'full_stop'));
