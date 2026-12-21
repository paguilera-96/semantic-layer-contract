# semantic-layer-contract

Companion code for **“The Semantic Layer as a Computation Contract: Grain Typing, Executed Interpretation
Entropy, and Metric Versioning across BI, Analysts, and Text-to-SQL”** (Pablo Aguilera Aguilar, 2026).

A semantic layer earns its place when it works as a **computation contract**: a function from a typed request
(metrics, dimensions, filters) to exactly one deterministic SQL statement, or to an explicit refusal `⊥`.
This repository implements the contract, a grain type checker, **Executed Interpretation Entropy (EIE)**, and
semantic versioning by result fingerprints, and runs the four experiments of the paper.

> Code written in 2026; results below are compared with the published figures. The paper does not list every interpretation axis of every
> question, so absolute values differ; the [reproducibility report](#reproducibility-report) shows where.

## Contents

| Module | What it does |
|---|---|
| `warehouse.py` | Seven-table retail warehouse, seed 20261218, with three planted traps: header vs line amounts, two date roles, and lines and returns as sibling facts (a chasm) |
| `contract.py` | Measures with grain, idempotence and additivity; many-to-one join graph; type checker; deterministic compiler (aggregate-then-join for composites); `⊥` for ill-typed requests |
| `questions.py` | 17 business questions: hand-written gold SQL, raw-schema interpretation axes (definitional and structural) and governed requests |
| `experiment.py` | H1 and H2: executes every candidate, clusters equal results (6 significant digits), EIE, consumer priors, type-checker confusion and error sizes |
| `latency.py` | H3: compile time, contract SQL vs hand-written SQL, chasm strategies, additive daily rollup |
| `versioning.py` | H4: 12 mutations of 5 governed metrics, 64 probes each, shape check vs fingerprint, detection curve |

## Quickstart

```bash
pip install -e ".[dev]"
make test        # 10 tests on a small warehouse, about 3 s
make reproduce   # full experiment, about 4 minutes on 2 vCPUs; writes results/*.json
```

```python
from slc.contract import Request, compile_request, governed_catalog
cat = governed_catalog()
compile_request(cat, Request("revenue", "region"))          # one deterministic SQL statement
compile_request(cat, Request("shipping_fees", "category"))  # '⊥': no allocation rule exists
```

## Reproducibility report

Environment: Python 3.13, SQLite 3.53.1, NumPy 2.5, SciPy 1.18, 2 vCPUs, December 2026.
Raw results: `results/results_ambiguity.json`, `results_latency.json`, `results_versioning.json`.

**Warehouse**

| | Paper | This repo |
|---|---|---|
| Customers / products / orders / sessions | 20,000 / 400 / 120,000 / 400,000 | same |
| Order lines | 335,790 | 335,267 |
| Returns | 13,572 | 13,418 |
| Customer-campaign bridge | 10,998 | 10,969 |

**H1: ambiguity by interface (supported)**

| | Paper | This repo |
|---|---|---|
| Raw candidates executed | 508 | 295 |
| Mean EIE, RAW (95% CI) | 3.56 bits (3.22–3.88) | **3.61 bits** (3.14–4.03) |
| Mean EIE, SL-catalog | 0.90 bits (0.52–1.27) | **0.73 bits** (0.39–1.08) |
| Mean EIE, SL-contract | 0 | **0** |
| Distinct answers per question, RAW | 15.1 (6 to 37) | 14.9 (3 to 33) |
| EIE fell RAW → catalog | 17 of 17, p = 2.5e-4 | 17 of 17, p = 1.4e-4 |
| EIE fell catalog → contract | 10 of 17, p = 0.0023 | 9 of 17, p = 0.0029 |
| Definitional-only / structural-only bits | 3.12 / 0.59 | 3.20 / 0.59 |
| Questions where structure matters | 7 of 17 | 9 of 17 |
| Gold validation (contract = hand SQL) | 17 of 17 | 17 of 17 |

| Interface, prior | Paper P(correct) / silent error | This repo |
|---|---|---|
| RAW, schema-literal | 4.4% / 89.8% | 11.6% / 88.4% |
| RAW, expert | 53.1% / 42.6% | 50.5% / 49.5% |
| SL-catalog, schema-literal | 79.3% / 18.9% | 81.4% / 14.4% |
| SL-catalog, expert | 88.2% / 10.0% | 89.4% / 8.2% |
| SL-contract, any | 100% / 0% | 100% / 0% |

**H2: grain errors are rare, large and statically detectable (supported)**

| | Paper | This repo |
|---|---|---|
| Candidates checked | 254 single-query | 295 (all) |
| Wrong answers | 241 | 274 |
| Flagged ill-typed before execution | 90 | 84 |
| False positives | 0 | **0** |
| Share of wrong answers caught | 37% | 31% |
| Median relative error, ill-typed (p90) | 92% (296%) | 64% (298%) |
| Median relative error, well-typed wrong | 7.6% | 8.2% |

**H3: latency (supported, with smaller speed-ups)**

| | Paper | This repo |
|---|---|---|
| Compile time per request, median (max) | 11 µs (18 µs) | 12.7 µs (89 µs) |
| Contract SQL vs hand-written, median (range) | 1.00× (0.47–1.98) | 1.00× (0.79–1.98) |
| Chasm question: single join vs aggregate-then-join | 1,806 vs 199 ms, 9× | 1,768 vs 394 ms, 4.5× |
| Additive questions served from a daily rollup | 46× to 91× (59,663 rows) | 22× to 27× (29,233 rows), 4 questions |
| Most obvious raw query faster than governed | 13 of 16 | 12 of 16 |

**H4: versioning (supported)**

| | Paper | This repo |
|---|---|---|
| Breaking changes caught by shape checks | 2 of 11 | **2 of 11** |
| Caught by result fingerprints | 10 of 11 | **10 of 11** |
| Caught by the union | 11 of 11 | **11 of 11** |
| False alarm on the equivalent refactor (M8) | none | **none** |
| M9 (COUNT(*) vs COUNT DISTINCT): probes changed | 25% | **25%** |
| M11 / M12 (exclude 5 / 1 test accounts): probes changed | 81% / 44% | 87.5% / 87.5% |
| Detection with 8 random probes, M9 / M12 | 91.6% / 99.4% | 91.8% / 100% |

**Not reproduced or not measured**

- The candidate space differs (295 vs 508): the paper does not list every axis per question. EIE levels move with
  the enumeration, as the paper's own validity section warns; the paired comparison between interfaces holds.
- Context size (218 tokens of DDL vs 433 of catalog) was not re-measured.
- Rollup speed-ups and the chasm speed-up are smaller here; absolute latencies depend on the data layout.
- Test accounts in this warehouse appear in more probe slices than in the paper, so M11 and M12 change more probes.

## License

MIT.
