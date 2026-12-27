# Stage 3 · Comparing response costs

In Scenario Lab, choose the affected stockpoints and enter a disruption and a proposed mitigation. Enter the total additional cost in INR for the entire response, including any incremental freight, purchasing and handling costs. Select **Compare scenarios**. Loading a new preset clears the cost.

The 30-day comparison uses the same stockpoints, disruption, simulation count and random seed for both response alternatives. The engine values expected units short at each component's unit cost and sums those amounts across stockpoints. It subtracts the mitigated shortage value from the disrupted shortage value. Subtracting the entered spending from that difference gives the modeled margin.

Leaving the cost blank returns the estimated change in shortage value and an unknown margin. Entering zero explicitly represents a free response. A negative margin means extra spending exceeds the modeled reduction, or the response increases shortages. Actual profit, downtime, lost sales, capacity and supplier availability require separate evidence. No order is placed and no stock is reserved by the comparison.

## API

`POST /v1/simulate` accepts an optional `response_cost_inr`. Providing it requests the comparison automatically. A nonempty comparison includes `response_economics` with the horizon, valuation basis, expected units avoided, avoided shortage value, response cost and modeled margin. If cost is absent, both cost and margin are null. The response also reports omitted receipt records under `receipt_coverage`.

## Snapshot check

Three separate component scenarios used an isolated copy of the synthetic 25 December 2026 warehouse, a 14-day delay, three days of extra buffer, 800 iterations and seed 7. No receipt records were omitted. The scenarios used no supplied cost, so every margin was unknown.

| Stockpoint | Expected units of shortage avoided | Modeled reduction in shortage value |
| --- | ---: | ---: |
| CX055 at W08 | 46.38 | ₹38,912.82 |
| CX041 at W05 | 6.63 | ₹1,120.47 |
| CX042 at W06 | 63.12 | ₹62,299.44 |

These figures describe the snapshot. They are estimates and do not represent realized savings. The checks left the number of saved scenario runs unchanged.
