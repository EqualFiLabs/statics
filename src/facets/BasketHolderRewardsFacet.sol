// SPDX-License-Identifier: BUSL-1.1
// ============================================================================
//                              STATICS PROTOCOL
//                         Markets that work for you.
//                       https://staticsprotocol.com
//                              EqualFi Labs
// ============================================================================
pragma solidity 0.8.33;

import {ReentrancyGuard} from "@openzeppelin/contracts/utils/ReentrancyGuard.sol";
import {IStaticsBasketHolderRewards} from "../interfaces/IStaticsBasketHolderRewards.sol";
import {IStaticsBasketRewardLedger} from "../interfaces/IStaticsBasketRewardLedger.sol";
import {LibBasket} from "../libraries/LibBasket.sol";
import {LibBasketHolderRewards} from "../libraries/LibBasketHolderRewards.sol";
import {LibGlobalRewards} from "../libraries/LibGlobalRewards.sol";
import {LibCustody} from "../libraries/LibCustody.sol";

contract BasketHolderRewardsFacet is IStaticsBasketHolderRewards, ReentrancyGuard {
    bytes32 private constant HOLDER_PREFERENCE_SLOT = keccak256("statics.storage.basket.holder.reward.preferences");
    uint256 private constant MAX_HOLDER_CLAIM_BATCH = 20;

    struct HolderPreferenceStorage {
        mapping(address account => bool blocked) thirdPartyClaimsBlocked;
    }

    error UnsupportedBasketHolderRewardAsset(uint256 basketId, address asset);
    error BasketHolderRewardFundingUnavailable(uint256 basketId, address asset);
    error EmptyBasketHolderRewardFunding();
    error InvalidBasketHolderRewardAssetMask(uint32 assetMask);
    error BasketHolderThirdPartyClaimsDisabled(address account);
    error BasketHolderClaimBatchTooLarge(uint256 size, uint256 maximum);
    error IncompatibleBasketHolderRewardPayout(address asset, uint256 expected, uint256 received);

    function fundBasketHolderRewards(uint256 basketId, address asset, uint256 amount)
        external
        nonReentrant
        returns (uint256 received)
    {
        IStaticsBasketRewardLedger ledger = _holderLedgerForAsset(basketId, asset);
        if (!LibBasketHolderRewards.canFundSupportedAsset(basketId, asset) || ledger.effectiveEligibleShares() == 0) {
            revert BasketHolderRewardFundingUnavailable(basketId, asset);
        }
        if (amount == 0) revert EmptyBasketHolderRewardFunding();

        received = LibCustody.pullAndReserve(LibCustody.basketHolderRewardAccount(basketId), asset, msg.sender, amount);
        if (received == 0) revert EmptyBasketHolderRewardFunding();
        ledger.accrueReserved(asset, received);
        _routeHolderDust(ledger, basketId, asset);
        emit BasketHolderRewardsFunded(basketId, asset, msg.sender, received);
    }

    function basketHolderEarned(uint256 basketId, address account, address asset)
        external
        view
        returns (uint256 amount)
    {
        return _holderLedgerForAsset(basketId, asset).earned(account, asset);
    }

    function claimBasketHolderRewards(uint256 basketId, uint32 assetMask)
        external
        nonReentrant
        returns (uint256[] memory paid)
    {
        LibBasket.Basket storage configured = LibBasket.requireBasket(basketId);
        uint256 count = configured.assets.length + 1;
        if (assetMask == 0 || uint256(assetMask) >= 1 << count) {
            revert InvalidBasketHolderRewardAssetMask(assetMask);
        }

        IStaticsBasketRewardLedger ledger = LibBasketHolderRewards.ledgerFor(basketId);
        paid = new uint256[](count);
        for (uint256 i; i < count; ++i) {
            if (uint256(assetMask) & (1 << i) == 0) continue;
            address asset = i == 0 ? configured.token : configured.assets[i - 1];
            _requireRewardAsset(ledger, basketId, asset);
            paid[i] = _payHolderReward(ledger, basketId, asset, msg.sender);
            _routeHolderDust(ledger, basketId, asset);
        }
    }

    function claimBasketHolderRewardFor(uint256 basketId, address account, address asset)
        external
        nonReentrant
        returns (uint256 paid)
    {
        if (!basketHolderThirdPartyClaimsAllowed(account)) {
            revert BasketHolderThirdPartyClaimsDisabled(account);
        }
        IStaticsBasketRewardLedger ledger = _holderLedgerForAsset(basketId, asset);
        paid = _payHolderReward(ledger, basketId, asset, account);
        _routeHolderDust(ledger, basketId, asset);
    }

    function claimForMany(uint256 basketId, address asset, address[] calldata accounts)
        external
        nonReentrant
        returns (uint256 totalPaid)
    {
        uint256 length = accounts.length;
        if (length > MAX_HOLDER_CLAIM_BATCH) revert BasketHolderClaimBatchTooLarge(length, MAX_HOLDER_CLAIM_BATCH);
        IStaticsBasketRewardLedger ledger = _holderLedgerForAsset(basketId, asset);
        for (uint256 i; i < length; ++i) {
            address account = accounts[i];
            if (basketHolderThirdPartyClaimsAllowed(account)) {
                totalPaid += _payHolderReward(ledger, basketId, asset, account);
            }
        }
        _routeHolderDust(ledger, basketId, asset);
    }

    function basketHolderThirdPartyClaimsAllowed(address account) public view returns (bool) {
        return !_holderPreferenceStorage().thirdPartyClaimsBlocked[account];
    }

    function setBasketHolderThirdPartyClaimsAllowed(bool allowed) external {
        _holderPreferenceStorage().thirdPartyClaimsBlocked[msg.sender] = !allowed;
        emit BasketHolderThirdPartyClaimsPreferenceSet(msg.sender, allowed);
    }

    function basketHolderRewardReserve(uint256 basketId, address asset) external view returns (uint256 amount) {
        _holderLedgerForAsset(basketId, asset);
        return LibCustody.accountReserved(LibCustody.basketHolderRewardAccount(basketId), asset);
    }

    function syncBasketHolderRewardDust(uint256 basketId, address asset)
        external
        nonReentrant
        returns (uint256 amount)
    {
        return _routeHolderDust(_holderLedgerForAsset(basketId, asset), basketId, asset);
    }

    function _payHolderReward(IStaticsBasketRewardLedger ledger, uint256 basketId, address asset, address account)
        private
        returns (uint256 amount)
    {
        amount = ledger.takeReward(account, asset);
        if (amount == 0) return 0;

        (, uint256 received) =
            LibCustody.pushReserved(LibCustody.basketHolderRewardAccount(basketId), asset, account, amount, amount);
        if (received != amount) revert IncompatibleBasketHolderRewardPayout(asset, amount, received);
        emit BasketHolderRewardClaimed(basketId, asset, account, amount);
    }

    function _routeHolderDust(IStaticsBasketRewardLedger ledger, uint256 basketId, address asset)
        private
        returns (uint256 amount)
    {
        amount = ledger.takeTreasuryDust(asset);
        if (amount == 0) return 0;

        LibCustody.moveReservation(
            LibCustody.basketHolderRewardAccount(basketId), LibCustody.feeAccount(), asset, amount
        );
        LibGlobalRewards.accrueReservedTreasuryFee(asset, amount);
        emit BasketHolderRewardDustRouted(basketId, asset, amount);
    }

    function _holderLedgerForAsset(uint256 basketId, address asset)
        private
        view
        returns (IStaticsBasketRewardLedger ledger)
    {
        ledger = LibBasketHolderRewards.ledgerFor(basketId);
        _requireRewardAsset(ledger, basketId, asset);
    }

    function _requireRewardAsset(IStaticsBasketRewardLedger ledger, uint256 basketId, address asset) private view {
        if (!ledger.isRewardAsset(asset)) revert UnsupportedBasketHolderRewardAsset(basketId, asset);
    }

    function _holderPreferenceStorage() private pure returns (HolderPreferenceStorage storage preferences) {
        bytes32 slot = HOLDER_PREFERENCE_SLOT;
        assembly ("memory-safe") {
            preferences.slot := slot
        }
    }
}
