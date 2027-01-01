"""Bind mandatory USDG credit evidence to the upgraded Robinhood Diamond."""

import json
from pathlib import Path

from eth_abi import decode, encode
from eth_utils import keccak

from execution_evidence import calls, require, validate_view
from packed_amounts import unpack_amounts
from phase_two_pin import (
    BORROW_SIGNATURE, CONVERSION_ROUTE, CREDIT_ARGUMENTS, CREDIT_FEE_SETTER, CREDIT_FEE_VIEW, CREDIT_SIGNATURES,
    DEFAULT_CREDIT_FEE_SPLIT, DRAW_EVENT, ROOT, USDG_ALLOWANCE_ERROR, conversion_route_bytes,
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
    "selective-borrow": 0, "selective-increase": 0, "selective-repay-partial": 1,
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
    "quote-allowance": (1, USDG_ALLOWANCE_ERROR),
    "third-party-extension": (2, "UnauthorizedBorrower(uint256,address)"),
    "expired-loan-extend": (2, "LoanExpired(uint256,uint40)"),
    "selective-stale-backing-consent": (0, "ReleasedBackingLimitExceeded(address,uint256,uint256)"),
}
KEY = "(address,address,uint24,int24,address)"
USDG = "0x5fc5360d0400a0fd4f2af552add042d716f1d168"
REAL_POOL_MANAGER = "0x8366a39cc670b4001a1121b8f6a443a643e40951"
GAS_CAP = 2**24 * 9 // 10
SWAP = "swap(" + KEY + ",(bool,int256,uint160),bytes)"
EVENTS = ("LoanBorrowedToQuote", "LoanRepaidWithQuote", "LoanExtendedWithQuote")
CREDIT_FEE_OPERATIONS = (
    {BORROW_SIGNATURE, CREDIT_SIGNATURES[0]},
    {"extend(uint256,bytes)", CREDIT_SIGNATURES[2]},
    {"recover(uint256)"},
)
CREDIT_FEE_EVENT = "BasketCreditFeeDistributed(uint256,uint256,address,uint8,uint256,uint256,uint256,uint256)"
CUSTOM_CREDIT_FEE_SPLIT = (4000, 3000)
UNAUTHORIZED_SETTER = "NotContractOwner(address,address)"
FEE_CUSTODY = keccak(text="statics.custody.account.fees")
STAKER_ELIGIBILITY_VIEW = "canAccrueStakerRewards(address)"
STAKER_DUST_EVENT = "RewardAssetDustRouted(address,uint256)"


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
        require(set(row) == {"receipts", "reverted", "maxGas", "feeKinds"}
                and _natural(row["receipts"]) and row["receipts"] >= len(successes) + len(failures) + 4
                and row["reverted"] == len(failures) + (size == 4)
                and row["feeKinds"] == ([0, 1, 2] if size == 4 else [0, 1]), "incomplete credit coverage")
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


def validate_credit_effects(effects, market, direct_pools, *, extended):
    require(effects["third-party-repay"]["borrower"] == market["buyer"]
            and effects["third-party-repay"]["actor"] == market["holder"]
            and market["holder"] != market["buyer"],
            "third-party credit payment used the borrower")
    require(all(effects[name]["poolSwaps"] == direct_pools for name in COMMON),
            "credit baseline swap sequence omits the liquidity routes")
    if extended:
        require(all(effects[name]["preset"] and len(effects[name]["poolSwaps"]) == len(market["assets"]) + 1
                    for name in ("preset-borrow", "preset-extend", "preset-repay")),
                "credit preset cases must exercise multiple hops")
        require(effects["impaired-repay"]["skippedAssets"] == market["assets"][-1:]
                and effects["impaired-repay"]["poolSwaps"] == direct_pools[:-1],
                "credit impaired accounting missed the surviving constituent routes")


RECOVERY_ORDER = (
    "selective-recover-a-first", "selective-recover-b-second", "selective-recover-b-first", "selective-recover-a-second",
)


