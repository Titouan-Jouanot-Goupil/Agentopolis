-- A job whose container the Docker daemon could not create, start or watch in
-- time goes back to ready (pause_reason 'docker'), counted like a kill.
ALTER TABLE jobs DROP CONSTRAINT jobs_pause_reason_check;
ALTER TABLE jobs ADD CONSTRAINT jobs_pause_reason_check
    CHECK (pause_reason IN ('quota', 'lease_expired', 'reboot', 'patching', 'killed', 'handoff',
                            'oom', 'unreachable', 'docker'));
