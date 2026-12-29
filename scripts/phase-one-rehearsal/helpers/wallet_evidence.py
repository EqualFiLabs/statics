"""Validate the per-case artifacts captured before reverting the Phase Two wallet branches."""

from collections import Counter
import hashlib
import importlib.util
import json
from pathlib import Path
import re

from execution_evidence import read_inside, require, validate_row, validate_view

WALKS = {"walk-11480": 11480, "walk-27738": 27738}
MODEL_CASES = (*WALKS, "edges", "rounding")
LEAF_CASES = {
    "assets": ("launch-on-pinned-pool-manager", "0xe37ece32610bf8cc5bb59355f6132eb3ea779210c6b9499e1b0deaf5adee9625"),
    "payouts": ("launch-unseeded-basket", "0x288ef0d890d3ae68c069b367bd8bf222d473fc14a25799eb56d7f7f7e28980a5"),
}
LEAF_REVERTS = {
    "assets": {
        "reject-inexact-payout": "0xf783bae7",
        "reject-global-reservation-shortfall": "0x89d873d1",
    },
    "payouts": {
        "fund-empty-supply": "0xf1287850",
        "fund-pending-only": "0xf1287850",
        "batch-over-limit": "0x2d2dcc03",
        "claim-for-opted-out": "0xc6947d08",
        "batch-at-limit-blocked-payout": "0x64bf7a2a",
        "fund-cold-after-all-exit": "0xf1287850",
        "fund-new-period-still-pending": "0xf1287850",
    },
}
MIN_RECEIPTS = dict.fromkeys(WALKS, 512) | {"edges": 62, "rounding": 85, "assets": 40, "payouts": 72}
MARKET_ROLES = {
    "hook": "conversionHook",
    "zap": "conversionZap",
    "router": "conversionRouter",
    "marketRouter": "router",
}
MODEL_ROLE_ACTIONS = {
    "buy": "zap", "sell": "zap", "zap-buy": "zap", "zap-sell": "zap",
    "router-buy": "router", "router-sell": "router", "swap-in": "marketRouter", "swap-out": "marketRouter",
}
MIN_ROLE_ACTIONS = {
    "edges": {"router-buy", "router-sell", "zap-buy", "zap-sell"},
    "rounding": {"buy"},
    **dict.fromkeys(WALKS, {"buy", "sell", "swap-in", "swap-out"}),
}


def _hex(value, pattern, description):
    require(isinstance(value, str) and re.fullmatch(pattern, value), "invalid " + description)
    return value


def _address(value):
    return _hex(value, r"0x[0-9a-fA-F]{40}", "wallet evidence address").lower()


def _hash(value):
    return _hex(value, r"0x[0-9a-f]{64}", "wallet evidence hash")


def _number(value):
    return int(_hex(value, r"0x(?:0|[1-9a-f][0-9a-f]*)", "wallet evidence quantity"), 16)


def _block(value):
    require(isinstance(value, dict) and set(value) == {"number", "hash"}, "invalid wallet evidence block")
    _hash(value["hash"])
    return _number(value["number"])


def _natural(value):
    return type(value) is int and value >= 0


def validate_wallet_summary(summary, diamond):
    """Check the wallet summary carried into preflight."""
    require(isinstance(summary, dict) and set(summary) == {"core", "postUpgradeBlock", "cases", "sha256"},
            "wallet summary is missing or incomplete")
    require(summary["core"] == _address(diamond), "wallet summary does not bind the original Diamond")
    _block(summary["postUpgradeBlock"])
    _hex(summary["sha256"], r"[0-9a-f]{64}", "wallet evidence digest")
    cases = summary["cases"]
    require(isinstance(cases, dict) and set(cases) == set(MIN_RECEIPTS), "wallet case partition differs")
    for case, counts in cases.items():
        require(isinstance(counts, dict) and set(counts) == {"receipts", "reverted"},
                f"{case} wallet counts are incomplete")
        receipts, reverted = counts["receipts"], counts["reverted"]
        require(_natural(receipts) and _natural(reverted)
                and receipts >= MIN_RECEIPTS[case] and 0 < reverted < receipts,
                f"{case} wallet receipt counts are insufficient")


