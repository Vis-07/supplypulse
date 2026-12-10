# SupplyPulse jury presentation and operator script

Open the [editable deck](jury/SupplyPulse_Jury.pptx) in Presenter View. Keep the [PDF copy](jury/SupplyPulse_Jury.pdf) open beside the local dashboard. One teammate presents and one operates the prepared browser, or one person can do both. Credit the team on slide 1. Vishal Amrutkar led backend and integration, Pradyumna Adhari handled data and ingestion, Omkar Akhade handled machine learning and validation, and Pravin Bolshette handled the dashboard, inventory risk and documentation. Prof. Vanita Babane guided the project. The time allocations below assume questions count toward the slot.

## Opening demonstration

Use the alert URL printed by `python scripts/restore_industry_case.py` after the [jury startup](jury/START.md). The planner follows component **C-VALVE**, supplier **S-VALVE**, warehouse **W-CASE** and **PO-VALVE-100** throughout the demonstration. The team generated the operational records and sourced the maritime observation independently. [Case inputs and verified outputs](INDUSTRY_CASE.md)

1. In Inventory & Demand, open **Daily warehouse risk scores**. On 24 October the score was 32.67 (Medium), with 54 valves on hand against 65 safety stock. On 27 October it first reached High. A receipt brought the score back to Medium the following day. On 30 and 31 October it reached 70.02 and 74.84, above the 65-point alert threshold on consecutive days.
2. Open the resulting warehouse alert. Show the dates that qualified under the alert policy, the overdue PO and the remaining days of stock. Follow the Suez observation in the timeline. Identify its date, its availability to this replay and the assumed route.
3. Open Scenario Lab for the same component and warehouse. Enter a 14-day delay and a backup of 10 days of demand arriving on day two. Expected shortages are 56.3 units at baseline, 190.7 after the delay and 90.7 with backup. The backup covers 100 units. Some shortage still occurs in every simulated disruption and mitigation run. [Case record](INDUSTRY_CASE.md)
4. On Model Validation, show the independent Olist seller comparison. Each watchlist contained 117 sellers. The simpler historical late-rate baseline caught 45 of 647 later late deliveries, compared with 29 for the seller rule. The forecast ensemble's 17.8% weighted error and seasonal baseline's 18.2% refer to a separate demand forecast test. [Public seller evidence](PUBLIC_SELLER_VALIDATION.md)

## Speaking schedule

| Slides | What to say or show | 18-minute session | 15-minute session |
| --- | --- | --- | --- |
| 1–2 | Introduce the single-source valve order. Ask when its warehouse will run short and which receipt the buyer should investigate. | 0:00–1:00 | 0:00–1:00 |
| 3–4 | Show which inputs the brief requires and where a planner sees the result. Explain the team's contribution through the link between dated evidence, alert episodes and recorded decisions. | 1:00–3:00 | 1:00–2:00 |
| 5 | Follow one inventory record through ingestion, checks, the warehouse, features, scoring and the dashboard. Identify the data mode and latest recorded run. | 3:00–4:30 | 2:00–3:00 |
| 6–7 | Distinguish index points, 14-day probability and rupees. Compare pre-buffer stockout precision–recall performance against the statistical baseline and logistic regression. | 4:30–6:00 | 3:00–4:00 |
| 8 | Switch to the six-minute walkthrough below. For the shorter slot, omit the forecast tab, narrate one evidence item and compare the three scenario columns from one completed run. | 6:00–12:00 | 4:00–9:00 |
| 9 | Compare the three valve scenarios. Explain why 100 extra units reduce expected shortage while the probability of some stockout stays at 100% in the stressed runs. | 12:00–13:30 | 9:00–10:00 |
| 10 | Show the public seller comparison at equal review workload. Explain what the team can conclude about customer delivery and what the synthetic warehouse case measures. | 13:30–15:00 | 10:00–12:00 |
| Appendix | Open the relevant backup slide or supporting record when a juror asks. | 15:00–18:00 | 12:00–15:00 |

For a 20-minute slot, follow the 18-minute sequence and reserve 18:00–20:00 for questions or a projector delay. When questions are scheduled separately, use the reserve to show how a bridge that arrives after the scenario horizon changes the result.

## Before the room opens

1. Start the prepared local database and dashboard. The standard Compose dashboard uses port 8050. The local verification instance uses port 8051. Use the origin configured for whichever instance you open. Service startup alone leaves a fresh database empty. For a new machine, provision an empty migrated local database using the repository's demo instructions. Follow the two restore commands in the [jury guide](jury/START.md) and save the valve alert URL.
2. Sign in on the demonstration deployment with its seeded demo planner. In a second browser profile, open a manager session only if approval is part of the rehearsal. A viewer can inspect permitted pages. Keep passwords and session tokens out of slides and recordings.
3. Open Overview, Data Health and the bookmarks below. Check the operating date, quality checks and the source observation and availability dates. The compact demo combines the five-component historical snapshot with the valve case. The [archived pipeline receipt](jury/pipeline_receipt.json) records the separate 10 November full synthetic run.
4. At projector resolution, open the alert, inspect the action table and run the scenario before presenting. A historical record can already be acknowledged. Open its existing decision history in that case. A fresh decision demo belongs in a disposable rehearsal database. Keep the PDF, this case card and captured local evidence accessible even if the dashboard stops responding.

