-- The builder's own record of itself, so "is it running" and "why did it stop" can be
-- answered from the database rather than from a log nobody is watching.
--
-- directory_ticks: one row per tick of directory.build, with what it did and every error
-- it swallowed (a company that raised, a source that would not answer). The alert in
-- worker/handlers/directory.py reads the last few rows: a run of ticks that did nothing
-- but fail, while there was work to do, is mailed to the operators.
--
-- directory_state: the small facts the tick keeps between runs, as key/value jsonb:
-- when the last alert went out (so one failure does not mail every five minutes), and
-- whether the default targets have been seeded (so deleting one is respected).

CREATE TABLE IF NOT EXISTS directory_ticks (
  id          bigserial PRIMARY KEY,
  ran_at      timestamptz NOT NULL DEFAULT now(),
  duration_ms integer NOT NULL DEFAULT 0,
  built       integer NOT NULL DEFAULT 0,
  discovered  integer NOT NULL DEFAULT 0,
  rechecked   integer NOT NULL DEFAULT 0,
  refreshed   integer NOT NULL DEFAULT 0,
  purged      integer NOT NULL DEFAULT 0,
  -- How much was waiting when the tick ran: companies with no searched_at. A tick that
  -- built nothing with nothing queued is idle; one that built nothing with fifty queued
  -- is broken.
  queued      integer NOT NULL DEFAULT 0,
  -- [{"where": "build", "domain": "acme.com", "error": "ProviderError: ..."}]
  errors      jsonb NOT NULL DEFAULT '[]'::jsonb,
  -- The tick itself raised, outside any per-company guard.
  crashed     boolean NOT NULL DEFAULT false
);

CREATE INDEX IF NOT EXISTS directory_ticks_ran_at_idx ON directory_ticks (ran_at DESC);

CREATE TABLE IF NOT EXISTS directory_state (
  key         text PRIMARY KEY,
  value       jsonb NOT NULL DEFAULT '{}'::jsonb,
  updated_at  timestamptz NOT NULL DEFAULT now()
);