class _Evidence:
    def __init__(self, root):
        self.root = root.resolve()
        self.files = {}

    def _raw(self, name):
        path = (self.root / name).resolve()
        require(path.is_relative_to(self.root), "wallet evidence path escapes the fork run")
        try:
            raw = path.read_bytes()
        except OSError as exc:
            raise ValueError("missing wallet evidence: " + name) from exc
        self.files[name] = hashlib.sha256(raw).digest()
        return raw

    def read(self, name):
        return json.loads(self._raw(name))

    def rows(self, name):
        return [json.loads(line) for line in self._raw(name).splitlines()]

    def digest(self):
        digest = hashlib.sha256()
        for name, checksum in sorted(self.files.items()):
            digest.update(name.encode() + b"\x00" + checksum)
        return digest.hexdigest()


def _case_anchor(directory, labels, evidence=None):
    try:
        content = (directory / "case-evidence.jsonl").read_bytes()
        rows = [json.loads(line) for line in content.splitlines()]
    except OSError as exc:
        raise ValueError("missing wallet branch anchor evidence") from exc
    if evidence is not None:
        evidence.files["case-evidence.jsonl"] = hashlib.sha256(content).digest()
    matches = [row for row in rows if row.get("case") in labels]
    require(Counter(row["case"] for row in matches) == Counter(labels), "missing or duplicate wallet branch anchor")
    for row in matches:
        require(row.get("status") == "0x1", "wallet branch anchor did not succeed")
        _hash(row["transactionHash"])
        _block(_receipt_block(row))
        validate_row(directory, row)
        if evidence is not None:
            for artifact in ("receiptFile", "blockFile", "transactionFile", "traceFile"):
                evidence.read(row[artifact])
    return {row["case"]: row for row in matches}


def _receipt_block(receipt):
    return {"number": receipt["blockNumber"], "hash": receipt["blockHash"]}


def _revert(row, receipt):
    trace = row["trace"]
    require(receipt["logs"] == [] and bool(trace.get("error")), "wallet revert emitted logs or lacks a trace")
    return _hex(trace["output"], r"0x[0-9a-f]{8}(?:[0-9a-f]{2})*", "wallet revert data")


def _count_map(values):
    require(isinstance(values, dict) and all(_natural(value) for value in values.values()),
            "invalid wallet action counts")
    return Counter(values)


def _check_mined(row):
    receipt, tx, request, trace, block = (row[key] for key in ("receipt", "transaction", "tx", "trace", "block"))
    status = receipt["status"]
    require(status in ("0x0", "0x1") and isinstance(receipt["logs"], list), "invalid wallet receipt")
    tx_hash = _hash(receipt["transactionHash"])
    require(tx_hash == tx["hash"], "wallet transaction hash mismatch")
    require(receipt["blockHash"] == tx["blockHash"] == block["hash"]
            and receipt["blockNumber"] == tx["blockNumber"] == block["number"], "wallet block mismatch")
    index = _number(receipt["transactionIndex"])
    require(receipt["transactionIndex"] == tx["transactionIndex"] and index < len(block["transactions"])
            and block["transactions"][index] == tx_hash, "wallet transaction absent from block")
    require(_address(request["from"]) == _address(tx["from"]) == _address(receipt["from"])
            == _address(trace["from"]), "wallet sender mismatch")
    calldata = _hex(request["data"], r"0x(?:[a-fA-F0-9]{2})*", "wallet calldata").lower()
    require(calldata == tx["input"].lower() == trace["input"].lower(), "wallet calldata mismatch")
    require(_number(trace["value"]) == _number(tx["value"]) == _number(request.get("value", "0x0")),
            "wallet value mismatch")
    require(_number(trace["gasUsed"]) == _number(receipt["gasUsed"]), "wallet gas used mismatch")
    if receipt["to"] is None:
        require(request.get("to") is None and tx["to"] is None and trace["type"] == "CREATE"
                and _address(trace["to"]) == _address(receipt["contractAddress"]), "wallet creation target mismatch")
    else:
        require(trace["type"] == "CALL" and _address(request["to"]) == _address(tx["to"])
                == _address(receipt["to"]) == _address(trace["to"]), "wallet call target mismatch")
    require(bool(trace.get("error")) == (status == "0x0"), "wallet trace status mismatch")


