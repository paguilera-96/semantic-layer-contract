"""Run H1 to H4 on the seeded warehouse and write results/*.json."""

from __future__ import annotations

import json
import platform
import sqlite3
from pathlib import Path

from .experiment import experiment
from .latency import latency
from .versioning import versioning
from .warehouse import SEED, build, counts


def main(out: str = "results") -> None:
    db = build()
    Path(out).mkdir(exist_ok=True)
    env = {"python": platform.python_version(), "sqlite": sqlite3.sqlite_version, "seed": SEED}
    amb = experiment(db)
    amb["warehouse"], amb["environment"] = counts(db), env
    Path(out, "results_ambiguity.json").write_text(json.dumps(amb, indent=1, default=str))
    ver = versioning(db)
    Path(out, "results_versioning.json").write_text(json.dumps(ver, indent=1))
    lat = latency(db)
    lat["environment"] = env
    Path(out, "results_latency.json").write_text(json.dumps(lat, indent=1))
    print(json.dumps({"warehouse": amb["warehouse"], "h1": amb["h1"], "h2": amb["h2"],
                      "h3": {k: v for k, v in lat.items() if k != "per_question"},
                      "h4": {k: v for k, v in ver.items() if k != "mutations"}}, indent=1, default=str))
    for r in ver["mutations"]:
        print(r)


if __name__ == "__main__":
    main()
