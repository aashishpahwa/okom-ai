# Finding an address: how Okom does it today and how it should

Research date: 9 September 2026. Sources are linked at the end; numbers from vendor
marketing are marked as such. Nothing in this document is built yet.

## 1. What runs today

`find_contact` (`core/nodes/handlers.py`) takes a lead with a `domain` and tries four
things in order. PR #41 (9 September 2026) added the in-house verifier and the third row;
the same day's follow-up, described in section 9, added what the rows say about
accept-all domains and memory.

| Step | What it does | Provenance written | Sent to? |
|---|---|---|---|
| Scrape | Fetches `/contact`, `/write-for-us`, `/about` and any link whose text says contact or editor; takes the best `mailto:` ranked by mailbox name (`editor`, `press`, `hello`, `info`...) | `published` | yes |
| Vendor | Tomba domain search or Apollo, if a key exists; takes any of the ten addresses the vendor knows for the domain, preferring a title that matches `prefer_roles` | `vendor` | yes |
| People | Searches `"{company}" "{role}" site:linkedin.com/in`, reads names from profile titles, tries the address patterns against the domain's mail server | `pattern_verified` when the server confirmed one, `pattern_probable` when an accept-all domain's learned pattern produced one | yes / with the opt-in |
| Model | One Tavily search for `"{domain} contact email"`, the model extracts an address, the verifier probes it | `llm_verified` when confirmed, else `llm_inferred` | yes / **no** |

`verify_email` uses Reoon when a key exists, otherwise `core/providers/verify.py`: what
the outcome record says about the address, syntax, MX over DNS-over-HTTPS, one `RCPT TO`
for the address and one for a random mailbox. `enroll_sequence` sends to `valid`, holds
`unverified` and `probable` unless the campaign set `allow_unverified`, holds `invalid`
and `risky` outright, and skips `llm_inferred`.

Neither the deployment nor the pilot settings file carries a Tomba, Apollo or Reoon key, so
the pilot runs scrape, then people search, then the model, with the in-house verifier
behind all three. Outbound port 25 from the Hostinger box is open but capped at 5
messages a minute; when the port cannot be reached the verifier's circuit breaker stops
spending a timeout per address and `accept_mx_only` lets a domain with mail servers enrol.

### What was wrong with it before 9 September

1. **It found inboxes, not people.** The node was written for link building, where the
   target is `editor@`. The company discovery pipeline produces buyers, and a buyer is a
   named person with a title. PR #41 added the people path.
