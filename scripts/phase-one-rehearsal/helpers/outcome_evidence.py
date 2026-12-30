"""Qualification witnesses for named behaviors in the single Phase 2 rehearsal."""

from collections import Counter
from hashlib import sha256
from importlib import import_module
from pathlib import Path
import re

from eth_abi import decode, encode
from eth_abi.grammar import parse

from accounting_outcomes import BASKET_FLASH, CREATE_STAKE, REBALANCE_LP
from configuration_lifecycle import check_create_stake_progress
from coverage_markets import FORFEIT, FORFEITED, GAUGE_CHECKPOINT
from credit_composition_lifecycle import check_flash_repayment_progress
from lifecycle_outcomes import PUBLIC_SWAP
from native_lifecycle import (
    CLAIM_TRANSFER, HOOK_POL_SETTLED, MOVEMENT, POL_SETTLED, REBALANCE, SETTLE_POL, check_rebalance_rejection,
)
from execution_evidence import calls, read_inside, require, validate_rollback
from outcome_properties import property_map
from phase_two_pin import CANDIDATE_ROLES, CONVERSION_ZAP_ARGS, CREDIT_SIGNATURES, DEFAULT_CREDIT_FEE_SPLIT
from phase_two_runtime import BASKET, FIELDS, GENERAL, KEY, LAUNCH, ZERO, event_words, keccak, swap_leg_fees
from packed_amounts import unpack_amounts
from credit_evidence import (
    COMMON, CUSTOM_CREDIT_FEE_SPLIT, FAILURES, REAL_POOL_MANAGER, SUCCESSES, validate_credit_effects,
    _execution as check_credit_execution, _fee_execution as check_credit_fee, _fixture as check_credit_fixture,
)
from selector_evidence import (
    _bound_transaction, _frame_at, _qualified_references, _transaction_files,
    _verify_abi, _verify_frame, _witness_key, jsonl, selector, RETRY_REVERTED_SIGNATURES,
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
BORROW_LP = "borrowAndProvideLiquidity(uint256,uint256,(address,int24,int24,uint256,uint256,uint256,uint256)[],address)"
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
TRANSFER_FROM = "transferFrom(address,address,uint256)"
PUBLIC_SETTLE = "settlePublicSwapRewards(address,uint256)"
POL_CLOSE = "closeProtocolPolPosition(uint256,uint256,uint256,uint256)"
NATIVE_OPENING_SWAPS = ("native-swap-in-eth", "native-swap-in-statics",
                        "native-swap-out-statics", "native-swap-out-eth")
NATIVE_BETWEEN_SWAPS = ("native-pol-between-eth", "native-pol-between-statics")
NATIVE_POL_STAGES = tuple(
    tuple(f"native-pol-{stage}-{asset}" for asset in ("eth", "statics"))
    for stage in ("partial", "settle", "replay")
)
STATICS_FORFEIT_CASES = tuple(f"coverage-statics-forfeit-{stage}" for stage in
                             ("exit", "weth-claim", "lp", "close", "before-maturity", "maturity"))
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
    "composition-borrow-repay": ("repay(uint256)", None),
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
    "impaired-repay": ("repay(uint256)", None),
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


STAKING_SCOPE = "stake totalStake allocation stakingCustody globalReserve wallet diamond pendingGlobal"
RETRY_ROLLBACK_FIELDS = {
    "accounting-flash-late-repayment": "basket assetOrder assets",
    "accounting-create-stake-restricted": "position ownerIndex principal allowance rewardPolicy fee",
    "native-lp-rebalance-underfunded":
        "leg binding posmOwner posmLiquidity nextPosm nextBinding position positionOwner pool weight gauge "
        "boundaries streams rewardCustody holdings wallet approvals",
    **dict.fromkeys(("accounting-funding-share-stale", "accounting-funding-duration-too-long"),
                    "wallet diamond allowance lpCustody allocatorCustody globalReserve lpStream allocatorStream"),
    "accounting-lp-late-minimum": "custody claimable lpLeg lpStreams",
    "accounting-global-late-minimum": "custody claimable rewardBooks stake",
    "accounting-allocation-cooldown": STAKING_SCOPE + " weight reserve allocatorStream lpStreams",
    "accounting-unstake-locked": STAKING_SCOPE,
    "accounting-position-unresolved": "position owner ownerIndex lpLeg lpStreams wallet",
    "accounting-surplus-unpaid": "gauge stream rewardCustody feeCustody treasury diamond globalReserve lpLeg",
    **dict.fromkeys(("accounting-decrease-entire", "accounting-exit-minimum"),
                    "leg gauge streams binding posmOwner posmLiquidity poolLiquidity holdings approvals"),
    "accounting-pol-replacement-max":
        "inventory ids position posmOwner posmLiquidity binding poolLiquidity holdings wethSupply treasury approvals",
    **dict.fromkeys(("accounting-decommission-not-started", "accounting-decommission-active-pol",
                     "accounting-decommission-finalized"),
                    "pool polIds polPosition polCustody feeCustody treasury hookRevenue pendingPol diamond globalReserve"),
    **dict.fromkeys(("lifecycle-basket-cancel-replay", "lifecycle-basket-cancel-continue-denied"),
                    "status progress supply backing custody treasury positions liquidity registrations pol"),
    "lifecycle-basket-exit-quarantine-denied": "guardian status supply backing custody holder",
    "lifecycle-conversion-create-paused": "pause fees registry slot supply backing custody",
    **dict.fromkeys(("lifecycle-venue-cancelled-creator-denied", "lifecycle-venue-former-recipient-denied",
                     "lifecycle-venue-stale-controller-denied"), "venue creator economics revenue"),
    "lifecycle-genesis-accrue-not-ready": "ready integration distributor consumer pending weight books custody receiver",
    **dict.fromkeys(("lifecycle-genesis-register-unbound", "lifecycle-genesis-register-replay"),
                    "ready integration protocol owner enrollment pending rewards custody"),
    "lifecycle-genesis-position-transfer-locked": "positionOwner ownerIndices links locks stake custody entitlement",
}


def _check_retry_scope(name, state):
    required = set(RETRY_ROLLBACK_FIELDS[name].split())
    scoped = state["before"].get("caseState")
    require(isinstance(scoped, dict) and required <= scoped.keys()
            and all(scoped[key] is not None and scoped[key] not in ({}, [])
                    for key in required - ({"ownerIndex"} if name == "accounting-create-stake-restricted" else set()))
            and (name != "accounting-create-stake-restricted" or isinstance(scoped["ownerIndex"], list)),
            "lifecycle case lacks its scoped observations: " + name)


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


def _signature_types(signature):
    args = signature[signature.index("("):]
    return tuple(part.to_type_str() for part in parse(args).components) if args != "()" else ()


def _input_args(signature, calldata):
    return decode(_signature_types(signature), bytes.fromhex(calldata[10:]))


def _typed_revert(output, error):
    require(isinstance(output, str) and output.lower().startswith(selector(error)), "wrong typed outcome error")
    _verify_abi(_signature_types(error), output[10:])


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


def _bound_case(row, sample, target, signature, diamond, selectors, minimum, *, root_only=False):
    selected = selector(signature)
    receipt, trace = _bound_transaction(sample, row, require_block=True)
    path = row["callPath"]
    frame, parents = _frame_at(trace, path)
    require(int(receipt["blockNumber"], 16) > minimum and row["blockNumber"] == receipt["blockNumber"],
            "outcome receipt does not follow its checkpoint")
    require((not root_only or not path) and frame["type"] == "CALL"
            and row["to"].lower() == frame["to"].lower() == target
            and row["sender"].lower() == frame["from"].lower()
            and row["selector"].lower() == frame["input"][:10].lower() == selected
            and row["calldata"].lower() == frame["input"].lower(), "outcome target, sender or selector drift")
    _verify_abi(_signature_types(signature), frame["input"][10:])
    if target == diamond:
        require(selected in selectors and selectors[selected]["signature"] == signature,
                "outcome selector missing from installed Diamond ABI")
        _verify_frame(frame, diamond, selected, selectors[selected])
    return receipt, trace, frame, parents


def _check_result(receipt, frame, parents, row, error):
    status = "0x0" if error else "0x1"
    require(row["status"] == receipt["status"] == status, "wrong mined outcome status")
    if not error:
        require(not any(node.get("error") for node in [frame, *parents]), "successful outcome rolled back")
        return
    require(frame.get("error") and not receipt["logs"], "rejected outcome did not revert")
    _typed_revert(frame.get("output"), error)


def _row_for_receipt(sample):
    receipt, tx = sample["receipt"], sample["transaction"]
    return dict(blockHash=receipt["blockHash"], transactionHash=receipt["transactionHash"],
                blockNumber=receipt["blockNumber"], callPath=[], to=receipt["to"], sender=receipt["from"],
                calldata=tx["input"], selector=tx["input"][:10], status=receipt["status"])


def _ordered(rows, *labels):
    heights = [int(rows[name]["blockNumber"], 16) for name in labels]
    require(all(a < b for a, b in zip(heights, heights[1:])), "outcome recovery order drift: " + labels[0])


def _same_call(rows, first, second):
    _ordered(rows, first, second)
    require(all(rows[first][key].lower() == rows[second][key].lower() for key in ("to", "sender", "calldata")),
            "outcome retry changed target, sender or calldata: " + first)


def _transfers(receipt, asset, sender=None, receiver=None):
    topic = "0x" + keccak(b"Transfer(address,address,uint256)").hex()
    return [int(log["data"], 16) for log in receipt["logs"]
            if log["address"].lower() == asset and len(log["topics"]) == 3 and log["topics"][0] == topic
            and (sender is None or int(log["topics"][1], 16) == int(sender, 16))
            and (receiver is None or int(log["topics"][2], 16) == int(receiver, 16))]


def _check_swap_recovery(row, signature, receipt):
    key, _, amount, direction, _ = _input_args(signature, row["calldata"])
    currency_in, currency_out = key[:2] if direction else key[1::-1]
    require(amount < 0 and sum(_transfers(receipt, currency_in, sender=row["sender"])) == -amount
            and sum(_transfers(receipt, currency_out, receiver=row["sender"])) > 0,
            "resumed swap did not move both wallet currencies")


def _check_aggregated_payout(row, signature, receipt):
    globals_, lp, allocators, receiver = _input_args(signature, row["calldata"])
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
                and _transfers(receipt, currency, core, receiver) == [total],
                "aggregated reward currency did not produce exactly one reconciled payout")


