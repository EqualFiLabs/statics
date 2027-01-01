"""Qualification witnesses for named behaviors in the single Phase 2 rehearsal."""

from collections import Counter
from hashlib import sha256
from importlib import import_module
from pathlib import Path
import re

from eth_abi import decode

from accounting_outcomes import BASKET_FLASH, REBALANCE_LP, TRANSFER_FROM
from coverage_markets import FORFEIT, GAUGE_CHECKPOINT
from credit_evidence import (
    COMMON, CUSTOM_CREDIT_FEE_SPLIT, FAILURES, SUCCESSES, validate_credit_effects,
    _execution as check_credit_execution, _fee_execution as check_credit_fee, _fixture as check_credit_fixture,
)
from execution_evidence import calls, read_inside, require, validate_rollback
from lifecycle_outcomes import PUBLIC_SWAP
from native_lifecycle import SETTLE_POL
from outcome_properties import property_map
from outcome_retries import (
    NATIVE_BETWEEN_SWAPS, NATIVE_OPENING_SWAPS, NATIVE_POL_STAGES, RETRY_ROLLBACK_FIELDS, STATICS_FORFEIT_CASES,
    check_accounting_retries, check_lifecycle_retries, check_retry_scope,
)
from outcome_validation import (
    bound_case, check_result, input_args, ordered, row_for_receipt, same_call, signature_types, transfers, typed_revert,
)
from phase_two_pin import (
    BORROW_LP_SIGNATURE, CANDIDATE_ROLES, CONVERSION_ZAP_ARGS, CREDIT_SIGNATURES, DEFAULT_CREDIT_FEE_SPLIT, REPAY_SIGNATURE,
)
from packed_amounts import unpack_amounts
from phase_two_runtime import BASKET, FIELDS, GENERAL, KEY, LAUNCH, event_words, keccak
from selector_evidence import (
    RETRY_REVERTED_SIGNATURES, _qualified_references, _transaction_files, _witness_key, jsonl, selector,
)
from wallet_evidence import _check_mined

OWNER = "NotContractOwner(address,address)"
INACTIVE = "BasketNotActive(uint256,uint8)"
CREATOR = "OnlyPoolCreator(address,address)"
SETTLEMENT = "OnlyRegisteredBasketHook(address,address)"
ARBITRAGE = "InvalidArbitrageSettlement()"
MINT = "mint(uint256,uint256,address,bytes)"
REDEEM = "redeem(uint256,uint256,address,bytes)"
IMPAIRED = "redeemImpaired(uint256,uint256,address,bytes)"
CLAIM = "claimBasketHolderRewards(uint256,uint32)"
CLAIM_FOR = "claimBasketHolderRewardFor(uint256,address,address)"
FUND = "fundBasketHolderRewards(uint256,address,uint256)"
BATCH = "claimForMany(uint256,address,address[])"
PREPARE = f"prepareBasketToken({BASKET},{LAUNCH},uint256[],uint256,uint256)"
FINALIZE = f"createBasketPrepared({BASKET},{LAUNCH},uint256[],uint256,bytes32)"
CONTINUE = f"continueBasketLaunch(uint256,{LAUNCH},uint256[],uint256,uint256)"
CREATE_POOL = f"createPool({GENERAL},bytes)"
CREATOR_CLAIM = "claimCreatorRevenue(bytes32,address,address,uint256)"
ACTIVATE_POL = "activateProtocolPoolPol(bytes32)"
FLASH = "flashLoanAsset(address,uint256,address,bytes)"
BORROW_LP = BORROW_LP_SIGNATURE
FUNDING_UNAVAILABLE = "BasketHolderRewardFundingUnavailable(uint256,address)"
GLOBAL_CLAIM = "claimRewards(uint256,address[],address,uint256[])"
LP_CLAIM = "claimLpRewards(uint256,bytes32,uint8[],uint256[],address)"
ALLOCATOR_CLAIM = "claimGaugeAllocatorRewards(uint256,bytes32,uint8[],uint256[],address)"
GENESIS_BATCH = "claimAllGenesisRewards(uint256[],address)"
VENUE_SWAP = f"swapExactInputSingle(({KEY},bool,uint128,uint128,bytes),uint256)"
POOL_FUND = "fundPoolReward(bytes32,uint8,uint256,uint40,uint16)"
UNSTAKE = "unstake(uint256,uint256,address)"
RECONCILE = "reconcilePoolRewardSurplus(bytes32,uint8)"
LIQUIDITY_DECREASE = "decreaseLiquidity(uint256,bytes32,(uint128,uint256,uint256,uint256))"
LIQUIDITY_EXIT = "exitLiquidity(uint256,bytes32,uint256,uint256,uint256)"
POL_REBALANCE = (
    "rebalanceProtocolPolPositions((bytes32,(uint256,uint256,uint256)[],"
    "(int24,int24,uint128,uint256,uint256)[],uint256,uint256,uint256))"
)
POOL_FINALIZE = "finalizeGeneralPoolDecommission(bytes32)"
CANCEL_LAUNCH = "cancelBasketLaunch(uint256)"
CREATE_CONVERSION = "createBasketConversionMarket(uint256,address,uint256,uint256)"
ACCEPT_CREATOR = "acceptPoolCreator(bytes32)"
REPLACE_CONTROLLER = "replacePermissionedPoolController(bytes32,address,address,uint256,uint256,bytes32,bytes)"
GENESIS_REGISTER = "registerGenesis(uint256)"
PUBLIC_SETTLE = "settlePublicSwapRewards(address,uint256)"
POL_CLOSE = "closeProtocolPolPosition(uint256,uint256,uint256,uint256)"
BOUNDARY_CASES = tuple(f"accounting-gauge-{stage}-boundary" for stage in ("before", "at", "after"))

