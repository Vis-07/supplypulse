# Implementation verification

## Planner calculation corrections · 6 December 2026

- An expedite moves a dated receipt forward by up to five days. Its outstanding quantity enters the 14-day model window only if the revised arrival crosses the window boundary. The valve's 500 units are already inside that window.
- The jury restore publishes a shipment score for SH-VALVE-100 and a 30-day weekday forecast for C-VALVE. The forecast uses generated daily demand of ten valves. Rerunning the builder can fill missing outputs on an existing demo database.
- Order analytics counts distinct purchase orders in each reporting group and prices the quantities received in each month. The split-receipt regression checks that 40 and 60 units at ₹10 give one order and ₹1,000 in the same month. Warehouse forecast shares sum to one when usage supplies the fallback weights.
- The historical Olist calculation uses distinct single-seller orders and compares calendar dates. It retains 1,742 sellers with five or more eligible deliveries. The separate forward evaluation still compares two watchlists of 117 sellers. [Corrected scorecard](olist_seller_scorecard.json) · [Forward evaluation](PUBLIC_SELLER_VALIDATION.md)

## Industry case and public data · 5 December 2026

| Check | Observed result |
| --- | --- |
| Warehouse alert | On a freshly migrated demo database, the valve's score rose from 32.67 (Medium) on 24 October to 74.84 (High) on 31 October. The earlier High reading on 27 October broke on 28 October. Readings of 70.02 and 74.84 on consecutive days opened alert 1356 on the clean restore. Running the case builder twice returned the same case. [Case guide](INDUSTRY_CASE.md) |
| Planner workflow | In Chrome, a signed-in planner followed the alert to the warehouse's daily scores and Scenario Lab. The 30-day comparison showed 56.3, 190.7 and 90.7 expected units short. Moving the backup to day 35 returned the delayed-case shortage. A saved valve review survived a page reload. |
| Source files and public evidence | All 15 retained public files matched their recorded byte lengths and SHA-256 fingerprints. The registered PortWatch CSV reproduced the packaged Suez excerpt. Chrome showed 46 transits on 25 October, the 31 October replay cutoff and the link to the dataset. The observation added zero score points. [Source manifest](public_input_manifest.json) |
| Later public deliveries | Regenerating the seller study from the two Olist CSVs reproduced the packaged results. Chrome displayed both watchlists of 117 sellers and their 29 and 45 detected late deliveries. [Public evaluation](PUBLIC_SELLER_VALIDATION.md) |
| Linux startup | The Docker rehearsal used Python 3.11.18, pandas 3.1.1 and PostgreSQL 15.19. With warehouse weather absent, the model received a numeric zero for the severe-weather count. Two valve restores returned identical scores and scenario estimates. |

The machine-readable verification records the full test results, PostgreSQL version and tested source digest. The downloadable submission includes the model artifacts, demo data, public excerpt and archived study. [Software verification](software_verification.json) · [Individual test results](software_verification.junit.xml) · [Jury startup](jury/START.md)

## Receipts, warehouse alerts and the buyer inbox · 4 December 2026

