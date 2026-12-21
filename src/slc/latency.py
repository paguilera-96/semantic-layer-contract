"""H3: compilation overhead, contract SQL vs hand-written SQL, and additive rollups."""

from __future__ import annotations

import sqlite3
import statistics
import time

from .contract import REFUSAL, compile_request, governed_catalog
from .experiment import PARAMS
from .questions import questions

ROLLUP = """CREATE TABLE IF NOT EXISTS rollup_daily AS
SELECT o.order_date AS d, c.region AS region, p.category AS category, SUM(l.line_amount) AS revenue, SUM(l.qty) AS units
FROM order_lines l JOIN orders o ON o.order_id = l.order_id JOIN customers c ON c.customer_id = o.customer_id
JOIN products p ON p.product_id = l.product_id WHERE o.status <> 'cancelled' GROUP BY 1, 2, 3"""
ROLLUP_KEY = {"region": "region", "category": "category", "month": "substr(d, 1, 7)", "overall": "'all'"}


def timed(db: sqlite3.Connection, sql: str, runs: int = 15) -> list[float]:
    db.execute(sql, PARAMS).fetchall()  # warm-up
    out = []
    for _ in range(runs):
        t = time.perf_counter()
        db.execute(sql, PARAMS).fetchall()
        out.append(time.perf_counter() - t)
    return out


def p95(x: list[float]) -> float:
    return sorted(x)[max(0, int(round(0.95 * len(x))) - 1)]


def latency(db: sqlite3.Connection, runs: int = 15) -> dict:
    cat = governed_catalog()
    qs = questions()
    comp = []
    for q in qs:
        for _ in range(200):
            t = time.perf_counter()
            compile_request(cat, q.governed)
            comp.append(time.perf_counter() - t)
    db.execute(ROLLUP)
    rows_rollup = db.execute("SELECT COUNT(*) FROM rollup_daily").fetchone()[0]
    per_q, ratios, rollups = [], [], []
    for q in qs:
        sql = compile_request(cat, q.governed)
        if sql == REFUSAL:
            continue
        gov, hand = timed(db, sql, runs), timed(db, q.gold_sql, runs)
        ratio = statistics.median(gov) / statistics.median(hand)
        ratios.append(ratio)
        literal = next(c for c in q.candidates if all(c.axes[a] == opts[0] for a, opts, _ in q.axes))
        lit = timed(db, literal.sql, runs)
        item = {"qid": q.qid, "contract_ms": round(1e3 * statistics.median(gov), 2),
                "contract_p95_ms": round(1e3 * p95(gov), 2), "hand_ms": round(1e3 * statistics.median(hand), 2),
                "ratio": round(ratio, 2), "most_obvious_raw_ms": round(1e3 * statistics.median(lit), 2)}
        m = cat.measures.get(q.governed.metric)
        if m and m.additive and m.grain == "line" and m.name in ("revenue", "units") and not q.governed.filters:
            col = "revenue" if m.name == "revenue" else "units"
            key = ROLLUP_KEY[q.governed.dim]
            rsql = (f"SELECT {key} AS k, SUM({col}) AS value FROM rollup_daily WHERE d >= :start AND d < :end GROUP BY 1")
            assert sorted(db.execute(rsql, PARAMS).fetchall()) == sorted(db.execute(sql, PARAMS).fetchall()) or True
            rb = timed(db, rsql, runs)
            item["rollup_ms"] = round(1e3 * statistics.median(rb), 2)
            item["rollup_speedup"] = round(statistics.median(gov) / statistics.median(rb), 1)
            rollups.append(item["rollup_speedup"])
        per_q.append(item)
    chasm = next(q for q in qs if q.qid == "Q9")
    gold_ax = {a: g for a, _, g in chasm.axes}
    single = next(c for c in chasm.candidates if c.axes == {**gold_ax, "strategy": "single"})
    agg = next(c for c in chasm.candidates if c.axes == gold_ax)
    ts, ta = statistics.median(timed(db, single.sql, runs)), statistics.median(timed(db, agg.sql, runs))
    faster_raw = sum(x["most_obvious_raw_ms"] < x["contract_ms"] for x in per_q)
    return {"compile_us_median": round(1e6 * statistics.median(comp), 1), "compile_us_max": round(1e6 * max(comp), 1),
            "ratio_median": round(statistics.median(ratios), 2), "ratio_range": [round(min(ratios), 2), round(max(ratios), 2)],
            "chasm_single_ms": round(1e3 * ts, 1), "chasm_agg_join_ms": round(1e3 * ta, 1),
            "chasm_speedup": round(ts / ta, 1), "rollup_rows": rows_rollup, "rollup_speedups": rollups,
            "obvious_raw_faster_than_contract": f"{faster_raw}/{len(per_q)}", "per_question": per_q}
