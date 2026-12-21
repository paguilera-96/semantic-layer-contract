"""H4: semantic versioning by result fingerprints versus shape checks.

Fingerprint of metric m at version v: its results over a fixed probe set
P = dimension slices x time windows. Bump rule: shape change, any differing
probe, or a request that becomes refused -> major; identical -> patch.
"""

from __future__ import annotations

import sqlite3
from dataclasses import replace

import numpy as np

from .contract import REFUSAL, Catalog, Composite, Measure, Request, compile_request, governed_catalog

DIMS = ["overall", "region", "category", "month"]


def windows() -> list[tuple[str, str]]:
    w = []
    for y in (2024, 2025):
        for q in range(4):
            m = 1 + 3 * q
            end = f"{y + (m + 3 > 12)}-{(m + 3 - 1) % 12 + 1:02d}-01"
            w.append((f"{y}-{m:02d}-01", end))
    w += [("2024-01-01", "2024-07-01"), ("2024-07-01", "2025-01-01"), ("2025-01-01", "2025-07-01"),
          ("2025-07-01", "2026-01-01"), ("2024-01-01", "2025-01-01"), ("2025-01-01", "2026-01-01"),
          ("2024-01-01", "2026-01-01"), ("2025-12-01", "2026-01-01")]
    return w  # 16 windows


def probes() -> list[tuple[str, str, str]]:
    return [(d, s, e) for d in DIMS for s, e in windows()]  # 64 probes


def _run(db, cat: Catalog, metric: str, dim: str, s: str, e: str):
    sql = compile_request(cat, Request(metric, dim, s, e))
    if sql == REFUSAL:
        return REFUSAL, None
    cur = db.execute(sql, {"start": s, "end": e})
    names = tuple(c[0] for c in cur.description)
    rows = cur.fetchall()
    types = tuple(sorted({type(v).__name__ for _, v in rows if v is not None}))
    return tuple(sorted((str(k), None if v is None else float(f"{v:.10g}")) for k, v in rows)), (names, types)


def fingerprint(db, cat: Catalog, metric: str):
    res, shapes = [], set()
    for d, s, e in probes():
        r, shape = _run(db, cat, metric, d, s, e)
        res.append(r)
        if shape:
            shapes.add(shape)
    return res, shapes


def mutations(db: sqlite3.Connection) -> list[tuple[str, str, str, str, Catalog]]:
    base = governed_catalog()
    M, C = base.measures, base.composites
    rev, ordr = M["revenue"], M["orders"]
    tests = [r[0] for r in db.execute("SELECT customer_id FROM customers WHERE is_test = 1 ORDER BY customer_id")]
    lines = Measure("order_lines", "line", "COUNT(*)", "o.order_date", rev.filters)

    def with_m(m: Measure) -> Catalog:
        return base.with_measure(m)

    aov_lines = Catalog({**M, "order_lines": lines}, {**C, "aov": Composite("aov", "/", "revenue", "order_lines")})
    return [
        ("M1", "Revenue includes tax", "Logic", "revenue", with_m(replace(rev, expr="SUM(l.line_amount * 1.081)"))),
        ("M2", "Revenue on completed orders only", "Filter", "revenue",
         with_m(replace(rev, filters=("order|o.status = 'completed'",)))),
        ("M3", "Revenue recognized at ship date", "Time role", "revenue", with_m(replace(rev, date_col="o.ship_date"))),
        ("M4", "Active window 30 to 28 days", "Window", "active_customers_30d",
         with_m(replace(M["active_customers_30d"], window_days=28))),
        ("M5", "AOV computed at line grain", "Grain", "aov", aov_lines),
        ("M6", "Column renamed revenue_usd", "Shape only", "revenue", with_m(replace(rev, alias="revenue_usd"))),
        ("M7", "Revenue rounded to integer", "Type", "revenue", with_m(replace(rev, rounding=0))),
        ("M8", "CASE instead of WHERE", "Equivalent", "revenue",
         with_m(replace(rev, expr="SUM(CASE WHEN o.status <> 'cancelled' THEN l.line_amount END)", filters=()))),
        ("M9", "COUNT(*) instead of COUNT DISTINCT", "'Equivalent'", "orders",
         with_m(replace(ordr, expr="COUNT(*)", idempotent=False))),
        ("M10", "Refunds recognized at order date", "Time role", "refunds",
         with_m(replace(M["refunds"], date_col="o.order_date"))),
        ("M11", f"Exclude {len(tests)} test accounts", "Subtle filter", "revenue",
         with_m(replace(rev, filters=rev.filters + ("customer|c.is_test = 0",)))),
        ("M12", "Exclude 1 test account", "Subtle filter", "revenue",
         with_m(replace(rev, filters=rev.filters + (f"customer|c.customer_id <> {tests[0]}",)))),
    ]


def versioning(db: sqlite3.Connection, draws: int = 2000, seed: int = 20261218) -> dict:
    base = governed_catalog()
    cache: dict = {}
    rows, partial = [], {}
    for mid, name, kind, metric, cat in mutations(db):
        if metric not in cache:
            cache[metric] = fingerprint(db, base, metric)
        f0, s0 = cache[metric]
        f1, s1 = fingerprint(db, cat, metric)
        changed = [a != b for a, b in zip(f0, f1)]
        share = sum(changed) / len(changed)
        shape = s0 != s1
        bump = "Major" if (shape or any(changed)) else "Patch"
        rows.append({"id": mid, "mutation": name, "kind": kind, "metric": metric, "shape_check": shape,
                     "fingerprint": any(changed), "probes_changed": round(share, 3), "probes": len(changed),
                     "bump": bump})
        if 0 < share < 1:
            partial[mid] = np.array(changed)
    rng = np.random.default_rng(seed)
    curve = {}
    for mid, ch in partial.items():
        curve[mid] = {k: round(float(np.mean([ch[rng.choice(len(ch), k, replace=False)].any() for _ in range(draws)])), 4)
                      for k in (1, 2, 4, 8, 16, 32)}
    breaking = [r for r in rows if r["kind"] != "Equivalent"]
    return {"mutations": rows, "detection_curve": curve,
            "breaking": len(breaking), "shape_detected": sum(r["shape_check"] for r in breaking),
            "fingerprint_detected": sum(r["fingerprint"] for r in breaking),
            "union_detected": sum(r["shape_check"] or r["fingerprint"] for r in breaking),
            "false_alarms_on_equivalent": sum(r["shape_check"] or r["fingerprint"]
                                              for r in rows if r["kind"] == "Equivalent")}
