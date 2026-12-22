// SPDX-License-Identifier: BUSL-1.1
// ============================================================================
//                              STATICS PROTOCOL
//                         Markets that work for you.
//                       https://staticsprotocol.com
//                              EqualFi Labs
// ============================================================================
pragma solidity 0.8.33;

import {Hooks} from "@uniswap/v4-core/src/libraries/Hooks.sol";
import {BaseHook} from "@uniswap/v4-periphery/src/utils/BaseHook.sol";
import {PublicHookPolicyFacet} from "../facets/PublicHookPolicyFacet.sol";
import {IStaticsSwapFeeHook} from "../interfaces/IStaticsSwapFeeHook.sol";
import {LibDiamond} from "../libraries/LibDiamond.sol";
import {LibDeploymentPhases} from "../libraries/LibDeploymentPhases.sol";
import {IStaticsProtocolPools} from "../interfaces/IStaticsProtocolPools.sol";
import {IStaticsBasketConversion} from "../interfaces/IStaticsBasketConversion.sol";
import {LibBasketLiquidity} from "../libraries/LibBasketLiquidity.sol";
import {LibProtocolPools} from "../libraries/LibProtocolPools.sol";

/// @notice Atomically activate Phase 2 Basket markets and General hook V2 for future pools.
contract StaticsPublicHookReleaseInit is PublicHookPolicyFacet {
    uint160 private constant GENERAL_HOOK_FLAGS = Hooks.AFTER_INITIALIZE_FLAG | Hooks.BEFORE_SWAP_FLAG
        | Hooks.BEFORE_SWAP_RETURNS_DELTA_FLAG | Hooks.AFTER_SWAP_FLAG | Hooks.AFTER_SWAP_RETURNS_DELTA_FLAG
        | Hooks.BEFORE_DONATE_FLAG;
    uint160 private constant BASKET_HOOK_FLAGS = GENERAL_HOOK_FLAGS | Hooks.BEFORE_ADD_LIQUIDITY_FLAG
        | Hooks.AFTER_ADD_LIQUIDITY_FLAG | Hooks.BEFORE_REMOVE_LIQUIDITY_FLAG | Hooks.AFTER_REMOVE_LIQUIDITY_FLAG;

    error InvalidGeneralHookV2(address hook);
    error InvalidBasketHook(address hook);
    event GeneralHookV2Installed(address indexed previousHook, address indexed generalHookV2);

    function initialize(
        address generalHookV2,
        address basketHook,
        address basketTokenFactory,
        address manager,
        uint256 basketFee,
        uint256 flashFeeBps
    ) external {
        LibDiamond.enforceIsContractOwner();
        LibDeploymentPhases.initializePhaseTwo(basketFee, flashFeeBps);
        if (
            LibDiamond.diamondStorage().supportedInterfaces[type(IStaticsBasketConversion).interfaceId]
                && LibProtocolPools.protocolPoolStorage().poolCreationFeeAmount != 0
        ) {
            LibProtocolPools.protocolPoolStorage().poolCreationFeeAmount = 0;
            emit IStaticsProtocolPools.PoolCreationFeeSet(0);
        }
        _installHooks(generalHookV2, basketHook, basketTokenFactory);
        _replaceManager(manager);
    }

    function _installHooks(address generalHookV2, address basketHook, address basketTokenFactory) private {
        LibBasketLiquidity.LiquidityStorage storage ls = LibBasketLiquidity.liquidityStorage();
        address previous = ls.hook;
        if (
            !ls.integrationInstalled || ls.legacyGeneralHook != address(0) || generalHookV2 == previous
                || generalHookV2 == basketHook || generalHookV2 == ls.permissionedHook
        ) revert InvalidGeneralHookV2(generalHookV2);

        IStaticsSwapFeeHook legacy = IStaticsSwapFeeHook(previous);
        address weth = legacy.weth();
        if (!_matchesHook(generalHookV2, GENERAL_HOOK_FLAGS, ls.poolManager, weth)) {
            revert InvalidGeneralHookV2(generalHookV2);
        }
        if (
            basketHook == previous || basketHook == ls.permissionedHook
                || !_matchesHook(basketHook, BASKET_HOOK_FLAGS, ls.poolManager, weth)
        ) revert InvalidBasketHook(basketHook);

        // Basket policy is seeded from V1 while it is still the default General hook.
        installBasketHook(basketHook, basketTokenFactory);

        (uint16 inputFee, uint16 outputFee) = legacy.defaultFeeRate();
        IStaticsSwapFeeHook next = IStaticsSwapFeeHook(generalHookV2);
        next.setDefaultFeeRate(inputFee, outputFee);
        next.setGeneralFeeAllocation(legacy.generalFeeAllocation());

        // Existing pool keys retain their registered hook. Only new General pools use V2.
        ls.legacyGeneralHook = previous;
        ls.hook = generalHookV2;
        emit GeneralHookV2Installed(previous, generalHookV2);
    }

    function _matchesHook(address hook, uint160 flags, address manager, address weth) private view returns (bool) {
        return hook.code.length != 0 && uint160(hook) & Hooks.ALL_HOOK_MASK == flags
            && IStaticsSwapFeeHook(hook).staticsDiamond() == address(this)
            && address(BaseHook(hook).poolManager()) == manager && IStaticsSwapFeeHook(hook).weth() == weth;
    }

    function _replaceManager(address manager) private {
        LibBasketLiquidity.LiquidityStorage storage ls = LibBasketLiquidity.liquidityStorage();
        address previous = ls.manager;
        // Existing legs keep their recorded manager. Only future positions use this release.
        ls.manager = manager;
        emit IStaticsProtocolPools.LiquidityManagerReplaced(previous, manager);
    }
}
