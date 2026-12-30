# Stage 3 · Comparing response costs

In Scenario Lab, choose the affected stockpoints and enter a disruption and a proposed mitigation. Enter the total additional cost in INR for the entire response, including any incremental freight, purchasing and handling costs. Select **Compare scenarios**. Loading a new preset clears the cost.

The 30-day comparison uses the same stockpoints, disruption, simulation count and random seed for both response alternatives. The engine values expected units short at each component's unit cost and sums those amounts across stockpoints. It subtracts the mitigated shortage value from the disrupted shortage value. Subtracting the entered spending from that difference gives the modeled margin.

Leaving the cost blank returns the estimated change in shortage value and an unknown margin. Entering zero explicitly represents a free response. A negative margin means extra spending exceeds the modeled reduction, or the response increases shortages. Actual profit, downtime, lost sales, capacity and supplier availability require separate evidence. No order is placed and no stock is reserved by the comparison.

## API

`POST /v1/simulate` accepts an optional `response_cost_inr`. Providing it requests the comparison automatically. A nonempty comparison includes `response_economics` with the horizon, valuation basis, expected units avoided, avoided shortage value, response cost and modeled margin. If cost is absent, both cost and margin are null. The response also reports omitted receipt records under `receipt_coverage`.

## Comparing quotes and setting a budget

Select one component and warehouse in Scenario Lab. The **Quote budget (INR)** field applies to each alternative separately. Leave it blank for no spending limit or enter zero to allow only free responses. For the API, pass `compare_offers: true` or supply `budget_inr` with component scope and both IDs. The `offer_comparison` result is separate from manual response economics.

The model compares doing nothing, air freight, a backup supplier and donor stock using the same 30 days of simulated demand and disrupted deliveries. It counts transfers already in transit at their scheduled arrival. Each new offer must have available capacity, a price and a valid date at the inventory snapshot. An air quote must identify one open lot. It moves the simulated filled quantity forward only on paths where the original delivery would arrive later. A transfer or backup offer assumes the quoted quantity arrives on time. Extra buffer stays a manual scenario because the catalog has no independent price for it.

For each quote, the model chooses a whole quantity within capacity and budget. It maximizes the mean shortage reduction valued at component unit cost, less fixed and per-unit charges. Each additional unit can prevent at most as much shortage as the preceding unit, so the search stops where marginal value falls to the premium. Equal net value favors lower spend and then no action. Missing receipt details or an invalid component cost block ranking. Check the reasons for unavailable quotes before interpreting a no-action result.

The quote comparison covers one action for one component at one warehouse. Quotes beginning with `SIMQ-` use simulated prices and capacity. Confirm current terms with the source before acting.

## Sharing a budget across warehouses

In **Scenario Lab**, open **Shared budget across warehouses**, enter a total INR budget and a delay of 0–90 whole days, then choose **Allocate budget**. This panel uses all inventory locations and its own delay. The single-scenario controls above it have no effect here. Planners can also send `{"budget_inr":50000,"delay_days":14}` to `POST /v1/scenarios/portfolio`.

Each quote contributes one quantity chosen by the single-location model with the full budget as its upper limit. The optimizer chooses a subset of those fixed packages to maximize total modeled net value over 30 days. It can leave money unspent. A smaller quantity on one quote might improve the overall outcome, so the result is optimal only among the evaluated packages.

- One component at a warehouse can be a recipient or donor at most once. Transfers assume immediate release and deduct the donor's additional expected shortage value.
- Backup quotes for the same component and supplier share the smallest available capacity among the profitable packages in that group. This is a conservative limit. Air capacity is specific to each quoted lot.
- The model uses 800 simulations per stockpoint with seed 7. It checks the spending limit in paise. It makes no reservations. Recheck inventory, capacity and current prices before acting.
- Missing receipt details or invalid component costs stop the calculation. Zero eligible quotes indicates a coverage gap. It does not establish that no intervention is needed.

To run the same read-only calculation on the provisioned local synthetic factory, use

```powershell
docker exec -e OPERATING_MODE=real -e POSTGRES_DB=supplypulse_demo_streamlive supplypulse-api python -B -m supplypulse.risk.portfolio --budget-inr 50000 --delay-days 14
```

## Snapshot check

Three separate component scenarios used an isolated copy of the synthetic 25 December 2026 warehouse, a 14-day delay, three days of extra buffer, 800 iterations and seed 7. No receipt records were omitted. The scenarios used no supplied cost, so every margin was unknown.

| Stockpoint | Expected units of shortage avoided | Modeled reduction in shortage value |
| --- | ---: | ---: |
| CX055 at W08 | 46.38 | ₹38,912.82 |
| CX041 at W05 | 6.63 | ₹1,120.47 |
| CX042 at W06 | 63.12 | ₹62,299.44 |

These figures describe the snapshot. They are estimates and do not represent realized savings. The checks left the number of saved scenario runs unchanged.

### Quote selection across the same synthetic snapshot

Each of 74 component and warehouse pairs was evaluated independently with a 14-day delay, 800 iterations, seed 7 and no manual mitigation. Each row counts the top option per pair. The spending cap resets for every pair.

| Budget per pair | Backup supplier | Air freight | Donor transfer | No action |
|---|---:|---:|---:|---:|
| ₹0 | 0 | 0 | 0 | 74 |
| ₹5,000 | 37 | 25 | 9 | 3 |
| Unrestricted | 39 | 26 | 6 | 3 |

All 222 runs checked the disruption shortage against the scenario calculation, the selected quantities against quoted capacity, and the costs against each spending cap. For each pair the best modeled net value stayed the same or improved as the spending limit increased.

## Repeat the factory checks

With the provisioned local three-workspace demo running, use the following command from the repository root. It checks the real-time synthetic factory even if the dashboard is showing another workspace.

```powershell
docker exec -e OPERATING_MODE=real -e POSTGRES_DB=supplypulse_demo_streamlive supplypulse-api python -B scripts/check_scenario_quotes.py
```

The check uses a single read-only PostgreSQL transaction. It reconciles three consecutive inventory snapshots against receipts, sales, transfers and event records, then runs the three budget levels for every current stockpoint. It requires three posted factory days and eligible quotes. The exact recommendations change with the inventory date and the current event history.
