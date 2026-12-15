// SPDX-License-Identifier: BUSL-1.1
// ============================================================================
//                              STATICS PROTOCOL
//                         Markets that work for you.
//                       https://staticsprotocol.com
//                              EqualFi Labs
// ============================================================================
pragma solidity 0.8.33;

import {IERC721} from "@openzeppelin/contracts/token/ERC721/IERC721.sol";
import {ReentrancyGuard} from "@openzeppelin/contracts/utils/ReentrancyGuard.sol";
import {IStaticsBasketHolderRewards} from "../interfaces/IStaticsBasketHolderRewards.sol";
import {IStaticsBasketRewardLedger} from "../interfaces/IStaticsBasketRewardLedger.sol";
import {LibBasketHolderRewards} from "../libraries/LibBasketHolderRewards.sol";
import {LibGlobalRewards} from "../libraries/LibGlobalRewards.sol";
import {IStaticsBasketRewards} from "../interfaces/IStaticsBasketRewards.sol";
import {LibBasket} from "../libraries/LibBasket.sol";
import {LibBasketRewards} from "../libraries/LibBasketRewards.sol";
import {LibCustody} from "../libraries/LibCustody.sol";
import {LibMorpho} from "../libraries/LibMorpho.sol";
import {LibPosition} from "../position/LibPosition.sol";

contract BasketRewardsFacet is IStaticsBasketRewards, IStaticsBasketHolderRewards, ReentrancyGuard {
    bytes32 private constant HOLDER_PREFERENCE_SLOT = keccak256("statics.storage.basket.holder.reward.preferences");
    uint256 private constant MAX_HOLDER_CLAIM_BATCH = 20;

    struct HolderPreferenceStorage {
        mapping(address account => bool blocked) thirdPartyClaimsBlocked;
    }

    error UnsupportedBasketHolderRewardAsset(uint256 basketId, address asset);
    error BasketHolderRewardFundingUnavailable(uint256 basketId, address asset);
    error EmptyBasketHolderRewardFunding();
    error BasketHolderThirdPartyClaimsDisabled(address account);
    error BasketHolderClaimBatchTooLarge(uint256 size, uint256 maximum);
    error IncompatibleBasketHolderRewardPayout(address asset, uint256 expected, uint256 received);

    error BasketNotFound(uint256 basketId);
    error InvalidReceiver();
    error IncompatibleRewardTransfer(address asset, uint256 expected, uint256 received);
    error NoBasketRewards(uint256 positionId, uint256 basketId);

    function getBasketRewardAssets(uint256 basketId) external view returns (address[] memory assets) {
        return LibBasketRewards.rewardAssets(_basket(basketId));
    }

    function getBasketRewards(uint256 positionId, uint256 basketId)
        external
        view
        returns (address[] memory assets, uint256[] memory amounts)
    {
        IERC721(address(this)).ownerOf(positionId);
        return LibBasketRewards.pending(positionId, basketId, _basket(basketId));
    }

    function claimBasketRewards(uint256 positionId, uint256 basketId, address receiver)
        external
        nonReentrant
        returns (address[] memory assets, uint256[] memory amounts)
    {
        if (receiver == address(0)) revert InvalidReceiver();
        LibPosition.enforceAuthorized(positionId, msg.sender);
        LibMorpho.syncIfInitialized(positionId, msg.sender);
        LibBasket.Basket storage configured = _basket(basketId);
        LibBasketRewards.settle(positionId, basketId, configured);
        assets = LibBasketRewards.rewardAssets(configured);
        uint256 length = assets.length;
        amounts = new uint256[](length);
        uint256 impaired = LibBasket.basketStorage().impairedAssets[basketId];
        bool hasRewards;
        for (uint256 i; i < length; ++i) {
            address asset = assets[i];
            uint256 amount = LibBasketRewards.clearClaim(positionId, basketId, asset);
            if (amount == 0) continue;
            hasRewards = true;
            if (i != 0 && impaired & (1 << (i - 1)) != 0) {
                emit BasketRewardForfeited(positionId, basketId, asset, amount);
                continue;
            }
            (, amounts[i]) = LibCustody.pushReserved(LibCustody.feeAccount(), asset, receiver, amount, amount);
            if (amounts[i] != amount) revert IncompatibleRewardTransfer(asset, amount, amounts[i]);
            emit BasketRewardClaimed(positionId, basketId, asset, receiver, amount);
        }
        if (!hasRewards) revert NoBasketRewards(positionId, basketId);
        LibBasketRewards.deactivateIfEmpty(positionId, basketId);
    }

    function basketRewardState(uint256 basketId, address asset) external view returns (BasketRewardState memory state) {
        LibBasket.Basket storage configured = _basket(basketId);
        if (!LibBasketRewards.isRewardAsset(configured, asset)) {
            revert LibBasketRewards.InvalidBasketRewardAsset(basketId, asset);
        }
        LibBasketRewards.RewardStorage storage rs = LibBasketRewards.rewardStorage();
        LibBasketRewards.RewardBook storage book = rs.books[basketId][asset];
        state = BasketRewardState({
            totalEligibleShares: LibBasketRewards.effectiveEligibleShares(basketId),
            indexRay: book.indexRay,
            indexedReserve: book.indexedAmount,
            crystallizedReserve: book.crystallizedAmount,
            totalClaimable: rs.totalClaimable[basketId][asset]
        });
    }

    function fundBasketHolderRewards(uint256 basketId, address asset, uint256 amount)
        external
        nonReentrant
        returns (uint256 received)
    {
        IStaticsBasketRewardLedger ledger = _holderLedgerForAsset(basketId, asset);
        if (!LibBasketHolderRewards.canFundAsset(ledger, basketId, asset) || ledger.effectiveEligibleShares() == 0) {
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

    function claimBasketHolderReward(uint256 basketId, address asset) external nonReentrant returns (uint256 paid) {
        IStaticsBasketRewardLedger ledger = _holderLedgerForAsset(basketId, asset);
        paid = _payHolderReward(ledger, basketId, asset, msg.sender);
        _routeHolderDust(ledger, basketId, asset);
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
        if (!ledger.isRewardAsset(asset)) revert UnsupportedBasketHolderRewardAsset(basketId, asset);
    }

    function _holderPreferenceStorage() private pure returns (HolderPreferenceStorage storage preferences) {
        bytes32 slot = HOLDER_PREFERENCE_SLOT;
        assembly ("memory-safe") {
            preferences.slot := slot
        }
    }

    function _basket(uint256 basketId) private view returns (LibBasket.Basket storage configured) {
        configured = LibBasket.basketStorage().baskets[basketId];
        if (configured.token == address(0)) revert BasketNotFound(basketId);
    }
}
