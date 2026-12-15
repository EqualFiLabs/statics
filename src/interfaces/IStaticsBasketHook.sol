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
    /// @dev The final word is included in treasury but excluded from the maintenance tip base.
    function settleFeeDistribution(PoolKey calldata key, Currency currency, address receiver)
        external
        returns (IStaticsSwapFeeHook.FeeDistribution memory distribution, uint256 holderTreasuryFallback);
    function settleStakerRewardsForPool(PoolId poolId, Currency currency, address receiver, uint256 amount)
        external
        returns (uint256 settled);
}
