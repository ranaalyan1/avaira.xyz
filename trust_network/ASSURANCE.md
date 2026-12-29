# Independent outcome reconciliation

## Why there is a second layer
A valid signed acceptance receipt binds an agent's requested action and the receiving organization's statement. It does not prove a different system settled funds or received items. See [Signed but Never Verified](https://arxiv.org/abs/2612.33442) (origin and authoritative context), [EnterpriseSim](https://arxiv.org/abs/2612.01881) (stateful evaluation and uncertain failure), [Auditable Agents](https://arxiv.org/abs/2604.05485) (lifecycle evidence), [AP2](https://github.com/google-agentic-commerce/AP2), [Trusteed](https://github.com/Trusteedxyz/Trust-Receipt-Verifier), and [SCITT RFC 9943](https://datatracker.ietf.org/doc/rfc9943/). Do not mistake standard cryptography, receipts, retry or three-way matching for original invention. The research question is whether portable evidence across distinct authorities is useful enough to justify adoption.

## Experiment / explicit trust model

One buyer issues signed authority for one exact supplier, SKU and quantity (scope syntax purchase:SKU:qty-N), total monetary cap and expiry. The agent's signed request refers to the mandate and exact price. The merchant produces a signed local order receipt. A verifier separately pins three source identities and three distinct public keys for order, billing and receiving; those keys cannot be reused from buyer, agent or merchant receipt signers. The verifier chooses a random challenge identifier scoped to the exact receipt digest and order ID and short validity window. Separate source processes read their own records and sign typed snapshot evidence.

- Order book records exact scope and committed price.
- Billing ledger records only payment amount, currency and state, NOT a requester-supplied product description.
- Buyer receiving database records SKU and quantity, NOT the invoice price. Exact signed scope is compared against that observation.
- Each observer reads from its configured database in read-only mode. The input cannot set observed amount, SKU, quantity, count or status. Source digests commit to selected local records; raw records remain local. In a real connector, transaction/reference mappings and actual source access/credentials need review. Local adapter DBs are synthetic, not Stripe/ERP.
- Evidence must be fresh relative to a verifier-supplied challenge, and scoped to a specific order and receipt. Distinct signed observations under one role within the same challenge are a conflict, not 'last writer wins'. Identical re-delivery is deduplicated. Unauthenticated or expired evidence cannot upgrade the result.
- An explicit successful observation in all three roles can be classified **MATCHED_AT_SOURCES**, never 'proof of real-world fulfillment'. Missing, mismatched, ambiguous, conflicting, or reversed status requires reconciliation. The policy does not automatically send a retry, refund or payment.

The observer keys are externally pinned, not trusted from case data. Challenge file and as-of time are selected independently by the verifier; source snapshots from untrusted clocks cannot themselves establish freshness. The challenge window is NOT a distributed atomic snapshot. This cannot exclude a malicious trusted source, colluding parties, events omitted before observation, changes after the window, or race conditions between observations. For an external provider, use reviewed read-only scopes and immutable reference joins, avoid accepting claims via agent-controlled metadata, and explicitly map provider states. No automatic compensation until an independent system confirms the affected operation.

This scope demonstrates verifiable evidence attribution with independent key ownership. It does not replace conventional DB locks, IAM, durable execution, 3-way matching, payments or source-system reconciliation. See [Temporal](https://docs.temporal.io/develop/python/best-practices/error-handling) and [transactional outbox](https://docs.aws.amazon.com/prescriptive-guidance/latest/cloud-design-patterns/transactional-outbox.html) for established recovery patterns. Commercial pilot readiness requires key lifecycle, revocation freshness, privacy, strong server authentication, real adapter conformance, lawful consent and operational security review.

## End-to-end CLI

- The receiver creates a challenge with the signed receipt and its local trust configuration:
  python -m trust_network.casefile challenge --receipt receipt.json --trust pinned-trust.json --out challenge.json
- Each independent source operator has its own config (role, source, db, private_key). Do not transmit private configs or DBs to inspectors. Run:
  python -m trust_network.casefile observe --config source-private.json --challenge challenge.json --out observation.json
- The investigator receives the three exported observations and accepted receipt. Verify with the originally pinned trust and its original challenge:
  python -m trust_network.casefile verify --receipt receipt.json --trust pinned-trust.json --challenge challenge.json --observation order.json --observation billing.json --observation receiving.json
  Optional --historical-as-of explicitly verifies a previous challenge window, not current source status.

Trust file defines issuers and merchants as in the first release plus anchors (order, billing, receiving), each containing source and public_key. No private keys belong in case files or trust files. Tests spawn four separate subprocesses (challenge, each source, final verifier) with separately generated key pairs and independent stores. Verifier is run after removing each source configuration and DB; this establishes portable historical proof for the challenge, not remote security or production access.

## Reproducible result

Command: python -m trust_network.assurance_lab --repetitions 15 --output results.json

315 synthetic episodes (21 distinct fault/clean cases × 15 seeded amounts and quantities). Ground truth comes from fixture interventions. New local signatures are generated each run. Results from the first full run:

| Test | Evidence |
|---|---:|
| Synthetic case expected verdicts matched | 315 / 315 |
| False matched-at-sources verdicts | 0 |
| Incorrect holds in clean/reordered/identical duplicate cases | 0 / 45 |
| Equal source facts baseline (direct authenticated read) | 225 / 225 |
| Avaira with equal source facts | 225 / 225 |
| Transport-specific faults requiring external verifier to withhold | 90 |

An always-complete agent report or merchant-acceptance-only shortcut would be inappropriate in 270 of these deliberately selected cases. This is a diagnostic weak baseline, NOT an observed LLM failure rate or a fair comparison to production systems. Conventional reconciliation and Avaira tied when supplied the same facts. The additional claimed capability is outside verification without access to all source databases; measurable integration or labor savings are unproven. No funded transactions, external delivery, or live customers.

The suite covers amount/currency, SKU/quantity, order disappearance, duplicate debit, reversal, pending/unpaid/unreceived, missing/invalid/stale/cross-challenge evidence, role substitution and conflicting authentic observations. Source DBs are local and the challenge window is synthetic. Do not extrapolate to real-world incident rates. Next work should add a reviewed real read-only adapter against a consented test account, a stronger independent benchmark, and test the time to give a counterparty defensible evidence relative to ordinary authenticated API reads.

## Independent research benchmark follow-up

See [EnterpriseSim public development checkpoint](research/ENTERPRISESIM.md). Fifteen externally generated synthetic PostgreSQL episodes were audited through separate read-only source roles, matching the upstream scorecard and conventional direct reads. No market validation or live financial action.
