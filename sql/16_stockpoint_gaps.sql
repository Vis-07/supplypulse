-- A stockpoint has an alert observation only on days with both a score and features.
-- Compare stockpoint observations to the scoring period and the first inventory date.
-- The demo feature publisher swaps its staging table into place. A SQL function
-- with a text body resolves the current relation on each query after such a swap.
CREATE OR REPLACE FUNCTION serving.stockpoint_snapshot_gaps()
RETURNS TABLE(component_id text, warehouse_id text, missing_from date, missing_to date, missing_days int)
LANGUAGE SQL STABLE AS $gaps$
WITH observed AS (
    SELECT r.component_id, r.warehouse_id, r.as_of_date,
           lead(r.as_of_date) OVER (PARTITION BY r.component_id, r.warehouse_id ORDER BY r.as_of_date) AS next_date
      FROM serving.risk_scores_stockpoint r
      JOIN features.stockpoint_daily f USING (component_id, warehouse_id, as_of_date)
), horizon AS (
    SELECT min(as_of_date) AS scoring_start,
           greatest((SELECT max(date) FROM dwh.fact_inventory_daily), max(as_of_date)) AS last_date
      FROM serving.risk_scores_stockpoint
), first_expected AS (
    SELECT i.component_id, i.warehouse_id, greatest(min(i.date),h.scoring_start) AS first_date
      FROM dwh.fact_inventory_daily i CROSS JOIN horizon h
     WHERE h.scoring_start IS NOT NULL
     GROUP BY i.component_id, i.warehouse_id, h.scoring_start
), first_observed AS (
    SELECT component_id, warehouse_id, min(as_of_date) AS first_score FROM observed GROUP BY 1,2
)
SELECT component_id, warehouse_id, as_of_date + 1 AS missing_from,
       coalesce(next_date - 1, last_date) AS missing_to,
       coalesce(next_date - 1, last_date) - as_of_date AS missing_days
  FROM observed CROSS JOIN horizon
 WHERE coalesce(next_date - 1, last_date) > as_of_date
UNION ALL
SELECT e.component_id, e.warehouse_id, e.first_date, coalesce(o.first_score - 1, h.last_date),
       coalesce(o.first_score - 1, h.last_date) - e.first_date + 1
  FROM first_expected e LEFT JOIN first_observed o USING (component_id,warehouse_id) CROSS JOIN horizon h
 WHERE e.first_date <= coalesce(o.first_score - 1, h.last_date);
$gaps$;
