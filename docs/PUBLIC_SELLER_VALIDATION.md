# Do Olist seller warnings predict later late deliveries?

In the April–June 2018 purchase cohort, the historical late-rate baseline identified **45 of 647** subsequent late deliveries. The SupplyPulse seller rule identified **29 of 647**. Both watchlists committed the buyer to reviewing 117 sellers on 1 April. At that workload the baseline captured more late orders. Each list concentrated late deliveries only slightly above the cohort’s 4.27% late rate. [Machine-readable results and source checksums](public_seller_validation.json)

| Later orders with observed delivery | SupplyPulse seller rule | Historical late-rate baseline |
| --- | ---: | ---: |
| Sellers placed on watchlist at cutoff | 117 | 117 |
| Watchlisted sellers with later observed orders | 60 | 75 |
| Watchlisted sellers with at least one later late order | 12 | 23 |
| Later orders from watchlisted sellers | 579 | 906 |
| Late orders caught / missed | 29 / 618 | 45 / 602 |
| Late share among flagged orders (precision) | 5.01% | 4.97% |
| Share of later late orders captured (recall) | 4.48% | 6.96% |
| ROC-AUC / average precision, across all 15,169 orders | 0.542 / 0.0483 | 0.538 / 0.0485 |

## Frozen decision and measured outcome

1. **Reconstruct the decision on 1 April 2018.** Use orders purchased from 1 January 2017 through 31 March 2018 with an actual customer delivery before 1 April. A seller qualifies after five such orders. The 1,161 eligible sellers accounted for 57,861 known deliveries. The fixed historical inputs include each seller’s percentage of late deliveries, mean delay in days and delay slope over purchases. An order arriving on its promised calendar date counts as on time.
2. **Freeze both watchlists.** The evaluation reuses the Olist scorecard’s existing 55% reliability and 45% delay-trend formula. The baseline ranks the same sellers by their historical late-delivery rate. Each method flags the highest-ranked 10% of eligible sellers, rounding up. Seller ID breaks ties. Cutoff, rule weights, workload and follow-up dates are fixed in the evaluator. Later volume and outcomes play no part in selecting a seller.
3. **Evaluate new purchases.** Olist records one customer delivery date per order. Count a multi-item purchase from one seller once. Exclude purchases involving multiple sellers or missing attribution. Of 19,979 April–June purchases, 377 lacked a single identifiable seller, 4,208 belonged to sellers outside the frozen cohort, and 225 lacked a valid delivery outcome by 30 September. The remaining **15,169** orders belonged to **797** sellers. Compare delivery day with the promised day on those orders.

These public records measure the customer's experience of seller and carrier service together. They cannot attribute a delay to a particular supplier, establish a warehouse stockout or value a mitigation. The earlier Olist seller bands describe past performance. The warehouse purchase-order study measures a different outcome using generated ERP histories. [Historical scorecard](VALIDATION_REPORT.md#real-data-track-non-synthetic-supplier-scoring-olist-sellers) · [Warehouse warning evaluation](ORDER_WARNINGS.md)

## Reproduce the result

Install the project dependencies and place the two files named below in the Olist directory from the data guide. From the repository root run the following, or run without the output argument to print the report. It uses local CSV files and requires no database or network connection. The Model Validation page displays the packaged aggregate during an offline jury demonstration. [Public source](https://www.kaggle.com/datasets/olistbr/brazilian-ecommerce) · [Input setup](RAW_DATA.md)

```powershell
python scripts/evaluate_public_sellers.py --output docs/public_seller_validation.json
```

| Input | Fields used |
| --- | --- |
| `olist_orders_dataset.csv` | Order ID and purchase, estimated delivery and actual customer delivery timestamps |
| `olist_order_items_dataset.csv` | Order ID and seller ID for attribution |
