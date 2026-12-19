// SPDX-License-Identifier: BUSL-1.1
// ============================================================================
//                              STATICS PROTOCOL
//                         Markets that work for you.
//                       https://staticsprotocol.com
//                              EqualFi Labs
// ============================================================================
pragma solidity 0.8.33;

import {IStaticsBasketRewardLedger} from "../interfaces/IStaticsBasketRewardLedger.sol";
import {IStaticsBasketToken} from "../interfaces/IStaticsBasketToken.sol";
import {LibBasket} from "./LibBasket.sol";
import {LibBasketRewardTerms} from "./LibBasketRewardTerms.sol";
import {LibCustody} from "./LibCustody.sol";
import {LibGlobalRewards} from "./LibGlobalRewards.sol";
import {LibRewardPolicy} from "./LibRewardPolicy.sol";

/// @dev The ledger owns eligibility and index accounting. The Diamond owns every cash reservation.
library LibBasketHolderRewards {
    error BasketHolderRewardLedgerMissing(uint256 basketId);

    function ledgerFor(uint256 basketId) internal view returns (IStaticsBasketRewardLedger ledger) {
        address token = LibBasket.requireBasket(basketId).token;
        ledger = IStaticsBasketToken(token).rewardLedger();
        if (address(ledger) == address(0)) revert BasketHolderRewardLedgerMissing(basketId);
    }

    function isImpaired(uint256 basketId, address asset) internal view returns (bool) {
        LibBasket.BasketStorage storage baskets = LibBasket.basketStorage();
        uint256 impaired = baskets.impairedAssets[basketId];
        if (impaired == 0) return false;
        LibBasket.Basket storage configured = baskets.baskets[basketId];
        if (asset == configured.token) return false;
        return impaired & (uint256(1) << LibBasket.assetIndex(configured, basketId, asset)) != 0;
    }

    function canFundSupportedAsset(uint256 basketId, address asset) internal view returns (bool) {
        return !LibRewardPolicy.isRestricted(asset) && !isImpaired(basketId, asset);
    }

    function canAllocate(uint256 basketId, address asset, uint256 amount) internal view returns (bool) {
        return _canAllocate(ledgerFor(basketId), basketId, asset, amount);
    }

    function allocatePrimaryFee(uint256 basketId, uint256 assetIndex, uint256 grossFee) internal {
        if (grossFee == 0) return;
        address asset = LibBasket.basketStorage().baskets[basketId].assets[assetIndex];
        bytes32 sourceAccount = LibCustody.basketAccount(basketId);
        uint256 holderAmount =
            LibBasketRewardTerms.eligibleFeeShare(grossFee, LibBasket.mintRedemptionStakerShareBps(basketId));
        if (!_tryAllocatePrimaryFee(basketId, sourceAccount, asset, assetIndex, holderAmount)) holderAmount = 0;

        uint256 treasuryAmount = grossFee - holderAmount;
        LibCustody.moveReservation(sourceAccount, LibCustody.feeAccount(), asset, treasuryAmount);
        LibGlobalRewards.accrueReservedTreasuryFee(asset, treasuryAmount);
    }

    function _tryAllocatePrimaryFee(
        uint256 basketId,
        bytes32 sourceAccount,
        address asset,
        uint256 assetIndex,
        uint256 amount
    ) private returns (bool) {
        if (amount == 0) return false;
        IStaticsBasketRewardLedger ledger = ledgerFor(basketId);
        if (
            LibRewardPolicy.isRestricted(asset)
                || (LibBasket.basketStorage().impairedAssets[basketId] & (uint256(1) << assetIndex)) != 0
                || !ledger.canAccrueReserved(asset, amount)
        ) return false;

        _accrueReserved(basketId, sourceAccount, asset, amount, ledger);
        return true;
    }

    function tryAllocate(uint256 basketId, bytes32 sourceAccount, address asset, uint256 amount)
        internal
        returns (bool)
    {
        if (amount == 0) return false;
        IStaticsBasketRewardLedger ledger = ledgerFor(basketId);
        if (!_canAllocate(ledger, basketId, asset, amount)) return false;

        _accrueReserved(basketId, sourceAccount, asset, amount, ledger);
        return true;
    }

    function _canAllocate(IStaticsBasketRewardLedger ledger, uint256 basketId, address asset, uint256 amount)
        private
        view
        returns (bool)
    {
        return ledger.isRewardAsset(asset) && canFundSupportedAsset(basketId, asset)
            && ledger.canAccrueReserved(asset, amount);
    }

    function _accrueReserved(
        uint256 basketId,
        bytes32 sourceAccount,
        address asset,
        uint256 amount,
        IStaticsBasketRewardLedger ledger
    ) private {
        LibCustody.moveReservation(sourceAccount, LibCustody.basketHolderRewardAccount(basketId), asset, amount);
        ledger.accrueReserved(asset, amount);
    }
}
