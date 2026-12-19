// SPDX-License-Identifier: BUSL-1.1
// ============================================================================
//                              STATICS PROTOCOL
//                         Markets that work for you.
//                       https://staticsprotocol.com
//                              EqualFi Labs
// ============================================================================
pragma solidity 0.8.33;

import {Math} from "@openzeppelin/contracts/utils/math/Math.sol";
import {IStaticsBasketRewardLedger} from "../interfaces/IStaticsBasketRewardLedger.sol";
import {LibBasket} from "../libraries/LibBasket.sol";
import {LibBasketRewardTerms} from "../libraries/LibBasketRewardTerms.sol";
import {LibIndexMath} from "../libraries/LibIndexMath.sol";

/// @notice Per-basket adaptation of the basket staking index and eligibility rules.
/// @dev Checkpoints never call a reward asset or move custody.
contract StaticsBasketRewardLedger is IStaticsBasketRewardLedger {
    uint256 private constant BUCKET_SIZE = LibBasketRewardTerms.BUCKET_SIZE;
    uint8 private constant BUCKET_COUNT = LibBasketRewardTerms.BUCKET_COUNT;

    struct RewardBook {
        uint256 indexRay;
        uint256 indexRemainder;
        uint256 indexedAmount;
        uint256 assignedAmount;
        uint256 dust;
        mapping(uint40 epoch => uint256 indexRay) activationIndex;
    }

    struct WalletReward {
        uint256 checkpoint;
        uint256 unpaid;
        uint96 fraction;
        uint64 period;
    }

    struct Wallet {
        uint256 pending;
        uint256 mature;
        uint40 pendingStart;
        uint40 eligibleAt;
        mapping(address asset => WalletReward reward) rewards;
    }

    address public immutable override protocol;
    address public immutable override poolManager;
    address public immutable override basketToken;
    bytes32 public immutable override rewardTermsHash;

    uint256 private eligibleSupply;
    uint256[25] private pendingBuckets;
    uint40 private lastRolledEpoch;
    uint32 private occupiedBuckets;
    uint64 private period;
    address[] private rewardAssets;
    mapping(address asset => bool supported) public override isRewardAsset;
    mapping(address account => bool excluded) private systemCustody;
    mapping(uint40 epoch => uint40 checkpoint) private activationCheckpoints;
    mapping(address account => Wallet wallet) private wallets;
    mapping(address asset => RewardBook book) private books;

    error UnauthorizedLedgerCaller(address caller);
    error InvalidLedgerConfiguration();
    error UnsupportedRewardAsset(address asset);
    error NoEligibleShares();
    error RewardCapacityExceeded(address asset);
    error WalletBalanceMismatch(address account);

    event RewardIndexed(address indexed asset, uint256 amount, uint256 indexRay);
    event TreasuryDustAssigned(address indexed asset, uint256 amount);

    constructor(
        address protocol_,
        address manager,
        address token,
        address[] memory constituents,
        address[3] memory conversionCustody
    ) {
        if (
            protocol_ == address(0) || manager == address(0) || protocol_ == manager || token == address(0)
                || constituents.length > LibBasket.MAX_ASSETS
        ) revert InvalidLedgerConfiguration();
        protocol = protocol_;
        poolManager = manager;
        basketToken = token;
        rewardTermsHash = LibBasketRewardTerms.commitment(protocol_, manager, constituents, conversionCustody);
        for (uint256 i; i < conversionCustody.length; ++i) {
            address account = conversionCustody[i];
            if (account != address(0)) systemCustody[account] = true;
        }
        _addRewardAsset(token);
        for (uint256 i; i < constituents.length; ++i) {
            _addRewardAsset(constituents[i]);
        }
        lastRolledEpoch = uint40(block.timestamp / BUCKET_SIZE);
    }

    modifier onlyProtocol() {
        if (msg.sender != protocol) revert UnauthorizedLedgerCaller(msg.sender);
        _;
    }

    function isExcluded(address account) public view override returns (bool) {
        return account == address(0) || account == protocol || account == poolManager || account == basketToken
            || account == address(this) || systemCustody[account];
    }

    function effectiveEligibleShares() public view override returns (uint256 supply) {
        supply = eligibleSupply;
        uint32 occupied = occupiedBuckets;
        uint40 last = lastRolledEpoch;
        uint256 elapsed = _elapsed(last);
        for (uint256 i = 1; i <= elapsed && occupied != 0; ++i) {
            uint8 bucket = _bucket(last + uint40(i));
            uint32 mask = uint32(1) << bucket;
            if (occupied & mask != 0) {
                supply += pendingBuckets[bucket];
                occupied &= ~mask;
            }
        }
    }

    function canAccrueReserved(address asset, uint256 amount) external view override returns (bool) {
        if (!isRewardAsset[asset]) return false;
        uint256 supply = effectiveEligibleShares();
        if (supply == 0) return false;
        return _hasCapacity(books[asset], supply, amount, supply != eligibleSupply);
    }

    function walletEligibility(address account)
        external
        view
        override
        returns (uint256 eligible, uint256 pending, uint40 pendingStart, uint40 eligibleAt)
    {
        Wallet storage wallet = wallets[account];
        if (wallet.eligibleAt <= block.timestamp) return (wallet.mature + wallet.pending, 0, 0, 0);
        return (wallet.mature, wallet.pending, wallet.pendingStart, wallet.eligibleAt);
    }

    function earned(address account, address asset) external view override returns (uint256) {
        _requireRewardAsset(asset);
        Wallet storage wallet = wallets[account];
        WalletReward storage reward = wallet.rewards[asset];
        uint40 checkpoint = activationCheckpoints[uint40(wallet.eligibleAt / BUCKET_SIZE)];
        (uint256 added,) = _unsettled(wallet, books[asset], reward, checkpoint);
        return reward.unpaid + added;
    }

    function treasuryDust(address asset) external view override returns (uint256) {
        return books[asset].dust;
    }

    function rewardIndexState(address asset)
        external
        view
        returns (uint256 indexRay, uint256 remainder, uint256 indexedAmount, uint256 assignedAmount)
    {
        _requireRewardAsset(asset);
        RewardBook storage book = books[asset];
        return (book.indexRay, book.indexRemainder, book.indexedAmount, book.assignedAmount);
    }

    function onBalanceChange(address from, address to, uint256 amount, uint256 fromBalance, uint256 toBalance)
        external
        override
    {
        if (msg.sender != basketToken) revert UnauthorizedLedgerCaller(msg.sender);
        if (amount == 0 || from == to) return;
        bool fromIncluded = !isExcluded(from);
        bool toIncluded = !isExcluded(to);
        if (!fromIncluded && !toIncluded) return;

        bool flushedRemainders = _rollMaturities();
        if (fromIncluded) _debit(from, amount, fromBalance, flushedRemainders);
        if (toIncluded) _credit(to, amount, toBalance);
    }

    /// @notice Index funds the Diamond has received and reserved for this basket and asset.
    function accrueReserved(address asset, uint256 amount) external override onlyProtocol {
        _requireRewardAsset(asset);
        _rollMaturities();
        uint256 supply = eligibleSupply;
        if (supply == 0) revert NoEligibleShares();
        if (amount == 0) return;
        RewardBook storage book = books[asset];
        if (!_hasCapacity(book, supply, amount, false)) revert RewardCapacityExceeded(asset);
        (uint256 increase, uint256 residue) = LibIndexMath.indexDelta(amount, supply, book.indexRemainder);
        book.indexRay += increase;
        book.indexRemainder = residue;
        book.indexedAmount += amount;
        emit RewardIndexed(asset, amount, book.indexRay);
    }

    /// @notice Debit credit before the Diamond attempts the corresponding atomic payout.
    function takeReward(address account, address asset) external override onlyProtocol returns (uint256 amount) {
        _requireRewardAsset(asset);
        _rollMaturities();
        Wallet storage wallet = wallets[account];
        if (!_synchronize(wallet) && wallet.mature != 0) _settleAsset(wallet, asset, 0);
        WalletReward storage reward = wallet.rewards[asset];
        amount = reward.unpaid;
        if (amount != 0) reward.unpaid = 0;
    }

    /// @notice Debit only dust already assigned to treasury, leaving earned credit payable.
    function takeTreasuryDust(address asset) external override onlyProtocol returns (uint256 amount) {
        _requireRewardAsset(asset);
        _rollMaturities();
        RewardBook storage book = books[asset];
        amount = book.dust;
        if (amount != 0) book.dust = 0;
    }

    function _addRewardAsset(address asset) private {
        if (asset == address(0) || isRewardAsset[asset]) revert InvalidLedgerConfiguration();
        isRewardAsset[asset] = true;
        rewardAssets.push(asset);
    }

    function _hasCapacity(RewardBook storage book, uint256 supply, uint256 amount, bool flush)
        private
        view
        returns (bool)
    {
        uint256 remainder = book.indexRemainder;
        uint256 indexedAmount = book.indexedAmount;
        if (flush) {
            indexedAmount -= remainder / LibIndexMath.RAY;
            remainder = 0;
        }
        if (amount > type(uint256).max - indexedAmount) return false;

        // floor(numerator / supply) fits indexRoom exactly when numerator <= indexRoom * supply + supply - 1.
        return _indexFits(amount, remainder, supply, type(uint256).max - book.indexRay);
    }

    function _indexFits(uint256 amount, uint256 remainder, uint256 supply, uint256 indexRoom)
        private
        pure
        returns (bool)
    {
        (uint256 numeratorHigh, uint256 numerator) = Math.mul512(amount, LibIndexMath.RAY);
        (uint256 carry, uint256 low) = Math.add512(numerator, remainder);
        numeratorHigh += carry;

        (uint256 limitHigh, uint256 limit) = Math.mul512(indexRoom, supply);
        (carry, limit) = Math.add512(limit, supply - 1);
        limitHigh += carry;

        return numeratorHigh < limitHigh || (numeratorHigh == limitHigh && low <= limit);
    }

    function _requireRewardAsset(address asset) private view {
        if (!isRewardAsset[asset]) revert UnsupportedRewardAsset(asset);
    }

    function _debit(address account, uint256 amount, uint256 balanceBefore, bool flushedRemainders) private {
        Wallet storage wallet = wallets[account];
        if (wallet.mature + wallet.pending != balanceBefore || amount > balanceBefore) {
            revert WalletBalanceMismatch(account);
        }
        bool synchronized = _synchronize(wallet);
        uint256 pendingDebit = Math.min(wallet.pending, amount);
        if (pendingDebit != 0) {
            _removePending(wallet.eligibleAt, pendingDebit);
            wallet.pending -= pendingDebit;
            if (wallet.pending == 0) _clearPending(wallet);
        }

        uint256 matureDebit = amount - pendingDebit;
        if (matureDebit == 0) return;
        if (!synchronized) _settleAll(wallet, 0);
        if (!flushedRemainders) _flushRemainders(0);
        wallet.mature -= matureDebit;
        eligibleSupply -= matureDebit;
        if (eligibleSupply == 0) _reconcileEmptySupply();
    }

    function _credit(address account, uint256 amount, uint256 balanceBefore) private {
        Wallet storage wallet = wallets[account];
        if (wallet.mature + wallet.pending != balanceBefore) revert WalletBalanceMismatch(account);
        _synchronize(wallet);

        uint256 priorPending = wallet.pending;
        uint256 pendingStart =
            LibBasketRewardTerms.weightedPendingStart(block.timestamp, priorPending, wallet.pendingStart, amount);
        uint40 eligibleAt = LibBasketRewardTerms.maturityTime(pendingStart);
        if (priorPending != 0 && eligibleAt != wallet.eligibleAt) {
            _removePending(wallet.eligibleAt, priorPending);
            _addPending(eligibleAt, priorPending + amount);
        } else {
            _addPending(eligibleAt, amount);
        }
        wallet.pending = priorPending + amount;
        wallet.pendingStart = uint40(pendingStart);
        wallet.eligibleAt = eligibleAt;
    }

    function _clearPending(Wallet storage wallet) private {
        wallet.pendingStart = 0;
        wallet.eligibleAt = 0;
    }

    function _synchronize(Wallet storage wallet) private returns (bool) {
        uint256 pending = wallet.pending;
        if (pending == 0 || wallet.eligibleAt > block.timestamp) return false;
        uint40 checkpoint = activationCheckpoints[uint40(wallet.eligibleAt / BUCKET_SIZE)];
        _settleAll(wallet, checkpoint);
        wallet.mature += pending;
        wallet.pending = 0;
        _clearPending(wallet);
        return true;
    }

    function _settleAll(Wallet storage wallet, uint40 activation) private {
        uint256 length = rewardAssets.length;
        for (uint256 i; i < length; ++i) {
            _settleAsset(wallet, rewardAssets[i], activation);
        }
    }

    function _settleAsset(Wallet storage wallet, address asset, uint40 activation) private {
        RewardBook storage book = books[asset];
        WalletReward storage reward = wallet.rewards[asset];
        (uint256 added, uint256 fraction) = _unsettled(wallet, book, reward, activation);
        uint256 index = book.indexRay;
        if (reward.checkpoint != index) reward.checkpoint = index;
        if (reward.fraction != fraction || (fraction != 0 && reward.period != period)) {
            reward.fraction = uint96(fraction);
            reward.period = period;
        }
        if (added == 0) return;
        reward.unpaid += added;
        book.assignedAmount += added;
    }

    function _unsettled(Wallet storage wallet, RewardBook storage book, WalletReward storage reward, uint40 activation)
        private
        view
        returns (uint256 added, uint256 fraction)
    {
        if (reward.period == period) fraction = reward.fraction;
        uint256 index = book.indexRay;
        if (wallet.mature != 0 && index != reward.checkpoint) {
            (added, fraction) =
                LibIndexMath.indexDeltaAtScale(wallet.mature, LibIndexMath.RAY, fraction, index - reward.checkpoint);
        }
        if (activation == 0) return (added, fraction);
        uint256 startIndex = book.activationIndex[activation];
        if (index != startIndex) {
            uint256 pendingReward;
            (pendingReward, fraction) =
                LibIndexMath.indexDeltaAtScale(wallet.pending, LibIndexMath.RAY, fraction, index - startIndex);
            added += pendingReward;
        }
    }

    function _rollMaturities() private returns (bool) {
        uint40 last = lastRolledEpoch;
        uint256 elapsed = _elapsed(last);
        if (elapsed == 0) return false;
        lastRolledEpoch = uint40(block.timestamp / BUCKET_SIZE);
        uint32 occupied = occupiedBuckets;
        if (occupied == 0) return false;

        uint40 checkpoint;
        uint256 activated;
        for (uint256 i = 1; i <= elapsed && occupied != 0; ++i) {
            uint40 epoch = last + uint40(i);
            uint8 bucket = _bucket(epoch);
            uint32 mask = uint32(1) << bucket;
            if (occupied & mask == 0) continue;
            // No funding occurs between these cohorts, so one snapshot suffices for the roll.
            if (checkpoint == 0) {
                checkpoint = epoch;
                _flushRemainders(checkpoint);
            }
            activationCheckpoints[epoch] = checkpoint;
            activated += pendingBuckets[bucket];
            pendingBuckets[bucket] = 0;
            occupied &= ~mask;
        }
        if (activated != 0) {
            eligibleSupply += activated;
            occupiedBuckets = occupied;
        }
        return checkpoint != 0;
    }

    /// @dev A nonzero checkpoint also snapshots the index for the cohorts being activated.
    function _flushRemainders(uint40 checkpoint) private {
        uint256 length = rewardAssets.length;
        for (uint256 i; i < length; ++i) {
            address asset = rewardAssets[i];
            RewardBook storage book = books[asset];
            uint256 residue = book.indexRemainder;
            if (residue != 0) {
                book.indexRemainder = 0;
                uint256 dust = residue / LibIndexMath.RAY;
                book.indexedAmount -= dust;
                _assignDust(book, asset, dust);
            }
            if (checkpoint != 0) {
                uint256 index = book.indexRay;
                if (index != 0) book.activationIndex[checkpoint] = index;
            }
        }
    }

    function _reconcileEmptySupply() private {
        uint256 length = rewardAssets.length;
        for (uint256 i; i < length; ++i) {
            address asset = rewardAssets[i];
            RewardBook storage book = books[asset];
            uint256 indexedAmount = book.indexedAmount;
            if (indexedAmount == 0) continue;
            _assignDust(book, asset, indexedAmount - book.assignedAmount);
            book.indexedAmount = 0;
            book.assignedAmount = 0;
        }
        // Keep whole credits payable. Fractions from a closed period already belong to its dust.
        ++period;
    }

    function _assignDust(RewardBook storage book, address asset, uint256 amount) private {
        if (amount == 0) return;
        book.dust += amount;
        emit TreasuryDustAssigned(asset, amount);
    }

    function _elapsed(uint40 last) private view returns (uint256) {
        return Math.min(block.timestamp / BUCKET_SIZE - uint256(last), BUCKET_COUNT);
    }

    function _bucket(uint40 epoch) private pure returns (uint8) {
        return uint8(epoch % BUCKET_COUNT);
    }

    function _addPending(uint40 eligibleAt, uint256 amount) private {
        uint8 bucket = _bucket(uint40(eligibleAt / BUCKET_SIZE));
        if (pendingBuckets[bucket] == 0) occupiedBuckets |= uint32(1) << bucket;
        pendingBuckets[bucket] += amount;
    }

    function _removePending(uint40 eligibleAt, uint256 amount) private {
        uint8 bucket = _bucket(uint40(eligibleAt / BUCKET_SIZE));
        uint256 remaining = pendingBuckets[bucket] - amount;
        pendingBuckets[bucket] = remaining;
        if (remaining == 0) occupiedBuckets &= ~(uint32(1) << bucket);
    }
}