2. **A catch-all domain was `valid`.** The verifier returned `valid` with a flag when the
   server said yes to a random mailbox, and the pattern finder returned the most common
   pattern as `valid` on such domains. That is the Apollo failure mode the benchmarks
   punish: about a third of business domains are catch-all (31.4% of 1.6M domains in the
   OrbiSearch probe; 38% in Hunter's; near 100% behind Barracuda and Proofpoint), and a
   guess there ships as a bounce. Fixed: `probable`, and nothing at all without evidence.
3. **The one signal that resolves catch-all was thrown away.** A bounce only wrote a
   suppression row. It never marked the address, never informed the domain, and never
   reached another workspace about to send to the same address. Worse, a recipient
   refusal at send time was non-retryable, so the send step set the whole **mailbox** to
   `error`: one bad address took the customer's inbox offline. Fixed: section 9.
4. **Nothing was learned per domain.** Each verifier instance re-resolved the same MX and
   re-probed the same accept-all check. There was no record of the domain's provider,
   whether it accepts everything, what pattern it uses, or which addresses had delivered.
   Fixed: `domain_profiles` and `address_outcomes`.
5. **Still true: the verifier probes from the API's own IP.** The Hostinger box serves
   okom.ai and has no PTR record for a verification hostname, so a mail server that
   looks up who is asking sees a web host. Section 5 says where the probes should run.

## 2. What the research says

Three things decide whether a finder is any good, and the vendors agree on all three.

**Finding is pattern inference plus evidence, not a database.** Every serious vendor
learns the domain's format from addresses it has seen, generates a candidate for the name,
and verifies. Sendburg's 336,782-profile study gives the prior when nothing is known:
`first.last` 47.7%, `flast` 26.8%, `first` 8.1%, everything else under 3% each. `first@`
is common under 50 staff and vanishes above 1,000, where `first.last` is 63 to 74%. Two or
three observed name-and-address pairs on the same pattern is what vendors call a confirmed
pattern. Database vendors (Apollo, Prospeo, Snov) win recall against known-good lists and
lose on real sends; Dropcontact measured 25 to 33% of professional addresses turning over
each year.

**Catch-all resolution is the whole competitive difference, and the way it is done is
fragile.** On a catch-all domain SMTP cannot distinguish candidates. Vendors that claim to
resolve Microsoft 365 and Google Workspace catch-alls (Findymail, Icypeas, LeadMagic,
BounceBan, Dropcontact) keep the method secret. What can be pieced together: Google
account-existence oracles (Dropcontact's benchmark says Google patched a Calendar endpoint
in February 2026 that "some enrichment solutions" depended on), the Microsoft
`GetCredentialType` enumeration endpoint, sign-up probes against Slack and Trello, and
sending blank mail and watching for bounces (Scrubby). All of these are someone else's
terms of service, one was closed overnight, and none measures deliverability. The only
technique that measures deliverability is bounce feedback from real sends, which Apollo
buys from connected inboxes and Datagma buys from sending platforms.

**The benchmarks contradict each other because of catch-all.** Anymail Finder scores 98.9%
accuracy in its own verifier-panel test and 15.8% hard bounces in Dropcontact's
20,000-address real-send test. The only vendors that look good in both kinds of test are
Findymail (1.1% hard bounce, 70.9% coverage) and Dropcontact (0.9%, 69.4%). A single vendor
finds 30 to 60%; a ten-vendor waterfall reaches 85 to 95% but one practitioner measured 68%
usable after verification, because each fallback vendor returns what the stricter ones
rejected. The bounce rate that matters for domain reputation is 2%, and no vendor
guarantees it.

**The mechanics that a verifier of our own has to respect:**

- `RCPT TO` without `DATA` is the probe; `VRFY` is disabled everywhere. `250` means
  exists, `550 5.1.1` means not, `4xx` means ask again later (greylisting, RFC 6647).
  Exchange tarpits unknown recipients for 5 seconds by default; probe many addresses on one
  connection and the IP is blocked.
- Google Workspace rejects unknown users unless an admin routed them somewhere, so it is
  the most verifiable provider. Microsoft 365 rejects with `550 5.4.1` when the domain is
  Authoritative (the default, Directory Based Edge Blocking) and accepts everything when it
  is Internal relay. Proofpoint, Mimecast, Barracuda and IronPort front-ends usually accept
  at the edge and decide later. The MX record says which of these you are talking to.
- The probing IP needs a PTR record whose name resolves back to it, an EHLO name that
  matches, and SPF for the sender domain, or Google and Microsoft reject it outright since
  2024 and 2025 respectively.
- Hostinger does not block outbound port 25 on the VPS but caps it at 5 messages a minute.
  DigitalOcean, GCP and Azure block it with no unblock; Hetzner and OVH unblock on request.
- The defensible legal posture is Dropcontact's: generate and verify on the fly, keep no
  personal-data lake, document a legitimate-interest assessment, treat UK sole traders and
  Canada as consent territory.

## 3. What Okom has that a finder cannot buy

A standalone finder guesses and then hopes. Okom is the sender. Four things follow.

1. **Ground truth on every send.** An address that was accepted and did not bounce in 72
   hours delivered. An address that returned `5.1.1` does not exist. A reply is a person.
   Datagma pays sending platforms for this signal; Okom produces it as a by-product of the
   thing the customer already asked for.
2. **A domain is not personal data, and it is shared.** The mail provider, the catch-all
   status, the address pattern and its sample count belong to `acme.com`, not to anyone at
   Acme. They can be learned once and read by every workspace. The customer's own
   authorisation to send is what produces them.
3. **The campaign is a graph.** Finding a person, learning a pattern, producing a candidate
   and verifying it can be four nodes with four provenances, each charged or not on its own
   terms, instead of one node that either sets an address or does not.
4. **Billing is per result.** The result price should land where the result is proven. A
   contact charged when its first email is accepted and stays unbounced is a contact the
   customer will never dispute, and a guess that bounced costs them nothing.

The process below is built on those four facts. The difference from every vendor in the
research is not a cleverer SMTP trick. It is that resolution comes from sends the customer
authorised, on infrastructure Okom runs, with a source URL or a delivery on every address.

## 4. The process

```
domain_profile ──► find_people ──► learn_pattern ──► infer_address ──► verify_address ──► enroll_sequence
   (free,           (evidence,        (per domain,      (candidates,       (tiered by         (valid lane,
    cached)          no invention)     cached)           not billed)        provider)          probe lane)
                                                                                 ▲                  │
                                                                                 └──── learn ◄──────┘
                                                                                   (bounce, delivered, reply)
```

### Stage 0. Domain profile, once per domain, shared across workspaces

A new table `domain_profiles`, keyed by canonical domain and deliberately **not**
workspace-scoped: the only such table besides `schema_migrations`. Refreshed after 30 days
or on a bounce.

| Column | Source | Used for |
|---|---|---|
| `provider` | MX suffix: `aspmx.l.google.com` Google, `mail.protection.outlook.com` Microsoft 365, `pphosted.com` Proofpoint, `mimecast.com`, `barracudanetworks.com`, `iphmx.com` IronPort, `mx.zoho.com`, else self-hosted, none | Picks the verification tier |
| `accepts_unknown` | One `RCPT TO` for a random local part, once | Decides whether SMTP can say no |
| `negative_code` | The code the random probe got (`550 5.1.1`, `550 5.4.1`, `450`, `250`) | Microsoft 5.4.1 is a trustworthy no; 450 means greylisted, retry |
| `patterns` | jsonb: pattern, distinct sample count, last seen, sources | Candidate ranking |
| `headcount_band` | From the company research, if known | Prior when there are no samples |
| `probed_at`, `probe_error` | | Shown on the lead so "unverified" has a reason |

Address-level memory lives beside it in `address_outcomes`: an HMAC of the lowercase
address (keyed with `ENCRYPTION_KEY`), the outcome (`delivered`, `bounced`, `replied`),
the pattern it matched, and when. It is cross-workspace on purpose: an address that
bounced for one customer will bounce for the next, and the hash is not readable as an
address. This is the one privacy decision in the design; it is called out in section 7.

### Stage 1. `find_people`: who, with evidence

Input: an organisation lead (`domain`, `organisation_name`, the brief's target roles).
Output: person leads with `first_name`, `last_name`, `title`, `evidence_url`,
`evidence_quote`. The same rule as `extract_organisations`: a person exists only if a
fetched page names them. Nothing is invented.

Sources, in the order they pay off per fetch:

1. The company's own site: team, about, leadership, contact, author bylines, careers.
   Rendered with JavaScript for the team page only, because that is Hunter's stated blind
   spot.
2. Documents on the company's own site: `site:{domain} filetype:pdf` and `docx`. Press
   releases and brochures end with a named contact and an address.
3. Wire press releases: `"@{domain}" site:prnewswire.com OR businesswire.com OR
   globenewswire.com`. One or two named contacts and an almost certain pattern sample.
4. Registries for names and titles at companies with no team page: SEC EDGAR 8-K exhibit
   99.1 and DEF 14A for US listed companies, Companies House officers for the UK.
5. Search snippets of public LinkedIn profiles for name and title only. LinkedIn itself
   is never fetched (hiQ, Proxycurl). A paid people index (Exa websets, already a provider)
   is the substitute when a workspace has a key.

For agencies, publishers and companies under ten people the shared inbox is the right
target, not a fallback. The existing scrape keeps doing that job, but its output is a
separate result kind, `role_inbox`, with its own price and its own email copy: a routing
request, not a pitch.

### Stage 2. `learn_pattern`: the domain's format, once

Runs when the domain profile has fewer than two confirmed samples. Gathers every
`@{domain}` address that sits next to a name:

- everything `find_people` already fetched (free);
- one exact-string search `"@{domain}"` plus one with `filetype:pdf` (two searches, cached
  for the domain, not per lead);
- the wire press release hit from stage 1;
- Okom's own `address_outcomes` rows for the domain with `delivered` or `replied`, which
  are the strongest samples there are.

Each pair is classified against the pattern set (`first.last`, `flast`, `first`,
`firstlast`, `first_last`, `f.last`, `last`, `last.first`, `firstl`, `first-last`). The
domain's patterns are stored with their distinct sample counts, recency weighted; a domain
with two live patterns is recorded as mixed, not forced to one. With no samples the prior
is Sendburg's distribution shifted by headcount band.

Normalisation follows what mail systems do: lowercase, fold accents to ASCII, delete
apostrophes and spaces (`O'Brien` to `obrien`, `De La Cruz` to `delacruz`), particles both
kept and dropped, hyphenated surnames as kept, dropped and first half, both `ue` and `u`
for umlauts on a `.de`, `.at` or `.ch` domain, paternal surname first for two-surname
Hispanic and Portuguese names. Nicknames only formal to short (Robert to rob) and ranked
below the literal, from a published table, never from the model.

### Stage 3. `infer_address`: candidates, not billed

For each person: the top candidates by pattern probability, capped at eight. The node
writes `email_candidates` (ranked, each with its pattern and the sample count behind it)
and sets `email` only when a candidate is `published` (the exact address appeared on a
fetched page) or the top candidate's pattern has two or more confirmed samples. Provenance
is `pattern_inferred` with the sources attached, so the lead page can show "matched
`first.last`, confirmed by 3 addresses on acme.com/team and one press release".

Nothing is charged here. A candidate is not a result.

### Stage 4. `verify_address`: tiered by what the provider can say

Replaces `verify_email`. Tier A always runs; the domain profile picks the rest.

**Tier A, free, every address.** Syntax, disposable-domain list, role detection, MX
present. A failure here is `invalid` with a reason.

**Tier B, SMTP, only where the domain can say no.** Google Workspace, Microsoft 365 with a
`5.4.1` negative, Zoho, and any self-hosted server whose random probe was refused. One
`RCPT TO` per connection, one connection per MX per minute, `4xx` re-queued with `run_at`
30 minutes out (the queue already does delays), two attempts then `unverified` with reason
`greylisted`. Runs from a verification host with its own clean IP, PTR and EHLO name, never
from the Hostinger box that serves the API and never from a customer's mailbox. Until that
host exists, a BYO Reoon key in deep mode stands in, exactly as today.

**Tier C, catch-all domains.** SMTP has no answer, so the tier produces a score, not a
verdict, from signals Okom is allowed to use:

| Signal | Effect |
|---|---|
| `address_outcomes` says `delivered` or `replied` for any workspace | `probable`, high |
| `address_outcomes` says `bounced` | `invalid` |
| Exact address published on a fetched page | `probable`, high |
| Top pattern has two or more confirmed samples | `probable` |
| One sample or prior only | `unverified`, reason `catch_all_unresolved` |
| Gravatar profile exists for the address | small upgrade, never on its own |

Explicitly not used: Microsoft `GetCredentialType`, Google account or Calendar oracles,
sign-up probes against Slack or Trello, blank test emails, breach data, GitHub commit
addresses for outreach. Every one of these is a third party's terms of service, and the
February 2026 Google closure shows what a product built on them is worth the next morning.

`email_status` becomes five states, and every non-valid state carries `email_status_reason`
so the lead page can distinguish "not checked" from "cannot be checked" from "checked and
failed":

| Status | Meaning | Gate |
|---|---|---|
| `valid` | Provider said yes, or delivered before | valid lane |
| `probable` | Catch-all domain, evidence behind the candidate | probe lane |
| `unverified` | Not checked, or checked without an answer | held unless opted in |
| `risky` | Role, disposable, full mailbox, provider rate-limited us | held |
| `invalid` | Provider said no, or bounced | dropped |

### Stage 5. Two lanes in the send scheduler

`enroll_sequence` enrols `valid` as it does now. `probable` enrols into a probe lane that
the send tick treats differently:

- at most a workspace-set share of each mailbox's daily cap, default 10%, so a bad batch
  cannot move the bounce rate of the whole mailbox;
- step 1 only, with steps 2 and later scheduled 72 hours after acceptance and cancelled
  on a bounce;
- the lane pauses on its own when its trailing 7-day bounce rate passes 3%, and the whole
  campaign pauses at 2% over its last 200 sends, the same shape as `UnprofitableCampaign`
  in `budget_guard`, so Resume replays the node.

Hunter's advice is to keep accept-all under 2 to 5% of a list. The lane makes that a
setting with a default rather than advice.

### Stage 6. Learn from every send

This is the stage that makes the others compound.

- **Bounce parsing.** Inbound mail the negotiator labels `bounce` is parsed as a delivery
  status notification (RFC 3464): the failed recipient and the status code are read from
  the `message/delivery-status` part, or from the body when the sender did not attach one.
  `5.1.1` and `5.1.10` write `bounced` to `address_outcomes` and set the lead `invalid`;
  `5.7.x` is a policy rejection and marks the mailbox, not the address; `4.x.x` is left
  alone.
- **Recipient refused at send time** writes the same `bounced` row and marks the lead,
  and no longer sets the mailbox to `error`. A retryable mailbox fault and a dead recipient
  are different things and get different rows.
- **Delivered.** A message accepted 72 hours ago with no bounce writes `delivered`, and
  the domain profile gains a confirmed sample for the pattern the address matched. Two
  delivered addresses on a domain are a confirmed pattern for every workspace after.
- **Replied** writes `replied`. It already ends the enrolment.

The upkeep hook that sweeps inbound rows is the natural place for the 72 hour check.

### Stage 7. Charge at proof

`charge_result` stays idempotent through `result_events`; only the moment it is called
moves.

| Provenance and status | Charged when |
|---|---|
| `published` or `vendor`, any status | On verification `valid`, or on delivery if the domain is catch-all |
| `pattern_inferred`, `valid` | On verification |
| `pattern_inferred`, `probable` | On delivery (72 hours unbounced) or reply |
| `role_inbox` | On verification, at a lower `RESULT_PRICES` entry |
| Anything `unverified`, `risky`, `invalid` | Never |

The immediate fix, independent of the rest: stop calling `charge_contact` on the
`llm_inferred` branch, because that result is never used.

## 5. Infrastructure it needs

- **A verification host.** Hostinger allows port 25 but caps it at 5 a minute and the IP
  also serves okom.ai; probing from it risks the API's reputation for nothing. A small VPS
  at a provider that opens 25 on request (OVH, Hetzner after the first invoice, Contabo by
  default) with a PTR record for `verify.okom.ai`, an SPF record for that name, and
  AfterShip's `email-verifier` (Go, MIT, the option `PROVIDER_PIPELINE.md` already
  recommends) behind an internal HTTP endpoint the worker calls. Cost is under $10 a month;
  warm it for two weeks at low volume before trusting its answers.
- **A cheap exact-string search** for the `"@domain"` sweep. Tavily works today; Serper
  ($1 per 1,000) or Brave ($5 per 1,000) are cheaper for exact-match queries and worth a
  `search` provider entry when volume justifies it.
- **JavaScript rendering** for team pages only. The fetcher is plain httpx; a headless
  fetch for one page per domain is the smallest possible addition.
- **No new finder vendor.** Tomba and Apollo stay as optional BYO cascade members and take
  the same tiered verification as anything else.

## 6. What it costs and what to expect

Per organisation, before the LLM calls the researcher already makes: two searches for the
pattern (cached per domain), four to eight page fetches, one random probe and one `RCPT
TO` per candidate on a negative-capable domain. Under 500 credits of vendor cost against a
2,000 credit result price on the current Tavily rates, and zero vendor cost on a domain the
profile already knows.

The research gives the ceiling, not a promise: the best commercial waterfall left 13% of
senior people at established companies without an address, and roughly half of people at
companies under 50 staff leave no public trail. The correct output there is "not found" at
no charge. The number to watch is not find rate but hard bounces on the valid lane, which
must stay under 2%, and the probe lane's conversion from `probable` to `delivered`, which
is the measure of whether the pattern learning is working. Both belong on `/admin/usage`
beside cost per result.

## 7. Decisions that are the operator's

1. **Cross-workspace address outcomes.** Sharing hashed bounce and delivery outcomes
   across tenants is the single most valuable piece of memory in the design and the one
   with a privacy footprint. Keeping it needs a line in the legitimate-interest assessment
   and the privacy policy. The alternative is workspace-scoped outcomes, which lose the
   compounding.
2. **Where the verification host lives**, and whether to run it at all before the probe
   lane exists. Without it, Tier B is a BYO Reoon key and everything else is Tier C.
3. **The probe lane's default share** (10% of a mailbox's daily cap) and the pause
   thresholds (3% on the lane, 2% on the campaign).
