-- Phase 4: the planner. Who asked for a project ('planner', or an admin's name):
-- a clone the planner asks for waits in 'awaiting_approval' until an admin
-- approves it on the Projects page.
ALTER TABLE projects ADD COLUMN requested_by text;