def _check_flash_recovery(rows, samples):
    zero, rejected, capacity = "accounting-flash-zero", "composition-flash-liquidity-cap", "accounting-flash-capacity"
    _ordered(rows, zero, rejected, capacity)
    before, too_much, exact = (_input_args(FLASH, rows[name]["calldata"]) for name in (zero, rejected, capacity))
    asset, principal, actor, _ = exact
    error = decode(["address", "uint256", "uint256"], bytes.fromhex(rows[rejected]["expectedError"][10:]))
    require(before[0] == too_much[0] == asset and before[1] == 0 < principal == too_much[1] - 1
            and error == (asset, too_much[1], principal), "flash retry does not use the same asset at its exact capacity")
    receipt = samples[capacity]["receipt"]
    core = rows[capacity]["to"]
    events = list(event_words(receipt, core, "AssetFlashLoan(address,address,address,uint256,uint256)",
                              [asset, actor, actor], 2))
    require(len(events) == 1 and events[0][0] == principal and events[0][1] > 0
            and _transfers(receipt, asset, core, actor) == [principal]
            and _transfers(receipt, asset, actor, core) == [principal + events[0][1]],
            "flash capacity retry did not pay principal and fee")


def _check_main_recoveries(rows, labels, samples):
    _ordered(rows, "basket-config-mismatch", "basket-expired", "basket-finalize", "basket-finalize-replay")
    _ordered(rows, "impaired-locked", "impaired-repay", "impaired-wallet-exit")
    _ordered(rows, "impaired-reward-frozen", "impaired-reward-claim")
    _ordered(rows, "market-creator-denied", "market-creator-claim-first")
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
            _same_call(rows, first, second)
    for resumed in ("policy-quarantine-swap-resumed", "policy-global-pause-swap-resumed"):
        if resumed in labels:
            _check_swap_recovery(rows[resumed], labels[resumed][0], samples[resumed]["receipt"])
    previous = "accounting-genesis-previous-owner"
    if previous in labels:
        _ordered(rows, "accounting-genesis-inactive-distributor", "genesis-accept-distributor",
                 "accounting-genesis-unfinalized-consumer", "genesis-accept-consumer")
        _ordered(rows, previous, "genesis-claim-token-batch")
        denied, claimed = (_input_args(GENESIS_BATCH, rows[name]["calldata"])
                           for name in (previous, "genesis-claim-token-batch"))
        require(denied[0] == claimed[0] and denied[1] != claimed[1], "Genesis ownership retry uses different tokens")

    if "accounting-flash-capacity" in labels:
        _check_flash_recovery(rows, samples)
    if "accounting-borrow-zero" in labels:
        reject, success = "accounting-borrow-zero", "composition-borrow-and-provide"
        _ordered(rows, reject, success)
        denied, entered = (_input_args(BORROW_LP, rows[name]["calldata"]) for name in (reject, success))
        require(denied[0] == entered[0] and denied[1] == 0 < entered[1], "borrow retry uses a different basket")

    if all(name in labels for name in BOUNDARY_CASES):
        _ordered(rows, *BOUNDARY_CASES)
        before, at, after = (int(samples[name]["block"]["timestamp"], 16) for name in BOUNDARY_CASES)
        receipt = samples[BOUNDARY_CASES[1]]["receipt"]
        topic = "0x" + keccak(b"GaugePeriodStarted(uint64,uint40,uint40,uint16,uint256,uint256)").hex()
        require(before + 1 == at == after - 1 and any(
            log["address"].lower() == rows[BOUNDARY_CASES[1]]["to"].lower() and log["topics"][0] == topic
            and int(log["topics"][2], 16) == at for log in receipt["logs"]), "gauge cutoff sequence drift")

    late = "accounting-batch-late-allocator-minimum"
    if late in labels:
        lp, allocator, global_ = "composed-lp-claim", "composed-allocator-claim", "composed-global-claim"
        _ordered(rows, "accounting-batch-empty", "accounting-batch-duplicate-slot", "accounting-batch-aggregated")
        aggregated = "accounting-batch-aggregated"
        _check_aggregated_payout(rows[aggregated], labels[aggregated][0], samples[aggregated]["receipt"])
        _ordered(rows, late, lp, allocator, global_)
        globals_, lp_legs, allocator_legs, receiver = _input_args(labels[late][0], rows[late]["calldata"])
        require(len(globals_) == len(lp_legs) == len(allocator_legs) == 1,
                "late batch does not stage all three reward sources")
        global_args, lp_args, allocator_args = (
            _input_args(labels[name][0], rows[name]["calldata"]) for name in (global_, lp, allocator))
        require(global_args[:2] == globals_[0][:2] and global_args[2] == receiver
                and lp_args[:3] == lp_legs[0][:3] and lp_args[-1] == receiver
                and allocator_args[:3] == allocator_legs[0][:3] and allocator_args[-1] == receiver
                and all(rows[name]["sender"].lower() == rows[late]["sender"].lower()
                        for name in (lp, allocator, global_)), "individual claims do not recover the failed batch")
    _check_new_recoveries(rows, labels, samples)


