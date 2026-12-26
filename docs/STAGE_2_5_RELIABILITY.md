# Stage 2.5 · Real-time reliability

## What is active

Airflow runs factory_quality at minute 10 of each hour, Asia/Kolkata. It checks the current posted day and the previous day when a previous factory posting exists. The monthly review performs the same check. Both use a consistent PostgreSQL snapshot.

The checker reconstructs opening stock, transfers, demand, consumption and shortages from the factory ledger. It applies later events in processing order and checks the before and after stock snapshots, sales import counts, shipment quantities and reorder quantities. It compares on-hand and on-order balances and demand with the warehouse. A shortage before a receipt is lost demand. A receipt later in the day cannot fill it retroactively.

A discrepancy fails the job and leaves inventory unchanged. Review the failed task, the matching factory.day ledger and serving.business_events before correcting any data. The checker is for the Real-time synthetic factory. Manual adjustments outside the event trail and legacy days without event snapshots require investigation.

Airflow runs factory_recovery every five minutes starting at minute 02. It rechecks a job's status before retrying it. Interrupted or unfinished calendar, quality and feed tasks become eligible after 25 minutes. Failed feeds with recorded connection errors, timeouts or HTTP 5xx responses become eligible after five minutes for News and Weather and 30 minutes for other feeds. Normal feed attempts have an eight-minute execution timeout. Recovery excludes training, backups, failed inventory checks and explicit authorization or quota failures. The original Airflow failures remain in history. A stopped scheduler cannot recover itself with a DAG.

## Verification on 25–26 December 2026

- The prior failure logs showed connection errors for Weather and News. Worker timeouts were also present around long gaps. The underlying cause of the gaps is unconfirmed.
- A disposable restore of the Real-time database reconciled 633 stockpoint-days over 17–25 December. A simulated interrupted quality job recovered. A deliberate one-unit discrepancy at CX051/W05 failed the quality task. Restoring the correct value cleared the failure. The original warehouse was never modified by these fault tests.
- The live calendar advanced once to 26 December. A live quality execution reconciled 148 balances over 25–26 December with 74 current points, zero invalid rows and 1,770 forecasts. Airflow registered factory_recovery and completed its first scheduled run successfully. The installed DAG registry showed zero import errors.
- The targeted suite passed 91 tests on an isolated database with required database checks enabled. It emitted 55 warnings. Ruff passed on the changed Python files.

## Observation window

The 24-hour local sampler started at 00:02 IST on 26 December. It targets 1,441 samples including both endpoints. It records the API health response, dashboard login response, worker age, calendar freshness, failed or overdue events, failed jobs, feed errors and latest quality status. A successful HTTP response alone does not verify signed-in dashboard interactions.

The original log and summary are in `scratch/stage25-20261225/uptime-20261226.jsonl` and `uptime-20261226.summary.json`. The run ended on 27 December at 00:02 IST. Of 1,441 expected samples, 1,028 were healthy, 369 unhealthy and 44 missing. All recorded HTTP probes returned 200. No recorded probe reported a failed or overdue business event.

### Findings and retest on 27 December

Windows Kernel-Power recorded idle standby at 06:04:55 and wake at 06:50:16 IST on 26 December. Minutes 364–407 (06:06–06:49) were absent. NetworkProfile recorded disconnect/reconnect pairs at 06:05–10:16 and 17:01–20:09. Airflow reported News and Weather connection errors. All 369 unhealthy samples occurred during 06:51–10:37 and 18:16–20:37, including recovery lag after reconnection. These are affected samples, not 369 separate outages.

The new schedule shortens recovery after a connection returns. An isolated test forced both feeds offline, confirmed the previous observations remained stored and both errors were visible, then advanced their retry ages to six minutes. Real requests recovered 12 headlines and 70 weather records. A repeated recovery found nothing due. The targeted suite passed 94 tests with 55 warnings.

A separate 24-hour run started at 00:07:19 IST on 27 December in `scratch/stage25-20261225/recheck-20261227.jsonl`. Its companion summary is written only on completion. The Windows option `--keep-awake-on-ac` requests idle sleep prevention while plugged in. Power state is checked once per sample. It leaves display sleep and saved power settings alone. Manual sleep, shutdown or a disconnected network can still interrupt validation.

The new log records individual feed errors, affected jobs and core service health. Overall health still fails on feed or job errors. The summary lists missing minute ranges, without filling gaps. To repeat on Windows, use `python scripts/watch_realtime.py scratch/another-run.jsonl --keep-awake-on-ac` with a new filename.

The current model still needs mature predictions for performance review. The 25 December audit flagged four input shifts and the 26 December review flagged three. This check made no model or threshold changes.