def _check_recovery_order(recoveries, market):
    require(tuple(recoveries) == RECOVERY_ORDER, "missing ordered selective recovery receipts")
    burns, owners, ids = [], [], []
    for receipt in recoveries.values():
        settled, = _logs(receipt, market["core"], "LoanRecovered(uint256,address,uint256,address,uint256,uint256)")
        closed, = _logs(receipt, market["core"], "LoanClosed(uint256,address,uint256)")
        require(settled["topics"][1:] == closed["topics"][1:], "recovery closed a different loan")
        loan, owner, basket = (int(value, 16) for value in settled["topics"][1:])
        require(basket == market["basketId"], "recovery used a different basket")
        ids.append(loan)
        owners.append(owner)
        _, burn, _ = decode(["address", "uint256", "uint256"], bytes.fromhex(settled["data"][2:]))
        actual = [int(log["data"], 16) for log in _logs(receipt, market["basket"], "Transfer(address,address,uint256)")
                  if int(log["topics"][1], 16) == owner and int(log["topics"][2], 16) == 0]
        require(actual == ([burn] if burn else []), "recovery burn differs from the token receipt")
        burns.append(burn)
    left_first, left_second, right_first, right_second = burns
    require(left_first > 0 == left_second and 0 < right_first < left_first and right_second > 0
            and left_first + left_second == right_first + right_second
            and owners == [int(market["buyer"], 16)] * 2 + [int(market["holder"], 16)] * 2
            and len(set(ids)) == 4, "selective recovery orders did not conserve the same burn")


def _execution(row, effect, market, operation, error, *, inline=None, commitment=None):
    receipt, tx, trace = (row[key] for key in ("receipt", "transaction", "trace"))
    signature = CREDIT_SIGNATURES[operation]
    require(receipt["to"].lower() == market["core"] and tx["input"][:10] == _sig(signature)[:10]
            and receipt["transactionHash"] == effect["transactionHash"] and effect["operation"] == operation
            and receipt["from"].lower() == effect["actor"] in (market["holder"], market["buyer"]),
            "USDG credit receipt selector, sender or target drift")
    pool, value, *arguments = decode(CREDIT_ARGUMENTS[operation], bytes.fromhex(tx["input"][10:]))
    deadline, limit, limits, preset, routes = arguments[-1]
    selected = None
    if operation == 0:
        basket, increase, loan_id, gross, _, _ = value
        require(basket == market["basketId"] and (increase or loan_id == 0), "credit draw identity differs")
        selected = unpack_amounts(gross, len(market["assets"]))
    elif operation == 1:
        selected = unpack_amounts(arguments[0], len(market["assets"]))
    require("0x" + pool.hex() == market["conversionPool"], "credit called a different conversion market")
    bound_amounts = unpack_amounts(limits, len(market["assets"]))
    if selected:
        require(all(amount or not bound for amount, bound in zip(selected, bound_amounts)),
                "credit skipped leg has a nonzero route bound")
        if not any(preset):
            require(all(bool(amount) == bool(path[0]) for amount, path in zip(selected, routes)),
                    "credit inline selection differs from its packed vector")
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
        if error == USDG_ALLOWANCE_ERROR:
            require(any(
                call.get("to", "").lower() == USDG and call.get("from", "").lower() == market["zap"]
                and call.get("input", "")[:10] == _sig("transferFrom(address,address,uint256)")[:10]
                and call.get("error") and call.get("output") == _sig(error)[:10]
                for _, call, _ in calls(trace)), "allowance rejection did not originate from real USDG payment")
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
    if selected:
        require(tuple(effect["selected"]) == tuple(selected), "credit receipt selection differs from input")
        if operation == 0 and increase:
            require(loan_id == loan, "credit increase selected a different loan")
        shifts = {}
        for change in _logs(receipt, market["core"], "LoanPrincipalChanged(uint256,address,uint256,address,uint256,uint256)"):
            require([int(word, 16) for word in change["topics"][1:]] ==
                    [loan, int(effect["borrower"], 16), market["basketId"]], "credit principal event identity differs")
            asset, old, current = decode(["address", "uint256", "uint256"], bytes.fromhex(change["data"][2:]))
            require(asset not in shifts, "credit principal event repeated a constituent")
            shifts[asset] = current - old
        require(shifts == {asset: amount * (1 if operation == 0 else -1)
                           for asset, amount in zip(market["assets"], selected) if amount},
                "credit principal events differ from selected debt change")
    require(type(collateral) is int and collateral >= 0 and effect["lockedAfter"] - effect["lockedBefore"]
            == (collateral if operation == 0 else -collateral if operation == 1 else 0),
            "credit collateral effect differs")
    if operation == 2:
        require(effect["maturityAfter"] - effect["maturityBefore"] == 30 * 86400,
                "credit extension did not add its quoted term")
    return gas


