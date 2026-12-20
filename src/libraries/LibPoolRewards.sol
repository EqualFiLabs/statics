// SPDX-License-Identifier: BUSL-1.1
// ============================================================================
//                              STATICS PROTOCOL
//                         Markets that work for you.
//                       https://staticsprotocol.com
//                              EqualFi Labs
// ============================================================================
pragma solidity 0.8.33;

import {IERC20} from "@openzeppelin/contracts/token/ERC20/IERC20.sol";
import {Currency} from "@uniswap/v4-core/src/types/Currency.sol";
import {PoolId} from "@uniswap/v4-core/src/types/PoolId.sol";
import {PoolKey} from "@uniswap/v4-core/src/types/PoolKey.sol";
import {IStaticsBasketHook} from "../interfaces/IStaticsBasketHook.sol";
import {IStaticsSwapFeeHook} from "../interfaces/IStaticsSwapFeeHook.sol";
import {LibBasketLiquidity} from "./LibBasketLiquidity.sol";
import {LibCurrency} from "./LibCurrency.sol";
import {LibCustody} from "./LibCustody.sol";
import {LibNativeReceipt} from "./LibNativeReceipt.sol";
import {LibBasketDeployment} from "./LibBasketDeployment.sol";
import {LibSwapRewardSources} from "./LibSwapRewardSources.sol";

interface IPoolRewardWeth {
    function deposit() external payable;
}

/// @notice One boundary between pool currencies and the existing ERC-20 revenue rails.
library LibPoolRewards {
    event NativeRevenueWrappedToWeth(address indexed weth, uint256 amount);
    error InexactNativeWrap(uint256 expected, uint256 spent);
    error IncompatibleRewardReceipt(address asset, uint256 expected, uint256 received);

    function rewardAsset(address source) internal view returns (address) {
        return source == address(0) ? IStaticsSwapFeeHook(LibBasketLiquidity.liquidityStorage().hook).weth() : source;
    }

    /// @dev Only an explicitly classified, unreserved receipt may be wrapped.
    function materialize(address source, uint256 amount) internal returns (address asset) {
        asset = rewardAsset(source);
        if (source != address(0) || amount == 0) return asset;
        uint256 beforeNative = LibCustody.beginUnreservedDebit(address(0), amount);
        uint256 beforeWeth = IERC20(asset).balanceOf(address(this));
        IPoolRewardWeth(asset).deposit{value: amount}();
        uint256 spent = LibCustody.finishUnreservedDebit(address(0), beforeNative, amount);
        if (spent != amount) revert InexactNativeWrap(amount, spent);
        enforceReceipt(asset, beforeWeth, amount);
        emit NativeRevenueWrappedToWeth(asset, amount);
    }

    function enforceReceipt(address source, uint256 beforeBalance, uint256 amount) internal view {
        uint256 afterBalance = LibCurrency.balance(source, address(this));
        uint256 received = afterBalance >= beforeBalance ? afterBalance - beforeBalance : 0;
        if (received != amount) revert IncompatibleRewardReceipt(source, amount, received);
    }

    function settleDistribution(PoolKey memory key, Currency currency)
        internal
        returns (
            IStaticsSwapFeeHook.FeeDistribution memory distribution,
            address asset,
            uint256 holderTreasuryFallback,
            uint256 grossAmount
        )
    {
        LibBasketLiquidity.LiquidityStorage storage ls = LibBasketLiquidity.liquidityStorage();
        address source = Currency.unwrap(currency);
        uint256 beforeBalance = LibCurrency.balance(source, address(this));
        if (source == address(0)) LibNativeReceipt.expect(ls.poolManager);
        address hook = address(key.hooks);
        if (hook == LibBasketDeployment.deploymentStorage().basketHook) {
            (distribution, holderTreasuryFallback) =
                IStaticsBasketHook(hook).settleFeeDistribution(key, currency, address(this));
        } else {
            distribution = IStaticsSwapFeeHook(hook).settleFeeDistribution(key, currency, address(this));
        }
        LibNativeReceipt.clear();
        grossAmount =
            distribution.basketStaker + distribution.staticsStaker + distribution.creator + distribution.treasury;
        enforceReceipt(source, beforeBalance, grossAmount);
        asset = materialize(source, grossAmount);
    }

    /// @dev WETH and native source claims fund the same WETH reward book, without changing its math.
    function settleStaker(address asset, uint256 amount) internal {
        LibBasketLiquidity.LiquidityStorage storage ls = LibBasketLiquidity.liquidityStorage();
        IStaticsSwapFeeHook hook =
            IStaticsSwapFeeHook(ls.legacyGeneralHook == address(0) ? ls.hook : ls.legacyGeneralHook);
        uint256 tokenAmount = amount;
        if (asset == hook.weth()) {
            uint256 pending = hook.pendingStakerRewards(Currency.wrap(asset));
            // Post-upgrade WETH claims on this same legacy hook belong to the
            // source queue. Only its untracked remainder can fund old ETH/WETH
            // liabilities; redeeming tracked WETH here would strand that queue.
            LibSwapRewardSources.SourceQueue storage queue = LibSwapRewardSources.sourceStorage().sources[asset];
            bytes32 hookCurrency = LibSwapRewardSources.hookCurrencyId(address(hook), asset);
            pending -= queue.pendingByHookCurrency[hookCurrency];
            if (tokenAmount > pending) tokenAmount = pending;
        }
        if (tokenAmount != 0) _redeemStaker(hook, asset, tokenAmount);
        uint256 nativeAmount = amount - tokenAmount;
        if (nativeAmount != 0) {
            _redeemStaker(hook, address(0), nativeAmount);
            materialize(address(0), nativeAmount);
        }
    }

    /// @notice Redeem the original currency from its authenticated originating hook.
    function settleSource(address hook, PoolId poolId, address source, uint256 amount) internal {
        if (hook == LibBasketDeployment.deploymentStorage().basketHook) {
            _redeemStakerForPool(IStaticsBasketHook(hook), poolId, source, amount);
        } else {
            _redeemStaker(IStaticsSwapFeeHook(hook), source, amount);
        }
        materialize(source, amount);
    }

    function _redeemStakerForPool(IStaticsBasketHook hook, PoolId poolId, address source, uint256 amount) private {
        uint256 beforeBalance = LibCurrency.balance(source, address(this));
        if (source == address(0)) LibNativeReceipt.expect(LibBasketLiquidity.liquidityStorage().poolManager);
        uint256 settled = hook.settleStakerRewardsForPool(poolId, Currency.wrap(source), address(this), amount);
        LibNativeReceipt.clear();
        if (settled != amount) revert IncompatibleRewardReceipt(source, amount, settled);
        enforceReceipt(source, beforeBalance, amount);
    }

    function _redeemStaker(IStaticsSwapFeeHook hook, address source, uint256 amount) private {
        uint256 beforeBalance = LibCurrency.balance(source, address(this));
        if (source == address(0)) LibNativeReceipt.expect(LibBasketLiquidity.liquidityStorage().poolManager);
        uint256 settled = hook.settleStakerRewards(Currency.wrap(source), address(this), amount);
        LibNativeReceipt.clear();
        if (settled != amount) revert IncompatibleRewardReceipt(source, amount, settled);
        enforceReceipt(source, beforeBalance, amount);
    }
}
