// SPDX-License-Identifier: BUSL-1.1
// ============================================================================
//                              STATICS PROTOCOL
//                         Markets that work for you.
//                       https://staticsprotocol.com
//                              EqualFi Labs
// ============================================================================
pragma solidity 0.8.33;

import {IERC20} from "@openzeppelin/contracts/token/ERC20/IERC20.sol";
import {SafeERC20} from "@openzeppelin/contracts/token/ERC20/utils/SafeERC20.sol";
import {TransientSlot} from "@openzeppelin/contracts/utils/TransientSlot.sol";
import {IPoolManager} from "@uniswap/v4-core/src/interfaces/IPoolManager.sol";
import {PoolId} from "@uniswap/v4-core/src/types/PoolId.sol";
import {PoolKey} from "@uniswap/v4-core/src/types/PoolKey.sol";
import {Currency} from "@uniswap/v4-core/src/types/Currency.sol";
import {SwapParams} from "@uniswap/v4-core/src/types/PoolOperation.sol";
import {BalanceDelta} from "@uniswap/v4-core/src/types/BalanceDelta.sol";
import {TickMath} from "@uniswap/v4-core/src/libraries/TickMath.sol";
import {IStaticsBasket} from "../interfaces/IStaticsBasket.sol";
import {IStaticsGovernance} from "../interfaces/IStaticsGovernance.sol";
import {IStaticsBasketConversion, IStaticsBasketExecutionState} from "../interfaces/IStaticsBasketConversion.sol";
import {IStaticsBasketSettlement} from "../interfaces/IStaticsBasketSettlement.sol";
import {
    BasketConversionRoute,
    BasketConversionRequest,
    IStaticsBasketConversionRoutes
} from "../interfaces/IStaticsBasketConversionRoutes.sol";
import {LibPackedAmounts} from "./LibPackedAmounts.sol";

