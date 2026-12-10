# Second industry-readiness audit remediation

Updated 15 November 2026. This report responds to `SupplyPulse_Second_Industry_Readiness_Audit.md`. Changes were implemented in the existing project; the audit's acceptance criteria were not treated as proof that those criteria had already been met.

## Findings and disposition

| Finding | Implemented change | Acceptance still required |
| --- | --- | --- |
| P0-01 scheduled production work | Dedicated UTC daily scheduler in production Compose; named slot uniqueness, restart deduplication, latest-missed-slot recovery and monitored job state. Worker executes ingestion through alerts/monitoring. | Sponsor extractor must publish current data. A successful autonomous full daily run with company feeds is not claimed. |
| P0-02 artifact provisioning | Explicit bundle seal/verify/import/promote/rollback commands, immutable version directories, checksums, baseline matching and recorded approval/policy. A complete newly trained synthetic candidate is supplied and was imported/loaded in an isolated registry. | Import an approved company-trained bundle into actual deployment volumes and validate readiness. Synthetic staging must be explicitly enabled; it is not silently promoted. |
| P0-03 reserved database passwords | SQLAlchemy URL objects throughout engine/Alembic setup; no raw password interpolation or ConfigParser percent interpolation. | Automated tests include a real temporary PostgreSQL login containing `@ / : # %`; production secret-manager integration remains a deployment check. |
| P1-01 ingestion health | Per-feed success/attempt timestamps and batch counts, configurable mandatory/advisory SLAs, separate event coverage; confirmed empty orders can be healthy. Inventory needs recent snapshot coverage. Missing drops do not invent a heartbeat. | Sponsor approval of feed cadences, complete-extract coverage, late-arrival policy and real connector contracts. |
| P1-02 baseline | Newly trained candidate contains the exact matching baseline; import rejects missing/mismatched baselines. Monitoring has explicit drift availability. | Legacy artifacts are retained as historical demo files, not relabelled with a fabricated baseline. |
| P1-03 provenance | Actual selected model type and content/calibration/feature digests; training ID; supplier/component/shipment labels corrected. Scoring-run records link timestamp, model versions, code and dataframe fingerprints to all score tables. | Exact historical replay additionally needs retained source extracts, runtime environment and business configuration. Legacy records cannot be backfilled with invented provenance. |
| P1-04 expiry timezone | Convert aware timestamps with `astimezone(UTC)`; attach UTC only to legacy naive values. Tests exercise offsets and PostgreSQL UTC/Asia-Kolkata results. | Organizational identity-provider acceptance. |
| P1-05 escalation | Notification event key is severity within an alert lifetime. Repeated severity does not resend; high-to-critical creates one new event, including acknowledged alerts. Critical routing and deployment channel preferences are explicit. | Sponsor must define any new-evidence/SLA reminder and per-user preference policy; these reminders are disabled. |
| P1-06 outbox transaction | Short claim transaction, two-minute lease, network send outside the transaction, token-checked finalization and expiry recovery. Tests exercise stale worker behavior. | Delivery is at-least-once; real provider acceptance followed by a crash can duplicate. Actual provider interruption testing remains open. |
| P1-07 governed models | Production training writes isolated candidates; weekly DAG trains candidates only. Threshold policy and approval required for atomic promotion/rollback; bad-candidate and rollback tests pass. | Sponsor-selected holdouts, criticality segment thresholds and business approval cannot be invented. |
| P1-08 DQ dashboard | Separate critical-DQ banner; current event dates plus failed integrity checks show BLOCKED. Rendering test covers this combination. | Full browser/accessibility acceptance remains open. |
| P1-09 performance claims | Fresh synthetic candidate evaluation is retained separately from historical metrics; prospective monitoring remains outcome-based. | No real-company alert precision, planner workload or intervention-utility claim. Shadow pilot and false-alert budget require sponsor sign-off. |
| P1-10 provider/security gates | Delivery configuration and staging-reference validation precede attempts; failed notification/job counts exposed in protected operations endpoint. Separate migration owner and non-superuser data runtime role; migration-owned feature schema. | Connect external monitoring, test actual SMTP/Slack recipients, secret manager and HTTPS ingress. Role separation is single-company, not tenant isolation. |
| P2-01 conflicting runbook | Replaced outdated runbook with one guide clearly separating demo and production, cold setup, daily schedule, artifact lifecycle, recovery and external acceptance. | Follow through on the intended deployment host. |
| P2-02 code/test/supply chain | Additional operations/ingestion-health/scheduler/bundle/candidate modules; OpenAPI snapshot; pinned Linux dependencies and Python/Postgres image references; release dependency audit and SBOM; reviewed offline secret-scan baseline; dedicated critical-workflow CI coverage gate. | Full API/dashboard decomposition, automated browser/accessibility/load tests, OS-image vulnerability scanning remain open. Exact dependency versions are pinned; full distribution-hash locking is not claimed. |
| P2-03 migration preflight | Read-only duplicate alert key report; migration stops with an actionable message, preserving alert/evidence/audit history. Local dump/restore drill into a new database with seven table counts reconciled. | Any actual historical duplicate remediation needs reviewed business rules; the drill is not a complete disaster-recovery certification. |
| P2-04 connector provenance | Existing checksum/reconciliation tools retained; source heartbeat and event coverage separated; read-only ERP/context drop mounts explicitly configured. | Licensed live feeds and private company extractors were not supplied and are not claimed implemented. |

## Verification artifacts

The final platform results are recorded in `IMPLEMENTATION_VERIFICATION.md`. Additional evidence:

- `linux-dependency-audit.json`: no known vulnerabilities found in the pinned Linux release dependency set at audit time.
- `linux-sbom.json`: CycloneDX requirements-based SBOM of the release lock, not an OS image SBOM.
- `openapi.json`: generated API schema including protected operations/provenance endpoints.
- `staging-runtime-verification.json`: isolated restored-database role/scoring/monitoring check, completed successfully.
- `backup-restore-verification.json`: synthetic local database restore and reconciled counts.
- Synthetic candidate: `data/model_registry/candidates/dd4b24690fd94f4cb6cb2fb6b8fa20e0`, manifest version `cb76012b51fba4e23ad17de1ad13c3047232414cade73d31273bf30f17c1c2c7`. Contains models, matching baseline and temporal holdout reports. It is NOT sponsor-approved and was NOT promoted in the live registry.

The broad development-machine audit found 51 advisory entries across installed `dnspython 2.9.0`, `pillow 12.3.0`, `soupsieve 2.9.2` and `tornado 6.5.10`. This is distinct from the release dependency scan. Global packages were not modified. The release lock uses Pillow 13.0.0 and does not include the other three packages; the project now requires Pillow >=13.0.0. Update/recreate local development environments from reviewed dependencies before deployment.

## Handover boundary

This is a substantially hardened project with reproducible local checks, not a certified production service. The remaining external gates are representative ERP reconciliation, agreed freshness and false-alert budgets, licensed feed availability, actual notification delivery, approved mitigation constraints, HTTPS/secret-manager validation, full browser/load/security testing and a prospective sponsor pilot. The runbook explains the required operator inputs rather than hiding them behind a demo-ready badge.
