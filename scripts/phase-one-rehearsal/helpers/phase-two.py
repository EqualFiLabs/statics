#!/usr/bin/env python3
"""Stateful Phase 2 release rehearsal. All writes target a loopback Anvil fork."""
import json
import os
import sys
from pathlib import Path
from phase_two_runtime import (
    BASKET, GENERAL, KEY, LAUNCH, LP_LEG, MAX, POOL, Q96, Rehearsal, STAKE_POSITION, ZERO, abi, command,
    data, decoded, event_words, keccak, pack_amounts_hex, selector, validate_reward_funding,
)
from execution_evidence import block, isolated, require, save
import accounting_outcomes
import composed_lifecycle
import configuration_lifecycle
import coverage_baskets
import coverage_configuration
import coverage_markets
import credit_composition_lifecycle
import genesis_lifecycle
import lifecycle_outcomes
import native_lifecycle
import permissioned_lifecycle
import position_lifecycle
from phase_two_pin import (
    BORROW_SIGNATURE, CONVERSION_ZAP_ARGS, CREDIT_FACET_SIGNATURES, CREDIT_SIGNATURES, DRAW_EVENT,
    FACET_COUNT, REPAY_SIGNATURE, SELECTOR_COUNT,
)

PREPARE = "prepareBasketToken(" + BASKET + "," + LAUNCH + ",uint256[],uint256,uint256)"
STAGED = "createBasketStaged(" + BASKET + "," + LAUNCH + ",uint256[],uint256,bytes32,uint256)"
CONTINUE = "continueBasketLaunch(uint256," + LAUNCH + ",uint256[],uint256,uint256)"
FINALIZE = "createBasketPrepared(" + BASKET + "," + LAUNCH + ",uint256[],uint256,bytes32)"
MINT = "mint(uint256,uint256,address,bytes)"
REDEEM = "redeem(uint256,uint256,address,bytes)"
REDEEM_IMPAIRED = "redeemImpaired(uint256,uint256,address,bytes)"
CLAIM_HOLDER_REWARDS = "claimBasketHolderRewards(uint256,uint32)"
RATE = "defaultFeeRate()(uint16,uint16)"
GENERAL_ALLOCATION = "generalFeeAllocation()((uint16,uint16,uint16))"
BASKET_ALLOCATION = "basketFeeAllocation()((uint16,uint16,uint16,uint16))"
REGISTRATION = "poolRegistration(bytes32)((address,address,uint8,address,bool))"
PHASE_SLOT = "0xea30d206b10d004e7f9847c44b48b76ce144f9137bd6caf5687764adb8903763"
RUN = "run(" + KEY + ",uint256,int256,bool,uint160)"
BASKET_PENDING_DISTRIBUTION = "pendingFeeDistribution(bytes32,address)((uint256,uint256,uint256,uint256,uint256))"
MARKET = "(address,address,uint24,int24,uint160,uint256,uint256,bool)"

# The runner cannot silently complete after deleting or skipping a scenario.
LIFECYCLE = (
    "lifecycle-pool-creation-fee", *composed_lifecycle.OPEN, *position_lifecycle.HANDOVER,
    *configuration_lifecycle.CONTROLS, *composed_lifecycle.SETTLE,
    *configuration_lifecycle.REWARD_POLICY, *native_lifecycle.NATIVE,
    *permissioned_lifecycle.PERMISSIONED, *configuration_lifecycle.CONFIGURE,
)
INSTALLER_CASES = frozenset(label for label, _, _ in coverage_configuration.INSTALLERS)
SUPPLEMENTAL_OUTCOMES = accounting_outcomes.OUTCOMES | lifecycle_outcomes.OUTCOMES
require(len(SUPPLEMENTAL_OUTCOMES) == len(accounting_outcomes.OUTCOMES) + len(lifecycle_outcomes.OUTCOMES),
        "duplicate supplemental lifecycle case")
LATE_OUTCOMES = frozenset(("lifecycle-basket-exit-quarantine-denied", "lifecycle-conversion-create-paused"))
ADDITIONAL_LIFECYCLE = {
    *(SUPPLEMENTAL_OUTCOMES.keys() - LATE_OUTCOMES),
    *INSTALLER_CASES, *coverage_configuration.GOVERNANCE, *coverage_markets.MARKET_CASES,
    coverage_baskets.CANCEL, *credit_composition_lifecycle.MANDATORY, *genesis_lifecycle.MANDATORY,
}
MANDATORY = {
    *LIFECYCLE, *ADDITIONAL_LIFECYCLE, *LATE_OUTCOMES,
    "legacy-stake", "legacy-managed-ingress", "upgrade-late-rollback", "upgrade-cut",
    "general-cross-version-create", "general-zero-fee", "general-hook-attacker", "general-create", "general-second-create", "general-rebind",
    "general-liquidity", "general-swap-in", "general-swap-out", "general-second-liquidity", "general-second-swap",
    "general-unauthorized-creator", "general-initialize-squat", "general-direct-create", "general-duplicate",
    "basket-prepare-gate", "basket-prepare", "basket-config-mismatch",
    "basket-expired", "basket-finalization-rollback", "basket-finalize", "basket-finalize-replay", "basket-mint", "basket-redeem",
    "distributor-owner", "distributor-zero", "distributor-peer-blocked",
    "distributor-owner-not-exempt", "distributor-diamond-not-exempt", "distributor-add", "distributor-inbound",
    "distributor-outbound", "distributor-no-allowance", "distributor-transfer-from", "distributor-spender-only",
    "distributor-remove", "distributor-revoked", "manager-approval", "manager-locked", "settlement-forged",
    "second-basket-prepare", "second-basket-finalize", "second-basket-mint",
    "second-basket-isolated", "second-basket-approved", "second-basket-inbound",
    "second-basket-outbound", "second-basket-approval-removed", "second-basket-revoked",
    "basket-swap-in", "basket-swap-out", "basket-exact-output", "same-unlock-replay", "multiple-unlock-replay",
    "basket-managed-ingress", "basket-managed-exit", "basket-holder-funding", "ticket-distributor-replay",
    "basket-raw-liquidity", "basket-claim-mint", "basket-claim-theft", "basket-claim-forged",
    "market-gate", "market-create", "market-liquidity", "market-swap", "market-exit-swap",
    "market-unwind", "market-unwind-replay", "market-historical-exit",
    "market-second-holder-funding", "market-reward-opt-in", "market-reward-swap-in", "market-reward-swap-out",
    "market-reward-exact-output-in", "market-reward-exact-output-out",
    "market-revenue-first", "market-revenue-second", "market-fund-first", "market-fund-second",
    "market-creator-denied", "market-creator-claim-first", "market-creator-claim-second",
    "market-reward-claim-first", "market-reward-claim-second", "market-global-claim",
    "market-pol-creator-denied", "market-pol-creator-activate",
    "multi-pool-revenue", "multi-pool-funding", "legacy-managed-exit", "basket-exit-only", "basket-exit-swap",
    "basket-exit-mint", "basket-exit-redeem", "basket-pol-close", "basket-unwind", "basket-unwind-replay",
    "max-basket-prepare", "max-basket-finalize", "max-basket-mint", "max-basket-swap",
    "max-basket-exit-only", "max-basket-redeem", "max-basket-pol-close", "max-basket-unwind",
    "staged-first", "staged-unauthorized", "staged-mint-blocked", "staged-terms-changed", "staged-complete", "staged-replay",
    "max-staged-first-four", "max-staged-middle-six", "max-staged-last-six", "pol-zero-activation-fee",
    "max-unseeded-launch", "unseeded-mint", "unseeded-liquidity", "inactive-pol-swap",
    "pol-activation-not-creator", "pol-activation-wrong-fee", "pol-activate", "pol-activation-replay",
    "active-pol-swap", "active-pol-settle", "inactive-revenue-settle",
    "impaired-create", "impaired-mint", "impaired-borrow",
    "impaired-owner", "impaired-mark", "impaired-freeze", "impaired-mint-blocked",
    "impaired-ordinary-blocked", "impaired-minimum", "impaired-locked", "impaired-repay",
    "impaired-wallet-exit", "impaired-final-wallet-exit",
    "impaired-reward-liquidity", "impaired-reward-swap-in", "impaired-reward-swap-out",
    "impaired-reward-settle-basket", "impaired-reward-settle-asset", "impaired-reward-liquidity-exit",
    "impaired-reward-opt-out", "impaired-reward-unauthorized", "impaired-reward-frozen",
    "impaired-reward-claim", "impaired-reward-replay", "impaired-reward-dust",
    "conversion-underlying-create", "conversion-underlying-liquidity", "conversion-basket-prepare",
    "conversion-basket-finalize", "conversion-market", "conversion-zap-opt-in", "conversion-buy", "conversion-sell",
}


def check_supplemental_outcomes(cases, *, retained_only=False):
    for name, (signature, error) in SUPPLEMENTAL_OUTCOMES.items():
        if retained_only and name in LATE_OUTCOMES:
            continue
        row = cases.get(name)
        require(row is not None, "missing supplemental lifecycle outcome: " + name)
        require(row["status"] == ("0x0" if error else "0x1")
                and row.get("selector") == "0x" + keccak(signature.encode())[:4].hex(),
                "invalid supplemental lifecycle outcome: " + name)
        if error:
            require(row.get("expectedError", "").startswith("0x" + keccak(error.encode())[:4].hex())
                    and row.get("exactError") is True and "caseState" in row.get("requiredState", ()),
                    "missing exact supplemental error or scoped rollback: " + name)


def check_lifecycle(cases, anchor):
    """Check qualified receipt order against the post-upgrade wallet checkpoint."""
    setup = cases["pol-zero-activation-fee"]
    require(setup["status"] == "0x1" and setup["blockHash"] == anchor["hash"]
            and setup["blockNumber"] == anchor["number"], "post-upgrade checkpoint drift")
    height = int(anchor["number"], 16)
    upgrade = cases["upgrade-cut"]
    require(int(upgrade["blockNumber"], 16) < height, "lifecycle checkpoint precedes cut")
    for name in ADDITIONAL_LIFECYCLE | LATE_OUTCOMES:
        row = cases.get(name)
        require(row and int(row["blockNumber"], 16) > height, "additional lifecycle case precedes checkpoint: " + name)
    check_supplemental_outcomes(cases)
    for name, signature, error in coverage_configuration.INSTALLERS:
        row = cases[name]
        expected_selector, expected_error = ("0x" + keccak(value.encode())[:4].hex() for value in (signature, error))
        require(row["status"] == "0x0" and row.get("selector") == expected_selector
                and row.get("expectedError") == expected_error and row.get("to") == upgrade.get("to")
                and row.get("sender") == upgrade.get("sender"), "invalid installed-state rejection: " + name)
    for name in LIFECYCLE:
        row = cases.get(name)
        require(row and row["status"] == "0x1" and int(row["blockNumber"], 16) > height,
                "missing or out-of-order successful post-upgrade lifecycle receipt: " + name)
        height = int(row["blockNumber"], 16)