4. **Jurisdiction gating**: whether a workspace can opt Canada and UK sole traders out of
   the probe lane, or out of cold outreach entirely.

## 8. Build order

1. **Stop the bleeding.** Recipient refusal marks the lead, not the mailbox; parse the
   bounce DSN and write `address_outcomes`; `probable` as its own state with reasons.
   No new vendor, no new host. **Done, section 9.**
2. **Domain profile.** MX fingerprint, one random probe per domain, `domain_profiles`, the
   72 hour delivered sweep. **Done, section 9.** Still to do: show the profile on the
   organisation lead, and let a stale profile refresh without losing the accept-all verdict
   for the first run after expiry.
3. **People and patterns.** `find_people` from the company's own pages and documents,
   `learn_pattern` from observed name-and-address pairs (today only deliveries teach a
   pattern), `infer_address` as registry entries with `config_schema`, so `NodeConfigForm`
   renders them and the architect can propose them. `role_inbox` as its own result kind.
4. **Verification host and Tier B.** The Go verifier on a clean IP, greylist retries on
   `run_at`, Reoon as the BYO fallback.
5. **The probe lane and charge-at-proof.** The scheduler change, the pause guards, the
   billing moves (on the result-billing branch, which is not on `main` yet), and the two
   new numbers on `/admin/usage`.

