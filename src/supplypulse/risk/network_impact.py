"""Paired supplier delay scenarios on one inventory and dependency snapshot."""

from collections import defaultdict
from dataclasses import replace
from heapq import heappop, heappush
from math import isfinite

from sqlalchemy import text

from supplypulse.risk.scenarios import Params, ScenarioData, simulate_mc


def dependency_paths(source, links):
    """Keep the highest product of shares per supplier. Equal paths prefer fewer hops."""
    edges = defaultdict(list)
    for upstream, downstream, share in links:
        edges[upstream].append((downstream, share))
    queue = [(-1.0, 0, (source,))]
    paths = {}
    unknown = []
    while queue:
        neg, hops, path = heappop(queue)
        current = path[-1]
        if current in paths:
            continue
        paths[current] = (-neg, path)
        for target, share in edges[current]:
            if share is None or not isfinite(share) or not 0 <= share <= 1:
                unknown.append([current, target])
            elif share and target not in paths:
                heappush(queue, (neg * float(share), hops + 1, (*path, target)))
    return paths, sorted(unknown)


def network_impact(sd, links, source, delay_days):
    if source not in sd.sup.index:
        raise ValueError("Unknown supplier")
    if not 0 <= delay_days <= 90:
        raise ValueError("Delay must be between 0 and 90 days")
    paths, unknown = dependency_paths(source, links)
    downstream = {sid: share for sid, (share, _) in paths.items() if sid != source}
    orders = sd.orders[sd.orders.supplier_id.isin(paths)]
    points = sorted(set(zip(orders.component_id, orders.warehouse_id)))
    missing = [p for p in points if p not in sd.inv.index]
    points = [p for p in points if p in sd.inv.index]
    coverage = sd.receipt_coverage(points)
    params = Params(scope="supplier", supplier_id=source, delay_days=delay_days, n_sims=800)
    rows = []
    used = set()
    for cid, wid in points:
        receipts = sd.open_orders(cid, wid)
        affected = sorted(set(receipts.supplier_id) & paths.keys())
        if not affected:
            continue
        used.update(affected)
        unit = float(sd.inv.loc[(cid, wid), "unit_cost"])
        if not isfinite(unit) or unit <= 0:
            raise ValueError(f"Missing component cost for {cid}")
        baseline = simulate_mc(sd, cid, wid, replace(params, delay_days=0))
        direct = simulate_mc(sd, cid, wid, params) if source in affected else baseline
        network = (simulate_mc(sd, cid, wid, params, downstream_shares=downstream)
                   if any(sid != source for sid in affected) else direct)
        b, d, n = [s["expected_units_short_30d"] for s in (baseline, direct, network)]
        rows.append(dict(component_id=cid, warehouse_id=wid, suppliers=affected,
                         baseline_units=b, direct_units=d, network_units=n,
                         direct_extra_inr=round((d - b) * unit, 2),
                         downstream_extra_inr=round((n - d) * unit, 2),
                         risk_before=baseline["p_stockout_30d"], risk_after=network["p_stockout_30d"]))
    rows.sort(key=lambda r: -(r["direct_extra_inr"] + r["downstream_extra_inr"]))
    return dict(as_of=str(sd.asof.date()), supplier_id=source, delay_days=delay_days,
                horizon_days=30, n_sims=params.n_sims, seed=params.seed,
                paths=[dict(supplier_id=k, share=v[0], path=list(v[1]), has_receipts=k in used)
                       for k, v in paths.items()], unknown_links=unknown, missing_inventory=missing,
                receipt_coverage=coverage, stockpoints=rows,
                direct_extra_inr=round(sum(r["direct_extra_inr"] for r in rows), 2),
                downstream_extra_inr=round(sum(r["downstream_extra_inr"] for r in rows), 2))


def simulate_network(conn, source, delay_days):
    sd = ScenarioData(conn)
    links = conn.execute(text("""SELECT upstream_supplier_id, downstream_supplier_id, share
                                 FROM dwh.supplier_dependencies""")).all()
    return network_impact(sd, links, source, delay_days)
