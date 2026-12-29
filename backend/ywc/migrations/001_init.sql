CREATE TABLE profiles (
  id TEXT PRIMARY KEY,
  preferred_name TEXT,
  voice TEXT NOT NULL DEFAULT 'Kore',
  onboarding TEXT NOT NULL DEFAULT 'pending' CHECK (onboarding IN ('pending','skipped','done')),
  fixture_only INTEGER NOT NULL DEFAULT 0 CHECK (fixture_only IN (0,1)),
  created_at TEXT NOT NULL
);
CREATE TABLE devices (
  id TEXT PRIMARY KEY,
  profile_id TEXT NOT NULL REFERENCES profiles(id),
  name TEXT NOT NULL,
  token_hash TEXT NOT NULL UNIQUE,
  created_at TEXT NOT NULL,
  revoked_at TEXT
);
CREATE TABLE enrollment_codes (
  code_hash TEXT PRIMARY KEY,
  profile_id TEXT NOT NULL REFERENCES profiles(id),
  expires_at REAL NOT NULL,
  used_at TEXT
);
CREATE TABLE sessions (
  id TEXT PRIMARY KEY,
  profile_id TEXT NOT NULL REFERENCES profiles(id),
  started_at TEXT NOT NULL,
  ended_at TEXT,
  quiet INTEGER NOT NULL DEFAULT 0 CHECK (quiet IN (0,1)),
  UNIQUE (profile_id, id)
);
CREATE TABLE exercises (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  profile_id TEXT NOT NULL REFERENCES profiles(id),
  name TEXT NOT NULL,
  load_basis TEXT NOT NULL CHECK (load_basis IN ('per_hand','total','unspecified')),
  UNIQUE (profile_id, name),
  UNIQUE (profile_id, id)
);
CREATE TABLE exercise_aliases (
  profile_id TEXT NOT NULL,
  alias TEXT NOT NULL,
  exercise_id INTEGER NOT NULL,
  PRIMARY KEY (profile_id, alias),
  FOREIGN KEY (profile_id, exercise_id) REFERENCES exercises(profile_id, id)
);
CREATE TABLE sets (
  id INTEGER PRIMARY KEY AUTOINCREMENT,          -- also the performance order
  profile_id TEXT NOT NULL,
  session_id TEXT NOT NULL,
  exercise_id INTEGER NOT NULL,
  weight REAL CHECK (weight IS NULL OR weight > 0),  -- NULL means not known, never zero
  unit TEXT CHECK (unit IN ('lb','kg')),
  weight_kg REAL,
  load_basis TEXT NOT NULL CHECK (load_basis IN ('per_hand','total','unspecified')),
  reps INTEGER CHECK (reps IS NULL OR reps > 0),
  set_number INTEGER NOT NULL,
  revision INTEGER NOT NULL DEFAULT 1,
  performed_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  CHECK ((weight IS NULL) = (unit IS NULL)),
  FOREIGN KEY (profile_id, session_id) REFERENCES sessions(profile_id, id),
  FOREIGN KEY (profile_id, exercise_id) REFERENCES exercises(profile_id, id)
);
CREATE INDEX sets_by_exercise ON sets (profile_id, exercise_id, id);
CREATE TABLE timers (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  profile_id TEXT NOT NULL,
  session_id TEXT NOT NULL,
  seconds INTEGER NOT NULL CHECK (seconds BETWEEN 5 AND 3600),
  state TEXT NOT NULL CHECK (state IN ('running','expired','cancelled')),
  created_at TEXT NOT NULL,
  FOREIGN KEY (profile_id, session_id) REFERENCES sessions(profile_id, id)
);
-- One row per utterance that committed something. A redelivery is answered from here.
CREATE TABLE applied (
  profile_id TEXT NOT NULL,
  session_id TEXT NOT NULL,
  utterance_id TEXT NOT NULL,
  call_key TEXT NOT NULL,
  result TEXT NOT NULL,
  PRIMARY KEY (profile_id, session_id, utterance_id, call_key)
);