def _fee_execution(row, market, allocation):
    receipt, tx = row["receipt"], row["transaction"]
    selected = tx["input"][:10]
    kind = next((kind for kind, signatures in enumerate(CREDIT_FEE_OPERATIONS)
                 if selected in {_sig(signature)[:10] for signature in signatures}), None)
    report = row.get("creditFees")
    direct = {"borrow": 0, "extend": 1, "recover": 2}
    if row["kind"] in direct and receipt["status"] == "0x1":
        require(kind == direct[row["kind"]], "credit fee direct selector differs")
    if kind is None or receipt["status"] != "0x1":
        require(report is None, "unrelated or reverted call reported credit fees")
        return None
    require(receipt["to"].lower() == market["core"]
            and report and report["kind"] == kind and tuple(report["allocation"]) == allocation
            and set(report["assets"]) <= set(market["assets"]), "credit fee operation or policy differs")
    fee_logs = _logs(receipt, market["core"], CREDIT_FEE_EVENT)
    require(len(fee_logs) == len(report["assets"]), "credit fee event coverage differs")
    burns = [log for log in _logs(receipt, market["basket"], "Transfer(address,address,uint256)")
             if int(log["topics"][2], 16) == 0]
    require(len(burns) <= (1 if kind == 2 else 0)
            and (not burns or all(receipt["logs"].index(log) > receipt["logs"].index(burns[0]) for log in fee_logs)),
            "unexpected credit burn or fee ordering")
    burned = int(burns[0]["data"], 16) if burns else 0
    for log in fee_logs:
        loan, basket, asset = (int(value, 16) for value in log["topics"][1:])
        require(basket == market["basketId"], "credit fee on another basket")
        asset = f"0x{asset:040x}"
        fee = report["assets"].get(asset, {})
        require(set(fee) == {"gross", "holders", "stakers", "treasury", "caller", "holderWeight",
                             "stakerEligible", "loanId", "books"} and type(fee["stakerEligible"]) is bool
                and all(_natural(value) for key, value in fee.items() if key not in ("stakerEligible", "books")),
                "invalid credit fee accounting row")
        gross, caller = fee["gross"], fee["caller"]
        holders = gross * allocation[0] // 10_000 if fee["holderWeight"] else 0
        stakers = gross * allocation[1] // 10_000 if fee["stakerEligible"] else 0
        require(gross > 0 and (loan, holders, stakers, gross - holders - stakers) ==
                (fee["loanId"], fee["holders"], fee["stakers"], fee["treasury"])
                and decode(["uint8", "uint256", "uint256", "uint256", "uint256"], bytes.fromhex(log["data"][2:])) ==
                (kind, gross, holders, stakers, fee["treasury"]), "credit fee distribution or rounding differs")
        books = fee["books"]
        principal = books["principal"]
        staker_dust = sum(int(entry["data"], 16) for entry in _logs(receipt, market["core"], STAKER_DUST_EVENT)
                          if int(entry["topics"][1], 16) == int(asset, 16))
        expected_physical = gross - principal if kind == 0 else gross if kind == 1 else -caller
        entitlements, recovery = 0, 0
        for movement in _logs(receipt, market["core"], "ReleasedBackingChanged(uint256,address,address,uint256,uint256,uint256,uint256)"):
            if int(movement["topics"][3], 16) != int(asset, 16):
                continue
            old, new, before, after = decode(["uint256"] * 4, bytes.fromhex(movement["data"][2:]))
            entitlements += new - old
            recovery += after - before
        bundle = market["bundleAmounts"][market["assets"].index(asset)]
        expected_vault = -burned * bundle // 10**18 - principal + entitlements - recovery
        require((principal >= 0 if kind == 0 else principal == 0 if kind == 1 else principal <= 0)
                and books == dict(indexed=holders, holderReserve=holders, stakerReserve=stakers - staker_dust,
                                  treasury=fee["treasury"] + staker_dust, feeCustody=stakers + fee["treasury"],
                                  globalReserved=expected_physical, physical=expected_physical,
                                  vault=expected_vault, recovery=recovery, principal=principal),
                "credit fee custody or reserve deltas differ")
        if kind:
            signature = ("LoanExtensionFeePaid(uint256,address,uint256,address,uint256,uint256)" if kind == 1 else
                         "RecoveryPenaltyDistributed(uint256,address,uint256,address,uint256,uint256,uint256)")
            values = [decode(["address"] + ["uint256"] * (2 if kind == 1 else 3), bytes.fromhex(payment["data"][2:]))
                      for payment in _logs(receipt, market["core"], signature)
                      if int(payment["topics"][1], 16) == loan and int(payment["topics"][3], 16) == basket]
            paid, = [values for values in values if values[0] == asset]
            if kind == 1:
                _, minimum, received = paid
                require(0 < minimum == gross == received and caller == 0, "extension missed the full payment")
            else:
                require(caller == (gross + caller) * 2_000 // 10_000
                        and paid == (asset, caller, caller, gross), "recovery used the wrong penalty")
        else:
            origin, = _logs(receipt, market["core"], DRAW_EVENT)
            require(caller == 0 and int(origin["topics"][1], 16) == loan, "origination fee identifies another loan")
    require({f"0x{int(log['topics'][3], 16):040x}" for log in fee_logs} == set(report["assets"]),
            "credit fee underlying was omitted or counted twice")
    return kind


