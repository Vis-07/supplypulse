# SupplyPulse Risk Methodology & Mathematical Foundations

## Supplier warning timing

The supplier tuner now evaluates episode precision and event recall for warnings issued 2–14 days before onset. A stricter candidate reduced workload and missed all 11 starts on an independent synthetic replay. The packaged serving thresholds remain 48/34. [Targets, matching rules and results](SUPPLIER_WARNINGS.md)

This document details the mathematical formulations, risk scoring algorithms, learned weight optimizations, financial expected loss metrics, and prescriptive action logic implemented across SupplyPulse.

---

## 1. Disruption Definitions & Label Engineering

### Receipt quantities and historical replay

The stockpoint features and Scenario Lab start from the same outstanding purchase-order lots. Each order contributes its remaining balance once. For a 100-unit order with 40- and 60-unit shipments, the open balance moves from 100 to 60 when the first 40 units are received. An undispatched order retains its PO promise. An outstanding balance with no usable arrival date stays in the open list as unscheduled. An arrived shipment with an unreported receipt quantity leaves the balance unknown until a dated cumulative balance or receipt resolves it.

For each operating day, the replay selects the last complete order and shipment revisions with a source update timestamp on or before the end of that UTC day. It applies cumulative received quantities and later individual receipts in date order. Source timestamps describe information available in the ERP. SupplyPulse separately records ingestion time, and issued alerts preserve their evidence and source batches. The archived single-shipment synthetic export stores received quantity on the PO. Its actual arrival day establishes the balance for that fixture.

The 14-day inbound feature and deterministic simulator use the same ETA estimate for dated lots. Both exclude undated supply from scheduled arrivals. The stock position uses known outstanding units. The original inventory snapshot retains its reported on-order quantity for reconciliation.

### Warehouse alert persistence

Each component and warehouse has its own alert state. A threshold streak requires qualifying observations on consecutive calendar days. A missing day resets pending raise and clear streaks. An open case remains visible across a gap. Data Health lists missing stockpoint dates. A portfolio view may select a component's highest-scoring warehouse for that day. A case, its evidence and any decision history stay attached to the warehouse where the streak occurred.

Labels are strictly forward-looking and **never exposed to models as inputs**. Temporal boundaries enforce a 14-day holdout buffer between training, tuning, and testing windows:

1. **Stockpoint Disruption (Component at Warehouse):**
   $$y_{\text{stockout}, i, w, t} = \mathbb{I}\left(\min_{\tau \in [t+1, t+14]} \text{on\_hand}_{i, w, \tau} = 0\right)$$
   A binary indicator of zero inventory occurring at any time over the next 14 calendar days.
2. **Supplier Performance Disruption:**
   $$y_{\text{supplier}, s, t} = \mathbb{I}\left(N_{\text{arrivals}, 14d} \ge 2 \;\;\wedge\;\; \frac{\sum \mathbb{I}(\text{delay} \ge 10)}{N_{\text{arrivals}, 14d}} \ge 0.40\right)$$
   Triggered when at least 2 purchase orders arrive within 14 days and $\ge 40\%$ are severely delayed ($\ge 10$ days).
3. **Shipment Delay Disruption:**
   $$y_{\text{shipment}, m} = \mathbb{I}(\text{actual\_arrival}_m - \text{promised\_arrival}_m \ge 3)$$
   Shipment arrives 3 or more days past its contracted delivery date.

---

## 2. Transparent Multi-Criteria Risk Scoring

All SupplyPulse risk scores are bounded on a **0 to 100 continuous scale** and mapped to four standard operational risk bands (`config.RISK_BANDS`):
$$\text{Low} < 25 \le \text{Medium} < 50 \le \text{High} < 75 \le \text{Critical}$$

### 2.1 Stockpoint Composite Risk Score
The stockpoint score combines machine learning disruption probability with deterministic inventory rules:
$$S_{\text{stockpoint}} = 100 \times \left(w_{\text{ml}} \cdot \text{clip}_{0,1}\left(\frac{P(\text{stockout})}{P_{\text{ref}}}\right) + (1 - w_{\text{ml}}) \cdot \frac{S_{\text{rule}}}{100}\right)$$
Where $w_{\text{ml}} = 0.50$ and $P_{\text{ref}} = 0.50$.

