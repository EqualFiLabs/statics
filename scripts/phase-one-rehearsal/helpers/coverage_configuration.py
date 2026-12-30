"""Post-cut discovery, Safe configuration transitions, and installed-state rejections."""

from execution_evidence import require
from lifecycle_outcomes import SET_RATE, SET_SHARE, SET_TIP, reject
from phase_two_pin import FACET_COUNT, SELECTOR_COUNT
from phase_two_runtime import LP_LEG, ZERO, data, event_words, keccak

CANONICAL = "liquidityIntegration()(address,address,bool)"
MANAGER = "liquidityManager()(address,bool)"
PERMISSIONED = "permissionedLiquidityIntegration()(address,address,address,address,bool)"
BASKET_HOOK = "basketHookConfiguration()(address,address)"
INTERFACE = "supportsInterface(bytes4)(bool)"
FEE_TUPLE = "(uint16,uint16,uint16,uint16)"
ALLOCATION = "basketFeeAllocation()(" + FEE_TUPLE + ")"
ALLOCATION_FOR = "basketFeeAllocation(address)(" + FEE_TUPLE + ")"
RECORDED_MANAGER = "recordedLiquidityManager(uint256,bytes32)(address)"
OWNER = "owner()(address)"
NONCE = "isPoolCreationNonceUsed(address,uint256)(bool)"
BASKET_CONFIGURABLE_BPS = 9500
INSTALLERS = (
    ("coverage-canonical-already-installed", "installCanonicalPoolIntegration(address,address)",
     "LiquidityIntegrationAlreadyInstalled()"),
    ("coverage-manager-already-installed", "installLiquidityManager(address)",
     "LiquidityManagerAlreadyInstalled()"),
    ("coverage-permissioned-already-installed", "installPermissionedPoolIntegration(address,address,address,address)",
     "PermissionedLiquidityIntegrationAlreadyInstalled()"),
    ("coverage-basket-hook-already-installed", "installBasketHook(address,address)", "BasketHookAlreadyInstalled()"),
)
GOVERNANCE = (
    "coverage-set-creation-fee", "coverage-set-pol-operator", "coverage-set-basket-allocation",
    "coverage-set-hook-allocation", "coverage-set-interface", "coverage-invalidate-nonce",
    "coverage-replace-manager", "coverage-transfer-ownership",
)


def discover(run):
    """Cross-check the upgraded Diamond's independent loupe enumeration and immutable bindings."""
    diamond = run.diamond
    facets = run.scalar(diamond, "facets()((address,bytes4[])[])")
    expected = {address.lower(): {selected.lower() for selected in selectors} for address, selectors in facets}
    addresses = run.scalar(diamond, "facetAddresses()(address[])")
    require(len(addresses) == len(expected) == FACET_COUNT
            and {address.lower() for address in addresses} == set(expected),
            "post-cut facet address enumeration differs from the installed inventory")
    require(sum(map(len, expected.values())) == SELECTOR_COUNT, "post-cut facet selector count drift")
    for address in addresses:
        selectors = run.scalar(diamond, "facetFunctionSelectors(address)(bytes4[])", address)
        require(len(selectors) == len(expected[address.lower()])
                and {selected.lower() for selected in selectors} == expected[address.lower()],
                "post-cut facet selector enumeration differs from the installed inventory")

    for interface_id in ("0x01ffc9a7", "0x1f931c1c", "0x48e2b093", "0x7f5828d0"):
        require(run.scalar(diamond, INTERFACE, interface_id) is True, "standard Diamond interface missing")
    require(run.scalar(diamond, INTERFACE, "0xffffffff") is False, "invalid ERC-165 ID supported")
    require(run.scalar(diamond, "stakingToken()(address)").lower() == run.statics.lower(),
            "post-cut staking token differs from the original binding")
    require(tuple(map(int, run.call(diamond, "batchClaimLimits()(uint256,uint256)"))) == (16, 64)
            and int(run.scalar(diamond, "maxGaugeAllocationsPerPosition()(uint256)")) == 16,
            "post-cut reward entry or allocation limits drift")
    historical = run.scalar(diamond, RECORDED_MANAGER, run.legacy_position, run.legacy_pool)
    require(historical.lower() == run.old_leg[0].lower() != ZERO, "post-cut historical LP manager drift")


