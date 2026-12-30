"""Expected outcomes for the retained governance and market enforcement cases."""

from execution_evidence import require
from phase_two_runtime import KEY, LAUNCH, REVENUE, UNIT, ZERO, data, selector

PUBLIC_SWAP = f"run({KEY},uint256,int256,bool,uint160)"
VENUE_SWAP = f"swapExactInputSingle(({KEY},bool,uint128,uint128,bytes),uint256)"
BEFORE_SWAP = f"beforeSwap(address,{KEY},(bool,int256,uint160),bytes)"
WRAPPED_ERROR = "WrappedError(address,bytes4,bytes,bytes)"
INCREASE = "increaseLiquidity(uint256,bytes32,(uint128,uint256,uint256,uint256))"
LIQUIDITY_INCREMENT = 10 * UNIT
LIQUIDITY_INPUT_CAP = UNIT
ERC20_ALLOWANCE = "allowance(address,address)(uint256)"
SETTLE_REVENUE = "settleProtocolPoolRevenue(bytes32,address)"
STAKE = "stake(uint256,uint256)"
OPT_IN = "optInRewardAssets(uint256,address[])"
COLLECT = "collectNativeFees(uint256,bytes32,uint256,uint256,uint256)"
TERMS = "applyPermissionedPoolTerms(bytes32,(uint16,uint8,(uint16,uint16,uint16,uint16)),uint256,uint256,bytes32,bytes)"
CREATE_VENUE = (
    "createPermissionedPool((address,address,uint24,int24,uint160,address,address,"
    "(uint16,uint8,(uint16,uint16,uint16,uint16)),uint256,uint256,bytes32),bytes)"
)
SET_RATE = "setDefaultProtocolPoolFeeRate((uint16,uint16))"
SET_TIP = "setProtocolPoolMaintenanceConfig((uint16))"
SET_SHARE = "setNonSwapStakerShareBps(uint16)"
SET_TRUST = "setPermissionedTrustedPeriphery(address,bool)"
SET_BASKET_ALLOCATION = "setBasketFeeAllocation((uint16,uint16,uint16,uint16))"
SET_ROYALTY = "setPositionRoyalty(address,uint16)"
CANCEL_BASKET = "cancelBasketLaunch(uint256)"
CONTINUE_BASKET = f"continueBasketLaunch(uint256,{LAUNCH},uint256[],uint256,uint256)"
QUARANTINE_BASKET = "quarantineBasket(uint256)"
CLOSE_POL = "closeProtocolPolPosition(uint256,uint256,uint256,uint256)"
UNWIND_BASKET = "unwindBasketLiquidity(uint256,address)"
CREATE_CONVERSION = "createBasketConversionMarket(uint256,address,uint256,uint256)"
ACCEPT_CREATOR = "acceptPoolCreator(bytes32)"
SET_RECIPIENT = "setCreatorRevenueRecipient(bytes32,address)"
REPLACE_CONTROLLER = "replacePermissionedPoolController(bytes32,address,address,uint256,uint256,bytes32,bytes)"
GENESIS_ACCRUE = "accrueGenesisRewards()"
GENESIS_REGISTER = "registerGenesis(uint256)"
TRANSFER_POSITION = "transferFrom(address,address,uint256)"

