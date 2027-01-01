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

    function nominalHolderAmount(uint256 grossFee, uint16 basketHolderShareBps, uint16 staticsStakerShareBps)
        internal
        pure
        returns (uint256)
    {
        _validateAllocation(basketHolderShareBps, staticsStakerShareBps);
        return LibBasketRewardTerms.eligibleFeeShare(grossFee, basketHolderShareBps);
    }

    /// @dev The nominal amount comes from the validated allocation passed to nominalHolderAmount.
    function split(
        uint256 grossFee,
        uint256 nominalHolder,
        uint16 staticsStakerShareBps,
        bool basketHoldersAvailable,
        bool staticsStakersAvailable
    ) internal pure returns (uint256 basketHolderAmount, uint256 staticsStakerAmount, uint256 treasuryAmount) {
        if (basketHoldersAvailable) basketHolderAmount = nominalHolder;
        if (staticsStakersAvailable) {
            staticsStakerAmount = LibBasketRewardTerms.eligibleFeeShare(grossFee, staticsStakerShareBps);
        }
        treasuryAmount = grossFee - basketHolderAmount - staticsStakerAmount;
    }

    /// @dev The caller supplies the constituent index and reserves grossFee in the basket's custody account.
    function accrue(
        LibBasketHolderRewards.FeeSettlement memory settlement,
        uint256 loanId,
        address asset,
        uint256 assetIndex,
        IStaticsLending.BasketCreditFeeKind kind,
        uint256 grossFee
    ) internal {
        if (grossFee == 0) return;
        (uint16 holderBps, uint16 staticsBps) = allocation();
        uint256 nominalHolder = nominalHolderAmount(grossFee, holderBps, staticsBps);
        bool holdersAvailable =
            LibBasketHolderRewards.tryAllocateConstituent(settlement, asset, assetIndex, nominalHolder);
        bool stakersAvailable = staticsBps != 0 && !LibRewardPolicy.isRestricted(asset)
            && LibGlobalRewards.effectiveEligibleWeight(LibGlobalRewards.rewardStorage().books[asset]) != 0;
        (uint256 holderAmount, uint256 staticsAmount, uint256 treasuryAmount) =
            split(grossFee, nominalHolder, staticsBps, holdersAvailable, stakersAvailable);

        LibCustody.moveReservation(
            settlement.sourceAccount, LibCustody.feeAccount(), asset, staticsAmount + treasuryAmount
        );
        LibGlobalRewards.accrueReservedSwapStakerFee(asset, staticsAmount);
        LibGlobalRewards.accrueReservedTreasuryFee(asset, treasuryAmount);
        emit IStaticsLending.BasketCreditFeeDistributed(
            loanId, settlement.basketId, asset, kind, grossFee, holderAmount, staticsAmount, treasuryAmount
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