class RetryEvidence:
    def __init__(self, rows, labels, samples):
        self.rows = rows
        self.labels = labels
        self.samples = samples

    def args(self, name):
        return _input_args(self.labels[name][0], self.rows[name]["calldata"])

    def follows(self, *names, same_sender=True):
        _ordered(self.rows, *names)
        require(not same_sender or len({self.rows[name]["sender"].lower() for name in names}) == 1,
                "lifecycle retry changed caller: " + names[0])
        return tuple(self.args(name) for name in names)

    def timestamp(self, name):
        return int(self.samples[name]["block"]["timestamp"], 16)

    def logs(self, name, signature, types, *indexed):
        """Match an event on the qualified target. None binds a topic from the receipt."""
        emitter = self.rows[name]["to"].lower()
        topic = "0x" + keccak(signature.encode()).hex()
        expected = [None if value is None else int(value, 16) if isinstance(value, str) else
                    int.from_bytes(value, "big") if isinstance(value, bytes) else value for value in indexed]
        found = []
        for log in self.samples[name]["receipt"]["logs"]:
            if log["address"].lower() != emitter or not log["topics"] or log["topics"][0].lower() != topic:
                continue
            actual = [int(value, 16) for value in log["topics"][1:]]
            require(len(actual) == len(expected), "wrong indexed lifecycle event layout: " + name)
            if all(want is None or got == want for want, got in zip(expected, actual)):
                encoded = log["data"][2:]
                _verify_abi(types, encoded)
                found.append((actual, decode(types, bytes.fromhex(encoded))))
        return found

    def one(self, name, signature, types, *indexed):
        logs = self.logs(name, signature, types, *indexed)
        require(len(logs) == 1, "missing or duplicate lifecycle effect: " + name)
        return logs[0]

    def paid(self, name, asset, receiver, amount):
        receipt = self.samples[name]["receipt"]
        require(amount > 0 and _transfers(receipt, asset, self.rows[name]["to"], receiver) == [amount],
                "lifecycle payout did not transfer the exact amount: " + name)

    def call(self, name):
        return _frame_at(self.samples[name]["trace"], self.rows[name]["callPath"])[0]

    def error_args(self, name):
        signature = self.labels[name][1]
        return _input_args(signature, self.call(name)["output"])

    def successful_calls(self, name, target, signature):
        core = self.rows[name]["to"].lower()
        return [_input_args(signature, call["input"]) for _, call, _ in calls(self.call(name))
                if call.get("type") == "CALL" and call.get("from", "").lower() == core
                and call.get("to", "").lower() == target and not call.get("error")
                and call.get("input", "")[:10] == selector(signature)]


def _matched_retry(book, rejected, retried):
    _same_call(book.rows, rejected, retried)
    rejected_call, retried_call = (book.call(name) for name in (rejected, retried))
    calls_match = int(rejected_call.get("value", "0x0"), 16) == int(retried_call.get("value", "0x0"), 16)
    before, after = (book.samples[name]["transaction"] for name in (rejected, retried))
    require(calls_match and all(before[key].lower() == after[key].lower() for key in ("from", "to", "input"))
            and int(before["value"], 16) == int(after["value"], 16),
            "outcome retry changed value or outer transaction call: " + rejected)
    return rejected_call


def _check_basket_flash_retry(book, state):
    rejected, retried = "accounting-flash-late-repayment", "composition-flash-basket"
    frame = _matched_retry(book, rejected, retried)
    basket, shares, actor, callback = book.args(rejected)
    core = book.rows[rejected]["to"].lower()
    ordered = state["assetOrder"]
    assets = state["assets"]
    require(basket == state["basket"] and shares > 0 and callback == b""
            and actor == frame["from"].lower() and len(ordered) == len(assets) >= 2
            and set(ordered) == set(assets) and all(entry["allowance"] == 0 for entry in assets.values()),
            "basket flash does not bind the recorded borrower and ordered assets")
    quotes = [(asset, assets[asset]["principal"], assets[asset]["fee"]) for asset in ordered]
    require(all(min(principal, fee) > 0 for _, principal, fee in quotes)
            and [assets[asset]["borrower"] for asset in ordered] == [fee for _, _, fee in quotes[:-1]] + [0],
            "basket flash opening repayment funding drift")
    _, last_principal, last_fee = quotes[-1]
    require(book.error_args(rejected) == (actor, last_principal, last_principal + last_fee),
            "basket flash rejected a different repayment amount")
    check_flash_repayment_progress(frame, core, actor, basket, quotes, frame["output"])
    _, result = book.one(retried, "BasketFlashLoan(uint256,address,address,uint256,uint256[],uint256[])",
                         ["uint256", "uint256[]", "uint256[]"], basket, actor, actor)
    receipt = book.samples[retried]["receipt"]
    require(result == (shares, tuple(principal for _, principal, _ in quotes), tuple(fee for _, _, fee in quotes)),
            "basket flash retry changed its principal or fees")
    for asset, principal, fee in quotes:
        _, (gross, stakers, treasury, _) = book.one(retried,
            "GlobalFeeAccrued(address,uint256,uint256,uint256,uint256)", ["uint256"] * 4, asset)
        require(gross == stakers + treasury == fee
                and _transfers(receipt, asset, core, actor) == [principal]
                and _transfers(receipt, asset, actor, core) == [principal + fee],
                "basket flash retry did not repay each constituent with its fee")


