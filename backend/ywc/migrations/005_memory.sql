-- Personal memory between calls. Off for every profile until the user agrees.
ALTER TABLE profiles ADD COLUMN memory_on INTEGER NOT NULL DEFAULT 0 CHECK (memory_on IN (0,1));
ALTER TABLE profiles ADD COLUMN memory_followups INTEGER NOT NULL DEFAULT 0 CHECK (memory_followups IN (0,1));
ALTER TABLE profiles ADD COLUMN memory_consent INTEGER NOT NULL DEFAULT 0;  -- grows with every on or off, so late work is recognized
ALTER TABLE sessions ADD COLUMN memory_paused INTEGER NOT NULL DEFAULT 0 CHECK (memory_paused IN (0,1));
ALTER TABLE sessions ADD COLUMN memory_followed INTEGER NOT NULL DEFAULT 0 CHECK (memory_followed IN (0,1));
CREATE TABLE memories (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  profile_id TEXT NOT NULL REFERENCES profiles(id),
  category TEXT NOT NULL CHECK (category IN ('event','person','preference','goal','feeling','note')),
  subject TEXT NOT NULL,                 -- what the fact is about; the same subject may be the same fact
  fact TEXT NOT NULL,                    -- the small structured fact (JSON), never the whole utterance
  sensitive INTEGER NOT NULL CHECK (sensitive IN (0,1)),
  source TEXT NOT NULL CHECK (source IN ('auto','asked','edited')),
  session_id TEXT,                       -- where it was said; NULL if typed on the memory page
  utterance_id TEXT,
  said_on TEXT NOT NULL,                 -- local date it was said
  event_from TEXT, event_to TEXT,        -- equal when the date is certain; NULL when unknown
  mentioned_at TEXT,                     -- when the companion brought it up by itself
  revision INTEGER NOT NULL DEFAULT 1,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
CREATE INDEX memories_by_subject ON memories (profile_id, subject);
-- One row per handled fact of an utterance. It holds no content, so a repeat can neither copy nor bring back a memory.
CREATE TABLE memory_ops (
  profile_id TEXT NOT NULL,
  session_id TEXT NOT NULL,
  utterance_id TEXT NOT NULL,
  part TEXT NOT NULL,
  memory_id INTEGER,
  PRIMARY KEY (profile_id, session_id, utterance_id, part)
);