def _check_case_views(evidence, case, summary, diamond, known_blocks):
    rows = evidence.rows(f"{case}/observed-views.jsonl")
    require(bool(rows), f"{case} wallet view evidence is empty")
    selectors = set()
    start, end = (_block(summary[key]) for key in ("startBlock", "endBlock"))
    for row in rows:
        block_hash, height = _hash(row["blockHash"]), _number(row["blockNumber"])
        selector = _hex(row["selector"], r"0x[0-9a-f]{8}", "wallet view selector")
        require(row["scenario"] == case and row["status"] == "0x1" and _address(row["to"]) == diamond,
                f"{case} view does not bind a successful call to the original Diamond")
        _hex(row["request"]["data"], r"0x[0-9a-f]{8}(?:[a-fA-F0-9]{2})*", "wallet view calldata")
        _hex(row["result"], r"0x(?:[a-fA-F0-9]{2})*", "wallet view result")
        require(selector not in selectors, f"{case} duplicate wallet view selector")
        require(start <= height <= end and known_blocks.setdefault(height, block_hash) == block_hash,
                f"{case} wallet view block differs from its branch")
        relative = f"view-blocks/{block_hash}.json"
        require(row["blockFile"] == relative, f"{case} wallet view block path differs")
        evidence.read(f"{case}/{relative}")
        validate_view(evidence.root / case, row)
        selectors.add(selector)


def _model_row(row, receipt, market):
    kind = row["kind"]
    require(isinstance(kind, str) and bool(kind) and kind != "idle-block", "invalid wallet receipt kind")
    target = _address(receipt["to"])
    if kind in MODEL_ROLE_ACTIONS:
        expected = _address(market[MODEL_ROLE_ACTIONS[kind]])
        require(target == expected, "wallet receipt does not bind its candidate conversion role")
    elif kind in ("approve", "approval"):
        require(target in market["assets"] or target in (market["basket"], market["quote"]),
                "wallet approval targets an unrelated asset")
    elif kind in ("peer", "unowned-close", "unowned-burn"):
        require(target == market["basket"], "wallet receipt targets an unrelated basket")
    elif kind == "usd-transfer":
        require(target == market["quote"], "wallet receipt transfers an unrelated quote asset")
    else:
        require(target == market["core"], "wallet receipt targets an unrelated Diamond")

    if receipt["status"] == "0x0":
        require(isinstance(row["expected"], str) and bool(row["expected"])
                and _revert(row, receipt)[:10] == row["actual"], "unexpected wallet revert")
    else:
        require(row["expected"] is None and row["actual"] == "", "wallet receipt missed its expected revert")
    return kind


def _leaf_row(case, row, receipt):
    if case == "assets":
        return row["name"]

    if receipt["status"] == "0x0":
        require(row["before"] == row["after"] and bool(row["before"]), "payout case rollback differs")
    return row["case"]


