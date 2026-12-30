#!/usr/bin/env python3
"""Compare production branch arms in the pinned Foundry LCOV format."""

import argparse
from pathlib import Path, PurePosixPath
import re
import subprocess
import sys


PRODUCTION_SCOPE = "src"
AUXILIARY_SCOPES = {"lib", "script", "scripts", "test", "verification"}
NUMBER = r"[0-9]+"
LINE = r"[1-9][0-9]*"
BRANCH = re.compile(rf"({LINE}),({NUMBER}),({NUMBER}),(-|{NUMBER})")
OTHER_FIELDS = {
    "DA": rf"{LINE},{NUMBER}(?:,[^,]+)?",
    "FN": rf"{NUMBER},.+",
    "FNDA": rf"{NUMBER},.+",
    "FNF": NUMBER,
    "FNH": NUMBER,
    "LF": NUMBER,
    "LH": NUMBER,
}


def source_path(value, root):
    source = PurePosixPath(value)
    if ".." in source.parts or "\\" in value or not value.isprintable():
        raise ValueError(f"invalid source path {value!r}")
    if source.is_absolute():
        if root is None or not source.is_relative_to(root):
            raise ValueError("absolute source path requires its matching report root")
        source = source.relative_to(root)
    scopes = AUXILIARY_SCOPES | {PRODUCTION_SCOPE}
    if len(source.parts) < 2 or source.parts[0] not in scopes or source.suffix != ".sol":
        raise ValueError(f"out-of-scope source {source}")
    return source.as_posix()


def read_report(path, root):
    sources = {}
    seen = set()
    source = None
    test_name = False
    with path.open(encoding="utf-8") as report:
        for lineno, raw in enumerate(report, 1):
            line = raw.rstrip("\r\n")
            if not line:
                continue
            field, separator, value = line.partition(":")
            try:
                if line == "end_of_record":
                    if source is None:
                        raise ValueError("record terminator without a source")
                    if totals != {"BRF": len(arms), "BRH": sum(arms.values())}:
                        raise ValueError("BRF/BRH summaries must match the branch rows")
                    if source.startswith(f"{PRODUCTION_SCOPE}/"):
                        sources[source] = arms
                    source = None
                    test_name = False
                elif not separator:
                    raise ValueError(f"invalid LCOV field {line!r}")
                elif field == "TN" and source is None and not test_name:
                    test_name = True
                elif field == "SF" and source is None:
                    source = source_path(value, root)
                    if source in seen:
                        raise ValueError(f"duplicate source record for {source}")
                    seen.add(source)
                    arms = {}
                    totals = {}
                elif source is None:
                    raise ValueError(f"{field} appears outside a source record")
                elif field == "BRDA":
                    match = BRANCH.fullmatch(value)
                    if match is None:
                        raise ValueError("invalid BRDA row")
                    line_number, block, arm, taken = match.groups()
                    key = (int(line_number), int(block), int(arm))
                    if key in arms:
                        raise ValueError(f"duplicate branch arm {key} in {source}")
                    arms[key] = taken != "-" and int(taken) > 0
                elif field in ("BRF", "BRH"):
                    if field in totals or not re.fullmatch(NUMBER, value):
                        raise ValueError(f"invalid or duplicate {field} summary")
                    totals[field] = int(value)
                elif field not in OTHER_FIELDS or not re.fullmatch(OTHER_FIELDS[field], value):
                    raise ValueError(f"unexpected or invalid {field} field")
            except ValueError as error:
                raise ValueError(f"{path}:{lineno}: {error}") from error
    if source is not None or test_name:
        raise ValueError(f"{path}: incomplete source record")
    if not any(sources.values()):
        raise ValueError(f"{path}: no branch arms measured under src/")
    return sources


def git_sources(revision):
    commit = subprocess.check_output(
        ["git", "rev-parse", "--verify", "--end-of-options", f"{revision}^{{commit}}"],
        text=True,
    ).strip()
    tree = subprocess.check_output(["git", "ls-tree", "-rz", commit, "--", PRODUCTION_SCOPE])
    sources = {}
    for entry in tree.decode("utf-8").split("\0"):
        if entry:
            metadata, source = entry.split("\t", 1)
            mode, kind, blob = metadata.split()
            if kind == "blob" and mode in ("100644", "100755") and source.endswith(".sol"):
                sources[source] = blob
    return sources