MAIN_CASES = {
    "general-zero-fee": (CREATE_POOL, OWNER),
    "general-unauthorized-creator": (CREATE_POOL, "InvalidCreatorAuthorization(address)"),
    "general-create": (CREATE_POOL, None),
    "basket-prepare-gate": (PREPARE, "PermissionlessPoolCreationDisabled()"),
    "basket-config-mismatch": (FINALIZE, "PreparationIntentMismatch()"),
    "basket-expired": (FINALIZE, "LaunchDeadlineExpired(uint256,uint256)"),
    "basket-finalize": (FINALIZE, None),
    "basket-finalize-replay": (FINALIZE, "PreparationIntentMismatch()"),
    "basket-exit-mint": (MINT, INACTIVE),
    "basket-exit-redeem": (REDEEM, None),
    "basket-unwind": ("unwindBasketLiquidity(uint256,address)", None),
    "basket-unwind-replay": ("unwindBasketLiquidity(uint256,address)", "BasketLiquidityAlreadyUnwound(uint256,address)"),
    "distributor-owner": ("setBasketDistributor(uint256,address,bool)", OWNER),
    "distributor-add": ("setBasketDistributor(uint256,address,bool)", None),
    "settlement-forged": ("authorizeBasketPoolSettlement(bytes32,int256,uint8)", SETTLEMENT),
    "basket-claim-forged": ("authorizeBasketPoolClaim(bytes32,address,address,uint256)", SETTLEMENT),
    "staged-unauthorized": (CONTINUE, "OnlyBasketLaunchCreator()"),
    "staged-terms-changed": (CONTINUE, "PreparationIntentMismatch()"),
    "staged-complete": (CONTINUE, None),
    "staged-replay": (CONTINUE, "InvalidBasketLaunchState()"),
    "market-gate": ("createBasketMarket((address,address,uint24,int24,uint160,uint256,uint256,bool))",
                    "PermissionlessMarketCreationDisabled()"),
    "market-creator-denied": (CREATOR_CLAIM, CREATOR),
    "market-creator-claim-first": (CREATOR_CLAIM, None),
    "market-pol-creator-denied": (ACTIVATE_POL, CREATOR),
    "market-pol-creator-activate": (ACTIVATE_POL, None),
    "market-unwind": ("unwindBasketMarket(bytes32)", None),
    "market-unwind-replay": ("unwindBasketMarket(bytes32)", "BasketMarketNotActive(bytes32)"),
    "pol-activation-wrong-fee": (ACTIVATE_POL, "IncorrectProtocolPolActivationFee(uint256,uint256)"),
    "pol-activate": (ACTIVATE_POL, None),
    "pol-activation-replay": (ACTIVATE_POL, "ProtocolPolAlreadyActivated(bytes32)"),
    "composition-flash-fee-denied": ("setSingleAssetFlashFeeBps(uint16)", OWNER),
    "composition-flash-single": (FLASH, None),
    "composition-flash-liquidity-cap": (FLASH, "InsufficientFlashLiquidity(address,uint256,uint256)"),
    "composition-borrow-pool-count": (BORROW_LP, "InvalidPoolCount(uint256,uint256)"),
    "composition-borrow-and-provide": (BORROW_LP, None),
    "composition-borrow-repay": (REPAY_SIGNATURE, None),
    "composition-arbitrage-begin-denied": ("beginBasketArbitrage(uint256,uint256,address)", ARBITRAGE),
    "composition-arbitrage-input-denied": ("settleBasketArbitrageInput(address,address,uint256)", ARBITRAGE),
    "composition-arbitrage-output-denied": ("settleBasketArbitrageOutput(address,address,uint256)", ARBITRAGE),
    "composition-arbitrage-end-denied": ("endBasketArbitrage()", ARBITRAGE),
    "genesis-recovery-caller-rejected": ("onGenesisRecovery(uint256,address)", "UnauthorizedGenesis(address)"),
    "genesis-treasury-caller-rejected": ("claimGenesisTreasuryRewards(address,address)", "UnauthorizedTreasury(address)"),
    "genesis-claim-treasury": ("claimGenesisTreasuryRewards(address,address)", None),
    "genesis-claim-owner": ("claimGenesisOwnerRewards(address,address)", None),
    "genesis-accept-distributor": ("acceptGenesisDistributorRole()", None),
    "genesis-accept-consumer": ("acceptGenesisConsumerRole()", None),
    "genesis-link": ("linkGenesis(uint256,uint256)", None),
    "genesis-claim-token-batch": (GENESIS_BATCH, None),
    "composed-global-claim": (GLOBAL_CLAIM, None),
    "composed-lp-claim": (LP_CLAIM, None),
    "composed-allocator-claim": (ALLOCATOR_CLAIM, None),
    "config-stake": ("stake(uint256,uint256)", None),
    "venue-swap-before": (VENUE_SWAP, None),
    "venue-swap-after": (VENUE_SWAP, None),
    "impaired-owner": ("markBasketAssetImpaired(uint256,address)", OWNER),
    "impaired-reward-unauthorized": (CLAIM_FOR, "BasketHolderThirdPartyClaimsDisabled(address)"),
    "impaired-reward-frozen": (CLAIM, "AssetFrozen()"),
    "impaired-ordinary-blocked": (REDEEM, "ImpairedRedemptionRequired(uint256)"),
    "impaired-minimum": (IMPAIRED, "MinimumOutputNotMet(address,uint256,uint256)"),
    "impaired-locked": (IMPAIRED, "InsufficientSpendableBalance(address,uint256,uint256)"),
    "impaired-repay": (REPAY_SIGNATURE, None),
    "impaired-wallet-exit": (IMPAIRED, None),
    "impaired-reward-claim": (CLAIM, None),
    "conversion-buy": ("buy" + CONVERSION_ZAP_ARGS, None),
    "conversion-sell": ("sell" + CONVERSION_ZAP_ARGS, None),
}
# Earlier successes also qualify as recovery witnesses without changing the
# runner's original ordered lifecycle.
RETAINED_RECOVERY_CASES = {
    "composed-direct-fund": POOL_FUND,
    "composed-unstake": UNSTAKE,
    "composed-slot-reconcile-1": RECONCILE,
    "composed-lp-decrease": LIQUIDITY_DECREASE,
    "composed-lp-exit": LIQUIDITY_EXIT,
    "native-pol-open": "openProtocolPolPosition((bytes32,int24,int24,uint128,uint256,uint256,uint256))",
    "native-pol-rebalance": POL_REBALANCE,
    "native-lp-rebalance": REBALANCE_LP,
    "composition-flash-basket": BASKET_FLASH,
    **dict.fromkeys((*NATIVE_OPENING_SWAPS, *NATIVE_BETWEEN_SWAPS), PUBLIC_SWAP),
    **dict.fromkeys((name for stage in NATIVE_POL_STAGES for name in stage), SETTLE_POL),
    **dict(zip(STATICS_FORFEIT_CASES,
               (LIQUIDITY_EXIT, LP_CLAIM, FORFEIT, "closePosition(uint256)", GAUGE_CHECKPOINT, GAUGE_CHECKPOINT),
               strict=True)),
    "composed-decommission-finish": POOL_FINALIZE,
    "composed-decommission-start": "beginGeneralPoolDecommission(bytes32)",
    "composed-pol-close": POL_CLOSE,
    "composed-global-fund-currency0": PUBLIC_SETTLE,
    "composed-pol-settle-currency0": "settleProtocolPoolPol(bytes32,address,uint256)",
    "composed-pol-settle-currency1": "settleProtocolPoolPol(bytes32,address,uint256)",
    "basket-exit-only": "decommissionBasket(uint256)",
    "coverage-forfeit-lp": "forfeitLpReward(uint256,bytes32,uint8)",
    "coverage-batch-claim": (
        "batchClaimRewards((uint256,address[],uint256[])[],(uint256,bytes32,uint8[],uint256[])[],"
        "(uint256,bytes32,uint8[],uint256[])[],address)"
    ),
    "coverage-cancel-basket-launch": CANCEL_LAUNCH,
    "conversion-market": CREATE_CONVERSION,
    "venue-creator-accept": ACCEPT_CREATOR,
    "venue-controller-replace": REPLACE_CONTROLLER,
    "venue-creator-claim-currency0": CREATOR_CLAIM,
    "venue-creator-claim-currency1": CREATOR_CLAIM,
    "genesis-register": GENESIS_REGISTER,
    "genesis-unlink": "unlinkGenesis(uint256,uint256)",
    "genesis-transfer-position": TRANSFER_FROM,
}
MAIN_TARGETS = {
    **dict.fromkeys((*NATIVE_OPENING_SWAPS, *NATIVE_BETWEEN_SWAPS), "router"),
    **dict.fromkeys(("conversion-buy", "conversion-sell"), "conversionZap"),
    **dict.fromkeys(("venue-swap-before", "venue-swap-after"), "permissionedRouter"),
}
WALLET_CASES = {
    "fund-empty-supply": (FUND, FUNDING_UNAVAILABLE),
    "fund-pending-only": (FUND, FUNDING_UNAVAILABLE),
    "fund-first-period": (FUND, None),
    "batch-over-limit": (BATCH, "BasketHolderClaimBatchTooLarge(uint256,uint256)"),
    "batch-at-limit-blocked-payout": (BATCH, "RecipientBlocked(address)"),
    "batch-at-limit-skips-opt-out": (BATCH, None),
    "claim-for-opted-out": (CLAIM_FOR, "BasketHolderThirdPartyClaimsDisabled(address)"),
    "claim-for-re-enabled": (CLAIM_FOR, None),
    "direct-claim-after-exit": (CLAIM, None),
    "sync-closed-period-dust": ("syncBasketHolderRewardDust(uint256,address)", None),
    "fund-cold-after-all-exit": (FUND, FUNDING_UNAVAILABLE),
    "fund-new-period-only": (FUND, None),
}
# The existing primary credit validator checks the entire matrix. Carry its
# named operation rows and effects into preflight, with one fixture per branch.
CREDIT_CASES = {
    "credit-4": {**{name: (operation, None) for name, operation in SUCCESSES.items()},
                 **{name: item for name, item in FAILURES.items() if not name.startswith("retired-")}},
    "credit-2": {name: item for name, item in FAILURES.items() if name.startswith("retired-")},
}


