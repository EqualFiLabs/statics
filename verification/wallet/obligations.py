"""Emit replayable SMT queries and positive premise witnesses for a model."""

import json
import os
from pathlib import Path

import z3 as z


out = None
rules = []


def obligation(name, guard, post, witness):
    global out
    if out is None:
        out = Path(os.environ["RESULT_DIR"])
        out.mkdir(mode=0o700, parents=True, exist_ok=False)
        print("Z3", z.get_version_string(), flush=True)

    assert not any(rule["rule"] == name for rule in rules), name
    solver = z.Solver()
    solver.set(timeout=15000)
    solver.add(guard)
    solver.push()
    solver.add(witness)
    reach = solver.check()
    if reach == z.sat:
        model = str(solver.model()).strip()
        assert model, f"Empty witness for {name}"
        (out / f"{name}.witness").write_text(model + "\n")
    solver.pop()
    solver.add(z.Not(post))
    (out / f"{name}.smt2").write_text("(set-logic ALL)\n" + solver.to_smt2())
    negated = solver.check()
    if negated == z.sat:
        (out / f"{name}.failure").write_text(str(solver.model()) + "\n")

    rules.append({"rule": name, "reach": str(reach), "negated": str(negated)})
    (out / "rules.json").write_text(json.dumps(rules, indent=2) + "\n")
    print(name, reach, negated, flush=True)


def finish():
    assert rules, "No proof obligations"
    failed = [rule for rule in rules if rule["reach"] != "sat" or rule["negated"] != "unsat"]
    assert not failed, failed
    print(len(rules), "nonvacuous obligations proved", flush=True)
