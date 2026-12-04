-- The decision-maker directory: who runs a company, where that was read, and whether
-- the address Okom has for them still works.
--
-- Three tables, none scoped to a workspace. The first two (domain_profiles,
-- address_outcomes) held facts about a domain and hashed outcomes; these hold named
-- people, which is a different privacy footprint and is why every fact has a row in
-- directory_evidence saying where it came from. A person in this table exists only
-- because a fetched public page, a public register or a structured open dataset named
-- them in their role, or because a workspace's own send delivered to them. Nothing is
-- bought in bulk, nothing comes from a breach, and a row that nobody re-confirms is
-- purged by the refresh tick (core/repositories/directory.py, PERSON_RETENTION).
--
-- An opt-out is honoured at this level: a person who asked one workspace to stop is
-- never handed to another (do_not_contact). See docs/DIRECTORY.md.

CREATE TABLE IF NOT EXISTS directory_organisations (
  domain          text PRIMARY KEY,
  name            text NOT NULL DEFAULT '',
  -- Free-text tags the operator or a campaign gave it: 'fintech', 'logistics'. A company
  -- can be several things; the tags are how a seed run is scoped and an export filtered.
  industries      text[] NOT NULL DEFAULT '{}',
  country         text NOT NULL DEFAULT '',
  headcount_band  text NOT NULL DEFAULT '',
  description     text NOT NULL DEFAULT '',
  -- The page that lists its people, when one was found, so a refresh re-reads that page
  -- rather than guessing paths again.
  leadership_url  text NOT NULL DEFAULT '',
  -- Structured identifiers that make a refresh cheap: a Wikidata item, a Companies House
  -- number. Empty when the sources that mint them had nothing.
  wikidata_id     text NOT NULL DEFAULT '',
  company_number  text NOT NULL DEFAULT '',
  -- When the sources were last run for this domain. NULL means never.
  searched_at     timestamptz,
  created_at      timestamptz NOT NULL DEFAULT now(),
  updated_at      timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS directory_organisations_industries_idx
  ON directory_organisations USING gin (industries);

CREATE TABLE IF NOT EXISTS directory_people (
  id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  domain          text NOT NULL REFERENCES directory_organisations(domain) ON DELETE CASCADE,
  first_name      text NOT NULL,
  last_name       text NOT NULL,
  -- slug(first).slug(last): the identity of a person within a domain, so "Priya Sharma"
  -- read from a team page and "Dr. Priya Sharma" from a press release are one row.
  name_key        text NOT NULL,
  title           text NOT NULL DEFAULT '',
  -- ceo | cfo | cto | coo | cmo | cro | cpo | chro | cio | ciso | founder | owner | chair |
  -- president | managing_director | partner | vp | head | director | general_manager |
  -- other. core/osint/roles.py is the one place a title becomes one of these.
  function        text NOT NULL DEFAULT 'other',
  -- c_level | founder | board | vp | head | director | other
  seniority       text NOT NULL DEFAULT 'other',
  email           text NOT NULL DEFAULT '',
  -- valid | probable | unverified | risky | invalid | '' (no address): the verifier's
  -- vocabulary, so a lead and a directory row read the same.
  email_status    text NOT NULL DEFAULT '',
  -- published | vendor | pattern_verified | pattern_probable | delivered | replied |
  -- operator: how the address was obtained, mirroring contact_provenance on a lead.
  email_provenance text NOT NULL DEFAULT '',
  email_verified_at timestamptz,
  -- current: named in the role the last time anyone looked. left: a newer sighting
  -- names someone else in the role, or the page no longer names them. unconfirmed: the
  -- refresh could not find them again but nothing says they left.
  status          text NOT NULL DEFAULT 'current'
                  CHECK (status IN ('current', 'left', 'unconfirmed')),
  do_not_contact  boolean NOT NULL DEFAULT false,
  do_not_contact_reason text NOT NULL DEFAULT '',
  first_seen_at   timestamptz NOT NULL DEFAULT now(),
  last_seen_at    timestamptz NOT NULL DEFAULT now(),
  created_at      timestamptz NOT NULL DEFAULT now(),
  updated_at      timestamptz NOT NULL DEFAULT now(),
  UNIQUE (domain, name_key)
);

CREATE INDEX IF NOT EXISTS directory_people_domain_idx ON directory_people (domain);
CREATE INDEX IF NOT EXISTS directory_people_function_idx
  ON directory_people (function) WHERE status = 'current';
CREATE INDEX IF NOT EXISTS directory_people_email_idx
  ON directory_people (lower(email)) WHERE email <> '';
-- The refresh tick's two scans: addresses due a re-check, and people due a re-sighting.
CREATE INDEX IF NOT EXISTS directory_people_verified_idx
  ON directory_people (email_verified_at) WHERE email <> '' AND status = 'current';
CREATE INDEX IF NOT EXISTS directory_people_seen_idx
  ON directory_people (last_seen_at) WHERE status = 'current';

CREATE TABLE IF NOT EXISTS directory_evidence (
  id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  person_id   uuid NOT NULL REFERENCES directory_people(id) ON DELETE CASCADE,
  -- team_page | search | press_release | profile_title | wikidata | companies_house |
  -- vendor | pattern | delivery | reply | operator
  source      text NOT NULL,
  url         text NOT NULL DEFAULT '',
  -- A verbatim quote from the fetched material that names the person in the role. Empty
  -- only for structured sources (a register row has no sentence to quote).
  quote       text NOT NULL DEFAULT '',
  -- What this evidence supports: {"title": "...", "email": "..."}.
  claims      jsonb NOT NULL DEFAULT '{}'::jsonb,
  seen_at     timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS directory_evidence_person_idx
  ON directory_evidence (person_id, seen_at DESC);

-- What the always-on builder is looking for: an industry, optionally a place, and the
-- roles wanted there. The worker's directory.build tick walks these round-robin,
-- discovering companies (Wikidata first, then search when a model is allowed) and
-- queueing them as organisations with searched_at NULL. `cursor` remembers how far each
-- source got so the next tick continues rather than restarts.
CREATE TABLE IF NOT EXISTS directory_targets (
  id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  industry      text NOT NULL,
  location      text NOT NULL DEFAULT '',
  roles         text[] NOT NULL DEFAULT '{}',
  enabled       boolean NOT NULL DEFAULT true,
  cursor        jsonb NOT NULL DEFAULT '{}'::jsonb,
  -- How many companies this target has queued so far, and the ceiling it stops at.
  discovered    integer NOT NULL DEFAULT 0,
  max_companies integer NOT NULL DEFAULT 500,
  last_run_at   timestamptz,
  created_at    timestamptz NOT NULL DEFAULT now(),
  UNIQUE (industry, location)
);

-- The builder runs for the platform, not for a tenant. Its vendor calls (all free by
-- default, see core/config.py) are still metered so /admin/usage can see them, under no
-- workspace: NULL here means "Okom's own cost", and no per-workspace read matches it.
ALTER TABLE usage_events ALTER COLUMN workspace_id DROP NOT NULL;

DROP TRIGGER IF EXISTS directory_organisations_updated_at ON directory_organisations;
CREATE TRIGGER directory_organisations_updated_at
  BEFORE UPDATE ON directory_organisations
  FOR EACH ROW EXECUTE FUNCTION set_updated_at();

DROP TRIGGER IF EXISTS directory_people_updated_at ON directory_people;
CREATE TRIGGER directory_people_updated_at
  BEFORE UPDATE ON directory_people
  FOR EACH ROW EXECUTE FUNCTION set_updated_at();