def main_cases():
    declared = MAIN_CASES | {name: (signature, None) for name, signature in RETAINED_RECOVERY_CASES.items()}
    targets = dict(MAIN_TARGETS)
    exact, wrapped = set(), {}
    for module in ("accounting_outcomes", "lifecycle_outcomes"):
        extra = import_module(module)
        require(not (set(declared) & set(extra.OUTCOMES)), "overlapping outcome declarations")
        declared.update(extra.OUTCOMES)
        roles = getattr(extra, "TARGETS", {})
        errors = getattr(extra, "WRAPPED_ERRORS", {})
        require(set(roles) | set(errors) <= set(extra.OUTCOMES), "unknown outcome policy label")
        targets.update(roles)
        wrapped.update(errors)
        exact.update(name for name, (_, error) in extra.OUTCOMES.items() if error)
    require(RETRY_ROLLBACK_FIELDS.keys() <= exact and set(RETRY_REVERTED_SIGNATURES)
            <= {declared[name][0] for name in RETRY_ROLLBACK_FIELDS}, "named lifecycle reversion policy incomplete")
    return declared, targets, exact, wrapped


def _read_named(root, labels, key):
    selected = {}
    for path in sorted(root.glob("[0-9]*.json")):
        row = read_inside(root, path.name)
        name = row.get(key)
        if name in labels:
            require(name not in selected, "duplicate supplemental outcome: " + name)
            selected[name] = row
    require(set(selected) == set(labels), "missing supplemental outcome: " + ", ".join(set(labels) - set(selected)))
    return selected