_PUBLIC_GUARDS = {
    "policy-quarantine-swap-denied": "SwapsQuarantined(bytes32)",
    "policy-global-pause-swap-denied": "SwapsQuarantined(bytes32)",
    "policy-native-retired-swap-denied": "PoolIsDecommissioned()",
}
_VENUE_GUARDS = {
    "policy-venue-untrusted-router-denied": "UntrustedPeriphery(address)",
    "policy-venue-unpermissioned-trader-denied": "PermissionDenied(bytes32,address,uint256)",
    "policy-venue-halted-swap-denied": "VenuePoolHalted(bytes32)",
    "policy-venue-retired-swap-denied": "PoolIsDecommissioned(bytes32)",
}
WRAPPED_ERRORS = {label: (BEFORE_SWAP, error) for label, error in {**_PUBLIC_GUARDS, **_VENUE_GUARDS}.items()}
TARGETS = {
    **dict.fromkeys((*_PUBLIC_GUARDS, "policy-quarantine-swap-resumed", "policy-global-pause-swap-resumed"), "router"),
    **dict.fromkeys(_VENUE_GUARDS, "permissionedRouter"),
}
OUTCOMES = {
    "policy-guardian-pause-denied": ("pause(uint256)", "NotGuardianOrOwner(address)"),
    "policy-guardian-unpause-denied": ("unpause(uint256)", "NotContractOwner(address,address)"),
    "policy-liquidity-pause-denied": (INCREASE, "ActionPaused(uint256)"),
    "policy-treasury-pause-denied": (SETTLE_REVENUE, "ActionPaused(uint256)"),
    "policy-stake-pause-denied": (STAKE, "ActionPaused(uint256)"),
    "policy-quarantine-swap-resumed": (PUBLIC_SWAP, None),
    "policy-global-pause-swap-resumed": (PUBLIC_SWAP, None),
    "policy-reward-opt-in-restricted": (OPT_IN, "RewardAssetRestricted(address)"),
    "policy-reward-opt-in-restored": (OPT_IN, None),
    "policy-position-former-owner-denied": (COLLECT, "NotPositionOwnerOrApproved(uint256,address)"),
    "policy-position-former-operator-denied": (COLLECT, "NotPositionOwnerOrApproved(uint256,address)"),
    "policy-position-royalty-over-limit": (SET_ROYALTY, "PositionRoyaltyExceedsMaximum(uint256,uint256)"),
    "policy-fee-rate-limit": (SET_RATE, None),
    "policy-fee-rate-over-limit": (SET_RATE, "InvalidFeeRate()"),
    "policy-maintenance-tip-limit": (SET_TIP, None),
    "policy-maintenance-tip-over-limit": (SET_TIP, "InvalidMaintenanceConfig()"),
    "policy-staker-share-limit": (SET_SHARE, None),
    "policy-staker-share-over-limit": (SET_SHARE, "InvalidNonSwapStakerShareBps(uint256)"),
    "policy-basket-allocation-over-limit": (SET_BASKET_ALLOCATION, "InvalidAllocation()"),
    "policy-venue-creation-nonce-denied": (CREATE_VENUE, "AuthorizationNonceAlreadyUsed(address,uint256)"),
    "policy-venue-terms-former-creator-denied": (TERMS, "InvalidCreatorAuthorization(address)"),
    "policy-venue-terms-replayed-nonce-denied": (TERMS, "InvalidConfigurationNonce(bytes32,uint256,uint256)"),
    "policy-venue-fee-over-limit": (TERMS, "InvalidEconomics()"),
    "lifecycle-basket-cancel-replay": (CANCEL_BASKET, "InvalidBasketLaunchState()"),
    "lifecycle-basket-cancel-continue-denied": (CONTINUE_BASKET, "InvalidBasketLaunchState()"),
    "lifecycle-basket-exit-quarantine-denied": (QUARANTINE_BASKET, "InvalidBasketStatus(uint256,uint8)"),
    "lifecycle-basket-cancel-pol-close": (CLOSE_POL, None),
    "lifecycle-basket-cancel-unwind": (UNWIND_BASKET, None),
    "lifecycle-conversion-create-paused": (CREATE_CONVERSION, "ConversionCreationPaused()"),
    "venue-creator-cancel": ("proposePoolCreator(bytes32,address)", None),
    "lifecycle-venue-cancelled-creator-denied": (ACCEPT_CREATOR, "OnlyPendingPoolCreator(address,address)"),
    "lifecycle-venue-former-recipient-denied": (SET_RECIPIENT, "OnlyPoolCreator(address,address)"),
    "lifecycle-venue-successor-recipient": (SET_RECIPIENT, None),
    "lifecycle-venue-stale-controller-denied": (REPLACE_CONTROLLER, "InvalidConfigurationNonce(bytes32,uint256,uint256)"),
    "lifecycle-genesis-accrue-not-ready": (GENESIS_ACCRUE, "GenesisIntegrationNotReady()"),
    "lifecycle-genesis-accrue-ready": (GENESIS_ACCRUE, None),
    "lifecycle-genesis-accrue-empty": (GENESIS_ACCRUE, None),
    "lifecycle-genesis-register-unbound": (GENESIS_REGISTER, "GenesisIntegrationNotReady()"),
    "lifecycle-genesis-register-replay": (GENESIS_REGISTER, "GenesisAlreadyRegistered(uint256)"),
    "lifecycle-genesis-position-transfer-locked": (TRANSFER_POSITION, "PositionLocked(uint256)"),
    **dict.fromkeys(_PUBLIC_GUARDS, (PUBLIC_SWAP, WRAPPED_ERROR)),
    **dict.fromkeys(_VENUE_GUARDS, (VENUE_SWAP, WRAPPED_ERROR)),
}


def reject(run, label, args, error_args, state, *, target=None, sender=None, value=0, hook=None):
    """Record the mined call and its exact error, including any wrapped hook error."""
    signature, error = OUTCOMES[label]
    if hook:
        callback, inner_error = WRAPPED_ERRORS[label]
        revert = data(error, hook, selector(callback), data(inner_error, *error_args), selector("HookCallFailed()"))
    else:
        revert = data(error, *error_args)
    if target is None:
        return run.govern(label, signature, *args, error=revert, exact_error=True, rollback_state=state)
    return run.send(label, target, data(signature, *args), sender=sender, value=value,
                    error=revert, exact_error=True, rollback_state=state)


def balances(run, assets, account):
    return tuple(int(run.scalar(token, "balanceOf(address)(uint256)", account)) for token in assets)


def liquidity_inputs(run, assets, payer):
    wallet = balances(run, assets, payer)
    allowances = tuple(int(run.scalar(token, ERC20_ALLOWANCE, payer, run.diamond)) for token in assets)
    require(all(amount >= LIQUIDITY_INPUT_CAP for amount in (*wallet, *allowances)),
            "managed liquidity increase needs both funded and approved inputs")
    return {"wallet": wallet, "allowances": allowances}


def public_swap_args(key, direction, amount):
    limit = 4295128740 if direction else 1461446703485210103287273052203988822378723970341
    return key, 0, amount, direction, limit


def public_swap_state(run, key, pool, trader):
    hook = key[4]
    erc20s = [asset for asset in key[:2] if asset.lower() != ZERO]
    router = run.candidate["router"]
    return {
        "slot": run.call(run.state_view, "getSlot0(bytes32)(uint160,int24,uint24,uint24)", pool),
        "liquidity": run.scalar(run.state_view, "getLiquidity(bytes32)(uint128)", pool),
        "trader": balances(run, erc20s, trader),
        "custody": tuple(balances(run, erc20s, account) for account in (run.pool_manager, hook, router)),
        "feeDistribution": tuple(run.scalar(hook, REVENUE, pool, asset) for asset in key[:2]),
        "allowances": tuple(run.scalar(asset, ERC20_ALLOWANCE, trader, router) for asset in erc20s),
    }


def require_swap_resume(run, label, key, amount):
    """Retry the same public swap and verify its actual wallet movements."""
    before = balances(run, key[:2], run.alice)
    run.swap(label, key, True, -amount)
    spent, received = balances(run, key[:2], run.alice)
    require(before[0] - spent == amount and received > before[1], f"{label} failed to trade both currencies")
