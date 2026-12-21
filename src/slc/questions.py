"""Seventeen business questions: gold SQL, raw-schema interpretation axes and governed requests.

For each question the raw interface admits every combination of its axes.
Axis options are listed in "schema-literal" order: rank 0 is the most obvious
reading of the schema for a consumer with no business context. The governed
option of each axis is marked. Every raw candidate carries a logical plan
(measure grain, idempotence, entity path) that the grain type checker reads.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from itertools import product

from .contract import Request, safe

ST = {"all": "1=1", "not_cancelled": "o.status <> 'cancelled'", "completed": "o.status = 'completed'"}
DT = {"order": "o.order_date", "ship": "o.ship_date"}
REV = {"header": ("o.header_amount", "order"), "lines": ("l.line_amount", "line"),
       "header_ex_tax": ("(o.header_amount - o.tax)", "order")}
IN = "{d} >= :start AND {d} < :end"

AX_REV = ("rev", ["header", "lines", "header_ex_tax"], "lines")
AX_STATUS = ("status", ["all", "not_cancelled", "completed"], "not_cancelled")
AX_DATE = ("date", ["order", "ship"], "order")
AX_COUNT = ("count", ["count", "distinct"], "distinct")
AX_STRAT = ("strategy", ["single", "agg_join"], "agg_join")

Plan = list[tuple[str, bool, list[str]]]   # (grain, idempotent, entity path to each target)


def well_typed(plan: Plan) -> bool:
    return all(idem or all(safe(a, b) for a, b in zip(p, p[1:])) for _, idem, p in plan)


@dataclass
class Candidate:
    axes: dict[str, str]
    sql: str
    plan: Plan


@dataclass
class Question:
    qid: str
    text: str
    gold_sql: str | None                       # None: the correct answer is a refusal
    governed: Request
    catalog: list[str]                         # metric names a catalog consumer can pick, obvious first
    axes: list[tuple[str, list[str], str]]
    build: Callable[[dict[str, str]], tuple[str, Plan]]
    structural: tuple[str, ...] = ()           # names of structural axes
    candidates: list[Candidate] = field(default_factory=list)

    def enumerate(self) -> list[Candidate]:
        names = [a[0] for a in self.axes]
        self.candidates = []
        for combo in product(*[a[1] for a in self.axes]):
            ax = dict(zip(names, combo))
            sql, plan = self.build(ax)
            self.candidates.append(Candidate(ax, sql, plan))
        return self.candidates


# --- shared builders --------------------------------------------------------
def _from_for(grain: str, dim: str) -> tuple[str, list[str]]:
    """FROM clause for a revenue-like measure and the entity path to the dimension."""
    if grain == "line":
        f = "FROM order_lines l JOIN orders o ON l.order_id = o.order_id"
        if dim == "region":
            return f + " JOIN customers c ON o.customer_id = c.customer_id", ["line", "order", "customer"]
        if dim == "category":
            return f + " JOIN products p ON l.product_id = p.product_id", ["line", "product"]
        return f, ["line", "order"]
    f = "FROM orders o"
    if dim == "region":
        return f + " JOIN customers c ON o.customer_id = c.customer_id", ["order", "customer"]
    if dim == "category":
        return (f + " JOIN order_lines l ON l.order_id = o.order_id JOIN products p ON l.product_id = p.product_id",
                ["order", "line", "product"])
    return f, ["order"]


KEY = {"region": "c.region", "category": "p.category"}


def revenue(dim: str, ax: dict[str, str], extra_where: str = "", key: str | None = None) -> tuple[str, Plan]:
    expr, grain = REV[ax["rev"]]
    frm, p = _from_for(grain, dim)
    k = key or (f"substr({DT[ax['date']]}, 1, 7)" if dim == "month" else KEY.get(dim, "'all'"))
    where = f"{IN.format(d=DT[ax['date']])} AND {ST[ax['status']]}" + (f" AND {extra_where}" if extra_where else "")
    return f"SELECT {k} AS k, SUM({expr}) AS value {frm} WHERE {where} GROUP BY 1", [(grain, False, p)]


def q_rev(dim: str) -> Callable:
    return lambda ax: revenue(dim, ax)


# --- question-specific builders ----------------------------------------------
def q4_aov(ax):
    expr, grain = REV[ax["rev"]]
    frm, p = _from_for(grain, "region")
    cnt = "COUNT(DISTINCT o.order_id)" if ax["count"] == "distinct" else "COUNT(*)"
    cnt_path = ["order", "line"] if grain == "line" else ["order"]
    sql = (f"SELECT c.region AS k, 1.0 * SUM({expr}) / {cnt} AS value {frm} "
           f"WHERE {IN.format(d=DT[ax['date']])} AND {ST[ax['status']]} GROUP BY 1")
    return sql, [(grain, False, p), ("order", ax["count"] == "distinct", cnt_path)]


def q5_orders_by_category(ax):
    cnt = "COUNT(DISTINCT o.order_id)" if ax["count"] == "distinct" else "COUNT(*)"
    sql = (f"SELECT p.category AS k, {cnt} AS value FROM orders o JOIN order_lines l ON l.order_id = o.order_id "
           f"JOIN products p ON l.product_id = p.product_id WHERE {IN.format(d=DT[ax['date']])} AND {ST[ax['status']]} "
           "GROUP BY 1")
    return sql, [("order", ax["count"] == "distinct", ["order", "line", "product"])]


def q6_refunds_by_category(ax):
    if ax["source"] == "header_returned":
        d = DT["order"] if ax["date"] == "return" else DT["ship"]
        sql = ("SELECT p.category AS k, SUM(o.header_amount) AS value FROM orders o JOIN order_lines l "
               "ON l.order_id = o.order_id JOIN products p ON l.product_id = p.product_id "
               f"WHERE o.status = 'returned' AND {IN.format(d=d)} GROUP BY 1")
        return sql, [("order", False, ["order", "line", "product"])]
    d = "r.return_date" if ax["date"] == "return" else "o.order_date"
    if ax["path"] == "direct":
        sql = ("SELECT p.category AS k, SUM(r.refund_amount) AS value FROM returns r "
               "JOIN products p ON r.product_id = p.product_id JOIN orders o ON r.order_id = o.order_id "
               f"WHERE {IN.format(d=d)} GROUP BY 1")
        return sql, [("return", False, ["return", "product"])]
    sql = ("SELECT p.category AS k, SUM(r.refund_amount) AS value FROM returns r JOIN orders o ON r.order_id = o.order_id "
           "JOIN order_lines l ON l.order_id = o.order_id JOIN products p ON l.product_id = p.product_id "
           f"WHERE {IN.format(d=d)} GROUP BY 1")
    return sql, [("return", False, ["return", "order", "line", "product"])]


REFUNDS_BY_CAT = ("SELECT p.category AS k, SUM(r.refund_amount) AS value FROM returns r "
                  "JOIN products p ON r.product_id = p.product_id WHERE r.return_date >= :start AND r.return_date < :end "
                  "GROUP BY 1")


def q7_refund_rate(ax):
    expr, grain = REV[ax["rev"]]
    if ax["strategy"] == "agg_join":
        rev_sql, plan = revenue("category", {**ax, "date": "order"})
        sql = (f"WITH a AS ({REFUNDS_BY_CAT}), b AS ({rev_sql}) SELECT b.k AS k, 1.0 * a.value / b.value AS value "
               "FROM b LEFT JOIN a ON a.k = b.k")
        return sql, plan + [("return", False, ["return", "product"])]
    frm, p = _from_for(grain, "category")
    sql = (f"SELECT p.category AS k, 1.0 * SUM(r.refund_amount) / SUM({expr}) AS value {frm} "
           "LEFT JOIN returns r ON r.order_id = o.order_id "
           f"WHERE {IN.format(d='o.order_date')} AND {ST[ax['status']]} GROUP BY 1")
    return sql, [(grain, False, p + ["return"] if grain == "line" else ["order", "return"]),
                 ("return", False, ["return", "order", "line", "product"])]


def q8_active(ax):
    lo = {"30": "date(:end, '-30 days')", "28": "date(:end, '-28 days')", "month": "'2025-12-01'"}[ax["window"]]
    if ax["source"] == "sessions":
        cnt = "COUNT(DISTINCT s.customer_id)" if ax["count"] == "distinct" else "COUNT(*)"
        sql = (f"SELECT c.region AS k, {cnt} AS value FROM sessions s JOIN customers c ON s.customer_id = c.customer_id "
               f"WHERE s.session_date >= {lo} AND s.session_date < :end GROUP BY 1")
        return sql, [("session", ax["count"] == "distinct", ["session", "customer"])]
    cnt = "COUNT(DISTINCT o.customer_id)" if ax["count"] == "distinct" else "COUNT(*)"
    sql = (f"SELECT c.region AS k, {cnt} AS value FROM orders o JOIN customers c ON o.customer_id = c.customer_id "
           f"WHERE o.order_date >= {lo} AND o.order_date < :end AND {ST[ax['status']]} GROUP BY 1")
    return sql, [("order", ax["count"] == "distinct", ["order", "customer"])]


def q9_sessions_per_buyer(ax):
    cnt = "COUNT(DISTINCT o.customer_id)" if ax["count"] == "distinct" else "COUNT(o.customer_id)"
    if ax["strategy"] == "single":
        sql = ("SELECT c.region AS k, 1.0 * COUNT(s.session_id) / " + cnt + " AS value FROM orders o "
               "JOIN customers c ON o.customer_id = c.customer_id JOIN sessions s ON s.customer_id = c.customer_id "
               f"WHERE {IN.format(d='o.order_date')} AND {ST[ax['status']]} AND {IN.format(d='s.session_date')} "
               "GROUP BY 1")
        return sql, [("session", False, ["session", "customer", "order"]),
                     ("order", ax["count"] == "distinct", ["order", "customer", "session"])]
    buyers = (f"SELECT o.customer_id AS cid, COUNT(*) AS n FROM orders o WHERE {IN.format(d='o.order_date')} "
              f"AND {ST[ax['status']]} GROUP BY 1")
    num = ("SELECT c.region AS k, COUNT(*) AS v FROM sessions s JOIN customers c ON s.customer_id = c.customer_id "
           f"WHERE {IN.format(d='s.session_date')} AND s.customer_id IN (SELECT cid FROM buyers) GROUP BY 1")
    den_cnt = "COUNT(*)" if ax["count"] == "distinct" else "SUM(b.n)"
    den = (f"SELECT c.region AS k, {den_cnt} AS v FROM buyers b JOIN customers c ON c.customer_id = b.cid GROUP BY 1")
    sql = (f"WITH buyers AS ({buyers}), num AS ({num}), den AS ({den}) "
           "SELECT den.k AS k, 1.0 * num.v / den.v AS value FROM den LEFT JOIN num ON num.k = den.k")
    return sql, [("session", False, ["session", "customer"]),
                 ("order", ax["count"] == "distinct", ["order", "customer"])]


def q10_campaign_revenue(ax):
    expr, grain = REV[ax["rev"]]
    frm, p = _from_for(grain, "region")
    if ax["path"] == "join":
        sql = (f"SELECT c.region AS k, SUM({expr}) AS value {frm} JOIN customer_campaigns cc "
               f"ON cc.customer_id = c.customer_id WHERE {IN.format(d='o.order_date')} AND {ST[ax['status']]} GROUP BY 1")
        return sql, [(grain, False, p + ["bridge"])]
    sql = (f"SELECT c.region AS k, SUM({expr}) AS value {frm} WHERE {IN.format(d='o.order_date')} AND "
           f"{ST[ax['status']]} AND EXISTS (SELECT 1 FROM customer_campaigns cc WHERE cc.customer_id = c.customer_id) "
           "GROUP BY 1")
    return sql, [(grain, False, p)]


def q11_return_rate(ax):
    base = (f"FROM orders o JOIN customers c ON o.customer_id = c.customer_id "
            f"WHERE {IN.format(d='o.order_date')} AND {ST[ax['denominator']]}")
    if ax["numerator"] == "status":
        sql = f"SELECT c.region AS k, 1.0 * SUM(o.status = 'returned') / COUNT(*) AS value {base} GROUP BY 1"
        return sql, [("order", False, ["order", "customer"])]
    num = "COUNT(DISTINCT r.order_id)" if ax["numerator"] == "returns_distinct" else "COUNT(r.return_id)"
    sql = (f"WITH den AS (SELECT c.region AS k, COUNT(*) AS v {base} GROUP BY 1), "
           f"num AS (SELECT c.region AS k, {num} AS v FROM returns r JOIN orders o ON r.order_id = o.order_id "
           f"JOIN customers c ON o.customer_id = c.customer_id WHERE {IN.format(d='o.order_date')} "
           f"AND {ST[ax['denominator']]} GROUP BY 1) SELECT den.k AS k, 1.0 * num.v / den.v AS value "
           "FROM den LEFT JOIN num ON num.k = den.k")
    return sql, [("order", False, ["order", "customer"]), ("return", ax["numerator"] == "returns_distinct",
                                                           ["return", "order", "customer"])]


def q12_units(ax):
    m = "SUM(l.qty)" if ax["measure"] == "qty" else "COUNT(*)"
    sql = ("SELECT p.category AS k, " + m + " AS value FROM order_lines l JOIN orders o ON l.order_id = o.order_id "
           f"JOIN products p ON l.product_id = p.product_id WHERE {IN.format(d=DT[ax['date']])} AND "
           f"{ST[ax['status']]} GROUP BY 1")
    return sql, [("line", False, ["line", "product"])]


def q13_new_customers(ax):
    if ax["source"] == "signup":
        sql = ("SELECT substr(c.signup_date, 1, 7) AS k, COUNT(*) AS value FROM customers c "
               f"WHERE {IN.format(d='c.signup_date')} GROUP BY 1")
        return sql, [("customer", False, ["customer"])]
    cnt = "COUNT(DISTINCT f.cid)" if ax["count"] == "distinct" else "COUNT(*)"
    sql = (f"WITH f AS (SELECT o.customer_id AS cid, MIN(o.order_date) AS d FROM orders o WHERE {ST[ax['status']]} "
           f"GROUP BY 1) SELECT substr(f.d, 1, 7) AS k, {cnt} AS value FROM f WHERE {IN.format(d='f.d')} GROUP BY 1")
    return sql, [("customer", True, ["customer"])]


def q14_shipping_by_category(ax):
    d = DT[ax["date"]]
    if ax["method"] == "join":
        sql = ("SELECT p.category AS k, SUM(o.shipping_fee) AS value FROM orders o JOIN order_lines l "
               "ON l.order_id = o.order_id JOIN products p ON l.product_id = p.product_id "
               f"WHERE {IN.format(d=d)} AND {ST[ax['status']]} GROUP BY 1")
        return sql, [("order", False, ["order", "line", "product"])]
    sql = ("SELECT p.category AS k, SUM(o.shipping_fee * l.line_amount / o.subtotal) AS value FROM orders o "
           "JOIN order_lines l ON l.order_id = o.order_id JOIN products p ON l.product_id = p.product_id "
           f"WHERE {IN.format(d=d)} AND {ST[ax['status']]} GROUP BY 1")
    return sql, [("line", False, ["line", "product"])]   # allocated to line grain: well-typed, but no rule exists


def q15_rev_per_customer(ax):
    rev_sql, plan = revenue("region", {**ax, "date": "order"})
    if ax["denominator"] == "buyers":
        den = (f"SELECT c.region AS k, COUNT(DISTINCT o.customer_id) AS v FROM orders o JOIN customers c "
               f"ON o.customer_id = c.customer_id WHERE {IN.format(d='o.order_date')} AND {ST[ax['status']]} GROUP BY 1")
    else:
        den = "SELECT c.region AS k, COUNT(*) AS v FROM customers c GROUP BY 1"
    sql = (f"WITH a AS ({rev_sql}), b AS ({den}) SELECT b.k AS k, 1.0 * a.value / b.v AS value "
           "FROM b LEFT JOIN a ON a.k = b.k")
    return sql, plan + [("order", True, ["order", "customer"])]


def q16_conversion(ax):
    if ax["definition"] == "session":
        sql = ("SELECT c.region AS k, 1.0 * SUM(s.converted) / COUNT(*) AS value FROM sessions s JOIN customers c "
               f"ON s.customer_id = c.customer_id WHERE {IN.format(d='s.session_date')} GROUP BY 1")
        return sql, [("session", False, ["session", "customer"])]
    sql = ("WITH v AS (SELECT c.region AS k, COUNT(DISTINCT s.customer_id) AS n FROM sessions s JOIN customers c "
           f"ON s.customer_id = c.customer_id WHERE {IN.format(d='s.session_date')} GROUP BY 1), "
           "b AS (SELECT c.region AS k, COUNT(DISTINCT o.customer_id) AS n FROM orders o JOIN customers c "
           f"ON o.customer_id = c.customer_id WHERE {IN.format(d='o.order_date')} AND {ST[ax['status']]} GROUP BY 1) "
           "SELECT v.k AS k, 1.0 * b.n / v.n AS value FROM v LEFT JOIN b ON b.k = v.k")
    return sql, [("session", True, ["session", "customer"]), ("order", True, ["order", "customer"])]


def q17_net_revenue(ax):
    expr, grain = REV[ax["rev"]]
    rd = "r.return_date" if ax["refund_date"] == "return" else "o.order_date"
    if ax["strategy"] == "agg_join":
        rev_sql, plan = revenue("region", {**ax, "date": "order"})
        ref = ("SELECT c.region AS k, SUM(r.refund_amount) AS value FROM returns r JOIN orders o ON r.order_id = o.order_id "
               f"JOIN customers c ON o.customer_id = c.customer_id WHERE {IN.format(d=rd)} GROUP BY 1")
        sql = (f"WITH a AS ({rev_sql}), b AS ({ref}) SELECT a.k AS k, a.value - COALESCE(b.value, 0) AS value "
               "FROM a LEFT JOIN b ON b.k = a.k")
        return sql, plan + [("return", False, ["return", "order", "customer"])]
    frm, p = _from_for(grain, "region")
    sql = (f"SELECT c.region AS k, SUM({expr}) - COALESCE(SUM(r.refund_amount), 0) AS value {frm} "
           f"LEFT JOIN returns r ON r.order_id = o.order_id AND {IN.format(d=rd)} "
           f"WHERE {IN.format(d='o.order_date')} AND {ST[ax['status']]} GROUP BY 1")
    return sql, [(grain, False, p + ["return"] if grain == "line" else ["order", "return"]),
                 ("return", False, ["return", "order", "line"] if grain == "line" else ["return", "order"])]


# --- gold SQL, written by hand independently of the builders and the compiler --
G = "o.order_date >= :start AND o.order_date < :end AND o.status <> 'cancelled'"
GOLD_REV = ("SELECT {k} AS k, SUM(l.line_amount) AS value FROM order_lines l JOIN orders o ON o.order_id = l.order_id "
            "{j} WHERE " + G + " GROUP BY 1")
GOLD = {
    "Q1": GOLD_REV.format(k="c.region", j="JOIN customers c ON c.customer_id = o.customer_id"),
    "Q2": GOLD_REV.format(k="p.category", j="JOIN products p ON p.product_id = l.product_id"),
    "Q3": GOLD_REV.format(k="substr(o.order_date, 1, 7)", j=""),
    "Q4": ("WITH r AS (SELECT c.region AS k, SUM(l.line_amount) AS v FROM order_lines l JOIN orders o ON o.order_id = l.order_id "
           "JOIN customers c ON c.customer_id = o.customer_id WHERE " + G + " GROUP BY 1), "
           "n AS (SELECT c.region AS k, COUNT(*) AS v FROM orders o JOIN customers c ON c.customer_id = o.customer_id "
           "WHERE " + G + " GROUP BY 1) SELECT r.k, 1.0 * r.v / n.v FROM r JOIN n ON n.k = r.k"),
    "Q5": ("SELECT p.category, COUNT(DISTINCT o.order_id) FROM orders o JOIN order_lines l ON l.order_id = o.order_id "
           "JOIN products p ON p.product_id = l.product_id WHERE " + G + " GROUP BY 1"),
    "Q6": REFUNDS_BY_CAT,
    "Q7": ("WITH f AS (" + REFUNDS_BY_CAT + "), r AS (" + GOLD_REV.format(k="p.category", j="JOIN products p ON p.product_id = l.product_id")
           + ") SELECT r.k, 1.0 * f.value / r.value FROM r LEFT JOIN f ON f.k = r.k"),
    "Q8": ("SELECT c.region, COUNT(DISTINCT o.customer_id) FROM orders o JOIN customers c ON c.customer_id = o.customer_id "
           "WHERE o.order_date >= date(:end, '-30 days') AND o.order_date < :end AND o.status <> 'cancelled' GROUP BY 1"),
    "Q9": ("WITH b AS (SELECT DISTINCT o.customer_id AS cid FROM orders o WHERE " + G + "), "
           "s AS (SELECT c.region AS k, COUNT(*) AS v FROM sessions s JOIN customers c ON c.customer_id = s.customer_id "
           "WHERE s.session_date >= :start AND s.session_date < :end AND s.customer_id IN (SELECT cid FROM b) GROUP BY 1), "
           "n AS (SELECT c.region AS k, COUNT(*) AS v FROM b JOIN customers c ON c.customer_id = b.cid GROUP BY 1) "
           "SELECT n.k, 1.0 * s.v / n.v FROM n JOIN s ON s.k = n.k"),
    "Q10": ("SELECT c.region, SUM(l.line_amount) FROM order_lines l JOIN orders o ON o.order_id = l.order_id "
            "JOIN customers c ON c.customer_id = o.customer_id WHERE " + G + " AND c.customer_id IN "
            "(SELECT customer_id FROM customer_campaigns) GROUP BY 1"),
    "Q11": ("SELECT c.region, 1.0 * SUM(o.status = 'returned') / COUNT(*) FROM orders o JOIN customers c "
            "ON c.customer_id = o.customer_id WHERE " + G + " GROUP BY 1"),
    "Q12": ("SELECT p.category, SUM(l.qty) FROM order_lines l JOIN orders o ON o.order_id = l.order_id "
            "JOIN products p ON p.product_id = l.product_id WHERE " + G + " GROUP BY 1"),
    "Q13": ("SELECT substr(signup_date, 1, 7), COUNT(*) FROM customers WHERE signup_date >= :start "
            "AND signup_date < :end GROUP BY 1"),
    "Q14": None,
    "Q15": ("WITH r AS (SELECT c.region AS k, SUM(l.line_amount) AS v FROM order_lines l JOIN orders o ON o.order_id = l.order_id "
            "JOIN customers c ON c.customer_id = o.customer_id WHERE " + G + " GROUP BY 1), "
            "b AS (SELECT c.region AS k, COUNT(DISTINCT o.customer_id) AS v FROM orders o JOIN customers c "
            "ON c.customer_id = o.customer_id WHERE " + G + " GROUP BY 1) SELECT r.k, 1.0 * r.v / b.v FROM r JOIN b ON b.k = r.k"),
    "Q16": ("SELECT c.region, 1.0 * SUM(s.converted) / COUNT(*) FROM sessions s JOIN customers c "
            "ON c.customer_id = s.customer_id WHERE s.session_date >= :start AND s.session_date < :end GROUP BY 1"),
    "Q17": ("WITH r AS (SELECT c.region AS k, SUM(l.line_amount) AS v FROM order_lines l JOIN orders o ON o.order_id = l.order_id "
            "JOIN customers c ON c.customer_id = o.customer_id WHERE " + G + " GROUP BY 1), "
            "f AS (SELECT c.region AS k, SUM(r.refund_amount) AS v FROM returns r JOIN orders o ON o.order_id = r.order_id "
            "JOIN customers c ON c.customer_id = o.customer_id WHERE r.return_date >= :start AND r.return_date < :end "
            "GROUP BY 1) SELECT r.k, r.v - COALESCE(f.v, 0) FROM r LEFT JOIN f ON f.k = r.k"),
}

R = Request
REVC = ["revenue", "revenue_incl_tax", "order_total"]


def questions() -> list[Question]:
    Q = Question
    qs = [
        Q("Q1", "Revenue by region", GOLD["Q1"], R("revenue", "region"), REVC, [AX_REV, AX_STATUS, AX_DATE], q_rev("region")),
        Q("Q2", "Revenue by product category", GOLD["Q2"], R("revenue", "category"), REVC, [AX_REV, AX_STATUS, AX_DATE],
          q_rev("category")),
        Q("Q3", "Revenue by month", GOLD["Q3"], R("revenue", "month"), REVC, [AX_REV, AX_STATUS, AX_DATE], q_rev("month")),
        Q("Q4", "Average order value by region", GOLD["Q4"], R("aov", "region"), REVC,
          [AX_REV, AX_COUNT, AX_STATUS, AX_DATE], q4_aov, ("count",)),
        Q("Q5", "Orders by product category", GOLD["Q5"], R("orders", "category"), ["orders"],
          [AX_COUNT, AX_STATUS, AX_DATE], q5_orders_by_category, ("count",)),
        Q("Q6", "Refunds by product category", GOLD["Q6"], R("refunds", "category"), ["refunds"],
          [("source", ["refund", "header_returned"], "refund"), ("path", ["via_lines", "direct"], "direct"),
           ("date", ["return", "order"], "return")], q6_refunds_by_category, ("path",)),
        Q("Q7", "Refund rate by product category", GOLD["Q7"], R("refund_rate", "category"), REVC,
          [AX_REV, AX_STATUS, AX_STRAT], q7_refund_rate, ("strategy",)),
        Q("Q8", "Active customers by region (last 30 days of 2025)", GOLD["Q8"],
          R("active_customers_30d", "region"), ["active_customers_30d", "active_customers_28d"],
          [("source", ["orders", "sessions"], "orders"), ("window", ["month", "30", "28"], "30"), AX_COUNT, AX_STATUS],
          q8_active, ("count",)),
        Q("Q9", "Sessions per buyer by region", GOLD["Q9"], R("sessions_per_buyer", "region"), ["sessions_per_buyer"],
          [AX_STRAT, AX_COUNT, AX_STATUS], q9_sessions_per_buyer, ("strategy", "count")),
        Q("Q10", "Revenue from campaign-reached customers by region", GOLD["Q10"],
          R("revenue", "region", filters=("reached_by_campaign",)), REVC,
          [("path", ["join", "semi"], "semi"), AX_REV, AX_STATUS], q10_campaign_revenue, ("path",)),
        Q("Q11", "Return rate by region", GOLD["Q11"], R("return_rate", "region"), ["return_rate"],
          [("numerator", ["returns_rows", "returns_distinct", "status"], "status"),
           ("denominator", ["all", "not_cancelled", "completed"], "not_cancelled")], q11_return_rate),
        Q("Q12", "Units sold by product category", GOLD["Q12"], R("units", "category"), ["units"],
          [("measure", ["rows", "qty"], "qty"), AX_STATUS, AX_DATE], q12_units),
        Q("Q13", "New customers by month", GOLD["Q13"], R("new_customers", "month"), ["new_customers"],
          [("source", ["signup", "first_order"], "signup"), ("status", ["all", "not_cancelled"], "not_cancelled"),
           AX_COUNT], q13_new_customers, ("count",)),
        Q("Q14", "Shipping fees by product category", None, R("shipping_fees", "category"), ["shipping_fees"],
          [("method", ["join", "prorata"], None), AX_STATUS, AX_DATE], q14_shipping_by_category),
        Q("Q15", "Revenue per customer by region", GOLD["Q15"], R("revenue_per_customer", "region"), REVC,
          [AX_REV, ("denominator", ["all_customers", "buyers"], "buyers"), AX_STATUS], q15_rev_per_customer),
        Q("Q16", "Conversion rate by region", GOLD["Q16"], R("conversion_rate", "region"), ["conversion_rate"],
          [("definition", ["session", "buyer"], "session"), AX_STATUS], q16_conversion),
        Q("Q17", "Net revenue by region", GOLD["Q17"], R("net_revenue", "region"), REVC,
          [AX_REV, AX_STATUS, AX_STRAT, ("refund_date", ["return", "order"], "return")], q17_net_revenue, ("strategy",)),
    ]
    for q in qs:
        q.enumerate()
    return qs
