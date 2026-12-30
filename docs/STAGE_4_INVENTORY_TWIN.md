# Stage 4.1 · Daily inventory twin

In Scenario Lab, choose component scope, select one component and one warehouse, and choose **Compare scenarios**. Move the day slider to inspect each plan. Run the comparison again to pick up changed inventory and receipts. The chart is a forecast from a dated snapshot. Moving the slider reads that result without changing the factory or rerunning the simulation.

## Reading the forecast

The baseline uses current supply and demand. Disruption applies the selected stresses. Mitigation adds the manual response. The separately ranked quotes and portfolio selections are not automatically applied.

Each daily row shows means over the same simulation paths used in the 30-day summary. Receipts include scheduled transfers. A buffer adds assumed stock at the start, and a bridging order arrives on its configured day. Closing stock equals opening stock plus receipts less filled demand. Unfilled demand is lost each day. Display rounding can affect the last decimal place.

The shaded band spans the mitigation plan's 10th and 90th percentiles of closing stock on each day. Stockout risk to date counts paths with more than half a unit of unfilled demand on any day so far. A late receipt can restore inventory without erasing earlier shortages. Incomplete receipts are flagged and excluded.

## API example

Send this body to `POST /v1/simulate` as a planner with scenario permission.

```json
{
  "scope": "component",
  "component_id": "CX055",
  "warehouse_id": "W08",
  "delay_days": 14,
  "buffer_days": 3,
  "n_sims": 800,
  "include_comparison": true
}
```

For a matching single location, `inventory_twin.states` contains 30 dated rows for each of `baseline`, `disruption` and `mitigation`. Day 1 is the day after the inventory snapshot. Multi-location comparisons keep their existing aggregate results.

## Verification on 30 December 2026

The synthetic factory snapshot produced the following results for the example above.

| Plan | Expected shortage over 30 days | Stockout risk by day 30 |
|---|---:|---:|
| Baseline | 17.564 units | 70.9% |
| Disruption | 218.607 units | 100% |
| Mitigation | 172.227 units | 100% |

The buffer reduced mean shortage by 46.38 units. Every disrupted and mitigated path still encountered a shortage. These estimates depend on the snapshot and are not observed losses.

A read-only check across 74 component and warehouse pairs verified stock and demand conservation for 6,660 daily rows and matched cumulative shortages and stockout risk to the summary. The restored-factory suite passed 141 tests. A Chrome planner session loaded all 11 pages, rendered the chart and navigated between days 1 and 30.