def _compact_state(state):
    """Keep the per-address code commitments while avoiding repeated runtime binaries."""
    for snapshot in state.values():
        snapshot["identities"] = {address: sha256(bytes.fromhex(code[2:])).hexdigest()
                                  for address, code in snapshot["identities"].items()}
    return state


def collect_outcomes(run, coverage, witnesses):
    root = Path(run)
    labels, targets, _, _ = main_cases()
    main, transactions = {}, {}
    for row in jsonl(root / "case-evidence.jsonl"):
        name = row["case"]
        if name not in labels:
            continue
        require(name not in main, "duplicate named outcome: " + name)
        reference = {"file": row["traceFile"]}
        key = _witness_key("main", reference)
        if key not in witnesses["observations"] and key not in transactions:
            transactions[key] = _transaction_files(root, row["traceFile"])
        main[name] = dict(row=row)
        if row["status"] == "0x0":
            main[name]["state"] = _compact_state(read_inside(root, row["stateFile"]))
    wallet = _read_named(root / "wallet-cases" / "payouts", WALLET_CASES, "case")
    credit = {}
    for branch, cases in CREDIT_CASES.items():
        directory = root / "credit-cases" / branch
        summary = read_inside(directory, "summary.json")
        credit[branch] = dict(fixture=summary["fixture"], startBlock=summary["startBlock"],
                              effects={name: summary["effects"][name] for name in cases},
                              rows=_read_named(directory, cases, "kind"))
    extras = {}
    if credit or "router" in targets.values():
        extras["router"] = read_inside(root, "candidate.json")["router"].lower()
    return dict(binding={name: coverage[name] for name in
                         ("sourceCommit", "forkBlock", "forkBlockHash", "diamond", "cutTransactionHash", "postUpgradeBlock")},
                main=main, transactions=transactions, wallet=wallet, credit=credit, roles=extras,
                propertyMap=property_map(labels, WALLET_CASES, CREDIT_CASES))