Each step is useful on its own and none of them invents an address.

## 9. What landed on 9 September 2026 (branch `claude/email-finding`)

- `Verification.status` gained `probable`. An accept-all domain answers `probable` with
  reason `accept_all_domain`; a mailbox the server accepted when the random probe would
  not answer is `probable` with reason `mailbox_accepted_accept_all_unknown`. The
  sequence gate holds `probable` under the same `allow_unverified` toggle as `unverified`,
  and writes `probable_email` as the held reason.
- `find_pattern` on an accept-all domain returns nothing unless the domain has two or more
  delivered addresses on one pattern, in which case it returns that pattern's candidate
  as `probable` with reason `learned_pattern`. On a strict domain the learned patterns
  are tried before the prior. `find_contact` writes `pattern_probable` for the former.
- `core/mail/patterns.py`: the pattern table in Sendburg's prior order, `pattern_of` to
  read an address back to its pattern, accent folding and apostrophe removal in `slug`.
- `core/repositories/domains.py` and migration `20260909000300_domain_profiles.sql`:
  `domain_profiles` (provider, MX, accept-all verdict and the code that decided it,
  patterns with distinct-address counts, 30 day TTL on the network facts, none on the
  patterns) and `address_outcomes` (HMAC of the address, delivered / bounced / replied,
  the pattern it matched). `record_outcome` never lets a sweep's `delivered` overwrite a
  `bounced` or `replied`, counts a pattern once per address, and decrements it when a
  delivered address later bounces. `NodeContext.verifier()` wires both into the verifier.
