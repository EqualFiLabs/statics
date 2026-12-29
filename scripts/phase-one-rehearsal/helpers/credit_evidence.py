"""Bind mandatory USDG credit evidence to the upgraded Robinhood Diamond."""

import json
from pathlib import Path

from eth_abi import decode, encode
from eth_utils import keccak

from execution_evidence import calls, require
from packed_amounts import unpack_amounts
from phase_two_pin import (
    CONVERSION_REQUEST, CONVERSION_ROUTE, CREDIT_SIGNATURES, ROOT, conversion_route_bytes,
)
from wallet_evidence import (
    _Evidence, _address, _block, _case_anchor, _check_case_views, _check_mined, _hash, _natural,
    _number, _receipt_block, _revert,
)

SIZES = (1, 2, 4, 8, 12, 16)
COMMON = {"quote-borrow": 0, "third-party-repay": 1, "quote-extend": 2}
SUCCESSES = {
    **COMMON, "preset-borrow": 0, "preset-repay": 1, "preset-extend": 2, "overlapping-borrow": 0,
    "quarantined-repay": 1, "exit-only-repay": 1, "impaired-repay": 1,
}
UNAVAILABLE = "ConversionUnavailable()"
INACTIVE = "BasketNotActive(uint256,uint8)"
FAILURES = {
    **{f"{state}-{action}": (operation, UNAVAILABLE if state in ("paused", "retired") else INACTIVE)
       for state, actions in (("paused", (0, 1, 2)), ("retired", (0, 1, 2)), ("quarantined", (0, 2)),
                              ("impaired", (0, 2)), ("exit-only", (0, 2)))
       for operation, action in enumerate(("borrow", "repay", "extend")) if operation in actions},
    **{f"expired-{action}": (operation, "ConversionExpired()")
       for operation, action in enumerate(("borrow", "repay", "extend"))},
    "aggregate-borrow-bound": (0, "ConversionBound()"), "route-borrow-bound": (0, "ConversionBound()"),
    "aggregate-repay-bound": (1, "ConversionBound()"), "route-extend-bound": (2, "ConversionBound()"),
    "insufficient-liquidity": (1, "ConversionBound()"), "stale-preset": (0, "InvalidConversionPreset()"),
    "quote-allowance": (1, ("ERC20InsufficientAllowance(address,uint256,uint256)", "Error(string)",
                            "SafeERC20FailedOperation(address)")),
    "third-party-extension": (2, "UnauthorizedBorrower(uint256,address)"),
    "expired-loan-extend": (2, "LoanExpired(uint256,uint40)"),
}
KEY = "(address,address,uint24,int24,address)"
USDG = "0x5fc5360d0400a0fd4f2af552add042d716f1d168"
REAL_POOL_MANAGER = "0x8366a39cc670b4001a1121b8f6a443a643e40951"
GAS_CAP = 2**24 * 9 // 10
SWAP = "swap(" + KEY + ",(bool,int256,uint160),bytes)"
EVENTS = ("LoanBorrowedToQuote", "LoanRepaidWithQuote", "LoanExtendedWithQuote")


def _sig(text):
    return "0x" + keccak(text=text).hex()


def _matrix(size):
    if size == 4:
        return SUCCESSES, {name: value for name, value in FAILURES.items() if not name.startswith("retired-")}
    if size == 2:
        return COMMON, {name: value for name, value in FAILURES.items() if name.startswith("retired-")}
    return COMMON, {}


def validate_credit_summary(summary, diamond, anchor):
    require(set(summary) == {"core", "postUpgradeBlock", "cases", "sha256"}
            and summary["core"] == _address(diamond) and summary["postUpgradeBlock"] == anchor,
            "credit qualification does not use the combined fork checkpoint")
    _hash("0x" + summary["sha256"])
    require(set(summary["cases"]) == {f"credit-{size}" for size in SIZES}, "missing credit basket sizes")
    for size in SIZES:
        row = summary["cases"][f"credit-{size}"]
        successes, failures = _matrix(size)
        require(set(row) == {"receipts", "reverted", "maxGas"}
                and _natural(row["receipts"]) and row["receipts"] >= len(successes) + len(failures) + 4
                and row["reverted"] == len(failures), "incomplete credit coverage")
        require(set(row["maxGas"]) == set(CREDIT_SIGNATURES)
                and all(type(gas) is int and 0 < gas < GAS_CAP for gas in row["maxGas"].values()),
                "credit gas evidence missing or outside headroom")