def _check_create_stake_retry(book, state, statics):
    rejected, retried = "accounting-create-stake-restricted", "accounting-create-stake-retry"
    frame = _matched_retry(book, rejected, retried)
    amount, receiver, assets = book.args(rejected)
    core, sender = book.rows[rejected]["to"].lower(), frame["from"].lower()
    fee, treasury = state["fee"]["amount"], state["fee"]["treasury"].lower()
    position = state["position"]["id"]
    reward_policy = {asset.lower(): policy for asset, policy in state["rewardPolicy"].items()}
    require(amount > 0 and sender == receiver and len(assets) == 2 and assets[0] == statics
            and book.error_args(rejected) == (assets[-1],)
            and state["allowance"] == amount and state["position"]["next"] == position
            and state["position"]["state"][0] is False and position not in state["ownerIndex"]
            and [reward_policy[asset]["restricted"] for asset in assets] == [False, True]
            and int(frame["value"], 16) == fee > 0 and treasury != receiver,
            "create-and-stake rejection lost the late restriction, fresh position, or fee")
    check_create_stake_progress(frame, core, receiver, treasury, fee, position)
    book.one(retried, "PositionCreated(uint256,address)", [], position, receiver)
    for signature, indexed, expected in (
        ("PositionCreationFeePaid(uint256,address,uint256)", (position, treasury), (fee,)),
        ("StakingPositionCreated(uint256,address,uint256)", (position, receiver), (amount,)),
        ("Staked(uint256,address,uint256,uint256)", (position, receiver), (amount, amount)),
    ):
        _, words = book.one(retried, signature, ["uint256"] * len(expected), *indexed)
        require(words == expected, "create-and-stake retry receipt amount drift: " + signature)
    require(_transfers(book.samples[retried]["receipt"], statics, sender, core) == [amount],
            "create-and-stake retry did not transfer the exact stake")


def _check_native_rebalance_retry(book, state, statics, manager):
    rejected, retried = "native-lp-rebalance-underfunded", "native-lp-rebalance"
    frame = _matched_retry(book, rejected, retried)
    position, pool, params = book.args(rejected)
    old_token = int(state["leg"][1])
    require(old_token > 0 and state["leg"][0].lower() == manager and params[3] > 0 and params[4] > 1
            and int(frame["value"], 16) == params[3] and list(map(int, state["approvals"]["payer"])) == [params[4] - 1],
            "native rebalance rejection was not one wei short on its replacement cap")
    sender = frame["from"].lower()
    check_rebalance_rejection(frame, diamond=frame["to"], manager=manager, statics=statics,
                              sender=sender, token_id=old_token, params=params)
    _, (new_token, actual_manager, lower, upper, movement, _) = book.one(retried, REBALANCE,
        ["uint256", "address", "int24", "int24", MOVEMENT, "(uint256,uint256,uint256,uint256,uint256,uint256)"],
        position, pool, old_token)
    require(new_token == int(state["nextPosm"]) != old_token and actual_manager == manager
            and (lower, upper) == params[:2] and movement[:4] == (int(state["leg"][4]), params[2], sender, sender)
            and (movement[4], movement[6]) == params[3:5],
            "native rebalance retry did not replace the old POSM and settle the requested caps")


def _check_native_pol_sequence(book, statics, hook, core):
    partial, full, replay = NATIVE_POL_STAGES
    swaps = (*NATIVE_OPENING_SWAPS, *NATIVE_BETWEEN_SWAPS)
    book.follows(*NATIVE_OPENING_SWAPS, *partial, *NATIVE_BETWEEN_SWAPS, *full, *replay)
    keys = [book.args(name)[0] for name in swaps]
    key = keys[0]
    require(all(observed == key for observed in keys) and key[0:2] == (ZERO, statics) and key[4] == hook,
            "native POL swaps did not trade the same hooked ETH/STATICS pool")
    pool = keccak(encode(_signature_types("pool" + KEY), key))
    pool_word = "0x" + pool.hex()
    opening, intervening = ([book.samples[name]["receipt"] for name in names]
                            for names in (NATIVE_OPENING_SWAPS, NATIVE_BETWEEN_SWAPS))
    for i, asset in enumerate((ZERO, statics)):
        accrued = [sum(words[2] for words in swap_leg_fees(receipts, hook, pool_word, asset))
                   for receipts in (opening, intervening)]
        cap = accrued[0] // 2
        require(0 < cap < accrued[0] and accrued[1] > 0, "native POL is missing positive opening or added accrual")
        for name, limit, expected in ((partial[i], cap, cap), (full[i], 0, sum(accrued) - cap), (replay[i], 0, 0)):
            require(book.args(name) == (pool, asset, limit), "native POL settlement changed pool, currency or limit")
            _, words = book.one(name, POL_SETTLED, ["uint256"], pool, asset)
            receipt = book.samples[name]["receipt"]
            credited = list(event_words(receipt, hook, HOOK_POL_SETTLED, [pool_word, asset, core], 1))
            burned = list(event_words(receipt, REAL_POOL_MANAGER, CLAIM_TRANSFER, [hook, ZERO, asset], 2))
            require(words == (expected,) and credited == ([[expected]] if expected else [])
                    and burned == ([[int(hook, 16), expected]] if expected else []),
                    "native POL did not redeem the exact partial, remaining or replay amount")
            if asset != ZERO:
                require(_transfers(receipt, asset, REAL_POOL_MANAGER, core) == ([expected] if expected else []),
                        "native POL settlement did not transfer the credited ERC-20")


