"""Run the ambiguity experiment (H1, H2) and write results/results_ambiguity.json."""

from __future__ import annotations

import json
import math
import sqlite3
from dataclasses import replace
from pathlib import Path

import numpy as np
from scipy.stats import wilcoxon

from .contract import REFUSAL, Catalog, Composite, Request, compile_request, duplicate_catalog, governed_catalog
from .questions import Question, questions, well_typed

PARAMS = {"start": "2025-01-01", "end": "2026-01-01"}


def sig6(x):
    if x is None:
        return None
    return float(f"{x:.6g}")


def run(db: sqlite3.Connection, sql: str):
    if sql == REFUSAL:
        return REFUSAL
    rows = db.execute(sql, PARAMS).fetchall()
    return tuple(sorted((str(k), sig6(v)) for k, v in rows if v is not None))


def entropy(weights: dict) -> float:
    tot = sum(weights.values())
    return -sum(w / tot * math.log2(w / tot) for w in weights.values() if w > 0)


def rel_l1(res, gold) -> float | None:
    if res == REFUSAL or gold == REFUSAL:
        return None
    a, g = dict(res), dict(gold)
    keys = set(a) | set(g)
    den = sum(abs(g.get(k, 0.0)) for k in keys)
    return sum(abs(a.get(k, 0.0) - g.get(k, 0.0)) for k in keys) / den if den else None


def prior(q: Question, axes: dict, kind: str) -> float:
    w = 1.0
    for name, opts, gold in q.axes:
        if kind == "literal":
            w *= 0.4 ** opts.index(axes[name])
        elif kind == "expert":
            w *= (1 / len(opts)) if gold is None else (0.8 if axes[name] == gold else 0.2 / (len(opts) - 1))
    return w


def catalog_alternatives(q: Question, cat: Catalog) -> list[tuple[str, Request, Catalog]]:
    """The metric names a catalog consumer could pick for this question."""
    out = []
    for name in q.catalog:
        g = q.governed
        if name in ("revenue", "revenue_incl_tax", "order_total") and g.metric not in cat.measures:
            comp = cat.composites[g.metric]
            alt = Catalog(dict(cat.measures), {**cat.composites, g.metric: Composite(
                comp.name, comp.op, name if comp.left == "revenue" else comp.left,
                name if comp.right == "revenue" else comp.right, left_filters=comp.left_filters)})
            out.append((name, g, alt))
        elif name in ("revenue", "revenue_incl_tax", "order_total") or name.startswith("active_customers"):
            out.append((name, replace(g, metric=name), cat))
        else:
            out.append((name, g, cat))
    return out


def summarize(values: list[float], rng: np.random.Generator, n: int = 10_000) -> dict:
    v = np.asarray(values, float)
    boots = v[rng.integers(0, len(v), (n, len(v)))].mean(axis=1)
    return {"mean": round(float(v.mean()), 3), "ci95": [round(float(np.quantile(boots, 0.025)), 3),
                                                       round(float(np.quantile(boots, 0.975)), 3)]}