def _targets(outcomes, checked, coverage, witnesses, original, targets):
    addresses = {role: checked["contracts"][artifact]["address"].lower()
                 for role, artifact in CANDIDATE_ROLES.items()}
    addresses.update(diamond=original["diamond"].lower(), generalHook=original["legacyHook"].lower())
    require(set(outcomes["roles"]) == ({"router"} if outcomes["credit"] or "router" in targets.values() else set()),
            "rehearsal router role drift")
    if outcomes["roles"]:
        require(re.fullmatch(r"0x[0-9a-f]{40}", outcomes["roles"]["router"]), "invalid rehearsal router binding")
        # The router is a test actor, outside the production ABI and candidate deployment targets.
        addresses.update(outcomes["roles"])
    if "permissionedRouter" in targets.values():
        selected = selector("permissionedLiquidityIntegration()")
        source, kind, reference = _qualified_references(coverage)[selected]
        require(kind == "read", "permissioned router is missing a qualified integration read")
        sample = witnesses["observations"][_witness_key(source, reference)]
        _, router, _, _, installed = decode(
            ["address", "address", "address", "address", "bool"], bytes.fromhex(sample["row"]["result"][2:]))
        require(installed and int(router, 16), "permissioned integration is not installed")
        addresses["permissionedRouter"] = router.lower()
    return addresses


def _check_swap_recovery(row, signature, receipt):
    key, _, amount, direction, _ = input_args(signature, row["calldata"])
    currency_in, currency_out = key[:2] if direction else key[1::-1]
    require(amount < 0 and sum(transfers(receipt, currency_in, sender=row["sender"])) == -amount
            and sum(transfers(receipt, currency_out, receiver=row["sender"])) > 0,
            "resumed swap did not move both wallet currencies")


def _check_aggregated_payout(row, signature, receipt):
    globals_, lp, allocators, receiver = input_args(signature, row["calldata"])
    require(len(globals_) == len(lp) == len(allocators) == 1 and len(lp[0][2]) == len(allocators[0][2]) == 1,
            "aggregated batch does not use all three funded claim types")
    position, assets, minimums = globals_[0]
    core = row["to"]
    paid = {}
    for asset, minimum in zip(assets, minimums):
        rows = list(event_words(receipt, core, "RewardClaimed(uint256,address,address,uint256,uint256)",
                                [hex(position), receiver, asset], 2))
        require(len(rows) == 1 and rows[0][0] == rows[0][1] >= minimum > 0, "aggregated global payout drift")
        paid[asset] = rows[0][1]
    _, pool, slots, limits = allocators[0]
    allocator = list(event_words(receipt, core,
                                 "GaugeAllocatorRewardClaimed(uint256,bytes32,uint8,address,address,uint256,uint256)",
                                 [hex(position), "0x" + pool.hex(), hex(slots[0])], 4))
    require(len(allocator) == 1 and allocator[0][1] == int(receiver, 16)
            and allocator[0][2] == allocator[0][3] >= limits[0] > 0, "aggregated allocator payout drift")
    asset = f"0x{allocator[0][0]:040x}"
    require(asset in paid, "unexpected allocator reward currency")
    paid[asset] += allocator[0][3]
    _, pool, slots, limits = lp[0]
    reward = list(event_words(receipt, core, "LpRewardsClaimed(uint256,bytes32,address,uint8,address,uint256,uint256)",
                              [hex(position), "0x" + pool.hex(), asset], 4))
    require(len(reward) == 1 and reward[0][:2] == [slots[0], int(receiver, 16)]
            and reward[0][2] == reward[0][3] >= limits[0] > 0, "aggregated LP payout drift")
    paid[asset] += reward[0][3]
    for currency, total in paid.items():
        require(list(event_words(receipt, core, "AggregatedRewardPaid(address,address,uint256)",
                                 [receiver, currency], 1)) == [[total]]
                and transfers(receipt, currency, core, receiver) == [total],
                "aggregated reward currency did not produce exactly one reconciled payout")


def _check_flash_recovery(rows, samples):
    zero, rejected, capacity = "accounting-flash-zero", "composition-flash-liquidity-cap", "accounting-flash-capacity"
    ordered(rows, zero, rejected, capacity)
    before, too_much, exact = (input_args(FLASH, rows[name]["calldata"]) for name in (zero, rejected, capacity))
    asset, principal, actor, _ = exact
    error = decode(["address", "uint256", "uint256"], bytes.fromhex(rows[rejected]["expectedError"][10:]))
    require(before[0] == too_much[0] == asset and before[1] == 0 < principal == too_much[1] - 1
            and error == (asset, too_much[1], principal), "flash retry does not use the same asset at its exact capacity")
    receipt = samples[capacity]["receipt"]
    core = rows[capacity]["to"]
    events = list(event_words(receipt, core, "AssetFlashLoan(address,address,address,uint256,uint256)",
                              [asset, actor, actor], 2))
    require(len(events) == 1 and events[0][0] == principal and events[0][1] > 0
            and transfers(receipt, asset, core, actor) == [principal]
            and transfers(receipt, asset, actor, core) == [principal + events[0][1]],
            "flash capacity retry did not pay principal and fee")