def _check_case_rows(evidence, case, summary, market):
    directory = evidence.root / case
    files = sorted(directory.glob("[0-9]*.json"))
    require(len(files) == summary["receipts"], f"{case} wallet receipt count differs")
    start = _block(summary["startBlock"])
    succeeded, reverted, hashes, launches = Counter(), Counter(), set(), []
    latest = summary["startBlock"]
    known_blocks = {start: latest["hash"]}
    if case == "assets":
        funding_row = evidence.read("assets/funding.json")
        _check_mined(funding_row)
        funding = funding_row["receipt"]
        latest = _receipt_block(funding)
        height = _block(latest)
        require(funding["status"] == "0x1" and _address(funding["to"]) == market["quote"] and start < height,
                "wallet asset case lacks mined quote funding after its opening block")
        hashes.add(funding["transactionHash"])
        known_blocks[height] = latest["hash"]
    for sequence, path in enumerate(files, 1):
        row = evidence.read(f"{case}/{path.name}")
        receipt = row["receipt"]
        tx_hash = _hash(receipt["transactionHash"])
        block = _receipt_block(receipt)
        height = _block(block)
        require(tx_hash not in hashes and _number(latest["number"]) < height, f"{case} duplicate or unordered receipt")
        hashes.add(tx_hash)
        latest = block
        known_blocks[height] = block["hash"]
        _check_mined(row)
        status = receipt["status"]
        if case in MODEL_CASES:
            require(row["sequence"] == sequence and path.name == f"{sequence:05}.json",
                    f"{case} wallet receipt sequence differs")
            kind = _model_row(row, receipt, market)
        else:
            kind = _leaf_row(case, row, receipt)
            name = f"{sequence:02}-{kind}.json" if case == "assets" else f"{sequence:03}-{kind}.json"
            require(path.name == name and (case == "assets" or row["number"] == sequence),
                    f"{case} wallet receipt sequence differs")
            expected = LEAF_REVERTS[case].get(kind)
            if status == "0x0":
                require(_revert(row, receipt)[:10] == expected, f"{case} wallet receipt has an unexpected revert")
            else:
                require(expected is None, f"{case} wallet receipt missed its expected revert")
            if kind == LEAF_CASES[case][0]:
                launches.append(receipt)

        if status == "0x1":
            succeeded[kind] += 1
        else:
            reverted[kind] += 1

    require(latest == summary["endBlock"] and _block(latest) > start, f"{case} wallet end block differs")
    require(sum(reverted.values()) == summary["reverted"], f"{case} wallet revert count differs")
    if case in MODEL_CASES:
        reported = _count_map(summary["actions"])
        idle = reported.pop("idle-block", 0)
        require(dict(reported) == dict(succeeded) and dict(_count_map(summary["expectedErrors"])) == dict(reverted)
                and summary["checks"] == summary["receipts"] + idle + 1,
                f"{case} wallet success, revert or idle partition differs")
        require(MIN_ROLE_ACTIONS[case].issubset(succeeded), f"{case} wallet scenario is missing a conversion call")
    else:
        require(dict(reverted) == dict.fromkeys(LEAF_REVERTS[case], 1), f"{case} wallet revert partition differs")
        _check_launch(case, launches, summary, market["core"])
    _check_case_views(evidence, case, summary, market["core"], known_blocks)


def _check_launch(case, launches, summary, diamond):
    require(len(launches) == 1, f"{case} wallet launch evidence missing")
    launch = launches[0]
    signature = LEAF_CASES[case][1]
    matches = [
        log["topics"] for log in launch["logs"]
        if log.get("topics") and log["topics"][0] == signature and _address(log["address"]) == diamond
    ]
    require(launch["status"] == "0x1" and _address(launch["to"]) == diamond and len(matches) == 1
            and int(_hash(matches[0][1]), 16) == summary["basketId"]
            and _address("0x" + _hash(matches[0][2])[-40:]) == _address(summary["share"]),
            f"{case} wallet launch does not bind the original Diamond and basket")


def _check_walk(evidence, case, summary, market):
    require(summary["seed"] == WALKS[case] and summary["steps"] == 512, f"{case} wallet walk scope differs")
    opening = evidence.read(f"{case}/opening.json")
    require(opening["core"] == market["core"] and _address(opening["ledger"]) == market["rewardLedger"]
            and _address(opening["share"]) == market["basket"]
            and set(opening["balances"]) == {*market["assets"], market["basket"]},
            f"{case} wallet opening state differs")
    accounting_path = Path(__file__).resolve().parents[2] / "basket-conversion/wallet_cases/accounting.py"
    spec = importlib.util.spec_from_file_location("wallet_accounting", accounting_path)
    accounting = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(accounting)
    require(accounting.reconcile(evidence.root / case, opening, summary) == summary["reconciliation"],
            f"{case} wallet accounting does not reconcile to its summary")


