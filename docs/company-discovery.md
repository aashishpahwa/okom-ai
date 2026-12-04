# Evidence-first company discovery

## VERIFIED — implemented, not deployed

Branch `vedant/company-discovery`, based on `origin/main` at
`c1e47c01cf3b82e8f81677bd9364c30564460e66` on 6 September 2026.

New campaigns can use:

```text
company_discovery → resolve_company_domains → operating_company_gate → research_entity
  jobs/funding/directories     root homepages        accepted companies only
```

The architect receives the adapter vocabulary, buyer-side query guidance, and requested
lead count. Its new company-source proposals are normalised server-side: all outgoing
paths cross resolution and the gate. Multiple source plans must merge after their gates.
Saved campaigns are not rewritten. `serp_discovery`, its organisation extractor, Exa,
and every other existing handler remain available under their existing credential rules.

### Source adapters

- `job_postings`: role/location searches, then employer extraction from JobPosting
  `hiringOrganization` JSON-LD or a grounded source-text extraction.
- `funding_news`: category/location funding searches; extract the funded business,
  not the publisher, investor, or quoted enterprise vendor.
- `directories`: category/location, association, and chamber searches; extract named
  listings from ItemList JSON-LD or source text, not the directory itself.

Every candidate retains its company name, evidence URL, quoted/structured evidence,
adapter, and discovery round. HTML is fetched using existing HTTP/selectolax. A blocked
page can use search-snippet evidence; invented company names and unsupported homepage
links are rejected. No authenticated-board access, proxy service, or new vendor is added.

Resolution chooses only a source-linked or search-observed homepage. It cannot invent a
domain. Paths, query strings and fragments never reach research; the selected root is
fetched again for identity checks. Private/local/IP addresses are rejected, and HTTP
redirect destinations are now checked before connecting as well.

### Two-pass resolution

The first pass hands a model the homepage hint from the source plus the roots that
`"<name>" <location> official company website` returned, and asks it to pick one. When it
picks nothing supported, a second bounded attempt runs before the candidate is rejected:
one search for `"<name>" official site <city>`, then at most four root fetches, accepting
a root only when the fetched page introduces itself as this company in its `<title>` or
`og:site_name`. Roots the first pass already offered are re-checked under the same rule,
because "the model would not vouch for it" and "the page says it is them" are different
questions. `resolution_method` records which pass resolved a candidate, `resolver` or
`site_identity`.

Name matching folds case, accents and punctuation, drops legal forms (Pvt, Ltd, LLP) from
the candidate name, and then requires the whole remaining name as a contiguous run of
tokens. Substring matching would accept "The Grand" inside "The Grandeur Hall"; a token
run does not. Body text is never consulted, because every directory page names the
businesses it lists, so only the two fields a site uses to introduce itself count. That is
what keeps the second attempt from lowering precision: it is evidence from the company's
own page rather than a looser definition of a homepage, and a directory root titles itself
after the directory, never after one of its listings.

### REPORTED, not reproduced here: the live run this pass answers

Operator-reported figures for a live run on the brief "venues and sponsors in Bengaluru":
71 candidates produced 4 accepted companies, and 51 were rejected at
`no_supported_homepage`. The 4 accepted were all real venues.

`no_supported_homepage` was doing its job. It is recorded when the resolver declines every
candidate root, and for a local venue those roots are delivery apps, review sites and
wedding directories. The venue's own site is not in the first four results, and refusing an
aggregator is the right answer to the list the model was given. Two things made that
refusal final rather than a first attempt:

- A candidate extracted from a directory listing carries the directory's own root as its
  only homepage hint, because a directory links its listings to its own detail pages. Any
  hint suppressed the fallback search entirely, so those candidates were rejected without a
  single search ever running for their name.
- The fallback search that did run asked for an "official company website", which is how a
  registered company describes itself and not how a banquet hall or a restaurant does.

Neither is a judgement about the company, which is why the answer is a second attempt and
not a weaker rule.

### Gate and count

The gate uses homepage title, description/Open Graph/JSON-LD metadata and bounded text.
One structured classification call has a 450-output-token limit and uses the existing
configured LLM and workspace credentials. No additional model/provider is introduced.

Classes: `operating_company`, `publisher`, `directory`, `vendor_competitor`, `too_large`,
`unknown`. Acceptance requires operating-company classification, buyer fit against the
brief, and an identity quote found verbatim in the fetched material. The brief alone
defines who counts as a buyer; the prompt names no industry of its own.

Geography and size are judged and stored in `company_gate_advisory`, but do not gate
acceptance: a homepage that never states its city or headcount is not evidence against the
company, and requiring it rejected real buyers for what the page omitted. Buyer fit is
also stored there and is required. Filter or tune on the advisory fields rather than
assuming geography or size were enforced. Quote matching folds case, width, whitespace
and the quote/dash glyphs a model rewrites, so typographic drift is not read as fabricated
evidence; an empty quote is still refused.