/// @notice Unlock-compatible conversion execution; all balances remain in the calling adapter's account.
library LibBasketConversion {
    using SafeERC20 for IERC20;
    using TransientSlot for *;

    bytes32 private constant LOCK_SLOT = keccak256("statics.basket.conversion.lock");
    bytes32 private constant DELIVERY_SLOT = keccak256("statics.basket.conversion.delivery");

    struct Context {
        IPoolManager manager;
        IStaticsBasket core;
        PoolId poolId;
        IStaticsBasketConversion.Market market;
        address hook;
        address[] assets;
    }

    error InvalidConversionRoute();
    error InvalidConversionPreset();
    error ConversionBound();
    error InexactConversionTransfer();
    error ConversionReentered();
    error UnauthorizedConversionCallback();
    error ConversionExpired();
    error ConversionUnavailable();

    function enter() internal {
        if (LOCK_SLOT.asBoolean().tload()) revert ConversionReentered();
        LOCK_SLOT.asBoolean().tstore(true);
    }

    function exit() internal {
        LOCK_SLOT.asBoolean().tstore(false);
    }

    function context(IPoolManager pm, IStaticsBasket core, address hook, PoolId id)
        internal
        view
        returns (Context memory c)
    {
        return creditContext(pm, core, hook, id, false);
    }

    function creditContext(IPoolManager pm, IStaticsBasket core, address hook, PoolId id, bool repayment)
        internal
        view
        returns (Context memory c)
    {
        IStaticsBasketConversion.Market memory m = IStaticsBasketConversion(address(core)).basketConversionMarket(id);
        (IStaticsBasket.BasketStatus status, address[] memory assets) =
            IStaticsBasketExecutionState(address(core)).basketExecutionState(m.basketId);
        bool permitted = status == IStaticsBasket.BasketStatus.Active || repayment
            && (status == IStaticsBasket.BasketStatus.Quarantined || status == IStaticsBasket.BasketStatus.ExitOnly);
        if (
            !m.active || address(m.key.hooks) != hook || !permitted
                || IStaticsGovernance(address(core)).protocolPoolSwapsBlocked(id)
        ) revert ConversionUnavailable();
        c = Context(pm, core, id, m, hook, assets);
    }

    function validateLimits(BasketConversionRequest memory request, uint256 assetCount) internal view {
        _enforceDeadline(request.deadline);
        LibPackedAmounts.validateMemory(request.routeLimits, assetCount);
    }

    function _enforceDeadline(uint256 deadline) private view {
        if (block.timestamp > deadline) revert ConversionExpired();
    }

    function resolve(Context memory c, BasketConversionRequest memory request, bool buying)
        internal
        view
        returns (BasketConversionRoute[] memory paths, uint256[] memory limits)
    {
        (paths, limits) = _resolve(c, request, buying);
        _validate(c, paths, 0, 0);
    }

    function resolveCredit(
        Context memory c,
        BasketConversionRequest memory request,
        bool buying,
        uint256 impairedMask,
        uint256[] memory amounts
    ) internal view returns (BasketConversionRoute[] memory paths, uint256[] memory limits) {
        (paths, limits) = _resolve(c, request, buying);
        if (paths.length != c.assets.length) revert InvalidConversionRoute();
        uint256 skippedMask = 0;
        bool inlineRoutes = request.expectedPresetHash == bytes32(0);
        for (uint256 i; i < limits.length; ++i) {
            uint256 bit = uint256(1) << i;
            if (amounts[i] != 0) {
                if (impairedMask & bit != 0) revert InvalidConversionRoute();
                continue;
            }
            if (limits[i] != 0) revert InvalidConversionRoute();
            if (inlineRoutes) {
                BasketConversionRoute memory path = paths[i];
                if (path.currencies.length != 0 || path.pools.length != 0 || path.hookData.length != 0) {
                    revert InvalidConversionRoute();
                }
            }
            skippedMask |= bit;
        }
        _validate(c, paths, impairedMask, skippedMask);
    }

    function _resolve(Context memory c, BasketConversionRequest memory request, bool buying)
        private
        view
        returns (BasketConversionRoute[] memory paths, uint256[] memory limits)
    {
        _enforceDeadline(request.deadline);
        limits = LibPackedAmounts.decodeMemory(request.routeLimits, c.assets.length);
        paths = request.routes;
        if (request.expectedPresetHash != bytes32(0)) {
            if (paths.length != 0) revert InvalidConversionRoute();
            paths = IStaticsBasketConversionRoutes(c.hook).preset(c.poolId, buying);
            if (paths.length == 0 || keccak256(abi.encode(paths)) != request.expectedPresetHash) {
                revert InvalidConversionPreset();
            }
        }
    }

    function validate(Context memory c, BasketConversionRoute[] memory paths) internal view {
        _validate(c, paths, 0, 0);
    }

    function _validate(
        Context memory c,
        BasketConversionRoute[] memory paths,
        uint256 impairedMask,
        uint256 skippedMask
    ) private view {
        if (paths.length != c.assets.length) revert InvalidConversionRoute();
        bool quoteValidated;
        for (uint256 i; i < paths.length; ++i) {
            if (skippedMask & (uint256(1) << i) != 0) continue;
            BasketConversionRoute memory r = paths[i];
            uint256 n = r.pools.length;
            if (
                n > 4 || r.currencies.length != n + 1 || r.hookData.length != n || r.currencies[0] != c.market.quote
                    || r.currencies[n] != c.assets[i]
            ) revert InvalidConversionRoute();
            if (!quoteValidated) {
                _enforceRouteCurrency(c, impairedMask, c.market.quote);
                quoteValidated = true;
            }
            for (uint256 j; j < n; ++j) {
                address a = r.currencies[j];
                address b = r.currencies[j + 1];
                _enforceRouteCurrency(c, impairedMask, b);
                for (uint256 p; p <= j; ++p) {
                    if (r.currencies[p] == b) revert InvalidConversionRoute();
                }
                PoolKey memory k = r.pools[j];
                if (
                    address(k.hooks) == c.hook || Currency.unwrap(k.currency0) != (a < b ? a : b)
                        || Currency.unwrap(k.currency1) != (a < b ? b : a)
                ) revert InvalidConversionRoute();
            }
        }
    }

    function _enforceRouteCurrency(Context memory c, uint256 impairedMask, address currency) private view {
        if (currency == address(0) || IStaticsBasketSettlement(address(c.core)).isBasketToken(currency)) {
            revert InvalidConversionRoute();
        }
        if (impairedMask != 0) _enforceHealthyCurrency(c.assets, impairedMask, currency);
    }

    function _enforceHealthyCurrency(address[] memory assets, uint256 impairedMask, address currency) private pure {
        for (uint256 i; i < assets.length; ++i) {
            if (impairedMask & (uint256(1) << i) != 0 && assets[i] == currency) revert InvalidConversionRoute();
        }
    }

    function buy(
        Context memory c,
        uint256 shares,
        address receiver,
        BasketConversionRoute[] memory paths,
        uint256[] memory limits
    ) internal returns (uint256 cost) {
        signed(shares);
        uint256[] memory required = c.core.quoteMint(c.market.basketId, shares);
        cost = buyConstituents(c, required, paths, limits);
        DELIVERY_SLOT.asBytes32().tstore(keccak256(abi.encode(c.poolId, c.market.basketId, shares, receiver, required)));
        if (receiver == address(c.manager)) c.manager.sync(Currency.wrap(c.market.basketToken));
        IStaticsBasketConversion(address(c.core)).mintBasketConversion(c.poolId, shares, receiver, required);
        if (DELIVERY_SLOT.asBytes32().tload() != bytes32(0)) revert UnauthorizedConversionCallback();
        if (receiver == address(c.manager) && c.manager.settle() != shares) revert InexactConversionTransfer();
    }

    function buyConstituents(
        Context memory c,
        uint256[] memory required,
        BasketConversionRoute[] memory paths,
        uint256[] memory limits
    ) internal returns (uint256 cost) {
        for (uint256 i; i < c.assets.length; ++i) {
            uint256 input = required[i];
            if (input == 0) continue;
            BasketConversionRoute memory r = paths[i];
            for (uint256 j = r.pools.length; j != 0; --j) {
                input = swap(c.manager, r.pools[j - 1], r.currencies[j - 1], input, false, r.hookData[j - 1]);
            }
            if (input > limits[i]) revert ConversionBound();
            cost += input;
        }
    }

    function deliver(
        IPoolManager pm,
        IStaticsBasket core,
        PoolId id,
        uint256 basketId,
        uint256 shares,
        address receiver,
        uint256[] calldata amounts
    ) internal {
        bytes32 commitment = DELIVERY_SLOT.asBytes32().tload();
        if (
            msg.sender != address(core) || !LOCK_SLOT.asBoolean().tload() || commitment == bytes32(0)
                || commitment != keccak256(abi.encode(id, basketId, shares, receiver, amounts))
        ) revert UnauthorizedConversionCallback();
        DELIVERY_SLOT.asBytes32().tstore(bytes32(0));
        (, address[] memory assets) = IStaticsBasketExecutionState(address(core)).basketExecutionState(basketId);
        for (uint256 i; i < assets.length; ++i) {
            pm.take(Currency.wrap(assets[i]), address(core), amounts[i]);
        }
    }

    function sell(Context memory c, uint256 shares, BasketConversionRoute[] memory paths, uint256[] memory limits)
        internal
        returns (uint256 proceeds)
    {
        signed(shares);
        uint256[] memory floors = new uint256[](c.assets.length);
        for (uint256 i; i < c.assets.length; ++i) {
            floors[i] = IERC20(c.assets[i]).balanceOf(address(this));
        }
        uint256[] memory amounts =
            c.core.redeem(c.market.basketId, shares, address(this), LibPackedAmounts.zeros(c.assets.length));
        (proceeds,) = sellConstituents(c, amounts, floors, paths, limits, false);
    }

    function sellConstituents(
        Context memory c,
        uint256[] memory amounts,
        uint256[] memory floors,
        BasketConversionRoute[] memory paths,
        uint256[] memory limits,
        bool retainQuote
    ) internal returns (uint256 proceeds, uint256 retainedQuote) {
        for (uint256 i; i < c.assets.length; ++i) {
            IERC20 asset = IERC20(c.assets[i]);
            uint256 output = amounts[i];
            if (retainQuote && output == 0) continue;
            if (asset.balanceOf(address(this)) != floors[i] + output) revert InexactConversionTransfer();
            if (retainQuote && address(asset) == c.market.quote) {
                retainedQuote = output;
            } else {
                _settleSaleInput(c.manager, asset, output);
                BasketConversionRoute memory r = paths[i];
                for (uint256 j = r.pools.length; j != 0; --j) {
                    output = swap(c.manager, r.pools[j - 1], r.currencies[j], output, true, r.hookData[j - 1]);
                }
                if (asset.balanceOf(address(this)) != floors[i]) revert InexactConversionTransfer();
            }
            if (output < limits[i]) revert ConversionBound();
            proceeds += output;
        }
    }

    function _settleSaleInput(IPoolManager pm, IERC20 asset, uint256 amount) private {
        pm.sync(Currency.wrap(address(asset)));
        asset.safeTransfer(address(pm), amount);
        if (pm.settle() != amount) revert InexactConversionTransfer();
    }

    function swap(IPoolManager pm, PoolKey memory k, address input, uint256 amount, bool exactInput, bytes memory data)
        private
        returns (uint256 result)
    {
        if (amount == 0) return 0;
        bool zeroForOne = Currency.unwrap(k.currency0) == input;
        BalanceDelta d = pm.swap(
            k,
            SwapParams(
                zeroForOne,
                exactInput ? -int256(signed(amount)) : int256(signed(amount)),
                zeroForOne ? TickMath.MIN_SQRT_PRICE + 1 : TickMath.MAX_SQRT_PRICE - 1
            ),
            data
        );
        int128 debit = zeroForOne ? d.amount0() : d.amount1();
        int128 credit = zeroForOne ? d.amount1() : d.amount0();
        if (debit >= 0 || credit <= 0) revert ConversionBound();
        if (exactInput) {
            if (uint256(-int256(debit)) != amount) revert ConversionBound();
            return uint256(uint128(credit));
        }
        if (uint256(uint128(credit)) != amount) revert ConversionBound();
        return uint256(-int256(debit));
    }

    function signed(uint256 amount) internal pure returns (int128) {
        if (amount == 0 || amount > uint256(uint128(type(int128).max))) revert ConversionBound();
        return int128(uint128(amount));
    }
}