The receipt resolver, risk features and Scenario Lab agreed on the 14-day inbound quantity at all 489 stockpoints checked on the final day of the full synthetic history. Rebuilding the feature tables and applying the shipped models produced 205,385 stockpoint scores, 41,160 supplier scores and 513 shipment scores. The warehouse alert test period included 364 warnings and 217 distinct stockout episodes. [Warehouse replay results](VALIDATION_REPORT.md#4-december-2026-warehouse-alert-replay)

| Check | Observed result |
| --- | --- |
| Receipt quantities | The 100-unit split order retained 100 open units before its first receipt and 60 after 40 arrived. The unshipped line appeared with 15 unscheduled units. A late-arriving older shipment update preserved the newer state. |
| Alert persistence | Three qualifying daily observations at one warehouse produced its own case. Alternating warehouses and missing days broke the pending streak. Replaying the two-warehouse fixture preserved both IDs, evidence and buyer decisions. |
| Buyer warnings | The later W01 rehearsal reconciled 67 synthetic receipts and issued 26 shadow cases. Seventeen cases gave advance notice of a missed quantity commitment. Three of the 20 orders with a shortfall were missed. The rehearsal recorded zero notifications. [Pilot results](order_warning_holdout.json) |
| Planner inbox | Earlier action dates ranked ahead of larger financial estimates. Loading 365 extra historical snapshots left the issue-day supplier exposure unchanged. A planner saved a structured review and note, and a viewer's write request was rejected. |
| Scheduled ERP import | Replaying an identical file preserved its batch and balances. Data Health exposed a rejected file and stale feed. Independent receipt and balance reports identified deliberately introduced discrepancies. [ERP pilot procedure](WAREHOUSE_ERP_PILOT.md) |
| Jury workflow | The October fixture produced a shadow case for PO009861 at W01. Four units were at risk by 3 November. The browser rehearsal exercised the planner review and verified the saved note after reload. [Demo instructions](jury/START.md#demonstrate-the-purchase-order-warning) |

The verification record contains the full test counts and source fingerprint. The order-warning study used generated data. No sponsor export was available. [Software verification](software_verification.json) · [JUnit cases](software_verification.junit.xml)

## Supplier warning and jury update · 3 December 2026

The full Windows regression passed **293 tests** with PostgreSQL required, zero failures, zero errors and zero skips. Pytest reported 851 warnings. The test database was a separately restored synthetic backup migrated through revision 014 on PostgreSQL 18.6. [Machine-readable run and source digest](software_verification.json)

- The 42-setting supplier sweep and the independent seed-731 replay both ran against scored synthetic databases. The candidate missed all 11 starts in the new history. [Counts, notice and deployment decision](SUPPLIER_WARNINGS.md)
- The executable jury opening reproduced 29.25 Medium and 57.89 High, read alert 1355 from the snapshot, and calculated deterministic shortages of 0, 130, 30 and 130 units for the baseline, delayed receipt, timely bridge and out-of-horizon bridge.
- The AUDIT_W1 import rehearsal reconciled all five input types on repeat load. The stored order matched 100 units at INR 125, due 10 November. The shipment was in transit, inventory matched 20 units on hand and 50 safety stock, and daily demand matched 10 units. These measurements used the authored synthetic fixture. [Pilot procedure](INDUSTRY_REQUIREMENTS.md#one-warehouse-sponsor-pilot)

## Application connections · 3 December 2026

All 292 automated tests passed with PostgreSQL required. There were zero failures, errors or skips. Pytest reported 847 warnings. Browser checks exercised the running Dash frontend and FastAPI using the packaged synthetic records. The test database, account checks and workflow rehearsals used separate databases so the sample case stayed available in the preview.

| Area | Verified behavior |
| --- | --- |
| Navigation and permissions | Chrome opened all visible pages for each employee role. Admin had 12 destinations, manager 11, planner 10 and viewer 9. All 12 admin pages fit a 390-pixel-wide viewport without horizontal page scrolling. All 56 documented GET operations returned the expected status for each role, including restricted operations and a missing model provenance record. |
| Accounts | A request with a plus-address email survived approval and activation. Signing in returned the user to their original alert. Resetting a password, changing a role and disabling an account revoked the old session. A rejected application created no employee account. |
| Notifications | Account mail negotiated STARTTLS, verified the local relay's certificate, authenticated and delivered to a plus-address. The local SMTP relay and Slack-style receiver rejected the first alert attempts. Each accepted one delivery on retry with the correct alert link. Repeating the event caused no extra delivery. |
| Supply-chain records | Selecting an unscored supplier preserved its directory record and linked orders. An unscored warehouse showed the missing component–warehouse pair. All five scenario presets loaded their API assumptions, and component and warehouse filters selected the intended stockpoints. |
| Alerts and decisions | The planner inspected, acknowledged, snoozed and resolved alerts. Bulk acknowledgment accepted duplicate IDs once. The manager approved an action, and saved ownership, execution details and verified outcomes survived reload. |
| Exports and jobs | Each authorized role downloaded the three Power BI tables. A viewer saw no export control. An admin queued a briefing refresh, the worker completed it, and the page showed the resulting run after reload. |
| ERP imports | Supplier, order, shipment, inventory and demand records each persisted once. Repeating an upload returned its original batch. Invalid inputs were rejected. The minimal inventory case used the declared default for quantity on order. |
| Data feeds | Local outage tests preserved a newer weather observation and existing macroeconomic observations. Empty World Bank responses recorded degraded health while preserving the last successful observation date. |
| Archived benchmarks | Without the raw public datasets, Model Validation loads six Red Sea observations and four Los Angeles–Long Beach observations from the 10 November PortWatch evaluation. The Olist panel shows aggregate results for 1,864 sellers from the 11 November scorecard, identifies the source and date, and explains why individual seller scores are unavailable. |
| Deployment wiring | All three Compose configurations validated. The locally built Linux image connected to PostgreSQL, served both archived benchmarks and visual assets, and signed a planner into alert 1355 through a two-worker Gunicorn dashboard and the running API. |

External provider responses and email delivery were isolated for these checks. Live company ERP credentials, mail and Slack delivery, and the production HTTPS gateway require verification in their target environment. The timed projector rehearsals also remain open. [Presenter rehearsal record](DEMO_SCRIPT.md#rehearsal-record) · [Software verification and source fingerprint](software_verification.json) · [JUnit cases](software_verification.junit.xml)

## Final presentation recheck · 1 December 2026

The Windows regression passed **263 tests** with PostgreSQL 15.19 required, Python 3.14.6, zero failures, zero errors and zero skips. Pytest took 127.99 seconds and reported 845 warnings. The repository passed Ruff and Python compilation. The source fingerprint matched before and after testing. [Verification JSON](software_verification.json) · [JUnit cases](software_verification.junit.xml)

Regression cases distinguish an unpriced intervention from an economically preferred monitoring decision. They also cover receipt omissions in scoped scenarios, the planned and overdue inventory receipts, and the fields shown together on a reloaded decision entry. The synthetic C246/W01 financial and approval regressions from the earlier build remain covered.

A fresh Chrome rehearsal at 1366 × 768 covered nine screens. The planner logged in, ran the 30-day scenario and acknowledged alert 1355. After reload, the screenshot and the decoded ending of the offline video show the same persisted action, actor, case, note and local timestamp. The human 15- and 18-minute projector rehearsals have a separate record. [Browser evidence](jury/browser_check.json) · [Decision entry](jury/screens/09-decision.png) · [Presenter script](DEMO_SCRIPT.md#rehearsal-record)

The 29 November build passed 259 tests on Windows/Python 3.14.6 with PostgreSQL 15.19. The independent 30 November Python 3.12 recheck of that build reported 211 passes and 48 skips due to unavailable or unpopulated PostgreSQL. An earlier 29 November build passed 241 tests. Each result applies to its own code and environment.

The software record includes the source digest, operating system, Python version, test counts and scoring-run provenance for the synthetic test database. The model evaluation dated 11 November 2026 covers synthetic operational holdouts and public logistics benchmarks. Its historical summary has no recorded input fingerprint, exact bundle identifier or commit. Its legacy count of 166 counted test functions in source. The synthetic bundle sealed on 14 November has its own recorded training ID and version. [Historical evaluation](VALIDATION_REPORT.md) · [Historical metrics](validation_summary.json)

To repeat the verification in a populated local test environment, set the environment variables in the Windows example below and run the following commands.

```powershell
python -m pytest -q --tb=short --junitxml=scratch/recheck-final.xml *> scratch/recheck-final.log
python scripts/record_software_verification.py --junit scratch/recheck-final.xml --log scratch/recheck-final.log
```

## Previous audit · 15 November 2026

The results below apply to the 15 November build. [Second audit remediation](SECOND_AUDIT_REMEDIATION.md)

| Check | Observed result |
| --- | --- |
| Complete Windows regression, Python 3.14.6 | **214 passed, zero failed, zero skipped**, 130.83 seconds; 871 warnings |
| Complete Linux image regression, Python 3.11 | **214 passed, zero failed, zero skipped**, 119.16 seconds; 39 warnings |
| Focused critical-workflow suite | **41 passed**, 93.01% combined coverage: mitigation actions 100%, notification outbox 88%; 85% CI gate passed |
| Ruff over application and tests | Passed |
| Python compilation over source/tests/scripts/migrations/DAGs | Passed |
| Production Compose configuration | Passed syntax validation with placeholder configuration; production services were not launched |
| Linux application image | Built successfully with pinned Python base and CPU-only XGBoost; exact dependency versions recorded in `requirements-linux-py311.lock` |
| Linux dependency vulnerability audit | No known vulnerabilities found in the pinned release dependency set at scan time; JSON report included |
| Secret-pattern scan | Offline scan passed against reviewed hashed baseline; 15 findings are explicit CI/test fixtures, not production credentials |
| Clean schema migration | New audit database upgraded from empty through 010, then through 011; no duplicate alert keys in preflight |
| ERP acceptance fixture | All five synthetic entity types ingested twice with reconciliation and no duplicate natural keys |
| Model bundle | Fresh synthetic candidate trained, sealed, verified, imported and loaded in an isolated registry on Windows and in the Linux CPU image; matching baseline included; live champion unchanged |
| Model promotion control | Missing/tampered baseline/artifacts and failing candidate metric rejected; atomic pointer promotion and rollback tested |
| Database secrets/timezone | Actual temporary PostgreSQL login with reserved password characters passed; aware timestamp tests and UTC/Asia-Kolkata database checks passed |
| Database restore drill | Dump restored into a new audit database; counts matched for seven checked tables, including 264,065 inventory and demand rows each |
| Restricted runtime role | Schema DDL denied; 32,400 supplier feature rows published; scoring completed for 205,380 stockpoints, 25,200 suppliers, 105,000 component rows and 513 shipments on the restored synthetic database |
| Prospective monitoring honesty | Matching-baseline drift measured; calibration explicitly reported insufficient matured outcomes |

The full suites used the populated local PostgreSQL container. Windows connected through `127.0.0.1:55432`; Linux connected on the private Docker network. Linux tests ran against the built image's source, with repository tests, documentation and data mounted read-only. Test-generated records were isolated/cleaned where supported by fixtures. The restore and restricted-role drill used a separately named audit database; no production database was overwritten.

Warnings are predominantly dependency and date/timedelta deprecations and are not claimed resolved. The initial Linux attempt found the test database stopped/unreachable and a missing schema addition during development; the database was restarted, the migration applied, and the final complete run passed. An intermediate Windows promotion test found a file-lock portability defect, which was fixed and retested.

## Reproduction

For the Windows regression, install project/test dependencies, start the local test database, then use:

```powershell
$env:POSTGRES_HOST = '127.0.0.1'
$env:POSTGRES_PORT = '55432'
$env:SUPPLYPULSE_REQUIRE_DB_TESTS = 'true'
$env:OMP_NUM_THREADS = '2'
python -m pytest -q --tb=short -o faulthandler_timeout=90
```

The image is built with `docker build -f docker/Dockerfile.app -t supplypulse:audit2 .`. Its application dependencies are pinned for Linux/Python 3.11; do not use that platform-specific lock as a Windows lock. Tests require the approved fixture/data directories and a populated database. CI enforces DB checks and the separate notification/action coverage gate.

`python scripts/verify_backup_restore.py --target supplypulse_audit_NEW_NAME` provides the local Docker restore drill and refuses an existing target or production source. It demonstrates database restoration and row counts, not a complete infrastructure disaster recovery exercise. `scripts/check_secrets.py` requires detect-secrets 1.5.0 and performs no network verification of findings.

## Validation boundary recorded on 15 November

No claim is made of a fully deployed production profile, a successful complete daily run on sponsor feeds, real SMTP/Slack delivery, a private-company shadow pilot, automated browser/accessibility/load acceptance, or OS-image vulnerability clearance. The new dashboard critical-DQ banner has an automated rendering regression; prior manual local login/alert-panel verification is recorded in the first-audit report. Full browser E2E remains open.

The synthetic candidate's fresh evaluation is separate from the historical validation report. It does not establish company alert precision, false-alert budget, mitigation feasibility or realized business savings. Approved source retention and runtime/configuration records are still required for exact historical replay.