def installed_bindings(run):
    return (
        run.call(run.diamond, CANONICAL), run.call(run.diamond, MANAGER),
        run.call(run.diamond, PERMISSIONED), run.call(run.diamond, BASKET_HOOK),
    )


def reject_installers(run):
    """Use the Safe and the actual bound contracts to exercise each one-time guard."""
    bindings = installed_bindings(run)
    canonical, manager, permissioned, basket = bindings
    require(canonical[-1] is manager[-1] is permissioned[-1] is True and all(
        a.lower() != ZERO for a in [*canonical[:-1], *manager[:-1], *permissioned[:-1], *basket]
    ), "one-time installers require the original installed state")
    require(tuple(a.lower() for a in canonical[:-1]) == (run.pool_manager.lower(), run.candidate["generalHookV2"].lower())
            and manager[0].lower() == run.candidate["manager"].lower()
            and tuple(a.lower() for a in basket) == tuple(
                run.candidate[role].lower() for role in ("basketHook", "basketTokenFactory")),
            "installed candidate integration binding drift")

    for (label, signature, error), args in zip(INSTALLERS, (canonical[:-1], manager[:-1], permissioned[:-1], basket)):
        run.govern(label, signature, *args, error=error, exact_error=True)
        require(installed_bindings(run) == bindings, f"installed integration changed after {label}")


def _allocation(run, signature, *args):
    return tuple(map(int, run.scalar(run.diamond, signature, *args)))


def fee_limits(run):
    diamond = run.diamond
    cases = (
        ("fee-rate", SET_RATE, "defaultProtocolPoolFeeRate()((uint16,uint16))",
         (10_000, 10_000), (10_000, 10_001), ()),
        ("maintenance-tip", SET_TIP, "protocolPoolMaintenanceConfig()((uint16))", (2000,), (2001,), ()),
        ("staker-share", SET_SHARE, "nonSwapStakerShareBps()(uint16)", 10_000, 10_001, (10_001,)),
    )
    for name, setter, getter, maximum, over, error_args in cases:
        normalize = (lambda value: tuple(map(int, value))) if isinstance(maximum, tuple) else int

        def state():
            return {"setting": normalize(run.scalar(diamond, getter))}

        original = state()["setting"]
        run.govern(f"policy-{name}-limit", setter, maximum)
        require(state()["setting"] == maximum, f"{name} did not accept its exact limit")
        reject(run, f"policy-{name}-over-limit", (over,), error_args, state)
        run.govern(None, setter, original)
        require(state()["setting"] == original, f"{name} did not restore its previous value")


