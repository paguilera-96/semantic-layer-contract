"""The computation contract: C_v(m, D, F) -> SQL or a refusal (⊥).

Grain typing: every measure has a grain (the entity its rows represent) and
every join edge a cardinality. A request is well-typed when each path from a
non-idempotent measure's grain to a referenced dimension or filter crosses
only many-to-one edges. Ill-typed requests are refused, never guessed.
Composite metrics are compiled aggregate-then-join, so chasm traps cannot occur.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field, replace

REFUSAL = "⊥"

# entity -> (table, alias)
TABLES = {"line": ("order_lines", "l"), "order": ("orders", "o"), "product": ("products", "p"),
          "customer": ("customers", "c"), "return": ("returns", "r"), "session": ("sessions", "s"),
          "bridge": ("customer_campaigns", "cc")}
# many-to-one edges: child -> parent, with the join condition
N1 = {("line", "order"): "l.order_id = o.order_id", ("line", "product"): "l.product_id = p.product_id",
      ("order", "customer"): "o.customer_id = c.customer_id", ("return", "order"): "r.order_id = o.order_id",
      ("return", "product"): "r.product_id = p.product_id", ("session", "customer"): "s.customer_id = c.customer_id",
      ("bridge", "customer"): "cc.customer_id = c.customer_id"}
DIMENSIONS = {"region": ("customer", "c.region"), "category": ("product", "p.category"), "month": (None, None),
              "overall": (None, "'all'")}


def safe(a: str, b: str) -> bool:
    return (a, b) in N1


def path(src: str, dst: str, allow_fanout: bool) -> list[str] | None:
    """Shortest entity path; only many-to-one steps unless fan-out is allowed."""
    adj: dict[str, set[str]] = {}
    for a, b in N1:
        adj.setdefault(a, set()).add(b)
        if allow_fanout:
            adj.setdefault(b, set()).add(a)
    seen, q = {src: [src]}, deque([src])
    while q:
        u = q.popleft()
        if u == dst:
            return seen[u]
        for v in sorted(adj.get(u, ())):
            if v not in seen:
                seen[v] = seen[u] + [v]
                q.append(v)
    return None


def joins(p: list[str]) -> str:
    out = []
    for a, b in zip(p, p[1:]):
        cond = N1.get((a, b)) or N1[(b, a)]
        out.append(f"JOIN {TABLES[b][0]} {TABLES[b][1]} ON {cond}")
    return " ".join(out)


@dataclass(frozen=True)
class Measure:
    name: str
    grain: str
    expr: str
    date_col: str
    filters: tuple[str, ...] = ()       # (entity, sql) pairs flattened as "entity|sql"
    idempotent: bool = False
    additive: bool = True
    alias: str = "value"
    rounding: int | None = None
    window_days: int | None = None     # trailing window ending at the request's end


@dataclass(frozen=True)
class Composite:
    name: str
    op: str                              # "/" or "-"
    left: str
    right: str
    alias: str = "value"
    left_filters: tuple[str, ...] = ()   # extra named filters applied to the left side only


@dataclass(frozen=True)
class Request:
    metric: str
    dim: str = "overall"
    start: str = "2025-01-01"
    end: str = "2026-01-01"             # exclusive
    filters: tuple[str, ...] = ()       # named filters, see FILTERS


# Named request filters: entity they live on, and an SQL predicate on that entity.
FILTERS = {
    "reached_by_campaign": ("customer", "EXISTS (SELECT 1 FROM customer_campaigns cc WHERE cc.customer_id = c.customer_id)"),
    "buyer_in_period": ("customer", "EXISTS (SELECT 1 FROM orders ob WHERE ob.customer_id = c.customer_id "
                                    "AND ob.status <> 'cancelled' AND ob.order_date >= :start AND ob.order_date < :end)"),
    "not_test": ("customer", "c.is_test = 0"),
}


@dataclass
class Catalog:
    measures: dict[str, Measure] = field(default_factory=dict)
    composites: dict[str, Composite] = field(default_factory=dict)
    version: str = "1.0.0"

    def with_measure(self, m: Measure) -> Catalog:
        return Catalog({**self.measures, m.name: m}, dict(self.composites), self.version)


def _filters(m: Measure) -> list[tuple[str, str]]:
    return [tuple(f.split("|", 1)) for f in m.filters]  # type: ignore[misc]


def type_check(m: Measure, req: Request) -> str | None:
    """Return None if well-typed, else the reason for refusal."""
    targets = []
    dent, _ = DIMENSIONS[req.dim]
    if dent:
        targets.append(dent)
    targets += [e for e, _ in _filters(m)] + [FILTERS[f][0] for f in req.filters]
    for t in targets:
        if t == m.grain or path(m.grain, t, allow_fanout=False):
            continue
        if not m.idempotent:
            return f"{m.name} at {m.grain} grain cannot reach {t} without a fan-out"
        if path(m.grain, t, allow_fanout=True) is None:
            return f"no path from {m.grain} to {t}"
    return None


def compile_measure(m: Measure, req: Request) -> str:
    dent, dexpr = DIMENSIONS[req.dim]
    if req.dim == "month":
        dexpr = f"substr({m.date_col}, 1, 7)"
    needed = {m.grain, m.date_col.split(".")[0] and _entity_of(m.date_col)}
    if dent:
        needed.add(dent)
    needed |= {e for e, _ in _filters(m)} | {FILTERS[f][0] for f in req.filters}
    joined, sql_joins = {m.grain}, []
    for t in sorted(needed - {m.grain}):
        p = path(m.grain, t, allow_fanout=False) or path(m.grain, t, allow_fanout=True)
        for a, b in zip(p, p[1:]):
            if b not in joined:
                sql_joins.append(joins([a, b]))
                joined.add(b)
    lo = f"date(:end, '-{m.window_days} days')" if m.window_days else ":start"
    where = [f"{m.date_col} >= {lo}", f"{m.date_col} < :end"] + [s for _, s in _filters(m)]
    where += [FILTERS[f][1] for f in req.filters]
    table, alias = TABLES[m.grain]
    if m.rounding == 0:
        val = f"CAST(ROUND({m.expr}) AS INTEGER)"
    elif m.rounding is not None:
        val = f"ROUND({m.expr}, {m.rounding})"
    else:
        val = m.expr
    return (f"SELECT {dexpr} AS k, {val} AS {m.alias} FROM {table} {alias} {' '.join(sql_joins)} "
            f"WHERE {' AND '.join(where)} GROUP BY 1")


def _entity_of(col: str) -> str:
    alias = col.split(".")[0]
    return next(e for e, (_, a) in TABLES.items() if a == alias)


def compile_request(cat: Catalog, req: Request) -> str:
    """Deterministic SQL for a request, or the refusal symbol."""
    if req.metric in cat.measures:
        m = cat.measures[req.metric]
        if type_check(m, req):
            return REFUSAL
        return compile_measure(m, req)
    c = cat.composites[req.metric]
    left = compile_request(cat, replace(req, metric=c.left, filters=req.filters + c.left_filters))
    right = compile_request(cat, replace(req, metric=c.right))
    if REFUSAL in (left, right):
        return REFUSAL
    expr = "1.0 * a.value / NULLIF(b.value, 0)" if c.op == "/" else "COALESCE(a.value, 0) - COALESCE(b.value, 0)"
    keys = "SELECT k FROM a UNION SELECT k FROM b"
    return (f"WITH a AS ({left}), b AS ({right}), keys AS ({keys}) "
            f"SELECT keys.k AS k, {expr} AS {c.alias} FROM keys LEFT JOIN a ON a.k = keys.k "
            f"LEFT JOIN b ON b.k = keys.k")


NOT_CANCELLED = "order|o.status <> 'cancelled'"


def governed_catalog() -> Catalog:
    M = Measure
    ms = [
        M("revenue", "line", "SUM(l.line_amount)", "o.order_date", (NOT_CANCELLED,)),
        M("refunds", "return", "SUM(r.refund_amount)", "r.return_date"),
        M("orders", "order", "COUNT(DISTINCT o.order_id)", "o.order_date", (NOT_CANCELLED,), idempotent=True,
          additive=False),
        M("returned_orders", "order", "SUM(o.status = 'returned')", "o.order_date", (NOT_CANCELLED,)),
        M("units", "line", "SUM(l.qty)", "o.order_date", (NOT_CANCELLED,)),
        M("shipping_fees", "order", "SUM(o.shipping_fee)", "o.order_date", (NOT_CANCELLED,)),
        M("sessions", "session", "COUNT(*)", "s.session_date"),
        M("converted_sessions", "session", "SUM(s.converted)", "s.session_date"),
        M("buyers", "order", "COUNT(DISTINCT o.customer_id)", "o.order_date", (NOT_CANCELLED,), idempotent=True,
          additive=False),
        M("new_customers", "customer", "COUNT(*)", "c.signup_date"),
        M("active_customers_30d", "order", "COUNT(DISTINCT o.customer_id)", "o.order_date", (NOT_CANCELLED,),
          idempotent=True, additive=False, window_days=30),
    ]
    cs = [Composite("aov", "/", "revenue", "orders"), Composite("refund_rate", "/", "refunds", "revenue"),
          Composite("return_rate", "/", "returned_orders", "orders"),
          Composite("revenue_per_customer", "/", "revenue", "buyers"),
          Composite("conversion_rate", "/", "converted_sessions", "sessions"),
          Composite("net_revenue", "-", "revenue", "refunds"),
          Composite("sessions_per_buyer", "/", "sessions", "buyers", left_filters=("buyer_in_period",))]
    return Catalog({m.name: m for m in ms}, {c.name: c for c in cs})


def duplicate_catalog() -> Catalog:
    """SL-catalog: the governed layer plus near-duplicates, as many deployments expose."""
    cat = governed_catalog()
    extra = [Measure("revenue_incl_tax", "order", "SUM(o.subtotal + o.tax)", "o.order_date", (NOT_CANCELLED,)),
             Measure("order_total", "order", "SUM(o.header_amount)", "o.order_date", (NOT_CANCELLED,)),
             Measure("active_customers_28d", "order", "COUNT(DISTINCT o.customer_id)", "o.order_date",
                     (NOT_CANCELLED,), idempotent=True, additive=False, window_days=28)]
    for m in extra:
        cat = cat.with_measure(m)
    return cat
