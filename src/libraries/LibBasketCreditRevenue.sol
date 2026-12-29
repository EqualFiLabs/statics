// SPDX-License-Identifier: BUSL-1.1
pragma solidity 0.8.33;

import {IStaticsLending} from "../interfaces/IStaticsLending.sol";
import {LibBasket} from "./LibBasket.sol";
import {LibBasketHolderRewards} from "./LibBasketHolderRewards.sol";
import {LibBasketRewardTerms} from "./LibBasketRewardTerms.sol";
import {LibCustody} from "./LibCustody.sol";
import {LibGlobalRewards} from "./LibGlobalRewards.sol";
import {LibRewardPolicy} from "./LibRewardPolicy.sol";

library LibBasketCreditRevenue {
    bytes32 private constant STORAGE_POSITION = keccak256("statics.storage.basket.credit.revenue.v1");
    uint16 private constant DEFAULT_BASKET_HOLDER_SHARE_BPS = 4_500;
    uint16 private constant DEFAULT_STATICS_STAKER_SHARE_BPS = 4_500;

    struct Allocation {
        uint16 basketHolderShareBps;
        uint16 staticsStakerShareBps;
        bool configured;
    }

    error InvalidBasketCreditFeeAllocation(uint16 basketHolderShareBps, uint16 staticsStakerShareBps);

    function allocation() internal view returns (uint16 basketHolderShareBps, uint16 staticsStakerShareBps) {
        Allocation storage config = _allocationStorage();
        if (!config.configured) return (DEFAULT_BASKET_HOLDER_SHARE_BPS, DEFAULT_STATICS_STAKER_SHARE_BPS);
        return (config.basketHolderShareBps, config.staticsStakerShareBps);
    }

    function setAllocation(uint16 basketHolderShareBps, uint16 staticsStakerShareBps) internal {
        _validateAllocation(basketHolderShareBps, staticsStakerShareBps);
        (uint16 previousBasketHolderShareBps, uint16 previousStaticsStakerShareBps) = allocation();
        Allocation storage config = _allocationStorage();
        config.basketHolderShareBps = basketHolderShareBps;
        config.staticsStakerShareBps = staticsStakerShareBps;
        config.configured = true;
        emit IStaticsLending.BasketCreditFeeAllocationSet(
            previousBasketHolderShareBps, previousStaticsStakerShareBps, basketHolderShareBps, staticsStakerShareBps
        );
    }

    function split(
        uint256 grossFee,
        uint16 basketHolderShareBps,
        uint16 staticsStakerShareBps,
        bool basketHoldersAvailable,
        bool staticsStakersAvailable
    ) internal pure returns (uint256 basketHolderAmount, uint256 staticsStakerAmount, uint256 treasuryAmount) {
        _validateAllocation(basketHolderShareBps, staticsStakerShareBps);
        if (basketHoldersAvailable) {
            basketHolderAmount = LibBasketRewardTerms.eligibleFeeShare(grossFee, basketHolderShareBps);
        }
        if (staticsStakersAvailable) {
            staticsStakerAmount = LibBasketRewardTerms.eligibleFeeShare(grossFee, staticsStakerShareBps);
        }
        treasuryAmount = grossFee - basketHolderAmount - staticsStakerAmount;
    }

    /// @dev The caller reserves grossFee in the basket's custody account before allocation.
    function accrue(
        uint256 loanId,
        uint256 basketId,
        address asset,
        IStaticsLending.BasketCreditFeeKind kind,
        uint256 grossFee
    ) internal {
        if (grossFee == 0) return;
        (uint16 holderBps, uint16 staticsBps) = allocation();
        bytes32 account = LibCustody.basketAccount(basketId);
        uint256 nominalHolderAmount = LibBasketRewardTerms.eligibleFeeShare(grossFee, holderBps);
        bool holdersAvailable = LibBasketHolderRewards.tryAllocate(basketId, account, asset, nominalHolderAmount);
        bool stakersAvailable = staticsBps != 0 && !LibRewardPolicy.isRestricted(asset)
            && LibGlobalRewards.effectiveEligibleWeight(LibGlobalRewards.rewardStorage().books[asset]) != 0;
        (uint256 holderAmount, uint256 staticsAmount, uint256 treasuryAmount) =
            split(grossFee, holderBps, staticsBps, holdersAvailable, stakersAvailable);

        LibCustody.moveReservation(account, LibCustody.feeAccount(), asset, staticsAmount + treasuryAmount);
        LibGlobalRewards.accrueReservedSwapStakerFee(asset, staticsAmount);
        LibGlobalRewards.accrueReservedTreasuryFee(asset, treasuryAmount);
        emit IStaticsLending.BasketCreditFeeDistributed(
            loanId, basketId, asset, kind, grossFee, holderAmount, staticsAmount, treasuryAmount
        );
    }

    function _validateAllocation(uint16 basketHolderShareBps, uint16 staticsStakerShareBps) private pure {
        if (uint256(basketHolderShareBps) + staticsStakerShareBps > LibBasket.BPS) {
            revert InvalidBasketCreditFeeAllocation(basketHolderShareBps, staticsStakerShareBps);
        }
    }

    function _allocationStorage() private pure returns (Allocation storage config) {
        bytes32 slot = STORAGE_POSITION;
        assembly ("memory-safe") {
            config.slot := slot
        }
    }
}
