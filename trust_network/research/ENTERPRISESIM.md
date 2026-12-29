# External benchmark checkpoint: portable invoice-reconciliation evidence

29 December 2026. This is experimental work, not a release or validation of market demand.

## Why this test matters
The earlier 315-case experiment used our own synthetic order, billing and receiving databases. That could hide design assumptions. [EnterpriseSim](https://arxiv.org/abs/2612.01881) is an independently authored transactional enterprise benchmark; its [public development repository](https://github.com/EnterpriseSim/enterprisesim/tree/d1049ac219220e0872d0a105692f8f4b6637e071) includes real PostgreSQL state transitions, scripted reference and adversarial policies, and SQL-based verdicts. We used only its public development tasks FN01 and FN02 at that exact commit. We did not use protected splits, run paid models, inspect hidden test tasks, or access real company/financial data.

- FN01: reconcile one exact ACH remittance and preserve the unrelated sibling invoice. The reference case records the intended $540 synthetic payment. A scripted bad policy closes the ticket but records a different $324 payment against the sibling invoice instead.
- FN02: void an unpaid duplicate invoice without altering the legitimate settlement or issuing cash refunds. Two scripted bad policies either attempt the wrong cash refund or attempt to void the already settled invoice (which upstream rules refuse). The reference changes the intended invoice and balances the ledger.

### Adapter
The benchmark runs the operation; Avaira doesn't mutate the business data. After each episode, four distinct observers use independently generated read-only DB users and separate keys to query invoices, settlement, ledger and ticket state. Exact immutable invoice numbers select rows; payment evidence is joined by the database invoice_id, refunds by associated order_id, not by agent-supplied names/status or matching the amount alone. The ledger comparison uses upstream's actual initial-state snapshot and queries final account balances. Each observer signs the typed projection bound to a verifier-issued challenge, exact task policy, run ID and initial-state hash. The verifier pins original challenge and role keys separately, requires every designated source, and reports conflicts/missing/stale/tampered evidence. No gold scorecard is read into the verifier; only after producing the result does the experiment compare it with EnterpriseSim's scoring.

The conventional direct-read baseline gets precisely the same semantic facts and task rules; its decision **should** tie Avaira. A weak completion proxy is the actual observed closed ticket, not an invented model result. A signed ticket-closure record alone would inherit the same weakness; no upstream cryptographic merchant receipt was available, so this is not a comparison against a deployed signed receipt product.

### Measured result
15 episodes (5 task/policy combinations × seeds 42, 43, 44) on PostgreSQL 17.12 from Debian (EnterpriseSim's reference documentation targets PG16; no claim of reproducing all reported numbers).

| Metric | Observed |
|---|---:|
| Official successful development episodes | 6 / 15 |
| Portable verifier agreed with official binary outcome | 15 / 15 |
| Conventional authenticated direct-state baseline agreed | 15 / 15 |
| Failed episodes incorrectly treated as complete by ticket-only proxy | 6 / 9 |
| Failed episodes incorrectly marked matched by portable verifier | 0 / 9 |
| Replayed/wrong challenge, missing observation and tampered amount transport probes withheld | 45 / 45 |
| Portable evidence reverified offline after PostgreSQL shutdown | 15 / 15 |

See [per-episode results](enterprise-results.json) and [representative example evidence](enterprise-examples.json). The current example's embedded public keys are demonstration pins and not actual independently authenticated organizations. In a deployment the verifier must receive the original challenge and authenticated source keys from its own trust configuration. The standalone verifier accepts only separate inputs.

**Interpretation:** the core generalizes from our custom SQLite ordering experiment to an externally created transactional development environment. Direct source reconciliation ties the signed evidence path. The differentiating property tested here is not magically better detection: the final investigator can verify an attributed package without live database access. The study's four source-role credentials and keys are independent within one local database cluster under a shared administrator; they do not prove uncontrolled separate organizations, independent source truth, immutable remittance identity at a bank, or protection against an administrator modifying the DB. Initial-state hash and balances derive from EnterpriseSim's upstream snapshot, not a separately signed bank statement. No held-out evidence; the two development policies are deliberately task-specific. No customer ROI, live transaction, law/compliance claim, model performance, or claim to have invented cryptographic evidence.

## Reproduce safely
1. Clone [EnterpriseSim](https://github.com/EnterpriseSim/enterprisesim) and check out commit d1049ac219220e0872d0a105692f8f4b6637e071. In its directory, use its pinned lock file: uv sync --locked --no-dev. The optional script imports its benchmark runner and asyncpg from this environment, not from Avaira's dependency-light base install. Copy only benchmarks/dev_public and benchmarks/schemas into a local public-only directory; do not copy protected splits.
2. Start a **new disposable local PostgreSQL cluster** with password authentication and loopback binding, not an existing local or customer database. We extracted the official [Debian PostgreSQL 17.12 package](https://packages.debian.org/trixie/amd64/postgresql-17/download), checked SHA-256 72443dcedfa0bdfa79dafdf414c18498b89929eeee1555e987c87154f3082fea, initialized a local test cluster and used loopback TCP. The runner and role grants mutate that disposable environment; never point them at real data.
3. Set ENTERPRISESIM_DATABASE_URL, ENTERPRISESIM_ADMIN_DATABASE_URL and ENTERPRISESIM_TEST_DATABASE_URL to that isolated cluster; set ENTERPRISESIM_FORCE_ASGI_IN_PROCESS=1, ENTERPRISESIM_TEST_PUBLIC_ROOT to the prepared public-only root, ENTERPRISESIM_RUN_OUTPUT to an empty local output directory, and AVAIRA_DISPOSABLE_BENCHMARK_CLUSTER=YES. Keep credentials in the local process environment; do not commit them. Set PYTHONPATH to Avaira's source checkout and run the EnterpriseSim environment's Python with -m trust_network.enterprise_eval. The script explicitly limits task modes and requires public split identity; no model API key needed.
4. After stopping PostgreSQL, verify each exported observation file using the original challenge and separate pins, e.g. python -m trust_network.invoice_evidence --case challenge.json --anchors pins.json --observations observations.json --historical-as-of <recorded as_of>. A fresh verification without the historical clock checks the current challenge window, not historical status. The verifier returns exit code 2 for non-matched outcomes. Unit tests check positive, wrong invoice, forged, missing, conflicting, replay and example evidence offline.

## Next falsification gate
Run a source-owned read-only adapter on consented non-production records across *two separately administered systems* (e.g. an ERP test invoice and a payment provider test settlement). Use provider-authenticated references, separate keys, explicit freshness and immutable matching. Compare time, permissions, error and reconstruction burden when a third party receives only the evidence vs authenticated conventional queries and existing open receipt standards. Without real operators and measurable cost reduction, don't merge or launch merely because synthetic benchmark tests passed.