def _check_main_recoveries(rows, labels, samples):
    ordered(rows, "basket-config-mismatch", "basket-expired", "basket-finalize", "basket-finalize-replay")
    ordered(rows, "impaired-locked", "impaired-repay", "impaired-wallet-exit")
    ordered(rows, "impaired-reward-frozen", "impaired-reward-claim")
    ordered(rows, "market-creator-denied", "market-creator-claim-first")
    for first, second in (
        ("policy-quarantine-swap-denied", "policy-quarantine-swap-resumed"),
        ("policy-global-pause-swap-denied", "policy-global-pause-swap-resumed"),
        ("policy-stake-pause-denied", "config-stake"),
        ("policy-venue-halted-swap-denied", "venue-swap-after"),
        ("policy-venue-untrusted-router-denied", "venue-swap-before"),
        ("policy-reward-opt-in-restricted", "policy-reward-opt-in-restored"),
        ("genesis-link", "accounting-genesis-duplicate-link"),
        ("genesis-claim-token-batch", "accounting-genesis-paid-replay"),
    ):
        if first in labels and second in labels:
            same_call(rows, first, second)
    for resumed in ("policy-quarantine-swap-resumed", "policy-global-pause-swap-resumed"):
        if resumed in labels:
            _check_swap_recovery(rows[resumed], labels[resumed][0], samples[resumed]["receipt"])
    previous = "accounting-genesis-previous-owner"
    if previous in labels:
        ordered(rows, "accounting-genesis-inactive-distributor", "genesis-accept-distributor",
                 "accounting-genesis-unfinalized-consumer", "genesis-accept-consumer")
        ordered(rows, previous, "genesis-claim-token-batch")
        denied, claimed = (input_args(GENESIS_BATCH, rows[name]["calldata"])
                           for name in (previous, "genesis-claim-token-batch"))
        require(denied[0] == claimed[0] and denied[1] != claimed[1], "Genesis ownership retry uses different tokens")

    if "accounting-flash-capacity" in labels:
        _check_flash_recovery(rows, samples)
    if "accounting-borrow-zero" in labels:
        reject, success = "accounting-borrow-zero", "composition-borrow-and-provide"
        ordered(rows, reject, success)
        denied, entered = (input_args(BORROW_LP, rows[name]["calldata"]) for name in (reject, success))
        denied_draw, entered_draw = denied[0], entered[0]
        count = len(entered[1])
        require(denied_draw[:3] == entered_draw[:3] and denied_draw[4:] == entered_draw[4:]
                and not any(unpack_amounts(denied_draw[3], count)) and any(unpack_amounts(entered_draw[3], count)),
                "borrow retry uses a different basket, authority or draw selection")

    if all(name in labels for name in BOUNDARY_CASES):
        ordered(rows, *BOUNDARY_CASES)
        before, at, after = (int(samples[name]["block"]["timestamp"], 16) for name in BOUNDARY_CASES)
        receipt = samples[BOUNDARY_CASES[1]]["receipt"]
        topic = "0x" + keccak(b"GaugePeriodStarted(uint64,uint40,uint40,uint16,uint256,uint256)").hex()
        require(before + 1 == at == after - 1 and any(
            log["address"].lower() == rows[BOUNDARY_CASES[1]]["to"].lower() and log["topics"][0] == topic
            and int(log["topics"][2], 16) == at for log in receipt["logs"]), "gauge cutoff sequence drift")

    late = "accounting-batch-late-allocator-minimum"
    if late in labels:
        lp, allocator, global_ = "composed-lp-claim", "composed-allocator-claim", "composed-global-claim"
        ordered(rows, "accounting-batch-empty", "accounting-batch-duplicate-slot", "accounting-batch-aggregated")
        aggregated = "accounting-batch-aggregated"
        _check_aggregated_payout(rows[aggregated], labels[aggregated][0], samples[aggregated]["receipt"])
        ordered(rows, late, lp, allocator, global_)
        globals_, lp_legs, allocator_legs, receiver = input_args(labels[late][0], rows[late]["calldata"])
        require(len(globals_) == len(lp_legs) == len(allocator_legs) == 1,
                "late batch does not stage all three reward sources")
        global_args, lp_args, allocator_args = (
            input_args(labels[name][0], rows[name]["calldata"]) for name in (global_, lp, allocator))
        require(global_args[:2] == globals_[0][:2] and global_args[2] == receiver
                and lp_args[:3] == lp_legs[0][:3] and lp_args[-1] == receiver
                and allocator_args[:3] == allocator_legs[0][:3] and allocator_args[-1] == receiver
                and all(rows[name]["sender"].lower() == rows[late]["sender"].lower()
                        for name in (lp, allocator, global_)), "individual claims do not recover the failed batch")
    check_lifecycle_retries(rows, labels, samples)


