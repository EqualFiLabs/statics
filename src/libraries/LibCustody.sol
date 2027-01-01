// SPDX-License-Identifier: BUSL-1.1
// ============================================================================
//                              STATICS PROTOCOL
//                         Markets that work for you.
//                       https://staticsprotocol.com
//                              EqualFi Labs
// ============================================================================
pragma solidity 0.8.33;

import {IStaticsAggregatedBatchRewards} from "../interfaces/IStaticsAggregatedBatchRewards.sol";
import {IERC20} from "@openzeppelin/contracts/token/ERC20/IERC20.sol";
import {SafeERC20} from "@openzeppelin/contracts/token/ERC20/utils/SafeERC20.sol";
import {LibCurrency} from "./LibCurrency.sol";
import {TransientSlot} from "@openzeppelin/contracts/utils/TransientSlot.sol";
import {LibBasket} from "./LibBasket.sol";

library LibCustody {
    using SafeERC20 for IERC20;
    using TransientSlot for *;

    bytes32 internal constant CUSTODY_STORAGE_POSITION = keccak256("statics.custody.storage.v1");
    bytes32 internal constant FLASH_RESERVATION_DEFICIT_DOMAIN =
        keccak256("statics.custody.flash.reservation.deficit.v1");
    bytes32 internal constant DOLLAR_ACCOUNT = keccak256("statics.custody.account.dollar");
    bytes32 internal constant AGGREGATED_REWARD_ACCOUNT = keccak256("statics.custody.account.aggregated.rewards.v1");
    bytes32 private constant AGGREGATED_RESERVATION_DOMAIN = keccak256("statics.transient.custody.aggregated.v1");
    bytes32 internal constant FEE_ACCOUNT = keccak256("statics.custody.account.fees");
    bytes32 internal constant STAKING_ACCOUNT = keccak256("statics.custody.account.staking");
    bytes32 internal constant GENESIS_REWARD_ACCOUNT = keccak256("statics.custody.account.genesis.rewards");
    bytes32 internal constant GAUGE_RESERVE_ACCOUNT = keccak256("statics.custody.account.gauge.reserve");
    bytes32 internal constant BASKET_ACCOUNT_DOMAIN = keccak256("statics.custody.account.basket");
    bytes32 internal constant BASKET_RECOVERY_ACCOUNT_DOMAIN = keccak256("statics.custody.account.basket.recovery");
    bytes32 internal constant BASKET_HOLDER_REWARD_ACCOUNT_DOMAIN =
        keccak256("statics.custody.account.basket.holder.rewards");
    bytes32 internal constant PROTOCOL_POL_ACCOUNT_DOMAIN = keccak256("statics.custody.account.protocol.pol");

    struct CustodyStorage {
        mapping(address token => uint256 amount) globalReservedByToken;
        mapping(bytes32 account => mapping(address token => uint256 amount)) reservedByAccount;
    }

    event CustodyReserved(bytes32 indexed account, address indexed token, uint256 amount);
    event CustodyReleased(bytes32 indexed account, address indexed token, uint256 amount);

    error InsufficientUnreserved(address token, uint256 requested, uint256 available);
    error InsufficientAccountReservation(bytes32 account, address token, uint256 requested, uint256 available);
    error BalanceDecreasedDuringPull(address token, uint256 beforeBalance, uint256 afterBalance);
    error InvalidTransferReceiver(address receiver);
    error DebitBelowRequested(address token, uint256 spent, uint256 requested);
    error DebitExceedsAuthorization(address token, uint256 spent, uint256 maximum);
    error GlobalReservationShortfall(address token, uint256 reserved, uint256 balance);

    function custodyStorage() internal pure returns (CustodyStorage storage cs) {
        bytes32 position = CUSTODY_STORAGE_POSITION;
        assembly ("memory-safe") {
            cs.slot := position
        }
    }

    function dollarAccount() internal pure returns (bytes32) {
        return DOLLAR_ACCOUNT;
    }

    function basketAccount(uint256 basketId) internal pure returns (bytes32) {
        return keccak256(abi.encode(BASKET_ACCOUNT_DOMAIN, basketId));
    }

    function basketRecoveryAccount(uint256 basketId) internal pure returns (bytes32) {
        return keccak256(abi.encode(BASKET_RECOVERY_ACCOUNT_DOMAIN, basketId));
    }

    function basketHolderRewardAccount(uint256 basketId) internal pure returns (bytes32) {
        return keccak256(abi.encode(BASKET_HOLDER_REWARD_ACCOUNT_DOMAIN, basketId));
    }

    function feeAccount() internal pure returns (bytes32) {
        return FEE_ACCOUNT;
    }

    function stakingAccount() internal pure returns (bytes32) {
        return STAKING_ACCOUNT;
    }

    function genesisRewardAccount() internal pure returns (bytes32) {
        return GENESIS_REWARD_ACCOUNT;
    }

    function gaugeReserveAccount() internal pure returns (bytes32) {
        return GAUGE_RESERVE_ACCOUNT;
    }

    function protocolPolAccount(bytes32 poolId) internal pure returns (bytes32) {
        return keccak256(abi.encode(PROTOCOL_POL_ACCOUNT_DOMAIN, poolId));
    }

    function globalReserved(address token) internal view returns (uint256) {
        return custodyStorage().globalReservedByToken[token];
    }

    function accountReserved(bytes32 account, address token) internal view returns (uint256) {
        return custodyStorage().reservedByAccount[account][token];
    }

    function aggregatedRewardReservation(address token) internal view returns (uint256) {
        return _aggregatedReservation(token);
    }

    function _aggregatedSlot(address token) private pure returns (bytes32 slot) {
        bytes32 domain = AGGREGATED_RESERVATION_DOMAIN;
        assembly ("memory-safe") {
            mstore(0, domain)
            mstore(32, token)
            slot := keccak256(0, 64)
        }
    }

    function _aggregatedReservation(address token) private view returns (uint256 amount) {
        bytes32 slot = _aggregatedSlot(token);
        assembly ("memory-safe") { amount := tload(slot) }
    }

    function _setAggregatedReservation(address token, uint256 amount) private {
        bytes32 slot = _aggregatedSlot(token);
        assembly ("memory-safe") { tstore(slot, amount) }
    }

    /// @dev Temporary reservation remains globally backed until the guarded exact payout.
    function stageRewardReservation(bytes32 source, address token, uint256 amount) internal returns (uint256 prior) {
        CustodyStorage storage cs = custodyStorage();
        uint256 available = cs.reservedByAccount[source][token];
        if (amount > available) revert InsufficientAccountReservation(source, token, amount, available);
        unchecked {
            cs.reservedByAccount[source][token] = available - amount;
        }
        bytes32 slot = _aggregatedSlot(token);
        assembly ("memory-safe") { prior := tload(slot) }
        uint256 combined = prior + amount;
        assembly ("memory-safe") { tstore(slot, combined) }
        emit CustodyReleased(source, token, amount);
    }

    function unreservedBalance(address token) internal view returns (uint256 available) {
        uint256 balance = _reservationBackingBalance(token);
        uint256 reserved = globalReserved(token);
        return balance > reserved ? balance - reserved : 0;
    }

    function reserve(bytes32 account, address token, uint256 amount) internal {
        if (amount == 0) return;
        CustodyStorage storage cs = custodyStorage();
        uint256 balance = _reservationBackingBalance(token);
        uint256 globallyReserved = cs.globalReservedByToken[token];
        uint256 available = balance > globallyReserved ? balance - globallyReserved : 0;
        if (amount > available) revert InsufficientUnreserved(token, amount, available);
        cs.globalReservedByToken[token] = globallyReserved + amount;
        cs.reservedByAccount[account][token] += amount;
        emit CustodyReserved(account, token, amount);
    }

    function release(bytes32 account, address token, uint256 amount) internal {
        if (amount == 0) return;
        CustodyStorage storage cs = custodyStorage();
        uint256 local = cs.reservedByAccount[account][token];
        if (amount > local) revert InsufficientAccountReservation(account, token, amount, local);
        cs.reservedByAccount[account][token] = local - amount;
        cs.globalReservedByToken[token] -= amount;
        emit CustodyReleased(account, token, amount);
    }

    function moveReservation(bytes32 from, bytes32 to, address token, uint256 amount) internal {
        if (amount == 0 || from == to) return;
        CustodyStorage storage cs = custodyStorage();
        uint256 available = cs.reservedByAccount[from][token];
        if (amount > available) revert InsufficientAccountReservation(from, token, amount, available);
        cs.reservedByAccount[from][token] = available - amount;
        cs.reservedByAccount[to][token] += amount;
        emit CustodyReleased(from, token, amount);
        emit CustodyReserved(to, token, amount);
    }

    function pull(address token, address from, uint256 amount) internal returns (uint256 received) {
        uint256 beforeBalance = IERC20(token).balanceOf(address(this));
        LibBasket.authorizeProtocolTransfer(token, from, address(this), amount);
        IERC20(token).safeTransferFrom(from, address(this), amount);
        uint256 afterBalance = IERC20(token).balanceOf(address(this));
        if (afterBalance < beforeBalance) revert BalanceDecreasedDuringPull(token, beforeBalance, afterBalance);
        return afterBalance - beforeBalance;
    }

    /// @dev Measures a flash repayment without changing reservations. The caller must
    ///      restore physical backing before the surrounding atomic flash operation ends.
    function pullFlash(address token, address from, uint256 amount) internal returns (uint256 spent, uint256 received) {
        uint256 senderBefore = IERC20(token).balanceOf(from);
        uint256 receiverBefore = IERC20(token).balanceOf(address(this));
        LibBasket.authorizeProtocolTransfer(token, from, address(this), amount);
        IERC20(token).safeTransferFrom(from, address(this), amount);
        uint256 senderAfter = IERC20(token).balanceOf(from);
        uint256 receiverAfter = IERC20(token).balanceOf(address(this));
        spent = senderBefore > senderAfter ? senderBefore - senderAfter : 0;
        received = receiverAfter > receiverBefore ? receiverAfter - receiverBefore : 0;
    }

    function pullAndReserve(bytes32 account, address token, address from, uint256 amount)
        internal
        returns (uint256 received)
    {
        received = pull(token, from, amount);
        reserve(account, token, received);
    }

    function pushReserved(bytes32 account, address token, address receiver, uint256 amount, uint256 maximumDebit)
        internal
        returns (uint256 spent, uint256 received)
    {
        CustodyStorage storage cs = custodyStorage();
        uint256 local = cs.reservedByAccount[account][token];
        if (maximumDebit > local) {
            revert InsufficientAccountReservation(account, token, maximumDebit, local);
        }

        if (maximumDebit != 0) {
            cs.reservedByAccount[account][token] = local - maximumDebit;
            cs.globalReservedByToken[token] -= maximumDebit;
        }
        (spent, received) = _pushMeasured(token, receiver, amount);
        if (spent > maximumDebit) revert DebitExceedsAuthorization(token, spent, maximumDebit);
        uint256 unusedAuthorization = maximumDebit - spent;
        if (unusedAuthorization != 0) {
            cs.reservedByAccount[account][token] += unusedAuthorization;
            cs.globalReservedByToken[token] += unusedAuthorization;
        }
        if (spent != 0) emit CustodyReleased(account, token, spent);
        _enforceGlobalBacking(token);
    }

    /// @dev Reserved aggregated payouts must be exact on both sides of the transfer.
    function pushReservedExact(bytes32 account, address token, address receiver, uint256 amount) internal {
        if (account != AGGREGATED_REWARD_ACCOUNT) revert InvalidTransferReceiver(receiver);
        uint256 reserved = _aggregatedReservation(token);
        if (reserved != amount) revert InsufficientAccountReservation(account, token, amount, reserved);
        emit CustodyReserved(account, token, amount);
        _setAggregatedReservation(token, 0);
        custodyStorage().globalReservedByToken[token] -= amount;
        emit CustodyReleased(account, token, amount);
        (uint256 spent, uint256 received) = _measurePush(token, receiver, amount);
        if (spent != amount || received != amount) {
            revert IStaticsAggregatedBatchRewards.IncompatibleAggregatedRewardTransfer(token, amount, spent, received);
        }
        _enforceGlobalBacking(token);
    }

    function pushUnreserved(address token, address receiver, uint256 amount, uint256 maximumDebit)
        internal
        returns (uint256 spent, uint256 received)
    {
        uint256 available = unreservedBalance(token);
        if (maximumDebit > available) revert InsufficientUnreserved(token, maximumDebit, available);
        (spent, received) = _pushMeasured(token, receiver, amount);
        if (spent > maximumDebit) revert DebitExceedsAuthorization(token, spent, maximumDebit);
        _enforceGlobalBacking(token);
    }

    /// @dev Measures flash principal without changing or enforcing reservations while
    ///      the transient flash guard keeps the temporary under-backing transaction-local.
    function pushFlash(address token, address receiver, uint256 amount)
        internal
        returns (uint256 spent, uint256 received)
    {
        return _pushMeasured(token, receiver, amount);
    }

    /// @dev Records only the portion of an atomic flash loan that temporarily
    ///      under-backs existing reservations. Loaned unreserved balance never
    ///      becomes reservation capacity during the receiver callback.
    function checkpointFlashReservationDeficit(address token) internal {
        uint256 balance = IERC20(token).balanceOf(address(this));
        uint256 reserved = globalReserved(token);
        if (reserved > balance) {
            _flashReservationDeficitSlot(token).asUint256().tstore(reserved - balance);
        }
    }

    /// @dev Clears the atomic receivable and restores the ordinary physical
    ///      backing invariant before flash-fee accounting continues.
    function clearFlashReservationDeficit(address token) internal {
        _flashReservationDeficitSlot(token).asUint256().tstore(0);
        _enforceGlobalBacking(token);
    }

    function beginUnreservedDebit(address token, uint256 maximumDebit) internal view returns (uint256 beforeBalance) {
        uint256 available = unreservedBalance(token);
        if (maximumDebit > available) revert InsufficientUnreserved(token, maximumDebit, available);
        return LibCurrency.balance(token, address(this));
    }

    function finishUnreservedDebit(address token, uint256 beforeBalance, uint256 maximumDebit)
        internal
        view
        returns (uint256 spent)
    {
        uint256 afterBalance = LibCurrency.balance(token, address(this));
        spent = beforeBalance > afterBalance ? beforeBalance - afterBalance : 0;
        if (spent > maximumDebit) revert DebitExceedsAuthorization(token, spent, maximumDebit);
        _enforceGlobalBacking(token);
    }

    function _pushMeasured(address token, address receiver, uint256 amount)
        private
        returns (uint256 spent, uint256 received)
    {
        (spent, received) = _measurePush(token, receiver, amount);
        if (spent < amount) revert DebitBelowRequested(token, spent, amount);
    }

    function _measurePush(address token, address receiver, uint256 amount)
        private
        returns (uint256 spent, uint256 received)
    {
        if (receiver == address(this)) revert InvalidTransferReceiver(receiver);
        if (token == address(0)) {
            LibCurrency.sendNative(receiver, amount);
            return (amount, amount);
        }
        uint256 senderBefore = IERC20(token).balanceOf(address(this));
        uint256 receiverBefore = IERC20(token).balanceOf(receiver);
        LibBasket.authorizeProtocolTransfer(token, address(this), receiver, amount);
        IERC20(token).safeTransfer(receiver, amount);
        uint256 senderAfter = IERC20(token).balanceOf(address(this));
        uint256 receiverAfter = IERC20(token).balanceOf(receiver);
        // Comparisons prove these measured differences cannot underflow.
        unchecked {
            spent = senderBefore > senderAfter ? senderBefore - senderAfter : 0;
            received = receiverAfter > receiverBefore ? receiverAfter - receiverBefore : 0;
        }
    }

    function _enforceGlobalBacking(address token) private view {
        uint256 reserved = globalReserved(token);
        uint256 balance = _reservationBackingBalance(token);
        if (balance < reserved) revert GlobalReservationShortfall(token, reserved, balance);
    }

    function _reservationBackingBalance(address token) private view returns (uint256) {
        if (token == address(0)) return address(this).balance;
        return IERC20(token).balanceOf(address(this)) + _flashReservationDeficitSlot(token).asUint256().tload();
    }

    function _flashReservationDeficitSlot(address token) private pure returns (bytes32 slot) {
        bytes32 domain = FLASH_RESERVATION_DEFICIT_DOMAIN;
        assembly ("memory-safe") {
            mstore(0, domain)
            mstore(32, and(token, 0xffffffffffffffffffffffffffffffffffffffff))
            slot := keccak256(0, 64)
        }
    }
}
