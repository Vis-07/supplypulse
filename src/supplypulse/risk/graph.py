"""Supplier dependency graph: risk propagation, single points of failure, blast radius."""
from __future__ import annotations

import networkx as nx
import pandas as pd
from sqlalchemy import text

from supplypulse.db import get_engine

DECAY = 0.5     # how much of an upstream supplier's risk is passed on to the supplier it feeds


class SupplyGraph:
    def __init__(self, eng=None):
        eng = eng or get_engine()
        def q(sql):
            return pd.read_sql(text(sql), eng)
        self.sup = q("SELECT d.supplier_id, d.supplier_name, d.country_iso3, d.tier, d.category, d.backup_supplier_id, "
                     "coalesce(r.score, 0) AS score, coalesce(r.level, 'low') AS level FROM dwh.dim_supplier d "
                     "LEFT JOIN serving.risk_scores_supplier r ON r.supplier_id = d.supplier_id AND "
                     "r.as_of_date = (SELECT max(as_of_date) FROM serving.risk_scores_supplier)").set_index("supplier_id")
        self.comp = q("SELECT component_id, component_name, criticality, unit_cost FROM dwh.dim_component").set_index("component_id")
        self.sc = q("SELECT supplier_id, component_id, share_pct FROM dwh.supplier_components")
        self.standby = q("""SELECT component_id,supplier_id,daily_units,lead_days
            FROM dwh.factory_contracts WHERE standby AND qualified
            AND (SELECT max(date) FROM dwh.fact_inventory_daily) BETWEEN valid_from AND valid_until-lead_days
            """).set_index("component_id")
        self.dep = q("SELECT upstream_supplier_id, downstream_supplier_id, share FROM dwh.supplier_dependencies")
        self.usage = q("SELECT component_id, sum(avg_daily_usage) AS usage FROM dwh.fact_inventory_daily "
                       "WHERE date = (SELECT max(date) FROM dwh.fact_inventory_daily) GROUP BY 1").set_index("component_id").usage
        self.n_src = self.sc.groupby("component_id").size()
        self.G = self._build()
        self.effective = self._propagate()

    def _build(self) -> nx.DiGraph:
        G = nx.DiGraph()
        for sid, r in self.sup.iterrows():
            G.add_node(sid, kind="supplier", tier=int(r.tier), score=float(r.score), level=r.level, label=sid)
        for cid, r in self.comp.iterrows():
            G.add_node(cid, kind="component", criticality=r.criticality, label=cid)
        for r in self.dep.itertuples():
            G.add_edge(r.upstream_supplier_id, r.downstream_supplier_id, share=float(r.share), kind="feeds")
        for r in self.sc.itertuples():
            G.add_edge(r.supplier_id, r.component_id, share=float(r.share_pct), kind="supplies")
        return G

    def _propagate(self) -> dict[str, float]:
        eff = {s: float(self.sup.score[s]) for s in self.sup.index}
        for s in nx.topological_sort(self.G.subgraph(self.sup.index)):      # tier-2 before tier-1
            ups = [(u, self.G[u][s]["share"]) for u in self.G.predecessors(s) if u in eff]
            eff[s] = min(100.0, eff[s] + DECAY * sum(sh * eff[u] for u, sh in ups))
        return eff

    def single_points_of_failure(self, top: int = 15) -> pd.DataFrame:
        sole = self.sc[self.sc.component_id.map(self.n_src) == 1]
        g = sole.assign(a=self.comp.criticality.reindex(sole.component_id).to_numpy() == "A").groupby("supplier_id").agg(
            sole_source_components=("component_id", "count"), critical_a_components=("a", "sum"))
        g["risk_score"] = [self.effective.get(s, 0) for s in g.index]
        g["has_backup"] = sole.component_id.isin(self.standby.index).groupby(sole.supplier_id).all()
        return g.sort_values(["critical_a_components", "risk_score"], ascending=False).head(top).reset_index()

    def blast_radius(self, sid: str) -> dict:
        s = self.sc[self.sc.supplier_id == sid]
        rows = []
        for r in s.itertuples():
            cost = float(self.comp.unit_cost[r.component_id])
            rows.append(dict(component_id=r.component_id, share_pct=r.share_pct, sole_source=bool(self.n_src[r.component_id] == 1),
                             criticality=self.comp.criticality[r.component_id], n_sources=int(self.n_src[r.component_id]),
                             daily_value=round(float(self.usage.get(r.component_id, 0)) * cost * r.share_pct, 0)))
        comps = pd.DataFrame(rows)
        standby = self.standby.loc[self.standby.index.isin(s.component_id)].reset_index().to_dict("records")
        down = [d for d in self.G.successors(sid) if self.G.nodes[d]["kind"] == "supplier"]
        return dict(
            supplier_id=sid, name=str(self.sup.supplier_name[sid]), tier=int(self.sup.tier[sid]),
            own_score=float(self.sup.score[sid]), effective_score=round(self.effective[sid], 1),
            components_supplied=int(len(comps)),
            sole_source_components=int(comps.sole_source.sum()) if len(comps) else 0,
            critical_a_components=int((comps.criticality == "A").sum()) if len(comps) else 0,
            daily_value_at_risk=float(comps.daily_value.sum()) if len(comps) else 0.0,
            downstream_suppliers=down, standby_agreements=standby,
            backup_supplier_id=standby[0]["supplier_id"] if len(standby)==1 and len(comps)==1 else None,
            components=comps.sort_values("daily_value", ascending=False).head(30).to_dict("records") if len(comps) else [])

    def neighbourhood(self, sid: str) -> dict:
        """Nodes and edges around one supplier with 2D positions (for the dashboard network chart)."""
        nodes = {sid} | set(self.G.successors(sid)) | set(self.G.predecessors(sid))
        for d in list(self.G.successors(sid)):
            if self.G.nodes[d]["kind"] == "supplier":
                nodes |= set(self.G.successors(d))
        for u in self.G.predecessors(sid):
            nodes |= set(self.G.predecessors(u))
        H = self.G.subgraph(nodes)
        pos = nx.spring_layout(H.to_undirected(), seed=3, k=0.9)
        return dict(
            nodes=[dict(id=n, kind=H.nodes[n]["kind"], x=float(pos[n][0]), y=float(pos[n][1]),
                        score=self.effective.get(n, 0.0) if H.nodes[n]["kind"] == "supplier" else None,
                        label=n) for n in H.nodes],
            edges=[dict(source=u, target=v, kind=d["kind"], share=d["share"]) for u, v, d in H.edges(data=True)])

    def overview(self) -> dict:
        eff = pd.Series(self.effective)
        return dict(suppliers=len(self.sup), components=len(self.comp), supply_links=len(self.sc),
                    tier2_links=len(self.dep), sole_source_components=int((self.n_src == 1).sum()),
                    top_effective_risk=[dict(supplier_id=s, effective_score=round(v, 1), own_score=round(float(self.sup.score[s]), 1))
                                        for s, v in eff.sort_values(ascending=False).head(10).items()],
                    single_points_of_failure=self.single_points_of_failure(10).to_dict("records"))
