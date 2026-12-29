ALTER TABLE sessions ADD COLUMN effort TEXT NOT NULL DEFAULT 'normal' CHECK (effort IN ('pr','normal','light'));