def retained_lifecycle(run):
    """Use the same PositionNFT and pool across trading, transfer, controls and settlement."""
    require("upgrade-cut" in run.required and run.required["upgrade-cut"]["status"] == "0x1",
            "retained lifecycle requires the mined upgrade")
    prior = set(run.required)

    def transfer_and_exercise_controls(active, position_id, pool_id, key):
        position_lifecycle.handover(active, position_id, pool_id, key)
        configuration_lifecycle.controls(active, pool_id, position_id)

    with isolated(run) as start:
        # Zero fees restrict creation to the Safe. Exercise the paid public creator path.
        run.govern("lifecycle-pool-creation-fee", "setPoolCreationFee(uint256)", 1)
        coverage_configuration.discover(run)
        coverage_configuration.reject_installers(run)
        coverage_baskets.cancel_staged_launch(run)
        credit_composition_lifecycle.run_credit_composition(run)
        composed_lifecycle.exercise(run, transfer_and_exercise_controls)
        # Use the transferred empty position before subsequent markets mint other positions.
        configuration_lifecycle.exercise_reward_policy(run)
        native_lifecycle.exercise(run)
        permissioned_lifecycle.exercise(run)
        treasury = run.scalar(run.diamond, "treasury()(address)")
        configuration_lifecycle.configure(run)
        # Genesis contracts still bind the original treasury Safe.
        run.govern(None, "setTreasury(address)", treasury)
        coverage_configuration.governance(run)
        genesis_lifecycle.run_genesis(run)
        observed = tuple(name for name in run.required if name not in prior)
        require(tuple(name for name in observed if name not in ADDITIONAL_LIFECYCLE) == LIFECYCLE,
                "incomplete or out-of-order lifecycle evidence")
        require(ADDITIONAL_LIFECYCLE <= set(observed), "missing additional post-cut cases")
        check_supplemental_outcomes(run.required, retained_only=True)
        for name in LIFECYCLE:
            require(run.required[name]["status"] == "0x1", "unsuccessful lifecycle case: " + name)
        for name in INSTALLER_CASES:
            require(run.required[name]["status"] == "0x0", "installed integration accepted reinstallation: " + name)
    return start


