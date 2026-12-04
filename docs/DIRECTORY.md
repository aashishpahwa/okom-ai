# The decision-maker directory

Who runs a company, where that was read, and whether the address Okom has for them still
works. Built from public material, kept fresh by a worker tick that never stops, and
written back to by every campaign, so the second workspace to meet a company pays nothing
to learn what the first one found.

Written 10 September 2026. Everything here is built; section 7 lists what is not.

## 1. What it is for

A campaign that starts from "fintech companies in London" spends most of its budget on
the same two questions for every company: who is the CEO, and what is their address. The
answers do not change per customer. `docs/EMAIL_FINDING.md` argued for keeping no lake of
personal data and generating addresses on the fly; this design changes that in one
respect, and says why in section 6: a directory of named people **with the evidence for
each fact and a retention rule** is defensible, a bought list is not, and the difference
between them is exactly what this schema records.

Three uses:

- **A campaign step.** `find_decision_makers` turns organisation leads into person leads
  (founders, the C-suite, or the roles the brief names), each with title, function, the
  URL and sentence that named them, and an address when one was confirmed.
- **A cheaper `find_contact`.** Its first route is now the directory: a person at the
  domain in a wanted role with a confirmed address is handed over before any vendor or
  page is asked.
- **A standing asset.** `scripts/directory.py target add "fintech" --location "United
  Kingdom"` tells the worker what to build; it discovers companies, finds their leaders,
  confirms addresses and re-checks them, on its own, at zero vendor cost with the default
  settings. `export` writes a CSV for the operator.

## 2. Sources, and what each may say

Everything is public and read the way a person would read it. In the order the finder
tries them, which is the order they pay off per call:

| Source | Cost | What it can name | Evidence kept |
|---|---|---|---|
| The company's own leadership page (`/team`, `/leadership`, `/about`, links whose text says team or management) | a page fetch | anyone the company lists, with the title it gives them | the page URL and the two lines as printed |
| schema.org `Person` entries on those pages | none | the same, structured | the URL and `name — jobTitle` |
| Wikidata | none | CEO (P169), chair (P488), founders (P112), directors (P1037), board (P3320), for companies with an item | the person's item URL |
| Companies House | none, with a free key | active officers of any UK company, with the occupation they declared | the register page |
| Search snippets of public profile pages (`site:linkedin.com/in`) | a search | name and title from the page's own title | the result URL and its title |
| Search snippets of news and press releases | a search, plus a model call to read them | appointments and the people quoted in their role | the result URL and a verbatim quote |

Rules that hold on every source:

- **A person exists only if the material names them in the role.** The heuristic reader
  (`people_from_text`) takes a name line followed by a title line; the model reader is
  held to the same standard `extract_organisations` uses for companies: the quote must
  be verbatim in what it was shown and must contain the name (`ground_people`).
- **LinkedIn itself is never fetched.** Only what a search engine shows of a public
  profile is read (hiQ, Proxycurl). No breach data, no scraped social graphs, no
  account-existence oracles (`docs/EMAIL_FINDING.md` section 4 lists what is refused).
- **A structured source's word does not outrank the company's own.** Companies House
  says "director" of everyone; a team page saying "Chief Executive Officer" wins in
  `merge_sightings`.
- **The model is the last resort, not the first.** Team pages are read without one, and
  the builder never calls one unless `DIRECTORY_USE_MODEL` is on. A campaign step may
  (`use_model`, default on), because the customer's brief is paying for the answer.

Addresses come from the same two places the rest of Okom trusts: the mail server
(`EmailVerifier.find_pattern`, the domain's learned patterns first) and, in a campaign
with a vendor configured, Tomba's finder. A published address beside the name is kept as
`published` and verified like any other.

## 3. Search without paying for it

The directory's search is `directory_search()` in `core/providers/search.py`: a cascade
of free engines, and Tavily only when `DIRECTORY_ALLOW_PAID_SEARCH` is on.

| Engine | Setting | Notes |
|---|---|---|
| SearXNG | `SEARXNG_URL` | The pilot box already runs one. Its `settings.yml` must list `json` under `search.formats`; the provider calls `/search?format=json`. |
| LangSearch | `LANGSEARCH_API_KEY` | Free web search API, Bing-shaped results, ten a call. Key from langsearch.com/api-keys. |
| Tavily | `TAVILY_API_KEY` + the flag | Paid. The campaign nodes keep using it directly; the directory only with permission. |

An engine that raises is skipped and the next tried; an engine that answers with
nothing ends the cascade with nothing. Both free engines are metered at zero so
`/admin/usage` shows the calls without a cost.

## 4. The schema

`db/migrations/20260910000100_directory.sql`. None of it is scoped to a workspace.

- `directory_organisations`: by domain. Name, industry tags (how a target scopes what
  it builds and an export filters), country, the leadership page once found, the
  Wikidata item and Companies House number once known, and `searched_at`.
- `directory_people`: one row per (domain, `name_key`), where the key is
  `slug(first).slug(last)` so "Dr. Priya Sharma" from a press release and "Priya Sharma"
  from the team page are one person. Title, plus the `function` and `seniority`
  `core/osint/roles.py` reads from it. The address, its status in the verifier's
  vocabulary, how it was obtained (`email_provenance`), and when it was last checked.
  `status` is `current`, `unconfirmed` (a re-read leadership page no longer names
  them) or `left`. `do_not_contact` is the opt-out.
- `directory_evidence`: every sighting, with `source`, `url`, the verbatim `quote` and
  the `claims` it supports. A person never exists without one. A delivery, a bounce and
  a reply are evidence rows too, so "how do you know" has an answer for every field.
- `directory_targets`: what the builder is looking for.

`usage_events.workspace_id` became nullable in the same migration: the builder works for
the platform and meters under no tenant.

## 5. The builder

`worker/handlers/directory.py`, job kind `directory.build`, every
`DIRECTORY_TICK_SECONDS` (300). Each tick does a bounded amount of each, in order:

1. **Build** up to `DIRECTORY_ORGANISATIONS_PER_TICK` (8) companies with no
   `searched_at`: run the sources, record sightings, confirm addresses for the most
   senior people with the mail server.
2. **Discover** more companies for the target least recently run: Wikidata's industry
   listing (`P452`, paged, free) until it runs dry, then, only with a model allowed, one
   listing page per query of "{industry} companies {location}" read for the companies it
   names. A target stops at `max_companies`.
3. **Re-check** up to `DIRECTORY_RECHECKS_PER_TICK` (40) addresses last verified over 90
   days ago. A server that will not say does not demote what a delivery taught.
4. **Refresh** companies last searched over 120 days ago, so a new CEO is noticed; a
   leadership page that no longer names someone marks them `unconfirmed`.
5. **Purge** people nobody has re-confirmed in 365 days.

Failures are per company: one that raises is stamped and skipped, and the refresh pass
returns to it. The tick reschedules itself in `finally`, and `ensure_directory_scheduled`
is an upkeep hook, the same shape as the send scheduler. `DIRECTORY_ENABLED=false`
turns it off; campaigns still read and write the directory.

**It starts with a list.** On the worker's first boot against a database,
`ensure_directory_scheduled` seeds `directory_targets` from `core/osint/targets.py`:
eighteen industries Okom's customers sell into (software as a service, financial
technology, IT consulting, digital marketing, logistics, manufacturing, health and
education technology, consulting, staffing, cybersecurity and so on) across India, the
United Kingdom, the United States, the United Arab Emirates and Singapore, each asking
for the CEO, founders, COO, CFO, CTO, CMO and CRO, capped at 500 companies a target. It
seeds exactly once (`directory_state.targets_seeded`), so a target an operator disables
or deletes stays that way. `scripts/directory.py target add` adds more.