def governance(run):
    """Exercise owner and wallet controls after the market scenarios finish."""
    diamond, safe, alice, bob = run.diamond, run.owner, run.alice, run.bob
    creation_fee = "creationFee()(uint256)"
    previous_fee = int(run.scalar(diamond, creation_fee))
    run.govern("coverage-set-creation-fee", "setCreationFee(uint256)", previous_fee + 1)
    require(int(run.scalar(diamond, creation_fee)) == previous_fee + 1, "basket creation fee did not change")
    run.govern(None, "setCreationFee(uint256)", previous_fee)

    operator = "protocolPolOperator()(address)"
    previous_operator = run.scalar(diamond, operator)
    next_operator = alice if previous_operator.lower() != alice.lower() else bob
    run.govern("coverage-set-pol-operator", "setProtocolPolOperator(address)", next_operator)
    require(run.scalar(diamond, operator).lower() == next_operator.lower(), "POL operator did not change")
    run.govern(None, "setProtocolPolOperator(address)", previous_operator)

    basket_hook, legacy_hook = run.candidate["basketHook"], run.legacy_hook
    old_basket = _allocation(run, ALLOCATION)
    old_legacy = _allocation(run, ALLOCATION_FOR, legacy_hook)
    require(old_basket == _allocation(run, ALLOCATION_FOR, basket_hook)
            and sum(old_basket) == sum(old_legacy) == BASKET_CONFIGURABLE_BPS,
            "hook allocation overload binding or configurable share sum drift")
    new_basket = next(split for split in ((2500, 2500, 2500, 2000), (2000, 3000, 2500, 2000))
                      if split != old_basket)
    setter = "setBasketFeeAllocation(" + FEE_TUPLE + ")"
    hook_setter = "setBasketFeeAllocation(address," + FEE_TUPLE + ")"
    run.govern("coverage-set-basket-allocation", setter, new_basket)
    require(_allocation(run, ALLOCATION) == _allocation(run, ALLOCATION_FOR, basket_hook) == new_basket
            and _allocation(run, ALLOCATION_FOR, legacy_hook) == old_legacy,
            "default Basket fee allocation did not update exclusively")
    invalid = (*new_basket[:3], new_basket[3] + 1)
    reject(run, "policy-basket-allocation-over-limit", (invalid,), (),
           lambda: {"default": _allocation(run, ALLOCATION),
                    "basket": _allocation(run, ALLOCATION_FOR, basket_hook),
                    "legacy": _allocation(run, ALLOCATION_FOR, legacy_hook)})
    new_legacy = next(split for split in ((1500, 3500, 2500, 2000), (1000, 4000, 2500, 2000))
                      if split != old_legacy)
    run.govern("coverage-set-hook-allocation", hook_setter, legacy_hook, new_legacy)
    require(_allocation(run, ALLOCATION_FOR, legacy_hook) == new_legacy
            and _allocation(run, ALLOCATION) == new_basket, "explicit legacy hook fee allocation did not update exclusively")
    run.govern(None, setter, old_basket)
    run.govern(None, hook_setter, legacy_hook, old_legacy)
    fee_limits(run)

    interface_id = "0x" + keccak(b"statics.phase-two.rehearsal.interface")[:4].hex()
    require(run.scalar(diamond, INTERFACE, interface_id) is False, "rehearsal interface already registered")
    run.govern("coverage-set-interface", "setInterfaces(bytes4[],bool[])", [interface_id], [True])
    require(run.scalar(diamond, INTERFACE, interface_id) is True
            and run.scalar(diamond, INTERFACE, "0x01ffc9a7") is True, "custom interface registration missing")
    run.govern(None, "setInterfaces(bytes4[],bool[])", [interface_id], [False])
    require(run.scalar(diamond, INTERFACE, interface_id) is False, "custom interface registration did not clear")

    nonce = int.from_bytes(keccak(b"statics.phase-two.rehearsal.pool-nonce"), "big")
    require(not run.scalar(diamond, NONCE, alice, nonce) and not run.scalar(diamond, NONCE, bob, nonce),
            "rehearsal pool nonce already used")
    run.send("coverage-invalidate-nonce", diamond, data("invalidatePoolCreationNonce(uint256)", nonce), sender=alice)
    require(run.scalar(diamond, NONCE, alice, nonce) is True and run.scalar(diamond, NONCE, bob, nonce) is False,
            "pool nonce invalidation did not stay scoped to the caller")

    manager, installed = run.call(diamond, MANAGER)
    old = run.old_leg[0]
    historical_leg = run.scalar(diamond, LP_LEG, run.legacy_position, run.legacy_pool)
    require(installed and manager.lower() == run.candidate["manager"].lower() != old.lower()
            and historical_leg[0].lower() == old.lower(), "replacement requires two distinct bound managers")
    run.govern("coverage-replace-manager", "replaceLiquidityManager(address)", old)
    active, installed = run.call(diamond, MANAGER)
    require(installed and active.lower() == old.lower()
            and run.scalar(diamond, LP_LEG, run.legacy_position, run.legacy_pool) == historical_leg,
            "manager replacement failed or changed the historical LP leg")
    run.govern(None, "replaceLiquidityManager(address)", manager)

    require(run.scalar(diamond, OWNER).lower() == safe.lower(), "original Safe must control the Diamond")
    receipt = run.govern("coverage-transfer-ownership", "transferOwnership(address)", alice)
    require(run.scalar(diamond, OWNER).lower() == alice.lower()
            and list(event_words(receipt, diamond, "OwnershipTransferred(address,address)", [safe, alice], 0)) == [[]],
            "Diamond ownership did not pass from the Safe to Alice")
    run.send(None, diamond, data("transferOwnership(address)", safe), sender=alice)
    require(run.scalar(diamond, OWNER).lower() == safe.lower(), "Diamond ownership did not return to the Safe")