def _check_wallet_recoveries(wallet):
    rows = {name: row_for_receipt(sample) for name, sample in wallet.items()}
    failed, retried = "batch-at-limit-blocked-payout", "batch-at-limit-skips-opt-out"
    same_call(rows, failed, retried)
    same_call(rows, "claim-for-opted-out", "claim-for-re-enabled")
    _, asset, _ = input_args(BATCH, rows[failed]["calldata"])
    blocked, = decode(["address"], bytes.fromhex(wallet[failed]["trace"]["output"][10:]))
    transfer = "transfer(address,uint256)"
    transfers = [call for _, call, _ in calls(wallet[failed]["trace"])
                 if call.get("to", "").lower() == asset and call.get("input", "")[:10] == selector(transfer)]
    require(len(transfers) >= 2 and all(not call.get("error") for call in transfers[:-1])
            and transfers[-1].get("error")
            and input_args(transfer, transfers[-1]["input"])[0] == blocked,
            "wallet batch never reached its late payout failure")
    topic = "0x" + keccak(b"Transfer(address,address,uint256)").hex()
    require(any(item["address"].lower() == asset and item["topics"][0] == topic
                and int(item["topics"][2], 16) == int(blocked, 16) and int(item["data"], 16) > 0
                for item in wallet[retried]["receipt"]["logs"]), "wallet batch retry did not pay the blocked wallet")


def _check_late_batch_progress(row, frame, state, selectors):
    progress = [dict(type="DELEGATECALL", selector=selector(signature),
                     to=selectors[selector(signature)]["facetAddress"].lower())
                for signature in (GLOBAL_CLAIM, LP_CLAIM, ALLOCATOR_CLAIM)]
    expected = row.get("requiredCalls", [])
    require(isinstance(expected, list) and all(isinstance(call, dict) and isinstance(call.get("to"), str)
                                               for call in expected)
            and [call | {"to": call["to"].lower()} for call in expected] == progress[:2],
            "late batch progress requirements drift")
    targets = [(item["to"], item["selector"]) for item in progress]
    dispatch = [call for _, call, _ in calls(frame) if call["type"] == "DELEGATECALL"
                and (call.get("to", "").lower(), call.get("input", "")[:10]) in targets]
    require([(call["to"].lower(), call["input"][:10]) for call in dispatch] == targets
            and all(not call.get("error") for call in dispatch[:2])
            and dispatch[-1].get("error") and dispatch[-1].get("output") == row["expectedError"],
            "late batch did not reach the allocator check after both earlier claims")
    require({"custody", "pendingGlobal", "lpLeg", "lpStreams", "allocation", "allocatorStream"}
            <= set(state["before"]["caseState"]), "late batch scoped rollback observations missing")