**It says when it is failing.** Every tick writes a `directory_ticks` row: what it did,
how much was queued, and every error it swallowed, with the company or industry it was
working on. A tick has *failed* when it crashed, or when work was queued, nothing was
built, discovered, re-checked or refreshed, and errors were recorded; an idle tick with
nothing to do is not a failure. When `FAILING_TICKS` (3) in a row have failed, every
address in `ADMIN_EMAILS` gets one email through Brevo listing the distinct errors by
frequency with an example each, where to look, and that it will repeat at most every six
hours (`ALERT_COOLDOWN`); when a tick succeeds again they get one more saying so. With no
`BREVO_API_KEY` the same text goes to the worker log at error level.
`scripts/directory.py stats` prints the last eight ticks and whether an alert is open.

What every send teaches reaches it without the handlers knowing: `domains.record_outcome`
calls `directory.note_outcome`, so a delivery or reply makes the address `valid`, a hard
bounce makes it `invalid`, and a reply is a fresh sighting. An unsubscribe reply calls
`directory.opt_out`.

## 6. Privacy, and what makes this defensible

`EMAIL_FINDING.md` preferred no lake of personal data. This is one, so the terms are
explicit:

- **Provenance on every fact.** Article 14 of the GDPR asks what was collected, from where
  and why; `directory_evidence` answers per person, and the source is always a public
  page or register, never a purchase.
- **Business role data only.** Name, title, employer, work address. No personal
  addresses, no phone numbers, nothing about the person beyond the role.
- **Retention.** A person not re-confirmed within a year is deleted, not archived.
- **One opt-out for everyone.** A reply asking one workspace to stop sets
  `do_not_contact` and the directory never hands the person to another workspace. This
  is stricter than the law requires of separate controllers and is the right default for
  a product whose name is on every send.
- **Erasure by hand.** `scripts/directory.py forget priya@acme.com` or `--domain`.
- **No bulk read for tenants.** A workspace may look one company up
  (`GET /workspaces/{id}/directory/{domain}`, MCP `okom_directory_lookup`) and sees
  whether an address exists, not the address; a campaign step is what hands one over and
  charges for it. Exports are the operator's.
- **Jurisdiction.** The finder does not yet gate by country; a UK sole trader and a
  Canadian address are consent territory and belong on the decisions list below.

## 7. Decisions still open

1. Whether the directory should honour a workspace's own suppression list for other
   workspaces (today: only replies that say stop; a manual suppression stays local).
2. Country gating for Canada and UK sole traders, and whether a target may be told
   "consent territories excluded".
3. Whether a target with a model allowed should also read SEC EDGAR (DEF 14A officers,
   8-K appointments) for US listed companies. Free and complete, but each filing is
   megabytes and needs a model to read.
4. A screen for the operator. `scripts/directory.py stats` is the whole interface today.

## 8. Files

| Path | What |
|---|---|
| `core/osint/roles.py` | title to function and seniority; role words a brief may use |
| `core/osint/people.py` | sightings: heuristic and model readers, search, merge |
| `core/osint/wikidata.py`, `companies_house.py` | the structured sources |
| `core/osint/organisations.py` | companies from a listing page |
| `core/osint/finder.py` | `build_organisation`: one company end to end |
| `core/repositories/directory.py` | the tables, and the outcome and opt-out hooks |
| `core/nodes/decision_makers.py` | the `find_decision_makers` node |
| `worker/handlers/directory.py` | the tick |
| `scripts/directory.py` | stats, targets, import, build, tick, export, forget |
| `api/services/directory.py`, `api/routers/directory.py`, `api/mcp/tools/directory.py` | a workspace's lookup |
| `tests/test_osint.py`, `tests/test_directory.py` | pure and Postgres tests |