def _fixture(market, candidate, original, size):
    reviewed = json.loads((ROOT / "test/fixtures/basket-conversion/routes-16.json").read_text())
    require(reviewed["quote"] == market["quote"] == USDG and market["poolManager"] == REAL_POOL_MANAGER
            and market["core"] == _address(original["diamond"]) and market["basketId"] == 0,
            "credit fixture uses a different chain deployment or quote asset")
    for key, role in (("zap", "conversionZap"), ("hook", "conversionHook"),
                      ("router", "conversionRouter"), ("marketRouter", "router")):
        require(_address(market[key]) == _address(candidate[role]), "credit periphery drift")
    expected = [item["token"] for item in reviewed["routes"][:size]]
    if size == 1:
        expected = [USDG]
    elif size == 2:
        expected = [expected[0], USDG]
    require(market["assets"] == expected and len(market["routes"]) == size, "credit constituent fixture drift")
    reviewed_pool = {item["token"]: item["poolId"] for item in reviewed["routes"]}
    direct_pool = []
    for asset, (currencies, keys, hooks) in zip(expected, market["routes"]):
        if asset == USDG:
            require(currencies == [USDG] and keys == hooks == [], "missing USDG zero-hop route")
            continue
        require(currencies == [USDG, asset] and len(keys) == 1 and hooks == ["0x"],
                "credit fixture does not use reviewed fork routes")
        actual = "0x" + keccak(encode([KEY], keys)).hex()
        require(actual == reviewed_pool[asset], "credit fixture route differs from real fork pool")
        direct_pool.append(actual)
    return direct_pool


def _execution(row, effect, market, operation, error, *, inline=None, commitment=None):
    receipt, tx, trace = (row[key] for key in ("receipt", "transaction", "trace"))
    signature = CREDIT_SIGNATURES[operation]
    require(receipt["to"].lower() == market["core"] and tx["input"][:10] == _sig(signature)[:10]
            and receipt["transactionHash"] == effect["transactionHash"] and effect["operation"] == operation
            and receipt["from"].lower() == effect["actor"] in (market["holder"], market["buyer"]),
            "USDG credit receipt selector, sender or target drift")
    pool, value, (deadline, limit, limits, preset, routes) = decode(
        ["bytes32", "uint256", CONVERSION_REQUEST], bytes.fromhex(tx["input"][10:]))
    require("0x" + pool.hex() == market["conversionPool"], "credit called a different conversion market")
    unpack_amounts(limits, len(market["assets"]))
    if inline is not None:
        require(preset == bytes(32) and routes == conversion_route_bytes(inline),
                "credit inline route or hook data differs from the fixture")
    if commitment is not None:
        require(preset == commitment and not routes, "credit request differs from the mined directional preset")
    actual_swaps = ["0x" + keccak(bytes.fromhex(call["input"][10:330])).hex() for _, call, _ in calls(trace)
                    if call.get("to", "").lower() == REAL_POOL_MANAGER and call.get("input", "")[:10] == _sig(SWAP)[:10]]
    require(effect["poolSwaps"] == actual_swaps, "credit swap evidence differs from mined trace")
    gas = _number(receipt["gasUsed"])
    require(0 < gas < GAS_CAP, "credit transaction exceeds gas headroom")
    if error:
        if isinstance(error, tuple):
            require(effect["error"] in error and any(
                call.get("to", "").lower() == USDG and call.get("from", "").lower() == market["zap"]
                and call.get("input", "")[:10] == _sig("transferFrom(address,address,uint256)")[:10]
                for _, call, _ in calls(trace)), "allowance rejection did not reach real USDG payment")
            error = effect["error"]
        require(receipt["status"] == "0x0" and row["expected"] == effect["error"] == error
                and row["actual"] == _revert(row, receipt)[:10] == _sig(error)[:10],
                "credit transaction missed the required revert")
        require(effect["bookBefore"] and effect["bookBefore"] == effect["bookAfter"],
                "credit revert did not restore pool, adapter and allowance state")
        require(effect["financialBefore"] == effect["financialAfter"], "credit financial rollback differs")
        return gas
    require(receipt["status"] == "0x1" and row["expected"] is None and _number(row["block"]["timestamp"]) <= deadline,
            "credit receipt did not succeed before its deadline")
    paid, actor, loan = effect["amount"], effect["actor"], effect["loanId"]
    buying = operation != 0
    require(type(paid) is int and paid > 0 and (paid <= limit if buying else paid >= limit)
            and (effect["quoteBefore"] - effect["quoteAfter"]) == (paid if buying else -paid)
            and (not buying or loan == value)
            and effect["allowanceBefore"] < 2**256 - 1 and effect["allowanceAfter"] >= 0
            and effect["allowanceBefore"] - effect["allowanceAfter"] == (paid if buying else 0),
            "credit USDG bounds, approval consumption or selected loan differ")
    require(effect["preset"] == any(preset) and (not effect["preset"] or not routes),
            "credit preset does not bind the actual call")
    event = _sig(EVENTS[operation] + "(uint256,bytes32,address,address,uint256)")
    log = [item for item in receipt["logs"] if item["address"].lower() == market["core"]
           and item["topics"][0] == event]
    require(len(log) == 1 and [int(word, 16) for word in log[0]["topics"][1:]]
            == [loan, int.from_bytes(pool, "big"), int(actor, 16)]
            and decode(["address", "uint256"], bytes.fromhex(log[0]["data"][2:])) == (USDG, paid),
            "credit settlement event differs from measured quote")
    require(decode(["uint256"] if buying else ["uint256", "uint256"], bytes.fromhex(trace["output"][2:]))
            == ((paid,) if buying else (loan, paid)), "credit return differs from measured quote")
    collateral = effect["collateral"]
    require(type(collateral) is int and collateral > 0 and effect["lockedAfter"] - effect["lockedBefore"]
            == (collateral if operation == 0 else -collateral if operation == 1 else 0),
            "credit collateral effect differs")
    if operation == 2:
        require(effect["maturityAfter"] - effect["maturityBefore"] == 30 * 86400,
                "credit extension did not add its quoted term")
    return gas


