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

    struct FeeSettlement {
        uint256 basketId;
        bytes32 sourceAccount;
        IStaticsBasketRewardLedger ledger;
    }

    function feeSettlement(uint256 basketId) internal pure returns (FeeSettlement memory settlement) {
        settlement.basketId = basketId;
        settlement.sourceAccount = LibCustody.basketAccount(basketId);
    }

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

    function allocatePrimaryFee(FeeSettlement memory settlement, address asset, uint256 assetIndex, uint256 grossFee)
        internal
    {
        if (grossFee == 0) return;
        uint256 holderAmount = LibBasketRewardTerms.eligibleFeeShare(
            grossFee, LibBasket.mintRedemptionStakerShareBps(settlement.basketId)
        );
        if (!_tryAllocatePrimaryFee(settlement, asset, assetIndex, holderAmount)) holderAmount = 0;

        uint256 treasuryAmount = grossFee - holderAmount;
        LibCustody.moveReservation(settlement.sourceAccount, LibCustody.feeAccount(), asset, treasuryAmount);
        LibGlobalRewards.accrueReservedTreasuryFee(asset, treasuryAmount);
    }

    function _tryAllocatePrimaryFee(FeeSettlement memory settlement, address asset, uint256 assetIndex, uint256 amount)
        private
        returns (bool)
    {
        if (amount == 0) return false;
        IStaticsBasketRewardLedger ledger = _settlementLedger(settlement);
        if (
            LibRewardPolicy.isRestricted(asset)
                || (LibBasket.basketStorage().impairedAssets[settlement.basketId] & (uint256(1) << assetIndex)) != 0
                || !ledger.canAccrueReserved(asset, amount)
        ) return false;

        _accrueReserved(settlement.basketId, settlement.sourceAccount, asset, amount, ledger);
        return true;
    }

    function tryAllocate(FeeSettlement memory settlement, address asset, uint256 amount) internal returns (bool) {
        if (amount == 0) return false;
        return _tryAllocate(_settlementLedger(settlement), settlement.basketId, settlement.sourceAccount, asset, amount);
    }

    function tryAllocate(uint256 basketId, bytes32 sourceAccount, address asset, uint256 amount)
        internal
        returns (bool)
    {
        if (amount == 0) return false;
        return _tryAllocate(ledgerFor(basketId), basketId, sourceAccount, asset, amount);
    }

    function _tryAllocate(
        IStaticsBasketRewardLedger ledger,
        uint256 basketId,
        bytes32 sourceAccount,
        address asset,
        uint256 amount
    ) private returns (bool) {
        if (!_canAllocate(ledger, basketId, asset, amount)) return false;

        _accrueReserved(basketId, sourceAccount, asset, amount, ledger);
        return true;
    }

    /// @dev Each BasketToken binds its ledger once. Eligibility and capacity are checked per asset.
    function _settlementLedger(FeeSettlement memory settlement)
        private
        view
        returns (IStaticsBasketRewardLedger ledger)
    {
        ledger = settlement.ledger;
        if (address(ledger) == address(0)) {
            ledger = ledgerFor(settlement.basketId);
            settlement.ledger = ledger;
        }
    }

    function _canAllocate(IStaticsBasketRewardLedger ledger, uint256 basketId, address asset, uint256 amount)
        private
        view
        returns (bool)
    {
        return ledger.canAccrueReserved(asset, amount) && canFundSupportedAsset(basketId, asset);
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
