# Stage 1 verification · 24 December 2026

Applied online Alembic revision `027_sample_integrity` to the local PostgreSQL databases below. The workspace selector remained on Real-time. No factory events, purchase orders, inventory adjustments or changes to the operating date were requested.

| Database suffix after supplypulse_demo_stream | Last inventory day | Inventory rows matched to demand | Corrected shares | Inferred delivered quantities |
|---|---|---:|---:|---:|
| history | 2026-10-31 | 13,676 | 54 | 182 |
| live | 2026-12-16 | 16,620 | 54 | 182 |
| connected | 2027-09-28 simulated | 34,924 | 54 | 182 |
| seed_v1 | 2026-10-31 | 13,676 | 54 | 182 |

These databases share the same original records. The four rows do not represent separate business activity.

## Results

- All 59 component sourcing totals equalled one within 0.000001. The four fractional links on C168 and C226 retained their 0.836 and 0.164 weights. The supplier graph returned ₹1,000/day for S-VALVE in all four databases. This verified the dashboard calculation at its source. No browser session was used.
- No arrived lots lacked received quantity. All shipment receipt sums matched their order balances, including later partial deliveries. The repair recorded the inferred quantity, shipment ID, order ID, source archive digest and timestamp in `dwh.sample_receipt_inferences`. These are synthetic inferences from the original single-lot orders. Unknown dispatched quantities remain blank.
- Every inventory row matched a demand row. After each opening observation, closing stock equalled the larger of zero and previous stock plus arrived quantities minus demand. No residuals remained. This check covers the synthetic lost-sales model, not independent physical counts or open commitments.
- Repeating the repair changed zero rows. A separate empty database passed the new-installation flow through the jury restore, valve case and two consecutive portfolio expansions. The resulting portfolio retained 61 scored suppliers, 64 scored stockpoints and forecasts for 59 parts.
- Eleven tests passed on an isolated upgraded copy across test_sample_integrity, test_industry_case, test_receipt_plans, test_warehouse_erp_pilot and test_live_receipt_guidance. Six NumPy deprecation warnings came from scenarios.py. The complete project test suite was outside this check.

## Recovery and future imports

The four pre-change custom-format backups and SHA256SUMS are local in `scratch/stage1-20261224-165737/`. Each archive passed a full pg_restore read. The historical backup also passed an isolated database restore. Keep these backups private. For full rollback, restore the corresponding archive to a separate empty database and verify it before switching. Schema downgrade alone retains corrected values and removes the inference table.

Use an online migration with the original jury archive available. For Docker installations rebuild the application image before using the new restore and expansion scripts. ERP master files continue to accept percentages. Submit related sourcing edits together so the resulting total for each changed part is 100%. The database stores fractions.
