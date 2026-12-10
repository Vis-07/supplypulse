# A single-source valve runs short in Rotterdam

On 31 October 2026, warehouse `W-CASE` had 16 pressure control valves left. It uses ten a day and holds a 65-unit safety buffer. Its only contracted supplier, `S-VALVE`, had yet to deliver 500 units promised on 26 October. The stockpoint reached **74.84/100 (High)** and the component alert opened that day.

The supplier, warehouse, purchase orders, receipts and demand are generated for this demonstration. The 20-day contract and daily demand are design assumptions. The Suez vessel count comes from a public archive. No company export is required.

## Reproduce the warning

Follow the [jury startup guide](jury/START.md) with the packaged models and default component alert settings. The restore runs the actual feature builders, scoring models, alert detector and evidence builder. From an initialized demo environment, run `python scripts/restore_industry_case.py` again to print the case link, daily scores, scenario inputs and comparison. The link uses the alert ID assigned by that database. Replaying the case preserves the existing alert and planner decisions.

Open the printed alert link. In **Inventory & demand**, select `C-VALVE` at `W-CASE`. Its daily history explains why a High reading briefly appeared before the alert was issued.

| October 2026 | On hand | Score | Level | What the planner knew |
| --- | ---: | ---: | --- | --- |
| 24 | 54 | 32.67 | Medium | Stock was already below the 65-unit buffer. |
| 25 | 44 | 38.80 | Medium | Ten more valves were used. The 500-unit order was due the following day. |
| 26 | 34 | 49.92 | Medium | PO-VALVE-100 was due that day. |
| 27 | 24 | 69.46 | High | The first reading above the alert threshold started a streak. |
| 28 | 44 | 49.97 | Medium | A separate 30-unit lot arrived after 28 days. Daily usage reduced the net gain to 20 units and the streak ended. |
| 29 | 35 | 59.56 | High | A one-unit lot arrived after 34 days. |
| 30 | 26 | 70.02 | High | A one-unit lot arrived after 38 days. The qualifying streak restarted. |
| 31 | 16 | 74.84 | High | The score and corroborating signals met the alert rule for a second consecutive day. |

The default component policy requires a score of at least 65 and at least two signals on each of two consecutive observed days. Its seven-day comparison reaches back to the Medium reading on 24 October. The alert timeline shows the inventory shortfall, overdue receipt and supplier deterioration. The latest 30 days of arrivals averaged 28 days against a 20-day contract, compared with 20 days in the preceding 90 days. This raised the supplier lead-time ratio by 40%. Current stock covered 1.6 days of use. The 500 units on `SH-VALVE-100` were still outstanding.

## Compare the response

Open **Scenario Lab** from this alert. Keep component scope, `C-VALVE` and `W-CASE`. Enter a 14-day delay, a bridging order of ten days of demand and a bridge lead time of two days. Leave the other changes at zero and choose **Compare scenarios**. All three estimates use the 31 October stockpoint, the same 30-day measurement period, 800 simulated paths and seed 7. The case uses a weekday forecast fitted to its generated ten-unit daily demand history. The Demand forecast tab shows 30 days, and Shipment Monitor shows the scored SH-VALVE-100 lot.

| Scenario | Expected units short over 30 days | Chance of any stockout in 30 days |
| --- | ---: | ---: |
| Current inbound plan | 56.266 | 85.8% |
| Additional 14-day delay | 190.664 | 100% |
| Delay with a 100-unit bridge on day two | 90.664 | 100% |

The bridge reduces expected unfilled demand by 100 units. Move the same bridge to day 35 and expected shortage returns to 190.664 units inside the 30-day window. Every simulated disruption path still has a stockout within 30 days. A planner would need to confirm bridge availability, arrival time and cost before committing to the order. These estimates describe this generated case. [Offline dashboard walkthrough](jury/Valve_Walkthrough.mp4)

## Read the public observation

The simulated sea shipment runs from Shanghai to Rotterdam via Suez. The archived IMF PortWatch export records 46 vessel transits at the Suez Canal on 25 October. The replay admits that observation at the close of 31 October UTC based on the archived file's modification time. The original publication time is unknown. The alert lists the record as route context with zero score contribution. A chokepoint count describes traffic across that route and cannot identify the cause of this shipment's delay. [Archived row and source metadata](../data/sample/industry_case_portwatch.json)

The compact snapshot also contains the earlier `C246` at `W01` alert 1355. Its supplier's recent average delay had improved. Its inventory and overdue-order evidence describe a separate case.
