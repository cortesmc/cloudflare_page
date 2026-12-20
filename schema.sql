-- Schema for Joaquín's birthday site (Cloudflare D1 / SQLite).
-- Safe to run more than once.
-- Convention: 0 means "no limit" for max_people, and option_id = 0 means "no option" (lista).
-- Databases created with the first version (type CHECK, no mix_groups/grp columns) are upgraded
-- in place by the Worker on its first request (see ensure_schema() in src/entry.py).

CREATE TABLE IF NOT EXISTS meta (
  key   TEXT PRIMARY KEY,
  value TEXT NOT NULL
) STRICT;

CREATE TABLE IF NOT EXISTS activities (
  id          INTEGER PRIMARY KEY,
  type        TEXT    NOT NULL,  -- validated in logic.py (TYPES)
  title       TEXT    NOT NULL,
  emoji       TEXT    NOT NULL DEFAULT '',
  description TEXT    NOT NULL DEFAULT '',
  time_text   TEXT    NOT NULL DEFAULT '',
  location    TEXT    NOT NULL DEFAULT '',
  max_people  INTEGER NOT NULL DEFAULT 0,
  mix_groups  TEXT    NOT NULL DEFAULT '',  -- equipos: groups to mix, e.g. 'Jóvenes,Mayores'
  sort_order  INTEGER NOT NULL DEFAULT 0,
  created_by  TEXT    NOT NULL DEFAULT '',
  updated_at  TEXT    NOT NULL DEFAULT CURRENT_TIMESTAMP
) STRICT;

CREATE TABLE IF NOT EXISTS options (
  id          INTEGER PRIMARY KEY,
  activity_id INTEGER NOT NULL REFERENCES activities(id) ON DELETE CASCADE,
  label       TEXT    NOT NULL,
  color       TEXT    NOT NULL DEFAULT '',
  max_people  INTEGER NOT NULL DEFAULT 0,
  sort_order  INTEGER NOT NULL DEFAULT 0
) STRICT;
CREATE INDEX IF NOT EXISTS idx_options_activity ON options(activity_id);

-- uniq_key encodes the sign-up rule of each activity type and is enforced by the database:
--   lista / equipos / votacion /
--   torneo / retos             : "<activity_id>:<name_key>"            (one per name per activity)
--   turnos                     : "<activity_id>:<option_id>:<name_key>" (once per slot per name)
--   traer                      : "<activity_id>:<option_id>"            (one claimer per item)
CREATE TABLE IF NOT EXISTS signups (
  id          INTEGER PRIMARY KEY,
  activity_id INTEGER NOT NULL REFERENCES activities(id) ON DELETE CASCADE,
  option_id   INTEGER NOT NULL DEFAULT 0,
  name        TEXT    NOT NULL,
  name_key    TEXT    NOT NULL,
  uniq_key    TEXT    NOT NULL UNIQUE,
  grp         TEXT    NOT NULL DEFAULT '',  -- equipos with groups: the player's group
  created_at  TEXT    NOT NULL DEFAULT CURRENT_TIMESTAMP
) STRICT;
CREATE INDEX IF NOT EXISTS idx_signups_activity ON signups(activity_id);
CREATE INDEX IF NOT EXISTS idx_signups_option ON signups(option_id);

CREATE TABLE IF NOT EXISTS rsvps (
  id         INTEGER PRIMARY KEY,
  name       TEXT    NOT NULL,
  name_key   TEXT    NOT NULL UNIQUE,
  adults     INTEGER NOT NULL DEFAULT 1,
  kids       INTEGER NOT NULL DEFAULT 0,
  status     TEXT    NOT NULL CHECK (status IN ('si', 'no', 'tal_vez')),
  message    TEXT    NOT NULL DEFAULT '',
  updated_at TEXT    NOT NULL DEFAULT CURRENT_TIMESTAMP
) STRICT;

-- torneo: bracket matches per category (option_id); retos: challenges (option_id = 0, round = 0).
-- winner: 0 = not played yet, 1 = p1 won, 2 = p2 won.
CREATE TABLE IF NOT EXISTS matches (
  id          INTEGER PRIMARY KEY,
  activity_id INTEGER NOT NULL REFERENCES activities(id) ON DELETE CASCADE,
  option_id   INTEGER NOT NULL DEFAULT 0,
  round       INTEGER NOT NULL DEFAULT 0,
  slot        INTEGER NOT NULL DEFAULT 0,
  p1          TEXT    NOT NULL DEFAULT '',
  p2          TEXT    NOT NULL DEFAULT '',
  winner      INTEGER NOT NULL DEFAULT 0,
  created_at  TEXT    NOT NULL DEFAULT CURRENT_TIMESTAMP
) STRICT;
CREATE INDEX IF NOT EXISTS idx_matches_activity ON matches(activity_id);

-- Announcements ("Avisos") written by the admin.
CREATE TABLE IF NOT EXISTS announcements (
  id         INTEGER PRIMARY KEY,
  text       TEXT    NOT NULL,
  created_at TEXT    NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at TEXT    NOT NULL DEFAULT CURRENT_TIMESTAMP
) STRICT;