| Bookmark on the configured dashboard origin | Path |
| --- | --- |
| Valve alert | Use the `alert_url` printed by the valve restore command. |
| Valve inventory and daily risk scores | `/app/inventory?component_id=C-VALVE&warehouse_id=W-CASE` |
| Valve Scenario Lab | `/app/scenarios?component_id=C-VALVE&warehouse_id=W-CASE&supplier_id=S-VALVE` |
| Public seller comparison | `/app/monitoring` |

## Six-minute walkthrough

| Time | Planner workflow |
| --- | --- |
| 0:00–1:15 | Open the valve case score history. Find the Medium observation, the first High observation and the subsequent alert date. Read how many valves remained against the safety buffer. |
| 1:15–2:30 | Open the alert at W-CASE. Identify the supplier, overdue PO, lead-time trend and dated inventory evidence. Use the same IDs when opening Orders and Shipments. |
| 2:30–3:15 | Show the IMF PortWatch timeline entry. Suez recorded 46 vessel transits on 25 October. The replay first uses the retained export at the close of 31 October UTC. The Shanghai–Rotterdam route is a scenario assumption. The public count provides investigation context. |
| 3:15–4:45 | Open Scenario Lab from this case. Enter the reproduced delay, backup quantity in days of demand and backup lead time from the case guide. Confirm only one stockpoint was simulated. Compare the resulting units short across all three scenarios. Move the backup beyond the horizon to show why its date matters. |
| 4:45–5:30 | Return to the valve alert, record a planner review with a note and reload. Show the decision under the same case ID. |
| 5:30–6:00 | Open Model Validation. Compare the two seller watchlists on the same future purchases. Cite the actual counts and the workload each buyer would have faced. |

**Offline fallback.** Play the [56-second valve walkthrough](jury/Valve_Walkthrough.mp4) for the same risk history, alert, public observation, backup comparison, planner review and Olist results. The historical [C246 video](jury/SupplyPulse_Walkthrough.mp4) and [decision-history screenshot](jury/screens/09-decision.png) show the separate case on slide 14.

**Optional quoted example for questions.** In a separate synthetic example starting 31 October, assume the 90-unit lot has a confirmed 9 November ETA and the carrier offers 2 November at ₹5 per unit. Ten units on hand at 4.57 units/day leave 26.56 units of demand uncovered before 9 November. Moving 27 units costs ₹135 and closes that gap while the served probability stays at 57.4%. The ₹5 price and both ETAs belong to this example. Alert 1355 carries its original historical assumptions.

## Evidence for the sponsor's scoring categories

| Category | Weight | Evidence to have open |
| --- | ---: | --- |
| Data integration | 20% | Data Health source, batch, time, quality and run status. Pair a stock row with its supplier/order context. The [public input manifest](public_input_manifest.json) and [verification record](IMPLEMENTATION_VERIFICATION.md) support the repeat-import discussion. |
| Analytics and AI | 20% | Slide 7. Name the prediction horizon, cohort, prevalence, metric and simpler baseline. Open the [validation report](VALIDATION_REPORT.md) for model comparisons. |
| Business logic | 15% | Stock cover calculation, early-warning trigger, ranking against no action, timely versus late bridge and human feasibility checks. |
| Architecture | 10% | Slide 5 and the [archived pipeline receipt](jury/pipeline_receipt.json) with its scope and timestamps. Trace the actual data flow in the [architecture guide](ARCHITECTURE.md). |
| Dashboard | 10% | Navigate directly from the alert to inventory and the scenario. Use Shipments or Orders if asked how to trace an inbound delivery. |
| Validation | 10% | Slide 10 and the dataset appendix. Compare the seller watchlists on subsequent orders. Slide 17 points to the warehouse warning evaluation and software checks. |
| Innovation | 5% | Follow one warning through evidence, a conditional scenario and a human decision. Explain the contribution in workflow terms. |
| Testing | 5% | Show the newest [software verification record](software_verification.json) for the delivered build, including run date, environment, skips and failures. Historical tests apply to the dated build that ran them. |
| Presentation | 5% | One operator, one case, one decision. Rehearse both versions on the actual projector and use the appendix for follow-ups. |

## Jury questions

