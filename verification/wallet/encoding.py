"""Factored mathematical obligations for the packed-amount format.

The reference is a width prefix followed by fixed-width base-256 digits.
This model checks the format and limb arithmetic, separately from EVM
memory and calldata execution in PackedFV.
"""

import json
import os
from pathlib import Path

import z3 as z


MAX_COUNT = 16
MAX_WIDTH = 32
WORD_BITS = 8 * MAX_WIDTH


def prove(out, results, name, guard, post, witness):
    solver = z.Solver()
    solver.set(timeout=15000)
    solver.add(guard)
    solver.push()
    solver.add(witness)
    reach = solver.check()
    if reach == z.sat:
        (out / f"{name}.witness").write_text(str(solver.model()))
    solver.pop()

    solver.add(z.Not(post))
    (out / f"{name}.smt2").write_text("(set-logic ALL)\n" + solver.to_smt2())
    result = solver.check()
    if result == z.sat:
        (out / f"{name}.failure").write_text(str(solver.model()))
    results.append({"rule": name, "reach": str(reach), "negated": str(result)})
    (out / "rules.json").write_text(json.dumps(results, indent=2) + "\n")
    print(name, reach, result, flush=True)


def word_rules(prove_rule, width):
    bits = 8 * width
    shift = WORD_BITS - bits
    limit = 256**width - 1
    lower_limit = 256 ** (width - 1) - 1
    amount, combined, next_amount = z.BitVecs("amount combined next_amount", WORD_BITS)
    field = z.BitVec("field", bits)

    # The reference digits start with the most significant encoded byte.
    digits = [z.Extract(start + 7, start, amount) for start in range(bits - 8, -1, -8)]
    expected = z.Concat(*digits) if width > 1 else digits[0]
    emitted = z.Extract(WORD_BITS - 1, shift, amount << shift)

    # A load can include an arbitrary prefix before the lane. Only the lane
    # remains after masking, regardless of earlier amounts or the header.
    if shift:
        prefix = z.BitVec("previous_bytes", shift)
        loaded = z.Concat(prefix, field)
        expected_amount = z.ZeroExt(shift, field)
        word_with_emitted = z.Concat(prefix, emitted)
    else:
        loaded = field
        expected_amount = field
        word_with_emitted = emitted

    decoded = loaded & limit
    prove_rule(
        f"wordRoundTrip{width:02}",
        z.ULE(amount, limit),
        z.And(
            emitted == expected,
            (word_with_emitted & limit) == amount,
            decoded == expected_amount,
            z.Extract(WORD_BITS - 1, shift, decoded << shift) == field,
        ),
        z.And(amount == limit, field != 0),
    )

    # The OR accumulator preserves the existence of a member exceeding any
    # byte-aligned threshold. Starting with zero gives this fact for the full
    # vector by induction; each rule includes its transition and base case.
    prove_rule(
        f"widthSelection{width:02}",
        z.BoolVal(True),
        z.And(
            z.ULE(0, z.BitVecVal(lower_limit, WORD_BITS)),
            z.UGT(combined | next_amount, lower_limit)
            == z.Or(z.UGT(combined, lower_limit), z.UGT(next_amount, lower_limit)),
        ),
        z.And(combined == lower_limit, next_amount == lower_limit + 1),
    )


def lane_rule(prove_rule, width):
    count, touched, other, offset = z.Ints("count touched other offset")
    touched_start = 1 + width * touched
    other_start = 1 + width * other
    length = 1 + width * count
    prove_rule(
        f"laneIsolation{width:02}",
        z.And(
            count >= 1, count <= MAX_COUNT,
            touched >= 0, touched < count,
            other >= 0, other < count,
            offset >= 0, offset < width,
        ),
        z.And(
            touched_start + offset > 0,
            touched_start + offset < length,
            z.Implies(touched != other, z.Or(
                touched_start + offset < other_start, touched_start + offset >= other_start + width,
            )),
        ),
        z.And(count == MAX_COUNT, touched == MAX_COUNT - 1, other == 0, offset == width - 1),
    )


def canonical_rule(prove_rule, count):
    # At a correctly sized payload, width one is always minimal. For larger
    # widths each leading digit being zero is exactly the possibility of
    # removing a leading byte from every amount with no value change.
    leading = [z.BitVec(f"leading_{index}", 8) for index in range(count)]
    one_byte = z.Bool("one_byte")
    leading_or = leading[0]
    for byte in leading[1:]:
        leading_or = leading_or | byte
    can_shorten = z.And(z.Not(one_byte), *(byte == 0 for byte in leading))
    accepted = z.Or(one_byte, leading_or != 0)
    prove_rule(
        f"canonicalLeadingBytes{count:02}",
        z.BoolVal(True),
        accepted == z.Not(can_shorten),
        z.And(z.Not(one_byte), *(byte == 0 for byte in leading[:-1]), leading[-1] == 1),
    )


def header_rule(prove_rule):
    count, width, length = z.Ints("count width length")
    # The finite width cases linearize the header check for both solvers.
    expected_length = z.Sum(
        *(z.If(width == candidate, 1 + candidate * count, 0)
          for candidate in range(1, MAX_WIDTH + 1))
    )
    fits = z.And(count >= 1, count <= MAX_COUNT, width >= 1, width <= MAX_WIDTH, length == expected_length)
    legal_headers = z.Or(*(
        z.And(width == candidate, length >= 1 + candidate, length <= 1 + candidate * MAX_COUNT,
              length == 1 + candidate * count)
        for candidate in range(1, MAX_WIDTH + 1)
    ))
    prove_rule(
        "headerAndPayloadLength",
        z.And(width >= 0, width <= 255, count >= 0, length >= 0),
        z.And(fits == legal_headers, z.Implies(fits, z.And(length >= 2, length <= 513))),
        z.And(fits, width == MAX_WIDTH, count == MAX_COUNT, length == 513),
    )


def main():
    out = Path(os.environ["RESULT_DIR"])
    out.mkdir(mode=0o700, parents=True, exist_ok=False)
    results = []

    def prove_rule(name, guard, post, witness):
        prove(out, results, name, guard, post, witness)

    print("Z3", z.get_version_string(), flush=True)
    for width in range(1, MAX_WIDTH + 1):
        word_rules(prove_rule, width)
        lane_rule(prove_rule, width)
    for count in range(1, MAX_COUNT + 1):
        canonical_rule(prove_rule, count)
    header_rule(prove_rule)

    if not all(rule["reach"] == "sat" and rule["negated"] == "unsat" for rule in results):
        raise SystemExit("Encoding obligations did not all pass")
    print(len(results), "nonvacuous encoding obligations proved", flush=True)


if __name__ == "__main__":
    main()