def _setup(directory, evidence, market, original, opened, size):
    labels = ("wallet-basket-prepare", "wallet-basket-finalize", "wallet-conversion-market",
              "credit-seed-holder", "credit-seed-buyer", "credit-revoke-distributor")
    if size == 4:
        labels += ("credit-preset-buy", "credit-preset-sell", "credit-swaps-pause", "credit-swaps-unpause",
                   "credit-quarantine", "credit-release-quarantine", "credit-exit-only", "credit-impair")
    if size == 2:
        labels += ("credit-retire-market",)
    # Evidence is scoped to this branch so identical fixture labels cannot substitute across sizes.
    branch = _Evidence(directory / "setup")
    anchors = _case_anchor(branch.root, labels, branch)
    for name, checksum in branch.files.items():
        evidence.files[directory.name + "/setup/" + name] = checksum
    commitments = {}
    for label, row in anchors.items():
        if label.startswith("credit-seed-"):
            require(_address(row["to"]) == market["zap"], "credit shares were not acquired through the real zap")
            continue
        receipt = branch.read(row["receiptFile"])
        require(_address(receipt["to"]) == _address(original["owner"])
                and _address(row["sender"]) == _address(original["owner"])
                and _address(row["to"]) == (market["hook"] if label.startswith("credit-preset-") else market["core"]),
                "credit fixture governance does not bind the deployed Safe")
        if label.startswith("credit-preset-"):
            require(row["calldata"][:10] == _sig("setPreset(bytes32,bool," + CONVERSION_ROUTE + "[])")[:10],
                    "credit preset does not bind the hook setter")
            pool, buying, routes = decode(
                ["bytes32", "bool", CONVERSION_ROUTE + "[]"], bytes.fromhex(row["calldata"][10:]))
            require("0x" + pool.hex() == market["conversionPool"] and buying == label.endswith("-buy"),
                    "credit preset market or direction differs")
            commitment = keccak(encode([CONVERSION_ROUTE + "[]"], [routes]))
            topic = _sig("BasketConversionPresetSet(bytes32,bool,bytes32)")
            logs = [log for log in receipt["logs"] if log["address"].lower() == market["hook"]
                    and log["topics"][0] == topic]
            require(len(logs) == 1 and logs[0]["topics"][1] == market["conversionPool"]
                    and int(logs[0]["topics"][2], 16) == buying and bytes.fromhex(logs[0]["data"][2:]) == commitment,
                    "credit preset hash differs from the mined hook event")
            commitments[buying] = commitment
    require(_receipt_block(anchors["credit-revoke-distributor"]) == opened, "credit branch setup checkpoint drift")
    return commitments


