# Industry readiness remediation — 14 November 2026

Historical first-audit record. For current implementation and verification see [the second-audit report](SECOND_AUDIT_REMEDIATION.md).

This is a hardened single-company project, not a certified production service. The supplied review is treated as acceptance guidance. Implementation and local verification do not substitute for sponsor approval, private ERP validation, deployment testing or independent security review.

## Implemented safeguards

| Review concern | Change and evidence | Remaining acceptance |
| --- | --- | --- |
| P0 fail-open authentication and split identity | Session-store failure rejects requests; production uses database employees, not JSON fixtures. Login creates revocable 24-hour sessions. Logout, role/status changes and password reset revoke sessions. Database integration tests exercise onboarding and revocation. | Organizational identity/SSO policy and penetration testing. |
| P0 alert delivery before transaction commit | Alert, evidence and outbox enqueue share a transaction; natural-key uniqueness prevents duplicate alert records. Separate worker retries and records receipts. Rollback, concurrency, retry and duplicate tests pass. | Provider acceptance is at-least-once: a crash after sending but before recording receipt can resend. Validate actual SMTP/Slack configuration before enabling delivery. |
| P0 production infrastructure | Separate Compose deployment excludes demo admin tools and accounts, keeps database private and application ports on loopback, runs application as non-root, and executes migrations separately. | HTTPS gateway, secret manager, least-privilege database roles, restore drill, load testing and actual deployment remain required. |
| P1 misleading counterfactual claims | Missing model features no longer become zeros. Evidence labels heuristic versus calibrated-model estimates, model version/data date and unverified feasibility. | Supplier qualification, capacity, transit, MOQ and donor-stock constraints require company data; confidence intervals and approved execution policies remain open. |
| P1 DQ and freshness | DQ execution exceptions become explicit critical failures; unknown freshness is neutral, not green. Production readiness checks run age/status, feed ages, DQ, score coverage and artifacts. Historical demo mode is explicitly separate. | Feed-specific service levels and model-promotion/version gates need sponsor-defined policy. |
| P1 calibration claims | Immutable contemporaneous prediction history supports matured outcome Brier/ECE/reliability; training-baseline PSI is version-linked. Insufficient history is reported unavailable, not replaced by proxy calibration. | Collect prospective outcomes and approve thresholds/false-alarm budget with the sponsor. Historical synthetic scores do not establish company performance. |
| P1 action lifecycle | Persisted approval, assignment, execution reference, manager verification, observed result and realized savings; audit history and delivery receipts are exposed. Approval does not place an order. | Connect an approved ERP/workflow adapter and verify actual outcomes. |
| P1 error/link/cookie handling | Generic public ingestion failures, configurable external alert links, HTML escaping, opaque database-backed UI cookies, shared sessions and browser-origin checks. | Independent adversarial testing and full automated browser coverage. |
| P2 migration and durability | Alembic is the production schema path; clean database upgraded through revision 008. Durable PostgreSQL pipeline queue and shared production login throttle replace process-local behavior. Production API cache bypass avoids stale per-replica decisions. | Worker interruption requires inspection before retry; complete multi-replica/load/failure testing remains open. |
| P2 provenance and reproducibility | Small synthetic ERP fixture, repeat-ingestion reconciliation script, local source checksum/permission manifest tool, and truthful file-snapshot labels. | Approved company extract, reconciliation sign-off and licensed external-feed manifests; automated live connectors are not claimed. |
| P2 maintainability and supply chain | Session, readiness, action, provenance, outbox, throttle and job modules extracted. PostgreSQL deployment image pinned by digest; local Ruff passes. | Full API/dashboard decomposition, platform dependency locks, application-image pinning, SBOM and vulnerability scan evidence remain open. |

## Verification evidence

- Full regression: **192 passed, zero failed, zero skipped** in 107.88 seconds against populated local PostgreSQL; 871 dependency/date warnings remain.
- Production Compose configuration syntax validation passed; no services were started by that check.
- Ruff: `python -m ruff check src/ tests/` passes after import and test-closure cleanup.
- Clean scratch database: Alembic upgrade through 008 succeeded. The five-entity synthetic ERP fixture was ingested twice; reconciliation succeeded with no duplicate natural keys.
- Browser: authorized local planner sign-in, protected overview, alert detail, heuristic disclosure and expanded implementation/delivery panel observed. No operational approval or purchase was submitted. This is a manual smoke check, not a full browser regression or accessibility certification.
- Notification provider delivery was mocked; no real external alert delivery is claimed. The whole production Compose stack, disaster restoration and full new training run were not executed.

## Go-live gate

The industry sponsor must approve representative ERP data, freshness targets, false-alarm budget and mitigation constraints. Operations must demonstrate HTTPS, managed secrets, restricted database roles, backup restoration, monitored workers and provider delivery in staging. Security and browser/load testing must pass on the actual Linux deployment. Keep external alert delivery disabled until these checks are complete.