Unknown/unreadable results fail closed. Hiring/funding are budget signals, not proof of
purchasing intent or available budget.

A local configuration fault (a missing or invalid provider key) is raised, not absorbed
as a rejection: it repairs nothing on retry and is not a verdict on a company. Transient
upstream errors are still tolerated and counted into `source_errors` and `gate_errors`.
When failures reach half of everything attempted the stop reason is `sources_failing`
rather than `bounded_sources_exhausted`, so an outage does not read as "no buyers exist".

Rejected candidates are preserved with `company_gate_pass=false`, a stored reason and
stage `rejected`; the existing Leads stage filter can show them for audit. They are not
emitted to downstream research. Duplicate canonical domains and candidates beyond the
requested count are also retained, without extra gate calls. The table's All view still
includes rejected candidates; the gate's output count is the eligible-company count.

The first batch requests 3× the target by default. Rejected candidates trigger different
adapter query patterns, not repeated searches presented as pagination. When a round's
decisions are mostly resolution misses (`no_supported_homepage` or
`no_homepage_candidates`) rather than judgements about companies, the next round widens
instead of rotating: each adapter drops to two terms on its rotating pattern and adds two
widening patterns aimed at documents that link out to company sites, such as association
member lists, award rolls and editorial round-ups. A round full of "we could not find its
site" has not shown that these sources are out of buyers, so the next pattern of the same
adapter would buy the same aggregator pages again under a new name. Duplicate and surplus
rejections are bookkeeping and are counted as evidence neither way, so a round of
duplicates cannot suppress a widening the misses earned. A widened round costs about what
an ordinary round costs, trading depth on the same terms for breadth across source
families rather than spending the whole query budget at once. The gate reports
`widened_rounds`. Defaults are four
rounds, 200 candidates, and 36 source-search queries. Resolution can use up to two
searches per candidate: one to build the candidate list, and one more for the second
attempt when the first pass resolves nothing. The second attempt's page reads go through
the existing HTTP fetcher, which is priced at zero. The cost preview in
`core/nodes/registry.py` still prices resolution at one search per candidate, so a run
where most candidates need the second attempt spends more on search than the preview
shows; per-call metering remains authoritative for what is billed. All limits are configurable within validated bounds; the preview
includes bounded candidate/refill work rather than only accepted leads. Existing per-call
credit metering remains authoritative. Budget checks run between paid calls; reaching the
cap pauses the campaign through the existing Resume flow.

The gate returns `accepted`, `requested`, `shortfall`, `classifications`, `rounds`, and a
stop reason. Exhaustion never pads the result with rejected companies. Completed refill
rounds are checkpointed on the gate's own node run, and candidates with a recorded
resolution status are not resolved again after a retry or budget resume. This is not an
exactly-once guarantee for a provider call interrupted before its result can be persisted.
Budget guards can stop subsequent calls, not undo an already completed call's charge.

Example plan for the reported brief (industries/roles are design assumptions):

```json
{
  "brief": "mid-high ticket custom AI clients in India",
  "adapters": ["job_postings", "funding_news", "directories"],
  "roles": ["operations analyst", "customer support manager"],
  "categories": ["logistics", "manufacturing"],
  "location": "India",
  "target_count": 20,
  "overfetch_factor": 3,
  "max_rounds": 4,
  "max_candidates": 200,
  "max_search_queries": 36,
  "max_employees": 1000
}
```

The 1,000-employee ceiling is a configurable default, not a definition of “mid-high
ticket.” The architect is instructed to explain size/industry assumptions. A requested
count is a target, not a promise that qualifying businesses exist within the budget.

## VERIFIED — local validation of the recall pass

Run on 7 September 2026 against local PostgreSQL 16 with all 17 migrations applied, on a
disposable database.

- 498 backend tests passed, zero skips. 103 of them are `tests/test_company_discovery.py`.
- Ruff and `ruff format --check` passed. Mypy is unchanged at its existing 9-error
  baseline, none of them in `core/nodes/company_discovery.py`.
- The 11 new assertions were re-run with `confirm_homepage` stubbed to return nothing and
  `widen_next_round` forced false. All 11 failed, so they test the change rather than
  restate it.

### Precision under messy sources — SYNTHETIC, NOT A LIVE MEASUREMENT

`test_messy_sources_keep_precision_while_the_second_attempt_raises_recall` builds one
directory listing that names five things: two real venues, the directory itself, its media
partner, and a venue with no website. Every candidate carries the directory's root as its
only homepage hint, which is the shape the live run failed on. The search results for each
venue put a delivery app, the directory and a publisher ahead of the real site, and each of
those pages names the venue in its own body copy.