def _branch(evidence, size, candidate, original, anchor):
    case = f"credit-{size}"
    report = evidence.read(case + "/summary.json")
    market, effects = report["fixture"], report["effects"]
    direct_pools = _fixture(market, candidate, original, size)
    successes, failures = _matrix(size)
    require(set(effects) == set(successes) | set(failures) and report["startBlock"] == anchor
            and report["core"] == market["core"] and report["openLoans"] == 0,
            "credit branch baseline, operation coverage or closing loans differ")
    opened = report["openedBlock"]
    commitments = _setup(evidence.root / case, evidence, market, original, opened, size)
    files = sorted((evidence.root / case).glob("[0-9]*.json"))
    require(len(files) == report["receipts"], "credit receipt count differs")
    seq = 0
    seen, hashes, gas, kinds = set(), set(), {}, set()
    latest = opened
    known_blocks = {_block(opened): opened["hash"], _block(anchor): anchor["hash"]}
    for path in files:
        seq += 1
        row = evidence.read(f"{case}/{path.name}")
        _check_mined(row)
        receipt = row["receipt"]
        height = _number(receipt["blockNumber"])
        latest = _receipt_block(receipt) if height > _block(latest) else None
        require(latest is not None and path.name == f"{seq:05}.json" and row["sequence"] == seq
                and receipt["transactionHash"] not in hashes, "credit receipts are unordered or repeated")
        hashes.add(receipt["transactionHash"])
        known_blocks[height] = receipt["blockHash"]
        label = row["kind"]
        kinds.add(label)
        if label not in effects:
            require(receipt["status"] == "0x1", "unexpected credit branch revert")
            continue
        require(label not in seen, "duplicate credit operation")
        seen.add(label)
        operation, error = failures[label] if label in failures else (successes[label], None)
        effect = effects[label]
        inline = market["routes"] if label in COMMON else None
        commitment = commitments[operation != 0] if label in ("preset-borrow", "preset-extend", "preset-repay") else None
        used = _execution(row, effect, market, operation, error, inline=inline, commitment=commitment)
        if error is None:
            signature = CREDIT_SIGNATURES[operation]
            gas[signature] = max(gas.get(signature, 0), used)
    require(seen == set(effects) and latest == report["endBlock"] and report["reverted"] == len(failures)
            and {"borrow", "repay", "redeem"}.issubset(kinds), "credit receipt matrix is incomplete")
    require(effects["third-party-repay"]["actor"] != effects["third-party-repay"]["borrower"],
            "third-party credit payment used the borrower")
    require(all(effects[name]["poolSwaps"] == direct_pools for name in COMMON),
            "credit baseline swap sequence omits the liquidity routes")
    if size == 4:
        require(all(effects[name]["preset"] and len(effects[name]["poolSwaps"]) == size + 1
                    for name in ("preset-borrow", "preset-extend", "preset-repay")),
                "credit preset cases must exercise multiple hops")
        require(effects["impaired-repay"]["skippedAssets"] == market["assets"][-1:]
                and effects["impaired-repay"]["poolSwaps"] == direct_pools[:-1]
                and {"recover", "fund", "claim-direct"}.issubset(kinds), "credit recovery or impaired accounting missing")
    _check_case_views(evidence, case, report, market["core"], known_blocks)
    return dict(receipts=len(files), reverted=len(failures), maxGas=gas)


def check_credit_cases(run, candidate, original, anchor):
    evidence = _Evidence(Path(run) / "credit-cases")
    result = dict(core=_address(original["diamond"]), postUpgradeBlock=anchor,
                  cases={f"credit-{size}": _branch(evidence, size, candidate, original, anchor) for size in SIZES},
                  sha256=evidence.digest())
    validate_credit_summary(result, original["diamond"], anchor)
    return result
