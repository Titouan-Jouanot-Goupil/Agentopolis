-- Phase 6: handoffs.
--
-- A run that stops at 85% of its budget, or because its worker was disabled,
-- removed or locked, writes HANDOFF.md and goes back to ready with
-- pause_reason 'handoff' (one more handoff_count, the same attempt).
ALTER TABLE jobs DROP CONSTRAINT jobs_pause_reason_check;
ALTER TABLE jobs ADD CONSTRAINT jobs_pause_reason_check
    CHECK (pause_reason IN ('quota', 'lease_expired', 'reboot', 'patching', 'killed', 'handoff'));