def _logs(receipt, emitter, event):
    return [log for log in receipt["logs"] if log["address"].lower() == emitter and log["topics"][0] == _sig(event)]


def validate_staker_baseline(eligibility):
    require(len(eligibility) == 4 and all(type(available) is bool for available in eligibility)
            and all(eligibility[:2]) and not all(eligibility[2:]),
            "credit branch needs two eligible opted-in assets and an independently unavailable staker leg")


def _staker_baseline(branch, market, opened):
    selector = _sig(STAKER_ELIGIBILITY_VIEW)[:10]
    views = [row for row in branch.rows("observed-views.jsonl") if row["selector"] == selector]
    assets = market["assets"]
    require(len(views) == len(assets), "missing constituent staker eligibility views")
    eligibility = []
    for asset, view in zip(assets, views):
        validate_view(branch.root, view)
        branch.read(view["blockFile"])
        require(view["status"] == "0x1" and _receipt_block(view) == opened
                and _address(view["to"]) == market["core"]
                and view["request"]["data"] == selector + encode(["address"], [asset]).hex(),
                "credit staker eligibility was read for another asset or checkpoint")
        eligibility.append(decode(["bool"], bytes.fromhex(view["result"][2:]))[0])
    validate_staker_baseline(eligibility)
    require(market["stakerEligibility"] == eligibility, "credit branch staker eligibility differs from saved views")
    return eligibility