| Question | Answer and evidence |
| --- | --- |
| What does 0.943 mean? | ROC-AUC measures how well the model ranks positive and negative examples. On 34,113 synthetic pre-buffer observations with about 4% positives, calibrated XGBoost had 0.943 ROC-AUC and 0.352 PR-AUC. Statistical probability reached 0.182 PR-AUC, while logistic regression reached 0.380 on the same subset. |
| How many warnings would a planner investigate? | On the historical synthetic cohort, 202 of 299 component alerts preceded a stockout within 21 days. There were 7.79 false component alerts per week. Alerts covered 192 of 227 stockout episodes with a median four days' advance warning. Supplier steady-state episode precision was 10/69, with 6/11 disruptions detected over the full horizon. On a fresh synthetic replay the serving supplier policy gave one of 11 disruptions advance warning. The warning arrived 13 days early. See the [supplier warning evaluation](SUPPLIER_WARNINGS.md). |
| Why forecast with several methods? | Some components have intermittent demand. On 267 held-out component series the serving ensemble had 17.8% WAPE, seasonal naive 18.2% and standalone Prophet 18.7%. The nominal 80% interval covered 79.0% historically. |
| Where does the data come from? | The operating case uses synthetic ERP. Olist and DataCo provide public benchmarks. PortWatch, weather and indicators supply separate context. Read the source mode and freshness on this deployment. Olist placement XGBoost had 0.612 ROC-AUC versus 0.617 for distance alone. |
| Did public signals improve the model? | Adding the external features produced a paired all-cohort ROC-AUC difference of about −0.0002 in the recorded ablation. The replay measures maritime activity and retrospective threshold crossings. Factory arrival dates and intervention value require private ground truth. |
| How do you address time leakage? | Rebuild features with observations available on each scoring date. Future outcomes supply labels. Evaluate using chronological holdouts, time gaps and clustered uncertainty estimates. A sponsor pilot must additionally reconcile revised source records and master-data history. |
| Is the INR estimate money saved? | It is modeled exposure. Incremental net benefit subtracts residual expected loss and intervention cost from baseline expected loss. The archived case includes a freight premium in estimated exposure. New component estimates charge air freight only on the expedite option. Confirm that the configured line-stop cost excludes lost margin. A manager's approval records intent. Verification needs evidence of execution, an observed result and agreed financial attribution. |
| Can we act automatically? | The team tracks decisions, owners and execution references. Procurement must confirm availability, supplier qualification, minimum order size, route cutoffs and actual arrival. ERP execution requires the organization's separate purchasing workflow. |
| How can another planner reconstruct the decision? | Open the valve alert to see its dated evidence, trace the receipt to PO-VALVE-100, reproduce the shortage comparison and reload the buyer's recorded review on the same case. |
| What is protected in the audit history? | The audit table is append-only for the provisioned runtime role. The default local demo connects as the database owner. A viewer cannot change alerts. A planner acknowledges; a manager can approve. Administrator access, backups and retention remain deployment responsibilities. |
| Can the sponsor deploy now? | Start with a shadow pilot in a single product family and site, reconcile source records, agree on useful-warning labels, time-to-act and weekly investigation capacity, and compare actual outcomes. Deployment acceptance and provider delivery require direct checks in that environment. |

## Rehearsal record

Run one 15-minute pass and one 18-minute pass with the team on the presentation laptop. At the intended browser zoom, have someone in the back row read the evidence and action table. Switch to the offline history screenshot during one pass. Record the actual operator, elapsed time, projector zoom and any issues in the table after each run.

| Planned slot | Date and operator | Actual time | Zoom and back-row result | Offline handoff |
| --- | --- | --- | --- | --- |
| 15 minutes | Pending | — | — | — |
| 18 minutes | Pending | — | — | — |

A planned duration becomes a timed rehearsal only when someone runs it. Confirm that demo acknowledgement and approval states are suitable for the next session.

## Historical benchmark details

The following figures refresh from the dated validation summary when documentation is synchronized.

<!-- BEGIN AUTO_METRICS:DEMO_HEADER -->
- Historical stockpoint and shipment cohorts recorded **0.943 Early-Warning ROC-AUC** (`0.953` calibrated holdout ROC-AUC across 39,609 stockpoint test rows) and **0.712 Pre-Due In-Transit ROC-AUC** (`0.789` full snapshot ROC-AUC, `logistic_regression` champion).
<!-- END AUTO_METRICS:DEMO_HEADER -->

<!-- BEGIN AUTO_METRICS:DEMO_BENCHMARKS -->
Historical public benchmarks and synthetic shipment evaluation

   - **Olist Order-Placement Benchmark (Weak Pre-Dispatch Signal)**: **0.584 ROC-AUC** (Logistic Regression, 4.3% prevalence on 14,471 test orders); post-handover reaches **0.763 ROC-AUC**; 1,742 active sellers show monotonic late-rate stratification (**5.5% to 48.0%**).
   - **DataCo Global Benchmark**: **0.762 ROC-AUC / 0.817 PR-AUC** on 27,078 test shipments.
   - **In-Transit Shipment Delay Champion (`logistic_regression`)**: **0.712 ROC-AUC / 0.753 PR-AUC** on 17,006 pre-due early-warning snapshots (**0.789 ROC-AUC / 0.880 PR-AUC** across all 20,751 snapshots).
<!-- END AUTO_METRICS:DEMO_BENCHMARKS -->
