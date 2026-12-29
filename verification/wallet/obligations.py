"""Emit replayable SMT queries and positive premise witnesses for a model."""

import json
import os
from pathlib import Path

import z3 as z


out = None
rules = []
SCALAR_SORTS = {z.Z3_BOOL_SORT, z.Z3_INT_SORT, z.Z3_REAL_SORT, z.Z3_BV_SORT}


def _write_reach_query(solver, directory, name, model):
    bindings = [
        declaration() == model[declaration]
        for declaration in model.decls()
        if declaration.arity() == 0 and declaration.range().kind() in SCALAR_SORTS
    ]
    assert bindings and all(z.is_true(model.eval(binding)) for binding in bindings), name
    solver.push()
    try:
        solver.add(*bindings)
        query = solver.to_smt2()
        (directory / "reach" / f"{name}.smt2").write_text(f"; reach {name}\n(set-logic ALL)\n" + query)
    finally:
        solver.pop()


def obligation(name, guard, post, witness):
    global out
    if out is None:
        out = Path(os.environ["RESULT_DIR"])
        out.mkdir(mode=0o700, parents=True, exist_ok=False)
        (out / "reach").mkdir(mode=0o700)
        print("Z3", z.get_version_string(), flush=True)

    assert not any(rule["rule"] == name for rule in rules), name
    solver = z.Solver()
    solver.set(timeout=15000)
    solver.add(guard)
    guard_assertions = tuple(solver.assertions())
    solver.push()
    solver.add(witness)
    reach = solver.check()
    if reach == z.sat:
        model = solver.model()
        _write_reach_query(solver, out, name, model)
        (out / f"{name}.witness").write_text(str(model) + "\n")
    solver.pop()
    actual_guard = tuple(solver.assertions())
    assert solver.num_scopes() == 0 and len(actual_guard) == len(guard_assertions)
    assert all(actual.eq(expected) for actual, expected in zip(actual_guard, guard_assertions)), name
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
