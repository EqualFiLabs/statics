// SPDX-License-Identifier: BUSL-1.1
// ============================================================================
//                              STATICS PROTOCOL
//                         Markets that work for you.
//                       https://staticsprotocol.com
//                              EqualFi Labs
// ============================================================================
pragma solidity 0.8.33;

import {Currency} from "@uniswap/v4-core/src/types/Currency.sol";
import {PoolId} from "@uniswap/v4-core/src/types/PoolId.sol";
import {PoolKey} from "@uniswap/v4-core/src/types/PoolKey.sol";
import {IStaticsProtocolPools} from "../interfaces/IStaticsProtocolPools.sol";
import {IStaticsProtocolRevenue} from "../interfaces/IStaticsProtocolRevenue.sol";
import {IStaticsSwapFeeHook} from "../interfaces/IStaticsSwapFeeHook.sol";
import {LibBasketMarkets} from "./LibBasketMarkets.sol";
import {LibBasketHolderRewards} from "./LibBasketHolderRewards.sol";
import {LibCustody} from "./LibCustody.sol";
import {LibGlobalRewards} from "./LibGlobalRewards.sol";
import {LibPoolRewards} from "./LibPoolRewards.sol";
import {LibProtocolPools} from "./LibProtocolPools.sol";

/// @notice Namespaced pull-based creator revenue accounting. Records credits per PoolId and
/// aggregate liabilities per asset for custody and invariant reconciliation.
library LibProtocolRevenue {
    bytes32 internal constant PROTOCOL_REVENUE_STORAGE_POSITION = keccak256("statics.storage.protocol.revenue.v2");

    struct ProtocolRevenueStorage {
        mapping(PoolId poolId => mapping(address asset => uint256 amount)) creatorCredit;
        mapping(address asset => uint256 amount) totalCreatorCredit;
        mapping(PoolId poolId => address creator) pendingCreator;
        mapping(PoolId poolId => address recipient) revenueRecipient;
    }

    error InvalidRewardAsset(PoolId poolId, address asset);
    error GeneralPoolBasketReward(PoolId poolId, uint256 amount);

    function accrueHookDistribution(
        PoolId poolId,
        address asset,
        IStaticsSwapFeeHook.FeeDistribution memory distribution
    ) internal {
        accrueReceived(
            poolId,
            asset,
            IStaticsProtocolRevenue.ProtocolFeeDistribution({
                basketStaker: distribution.basketStaker,
                staticsStaker: distribution.staticsStaker,
                creator: distribution.creator,
                treasury: distribution.treasury
            })
        );
    }

    function accrueReceived(
        PoolId poolId,
        address asset,
        IStaticsProtocolRevenue.ProtocolFeeDistribution memory distribution
    ) internal {
        (IStaticsProtocolPools.ProtocolPoolKind kind, PoolKey memory key,,) = LibProtocolPools.enforceRegistered(poolId);
        address asset0 = Currency.unwrap(key.currency0);
        address asset1 = Currency.unwrap(key.currency1);
        if (kind != IStaticsProtocolPools.ProtocolPoolKind.PermissionedGeneral) {
            asset0 = LibPoolRewards.rewardAsset(asset0);
            asset1 = LibPoolRewards.rewardAsset(asset1);
        }
        if (asset != asset0 && asset != asset1) {
            revert InvalidRewardAsset(poolId, asset);
        }
        if (
            (kind == IStaticsProtocolPools.ProtocolPoolKind.General
                    || kind == IStaticsProtocolPools.ProtocolPoolKind.PermissionedGeneral)
                && distribution.basketStaker != 0
        ) {
            revert GeneralPoolBasketReward(poolId, distribution.basketStaker);
        }
        uint256 total =
            distribution.basketStaker + distribution.staticsStaker + distribution.creator + distribution.treasury;
        if (total == 0) return;
        LibCustody.reserve(LibCustody.feeAccount(), asset, total);
        if (distribution.basketStaker != 0) {
            (bool supported, uint256 basketId) = LibBasketMarkets.rewardBasket(poolId, asset);
            // Recheck at cash receipt in case settlement changed the eligible supply.
            if (
                !supported
                    || !LibBasketHolderRewards.tryAllocate(
                        basketId, LibCustody.feeAccount(), asset, distribution.basketStaker
                    )
            ) {
                distribution.treasury += distribution.basketStaker;
            }
        }
        LibGlobalRewards.accrueReservedSwapStakerFee(asset, distribution.staticsStaker);
        if (distribution.creator != 0) {
            address creator = LibProtocolPools.creatorOf(poolId);
            credit(poolId, asset, distribution.creator);
            emit IStaticsProtocolRevenue.CreatorRevenueAccrued(poolId, creator, asset, distribution.creator);
        }
        LibGlobalRewards.accrueReservedTreasuryFee(asset, distribution.treasury);
    }

    function protocolRevenueStorage() internal pure returns (ProtocolRevenueStorage storage rs) {
        bytes32 position = PROTOCOL_REVENUE_STORAGE_POSITION;
        assembly ("memory-safe") {
            rs.slot := position
        }
    }

    function credit(PoolId poolId, address asset, uint256 amount) internal {
        if (amount == 0) return;
        ProtocolRevenueStorage storage rs = protocolRevenueStorage();
        rs.creatorCredit[poolId][asset] += amount;
        rs.totalCreatorCredit[asset] += amount;
    }

    function clear(PoolId poolId, address asset) internal returns (uint256 amount) {
        ProtocolRevenueStorage storage rs = protocolRevenueStorage();
        amount = rs.creatorCredit[poolId][asset];
        if (amount == 0) return 0;
        rs.creatorCredit[poolId][asset] = 0;
        rs.totalCreatorCredit[asset] -= amount;
    }

    function creditOf(PoolId poolId, address asset) internal view returns (uint256 amount) {
        return protocolRevenueStorage().creatorCredit[poolId][asset];
    }

    function totalOf(address asset) internal view returns (uint256 amount) {
        return protocolRevenueStorage().totalCreatorCredit[asset];
    }
}