def _check_statics_forfeit_sequence(book, statics):
    exit_, claim, forfeited, close, before, maturity = STATICS_FORFEIT_CASES
    book.follows(exit_, claim, forfeited, close)
    book.follows(close, before, maturity, same_sender=False)
    position, pool, slot = book.args(forfeited)
    require(book.args(exit_)[:2] == book.args(claim)[:2] == (position, pool)
            and book.args(claim)[2] == (1,) and slot == 0 and book.args(close) == (position,),
            "STATICS forfeit uses a different position, pool or reward slot")
    (_, _, weth), (claimed_slot, payee, balance, paid) = book.one(claim,
        "LpRewardsClaimed(uint256,bytes32,address,uint8,address,uint256,uint256)",
        ["uint8", "address", "uint256", "uint256"], position, pool, None)
    require(claimed_slot == 1 and payee == book.args(claim)[-1] and weth != int(statics, 16) and balance == paid > 0,
            "STATICS forfeit did not first resolve the separate WETH claim")
    book.paid(claim, f"0x{weth:040x}", payee, paid)
    _, (forfeit_slot, amount) = book.one(forfeited, FORFEITED, ["uint8", "uint256"], position, pool, statics)
    require(forfeit_slot == slot and amount > 0
            and not _transfers(book.samples[forfeited]["receipt"], statics, book.rows[forfeited]["to"]),
            "STATICS forfeit failed to recycle a positive amount internally")
    book.one(close, "PositionClosed(uint256)", [], position)
    period_event = "GaugePeriodStarted(uint64,uint40,uint40,uint16,uint256,uint256)"
    types = ["uint16", "uint256", "uint256"]
    cutoff = book.timestamp(maturity)
    require(book.timestamp(before) + 1 == cutoff and book.args(before) == book.args(maturity)
            and not book.logs(before, period_event, types, None, None, None),
            "STATICS forfeit maturity checkpoint timing drift")
    (_, _, finish), (rate, budget, _) = book.one(maturity, period_event, types, None, cutoff, None)
    require(finish > cutoff and 0 < rate <= 10_000 and budget > 0,
            "STATICS forfeit maturity did not start a funded period")


def _check_direct_funding(book):
    stale, initial = "accounting-funding-share-stale", "composed-direct-fund"
    duration, top_up = "accounting-funding-duration-too-long", "accounting-funding-top-up"
    denied, funded, too_long, topped = book.follows(stale, initial, duration, top_up)
    require(denied[:4] == funded[:4] and denied[4] + 1 == funded[4] == too_long[4] == topped[4]
            and too_long[:3] == topped[:3] and funded[:2] == topped[:2]
            and book.error_args(stale) == (denied[4], funded[4])
            and book.error_args(duration) == (too_long[3] - 1, too_long[3]),
            "reward funding correction uses a different pool, slot or quote")
    finishes = []
    for name, args in ((initial, funded), (top_up, topped)):
        pool, slot, total, _, share = args
        funder = book.rows[name]["sender"]
        topics, (paid_slot, received, lp, finish) = book.one(
            name, "PoolRewardFunded(bytes32,address,address,uint8,uint256,uint256,uint40)",
            ("uint8", "uint256", "uint256", "uint40"), pool, None, funder)
        asset = f"0x{topics[1]:040x}"
        _, (allocator_slot, allocator, allocator_finish) = book.one(
            name, "PoolAllocatorRewardFunded(bytes32,address,address,uint8,uint256,uint40)",
            ("uint8", "uint256", "uint40"), pool, asset, funder)
        require(paid_slot == allocator_slot == slot and received == total
                and 0 < allocator == total * share // 10_000 and lp == total - allocator > 0
                and finish == allocator_finish
                and _transfers(book.samples[name]["receipt"], asset, funder, book.rows[name]["to"]) == [total],
                "funded rewards do not reconcile to transfer and stream split: " + name)
        finishes.append(finish)
    require(finishes[0] == finishes[1] == book.timestamp(initial) + funded[3]
            and book.timestamp(duration) + too_long[3] == finishes[0] + 1
            and book.timestamp(top_up) + topped[3] == finishes[0],
            "reward funding retry changed or missed the live finish")
    expected_pull = (book.rows[duration]["sender"].lower(), book.rows[duration]["to"].lower(), too_long[2])
    require(book.successful_calls(duration, asset, TRANSFER_FROM) == [expected_pull],
            "duration failure did not follow the funding pull")


def _check_individual_claim(book, rejected, success, *, lp):
    denied, claimed = book.follows(rejected, success)
    mins, old_mins = claimed[3], denied[3]
    require(denied[:3] == claimed[:3] and (not lp or denied[4] == claimed[4])
            and len(mins) == len(old_mins) == 2 and old_mins[0] == mins[0]
            and old_mins[1] > mins[1] > 0, "late claim changed position, recipient or first minimum")
    position, receiver = claimed[0], claimed[4 if lp else 2]
    payout = []
    for i, minimum in enumerate(mins):
        if lp:
            entries = book.logs(success, "LpRewardsClaimed(uint256,bytes32,address,uint8,address,uint256,uint256)",
                                ("uint8", "address", "uint256", "uint256"), position, claimed[1], None)
            matches = [(f"0x{topics[2]:040x}", words[2], words[3]) for topics, words in entries
                       if words[:2] == (claimed[2][i], receiver)]
        else:
            _, (debit, paid) = book.one(success, "RewardClaimed(uint256,address,address,uint256,uint256)",
                                        ("uint256", "uint256"), position, receiver, claimed[1][i])
            matches = [(claimed[1][i], debit, paid)]
        require(len(matches) == 1, "missing exact corrected reward payout: " + success)
        asset, debit, paid = matches[0]
        require(debit == paid == minimum > 0, "corrected claim did not pay the exact minimum: " + success)
        book.paid(success, asset, receiver, paid)
        payout.append((asset, paid))
    failed = book.call(rejected)
    error = decode(["address", "uint256", "uint256"], bytes.fromhex(failed["output"][10:]))
    require(error == (*payout[1], old_mins[1]) and old_mins[1] == payout[1][1] + 1,
            "late claim error does not identify the second actual payout")
    method = "transfer(address,uint256)"
    assets = {asset for asset, _ in payout}
    transfers = [(call["to"].lower(), _input_args(method, call["input"]))
                 for _, call, _ in calls(failed) if call.get("type") == "CALL"
                 and call.get("from", "").lower() == book.rows[rejected]["to"].lower()
                 and call.get("to", "").lower() in assets and not call.get("error")
                 and call.get("input", "")[:10] == selector(method)
                 and _input_args(method, call["input"])[0] == receiver]
    require(transfers == [(asset, (receiver, paid)) for asset, paid in payout],
            "late claim did not attempt both payouts before reverting: " + rejected)


