// SPDX-License-Identifier: BUSL-1.1
pragma solidity 0.8.33;

import {Script} from "forge-std/Script.sol";
import {Hooks} from "@uniswap/v4-core/src/libraries/Hooks.sol";
import {IDiamondCut} from "../src/interfaces/IDiamondCut.sol";
import {IDiamondLoupe} from "../src/interfaces/IDiamondLoupe.sol";
import {IERC173} from "../src/interfaces/IERC173.sol";
import {StaticsPublicHookReleaseInit} from "../src/diamond/StaticsPublicHookReleaseInit.sol";
import {StaticsProtocolPlan, StaticsProtocolParts} from "./libraries/StaticsProtocolPlan.sol";

import {BasketCreditConversionFacet} from "../src/facets/BasketCreditConversionFacet.sol";
import {BasketCreditPaymentFacet} from "../src/facets/BasketCreditPaymentFacet.sol";
import {IStaticsBasketConversion} from "../src/interfaces/IStaticsBasketConversion.sol";
import {StaticsBasketConversionHook} from "../src/liquidity/StaticsBasketConversionHook.sol";
import {StaticsBasketConversionZap} from "../src/liquidity/StaticsBasketConversionZap.sol";
import {StaticsBasketConversionRouter} from "../src/liquidity/StaticsBasketConversionRouter.sol";
import {IStaticsBasketLiquidity} from "../src/interfaces/IStaticsBasketLiquidity.sol";
import {IStaticsSwapFeeHook} from "../src/interfaces/IStaticsSwapFeeHook.sol";
import {StaticsSwapFeeHookV2} from "../src/liquidity/StaticsSwapFeeHookV2.sol";
import {DeployGeneralHookV2} from "./libraries/DeployGeneralHookV2.sol";
import {IStaticsLiquidityManager} from "../src/interfaces/IStaticsLiquidityManager.sol";