The deterministic rule score $S_{\text{rule}}$ combines 4 transparent operational ratios:
$$S_{\text{rule}} = 100 \times \sum_{k} w_k \cdot R_k$$
- **Inventory Buffer Ratio** ($w_1 = 0.35$): $R_{\text{inv}} = \text{clip}_{0,1}\left(\frac{1.3 - (\text{on\_hand} / \text{safety\_stock})}{1.3}\right)$
- **Stock Cover vs Lead Time** ($w_2 = 0.25$): $R_{\text{cov}} = \text{clip}_{0,1}\left(1 - \frac{\text{cover\_after\_inbound}}{\text{lead\_time\_planned}}\right)$
- **Purchase Order Overdue Severity** ($w_3 = 0.20$): $R_{\text{over}} = \text{clip}_{0,1}\left(\frac{\text{max\_overdue\_days}}{14.0}\right)$
- **Supplier Upstream Risk** ($w_4 = 0.20$): $R_{\text{sup}} = 0.5 \cdot \text{clip}_{0,1}\left(\frac{\Delta \text{LT}_{\%}}{60}\right) + 0.5 \cdot \text{clip}_{0,1}\left(\frac{\text{Late}_{\%}}{80}\right)$

### 2.2 Supplier Composite Risk Score & Learned Weight Optimization
The supplier composite score blends rule-based subscores ($70\%$) with calibrated machine learning probability ($30\%$):
$$S_{\text{supplier}} = 0.70 \cdot S_{\text{rule}} + 0.30 \cdot 100 \cdot \text{clip}_{0,1}\left(\frac{P(\text{delay})}{0.60}\right)$$

Nine domain subscores are evaluated on a 0–100 scale:
1. **Reliability** ($0.18$): Late delivery percentage and 30-day order fill rate.
2. **Lead Time** ($0.20$): Average delay, percentage change versus 90-day baseline, and delay trend slope.
3. **Inventory Exposure** ($0.18$): Share of supplied stockpoints currently operating below safety stock.
4. **Dependency** ($0.12$): Single-source concentration (% of items where supplier is sole source).
5. **Financial Health** ($0.08$): Credit score, liquidity, and Altman Z-score proxy.
6. **Port & Maritime Lane Congestion** ($0.08$): AIS vessel dwell time at nearest commercial port and transit chokepoints.
7. **Disruption Events** ($0.07$): Natural disasters, labor strikes, and regional factory fires.
8. **Weather Severity** ($0.05$): Open-Meteo extreme precipitation, typhoon, and severe wind indices.
9. **Country Logistics Performance** ($0.04$): World Bank LPI infrastructure score.

#### Learned Weight Optimization (SLSQP Constrained Optimization)
Rather than relying purely on hand-crafted heuristic weights, SupplyPulse fits optimal subscore weights on the validation period using **Sequential Least Squares Programming (SLSQP)** subject to non-negativity and unit-sum constraints:
$$\min_{\mathbf{w}} \; \mathcal{L}_{\text{log}}(\mathbf{y}, \sigma(\mathbf{X}\mathbf{w})) \quad \text{subject to} \quad \sum_{j=1}^9 w_j = 1, \quad w_j \ge 0 \; \forall j$$

*Fitted Learned Weights:*
- **Financial Health:** $32.2\%$ (learned) vs $8\%$ (baseline)
- **Delivery Reliability:** $29.8\%$ (learned) vs $18\%$ (baseline)
- **Lead Time Variance & Trend:** $24.4\%$ (learned) vs $20\%$ (baseline)
- **Severe Weather:** $4.6\%$ (learned) vs $5\%$ (baseline)
- **Disruption Events:** $4.6\%$ (learned) vs $7\%$ (baseline)
- **Inventory Exposure:** $3.7\%$ (learned) vs $18\%$ (baseline)
- **Port / Maritime Congestion:** $0.7\%$ (learned) vs $8\%$ (baseline)
- **Country Logistics Performance (LPI):** $0.0\%$ (learned) vs $4\%$ (baseline)
- **Sole-Source Dependency:** $0.0\%$ (learned) vs $12\%$ (baseline)

> [!NOTE]
> **Why Country LPI and Dependency Have Zero Learned Weight:**
> - **Country LPI ($0.0\%$):** World Bank LPI is a static, macro-level annual indicator that does not vary across operational days and lacks discriminative power for predicting acute supplier delivery failures within a 14-day horizon.
> - **Sole-Source Dependency ($0.0\%$):** Dependency does not cause a supplier to be late; rather, it dictates the *impact* when a disruption occurs.
> - **Role of the Supply Chain Graph:** Instead of artificially inflating the operational delay score, dependency is formally modeled through the **Supply Network Graph** for **Blast-Radius Analysis**. When a supplier is disrupted, the graph traverses multi-tier BOM relationships to identify single points of failure (SPOFs), downstream assembly lines, and warehouse stockout exposures across the supply network.

---

