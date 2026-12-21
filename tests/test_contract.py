"""Properties of the contract, the type checker, EIE and fingerprints, on a small seeded warehouse."""

from __future__ import annotations

import pytest

from slc.contract import REFUSAL, Request, compile_request, duplicate_catalog, governed_catalog
from slc.experiment import entropy, experiment
from slc.versioning import fingerprint, mutations
from slc.warehouse import build


@pytest.fixture(scope="module")
def db():
    return build(n_customers=2_000, n_products=80, n_orders=6_000, n_sessions=20_000)


@pytest.fixture(scope="module")
def results(db):
    return experiment(db)


def test_warehouse_has_planted_traps(db):
    header_vs_lines = db.execute("SELECT COUNT(*) FROM orders WHERE ABS(header_amount - subtotal) > 0.01").fetchone()[0]
    two_dates = db.execute("SELECT MIN(julianday(ship_date) - julianday(order_date)), "
                           "MAX(julianday(ship_date) - julianday(order_date)) FROM orders").fetchone()
    chasm = db.execute("SELECT COUNT(*) FROM returns r JOIN order_lines l ON l.order_id = r.order_id").fetchone()[0]
    assert header_vs_lines > 0 and two_dates == (1.0, 7.0)
    assert chasm > db.execute("SELECT COUNT(*) FROM returns").fetchone()[0]


def test_gold_validation_contract_matches_hand_sql(results):
    assert all(q["contract_matches_gold"] for q in results["per_question"])


def test_contract_refuses_shipping_fees_by_category():
    assert compile_request(governed_catalog(), Request("shipping_fees", "category")) == REFUSAL
    assert compile_request(governed_catalog(), Request("shipping_fees", "region")) != REFUSAL


def test_contract_is_deterministic():
    cat = governed_catalog()
    for metric in ("revenue", "aov", "net_revenue", "sessions_per_buyer"):
        assert compile_request(cat, Request(metric, "region")) == compile_request(cat, Request(metric, "region"))


def test_type_checker_has_no_false_positives(results):
    h2 = results["h2"]
    assert h2["flagged_ill_typed"] > 0 and h2["false_positives"] == 0


def test_eie_basics():
    assert entropy({"a": 1, "b": 1, "c": 1, "d": 1}) == pytest.approx(2.0)
    assert entropy({"a": 5}) == 0.0


def test_interfaces_order_raw_catalog_contract(results):
    h1 = results["h1"]
    assert h1["raw"]["mean"] > h1["catalog"]["mean"] > 0 and h1["contract"] == 0.0
    assert all(q["eie_raw"] >= q["eie_catalog"] for q in results["per_question"])


def test_duplicate_catalog_exposes_near_duplicates():
    cat = duplicate_catalog()
    assert {"revenue", "revenue_incl_tax", "order_total", "active_customers_28d"} <= set(cat.measures)
    assert compile_request(cat, Request("order_total", "category")) == REFUSAL


def test_fingerprints_catch_meaning_changes_not_equivalent_refactors(db):
    muts = {m[0]: m for m in mutations(db)}
    base, _ = fingerprint(db, governed_catalog(), "revenue")
    assert fingerprint(db, muts["M1"][4], "revenue")[0] != base      # revenue includes tax
    assert fingerprint(db, muts["M8"][4], "revenue")[0] == base      # CASE instead of WHERE
    f6, s6 = fingerprint(db, muts["M6"][4], "revenue")               # rename: shape only
    assert f6 == base and s6 != fingerprint(db, governed_catalog(), "revenue")[1]


def test_count_star_is_refused_across_a_fan_out(db):
    cat = mutations(db)[8][4]
    assert compile_request(cat, Request("orders", "category")) == REFUSAL
    assert compile_request(cat, Request("orders", "region")) != REFUSAL