def _check_allocation_and_close(book):
    reduced, blocked, increased = ("accounting-allocation-reduce", "accounting-allocation-cooldown",
                                   "accounting-allocation-increase")
    trim, denied, raised = book.follows(reduced, blocked, increased)
    require(denied == raised and trim[:2] == raised[:2] and len(raised[2]) == 1
            and 0 < trim[2][0] < raised[2][0], "cooldown retry did not restore the same allocation")
    allocation_event = "PositionGaugeAllocationsSet(uint256,uint40,uint256,bytes32[],uint256[])"
    for name, args in ((reduced, trim), (increased, raised)):
        topics, (total, pools, amounts) = book.one(
            name, allocation_event, ("uint256", "bytes32[]", "uint256[]"), args[0], None)
        require((total, pools, amounts) == (sum(args[2]), args[1], args[2]), "allocation effect drift: " + name)
        if name == reduced:
            require(book.timestamp(blocked) + 1 == topics[1] == book.timestamp(increased),
                    "allocation retry did not cross its cooldown boundary")

    locked, free, final = "accounting-unstake-locked", "accounting-unstake-free", "composed-unstake"
    denied, accepted, cleared = book.follows(locked, free, final)
    require(denied[0] == accepted[0] == cleared[0] == raised[0] and denied[2] == accepted[2] == cleared[2]
            and denied[1] == accepted[1] + 1 and 0 < accepted[1],
            "unstake retry did not use the free stake boundary for the same position")
    locked, forfeited, claimed, close = ("accounting-position-unresolved", "coverage-forfeit-lp",
                                         "coverage-batch-claim", "accounting-position-close")
    failed, dropped, batch, closed = book.follows(locked, forfeited, claimed, close)
    require(failed == closed == (dropped[0],) and len(batch[1]) == 1
            and batch[1][0][:2] == dropped[:2] and batch[1][0][2] == (0,)
            and batch[3] == book.rows[close]["sender"].lower(), "close retry used a different position or reward leg")
    _, (slot, paid) = book.one(forfeited, "LpRewardForfeited(uint256,bytes32,address,uint8,uint256)",
                               ("uint8", "uint256"), dropped[0], dropped[1], None)
    require(slot == dropped[2] and paid > 0, "forfeiture did not settle the named reward slot")
    topics, (slot, receiver, debit, paid) = book.one(
        claimed, "LpRewardsClaimed(uint256,bytes32,address,uint8,address,uint256,uint256)",
        ("uint8", "address", "uint256", "uint256"), *dropped[:2], None)
    stake_asset = f"0x{topics[2]:040x}"
    require(slot == 0 and receiver == batch[3] and (paid,) == batch[1][0][3] and debit == paid,
            "close preparation did not pay the retained slot")
    book.paid(claimed, stake_asset, receiver, paid)
    for name, args in ((free, accepted), (final, cleared)):
        _, (amount, stake_left) = book.one(name, "Unstaked(uint256,address,uint256,uint256)",
                                           ("uint256", "uint256"), args[0], args[2])
        require(amount == args[1] and stake_left == (cleared[1] if name == free else 0),
                "successful unstake left the wrong stake: " + name)
        book.paid(name, stake_asset, args[2], amount)
    book.one(close, "PositionClosed(uint256)", (), closed[0])
    book.one(close, "Transfer(address,address,uint256)", (), book.rows[close]["sender"], 0, closed[0])


def _check_liquidity_and_surplus(book):
    movement = "(uint128,uint128,address,address,uint256,uint256,uint256,uint256)"
    for rejected, success, event in (
        ("accounting-decrease-entire", "composed-lp-decrease", "ManagedLiquidityChanged"),
        ("accounting-exit-minimum", "composed-lp-exit", "ManagedLiquidityExited"),
    ):
        failed, entered = book.follows(rejected, success)
        require(failed[:2] == entered[:2], "liquidity retry used a different position or pool")
        _, (effect,) = book.one(success, f"{event}(uint256,bytes32,uint256,{movement})", (movement,),
                                 *entered[:2], None)
        before, after, payer, receiver, paid0, received0, paid1, received1 = effect
        require(paid0 == paid1 == int(payer, 16) == 0 and receiver == book.rows[success]["sender"].lower()
                and min(received0, received1) > 0, "liquidity receipt lacks both proceeds for retry")
        if event == "ManagedLiquidityChanged":
            require(before == failed[2][0] and before - after == entered[2][0] and after > 0,
                    "liquidity retry did not replace whole withdrawal with a partial decrease")
        else:
            core = book.rows[rejected]["to"].lower()
            require(before > after == 0 and failed[2] == entered[2] + 1 and received0 >= entered[2]
                    and book.error_args(rejected) == (failed[2], entered[2])
                    and (entered[1],) in book.successful_calls(rejected, core, "checkpointGaugePool(bytes32)"),
                    "liquidity exit did not reach the manager minimum after checkpointing")

    unpaid, swept, replay = "accounting-surplus-unpaid", "composed-slot-reconcile-1", "accounting-surplus-replay"
    failed, accepted, repeated = book.follows(unpaid, swept, replay)
    require(failed == accepted == repeated, "surplus reconciliation changed pool or reward slot")
    pool, slot = accepted
    signature = "PoolRewardSurplusReconciled(bytes32,address,uint8,uint256)"
    topics, (routed,) = book.one(swept, signature, ("uint256",), pool, None, slot)
    _, (repeated_amount,) = book.one(replay, signature, ("uint256",), pool, topics[1], slot)
    require(routed > 0 == repeated_amount, "surplus reconciliation did not route exactly once")


