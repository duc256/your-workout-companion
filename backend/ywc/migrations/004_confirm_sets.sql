ALTER TABLE profiles ADD COLUMN confirm_sets INTEGER NOT NULL DEFAULT 1 CHECK (confirm_sets IN (0,1));
ALTER TABLE sessions ADD COLUMN pending TEXT;