def validate_outcomes(outcomes, checked, original, coverage, witnesses):
    """Recheck typed results independently of the release manifest digests."""
    labels, targets, exact, wrapped = main_cases()
    require(set(outcomes["main"]) == set(labels), "missing or unexpected named main outcomes")
    require(outcomes["propertyMap"] == property_map(labels, WALLET_CASES, CREDIT_CASES), "formal property map drift")
    require(outcomes["binding"] == {name: coverage[name] for name in
                                    ("sourceCommit", "forkBlock", "forkBlockHash", "diamond",
                                     "cutTransactionHash", "postUpgradeBlock")}, "outcome release checkpoint drift")
    diamond = original["diamond"].lower()
    selectors = coverage["selectors"]
    addresses = _targets(outcomes, checked, coverage, witnesses, original, targets)
    cut_height = int(witnesses["cut"]["receipt"]["blockNumber"], 16)
    anchor_height = int(coverage["postUpgradeBlock"]["number"], 16)
    observations = witnesses["observations"]
    additional = outcomes["transactions"]
    identities, needed, counts, samples = set(), set(), Counter(), {}
    for name, (signature, error) in labels.items():
        item = outcomes["main"][name]
        row = item["row"]
        require(row["case"] == name, "named outcome label drift: " + name)
        identity = row["blockHash"], row["transactionHash"], tuple(row["callPath"])
        require(identity not in identities, "mined observation reused for another outcome")
        identities.add(identity)
        key = _witness_key("main", {"file": row["traceFile"]})
        if key not in observations:
            needed.add(key)
            require(key in additional, "named outcome witness missing: " + name)
        target = addresses[targets.get(name, "diamond")]
        samples[name] = observations[key] if key in observations else additional[key]
        receipt, trace, frame, parents = bound_case(
            row, samples[name], target, signature, diamond, selectors, cut_height if name in MAIN_CASES else anchor_height)
        check_result(receipt, frame, parents, row, error)
        if error:
            require(row["expectedError"].lower().startswith(selector(error)),
                    "named outcome expected error drift: " + name)
            fields = {*FIELDS, *({"caseState"} if name in exact else ()),
                      *({"impairment"} if name.startswith("impaired-") and name in MAIN_CASES else ())}
            require(fields <= set(row["requiredState"]) and (name not in exact or row.get("exactError") is True),
                    "named outcome rollback requirements weakened: " + name)
            if name == "accounting-batch-late-allocator-minimum":
                _check_late_batch_progress(row, frame, item["state"], selectors)
            if name in RETRY_ROLLBACK_FIELDS:
                check_retry_scope(name, item["state"])
            validate_rollback(row, receipt, trace, frame, item["state"])
            if name in wrapped:
                _check_wrapped(frame, signature, wrapped[name], targets[name])
            if targets.get(name) == "router":
                require(target in {address.lower() for address in item["state"]["before"]["custody"]["0x" + "00" * 20]},
                        "failed swap did not measure its rehearsal router")
        counts["mainReverted" if error else "mainSuccessful"] += 1
    require(set(additional) == needed, "unexpected named outcome witness")
    rows = {name: item["row"] for name, item in outcomes["main"].items()}
    _check_main_recoveries(rows, labels, samples)
    if "accounting-flash-late-repayment" in labels:
        source, kind, ref = _qualified_references(coverage)[selector("stakingToken()")]
        require(kind == "read", "accounting outcome staking asset read missing")
        staking_read = observations[_witness_key(source, ref)]["row"]["result"]
        statics, = decode(["address"], bytes.fromhex(staking_read[2:]))
        check_accounting_retries(rows, labels, samples, outcomes["main"], statics, addresses)

    require(set(outcomes["wallet"]) == set(WALLET_CASES), "missing or unexpected wallet outcomes")
    for name, (signature, error) in WALLET_CASES.items():
        sample = outcomes["wallet"][name]
        require(sample["case"] == name, "wallet outcome label drift: " + name)
        row = row_for_receipt(sample)
        _check_mined(sample)
        receipt, _, frame, parents = bound_case(row, sample, diamond, signature, diamond, selectors,
                                                anchor_height, root_only=True)
        check_result(receipt, frame, parents, row, error)
        if error:
            before = sample["before"]
            require(before == sample["after"] and {"physical", "reserved", "backing", "reserve", "treasury",
                                                    "eligible", "dust", "index", "supply", "wallets"} <= set(before)
                    and before["wallets"], "wallet payout rollback evidence drift")
        counts["walletReverted" if error else "walletSuccessful"] += 1
    _check_wallet_recoveries(outcomes["wallet"])

    require(set(outcomes["credit"]) == set(CREDIT_CASES), "missing or unexpected credit outcomes")
    for branch, cases in CREDIT_CASES.items():
        item = outcomes["credit"][branch]
        market = item["fixture"]
        size = int(branch.removeprefix("credit-"))
        require(item["startBlock"] == coverage["postUpgradeBlock"] and market["core"] == diamond
                and set(item["rows"]) == set(item["effects"]) == set(cases), "credit outcome branch drift")
        direct_pools = check_credit_fixture(market, addresses, original, size)
        if branch == "credit-4":
            validate_credit_effects(item["effects"], market, direct_pools, extended=True)
        for name, (operation, error) in cases.items():
            sample = item["rows"][name]
            require(sample["kind"] == name, "credit outcome label drift: " + name)
            row = row_for_receipt(sample)
            _check_mined(sample)
            receipt, _, frame, parents = bound_case(row, sample, diamond, CREDIT_SIGNATURES[operation],
                                                    diamond, selectors, anchor_height, root_only=True)
            check_result(receipt, frame, parents, row, error)
            effect = item["effects"][name]
            if error:
                require(bool(effect["financialBefore"]), "credit rollback financial observation missing")
            check_credit_execution(sample, effect, market, operation, error,
                                   inline=market["routes"] if name in COMMON else None)
            fee_kind = {"quote-borrow": 0, "overlapping-borrow": 0, "quote-extend": 1}.get(name)
            if fee_kind is not None:
                allocation = CUSTOM_CREDIT_FEE_SPLIT if name == "overlapping-borrow" else DEFAULT_CREDIT_FEE_SPLIT
                require(check_credit_fee(sample, market, allocation) == fee_kind, "credit policy fee witness missing")
            counts["creditReverted" if error else "creditSuccessful"] += 1
    return dict(counts)


def _check_wrapped(frame, signature, guard, role):
    callback, error = guard
    target, method, reason, context = decode(
        ["address", "bytes4", "bytes", "bytes"], bytes.fromhex(frame["output"][10:]))
    arguments = decode(signature_types(signature), bytes.fromhex(frame["input"][10:]))
    pool = arguments[0][0] if role == "permissionedRouter" else arguments[0]
    require(target == pool[4] and method.hex() == selector(callback)[2:]
            and context.hex() == selector("HookCallFailed()")[2:],
            "wrapped failure reached a different callback")
    payload = "0x" + reason.hex()
    typed_revert(payload, error)
    require(any(call.get("type") == "CALL" and call.get("to", "").lower() == target
                and call.get("input", "")[:10] == selector(callback)
                and call.get("error") and call.get("output") == payload for _, call, _ in calls(frame)),
            "wrapped error differs from the observed hook rejection")
