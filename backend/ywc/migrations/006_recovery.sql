-- When a call was last known to be alive, so a truly abandoned one can be closed.
ALTER TABLE sessions ADD COLUMN last_seen_at TEXT;
-- The spoken introduction happens once, in the first call.
ALTER TABLE profiles ADD COLUMN introduced INTEGER NOT NULL DEFAULT 0 CHECK (introduced IN (0,1));
UPDATE profiles SET introduced = 1 WHERE EXISTS (SELECT 1 FROM sessions WHERE sessions.profile_id = profiles.id);
