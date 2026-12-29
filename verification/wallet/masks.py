"""Finite mask checks and SMT obligations for the batch claim's abstract transaction."""

import json
import os
from itertools import combinations
from pathlib import Path

import z3 as z


MAX_POSITIONS = 17  # One BasketToken and at most 16 constituents.
MASK_WIDTH = 32
FULL_LIMIT = 2**MAX_POSITIONS


def check_encoding():
    # Enumerate subsets by cardinality, independently of the ABI word. Compare
    # their members with the positional scan and require every valid word once.
    counts = [0] * MAX_POSITIONS
    seen = set()
    positions = range(MAX_POSITIONS)
    for cardinality in range(1, MAX_POSITIONS + 1):
        for subset in combinations(positions, cardinality):
            word = sum(2**i for i in subset)
            assert 0 < word < FULL_LIMIT and word not in seen
            seen.add(word)
            assert tuple(i for i in positions if word & (1 << i)) == subset
            counts[subset[-1]] += 1
    assert counts == [2**index for index in range(MAX_POSITIONS)]
    return len(seen)


def prove(out):
    rules = []

    def obligation(name, premise, post, witness=True):
        solver = z.Solver()
        solver.set(timeout=15000)
        solver.add(premise)
        solver.push()
        solver.add(witness)
        reachable = solver.check()
        if reachable == z.sat:
            (out / (name + ".witness")).write_text(str(solver.model()) + "\n")
        solver.pop()
        solver.add(z.Not(post))
        (out / (name + ".smt2")).write_text("(set-logic ALL)\n" + solver.to_smt2())
        negated = solver.check()
        if negated == z.sat:
            (out / (name + ".failure")).write_text(str(solver.model()) + "\n")
        rules.append({"rule": name, "reach": str(reachable), "negated": str(negated)})
        print(name, reachable, negated, flush=True)

    def bit(word, index):
        return z.Extract(index, index, word) == 1

    def mask_value(value):
        return z.BitVecVal(value, MASK_WIDTH)

    mask, other, count = z.BitVecs("mask other count", MASK_WIDTH)
    size_ok = z.And(z.UGE(count, 1), z.ULE(count, MAX_POSITIONS))
    accepted = z.And(mask != 0, z.ULT(mask, mask_value(1) << count))
    present = [
        z.And(bit(mask, i), z.UGT(count, i))
        for i in range(MAX_POSITIONS)
    ]
    outside = [
        z.And(bit(mask, i), z.ULE(count, i))
        for i in range(MASK_WIDTH)
    ]
    obligation(
        "maskValidExactlyNonemptySubset",
        size_ok,
        accepted == z.And(z.Or(*present), z.Not(z.Or(*outside))),
        z.And(accepted, count == 17, mask == FULL_LIMIT - 1),
    )
    obligation(
        "maskUpperBitsRejected",
        z.And(size_ok, z.Or(*outside)),
        z.Not(accepted),
        z.And(count == 17, bit(mask, 31), bit(mask, 16)),
    )

    # Position 0 is the BasketToken; positive positions index the ordered constituents.
    # Selection is independent of the identity or amount at all other positions.
    index = z.BitVec("index", MASK_WIDTH)
    own_bit = mask_value(1) << index
    selected = (mask & own_bit) != 0
    selected_other = (other & own_bit) != 0
    obligation(
        "maskCanonicalPosition",
        z.And(size_ok, accepted, z.ULT(index, count)),
        selected == (z.LShR(mask, index) & 1 == 1),
        z.And(count == 17, index == 16, selected),
    )

    # Prove a coordinate of the product state. All ledgers share the time of the
    # claim. At that time taking BasketToken credit adds only pending weight.
    due, reserve, balance, dust, fee, backing, physical = z.Ints(
        "due reserve balance dust fee backing physical"
    )
    settled = z.If(selected, due, 0)
    remaining = due - settled
    next_payout = z.If(selected_other, remaining, 0)
    union_payout = z.If(((mask | other) & own_bit) != 0, due, 0)
    obligation(
        "maskPartitionComposition",
        z.And(z.ULT(index, MAX_POSITIONS), due >= 0, mask & other == 0),
        z.And(
            settled + next_payout == union_payout,
            remaining - next_payout == due - union_payout,
            z.Implies(z.Not(selected), settled == 0),
        ),
        z.And(mask != 0, other != 0, selected_other, due > 0),
    )
    obligation(
        "maskRepeatDoesNotPay",
        z.And(z.ULT(index, MAX_POSITIONS), due >= 0),
        z.If(selected, remaining, 0) == 0,
        z.And(selected, due > 0),
    )

    # An exact transfer debits the reward reservation. Moving pre-assigned dust to
    # the fee reservation leaves the physical balance unchanged.
    swept = z.If(selected, dust, 0)
    reserve_after = reserve - settled - swept
    fee_after = fee + swept
    physical_after = physical - settled
    obligation(
        "maskCustodyAndDustIsolation",
        z.And(
            z.ULT(index, MAX_POSITIONS),
            due >= 0, balance >= 0, dust >= 0, fee >= 0, backing >= 0,
            reserve >= due + dust,
            physical == backing + reserve + fee,
        ),
        z.And(
            reserve_after >= remaining + dust - swept,
            physical_after == backing + reserve_after + fee_after,
            balance + settled + physical_after == balance + physical,
            z.Implies(
                z.Not(selected),
                z.And(reserve_after == reserve, fee_after == fee, physical_after == physical),
            ),
        ),
        z.And(selected, due > 0, dust > 0, backing > 0),
    )

    # Fold left to right. The abstract prefix failure predicate tracks whether
    # any selected transfer is incompatible. The operational fold stops staging
    # effects after its first failure. EVM commit publishes tentative effects only
    # on success. Check the invariant and endpoint at an arbitrary coordinate,
    # which is either in the prior prefix or at the step being processed.
    prefix_failed, live, prior_selected, prior_staged, selected_now, incompatible, is_prior = z.Bools(
        "prefix_failed live prior_selected prior_staged selected_now incompatible is_prior"
    )

    def prefix_invariant(failed, alive, chosen, staged):
        return z.And(alive == z.Not(failed), z.Implies(alive, staged == chosen), z.Implies(staged, chosen))

    next_failed = z.Or(prefix_failed, z.And(selected_now, incompatible))
    next_live = z.And(live, z.Or(z.Not(selected_now), z.Not(incompatible)))
    chosen = z.If(is_prior, prior_selected, selected_now)
    staged = z.If(is_prior, prior_staged, z.And(next_live, selected_now))
    committed = z.And(next_live, staged)
    obligation(
        "maskAtomicCommit",
        prefix_invariant(prefix_failed, live, prior_selected, prior_staged),
        z.And(
            prefix_invariant(False, True, False, False),
            prefix_invariant(next_failed, next_live, chosen, staged),
            committed == z.And(z.Not(next_failed), chosen),
        ),
        z.And(is_prior, live, prior_staged, selected_now, incompatible),
    )
    (out / "rules.json").write_text(json.dumps(rules, indent=2) + "\n")
    assert all(rule["reach"] == "sat" and rule["negated"] == "unsat" for rule in rules)
    return len(rules)


def main():
    out = Path(os.environ["RESULT_DIR"])
    out.mkdir(mode=0o700, parents=True, exist_ok=False)
    print("Z3", z.get_version_string(), flush=True)
    masks = check_encoding()
    assert masks == FULL_LIMIT - 1
    (out / "coverage.json").write_text(json.dumps({"validFullWidthMasks": masks}) + "\n")
    print(masks, "full-width valid masks", flush=True)
    print(prove(out), "nonvacuous obligations proved", flush=True)


if __name__ == "__main__":
    main()