- `core/mail/dsn.py` reads a bounce notice: recipient, enhanced status, code, and whether
  the mailbox is gone. `worker/handlers/replies.py` records hard bounces as outcomes and
  marks the lead `invalid`; soft ones mark it `risky`. A human reply records `replied`.
- `RecipientRefused` (`core/errors.py`) is what `smtp.send` raises for a refused
  `RCPT TO`. Both send paths in `worker/handlers/sending.py` handle it: message
  `bounced`, enrolment `bounced`, lead marked, address suppressed and recorded when the
  refusal was about the mailbox, and the mailbox left alone.
- `worker/handlers/deliveries.py`: the hourly tick that confirms deliveries after 72
  hours (`messages.delivery_confirmed_at`).
- Tests: `tests/test_email_verifier.py` (memory, store, learned patterns, provider
  fingerprint, no network), `tests/test_dsn.py`, `tests/test_domains.py` (the two tables
  in Postgres), and new cases in `test_execution.py`, `test_sending.py` and
  `test_negotiator.py`.

Not in this change: the verification host, the probe lane in the scheduler, charge at
proof (the result-billing work is on a separate branch), and finding people from the
company's own pages. Section 8 has the order.

## Sources

Pattern statistics: [Sendburg, 336,782 profiles](https://send-burg.com/research/b2b-email-formats);
[Interseller by company size](https://www.interseller.io/blog/2019/02/04/top-email-address-patterns-by-company-size/).
Catch-all prevalence: [OrbiSearch, 1.6M domains](https://orbisearch.com/research/catch-all-domains);
[Hunter accept-all guide](https://hunter.io/blog/ultimate-guide-accept-all-catch-all/);
[LeadMagic](https://leadmagic.io/blog/catch-all-domains-guide).
Benchmarks: [Dropcontact real-send, 20,000 contacts](https://www.dropcontact.com/email-finder-benchmark);
[Anymail Finder verifier panel, 5,000](https://anymailfinder.com/email-finder-benchmark);
[lobstr.io](https://www.lobstr.io/blog/email-finder-api); [Kitt](https://trykitt.ai/blog/post/174/email-finder-benchmark-test-september-2024);
[coldoutreachstack waterfall](https://coldoutreachstack.com/blog/email-waterfall-enrichment-guide/).
Catch-all techniques: [Prospeo on catch-all](https://prospeo.io/s/catch-all-email-verification);
[Kitt on catch-all verification](https://trykitt.ai/blog/post/36/how-does-catchall-verification-work);
[Scrubby vs People Chips](https://scrubby.io/blog/scrubby-io-vs-google-people-chips-catch-all-email-validation-comparison/);
[o365enum](https://github.com/gremwell/o365enum).
SMTP mechanics: [RFC 5321](https://datatracker.ietf.org/doc/html/rfc5321); [RFC 6647 greylisting](https://www.rfc-editor.org/rfc/rfc6647);
[Microsoft DBEB](https://learn.microsoft.com/en-us/exchange/mail-flow-best-practices/use-directory-based-edge-blocking);
[Exchange recipient filtering and tarpit](https://learn.microsoft.com/en-us/exchange/antispam-and-antimalware/antispam-protection/recipient-filtering);
[Proofpoint SMTP discovery](https://help.proofpoint.com/Proofpoint_Essentials/Email_Security/Administrator_Topics/040_usersandgroups/04_importing_users_with_discovery_discovery);
[Mimecast unknown users](https://mimecastsupport.zendesk.com/hc/en-us/articles/34000823077139-);
[Postfix address verification](https://www.postfix.org/ADDRESS_VERIFICATION_README.html);
[Gmail sender requirements](https://support.google.com/mail/answer/81126).
Egress: [Hostinger port 25](https://www.hostinger.com/support/7854530-is-smtp-port-25-blocked-on-hostinger-vps/);
[DigitalOcean](https://docs.digitalocean.com/support/why-is-smtp-blocked/); [Hetzner](https://docs.hetzner.com/cloud/servers/faq/);
[OVH](https://support.us.ovhcloud.com/hc/en-us/articles/16100926574995).
Open source: [AfterShip/email-verifier](https://github.com/AfterShip/email-verifier);
[reacherhq/check-if-email-exists](https://github.com/reacherhq/check-if-email-exists).
Sending platforms: [Smartlead on verification at scale](https://www.smartlead.ai/blog/email-verification-at-scale);
[Instantly BounceShield](https://help.instantly.ai/en/articles/8486604-bounceshield-skipped-leads).
Sources for people: [Hunter on its crawler](https://help.hunter.io/en/articles/2452480-why-doesn-t-the-domain-search-return-any-results);
[hiQ v. LinkedIn outcome](https://www.morganlewis.com/blogs/sourcingatmorganlewis/2022/12/linkedin-v-hiq-landmark-data-scraping-suit-provides-guidance-to-data-scrapers-and-web-operators);
[Proxycurl shutdown](https://www.socialmediatoday.com/news/linkedin-wins-legal-case-data-scrapers-proxycurl/756101/);
[SEC EDGAR access](https://www.sec.gov/search-filings/edgar-search-assistance/accessing-edgar-data);
[Companies House API](https://developer-specs.company-information.service.gov.uk/companies-house-public-data-api/reference/officers/list).
Legal: [ICO business-to-business marketing](https://ico.org.uk/for-organisations/direct-marketing-and-privacy-and-electronic-communications/business-to-business-marketing/);
[EDPB legitimate interest guidelines 1/2024](https://www.edpb.europa.eu/system/files/2024-10/edpb_guidelines_202401_legitimateinterest_en.pdf);
[CRTC implied consent](https://crtc.gc.ca/eng/com500/guide.htm);
[Dropcontact GDPR posture](https://www.dropcontact.com/help/gdpr-compliance);
[Hunter GDPR posture](https://help.hunter.io/en/articles/1890029-gdpr-compliance).
