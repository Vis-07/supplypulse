# Stage 4.2 · Supplier network impact

Open Scenario Lab and choose a starting supplier under **Supplier network impact**. Enter a whole delay of 0 to 90 days and select **Trace impact**. This panel uses its own controls. Planners can also send `{"supplier_id":"S044","delay_days":14}` to `POST /v1/scenarios/network-delay`.

## Reading the result

The table compares expected shortage in units over 30 days for each affected component and warehouse. Baseline uses the current supply plan. Direct delay moves the starting supplier's modeled receipts. Network delay also shifts the exposed share of downstream receipts. All three plans use 800 simulations per stockpoint with seed 7 and the same demand, supplier delay and fill draws. A single read-only database snapshot provides the inventory, open receipts and supplier links.

Direct increase is the difference between direct delay and baseline valued at component unit cost. Downstream increase is the additional difference between the network and direct scenarios. Each stockpoint contributes once even when several suppliers deliver to it. The risk column compares the probability of a stockout under baseline and network delay.

## Assumptions and limits

- The starting supplier is fully exposed. Along a chain the model multiplies dependency shares. For example, shares of 60% and 50% expose 30% of a downstream delivery. The unexposed portion keeps its original arrival date. The model applies the delay once, regardless of path length.
- For multiple paths to the same supplier the largest product wins. Ties favor fewer links and then supplier ID order. This avoids treating overlapping paths as independent disruptions. It can understate exposure when separate paths supply different inputs.
- Shares describe a modeled fraction of supply, not failure probabilities. The model does not infer a manufacturing shutdown or lost revenue. Existing warehouse transfers keep their schedule.
- The calculation reports missing inventory, invalid links and incomplete receipt records. A supplier without direct orders may still expose downstream stockpoints. No matched deliveries means the model lacks an affected schedule to simulate.
- The panel does not place orders, move stock or issue alerts.

## Synthetic snapshot check

On 30 December 2026, the demo had 64 supplier links and 14 upstream suppliers. A separate 14-day delay for each upstream supplier produced 92 supplier-scenario and stockpoint combinations. For each scenario, locations were unique and downstream delays did not reduce expected shortages. The same location can occur under different starting suppliers. Do not sum these separate scenarios.

For S044 the model evaluated 14 stockpoints. It estimated ₹105,897.92 of additional direct shortage value and ₹346,469.46 downstream. These are conditional estimates for that snapshot. Repeating the check after new events can change the outcome.