def validate_sources(measurements, sources, label):
    missing = sorted(measurements.keys() - sources.keys())
    if missing:
        raise ValueError(f"{label} report has sources absent from its revision: {', '.join(missing)}")


def branch_counts(arms):
    if arms is None:
        return "missing"
    hits = sum(arms.values())
    return f"{hits} hit, {len(arms) - hits} missed"


def total_counts(report):
    hits = sum(sum(arms.values()) for arms in report.values())
    found = sum(len(arms) for arms in report.values())
    return f"{hits}/{found} hit"


def compare(baseline, head, baseline_sources=None, head_sources=None):
    verified = baseline_sources is not None
    changed_sources = set()
    if verified:
        changed_sources = {
            path for path in baseline_sources.keys() | head_sources.keys()
            if baseline_sources.get(path) != head_sources.get(path)
        }

    paths = sorted(baseline.keys() | head.keys() | changed_sources)
    print("Source\tBaseline\tHead")
    for path in paths:
        print(f"{path}\t{branch_counts(baseline.get(path))}\t{branch_counts(head.get(path))}")
    print(f"Total src/\t{total_counts(baseline)}\t{total_counts(head)}")

    losses = 0
    gains = 0
    reviews = 0
    if not verified:
        print("REVIEW: Supply both Git revisions to check source identity. Matching branch IDs are provisional.")
        reviews += 1
    for path in paths:
        before, after = baseline.get(path), head.get(path)
        reasons = []
        if path in changed_sources:
            if path not in baseline_sources:
                reasons.append("production source added")
            elif path not in head_sources:
                reasons.append("production source removed")
            else:
                reasons.append("production source changed")
        if before is None and after is None:
            reasons.append("no measurement in either report")
        elif before is None:
            reasons.append("baseline measurement missing")
        elif after is None:
            reasons.append("head measurement missing")
        elif before.keys() != after.keys():
            reasons.append("branch map changed")

        if reasons:
            print(f"REVIEW {path}: " + ", ".join(reasons))
            reviews += 1
        else:
            before_hits = {key for key, hit in before.items() if hit}
            after_hits = {key for key, hit in after.items() if hit}
            lost = before_hits - after_hits
            loss_label = "LOSS" if verified else "POSSIBLE LOSS"
            for line, block, arm in sorted(lost):
                print(f"{loss_label} {path}:{line} (block {block}, arm {arm})")
            losses += len(lost)
            gains += len(after_hits - before_hits)

    qualifier = " (provisional)" if not verified else ""
    print(f"Lost arms{qualifier}: {losses}. Gained arms{qualifier}: {gains}. Review items: {reviews}.")
    if losses and verified:
        return 1
    return 3 if reviews else 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("baseline", type=Path, help="baseline lcov.info")
    parser.add_argument("head", type=Path, help="head lcov.info")
    parser.add_argument("--baseline-revision", help="Git commit or ref used to measure the baseline")
    parser.add_argument("--head-revision", help="Git commit or ref used to measure the head")
    parser.add_argument("--baseline-root", type=PurePosixPath, help="root recorded in absolute baseline paths")
    parser.add_argument("--head-root", type=PurePosixPath, help="root recorded in absolute head paths")
    args = parser.parse_args()
    if (args.baseline_revision is None) != (args.head_revision is None):
        parser.error("supply both revisions together")
    for root in (args.baseline_root, args.head_root):
        if root is not None and (not root.is_absolute() or ".." in root.parts):
            parser.error("report roots must be absolute paths without parent traversal")
    try:
        baseline = read_report(args.baseline, args.baseline_root)
        head = read_report(args.head, args.head_root)
        if args.baseline_revision is not None:
            baseline_sources = git_sources(args.baseline_revision)
            head_sources = git_sources(args.head_revision)
            validate_sources(baseline, baseline_sources, "baseline")
            validate_sources(head, head_sources, "head")
            return compare(baseline, head, baseline_sources, head_sources)
        return compare(baseline, head)
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        parser.exit(2, f"{parser.prog}: {error}\n")


if __name__ == "__main__":
    sys.exit(main())