Accepted: the two real venues, both by `site_identity`. Rejected: the directory as
`directory`, the media partner as `publisher`, and the venue with no site at
`no_supported_homepage`. Buyer fit is true for every fixture, so the class is what does the
rejecting. A namesake, "The Grandeur Hotels & Resorts", sits in the results for "The
Grandeur Hall" and is refused by the name check alone. Accepted 2, requested 4, shortfall
2: the shortfall is reported, never padded.

Reproduce against a migrated, **disposable local** database:

```bash
# TEST_DATABASE_URL must point only to the disposable test database: fixtures truncate it.
python -m pytest -q tests/test_company_discovery.py -k "messy_sources or second_attempt"
```

## VERIFIED — open-source evaluation

Primary repositories and their documented interfaces were checked before implementation.
Existence/documentation verification is not a live scrape reliability benchmark.

| Option | Verified capability | Decision / INFERRED trade-off |
| --- | --- | --- |
| [JobSpy](https://github.com/speedyapply/JobSpy) | MIT job-board aggregation; `python-jobspy` / `scrape_jobs`; employer and job URL output | Do not add yet. Its own documentation discusses blocking and proxies; validate target-board access and freshness before making it a beta dependency. |
| [Crawl4AI](https://github.com/unclecode/crawl4ai) | Open-source crawler with browser and structured-extraction support | Do not add yet. Useful for permitted JS-only directories, but browser infrastructure is unnecessary for indexed pages/static JSON-LD in this change. |
| [dlt](https://github.com/dlt-hub/dlt) | Open-source Python data-loading/ETL library | Do not add. Could support bulk refresh later; does not itself solve buyer identification or relevance. |
| [selectolax](https://github.com/rushter/selectolax) | HTML parsing and CSS selectors; already an application dependency | Reuse the installed parser for metadata/JSON-LD. No board-specific scraper framework or new runtime dependency. |

## VERIFIED — local validation

- 424 backend tests passed against fresh PostgreSQL 16.2 with all 15 existing migrations;
  zero skips. PostgreSQL was isolated locally; no production database was accessed.
- 77 frontend tests passed; TypeScript and production build passed on Node 24.
- Both Ruff checks and `git diff --check` passed.
- Existing React Router future-flag and Vite bundle-size warnings remain.
- The Postgres skill review confirmed that continuation lookup uses the existing
  `(run_id, node_id)` unique index and retains workspace/campaign scope. No migration needed.

### Same-brief replay — SYNTHETIC, NOT A LIVE BEFORE/AFTER

The regression uses the exact brief above, real handlers, queued worker payloads,
PostgreSQL persistence and refill state. Only external search/fetch/model responses are
fixtures. Aliases below are synthetic identifiers, not anonymised real customers.

| Legacy source output | New accepted output |
| --- | --- |
| P01 — publisher | C01 — operating company, job evidence, root homepage |
| V01 — competing vendor | C02 — operating company, refill job evidence, root homepage |
| E01 — too large | Requested 2; accepted 2; shortfall 0; 2 rounds |

The new gate also preserves/rejects a directory fixture. The test asserts all three
adapters were exercised, source queries were not repeated, and rejection reasons were
stored. Reproduce against a migrated, **disposable local** database:

```bash
# TEST_DATABASE_URL must point only to the disposable test database: fixtures truncate it.
python -m pytest -q -s tests/test_company_discovery.py::test_same_brief_worker_replay_with_synthetic_sources
```

## INFERRED — expected improvement

Separating companies from source documents, requiring official-site evidence and applying
the gate before research should reduce publishers and competing enterprise vendors in
the research queue. The synthetic regression proves the control flow, not this real-world
quality claim.

## UNKNOWN — live quality and remaining work

No local Tavily/LLM credentials were configured. The original real lead list was not
provided. Therefore there is **no live same-brief rerun, real before/after list, measured
precision/recall, or proven real-world count attainment** in this report. No real names or
emails were printed. Production and CD were not changed.

The second attempt is expected to recover candidates that died at `no_supported_homepage`
without changing what the gate accepts, because it changes only which root reaches the gate
and leaves every gate rule untouched. That is a claim about control flow. There is no
measured live recall or precision figure for it, and the 71/4/51 run has not been replayed
against this version. Widening is likewise unproven against live search: the widening
patterns were written to reach documents that link out to company sites, and whether they
do has not been measured.

Validate with authorised credentials before deployment: manually label a fresh sample,
measure accepted-company relevance and per-accepted-company cost, and tune buyer roles,
categories and size policy. JS/login-blocked sources, sparse homepage geography/headcount,
stale hiring/funding evidence and conservative unknown rejection can produce a shortfall.
Neither hiring status nor funding freshness is independently verified by this version.
Real architect adapter choices, model judgments, and vendor availability remain unverified.