/// @notice Read-only payload construction. Does not deploy, broadcast, or assume a timelock owner.
contract PrepareStaticsPublicHookUpgrade is Script {
    error InvalidUpgradeContract(address target);
    error UnknownInstalledSelector(bytes4 selector);
    error EmptyReleaseFacet();
    error NonzeroBasketCreationFee();

    struct Configuration {
        address diamond;
        address initializer;
        address generalHookV2;
        address basketHook;
        address basketTokenFactory;
        address liquidityManager;
        uint256 basketFee;
        uint256 flashFeeBps;
    }

    /// @notice Safe Transaction Builder import containing the reviewed Diamond cut.
    function buildSafeJson(Configuration memory config, StaticsProtocolParts memory parts)
        external
        view
        returns (string memory)
    {
        (address[] memory targets,, bytes[] memory payloads) = this.build(config, parts);
        return string.concat(
            '{"version":"1.0","chainId":"',
            vm.toString(block.chainid),
            '","createdAt":',
            vm.toString(block.timestamp * 1000),
            ',"meta":{"name":"Statics immutable public hooks","createdFromSafeAddress":"',
            vm.toString(IERC173(config.diamond).owner()),
            '"},"transactions":[',
            _transactionJson(targets[0], payloads[0]),
            "]}"
        );
    }

    /// @notice Prepare the combined Phase 2 activation for the existing Diamond.
    function buildCombined(Configuration memory config, StaticsProtocolParts memory parts)
        external
        view
        returns (address[] memory targets, uint256[] memory values, bytes[] memory payloads)
    {
        if (config.basketFee != 0) revert NonzeroBasketCreationFee();
        if (parts.basketConversion.code.length == 0) revert InvalidUpgradeContract(parts.basketConversion);
        if (parts.basketCreditConversion.codehash != keccak256(type(BasketCreditConversionFacet).runtimeCode)) {
            revert InvalidUpgradeContract(parts.basketCreditConversion);
        }
        if (parts.basketCreditPayment.codehash != keccak256(type(BasketCreditPaymentFacet).runtimeCode)) {
            revert InvalidUpgradeContract(parts.basketCreditPayment);
        }
        IStaticsBasketConversion.Configuration memory conversion =
            IStaticsBasketConversion(parts.basketConversion).basketConversionConfiguration();
        StaticsBasketConversionHook hook = StaticsBasketConversionHook(conversion.hook);
        StaticsBasketConversionZap zap = StaticsBasketConversionZap(conversion.zap);
        StaticsBasketConversionRouter router = StaticsBasketConversionRouter(conversion.router);
        if (
            conversion.poolManager != IStaticsLiquidityManager(config.liquidityManager).poolManager()
                || address(hook.poolManager()) != conversion.poolManager || address(hook.core()) != config.diamond
                || address(zap.poolManager()) != conversion.poolManager || address(zap.core()) != config.diamond
                || zap.hook() != conversion.hook || address(router.poolManager()) != conversion.poolManager
                || address(router.core()) != config.diamond || router.hook() != conversion.hook
        ) revert InvalidUpgradeContract(parts.basketConversion);
        return _build(config, parts);
    }

    function _transactionJson(address target, bytes memory payload) private pure returns (string memory) {
        return string.concat(
            '{"to":"',
            vm.toString(target),
            '","value":"0","data":"',
            vm.toString(payload),
            '","contractMethod":null,"contractInputsValues":null}'
        );
    }

    function build(Configuration memory config, StaticsProtocolParts memory parts)
        external
        view
        returns (address[] memory targets, uint256[] memory values, bytes[] memory payloads)
    {
        if (parts.basketConversion != address(0)) return this.buildCombined(config, parts);
        return _build(config, parts);
    }

    function _build(Configuration memory config, StaticsProtocolParts memory parts)
        private
        view
        returns (address[] memory targets, uint256[] memory values, bytes[] memory payloads)
    {
        if (config.initializer.codehash != keccak256(type(StaticsPublicHookReleaseInit).runtimeCode)) {
            revert InvalidUpgradeContract(config.initializer);
        }
        _validateGeneralHook(config);
        IDiamondCut.FacetCut[] memory desired = StaticsProtocolPlan.cumulative(parts, 2);
        _enforceRetainedSelectors(config.diamond, desired);
        IDiamondCut.FacetCut[] memory cut = _replacementCut(config.diamond, desired);
        targets = new address[](1);
        values = new uint256[](1);
        payloads = new bytes[](1);
        targets[0] = config.diamond;
        payloads[0] = abi.encodeCall(
            IDiamondCut.diamondCut,
            (
                cut,
                config.initializer,
                abi.encodeCall(
                    StaticsPublicHookReleaseInit.initialize,
                    (
                        config.generalHookV2,
                        config.basketHook,
                        config.basketTokenFactory,
                        config.liquidityManager,
                        config.basketFee,
                        config.flashFeeBps
                    )
                )
            )
        );
    }

    function _validateGeneralHook(Configuration memory config) private view {
        (address poolManager, address legacyHook, bool installed) =
            IStaticsBasketLiquidity(config.diamond).liquidityIntegration();
        address replacement = config.generalHookV2;
        StaticsSwapFeeHookV2 hook = StaticsSwapFeeHookV2(payable(replacement));
        if (
            !installed || replacement.code.length == 0 || replacement == legacyHook || replacement == config.basketHook
                || (uint160(replacement) & Hooks.ALL_HOOK_MASK) != DeployGeneralHookV2.REQUIRED_FLAGS
                || hook.staticsDiamond() != config.diamond || address(hook.poolManager()) != poolManager
                || hook.weth() != IStaticsSwapFeeHook(legacyHook).weth()
        ) revert InvalidUpgradeContract(replacement);
    }

    function _enforceRetainedSelectors(address diamond, IDiamondCut.FacetCut[] memory desired) private view {
        IDiamondLoupe.Facet[] memory installed = IDiamondLoupe(diamond).facets();
        for (uint256 i; i < installed.length; ++i) {
            for (uint256 j; j < installed[i].functionSelectors.length; ++j) {
                bytes4 selector = installed[i].functionSelectors[j];
                bool found;
                for (uint256 k; k < desired.length && !found; ++k) {
                    for (uint256 l; l < desired[k].functionSelectors.length; ++l) {
                        if (desired[k].functionSelectors[l] == selector) {
                            found = true;
                            break;
                        }
                    }
                }
                if (!found) revert UnknownInstalledSelector(selector);
            }
        }
    }

    function _replacementCut(address diamond, IDiamondCut.FacetCut[] memory desired)
        private
        view
        returns (IDiamondCut.FacetCut[] memory cut)
    {
        cut = new IDiamondCut.FacetCut[](desired.length * 2);
        uint256 count;
        for (uint256 i; i < desired.length; ++i) {
            address facet = desired[i].facetAddress;
            if (facet.code.length == 0) revert EmptyReleaseFacet();
            bytes4[] memory added = new bytes4[](desired[i].functionSelectors.length);
            bytes4[] memory replaced = new bytes4[](added.length);
            uint256 a;
            uint256 r;
            for (uint256 j; j < added.length; ++j) {
                bytes4 selector = desired[i].functionSelectors[j];
                address current = IDiamondLoupe(diamond).facetAddress(selector);
                if (current == address(0)) added[a++] = selector;
                else if (current != facet) replaced[r++] = selector;
            }
            assembly ("memory-safe") {
                mstore(added, a)
                mstore(replaced, r)
            }
            if (a != 0) cut[count++] = IDiamondCut.FacetCut(facet, IDiamondCut.FacetCutAction.Add, added);
            if (r != 0) cut[count++] = IDiamondCut.FacetCut(facet, IDiamondCut.FacetCutAction.Replace, replaced);
        }
        assembly ("memory-safe") { mstore(cut, count) }
    }
}