def _check_wallet_cases(run, candidate, fixture):
    core = _address(fixture["diamond"])
    require(_address(candidate["diamond"]) == core, "wallet candidate does not bind the original Diamond")
    evidence = _Evidence(run / "wallet-cases")
    isolation = evidence.read("isolation.json")
    baseline = isolation["postUpgradeBlock"]
    _block(baseline)
    require(isolation["core"] == core and isolation["restoredBlock"] == baseline
            and type(isolation["basketCount"]) is int and isolation["basketCount"] == 0,
            "wallet branch did not restore the pre-market Phase Two fork")
    upgrade = _case_anchor(run, ("upgrade-cut", "pol-zero-activation-fee"))
    cut, last = upgrade["upgrade-cut"], upgrade["pol-zero-activation-fee"]
    require(_address(cut["to"]) == _address(last["to"]) == core
            and _number(cut["blockNumber"]) < _block(baseline)
            and baseline == _receipt_block(last), "wallet branch does not start at the mined cut checkpoint")
    cut_state = read_inside(run, "combined-upgrade-state.json")
    require(cut_state["cutTransactionHash"] == cut["transactionHash"]
            and _address(cut_state["after"]["conversionFacet"]) == _address(candidate["conversionFacet"]),
            "wallet branch conversion facet differs from the mined cut")

    market = evidence.read("market.json")
    for key in ("core", "basket", "rewardLedger", "quote", *MARKET_ROLES):
        market[key] = _address(market[key])
    for key, role in MARKET_ROLES.items():
        require(market[key] == _address(candidate[role]), f"wallet market {key} differs from the cut candidate")
    market["assets"] = [_address(asset) for asset in market["assets"]]
    require(market["core"] == core and type(market["basketId"]) is int and market["basketId"] == 0
            and len(set(market["assets"])) == len(market["assets"]) == 16
            and not {market["basket"], market["quote"]}.intersection(market["assets"]),
            "wallet market does not bind the original Diamond and all 16 constituent assets")

    market_case = _case_anchor(
        evidence.root, ("wallet-secondary-liquidity",), evidence
    )["wallet-secondary-liquidity"]
    market_block = _receipt_block(market_case)
    require(_address(market_case["to"]) == market["marketRouter"] and _block(market_block) > _block(baseline),
            "wallet market checkpoint does not bind the executed market setup")

    reports = {case: evidence.read(f"{case}/summary.json") for case in MIN_RECEIPTS}
    summary = {
        "core": core,
        "postUpgradeBlock": baseline,
        "cases": {case: {key: report[key] for key in ("receipts", "reverted")} for case, report in reports.items()},
        "sha256": "0" * 64,
    }
    validate_wallet_summary(summary, core)
    for case, report in reports.items():
        share, ledger = _address(report["share"]), _address(report["ledger"])
        require(report["core"] == core and type(report["basketId"]) is int and report["basketId"] == market["basketId"]
                and report["stateRestored"] is True
                and report["startBlock"] == (market_block if case in MODEL_CASES else baseline),
                f"{case} wallet branch starts at the wrong checkpoint or did not restore")
        if case in MODEL_CASES:
            require(share == market["basket"] and ledger == market["rewardLedger"],
                    f"{case} wallet basket or reward ledger differs")
        _check_case_rows(evidence, case, report, market)
        if case in WALKS:
            _check_walk(evidence, case, report, market)
    balances = evidence.read("assets/balances.json")
    require(balances["initial"]["basketSupply"] == balances["final"]["basketSupply"] > 0,
            "wallet asset case lost backing share supply")
    summary["sha256"] = evidence.digest()
    return summary


def check_wallet_cases(run, candidate, fixture):
    """Re-read the mandatory case evidence and bind it to the original Diamond and cut."""
    try:
        return _check_wallet_cases(Path(run), candidate, fixture)
    except (AttributeError, IndexError, KeyError, OSError, TypeError) as exc:
        raise ValueError("missing or malformed wallet case evidence") from exc