def _check_pol_and_public_settlement(book):
    failed_name, retry = "accounting-pol-replacement-max", "native-pol-rebalance"
    opened_before = "native-pol-open"
    (initial,), (failed,), (accepted,) = book.follows(opened_before, failed_name, retry)
    require(initial[0] == failed[0] and failed[:2] == accepted[:2] and failed[3:] == accepted[3:]
            and len(accepted[1]) == len(accepted[2]) == len(failed[2]) == 1
            and failed[2][0][:3] == accepted[2][0][:3] and failed[2][0][4] == accepted[2][0][4], "POL replacement changed the pool or position")
    pool, ((retired, _, _),), ((lower, upper, liquidity, maximum0, maximum1),), *_ = accepted
    book.one(retry, "ProtocolPolPositionClosed(bytes32,uint256,uint256,uint256)", ("uint256", "uint256"),
             pool, retired)
    opened = "ProtocolPolPositionOpened(bytes32,uint256,address,uint256,int24,int24,uint128,uint256,uint256)"
    layout = ("uint256", "int24", "int24", "uint128", "uint256", "uint256")
    old_topics, (old_token, *_) = book.one(opened_before, opened, layout, pool, retired, None)
    manager = f"0x{old_topics[2]:040x}"
    topics, (token, lo, hi, added, paid0, paid1) = book.one(retry, opened, layout, pool, None, manager)
    rejected_cap = failed[2][0][3]
    core = book.rows[failed_name]["to"].lower()
    request = (old_token, 0, *accepted[1][0][1:], accepted[-1], core)
    require(topics[1] != retired and token != old_token and token > 0 and (lo, hi, added) == (lower, upper, liquidity)
            and 0 < rejected_cap == paid0 - 1 < paid0 <= maximum0 and 0 < paid1 <= maximum1
            and book.error_args(failed_name) == (rejected_cap, paid0)
            and book.successful_calls(failed_name, manager,
               "exitManagedPosition((uint256,uint128,uint256,uint256,uint256,address))") == [(request,)],
            "POL replacement did not close the old manager leg before failing its funding maximum")

    before, start, active, close, final, replay = (
        "accounting-decommission-not-started", "composed-decommission-start", "accounting-decommission-active-pol",
        "composed-pol-close", "composed-decommission-finish", "accounting-decommission-finalized",
    )
    pending, started, live, retired, finished, already = book.follows(before, start, active, close, final, replay)
    require(pending == started == live == finished == already, "decommission changed pools")
    book.one(start, "GeneralPoolDecommissionStarted(bytes32)", (), started[0])
    book.one(close, "ProtocolPolPositionClosed(bytes32,uint256,uint256,uint256)", ("uint256", "uint256"),
             started[0], retired[0])
    book.one(final, "GeneralPoolDecommissionFinalized(bytes32,address,address,uint256,uint256)",
             ("uint256", "uint256"), started[0], None, None)

    empty = "accounting-public-settlement-zero"
    settled = "composed-global-fund-currency0"
    (asset, zero), (funded_asset, maximum) = book.follows(empty, settled)
    payments = book.logs(settled, "SwapRewardFunded(address,uint256,uint256)", ("uint256", "uint256"), asset)
    paid = sum(amount for _, (amount, _) in payments)
    require(asset == funded_asset and zero == 0 < paid <= maximum
            and decode(["uint256"], bytes.fromhex(book.call(settled)["output"][2:])) == (paid,)
            and decode(["uint256"], bytes.fromhex(book.call(empty)["output"][2:])) == (0,)
            and not book.samples[empty]["receipt"]["logs"], "zero maximum public settlement produced funding")
    pol = ("composed-pol-settle-currency0", "composed-pol-settle-currency1")
    currencies = set()
    for name, (pool, asset, cap) in zip(pol, book.follows(*pol)):
        _, (settlement,) = book.one(name, "ProtocolPolInventorySettled(bytes32,address,uint256)", ("uint256",), pool, asset)
        require((pool,) == finished and cap == 0 < settlement, "zero maximum POL settlement failed to settle inventory")
        currencies.add(asset)
    require(len(currencies) == 2, "POL settlements do not cover both currencies")


def _check_basket_retries(book):
    cancelled, replay, continued, close, unwind = (
        "coverage-cancel-basket-launch", "lifecycle-basket-cancel-replay", "lifecycle-basket-cancel-continue-denied",
        "lifecycle-basket-cancel-pol-close", "lifecycle-basket-cancel-unwind",
    )
    cancellation, repeated, later, retired, unwound = book.follows(
        cancelled, replay, continued, close, unwind, same_sender=False)
    require(cancellation == repeated == later[:1] == unwound[:1], "cancelled launch retry changed baskets")
    _same_call(book.rows, cancelled, replay)
    book.one(cancelled, "BasketLaunchCancelled(uint256)", (), cancellation[0])
    topics, returned = book.one(close, "ProtocolPolPositionClosed(bytes32,uint256,uint256,uint256)",
                                ("uint256", "uint256"), None, retired[0])
    _, proceeds = book.one(unwind, "BasketLiquidityUnwound(uint256,address,bytes32,uint256,uint256)",
                           ("uint256", "uint256"), unwound[0], unwound[1], topics[0])
    require(min(returned) > 0 and min(proceeds) > 0, "cancelled basket did not close and unwind seeded POL")

    decommission, quarantine, redemption = "basket-exit-only", "lifecycle-basket-exit-quarantine-denied", "basket-exit-redeem"
    exited, blocked, redeemed = book.follows(decommission, quarantine, redemption, same_sender=False)
    require(exited == blocked == redeemed[:1], "exit-only redemption uses a different basket")
    basket, shares, receiver, limits = redeemed
    holder = book.rows[redemption]["sender"]
    _, (burned,) = book.one(redemption, "BasketRedeemed(uint256,address,address,uint256)",
                             ("uint256",), basket, holder, receiver)
    require(holder.lower() == receiver and burned == shares > 0, "exit-only redemption lacks a holder or share burn")
    minimums = unpack_amounts(limits, 2)
    receipt = book.samples[redemption]["receipt"]
    core = book.rows[redemption]["to"]
    paid = [(log["address"].lower(), int(log["data"], 16)) for log in receipt["logs"]
            if len(log["topics"]) == 3 and log["topics"][0] == "0x" + keccak(b"Transfer(address,address,uint256)").hex()
            and int(log["topics"][1], 16) == int(core, 16) and int(log["topics"][2], 16) == int(receiver, 16)]
    require(len({asset for asset, _ in paid}) == 2 and sorted(amount for _, amount in paid) == sorted(minimums)
            and min(minimums) > 0, "exit-only redemption did not pay both quoted assets")

    paused, created = "lifecycle-conversion-create-paused", "conversion-market"
    _same_call(book.rows, paused, created)
    basket, quote, fee, _ = book.args(created)
    book.one(created, "BasketConversionMarketCreated(bytes32,uint256,address)", (), None, basket, quote)
    require(int(book.call(paused)["value"], 16) == int(book.call(created)["value"], 16) == fee > 0,
            "conversion retry requires the same positive creation fee")


def _check_venue_handover(book):
    cancel = "venue-creator-cancel"
    failed, accepted, former, recipient, stale, replaced = (
        "lifecycle-venue-cancelled-creator-denied", "venue-creator-accept", "lifecycle-venue-former-recipient-denied",
        "lifecycle-venue-successor-recipient", "lifecycle-venue-stale-controller-denied", "venue-controller-replace",
    )
    pay0, pay1 = "venue-creator-claim-currency0", "venue-creator-claim-currency1"
    cleared, denied, succeeded, old, new, bad, correct, first, last = book.follows(
        cancel, failed, accepted, former, recipient, stale, replaced, pay0, pay1, same_sender=False)
    pool = succeeded[0]
    previous = book.rows[former]["sender"]
    successor = book.rows[accepted]["sender"]
    require(all(args[0] == pool for args in (denied, old, new, bad, correct, first, last))
            and successor.lower() == book.rows[recipient]["sender"].lower() != previous.lower()
            and successor.lower() != book.rows[failed]["sender"].lower() and old == new,
            "creator succession used a different pool, creator or recipient")
    require(cleared == (pool, "0x" + "00" * 20), "creator cancellation used a different pool or nominee")
    book.one(cancel, "PoolCreatorProposalCancelled(bytes32,address,address)", (), pool, previous, book.rows[failed]["sender"])
    book.one(accepted, "PoolCreatorTransferred(bytes32,address,address)", (), pool, previous, successor)
    book.one(recipient, "CreatorRevenueRecipientSet(bytes32,address,address)", (), pool, successor, new[1])
    require(bad[:3] == correct[:3] and bad[3] + 1 == correct[3] and bad[4:6] == correct[4:6]
            and bad[6] != correct[6] and first[1] != last[1], "replacement did not correct the same controller nonce")
    _, (nonce, agreement) = book.one(replaced, "PermissionedPoolControllerReplaced(bytes32,address,address,uint256,bytes32)",
                                      ("uint256", "bytes32"), *correct[:3])
    require(nonce == correct[3] and agreement == correct[5], "replacement advanced the wrong nonce or terms")
    for name, args in ((pay0, first), (pay1, last)):
        _, asset, receiver, maximum = args
        _, (paid_to, debit, amount) = book.one(
            name, "CreatorRevenueClaimed(bytes32,address,address,address,uint256,uint256)",
            ("address", "uint256", "uint256"), pool, successor, asset)
        require(receiver == paid_to == new[1] and maximum == debit == amount, "venue creator payout recipient or amount drift")
        book.paid(name, asset, receiver, amount)