## 3. Component exposure over 14 days

A stockpoint can run short before an order arrives even if enough units are due over the whole horizon. The planner starts with on-hand units, applies dated outstanding receipts and draws down inventory using the stockpoint's daily demand. It tracks both unserved demand during the interval and supply adequacy over the full horizon.

The loss estimate applies the served stockout probability to conditional lost margin and incremental line-stop cost. Lost margin is uncovered units times component unit cost times the configured margin fraction. Line-stop cost uses uncovered units divided by daily usage, capped at three days for class A, one for B and zero for C. An overdue receipt without a replacement ETA is assumed to miss the window in this exposure estimate. Optional freight is an intervention expense. The inventory probability, uncovered units and estimated rupee loss answer different questions.

## 4. Comparing interventions

The baseline uses the current dated plan. The comparison changes the timing or quantity of one supply movement and reruns the same demand path. An expedite moves units from an identified receipt to an earlier quoted arrival. A transfer or backup order draws on dated available supply. Capacity, arrival and price require confirmation by the owner before execution.

Incremental net benefit equals baseline expected loss minus residual expected loss and intervention cost. Accepting risk has zero incremental cost and benefit and wins ties. A zero-unit movement cannot avoid loss. An arrival after the first shortage cannot prevent that first shortfall. Missing dates, quantities or price can leave an intervention unavailable. The served probability remains visible separately from the conditional effect on loss.

### Inputs for a sponsor pilot

A sponsor must supply dated carrier, qualified-supplier or donor offers with releasable capacity, arrival and incremental price. The compact fixture includes no current quote. Calibrate margin and line-stop costs with the sponsor and compare executed actions with verified outcomes. A missing quote or ETA leaves the cost comparison open.

The scenario uses the dated order quantities and statuses available at its operating date. It reports supply excluded for missing dates or quantities. Promised-date revisions can still come from the current order record. Exact replay across revisions requires effective-dated commercial terms from the sponsor.

### Frozen jury example

Alert 1355 retains its 31 October 2026 inputs and legacy comparison. That method included an expedite premium in the baseline. Its stored 54-unit option assumed ₹64,800 cost and ₹622,298.78 modeled net benefit. The action baseline was 55.4% while the independently served inventory probability was 57.4%. These records document a historical estimate. Verification of realized savings requires an executed action, observed costs and an outcome.

---

## 5. Dynamic Safety Stock & Reorder Point (ROP) Recommendation

To continuously adapt inventory policies to changing market volatility, SupplyPulse implements a dual-variance safety stock model:
$$\text{SS}_{\text{recommended}} = z_{\alpha} \times \sqrt{L \cdot \sigma_D^2 + D^2 \cdot \sigma_L^2}$$
$$\text{ROP}_{\text{recommended}} = (D \times L) + \text{SS}_{\text{recommended}}$$

Where:
- $z_{\alpha}$: Normal service level factor ($z = 1.96$ for Class A [97.5%], $1.645$ for Class B [95%], $1.28$ for Class C [90%]).
- $L$: Contracted supplier lead time in days.
- $\sigma_L$: Empirical lead-time standard deviation (from historical shipments).
- $D$: Average daily customer demand (from historical demand and forecaster).
- $\sigma_D$: Forecast standard error or daily demand standard deviation.

*Output:* Compares current safety stock vs recommended safety stock and computes the exact **working capital impact (₹ INR)**.

---

## 6. Cost-Based Threshold Tuning

Instead of selecting alert thresholds purely by maximizing F1 score, SupplyPulse tunes alert thresholds on the validation window by **minimizing asymmetric expected operational cost (INR)** over coalesced episodes:
$$\min_{\theta} \; \mathbb{E}[\text{Cost}(\theta)] = c_{\text{FN}} \cdot \text{FN}(\theta) + c_{\text{FP}} \cdot \text{FP}(\theta) + c_{\text{late}} \cdot \text{Late}(\theta)$$
Where:
- **Component Stockout Alerts:** $c_{\text{FN}} = ₹1,50,000$ missed stockout impact, $c_{\text{FP}} = ₹2,500$ planner investigation cost, and $c_{\text{late}} = ₹35,000$ late-detection penalty.
- **Supplier Disruption Episodes (coalesced 14-day windows):** $c_{\text{FN}} = ₹1,20,000$ missed disruption cost, $c_{\text{FP}} = ₹3,500$ false-alert investigation cost, and $₹500$ informational warning overhead.

This INR cost-based framework prioritizes disruption avoidance while giving planners an explicit operating-point curve (`docs/VALIDATION_REPORT.md` Section 9) to trade precision against recall.
