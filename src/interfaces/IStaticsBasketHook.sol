// SPDX-License-Identifier: BUSL-1.1
// ============================================================================
//                              STATICS PROTOCOL
//                         Markets that work for you.
//                       https://staticsprotocol.com
//                              EqualFi Labs
// ============================================================================
pragma solidity ^0.8.26;

import {Currency} from "@uniswap/v4-core/src/types/Currency.sol";
import {PoolId} from "@uniswap/v4-core/src/types/PoolId.sol";
import {PoolKey} from "@uniswap/v4-core/src/types/PoolKey.sol";
import {IStaticsSwapFeeHook} from "./IStaticsSwapFeeHook.sol";

interface IStaticsBasketHook {
    struct FeeDistribution {
        uint256 basketStaker;
        uint256 staticsStaker;
        uint256 creator;
        uint256 treasury;
        uint256 holderTreasuryFallback;
    }

    /// @notice Pending allocation for one pool currency. `basketStaker` is the wallet-holder share.
    /// @dev `holderTreasuryFallback` is already included in `treasury` and excluded from the maintenance tip base.
    function pendingFeeDistribution(PoolId poolId, Currency currency)
        external
        view
        returns (FeeDistribution memory distribution);

    /// @notice Settle the pending allocation. The wallet-holder share is returned in `distribution.basketStaker`.
    /// @dev The separate `holderTreasuryFallback` result is already included in `distribution.treasury`
    /// and excluded from the maintenance tip base.
    function settleFeeDistribution(PoolKey calldata key, Currency currency, address receiver)
        external
        returns (IStaticsSwapFeeHook.FeeDistribution memory distribution, uint256 holderTreasuryFallback);
    function settleStakerRewardsForPool(PoolId poolId, Currency currency, address receiver, uint256 amount)
        external
        returns (uint256 settled);
}