def experiment(db: sqlite3.Connection) -> dict:
    rng = np.random.default_rng(20261218)
    gov, dup = governed_catalog(), duplicate_catalog()
    per_q, h2 = [], []
    for q in questions():
        gold_hand = REFUSAL if q.gold_sql is None else run(db, q.gold_sql)
        gold_contract = run(db, compile_request(gov, q.governed))
        assert q.candidates
        results = [run(db, c.sql) for c in q.candidates]
        clusters: dict = {}
        for r in results:
            clusters[r] = clusters.get(r, 0) + 1
        pri = {k: {} for k in ("literal", "expert")}
        for c, r in zip(q.candidates, results):
            for kind in pri:
                pri[kind][r] = pri[kind].get(r, 0.0) + prior(q, c.axes, kind)

        def eie_subset(keep) -> float:
            cl: dict = {}
            for c, r in zip(q.candidates, results):
                if keep(c):
                    cl[r] = cl.get(r, 0) + 1
            return entropy(cl)

        gold_axes = {name: g for name, _, g in q.axes}
        definitional = eie_subset(lambda c: all(c.axes[a] == gold_axes[a] for a in q.structural))
        structural = eie_subset(lambda c: all(c.axes[a] == gold_axes[a] or gold_axes[a] is None
                                              for a in gold_axes if a not in q.structural))
        alts = catalog_alternatives(q, dup)
        cat_res = [run(db, compile_request(c, r)) for _, r, c in alts]
        cat_cl: dict = {}
        for r in cat_res:
            cat_cl[r] = cat_cl.get(r, 0) + 1
        cat_pri = {"literal": {}, "expert": {}}
        for i, r in enumerate(cat_res):
            cat_pri["literal"][r] = cat_pri["literal"].get(r, 0) + 0.4 ** i
            cat_pri["expert"][r] = cat_pri["expert"].get(r, 0) + (0.8 if i == 0 else 0.2 / max(1, len(cat_res) - 1))

        def p_correct(w: dict) -> tuple[float, float]:
            tot = sum(w.values())
            ok = w.get(gold_hand, 0) / tot
            silent = sum(v for k, v in w.items() if k not in (gold_hand, REFUSAL)) / tot
            return ok, silent

        per_q.append({
            "qid": q.qid, "question": q.text, "candidates": len(q.candidates), "distinct_answers": len(clusters),
            "eie_raw": entropy(clusters), "eie_raw_definitional": definitional, "eie_raw_structural": structural,
            "eie_catalog": entropy(cat_cl), "eie_contract": 0.0,
            "contract_matches_gold": gold_contract == gold_hand,
            "raw_literal": p_correct(pri["literal"]), "raw_expert": p_correct(pri["expert"]),
            "cat_literal": p_correct(cat_pri["literal"]), "cat_expert": p_correct(cat_pri["expert"]),
            "contract": p_correct({gold_contract: 1.0}),
        })
        for c, r in zip(q.candidates, results):
            h2.append({"qid": q.qid, "typed": well_typed(c.plan), "wrong": r != gold_hand,
                       "rel_error": None if r == gold_hand else rel_l1(r, gold_hand)})

    raw = [x["eie_raw"] for x in per_q]
    cat = [x["eie_catalog"] for x in per_q]
    w1 = wilcoxon(raw, cat, alternative="greater")
    w2 = wilcoxon(cat, [0.0] * len(cat), alternative="greater", zero_method="wilcox")
    flagged = [x for x in h2 if not x["typed"]]
    wrong = [x for x in h2 if x["wrong"]]
    ill_err = [x["rel_error"] for x in flagged if x["rel_error"] is not None]
    ok_err = [x["rel_error"] for x in wrong if x["typed"] and x["rel_error"] is not None]
    prior_tab = {}
    for key in ("raw_literal", "raw_expert", "cat_literal", "cat_expert", "contract"):
        prior_tab[key] = {"p_correct": summarize([x[key][0] for x in per_q], rng),
                          "silent_error": summarize([x[key][1] for x in per_q], rng)}
    return {
        "per_question": per_q,
        "h1": {"raw": summarize(raw, rng), "catalog": summarize(cat, rng), "contract": 0.0,
               "distinct_answers_raw": {"mean": round(float(np.mean([x["distinct_answers"] for x in per_q])), 1),
                                        "min": min(x["distinct_answers"] for x in per_q),
                                        "max": max(x["distinct_answers"] for x in per_q)},
               "candidates_raw": sum(x["candidates"] for x in per_q),
               "raw_gt_catalog": f"{sum(r > c + 1e-12 for r, c in zip(raw, cat))}/{len(raw)}",
               "catalog_gt_contract": f"{sum(c > 1e-12 for c in cat)}/{len(cat)}",
               "wilcoxon_raw_vs_catalog_p": float(w1.pvalue), "wilcoxon_catalog_vs_contract_p": float(w2.pvalue),
               "definitional_only_bits": round(float(np.mean([x["eie_raw_definitional"] for x in per_q])), 2),
               "structural_only_bits": round(float(np.mean([x["eie_raw_structural"] for x in per_q])), 2),
               "structural_matters_in": sum(x["eie_raw_structural"] > 1e-9 for x in per_q),
               "gold_validation": f"{sum(x['contract_matches_gold'] for x in per_q)}/{len(per_q)}"},
        "priors": prior_tab,
        "h2": {"candidates": len(h2), "wrong": len(wrong), "flagged_ill_typed": len(flagged),
               "flagged_and_wrong": sum(x["wrong"] for x in flagged),
               "false_positives": sum(not x["wrong"] for x in flagged),
               "share_of_wrong_caught": round(len(flagged) / max(1, len(wrong)), 3),
               "ill_typed_median_rel_error": round(float(np.median(ill_err)), 3) if ill_err else None,
               "ill_typed_p90_rel_error": round(float(np.quantile(ill_err, 0.9)), 3) if ill_err else None,
               "well_typed_wrong_median_rel_error": round(float(np.median(ok_err)), 3) if ok_err else None},
    }


def main(out_dir: str = "results", db_path: str = ":memory:") -> dict:
    from .warehouse import build, counts
    db = build(db_path)
    res = experiment(db)
    res["warehouse"] = counts(db)
    Path(out_dir).mkdir(exist_ok=True)
    Path(out_dir, "results_ambiguity.json").write_text(json.dumps(res, indent=1, default=str))
    return res


if __name__ == "__main__":
    r = main()
    print(json.dumps({k: r[k] for k in ("warehouse", "h1", "priors", "h2")}, indent=1))