def _setup(directory, evidence, market, original, opened, size):
    labels = ("wallet-basket-prepare", "wallet-basket-finalize", "wallet-conversion-market",
              "credit-seed-holder", "credit-seed-buyer", "credit-revoke-distributor")
    if size == 4:
        labels += ("credit-preset-buy", "credit-preset-sell", "credit-swaps-pause", "credit-swaps-unpause",
                   "credit-quarantine", "credit-release-quarantine", "credit-exit-only", "credit-impair",
                   "credit-global-policy-zero", "credit-stake-reward-assets", "credit-policy-change",
                   "credit-policy-restore")
    if size == 2:
        labels += ("credit-retire-market",)
    # Evidence is scoped to this branch so identical fixture labels cannot substitute across sizes.
    branch = _Evidence(directory / "setup")
    anchors = _case_anchor(branch.root, labels, branch)
    eligibility = _staker_baseline(branch, market, opened) if size == 4 else None
    for name, checksum in branch.files.items():
        evidence.files[directory.name + "/setup/" + name] = checksum
    commitments, policy_heights = {}, {}
    for label, row in anchors.items():
        if label.startswith("credit-seed-"):
            require(_address(row["to"]) == market["zap"], "credit shares were not acquired through the real zap")
            continue
        receipt = branch.read(row["receiptFile"])
        if label == "credit-stake-reward-assets":
            require(_address(row["sender"]) == market["holder"] and _address(row["to"]) == market["core"]
                    and row["calldata"][:10] == _sig("createAndStake(uint256,address,address[])")[:10],
                    "credit stake does not use the real holder and Diamond")
            stake, beneficiary, assets = decode(
                ["uint256", "address", "address[]"], bytes.fromhex(row["calldata"][10:]))
            log, = _logs(receipt, market["core"], "StakingPositionCreated(uint256,address,uint256)")
            require(stake == 10**18 and beneficiary == market["holder"] and assets == tuple(market["assets"][:2])
                    and int(log["topics"][1], 16) == market["position"], "credit stake opts into different assets")
            continue
        require(_address(receipt["to"]) == _address(original["owner"])
                and _address(row["sender"]) == _address(original["owner"])
                and _address(row["to"]) == (market["hook"] if label.startswith("credit-preset-") else market["core"]),
                "credit fixture governance does not bind the deployed Safe")
        if label == "credit-global-policy-zero":
            require(row["calldata"] == _sig("setNonSwapStakerShareBps(uint16)")[:10] + encode(["uint16"], [0]).hex(),
                    "unrelated non-swap policy did not change")
        if label in ("credit-policy-change", "credit-policy-restore"):
            old, new = (DEFAULT_CREDIT_FEE_SPLIT, CUSTOM_CREDIT_FEE_SPLIT)
            if label.endswith("restore"):
                old, new = new, old
            require(row["calldata"] == _sig(CREDIT_FEE_SETTER)[:10] + encode(["uint16"] * 2, new).hex(),
                    "Safe sent a different credit allocation")
            log, = _logs(receipt, market["core"], "BasketCreditFeeAllocationSet(uint16,uint16,uint16,uint16)")
            require(decode(["uint16"] * 4, bytes.fromhex(log["data"][2:])) == (*old, *new),
                    "credit allocation policy event differs")
            policy_heights[label] = _number(receipt["blockNumber"])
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
    return commitments, policy_heights, eligibility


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
    commitments, policy_heights, eligibility = _setup(evidence.root / case, evidence, market, original, opened, size)
    files = sorted((evidence.root / case).glob("[0-9]*.json"))
    require(len(files) == report["receipts"], "credit receipt count differs")
    seq = 0
    seen, hashes, gas, kinds, fee_kinds = set(), set(), {}, set(), set()
    latest = opened
    recoveries = {}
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
        if label in RECOVERY_ORDER:
            require(label not in recoveries and receipt["status"] == "0x1", "duplicate or failed selective recovery")
            recoveries[label] = receipt
        custom = size == 4 and policy_heights["credit-policy-change"] < height < policy_heights["credit-policy-restore"]
        allocation = CUSTOM_CREDIT_FEE_SPLIT if custom else DEFAULT_CREDIT_FEE_SPLIT
        fee_kind = _fee_execution(row, market, allocation)
        if fee_kind is not None:
            fee_kinds.add(fee_kind)
            fees = row["creditFees"]["assets"]
            if size == 4 and label in ("quote-borrow", "quote-extend", "recover", "overlapping-borrow"):
                require(custom == (label == "overlapping-borrow"), "changed credit policy missed its origination")
                require(all(bool(fee["holderWeight"]) == (label != "quote-borrow")
                            and fee["stakerEligible"] == eligibility[index]
                            for index, fee in enumerate(fees[asset] for asset in market["assets"])),
                        "credit matrix does not exercise the independent eligibility paths")
        if label == "credit-staker-claim":
            require(size == 4 and receipt["to"].lower() == market["core"] and receipt["from"].lower() == market["holder"]
                    and row["transaction"]["input"][:10] == _sig("claimRewards(uint256,address[],address,uint256[])")[:10],
                    "credit staker claim uses a different position or actor")
            position, assets, payee, amounts = decode(
                ["uint256", "address[]", "address", "uint256[]"], bytes.fromhex(row["transaction"]["input"][10:]))
            require(position == market["position"] and assets == (market["assets"][0],)
                    and payee == market["holder"] and len(amounts) == 1 and amounts[0] > 0,
                    "credit staker claim does not use the recorded reward position")
            payouts = [log for log in _logs(receipt, assets[0], "Transfer(address,address,uint256)")
                       if [int(word, 16) for word in log["topics"][1:]] ==
                       [int(market["core"], 16), int(payee, 16)]]
            require(len(payouts) == 1 and int(payouts[0]["data"], 16) == amounts[0],
                    "credit staker claim does not pay its recorded amount")
        if label == "credit-policy-not-owner":
            require(size == 4 and receipt["status"] == "0x0" and receipt["from"].lower() == market["buyer"]
                    and receipt["to"].lower() == market["core"] and row["expected"] == UNAUTHORIZED_SETTER
                    and row["transaction"]["input"][:10] == _sig(CREDIT_FEE_SETTER)[:10]
                    and _revert(row, receipt) == _sig(UNAUTHORIZED_SETTER)[:10]
                    + encode(["address"] * 2, [market["buyer"], original["owner"]]).hex(),
                    "credit allocation did not enforce Diamond ownership")
            continue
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
    require(seen == set(effects) and latest == report["endBlock"] and report["reverted"] == len(failures) + (size == 4)
            and {"borrow", "repay", "redeem"}.issubset(kinds), "credit receipt matrix is incomplete")
    validate_credit_effects(effects, market, direct_pools, extended=size == 4)
    if size == 4:
        _check_recovery_order(recoveries, market)
        require({"recover", "extend", "fund", "claim-direct", "credit-staker-claim",
                 "credit-policy-not-owner", "selective-offset", "selective-claim-released",
                 "selective-sync-credit", "selective-close-impaired"}.issubset(kinds), "credit recovery accounting missing")
    _check_case_views(evidence, case, report, market["core"], known_blocks)
    policy_view, = [view for view in evidence.rows(f"{case}/observed-views.jsonl")
                    if view["selector"] == _sig(CREDIT_FEE_VIEW)[:10]]
    require(policy_view["request"]["data"] == _sig(CREDIT_FEE_VIEW)[:10]
            and decode(["uint16"] * 2, bytes.fromhex(policy_view["result"][2:])) == DEFAULT_CREDIT_FEE_SPLIT
            and _receipt_block(policy_view) == opened, "credit allocation default was not observed at branch setup")
    return dict(receipts=len(files), reverted=report["reverted"], maxGas=gas, feeKinds=sorted(fee_kinds))


def check_credit_cases(run, candidate, original, anchor):
    evidence = _Evidence(Path(run) / "credit-cases")
    result = dict(core=_address(original["diamond"]), postUpgradeBlock=anchor,
                  cases={f"credit-{size}": _branch(evidence, size, candidate, original, anchor) for size in SIZES},
                  sha256=evidence.digest())
    validate_credit_summary(result, original["diamond"], anchor)
    return result