class PhaseTwo(Rehearsal):
    def approve(self, token, spender, sender=None, amount=MAX):
        self.send(None, token, data("approve(address,uint256)", spender, amount), sender=sender)

    def pool_id(self, key):
        encoded = command("cast", "abi-encode", "f(address,address,uint24,int24,address)", *map(abi, key))
        return "0x" + keccak(bytes.fromhex(encoded[2:])).hex()

    def swap(self, label, key, direction, amount, action=0, error=None):
        limit = 4295128740 if direction else 1461446703485210103287273052203988822378723970341
        return self.send(label, self.candidate["router"], data(RUN, key, action, amount, direction, limit),
                         value=10**16 if key[0] == ZERO else 0, error=error)

    def legacy(self):
        self.approve(self.statics, self.diamond)
        self.legacy_position = int(self.scalar(self.diamond, "nextPositionId()(uint256)"))
        fee = int(self.scalar(self.diamond, "positionCreationFee()(uint256)"))
        self.send("legacy-stake", self.diamond,
                  data("createAndStake(uint256,address,address[])", 10**18, self.alice, [self.weth]), value=fee)
        self.positions.append(self.legacy_position)
        self.warp(25 * 3600)
        # Use a real historical ETH/STATICS pool and the legacy recorded manager.
        for old in self.fixture["legacyPools"]:
            view = self.scalar(self.diamond, POOL, old["poolId"])
            key = tuple(view[1])
            if key[0] == ZERO and key[1].lower() == self.statics.lower():
                self.legacy_pool = old["poolId"]
                self.pools[self.legacy_pool] = key
                break
        require(hasattr(self, "legacy_pool"), "legacy native STATICS pool missing")
        tick = int(self.call(self.state_view, "getSlot0(bytes32)(uint160,int24,uint24,uint24)", self.legacy_pool)[1])
        spacing = int(self.pools[self.legacy_pool][3])
        lower = (tick // spacing - 10) * spacing
        upper = lower + 20 * spacing
        self.send("legacy-managed-ingress", self.diamond, data(
            "provideLiquidity(uint256,(bytes32,int24,int24,uint128,uint256,uint256,uint256))",
            self.legacy_position, (self.legacy_pool, lower, upper, 10**8, 10**17, 10**22, self.deadline())), value=10**17)
        self.old_leg = self.scalar(self.diamond, LP_LEG, self.legacy_position, self.legacy_pool)

    def reward_source_state(self, hook, currency):
        return dict(
            pending=int(self.scalar(hook, "pendingStakerRewards(address)(uint256)", currency)),
            liability=int(self.scalar(hook, "claimLiability(address)(uint256)", currency)),
            claims=int(self.scalar(self.pool_manager, "balanceOf(address,uint256)(uint256)", hook, int(currency, 16))))

    def upgrade_hook_state(self):
        legacy_pools = {item["poolId"]: self.scalar(self.diamond, POOL, item["poolId"])
                        for item in self.fixture["legacyPools"]}
        currencies = sorted({ZERO, self.weth.lower(),
                             *(c.lower() for pool in legacy_pools.values() for c in pool[1][:2])})
        hooks = {}
        for role in ("generalHook", "generalHookV2", "basketHook"):
            hook = self.candidate[role]
            registrations = {}
            for pool in legacy_pools:
                registration = self.scalar(hook, REGISTRATION, pool)
                registered = registration[4]
                require(registered == (role == "generalHook"), "legacy PoolId hook registration drift")
                registrations[pool] = dict(
                    registration=registration,
                    feeRate=self.scalar(hook, "poolFeeRate(bytes32)((uint16,uint16,bool))", pool) if registered else None,
                    decommissioned=self.scalar(hook, "poolDecommissioned(bytes32)(bool)", pool))
            hooks[role] = dict(address=hook, rates=self.call(hook, RATE),
                               basketAllocation=self.scalar(hook, BASKET_ALLOCATION),
                               generalAllocation=None if role == "basketHook" else self.scalar(hook, GENERAL_ALLOCATION),
                               pools=registrations,
                               books={currency: self.reward_source_state(hook, currency) for currency in currencies})
        return dict(phaseWord=self.rpc("eth_getStorageAt", [self.diamond, PHASE_SLOT, "latest"]),
                    poolCreationFee=int(self.scalar(self.diamond, "poolCreationFee()(uint256)")),
                    safeNonce=self.scalar(self.owner, "nonce()(uint256)"),
                    conversionFacet=self.scalar(self.diamond, "facetAddress(bytes4)(address)",
                                                selector("basketConversionConfiguration()")),
                    creditFacets=[self.scalar(self.diamond, "facetAddress(bytes4)(address)", selector(signature))
                                  for signature in CREDIT_SIGNATURES],
                    pools=legacy_pools, hooks=hooks)

    def upgrade(self):
        self.verify_candidate()
        safe = self.candidate["safeJson"]
        if isinstance(safe, str):
            safe = json.loads(safe)
        targets = [item["to"] for item in safe["transactions"]]
        payloads = [item["data"] for item in safe["transactions"]]
        require(targets == [self.diamond], "candidate batch target differs")
        cut, initializer, _ = decoded(command("cast", "decode-calldata", "--json",
            "diamondCut((address,uint8,bytes4[])[],address,bytes)", payloads[0]))
        require(initializer.lower() == self.candidate["initializer"].lower(), "unexpected combined cut initializer")
        expected_routes = {selected: facet.lower() for facet, _, selectors in cut for selected in selectors}
        require(len(expected_routes) == sum(len(selectors) for _, _, selectors in cut) == SELECTOR_COUNT,
                "combined cut selectors are incomplete or duplicated")
        old_hooks = self.upgrade_hook_state()
        require(old_hooks["conversionFacet"] == ZERO and old_hooks["creditFacets"] == [ZERO] * len(CREDIT_SIGNATURES)
                and int(old_hooks["phaseWord"], 16) & 0xff == 1,
                "fork is already past Phase 1")
        self.observe_upgrade_rollback = True
        forged = data("unlockCallback(bytes)", "0x")
        late = data("execute(address,bytes)", self.candidate["router"], forged)
        self.safe("upgrade-late-rollback", [*targets, self.candidate["actor"]], [*payloads, late],
                  error="OnlyManager()", case_target=self.candidate["router"], case_data=forged,
                  required_calls=[dict(to=self.diamond, selector=payloads[0][:10])])
        self.observe_upgrade_rollback = False
        receipt = self.safe(
            "upgrade-cut", targets, payloads, case_target=self.diamond, case_data=payloads[0], gas_limit=2**24
        )
        self.record_gas("upgrade-cut", receipt)
        general = self.candidate["generalHookV2"]
        pool_manager, hook, installed = self.call(self.diamond, "liquidityIntegration()(address,address,bool)")
        require(installed and pool_manager.lower() == self.pool_manager.lower() and hook.lower() == general.lower(),
                "replacement General hook disconnected")
        new_hooks = self.upgrade_hook_state()
        v1, v2, basket = (new_hooks["hooks"][role] for role in ("generalHook", "generalHookV2", "basketHook"))
        require(v1 == old_hooks["hooks"]["generalHook"] and new_hooks["pools"] == old_hooks["pools"],
                "combined cut changed a legacy pool or V1 book")
        require(v2["rates"] == basket["rates"] == v1["rates"]
                and v2["generalAllocation"] == v1["generalAllocation"]
                and basket["basketAllocation"] == v1["basketAllocation"], "new hook fee policy drift")
        for role in ("generalHookV2", "basketHook"):
            require(new_hooks["hooks"][role]["pools"] == old_hooks["hooks"][role]["pools"]
                    and new_hooks["hooks"][role]["books"] == old_hooks["hooks"][role]["books"],
                    "combined cut reassigned an existing registration or claim")
        require(int(new_hooks["phaseWord"], 16) & 0xff == 2
                and int(new_hooks["safeNonce"]) == int(old_hooks["safeNonce"]) + 1
                and new_hooks["poolCreationFee"] == 0,
                "combined cut did not activate Phase 2 with owner-only pool creation")
        self.verify_conversion_bindings()
        facets = self.scalar(self.diamond, "facets()((address,bytes4[])[])")
        routes = {selected: address.lower() for address, selectors in facets for selected in selectors}
        require(len(facets) == FACET_COUNT and sum(len(f[1]) for f in facets) == SELECTOR_COUNT
                and routes == expected_routes, "incomplete or misrouted combined Phase 2 cut")
        require(self.scalar(self.diamond, "owner()(address)").lower() == self.owner.lower(), "owner changed")
        require(self.scalar(self.diamond, "liquidityManager()(address,bool)").lower() == self.candidate["manager"].lower(),
                "replacement manager disconnected")
        require(self.scalar(self.diamond, LP_LEG, self.legacy_position, self.legacy_pool) == self.old_leg, "legacy LP manager/state changed")
        for signature in ("morpho()", "weth()"):
            require(self.scalar(self.diamond, "facetAddress(bytes4)(address)", selector(signature)) == ZERO,
                    "deferred module activated")
        for address in (self.owner, self.diamond, self.pool_manager, self.alice, self.bob):
            require(not self.scalar(self.diamond, "isBasketDistributor(uint256,address)(bool)", 0, address), "registry not empty")
        self.record_selector_inventory(facets)
        save(self.root / "combined-upgrade-state.json", dict(before=old_hooks, after=new_hooks,
            cutTransactionHash=receipt["transactionHash"]))
        # Existing seeded scenarios use free explicit activation. The opt-in lifecycle
        # below exercises a nonzero activation fee.
        self.govern("pol-zero-activation-fee", "setProtocolPolActivationFee(uint256)", 0)

    def verify_conversion_bindings(self):
        config = self.scalar(self.diamond, "basketConversionConfiguration()((address,address,address,address))")
        roles = ("conversionHook", "conversionZap", "conversionRouter")
        require([value.lower() for value in config] ==
                [*(self.candidate[role].lower() for role in roles), self.pool_manager.lower()],
                "combined cut conversion configuration drift")
        require(self.scalar(self.diamond, "facetAddress(bytes4)(address)", selector("basketConversionConfiguration()")).lower()
                == self.candidate["conversionFacet"].lower(), "conversion selector routed to another deployment")
        for role, signatures in CREDIT_FACET_SIGNATURES.items():
            for signature in signatures:
                require(self.scalar(self.diamond, "facetAddress(bytes4)(address)", selector(signature)).lower()
                        == self.candidate[role].lower(), "credit conversion selector routed to another deployment")
        for role in roles:
            adapter = self.candidate[role]
            require(self.scalar(adapter, "poolManager()(address)").lower() == self.pool_manager.lower()
                    and self.scalar(adapter, "core()(address)").lower() == self.diamond.lower(),
                    "conversion adapter bound to another deployment")
            if role != "conversionHook":
                require(self.scalar(adapter, "hook()(address)").lower() == self.candidate["conversionHook"].lower(),
                        "conversion adapter bound to another hook")
        require(int(self.candidate["conversionHook"], 16) & 0x3fff == 0x2888,
                "conversion hook permissions drift")

    def record_selector_inventory(self, facets):
        inventory = []
        artifacts = self.artifacts()
        conversion = self.candidate["conversionFacet"].lower()
        for address, selectors in facets:
            runtime = bytes.fromhex(self.code(address)[2:])
            if address.lower() == conversion:
                matching = []
                for name, artifact in artifacts:
                    if name != "BasketConversionFacet":
                        continue
                    try:
                        self.release_gate.check_runtime(artifact, runtime)
                    except ValueError:
                        continue
                    matching.append((name, artifact))
            else:
                matching = [(name, artifact) for name, artifact in artifacts
                            if artifact.get("deployedBytecode", {}).get("object", "").removeprefix("0x").lower() == runtime.hex()]
            require(bool(matching), "facet differs from isolated build")
            name, artifact = matching[0]
            for selected in selectors:
                signatures = [sig for sig, value in artifact["methodIdentifiers"].items() if "0x" + value == selected]
                require(len(signatures) == 1, "unknown or ambiguous installed selector")
                inventory.append(dict(selector=selected, signatures=signatures, facet=name, facetAddress=address))
        save(self.root / "phase-two-selector-inventory.json", inventory)

    def general(self):
        self.generals = []
        self.reward_swap_receipts = {}
        legacy_key = (ZERO, self.statics, 500, 10, self.legacy_hook)
        legacy_pool_id = self.pool_id(legacy_key)
        legacy_pool = self.scalar(self.diamond, POOL, legacy_pool_id)
        require(legacy_pool[0].lower() == legacy_pool_id.lower()
                and legacy_pool[1][4].lower() == self.legacy_hook.lower(), "legacy pool registry drift")
        params = (ZERO, self.statics, 500, 10, Q96, (500, 500), self.owner, False, 9199, self.deadline())
        creation = data("createPool(" + GENERAL + ",bytes)", params, "0x")
        self.safe("general-cross-version-create", [self.diamond], [creation],
                  case_target=self.diamond, case_data=creation)
        replacement = self.candidate["generalHookV2"]
        pool_id = self.pool_id((*legacy_key[:4], replacement))
        pool = self.scalar(self.diamond, POOL, pool_id)
        require(pool_id != legacy_pool_id and pool[0].lower() == pool_id.lower()
                and pool[1][4].lower() == replacement.lower(), "new General pool missed V2")
        require(self.scalar(self.diamond, POOL, legacy_pool_id) == legacy_pool, "legacy pool registry changed")
        for index, label in enumerate(("general-create", "general-second-create")):
            lp_fee, spacing = ((3000, 60), (500, 60))[index]
            params = (ZERO, self.statics, lp_fee, spacing, Q96, (500, 500), self.owner, False, index, self.deadline())
            hook = self.candidate["generalHookV2"]
            creation = data("createPool(" + GENERAL + ",bytes)", params, "0x")
            if index == 0:
                self.send("general-zero-fee", self.diamond, creation, error="NotContractOwner(address,address)")
                key = (ZERO, self.statics, lp_fee, spacing, hook)
                self.send("general-hook-attacker", hook,
                          data("registerPool(" + KEY + ",uint8,address)", key, 2, self.alice),
                          error="OnlyStaticsDiamond(address)")
            self.safe(label, [self.diamond], [creation], case_target=self.diamond, case_data=creation)
            key = (ZERO, self.statics, lp_fee, spacing, hook)
            pool_id = self.pool_id(key)
            self.pools[pool_id] = key
            self.generals.append((pool_id, key))
            registration = self.scalar(hook,
                "poolRegistration(bytes32)((address,address,uint8,address,bool))", pool_id)
            require(registration[2] == 2 and registration[3].lower() == self.owner.lower() and registration[4],
                    "general pool registration mismatch")
            require(self.scalar(hook, "staticsDiamond()(address)").lower() == self.diamond.lower(), "wrong Diamond binding")
            if index == 0:
                self.send("general-rebind", hook, data("registerPool(" + KEY + ",uint8,address)", key, 2, self.alice),
                          error="OnlyStaticsDiamond(address)")
            self.approve(self.statics, self.candidate["router"])
            self.send("general-liquidity" if index == 0 else "general-second-liquidity", self.candidate["router"],
                      data(RUN, key, 1, 10**16, True, 0), value=10**17)
            label = "general-swap-in" if index == 0 else "general-second-swap"
            self.reward_swap_receipts[label] = self.swap(label, key, True, -10**12)
            if index == 0:
                self.reward_swap_receipts["general-swap-out"] = self.swap("general-swap-out", key, False, -10**12)
        require(self.generals[0][0] != self.generals[1][0]
                and self.generals[0][1][4].lower() == self.generals[1][1][4].lower(),
                "general pools must have distinct PoolIds on the General hook")

        self.govern(None, "setPoolCreationFee(uint256)", 1)
        params = (ZERO, self.statics, 100, 60, Q96, (500, 500), self.alice, False, 9101, self.deadline())
        creation = data("createPool(" + GENERAL + ",bytes)", params, "0x")
        key = (ZERO, self.statics, 100, 60, self.candidate["generalHookV2"])
        self.send("general-unauthorized-creator", self.diamond, creation, sender=self.bob, value=1,
                  error="InvalidCreatorAuthorization(address)")
        self.send("general-initialize-squat", self.pool_manager, data("initialize(" + KEY + ",uint160)", key, Q96),
                  sender=self.bob, error=data("WrappedError(address,bytes4,bytes,bytes)", self.candidate["generalHookV2"],
                    selector("afterInitialize(address," + KEY + ",uint160,int24)"), selector("PoolNotRegistered()"), selector("HookCallFailed()")))
        self.send("general-direct-create", self.diamond, creation, sender=self.alice, value=1)
        self.send("general-duplicate", self.diamond, creation, sender=self.alice, value=1,
                  error="ProtocolPoolAlreadyRegistered(bytes32,uint8)")
        pool_id = self.pool_id(key)
        require(self.scalar(self.diamond, POOL, pool_id)[6].lower() == self.alice.lower(),
                "direct creator attribution changed")
        self.pools[pool_id] = key
        self.generals.append((pool_id, key))
        self.govern(None, "setPoolCreationFee(uint256)", 0)

    def prepared_basket(self):
        assets = [self.weth, self.statics]
        params = ("RehearsalBasket", "rBASK", assets, [10**16, 10**18], [(0, 0)], [(0, 0)], 5, 100, 25, 9500, 500, 2592000)
        pools = [(3000, 60, Q96, 10**16, True), (3000, 60, Q96, 10**16, True)]
        maximums = [10**20, 10**22]
        deadline = self.deadline()
        prepare = data(PREPARE, params, pools, maximums, deadline, 0)
        self.send("basket-prepare-gate", self.diamond, prepare, error="PermissionlessPoolCreationDisabled()")
        before = [self.scalar(asset, "balanceOf(address)(uint256)", self.owner) for asset in assets]
        receipt = self.safe("basket-prepare", [self.diamond], [prepare], case_target=self.diamond, case_data=prepare)
        topic = "0x" + keccak(b"PreparedBasketTokenDeployed(bytes32,uint256,address)").hex()
        event = next(log for log in receipt["logs"] if log["address"].lower() == self.diamond.lower() and log["topics"][0] == topic)
        preparation = event["topics"][1]
        self.preparations.append(preparation)
        token = "0x" + event["data"][-40:]
        self.identities.append(token)
        basket_id, actual_token, finalized = self.call(self.diamond, "preparedBasketContracts(bytes32)(uint256,address,bool)", preparation)
        require(actual_token.lower() == token.lower() and not finalized, "prepared identity mismatch")
        require(int(self.scalar(token, "totalSupply()(uint256)")) == 0, "preparation funded supply")
        require(before == [self.scalar(asset, "balanceOf(address)(uint256)", self.owner) for asset in assets], "preparation moved backing")
        changed = (*params[:6], 6, *params[7:])
        mismatch = data(FINALIZE, changed, pools, maximums, deadline, preparation)
        self.safe("basket-config-mismatch", [self.diamond], [mismatch], error="PreparationIntentMismatch()",
                  case_target=self.diamond, case_data=mismatch)
        expired = data(FINALIZE, params, pools, maximums, 1, preparation)
        self.safe("basket-expired", [self.diamond], [expired], error="LaunchDeadlineExpired(uint256,uint256)",
                  case_target=self.diamond, case_data=expired)
        for asset in assets:
            self.approve(asset, self.diamond, sender=self.owner)
        finalize = data(FINALIZE, params, pools, maximums, deadline, preparation)
        forged = data("unlockCallback(bytes)", "0x")
        late = data("execute(address,bytes)", self.candidate["router"], forged)
        self.safe("basket-finalization-rollback", [self.diamond, self.candidate["actor"]], [finalize, late],
                  error="OnlyManager()", case_target=self.candidate["router"], case_data=forged,
                  required_calls=[dict(to=self.diamond, selector=finalize[:10])])
        require(int(self.scalar(token, "totalSupply()(uint256)")) == 0, "failed finalization left funded supply")
        self.safe("basket-finalize", [self.diamond], [finalize], case_target=self.diamond, case_data=finalize)
        self.assets.append(token)
        self.baskets.append((int(basket_id), token))
        self.basket_id, self.token = int(basket_id), token
        self.safe("basket-finalize-replay", [self.diamond], [finalize], error="PreparationIntentMismatch()",
                  case_target=self.diamond, case_data=finalize)
        self.basket_keys = []
        for asset in assets:
            view = self.scalar(self.diamond,
                "canonicalPool(uint256,address)((bytes32,address,address,address,address,address,uint24,int24,int24))",
                basket_id, asset)
            key = (view[3], view[4], int(view[6]), int(view[7]), view[5])
            require(key[4].lower() == self.candidate["basketHook"].lower(), "canonical pool does not use Basket hook")
            self.pools[view[0]] = key
            self.basket_keys.append(key)
        for asset in assets:
            self.approve(asset, self.diamond)
        amounts = self.scalar(self.diamond, "quoteMint(uint256,uint256)(uint256[])", basket_id, 10**19)
        self.send("basket-mint", self.diamond, data(MINT, basket_id, 10**19, self.alice, pack_amounts_hex(map(int, amounts))))
        self.send("basket-redeem", self.diamond, data(REDEEM, basket_id, 10**17, self.alice, pack_amounts_hex([0, 0])))

    def second_basket(self):
        assets = [self.weth, self.statics]
        params = ("SecondRehearsalBasket", "rBAS2", assets, [10**16, 10**18], [(0, 0)], [(0, 0)],
                  5, 100, 25, 9500, 500, 2592000)
        pools = [(3000, 60, Q96, 10**16, True), (3000, 60, Q96, 10**16, True)]
        maximums = [10**20, 10**22]
        deadline = self.deadline()
        prepare = data(PREPARE, params, pools, maximums, deadline, 2)
        receipt = self.safe("second-basket-prepare", [self.diamond], [prepare], case_target=self.diamond, case_data=prepare)
        topic = "0x" + keccak(b"PreparedBasketTokenDeployed(bytes32,uint256,address)").hex()
        event = next(log for log in receipt["logs"] if log["address"].lower() == self.diamond.lower() and log["topics"][0] == topic)
        preparation = event["topics"][1]
        token = "0x" + event["data"][-40:]
        self.preparations.append(preparation)
        self.identities.append(token)
        basket_id, actual, finalized = self.call(self.diamond, "preparedBasketContracts(bytes32)(uint256,address,bool)", preparation)
        require(actual.lower() == token.lower() and not finalized, "second preparation mismatch")
        finalize = data(FINALIZE, params, pools, maximums, deadline, preparation)
        self.safe("second-basket-finalize", [self.diamond], [finalize], case_target=self.diamond, case_data=finalize)
        self.assets.append(token)
        self.baskets.append((int(basket_id), token))
        require(not self.scalar(self.diamond, "isBasketDistributor(uint256,address)(bool)", basket_id, self.bob),
                "approval leaked to the new basket")
        quote = self.scalar(self.diamond, "quoteMint(uint256,uint256)(uint256[])", basket_id, 10**18)
        self.send("second-basket-mint", self.diamond,
                  data(MINT, basket_id, 10**18, self.alice, pack_amounts_hex(map(int, quote))))
        self.second_token = token
        self.second_basket_id = int(basket_id)

    def distributors(self):
        signature = "setBasketDistributor(uint256,address,bool)"
        self.send("distributor-owner", self.diamond, data(signature, self.basket_id, self.bob, True), error="NotContractOwner(address,address)")
        self.govern("distributor-zero", signature, self.basket_id, ZERO, True, error="InvalidDistributor(address)")
        self.send("distributor-peer-blocked", self.token, data("transfer(address,uint256)", self.bob, 10**17), error="TransferNotAuthorized(address,address,uint256)")
        self.send("distributor-owner-not-exempt", self.token,
                  data("transfer(address,uint256)", self.owner, 1),
                  error="TransferNotAuthorized(address,address,uint256)")
        self.send("distributor-diamond-not-exempt", self.token,
                  data("transfer(address,uint256)", self.diamond, 1),
                  error="TransferNotAuthorized(address,address,uint256)")
        receipt = self.govern("distributor-add", signature, self.basket_id, self.bob, True)
        topic = "0x" + keccak(b"BasketDistributorSet(uint256,address,bool)").hex()
        require(any(log["address"].lower() == self.diamond.lower() and log["topics"][0] == topic for log in receipt["logs"]),
                "distributor event absent")
        self.second_basket()
        self.send("distributor-inbound", self.token, data("transfer(address,uint256)", self.bob, 10**18))
        self.send("second-basket-isolated", self.second_token,
                  data("transfer(address,uint256)", self.bob, 10**17),
                  error="TransferNotAuthorized(address,address,uint256)")
        self.govern("second-basket-approved", signature, self.second_basket_id, self.bob, True)
        self.send("second-basket-inbound", self.second_token,
                  data("transfer(address,uint256)", self.bob, 10**17))
        self.send("second-basket-outbound", self.second_token,
                  data("transfer(address,uint256)", self.alice, 5*10**16), sender=self.bob)
        self.send("distributor-outbound", self.token, data("transfer(address,uint256)", self.alice, 10**17), sender=self.bob)
        self.send("distributor-no-allowance", self.token, data("transferFrom(address,address,uint256)", self.alice, self.bob, 10**17),
                  sender=self.bob, error="ERC20InsufficientAllowance(address,uint256,uint256)")
        self.approve(self.token, self.bob, amount=10**18)
        self.send("distributor-transfer-from", self.token, data("transferFrom(address,address,uint256)", self.alice, self.bob, 10**17), sender=self.bob)
        self.send("distributor-spender-only", self.token,
                  data("transferFrom(address,address,uint256)", self.alice, self.candidate["actor"], 10**17), sender=self.bob,
                  error="TransferNotAuthorized(address,address,uint256)")
        self.govern("distributor-remove", signature, self.basket_id, self.bob, False)
        self.govern("second-basket-approval-removed", signature, self.second_basket_id, self.bob, False)
        self.send("second-basket-revoked", self.second_token,
                  data("transfer(address,uint256)", self.alice, 1), sender=self.bob,
                  error="TransferNotAuthorized(address,address,uint256)")
        self.send("distributor-revoked", self.token, data("transfer(address,uint256)", self.alice, 10**17), sender=self.bob,
                  error="TransferNotAuthorized(address,address,uint256)")
        self.govern("manager-approval", signature, self.basket_id, self.pool_manager, True)
        self.send("manager-locked", self.token, data("transfer(address,uint256)", self.pool_manager, 1), error="PoolManagerLocked()")

    def settlement(self):
        key = self.basket_keys[0]
        basket_zero = key[0].lower() == self.token.lower()
        pool = self.pool_id(key)
        require(self.scalar(self.diamond, coverage_baskets.ACCRUAL, pool) is False,
                "new Basket pool has eligible rewards before holder maturity")
        for asset in (key[0], key[1]):
            self.approve(asset, self.candidate["router"])
        forged = data("authorizeBasketPoolSettlement(bytes32,int256,uint8)", self.pool_id(key), 0, 0)
        self.send("settlement-forged", self.diamond, forged, error="OnlyRegisteredBasketHook(address,address)")
        for label, direction, amount in (
                ("basket-swap-in", basket_zero, -10**14),
                ("basket-swap-out", not basket_zero, -10**12),
                ("basket-exact-output", not basket_zero, 10**12)):
            self.reward_swap_receipts[label] = self.swap(label, key, direction, amount)
        self.swap("same-unlock-replay", key, basket_zero, -10**12, action=6,
                  error="SettlementBudgetExceeded(bool,uint256,uint256)")
        self.swap("multiple-unlock-replay", key, basket_zero, -10**12, action=5,
                  error="SettlementBudgetExceeded(bool,uint256,uint256)")
        self.send("basket-raw-liquidity", self.candidate["router"], data(RUN, key, 1, 10**12, basket_zero, 0))
        self.send("basket-claim-mint", self.candidate["router"], data(RUN, key, 2, -(10**12), basket_zero, 0))
        claims = int(self.scalar(self.pool_manager, "balanceOf(address,uint256)(uint256)",
                                 self.candidate["router"], int(self.token, 16)))
        require(claims > 0, "restricted claim attack lacks real ERC-6909 claims")
        self.send("basket-claim-theft", self.candidate["router"], data(RUN, key, 3, 1, basket_zero, 0),
                  error="SettlementBudgetExceeded(bool,uint256,uint256)", case_target=self.token,
                  case_data=data("transfer(address,uint256)", self.alice, 1))
        forged_claim = data("authorizeBasketPoolClaim(bytes32,address,address,uint256)", self.pool_id(key), self.token, self.alice, 1)
        self.send("basket-claim-forged", self.diamond, forged_claim, error="OnlyRegisteredBasketHook(address,address)")
        self.warp(25 * 3600)
        require(self.scalar(self.diamond, coverage_baskets.ACCRUAL, pool) is True,
                "mature holders did not make the Basket pool eligible for rewards")
        self.approve(self.token, self.diamond)
        before = self.holder_reserve(self.basket_id, self.token)
        self.send("basket-holder-funding", self.diamond,
                  data("fundBasketHolderRewards(uint256,address,uint256)", self.basket_id, self.token, 10**18))
        require(self.holder_reserve(self.basket_id, self.token) - before == 10**18,
                "holder funding did not reserve actual BasketTokens")
        actor = self.candidate["actor"]
        self.govern(None, "setBasketDistributor(uint256,address,bool)", self.basket_id, actor, True)
        self.send(None, self.token, data("transfer(address,uint256)", actor, 10**18))
        self.send(None, actor, data("execute(address,bytes)", self.token, data("approve(address,uint256)", self.diamond, MAX)))
        deposit = data("fundBasketHolderRewards(uint256,address,uint256)", self.basket_id, self.token, 10**17)
        replay = data("transfer(address,uint256)", self.diamond, 10**17)
        self.safe("ticket-distributor-replay", [actor, self.diamond, actor],
                  [data("execute(address,bytes)", self.diamond, deposit),
                   data("setBasketDistributor(uint256,address,bool)", self.basket_id, actor, False), data("execute(address,bytes)", self.token, replay)],
                  error="TransferNotAuthorized(address,address,uint256)", case_target=self.token, case_data=replay,
                  required_calls=[dict(to=self.diamond, selector=deposit[:10]),
                                  dict(to=self.diamond, selector=selector("setBasketDistributor(uint256,address,bool)"))])
        self.govern(None, "setBasketDistributor(uint256,address,bool)", self.basket_id, actor, False)

    def independent_market(self):
        params = (self.token, self.second_token, 3000, 60, Q96, 0, self.deadline(), False)
        hook = self.candidate["basketHook"]
        create = data("createBasketMarket(" + MARKET + ")", params)
        self.send("market-gate", self.diamond, create, error="PermissionlessMarketCreationDisabled()")
        self.govern(None, "setPoolCreationFee(uint256)", 1)
        params = (*params[:5], 1, *params[6:])
        create = data("createBasketMarket(" + MARKET + ")", params)
        receipt = self.send("market-create", self.diamond, create, value=1)
        self.govern(None, "setPoolCreationFee(uint256)", 0)
        first, second = sorted((self.token, self.second_token), key=lambda value: int(value,16))
        key = (first, second, 3000, 60, hook)
        pool_id = self.pool_id(key)
        self.market_key, self.market_id = key, pool_id
        self.pools[pool_id] = key
        require(self.scalar(self.diamond, "protocolPoolCreator(bytes32)(address)", pool_id).lower() == self.alice.lower(),
                "market creator is not the caller")
        registration = self.scalar(hook, "poolRegistration(bytes32)((address,address,uint8,address,bool))", pool_id)
        require(registration[3].lower() == self.alice.lower(), "hook creator differs from Diamond")
        topic = "0x" + keccak(b"BasketMarketCreated(bytes32,address,address,uint256)").hex()
        event = next(log for log in receipt["logs"] if log["address"].lower() == self.diamond.lower() and log["topics"][0] == topic)
        require(event["topics"][1].lower() == pool_id.lower()
                and event["topics"][2][-40:].lower() == self.alice[2:].lower(), "market creation event creator differs")
        require(self.scalar(self.diamond, POOL, pool_id)[1][4].lower() == hook.lower(), "market hook mismatch")
        canonical = self.scalar(self.diamond,
            "canonicalPool(uint256,address)((bytes32,address,address,address,address,address,uint24,int24,int24))",
            self.basket_id, self.weth)[0]
        require(canonical != pool_id, "market rewrote canonical pointer")
        self.approve(self.token, self.candidate["router"])
        self.approve(self.second_token, self.candidate["router"])
        self.send("market-liquidity", self.candidate["router"], data(RUN,key,1,10**16,True,0))
        self.swap("market-swap", key, True, -10**12)

    def market_rewards(self):
        key, pool_id = self.market_key, self.market_id
        tokens = [self.token, self.second_token]
        basket_ids = [self.basket_id, self.second_basket_id]
        # Flush the earlier pre-eligibility trade so the following deltas are isolated.
        for token in tokens:
            self.send(None, self.diamond, data("settleProtocolPoolRevenue(bytes32,address)", pool_id, token))
        self.approve(self.second_token, self.diamond)
        self.send("market-second-holder-funding", self.diamond,
                  data("fundBasketHolderRewards(uint256,address,uint256)", self.second_basket_id, self.second_token, 10**17))
        self.send("market-reward-opt-in", self.diamond,
                  data("optInRewardAssets(uint256,address[])", self.legacy_position, tokens))
        self.warp(25 * 3600)
        for token in tokens:
            require(self.scalar(self.diamond, "canAccrueBasketCurrencyRewards(bytes32,address,uint256)(bool)", pool_id, token, 1),
                    "basket currency has no eligible beneficiary")
        for label, direction, amount in (
                ("market-reward-swap-in", True, -10**12), ("market-reward-swap-out", False, -10**12),
                ("market-reward-exact-output-in", True, 10**12), ("market-reward-exact-output-out", False, 10**12)):
            before = [int(self.scalar(key[4], "claimLiability(address)(uint256)", token)) for token in tokens]
            self.swap(label, key, direction, amount)
            require(all(int(self.scalar(key[4], "claimLiability(address)(uint256)", token)) > old
                        for token, old in zip(tokens, before)), "swap did not collect both basket currencies")
        global_earned = self.scalar(self.diamond, "pendingRewards(uint256,address[])(uint256[])", self.legacy_position, tokens)
        require(all(int(amount) > 0 for amount in global_earned), "global basket rewards missing")
        for index, (token, basket_id, suffix) in enumerate(zip(tokens, basket_ids, ["first", "second"])):
            pending = list(map(int, self.scalar(key[4],
                BASKET_PENDING_DISTRIBUTION, pool_id, token)))
            require(pending[0] > 0, "basket-holder fee missing")
            other = self.holder_reserve(basket_ids[1 - index], tokens[1 - index])
            before = self.holder_reserve(basket_id, token)
            self.send("market-revenue-" + suffix, self.diamond, data("settleProtocolPoolRevenue(bytes32,address)", pool_id, token))
            require(self.holder_reserve(basket_id, token) - before == pending[0],
                    "fee credited to the wrong basket")
            require(self.holder_reserve(basket_ids[1 - index], tokens[1 - index]) == other,
                    "foreign basket reward index changed")
            self.send(None, self.diamond, data("settleProtocolPoolRevenue(bytes32,address)", pool_id, token))
            require(self.holder_reserve(basket_id, token) == before + pending[0],
                    "repeated settlement indexed fees twice")
            self.send("market-fund-" + suffix, self.diamond, data("settlePublicSwapRewards(address,uint256)", token, MAX))
            require(int(self.scalar(key[4], "pendingStakerRewards(address)(uint256)", token)) == 0,
                    "global basket fee backing remains pending")
            if index == 0:
                denied = data("claimCreatorRevenue(bytes32,address,address,uint256)", pool_id, token, self.owner, 0)
                self.safe("market-creator-denied", [self.diamond], [denied], error="OnlyPoolCreator(address,address)",
                          case_target=self.diamond, case_data=denied)
            credit = int(self.scalar(self.diamond, "creatorRevenue(bytes32,address)(uint256)", pool_id, token))
            balance = int(self.scalar(token, "balanceOf(address)(uint256)", self.alice))
            self.send("market-creator-claim-" + suffix, self.diamond,
                      data("claimCreatorRevenue(bytes32,address,address,uint256)", pool_id, token, self.alice, credit))
            require(int(self.scalar(token, "balanceOf(address)(uint256)", self.alice)) - balance == credit,
                    "market creator did not receive its fee")
            expected = self.holder_earned(basket_id, self.alice, token)
            require(expected > 0, "basket fee is not claimable")
            balance = int(self.scalar(token, "balanceOf(address)(uint256)", self.alice))
            self.send("market-reward-claim-" + suffix, self.diamond,
                      data(CLAIM_HOLDER_REWARDS, basket_id, 1))
            require(int(self.scalar(token, "balanceOf(address)(uint256)", self.alice)) - balance == expected,
                    "basket reward claim did not pay its currency")
        require(self.scalar(self.diamond, "pendingRewards(uint256,address[])(uint256[])", self.legacy_position, tokens)
                == global_earned, "funding or basket claims changed global reward ownership")
        before = [int(self.scalar(token, "balanceOf(address)(uint256)", self.alice)) for token in tokens]
        self.send("market-global-claim", self.diamond,
                  data("claimRewards(uint256,address[],address,uint256[])", self.legacy_position, tokens, self.alice, [0, 0]))
        for token, old, expected in zip(tokens, before, global_earned):
            require(int(self.scalar(token, "balanceOf(address)(uint256)", self.alice)) - old == int(expected),
                    "global reward payout changed")
            require(int(self.scalar(token, "balanceOf(address)(uint256)", self.diamond)) >=
                    int(self.scalar(self.diamond, "globalReservedByToken(address)(uint256)", token)), "basket custody shortfall")
        activation_fee = 10**12
        self.govern(None, "setProtocolPolActivationFee(uint256)", activation_fee)
        activate = data("activateProtocolPoolPol(bytes32)", pool_id)
        self.safe("market-pol-creator-denied", [self.diamond], [activate], values=[activation_fee],
                  error="OnlyPoolCreator(address,address)", case_target=self.diamond, case_data=activate)
        self.send("market-pol-creator-activate", self.diamond, activate, value=activation_fee)
        require(self.scalar(self.diamond, "protocolPolFundingConfig(bytes32)(bool,bool,uint16)", pool_id),
                "market creator could not activate POL")
        self.govern(None, "setProtocolPolActivationFee(uint256)", 0)

    def managed_and_accounting(self):
        key = self.basket_keys[0]
        pool = self.pool_id(key)
        position = int(self.scalar(self.diamond, "nextPositionId()(uint256)"))
        fee = int(self.scalar(self.diamond, "positionCreationFee()(uint256)"))
        self.send(None, self.diamond, data("createPosition(address)", self.alice), value=fee)
        self.positions.append(position)
        self.approve(self.token, self.diamond)
        self.approve(self.weth, self.diamond)
        self.send("basket-managed-ingress", self.diamond, data(
            "provideLiquidity(uint256,(bytes32,int24,int24,uint128,uint256,uint256,uint256))",
            position, (pool, -887220, 887220, 10**10, 10**18, 10**18, self.deadline())))
        leg = self.scalar(self.diamond,
            LP_LEG, position, pool)
        require(leg[0].lower() == self.candidate["manager"].lower(), "new restricted LP uses old manager")
        self.send("basket-managed-exit", self.diamond,
                  data("exitLiquidity(uint256,bytes32,uint256,uint256,uint256)", position, pool, 0, 0, self.deadline()))
        # Settle one source and prove every other pool's pending liability remains local.
        first_id, first_key = self.generals[0]
        second_id, second_key = self.generals[1]
        first_pending = self.scalar(first_key[4],
            "pendingFeeDistribution(bytes32,address)((uint256,uint256,uint256,uint256))", first_id, ZERO)
        pending = self.scalar(second_key[4],
            "pendingFeeDistribution(bytes32,address)((uint256,uint256,uint256,uint256))", second_id, ZERO)
        require(sum(map(int, first_pending)) > 0 and sum(map(int, pending)) > 0,
                "multi-pool settlement lacks fee-bearing claims")
        self.send("multi-pool-revenue", self.diamond,
                  data("settleProtocolPoolRevenue(bytes32,address)", first_id, ZERO))
        require(sum(map(int, self.scalar(first_key[4],
                    "pendingFeeDistribution(bytes32,address)((uint256,uint256,uint256,uint256))", first_id, ZERO)))
                < sum(map(int, first_pending)), "source pool liability was not settled")
        require(self.scalar(second_key[4],
                    "pendingFeeDistribution(bytes32,address)((uint256,uint256,uint256,uint256))", second_id, ZERO)
                == pending, "settled foreign pool liability")
        before = self.funding_state()
        receipt = self.send("multi-pool-funding", self.diamond,
                            data("settlePublicSwapRewards(address,uint256)", self.weth, MAX))
        evidence = dict(diamond=self.diamond, weth=self.weth, before=before, after=self.funding_state(),
                        poolIds=dict(generalFirst=first_id, generalSecond=second_id, basket=pool),
                        transactionHash=receipt["transactionHash"])
        validate_reward_funding(evidence, receipt, self.reward_swap_receipts, self.candidate)
        save(self.root / "multi-pool-funding.json", evidence)
        self.send("legacy-managed-exit", self.diamond,
                  data("exitLiquidity(uint256,bytes32,uint256,uint256,uint256)", self.legacy_position,
                       self.legacy_pool, 0, 0, self.deadline()))
        for asset in self.assets:
            require(int(self.scalar(self.diamond, "globalReservedByToken(address)(uint256)", asset))
                    <= int(self.scalar(asset, "balanceOf(address)(uint256)", self.diamond)), "custody shortfall")
        require(int(self.scalar(self.diamond, STAKE_POSITION, self.legacy_position)[0])
                == 10**18, "legacy principal changed")

    def funding_state(self):
        sources = {
            "legacyNative": (self.legacy_hook, ZERO),
            "legacyWeth": (self.legacy_hook, self.weth),
            "generalNative": (self.candidate["generalHookV2"], ZERO),
            "basketWeth": (self.candidate["basketHook"], self.weth),
        }
        fee_account = "0x" + keccak(b"statics.custody.account.fees").hex()
        return dict(
            sources={name: self.reward_source_state(hook, currency) for name, (hook, currency) in sources.items()},
            unfunded=int(self.scalar(self.diamond, "unfundedSwapRewards(address)(uint256)", self.weth)),
            balance=int(self.scalar(self.weth, "balanceOf(address)(uint256)", self.diamond)),
            nativeBalance=int(self.rpc("eth_getBalance", [self.diamond, "latest"]), 16),
            globalReserve=int(self.scalar(self.diamond, "globalReservedByToken(address)(uint256)", self.weth)),
            feeReserve=int(self.scalar(self.diamond, "reservedByAccount(bytes32,address)(uint256)", fee_account, self.weth)),
            rewardBook=self.scalar(self.diamond, "rewardAsset(address)((uint256,uint256,uint256,uint256,uint256,uint256,uint256))", self.weth),
            positionRewards=self.scalar(self.diamond, "pendingRewards(uint256,address[])(uint256[])", self.legacy_position, [self.weth]))

    def later_morpho(self):
        import copy
        import importlib.util
        before = self.snapshot()
        checkpoint = self.rpc("evm_snapshot", [])
        later = type(self).__new__(type(self))
        later.__dict__.update({key: value if key in ("_artifacts", "release_gate") else copy.deepcopy(value)
                               for key, value in vars(self).items()})
        later.root = self.root / "later-morpho"
        later.root.mkdir()
        save(later.root / "chain-gas-policy.json", json.loads((self.root / "chain-gas-policy.json").read_text()))
        later.required = {}
        spec = importlib.util.spec_from_file_location("morpho_rehearsal", Path(__file__).with_name("morpho-rehearsal.py"))
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        try:
            module.exercise(later)
        finally:
            require(self.rpc("evm_revert", [checkpoint]), "failed to restore Phase 2 after later activation experiment")
        require(before == self.snapshot(), "later activation changed Phase 2 state after reset")
        summary_path = later.root / "summary.json"
        summary = json.loads(summary_path.read_text())
        save(summary_path, dict(summary, forkBlock=self.fork_block, forkBlockHash=self.fork_hash))

    def retire(self):
        self.govern("basket-exit-only", "decommissionBasket(uint256)", self.basket_id)
        coverage_baskets.reject_exit_quarantine(self, self.basket_id, self.token, (self.weth, self.statics))
        self.swap("market-exit-swap", self.market_key, True, -10**12,
                  error="WrappedError(address,bytes4,bytes,bytes)")
        self.send("market-unwind", self.diamond, data("unwindBasketMarket(bytes32)", self.market_id))
        self.send("market-unwind-replay", self.diamond, data("unwindBasketMarket(bytes32)", self.market_id),
                  error="BasketMarketNotActive(bytes32)")
        self.send("market-historical-exit", self.candidate["router"],
                  data(RUN,self.market_key,2,-(10**16),True,0))
        key = self.basket_keys[0]
        self.swap("basket-exit-swap", key, key[0].lower() == self.token.lower(), -10**12,
                  error="WrappedError(address,bytes4,bytes,bytes)")
        self.send("basket-exit-mint", self.diamond,
                  data(MINT, self.basket_id, 10**12, self.alice, pack_amounts_hex([MAX, MAX])),
                  error="BasketNotActive(uint256,uint8)")
        coverage_baskets.redeem_exit_only(self, self.basket_id, self.token, (self.weth, self.statics), 10**12)
        recorded_close = False
        for index, key in enumerate(self.basket_keys):
            pool = self.pool_id(key)
            ids = self.scalar(self.diamond, "protocolPolPositionIds(bytes32)(uint256[])", pool)
            for position in ids:
                view = self.scalar(self.diamond, "protocolPolPosition(uint256)((uint256,bytes32,address,uint256,int24,int24,uint128,bool))", position)
                if view[-1]:
                    self.send("basket-pol-close" if not recorded_close else None, self.diamond,
                              data("closeProtocolPolPosition(uint256,uint256,uint256,uint256)", position, 0, 0, self.deadline()), sender=self.owner)
                    recorded_close = True
            asset = (self.weth, self.statics)[index]
            require(self.scalar(self.diamond, coverage_baskets.UNWOUND, self.basket_id, asset) is False,
                    "Basket liquidity marked unwound before withdrawal")
            self.send("basket-unwind" if index == 0 else None, self.diamond,
                      data("unwindBasketLiquidity(uint256,address)", self.basket_id, asset))
            require(self.scalar(self.diamond, coverage_baskets.UNWOUND, self.basket_id, asset) is True,
                    "Basket liquidity not marked unwound after withdrawal")
        self.send("basket-unwind-replay", self.diamond,
                  data("unwindBasketLiquidity(uint256,address)", self.basket_id, self.weth),
                  error="BasketLiquidityAlreadyUnwound(uint256,address)")

    def staged_basket(self):
        params = ("StagedRehearsalBasket", "rSTAGE", [self.weth, self.statics], [10**12, 10**12],
                  [(0, 0)], [(0, 0)], 5, 100, 25, 9500, 500, 2592000)
        pools = [(3000, 60, Q96, 10**12, True)] * 2
        maximums = [10**18] * 2
        deadline = self.deadline()
        prepare = data(PREPARE, params, pools, maximums, deadline, 7)
        receipt = self.safe(None, [self.diamond], [prepare])
        topic = "0x" + keccak(b"PreparedBasketTokenDeployed(bytes32,uint256,address)").hex()
        event = next(log for log in receipt["logs"] if log["address"].lower() == self.diamond.lower()
                     and log["topics"][0] == topic)
        preparation = event["topics"][1]
        token = "0x" + event["data"][-40:]
        basket_id = int(self.call(self.diamond, "preparedBasketContracts(bytes32)(uint256,address,bool)", preparation)[0])
        start = data(STAGED, params, pools, maximums, deadline, preparation, 1)
        self.safe("staged-first", [self.diamond], [start], case_target=self.diamond, case_data=start)
        self.assets.append(token)
        self.baskets.append((basket_id, token))
        require(int(self.scalar(self.diamond, "basketStatus(uint256)(uint8)", basket_id)) == 3,
                "partially seeded basket became active")
        continuation = data(CONTINUE, basket_id, pools, maximums, deadline, 1)
        self.send("staged-unauthorized", self.diamond, continuation, error="OnlyBasketLaunchCreator()")
        self.send("staged-mint-blocked", self.diamond,
                  data(MINT, basket_id, 1, self.alice, pack_amounts_hex(maximums)),
                  error="BasketNotActive(uint256,uint8)")
        changed = data(CONTINUE, basket_id, pools, [maximums[0] + 1, maximums[1]], deadline, 1)
        self.safe("staged-terms-changed", [self.diamond], [changed], error="PreparationIntentMismatch()",
                  case_target=self.diamond, case_data=changed)
        self.safe("staged-complete", [self.diamond], [continuation], case_target=self.diamond, case_data=continuation)
        require(int(self.scalar(self.diamond, "basketStatus(uint256)(uint8)", basket_id)) == 0,
                "staged basket did not activate")
        progress = self.call(self.diamond, "basketLaunchProgress(uint256)(uint256,uint256,uint256[])", basket_id)
        require(int(progress[0]) == 2 and int(progress[1]) == int(self.scalar(token, "totalSupply()(uint256)")),
                "staged progress or supply drift")
        self.safe("staged-replay", [self.diamond], [continuation], error="InvalidBasketLaunchState()",
                  case_target=self.diamond, case_data=continuation)

    def optional_pol(self):
        assets = self.candidate["maxAssets"]
        params = ("UnseededRehearsalBasket", "rNOPOL16", assets, [10**12] * 16,
                  [(0, 0)], [(0, 0)], 5, 100, 25, 9500, 500, 2592000)
        pools = [(3000, 60, Q96, 0, False)] * 16
        # No approval, backing debit, mint or POL position is needed for creation.
        balances = [self.scalar(asset, "balanceOf(address)(uint256)", self.owner) for asset in assets]
        create = data("createBasket(" + BASKET + "," + LAUNCH + ",uint256[],uint256)",
                      params, pools, [0] * 16, self.deadline())
        receipt = self.safe("max-unseeded-launch", [self.diamond], [create],
                            case_target=self.diamond, case_data=create, gas_limit=2**24)
        self.record_gas("max-unseeded-launch", receipt)
        topic = "0x" + keccak(b"BasketCreated(uint256,address,address,string,string)").hex()
        event = next(log for log in receipt["logs"] if log["address"].lower() == self.diamond.lower()
                     and log["topics"][0] == topic)
        basket_id = int(event["topics"][1], 16)
        token = "0x" + event["topics"][2][-40:]
        self.assets.append(token)
        self.baskets.append((basket_id, token))
        require(int(self.scalar(token, "totalSupply()(uint256)")) == 0, "unseeded launch minted supply")
        require(balances == [self.scalar(asset, "balanceOf(address)(uint256)", self.owner) for asset in assets],
                "unseeded launch debited backing")
        ids = []
        for asset in assets:
            view = self.scalar(self.diamond,
                "canonicalPool(uint256,address)((bytes32,address,address,address,address,address,uint24,int24,int24))",
                basket_id, asset)
            key = (view[3], view[4], int(view[6]), int(view[7]), view[5])
            self.pools[view[0]] = key
            ids.append(view[0])
            pool = self.scalar(self.diamond, POOL, view[0])
            require(not pool[7] and int(pool[9]) == 0 and int(pool[10]) == 0,
                    "Basket POL was activated or seeded by default")
        key, pool_id = self.pools[ids[0]], ids[0]
        for asset in assets:
            self.approve(asset, self.diamond, sender=self.owner)
        quote = self.scalar(self.diamond, "quoteMint(uint256,uint256)(uint256[])", basket_id, 10**18)
        mint = data(MINT, basket_id, 10**18, self.alice, pack_amounts_hex(map(int, quote)))
        self.safe("unseeded-mint", [self.diamond], [mint], case_target=self.diamond, case_data=mint)
        paired = key[1] if key[0].lower() == token.lower() else key[0]
        self.safe(None, [paired], [data("transfer(address,uint256)", self.alice, 10**15)])
        for currency in (key[0], key[1]):
            self.approve(currency, self.candidate["router"])
        self.send("unseeded-liquidity", self.candidate["router"], data(RUN, key, 1, 10**12, True, 0))
        direction = key[0].lower() == token.lower()
        self.swap("inactive-pol-swap", key, direction, -10**9)
        currency = token
        pending_pol = lambda: int(self.scalar(key[4], "pendingProtocolPol(bytes32,address)(uint256)", pool_id, currency))
        treasury = lambda: int(self.scalar(key[4],
            BASKET_PENDING_DISTRIBUTION, pool_id, currency)[3])
        require(pending_pol() == 0 and treasury() > 0, "inactive POL fee routing drift")
        old_treasury = treasury()
        fee = 10**15
        self.govern(None, "setProtocolPolActivationFee(uint256)", fee)
        activation = data("activateProtocolPoolPol(bytes32)", pool_id)
        self.send("pol-activation-not-creator", self.diamond, activation, value=fee,
                  error=data("OnlyPoolCreator(address,address)", self.alice, self.owner))
        self.safe("pol-activation-wrong-fee", [self.diamond], [activation],
                  error=data("IncorrectProtocolPolActivationFee(uint256,uint256)", fee, 0),
                  case_target=self.diamond, case_data=activation)
        self.safe("pol-activate", [self.diamond], [activation], values=[fee],
                  case_target=self.diamond, case_data=activation)
        self.safe("pol-activation-replay", [self.diamond], [activation], values=[fee],
                  error=data("ProtocolPolAlreadyActivated(bytes32)", pool_id),
                  case_target=self.diamond, case_data=activation)
        require(treasury() == old_treasury and pending_pol() == 0, "activation reclassified old fees")
        require(not self.scalar(self.diamond, POOL, ids[1])[7], "activation leaked into another pool")
        self.swap("active-pol-swap", key, direction, -10**9)
        require(pending_pol() > 0, "activated POL received no new fees")
        self.send("active-pol-settle", self.diamond,
                  data("settleProtocolPoolPol(bytes32,address,uint256)", pool_id, currency, 0))
        self.send("inactive-revenue-settle", self.diamond,
                  data("settleProtocolPoolRevenue(bytes32,address)", pool_id, currency))
        require(pending_pol() == 0 and treasury() == 0, "POL/revenue settlement left pending input fees")
        self.govern(None, "setProtocolPolActivationFee(uint256)", 0)

    def impaired_basket(self):
        bad = self.candidate["impairmentAsset"]
        assets = [self.weth, bad]
        params = ("ImpairedRehearsalBasket", "rIMP", assets, [10**16, 10**18], [(0, 0)], [(0, 0)],
                  5, 100, 25, 9500, 500, 2592000)
        pools = [(3000, 60, Q96, 0, False)] * 2
        create = data("createBasket(" + BASKET + "," + LAUNCH + ",uint256[],uint256)",
                      params, pools, [0, 0], self.deadline())
        receipt = self.safe("impaired-create", [self.diamond], [create],
                            case_target=self.diamond, case_data=create)
        topic = "0x" + keccak(b"BasketCreated(uint256,address,address,string,string)").hex()
        event = next(log for log in receipt["logs"] if log["address"].lower() == self.diamond.lower()
                     and log["topics"][0] == topic)
        basket = int(event["topics"][1], 16)
        token = "0x" + event["topics"][2][-40:]
        self.assets.append(token)
        self.baskets.append((basket, token))
        # This asset deliberately rejects balance queries after freezing. Its vault,
        # reservations and flag are captured separately rather than querying it.
        self.identities.append(bad)
        self.impairment_context = dict(basket=basket, asset=bad, token=token)
        approvals = [data("approve(address,uint256)", self.diamond, MAX)] * 2
        self.safe(None, assets, approvals)
        mint = data(MINT, basket, 10**18, self.alice, pack_amounts_hex([10**16, 10**18]))
        self.safe("impaired-mint", [self.diamond], [mint], case_target=self.diamond, case_data=mint)
        gross = [1_900 * 10**12, 19 * 10**16]
        draw = (basket, False, 0, pack_amounts_hex(gross), 2 * 10**17, "0x")
        receipt = self.send("impaired-borrow", self.diamond, data(BORROW_SIGNATURE, draw, self.alice))
        topic = "0x" + keccak(DRAW_EVENT.encode()).hex()
        event = next(log for log in receipt["logs"] if log["address"].lower() == self.diamond.lower()
                     and log["topics"][0] == topic)
        loan = int(event["topics"][1], 16)
        # Fund rewards through the real PoolManager, then remove the test LP
        # before freezing so this scenario isolates custody-backed reward claims.
        self.warp(25 * 3600)
        canonical = self.scalar(self.diamond,
            "canonicalPool(uint256,address)((bytes32,address,address,address,address,address,uint24,int24,int24))",
            basket, bad)
        pool_id = canonical[0]
        key = tuple(self.scalar(self.diamond, POOL, pool_id)[1])
        self.pools[pool_id] = key
        self.safe(None, [bad], [data("transfer(address,uint256)", self.alice, 10**18)])
        self.approve(token, self.candidate["router"])
        self.approve(bad, self.candidate["router"])
        self.send("impaired-reward-liquidity", self.candidate["router"], data(RUN, key, 1, 10**16, True, 0))
        self.swap("impaired-reward-swap-in", key, True, -10**12)
        self.swap("impaired-reward-swap-out", key, False, -10**12)
        for currency, label in ((token, "basket"), (bad, "asset")):
            self.send("impaired-reward-settle-" + label, self.diamond,
                      data("settleProtocolPoolRevenue(bytes32,address)", pool_id, currency))
        self.send("impaired-reward-liquidity-exit", self.candidate["router"], data(RUN, key, 1, -10**16, True, 0))
        healthy_credit = self.holder_earned(basket, self.alice, token)
        frozen_credit = self.holder_earned(basket, self.alice, bad)
        require(healthy_credit > 0 and frozen_credit > 0, "mixed basket rewards missing")
        mark = "markBasketAssetImpaired(uint256,address)"
        self.send("impaired-owner", self.diamond, data(mark, basket, bad),
                  error=data("NotContractOwner(address,address)", self.alice, self.owner))
        self.govern("impaired-mark", mark, basket, bad)
        require(int(self.scalar(self.diamond, "basketStatus(uint256)(uint8)", basket)) == 2,
                "impaired basket not exit-only")
        residual = self.scalar(self.diamond, "vaultBalance(uint256,address)(uint256)", basket, bad)
        reserved = self.scalar(self.diamond, "globalReservedByToken(address)(uint256)", bad)
        self.send("impaired-freeze", bad, data("freeze()"))
        self.send("impaired-reward-opt-out", self.diamond, data("setBasketHolderThirdPartyClaimsAllowed(bool)", False))
        healthy_claim = data(CLAIM_HOLDER_REWARDS, basket, 1)
        frozen_claim = data(CLAIM_HOLDER_REWARDS, basket, 1 << (assets.index(bad) + 1))
        self.send("impaired-reward-unauthorized", self.diamond,
                  data("claimBasketHolderRewardFor(uint256,address,address)", basket, self.alice, token),
                  sender=self.bob, error=data("BasketHolderThirdPartyClaimsDisabled(address)", self.alice))
        self.send("impaired-reward-frozen", self.diamond, frozen_claim, error="AssetFrozen()")
        require(self.holder_earned(basket, self.alice, token) == healthy_credit
                and self.holder_earned(basket, self.alice, bad) == frozen_credit,
                "failed asset claim changed funded entitlement")

        self.send("impaired-mint-blocked", self.diamond,
                  data(MINT, basket, 1, self.alice, pack_amounts_hex([MAX, MAX])),
                  error=data("BasketNotActive(uint256,uint8)", basket, 2))
        self.send("impaired-ordinary-blocked", self.diamond,
                  data(REDEEM, basket, 10**17, self.alice, pack_amounts_hex([0, 0])),
                  error=data("ImpairedRedemptionRequired(uint256)", basket))
        self.send("impaired-minimum", self.diamond,
                  data(REDEEM_IMPAIRED, basket, 10**17, self.alice, pack_amounts_hex([0, 1])),
                  error=data("MinimumOutputNotMet(address,uint256,uint256)", bad, 0, 1))
        spendable = int(self.scalar(token, "spendableBalanceOf(address)(uint256)", self.alice))
        require(int(self.scalar(token, "lockedBalanceOf(address)(uint256)", self.alice)) > 0, "wallet credit missing")
        self.send("impaired-locked", self.diamond,
                  data(REDEEM_IMPAIRED, basket, spendable + 1, self.alice, pack_amounts_hex([0, 0])),
                  error=data("InsufficientSpendableBalance(address,uint256,uint256)", self.alice, spendable + 1, spendable))
        self.approve(self.weth, self.diamond)
        self.send("impaired-repay", self.diamond, data(REPAY_SIGNATURE, loan, pack_amounts_hex([gross[0], 0])))
        require(int(self.scalar(self.diamond, "outstandingPrincipal(uint256,address)(uint256)", basket, bad)) == 0,
                "impaired loan principal not written off")
        require(int(self.scalar(token, "lockedBalanceOf(address)(uint256)", self.alice)) == 0,
                "repayment did not release the wallet lock")
        wallet_shares = int(self.scalar(token, "balanceOf(address)(uint256)", self.alice))
        for label, amount in (("impaired-wallet-exit", wallet_shares // 2),
                              ("impaired-final-wallet-exit", wallet_shares - wallet_shares // 2)):
            before = int(self.scalar(self.weth, "balanceOf(address)(uint256)", self.alice))
            quote = list(map(int, self.scalar(
                self.diamond, "quoteRedeemImpaired(uint256,uint256)(uint256[])", basket, amount)))
            require(quote[0] > 0 and quote[1] == 0, "healthy-only quote drift")
            self.send(label, self.diamond,
                      data(REDEEM_IMPAIRED, basket, amount, self.alice, pack_amounts_hex(quote)))
            require(int(self.scalar(self.weth, "balanceOf(address)(uint256)", self.alice)) - before == quote[0],
                    "healthy redemption payout drift")
        require(int(self.scalar(token, "balanceOf(address)(uint256)", self.alice)) == 0,
                "impaired wallet exit left shares")
        require(self.scalar(self.diamond, "vaultBalance(uint256,address)(uint256)", basket, bad) == residual
                and self.scalar(self.diamond, "globalReservedByToken(address)(uint256)", bad) == reserved,
                "impaired residual custody changed")

        before_reward = int(self.scalar(token, "balanceOf(address)(uint256)", self.alice))
        frozen_reserve = self.holder_reserve(basket, bad)
        receipt = self.send("impaired-reward-claim", self.diamond, healthy_claim)
        require(int(self.scalar(token, "balanceOf(address)(uint256)", self.alice)) - before_reward == healthy_credit,
                "healthy reward payout drift")
        require(self.holder_earned(basket, self.alice, token) == 0
                and self.holder_earned(basket, self.alice, bad) == frozen_credit
                and self.holder_reserve(basket, bad) == frozen_reserve, "claim changed frozen credit")
        save(self.root / "impaired-reward-claim.json", dict(
            transactionHash=receipt["transactionHash"], blockHash=receipt["blockHash"], basket=basket,
            wallet=self.alice, rewardToken=token, healthyCredit=healthy_credit,
            frozenCredit=frozen_credit, frozenReserve=frozen_reserve))
        self.send("impaired-reward-replay", self.diamond, healthy_claim)
        require(int(self.scalar(token, "balanceOf(address)(uint256)", self.alice)) == before_reward + healthy_credit,
                "repeated reward claim paid twice")

        ledger = self.reward_ledger(token)
        dust = int(self.scalar(ledger, "treasuryDust(address)(uint256)", bad))
        treasury = int(self.scalar(self.diamond, "treasuryAccrued(address)(uint256)", bad))
        self.send("impaired-reward-dust", self.diamond, data("syncBasketHolderRewardDust(uint256,address)", basket, bad))
        require(self.holder_reserve(basket, bad) == frozen_reserve - dust >= frozen_credit
                and self.holder_earned(basket, self.alice, bad) == frozen_credit
                and int(self.scalar(self.diamond, "treasuryAccrued(address)(uint256)", bad)) == treasury + dust,
                "dust reconciliation changed accrued entitlement")

    def maximum_basket(self):
        assets = self.candidate["maxAssets"]
        require(len(assets) == 16 and len(set(map(str.lower, assets))) == 16, "maximum basket assets missing")
        bundles = [10**12] * len(assets)
        params = ("MaximumRehearsalBasket", "rMAX16", assets, bundles, [(0, 0)], [(0, 0)],
                  5, 100, 25, 9500, 500, 2592000)
        pools = [(3000, 60, Q96, 10**12, True)] * len(assets)
        maximums = [10**18] * len(assets)
        deadline = self.deadline()
        prepare = data(PREPARE, params, pools, maximums, deadline, 3)
        receipt = self.safe("max-basket-prepare", [self.diamond], [prepare],
                            case_target=self.diamond, case_data=prepare, gas_limit=2**24)
        self.record_gas("max-basket-prepare", receipt)
        topic = "0x" + keccak(b"PreparedBasketTokenDeployed(bytes32,uint256,address)").hex()
        event = next(log for log in receipt["logs"]
                     if log["address"].lower() == self.diamond.lower() and log["topics"][0] == topic)
        preparation = event["topics"][1]
        token = "0x" + event["data"][-40:]
        basket_id, actual, finalized = self.call(
            self.diamond, "preparedBasketContracts(bytes32)(uint256,address,bool)", preparation)
        require(actual.lower() == token.lower() and not finalized, "maximum basket preparation mismatch")
        approvals = [data("approve(address,uint256)", self.diamond, MAX) for _ in assets]
        self.safe(None, assets, approvals)
        finalize = data(FINALIZE, params, pools, maximums, deadline, preparation)
        receipt = self.safe("max-basket-finalize", [self.diamond], [finalize],
                            case_target=self.diamond, case_data=finalize)
        self.record_gas("max-basket-finalize", receipt)
        # Exercise the optional path separately, with each Safe transaction constrained
        # to Ethereum's 2**24 budget, on the same pinned target-chain state.
        prep = data(PREPARE, params, pools, maximums, deadline, 8)
        staged_receipt = self.safe(None, [self.diamond], [prep])
        event = next(log for log in staged_receipt["logs"]
                     if log["address"].lower() == self.diamond.lower() and log["topics"][0] == topic)
        staged_preparation = event["topics"][1]
        staged_id, staged_token, _ = self.call(self.diamond, "preparedBasketContracts(bytes32)(uint256,address,bool)", staged_preparation)
        first = data(STAGED, params, pools, maximums, deadline, staged_preparation, 4)
        first_receipt = self.safe("max-staged-first-four", [self.diamond], [first], case_target=self.diamond,
                                  case_data=first, gas_limit=2**24)
        self.record_gas("max-staged-first-four", first_receipt)
        for label, completed in (("max-staged-middle-six", 4), ("max-staged-last-six", 10)):
            require(int(self.scalar(self.diamond, "basketStatus(uint256)(uint8)", staged_id)) == 3,
                    "maximum staged basket activated early")
            progress = self.call(self.diamond, "basketLaunchProgress(uint256)(uint256,uint256,uint256[])", staged_id)
            require(int(progress[0]) == completed, "maximum staged launch batch progress drift")
            continuation = data(CONTINUE, staged_id, pools, maximums, deadline, 6)
            receipt = self.safe(label, [self.diamond], [continuation], case_target=self.diamond,
                                case_data=continuation, gas_limit=2**24)
            self.record_gas(label, receipt)
        progress = self.call(self.diamond, "basketLaunchProgress(uint256)(uint256,uint256,uint256[])", staged_id)
        require(int(progress[0]) == 16 and int(self.scalar(self.diamond, "basketStatus(uint256)(uint8)", staged_id)) == 0,
                "maximum staged launch incomplete")
        supply = int(self.scalar(staged_token, "totalSupply()(uint256)"))
        require(supply == int(progress[1]) and all(int(x) <= maximums[i] for i, x in enumerate(progress[2])),
                "maximum staged launch escaped aggregate limits")
        for asset, bundle in zip(assets, bundles):
            backing = int(self.scalar(self.diamond, "vaultBalance(uint256,address)(uint256)", staged_id, asset))
            require(backing == (bundle * supply + 10**18 - 1) // 10**18, "maximum staged backing drift")
            canonical = self.scalar(self.diamond,
                "canonicalPool(uint256,address)((bytes32,address,address,address,address,address,uint24,int24,int24))", staged_id, asset)
            require(canonical[5].lower() == self.candidate["basketHook"].lower(), "maximum staged hook drift")
        quote = self.scalar(self.diamond, "quoteMint(uint256,uint256)(uint256[])", basket_id, 10**18)
        mint = data(MINT, basket_id, 10**18, self.alice, pack_amounts_hex(map(int, quote)))
        receipt = self.safe(
            "max-basket-mint", [self.diamond], [mint], case_target=self.diamond, case_data=mint, gas_limit=2**24
        )
        self.record_gas("max-basket-mint", receipt)
        view = self.scalar(self.diamond,
            "canonicalPool(uint256,address)((bytes32,address,address,address,address,address,uint24,int24,int24))",
            basket_id, assets[0])
        key = (view[3], view[4], int(view[6]), int(view[7]), view[5])
        self.approve(token, self.candidate["router"])
        self.swap("max-basket-swap", key, key[0].lower() == token.lower(), -10**12)
        self.govern("max-basket-exit-only", "decommissionBasket(uint256)", basket_id)
        receipt = self.send("max-basket-redeem", self.diamond,
                  data(REDEEM, basket_id, 10**17, self.alice, pack_amounts_hex([0] * len(assets))),
                  gas_limit=2**24)
        self.record_gas("max-basket-redeem", receipt)
        closes = []
        for asset in assets:
            pool_view = self.scalar(self.diamond,
                "canonicalPool(uint256,address)((bytes32,address,address,address,address,address,uint24,int24,int24))",
                basket_id, asset)
            for position in self.scalar(self.diamond, "protocolPolPositionIds(bytes32)(uint256[])", pool_view[0]):
                pol = self.scalar(self.diamond,
                    "protocolPolPosition(uint256)((uint256,bytes32,address,uint256,int24,int24,uint128,bool))", position)
                if pol[-1]:
                    closes.append(data("closeProtocolPolPosition(uint256,uint256,uint256,uint256)",
                                       position, 0, 0, self.deadline()))
        require(bool(closes), "maximum basket has no active POL")
        for index, close in enumerate(closes):
            label = "max-basket-pol-close" if index == 0 else None
            receipt = self.safe(label, [self.diamond], [close],
                                case_target=self.diamond, case_data=close, gas_limit=2**24)
            if label:
                self.record_gas(label, receipt)
        for index, asset in enumerate(assets):
            receipt = self.send("max-basket-unwind" if index == 0 else None, self.diamond,
                      data("unwindBasketLiquidity(uint256,address)", basket_id, asset), gas_limit=2**24)
            if index == 0:
                self.record_gas("max-basket-unwind", receipt)

    def conversion_round_trip(self):
        assets = [self.weth, self.statics]
        general = self.candidate["generalHookV2"]
        zap = self.candidate["conversionZap"]
        first, second = sorted(assets, key=lambda value: int(value, 16))
        key = (first, second, 3000, 60, general)
        create = data("createPool(" + GENERAL + ",bytes)",
                      (*key[:4], Q96, (500, 500), self.owner, False, 9299, self.deadline()), "0x")
        self.safe("conversion-underlying-create", [self.diamond], [create], case_target=self.diamond, case_data=create)
        for asset in assets:
            self.approve(asset, self.candidate["router"])
        self.send("conversion-underlying-liquidity", self.candidate["router"], data(RUN, key, 1, 10**17, True, 0))

        params = ("Conversion Rehearsal Basket", "rCONV", assets, [10**16, 10**18],
                  [(0, 0)], [(0, 0)], 5, 100, 25, 9500, 500, 2592000)
        launch = [(3000, 60, Q96, 0, False)] * 2
        deadline = self.deadline()
        prepare = data(PREPARE, params, launch, [0, 0], deadline, 0)
        receipt = self.safe("conversion-basket-prepare", [self.diamond], [prepare], case_target=self.diamond, case_data=prepare)
        topic = "0x" + keccak(b"PreparedBasketTokenDeployed(bytes32,uint256,address)").hex()
        event = next(log for log in receipt["logs"] if log["address"].lower() == self.diamond.lower()
                     and log["topics"][0] == topic)
        preparation = event["topics"][1]
        basket_id, token, finalized = self.call(self.diamond,
            "preparedBasketContracts(bytes32)(uint256,address,bool)", preparation)
        require(not finalized, "conversion basket already finalized")
        finalize = data(FINALIZE, params, launch, [0, 0], deadline, preparation)
        self.safe("conversion-basket-finalize", [self.diamond], [finalize], case_target=self.diamond, case_data=finalize)
        currencies = sorted((token, self.weth), key=lambda value: int(value, 16))
        conversion_key = (*currencies, 0, 1, self.candidate["conversionHook"])
        market = self.pool_id(conversion_key)
        receipt = coverage_baskets.create_conversion_after_pause(self, int(basket_id), token, assets, self.weth,
                                                                market, deadline)
        require(list(event_words(receipt, self.diamond, "BasketConversionMarketCreated(bytes32,uint256,address)",
                                 [market, hex(int(basket_id)), self.weth], 0)) == [[]],
                "conversion market creation event drift")
        registered = self.scalar(self.diamond, "basketConversionMarket(bytes32)((" + KEY +
                                 ",uint256,address,address,bool))", market)
        registered_key = registered[0]
        require((registered_key[0].lower(), registered_key[1].lower(), int(registered_key[2]), int(registered_key[3]),
                 registered_key[4].lower()) == (*[asset.lower() for asset in currencies], 0, 1, conversion_key[4].lower())
                and int(registered[1]) == int(basket_id) and registered[2].lower() == token.lower()
                and registered[3].lower() == self.weth.lower() and registered[4], "conversion market binding drift")
        coverage_baskets.validate_execution_state(self, self.diamond, int(basket_id), assets)
        require(int(self.scalar(self.state_view, "getLiquidity(bytes32)(uint128)", market)) == 0
                and not self.scalar(self.diamond, "isBasketDistributor(uint256,address)(bool)", basket_id, zap),
                "conversion market requires an empty pool and initially unapproved zap")
        self.govern("conversion-zap-opt-in", "setBasketDistributor(uint256,address,bool)", basket_id, zap, True)
        paths = [([self.weth], [], []), ([self.weth, self.statics], [key], ["0x"])]
        shares, maximum, minimum = 10**16, 5 * 10**16, 10**15
        self.approve(self.weth, zap, amount=maximum)
        def state():
            return dict(supply=int(self.scalar(token, "totalSupply()(uint256)")),
                        shares=int(self.scalar(token, "balanceOf(address)(uint256)", self.alice)),
                        quote=int(self.scalar(self.weth, "balanceOf(address)(uint256)", self.alice)),
                        zapShares=int(self.scalar(token, "balanceOf(address)(uint256)", zap)),
                        zapQuote=int(self.scalar(self.weth, "balanceOf(address)(uint256)", zap)),
                        backing=[int(self.scalar(self.diamond, "vaultBalance(uint256,address)(uint256)", basket_id, asset))
                                 for asset in assets])
        before = state()
        buy = self.send("conversion-buy", zap, data("buy" + CONVERSION_ZAP_ARGS,
                        market, shares, self.alice, (deadline, maximum, pack_amounts_hex([maximum] * 2), "0x" + "00" * 32, paths)))
        bought = state()
        self.approve(token, zap, amount=shares)
        sell = self.send("conversion-sell", zap, data("sell" + CONVERSION_ZAP_ARGS,
                         market, shares, self.alice, (deadline, minimum, pack_amounts_hex([1, 1]), "0x" + "00" * 32, paths)))
        sold = state()
        require(before["supply"] == before["shares"] == sold["supply"] == sold["shares"] == 0
                and bought["supply"] == bought["shares"] == shares, "conversion share supply drift")
        require(0 < before["quote"] - bought["quote"] <= maximum and sold["quote"] - bought["quote"] >= minimum,
                "conversion round trip missed reviewed bounds")
        require(all(amount > 0 for amount in bought["backing"]) and before["backing"] == sold["backing"] == [0, 0]
                and all(s["zapShares"] == s["zapQuote"] == 0 for s in (before, bought, sold)),
                "conversion left backing or assets outside the wallet")
        require(int(self.scalar(self.state_view, "getLiquidity(bytes32)(uint128)", market)) == 0,
                "conversion traded through seeded market liquidity")
        save(self.root / "conversion-round-trip.json", dict(before=before, bought=bought, sold=sold,
            basketId=int(basket_id), token=token, poolId=market, asset=self.weth, shares=shares,
            maximum=maximum, minimum=minimum, buyHash=buy["transactionHash"], sellHash=sell["transactionHash"]))


if __name__ == "__main__":
    run = PhaseTwo()
    run.legacy()
    run.upgrade()
    sys.path.insert(0, str(run.repo / "scripts/basket-conversion"))
    from wallet_cases.suite import run_cases
    from wallet_cases.credit import run_cases as run_credit_cases
    from credit_evidence import check_credit_cases
    from wallet_evidence import check_wallet_cases
    from release import run_matrix
    lifecycle_start = retained_lifecycle(run)
    credit_start = block(run)
    require(credit_start == lifecycle_start, "credit and retained lifecycle started at different blocks")
    run_credit_cases(run, run.root / "credit-cases")
    run.credit_evidence = check_credit_cases(run.root, run.candidate, run.fixture, credit_start)
    run_matrix(run, Path(os.environ["STATICS_REHEARSAL_RELEASE_DIR"]))
    run_cases(run, run.root / "wallet-cases")
    run.wallet_evidence = check_wallet_cases(run.root, run.candidate, run.fixture)
    require(run.wallet_evidence["postUpgradeBlock"] == lifecycle_start,
            "wallet and retained lifecycle started at different blocks")
    run.general()
    run.prepared_basket()
    run.distributors()
    run.settlement()
    run.independent_market()
    run.market_rewards()
    run.managed_and_accounting()
    run.later_morpho()
    run.retire()
    run.staged_basket()
    run.maximum_basket()
    run.optional_pol()
    run.impaired_basket()
    run.conversion_round_trip()
    check_supplemental_outcomes(run.required)
    run.finish(MANDATORY)
