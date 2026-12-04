# Workspace providers and organisation discovery

## Implemented

- Settings → Providers accepts workspace-owner/admin credentials. Members see status only.
  GET `/workspaces/{id}/provider-keys` never returns keys, ciphertext or key fragments.
  PUT `/workspaces/{id}/provider-keys/{provider}` accepts `api_key` and, for Tomba, `secret`.
- Keys are Fernet-encrypted with the existing deployment encryption key. The additive
  migration creates an RLS-protected, append-only credential-version table. Rotation retains
  prior ciphertext; it does not delete credentials or mutate deployment configuration.
- Resolution is workspace-first, then deployment fallback. A complete Tomba pair is required;
  workspace and deployment halves are never mixed. The provider/model selection for LLMs
  remains deployment-controlled. Keys cannot change endpoints or billing identities.
- Exa is offered only with a resolved key. Search needs Tavily; LLM-only nodes need the
  selected LLM credential. Scraping, contact-finding and verification remain offered because
  they have no-vendor paths. No Reoon key means `unverified`, never a false `valid`.
- Contact-finding scrapes first, then tries configured vendors (workspace-owned before
  deployment-owned, Tomba before Apollo within each group). Apollo searches person IDs then
  enriches them, never mistaking its email-free search response for contact data. Invalid
  subscriptions can fail independently; the next configured vendor is tried.
- Platform credit metering is unchanged for BYOK. Apollo search is zero credits; enrichment
  uses the existing contact-lookup scale (2 platform credits per requested person), not a
  claim about Apollo's vendor price. No new vendor accounts or subscriptions were purchased.
- `filter_rules` is unregistered from the offered catalog. Its definition, handler and saved
  graphs remain executable. The architect rejects unavailable kinds even if proposed without
  consulting its catalog. Existing campaigns are not rewritten.
- New LLM fallback contacts carry `contact_inferred=true` and
  `contact_provenance=llm_inferred`. `enroll_sequence` excludes them and records a reason,
  even if another node labels their email valid. Published/vendor evidence clears the flag
  when a subsequent contact lookup replaces the address. Prior unflagged rows are untouched.
- New architect proposals insert `extract_organisations` after page search. The node reads
  pages, requires a name-containing verbatim evidence quote and an explicitly present domain,
  emits separate organisation leads keyed by canonical domain, and preserves source page
  leads. Research targets organisation homepages/domains, not directory publisher domains.
  Failed or ungrounded extraction emits no organisation instead of guessing.

## Evaluation only: email patterns and SMTP (5 September 2026)

Recommendation (INFERRED): do not adopt a general email-permutation package as a matcher.
[`email_permutations`](https://github.com/pratik-dani/email_permutations) generates name/domain
combinations; it does not establish which pattern a company uses.
[`Email-Permutator`](https://github.com/emeth-/Email-Permutator) is a browser extension with
GPL-3.0 licensing and external account/breach lookups, not a suitable drop-in backend.
For a later implementation, prefer a small deterministic matcher learned from multiple
published name/address pairs on the same domain. Preserve each source and distinguish
`pattern_candidate` from verified addresses. Do not invent employee names or let guesses
enroll automatically. No pattern matcher is built in this PR.

Recommendation (INFERRED): adopt self-hosted
[`AfterShip/email-verifier`](https://github.com/AfterShip/email-verifier) for a future isolated
SMTP-verification worker. Its [MIT license](https://github.com/AfterShip/email-verifier/blob/main/LICENSE),
MX/syntax checks, optional SMTP checks, catch-all detection, timeout controls and explicit
unknown state fit this stack. It is Go, so isolate it behind a small internal interface.
This is a proposed adoption, not an installed dependency or deployed service.

[`Reacher/check-if-email-exists`](https://github.com/reacherhq/check-if-email-exists) offers a
Rust HTTP backend but documents an AGPL/commercial dual-license model. Do not select its
commercial offering under the no-new-paid-vendors constraint; license compatibility would
need review before embedding its open-source edition.

SMTP limitations (VERIFIED from the projects' documentation): outbound port 25 is required;
catch-all responses and blocked probes may be unknown, not proof that a mailbox exists.
AfterShip documents sender/HELO and PTR setup requirements. Our VPS's suitability is UNKNOWN:
no network, firewall, DNS or SMTP probe changes were made. A future worker must use bounded
concurrency, per-domain throttles, retries for transient failures, and never equate a timeout
or catch-all with a valid mailbox. Neither verifier should send message DATA during checking.

## Remaining unknowns and deliberate limits

- Vendor key presence is not entitlement, balance, scope or quota validation. Real Exa,
  Tomba and Apollo accounts were not called; provider request shapes are tested with mocks.
- Extraction grounding rejects invented strings but cannot prove the model mapped each
  organisation to the correct linked domain. Real-corpus precision/recall is not measured.
- Existing campaigns and historical inferred contacts are not backfilled; their original
  data is preserved. Organisation source provenance is accumulated per node execution;
  later executions can refresh that node's source list.
- A user needs no personal keys when deployment services are configured. If neither scope
  has a search/LLM key, those capabilities are not offered; this PR does not add a free
  search engine or self-host a model. CSV import remains the existing unimplemented node.
- API-key revocation/removal UI, email pattern matching and SMTP verification are not built.
  Credential rotation is supported without deleting prior versions.
- No production migration, deployment, CD change, admin bootstrap or tester deletion.
