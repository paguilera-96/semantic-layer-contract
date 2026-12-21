"""Synthetic retail warehouse with three planted traps (seed 20261218).

Traps: (1) orders carry a header amount (with tax, shipping and discount) and
lines carry line amounts; (2) every order has two date roles, order and ship
date, 1 to 7 days apart; (3) order lines and returns are sibling facts under
orders (a chasm). A customer-campaign bridge adds a many-to-many path.
"""

from __future__ import annotations

import sqlite3
from datetime import date, timedelta

import numpy as np

SEED = 20261218
REGIONS = ["Central", "East", "North", "South", "West"]
CATEGORIES = ["Apparel", "Beauty", "Books", "Electronics", "Garden", "Home", "Sports", "Toys"]
START = date(2024, 1, 1)
DAYS = 731  # 2024-01-01 .. 2025-12-31
TEST_ACCOUNTS = 5

SCHEMA = """
CREATE TABLE customers(customer_id INTEGER PRIMARY KEY, region TEXT, signup_date TEXT, is_test INTEGER);
CREATE TABLE products(product_id INTEGER PRIMARY KEY, category TEXT, list_price REAL);
CREATE TABLE orders(order_id INTEGER PRIMARY KEY, customer_id INTEGER, order_date TEXT, ship_date TEXT,
  status TEXT, subtotal REAL, tax REAL, shipping_fee REAL, discount REAL, header_amount REAL);
CREATE TABLE order_lines(line_id INTEGER PRIMARY KEY, order_id INTEGER, product_id INTEGER, qty INTEGER,
  unit_price REAL, line_amount REAL);
CREATE TABLE returns(return_id INTEGER PRIMARY KEY, order_id INTEGER, product_id INTEGER, return_date TEXT,
  refund_amount REAL);
CREATE TABLE sessions(session_id INTEGER PRIMARY KEY, customer_id INTEGER, session_date TEXT, converted INTEGER);
CREATE TABLE customer_campaigns(customer_id INTEGER, campaign_id INTEGER);
"""
INDEXES = """
CREATE INDEX ix_ol_order ON order_lines(order_id); CREATE INDEX ix_ol_product ON order_lines(product_id);
CREATE INDEX ix_o_cust ON orders(customer_id); CREATE INDEX ix_r_order ON returns(order_id);
CREATE INDEX ix_s_cust ON sessions(customer_id); CREATE INDEX ix_cc_cust ON customer_campaigns(customer_id);
"""


def _d(i: int) -> str:
    return (START + timedelta(days=int(i))).isoformat()


def build(path: str = ":memory:", n_customers: int = 20_000, n_products: int = 400,
          n_orders: int = 120_000, n_sessions: int = 400_000, seed: int = SEED) -> sqlite3.Connection:
    rng = np.random.default_rng(seed)
    db = sqlite3.connect(path)
    db.executescript(SCHEMA)

    cust_region = rng.choice(len(REGIONS), n_customers, p=[0.18, 0.22, 0.17, 0.25, 0.18])
    signup = rng.integers(-365, DAYS - 30, n_customers)
    is_test = np.zeros(n_customers, int)
    is_test[rng.choice(n_customers, TEST_ACCOUNTS, replace=False)] = 1
    db.executemany("INSERT INTO customers VALUES(?,?,?,?)",
                   [(i + 1, REGIONS[cust_region[i]], _d(signup[i]), int(is_test[i])) for i in range(n_customers)])

    prod_cat = rng.choice(len(CATEGORIES), n_products)
    price = np.round(rng.lognormal(3.2, 0.7, n_products), 2)
    db.executemany("INSERT INTO products VALUES(?,?,?)",
                   [(i + 1, CATEGORIES[prod_cat[i]], float(price[i])) for i in range(n_products)])

    # Test accounts buy a little more than average: excluding them is a real but subtle change.
    weights = np.where(is_test == 1, 2.0, rng.gamma(1.2, 1.0, n_customers))
    order_cust = rng.choice(n_customers, n_orders, p=weights / weights.sum()) + 1
    order_day = rng.integers(0, DAYS, n_orders)
    ship_day = order_day + rng.integers(1, 8, n_orders)
    status = rng.choice(["completed", "cancelled", "returned"], n_orders, p=[0.85, 0.07, 0.08])

    n_lines = rng.poisson(1.8, n_orders) + 1
    line_order = np.repeat(np.arange(n_orders), n_lines)
    line_prod = rng.integers(0, n_products, line_order.size)
    qty = rng.integers(1, 4, line_order.size)
    unit = np.round(price[line_prod] * rng.uniform(0.9, 1.0, line_order.size), 2)
    amount = np.round(qty * unit, 2)
    subtotal = np.round(np.bincount(line_order, weights=amount, minlength=n_orders), 2)
    tax = np.round(subtotal * 0.081, 2)
    shipping = np.where(subtotal >= 100, 0.0, 7.9)
    discount = np.where(rng.random(n_orders) < 0.15, np.round(subtotal * 0.1, 2), 0.0)
    header = np.round(subtotal + tax + shipping - discount, 2)
    db.executemany("INSERT INTO orders VALUES(?,?,?,?,?,?,?,?,?,?)",
                   [(i + 1, int(order_cust[i]), _d(order_day[i]), _d(ship_day[i]), str(status[i]),
                     float(subtotal[i]), float(tax[i]), float(shipping[i]), float(discount[i]), float(header[i]))
                    for i in range(n_orders)])
    db.executemany("INSERT INTO order_lines VALUES(?,?,?,?,?,?)",
                   [(k + 1, int(line_order[k]) + 1, int(line_prod[k]) + 1, int(qty[k]), float(unit[k]),
                     float(amount[k])) for k in range(line_order.size)])

    rets, rid = [], 0
    for k in np.flatnonzero(status[line_order] == "returned"):
        if rng.random() < 0.5:
            rid += 1
            o = line_order[k]
            rets.append((rid, int(o) + 1, int(line_prod[k]) + 1, _d(ship_day[o] + rng.integers(3, 30)),
                         float(amount[k])))
    db.executemany("INSERT INTO returns VALUES(?,?,?,?,?)", rets)

    s_cust = rng.choice(n_customers, n_sessions, p=weights / weights.sum()) + 1
    s_day = rng.integers(0, DAYS, n_sessions)
    conv = (rng.random(n_sessions) < 0.06).astype(int)
    db.executemany("INSERT INTO sessions VALUES(?,?,?,?)",
                   [(i + 1, int(s_cust[i]), _d(s_day[i]), int(conv[i])) for i in range(n_sessions)])

    reached = rng.choice(n_customers, int(0.365 * n_customers), replace=False) + 1
    bridge = [(int(c), int(k)) for c in reached for k in rng.choice(6, rng.integers(1, 3), replace=False)]
    db.executemany("INSERT INTO customer_campaigns VALUES(?,?)", bridge)
    db.executescript(INDEXES)
    db.commit()
    return db


def counts(db: sqlite3.Connection) -> dict[str, int]:
    tabs = ["customers", "products", "orders", "order_lines", "returns", "sessions", "customer_campaigns"]
    return {t: db.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in tabs}