def _check_genesis_retries(book):
    not_ready, ready, empty = "lifecycle-genesis-accrue-not-ready", "lifecycle-genesis-accrue-ready", "lifecycle-genesis-accrue-empty"
    _same_call(book.rows, not_ready, ready)
    _same_call(book.rows, ready, empty)
    funded, exhausted = (decode(["uint256", "uint256"], bytes.fromhex(book.call(name)["output"][2:]))
                         for name in (ready, empty))
    event = "GenesisRevenueAccrued(address,uint256,uint256,uint256,uint256)"
    types = ("uint256",) * 4
    accrued = book.logs(ready, event, types, None)
    require(sum(funded) > 0 and exhausted == (0, 0) and accrued
            and not book.logs(empty, event, types, None), "Genesis retry did not accrue once and exhaust the funding")
    require(all(total == owner + treasury for _, (total, owner, treasury, _) in accrued)
            and sorted(total for _, (total, _, _, _) in accrued) == sorted(amount for amount in funded if amount > 0),
            "Genesis reward split does not match accrued amounts")

    missing, registered, replay = "lifecycle-genesis-register-unbound", "genesis-register", "lifecycle-genesis-register-replay"
    failed, success, repeated = book.follows(missing, registered, replay)
    require(failed == success == repeated, "Genesis registration retry used a different ID")
    _, (weight, total) = book.one(registered, "GenesisRegistered(uint256,uint256,uint256)", ("uint256", "uint256"), *success)
    require(total >= weight > 0, "Genesis registration did not activate positive weight")

    locked, unlink, transferred = "lifecycle-genesis-position-transfer-locked", "genesis-unlink", "genesis-transfer-position"
    failed, links, recovered = book.follows(locked, unlink, transferred)
    _same_call(book.rows, locked, transferred)
    require(failed[2:] == recovered[2:] == links[:1] and links[1:] == success, "PositionNFT retry unlinked a different NFT")
    book.one(transferred, "Transfer(address,address,uint256)", (), *recovered)


def _check_new_recoveries(rows, labels, samples):
    book = RetryEvidence(rows, labels, samples)
    _check_direct_funding(book)
    _check_individual_claim(book, "accounting-global-late-minimum", "composed-global-claim", lp=False)
    _check_individual_claim(book, "accounting-lp-late-minimum", "composed-lp-claim", lp=True)
    _check_allocation_and_close(book)
    _check_liquidity_and_surplus(book)
    _check_pol_and_public_settlement(book)
    _check_basket_retries(book)
    _check_venue_handover(book)
    _check_genesis_retries(book)


def _check_wallet_recoveries(wallet):
    rows = {name: _row_for_receipt(sample) for name, sample in wallet.items()}
    failed, retried = "batch-at-limit-blocked-payout", "batch-at-limit-skips-opt-out"
    _same_call(rows, failed, retried)
    _same_call(rows, "claim-for-opted-out", "claim-for-re-enabled")
    _, asset, _ = _input_args(BATCH, rows[failed]["calldata"])
    blocked, = decode(["address"], bytes.fromhex(wallet[failed]["trace"]["output"][10:]))
    transfer = "transfer(address,uint256)"
    transfers = [call for _, call, _ in calls(wallet[failed]["trace"])
                 if call.get("to", "").lower() == asset and call.get("input", "")[:10] == selector(transfer)]
    require(len(transfers) >= 2 and all(not call.get("error") for call in transfers[:-1])
            and transfers[-1].get("error")
            and _input_args(transfer, transfers[-1]["input"])[0] == blocked,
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
        receipt, trace, frame, parents = _bound_case(
            row, samples[name], target, signature, diamond, selectors, cut_height if name in MAIN_CASES else anchor_height)
        _check_result(receipt, frame, parents, row, error)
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
                _check_retry_scope(name, item["state"])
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
        book = RetryEvidence(rows, labels, samples)

        def scoped(name):
            return outcomes["main"][name]["state"]["before"]["caseState"]

        _check_basket_flash_retry(book, scoped("accounting-flash-late-repayment"))
        _check_create_stake_retry(book, scoped("accounting-create-stake-restricted"), statics)
        _check_native_rebalance_retry(book, scoped("native-lp-rebalance-underfunded"), statics, addresses["manager"])
        _check_native_pol_sequence(book, statics, addresses["generalHookV2"], diamond)
        _check_statics_forfeit_sequence(book, statics)

    require(set(outcomes["wallet"]) == set(WALLET_CASES), "missing or unexpected wallet outcomes")
    for name, (signature, error) in WALLET_CASES.items():
        sample = outcomes["wallet"][name]
        require(sample["case"] == name, "wallet outcome label drift: " + name)
        _check_mined(sample)
        row = _row_for_receipt(sample)
        receipt, _, frame, parents = _bound_case(row, sample, diamond, signature, diamond, selectors,
                                                anchor_height, root_only=True)
        _check_result(receipt, frame, parents, row, error)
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
            _check_mined(sample)
            row = _row_for_receipt(sample)
            receipt, _, frame, parents = _bound_case(row, sample, diamond, CREDIT_SIGNATURES[operation],
                                                    diamond, selectors, anchor_height, root_only=True)
            _check_result(receipt, frame, parents, row, error)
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
    arguments = decode(_signature_types(signature), bytes.fromhex(frame["input"][10:]))
    pool = arguments[0][0] if role == "permissionedRouter" else arguments[0]
    require(target == pool[4] and method.hex() == selector(callback)[2:]
            and context.hex() == selector("HookCallFailed()")[2:],
            "wrapped failure reached a different callback")
    payload = "0x" + reason.hex()
    _typed_revert(payload, error)
    require(any(call.get("type") == "CALL" and call.get("to", "").lower() == target
                and call.get("input", "")[:10] == selector(callback)
                and call.get("error") and call.get("output") == payload for _, call, _ in calls(frame)),
            "wrapped error differs from the observed hook rejection")
