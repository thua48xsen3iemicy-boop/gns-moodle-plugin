-- Client address recorded once, when Moodle creates the session.
ALTER TABLE sessions ADD COLUMN launch_ip inet;

CREATE INDEX sessions_slot_history ON sessions (site, started_at DESC, id DESC)
    WHERE started_at IS NOT NULL AND slot_vmid IS NOT NULL;
