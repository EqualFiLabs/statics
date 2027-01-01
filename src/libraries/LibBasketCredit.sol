// SPDX-License-Identifier: BUSL-1.1
pragma solidity 0.8.33;

import {Math} from "@openzeppelin/contracts/utils/math/Math.sol";
import {IStaticsBasketToken} from "../interfaces/IStaticsBasketToken.sol";
import {IStaticsLending} from "../interfaces/IStaticsLending.sol";
import {LibBasket} from "./LibBasket.sol";
import {LibCustody} from "./LibCustody.sol";

library LibBasketCredit {
    error CreditDisabled();
    error InexactCreditDebit(address asset, uint256 required, uint256 spent);
    error InexactCreditTransfer(address asset, uint256 required, uint256 received);
    error InvalidWalletLockChange(uint256 previous, uint256 locked, uint256 burned);
    error CreditImpairmentChanged(uint256 basketId);
    error InsufficientVaultBalance(address asset, uint256 required, uint256 available);

    struct WalletCustody {
        uint256 receivable;
        uint256 reserve;
    }

    /// @dev Smallest share quantity with an integral backing change in every original asset.
    ///      The bundle contains at least one positive amount per basket definition.
    function creditIncrement(uint256[] memory bundleAmounts) internal pure returns (uint256) {
        uint256 divisor = LibBasket.SHARE_SCALE;
        for (uint256 i; i < bundleAmounts.length && divisor != 1; ++i) {
            uint256 remainder = bundleAmounts[i] % divisor;
            while (remainder != 0) {
                (divisor, remainder) = (remainder, divisor % remainder);
            }
        }
        return LibBasket.SHARE_SCALE / divisor;
    }

    /// @dev Raw constituent units released by burning one credit increment.
    function unitsPerIncrement(uint256 bundleAmount, uint256 increment) internal pure returns (uint256) {
        return bundleAmount / (LibBasket.SHARE_SCALE / increment);
    }

    function recoveryCost(uint256 principal, uint16 penaltyBps) internal pure returns (uint256) {
        return principal + Math.mulDiv(principal, penaltyBps, LibBasket.BPS, Math.Rounding.Ceil);
    }

    function requiredBacking(uint256 principal, uint16 ltvBps, uint16 penaltyBps) internal pure returns (uint256) {
        if (principal == 0) return 0;
        if (ltvBps == 0) revert CreditDisabled();
        uint256 coverage = Math.mulDiv(principal, LibBasket.BPS, ltvBps, Math.Rounding.Ceil);
        return Math.max(coverage, recoveryCost(principal, penaltyBps));
    }

    /// @dev Replace one leg's requirement within the wallet's aggregate for the same asset.
    function requiredBackingAfter(
        uint256 walletRequirement,
        uint256 previousPrincipal,
        uint256 principal,
        uint16 ltvBps,
        uint16 penaltyBps
    ) internal pure returns (uint256) {
        return walletRequirement - requiredBacking(previousPrincipal, ltvBps, penaltyBps)
            + requiredBacking(principal, ltvBps, penaltyBps);
    }

    /// @dev Take the maximum of these per-asset values for the wallet's shared lock.
    function lotsRequired(uint256 requirement, uint256 entitlement, uint256 unitsPerLot)
        internal
        pure
        returns (uint256)
    {
        return Math.ceilDiv(positiveDifference(requirement, entitlement), unitsPerLot);
    }

    function creditLockLots(uint256 requirement, uint256 entitlement, uint256 bundleAmount, uint256 increment)
        internal
        pure
        returns (uint256)
    {
        return lotsRequired(requirement, entitlement, unitsPerIncrement(bundleAmount, increment));
    }

    /// @dev Increase in the ceiling of cumulative gross drawn times the fee rate.
    ///      The remainder belongs to one loan leg and survives partial repayment.
    function originationFee(uint256 gross, uint16 rateBps, uint16 priorRemainder)
        internal
        pure
        returns (uint256 fee, uint16 nextRemainder)
    {
        fee = Math.mulDiv(gross, rateBps, LibBasket.BPS);
        uint256 combined = priorRemainder + mulmod(gross, rateBps, LibBasket.BPS);
        if (combined > (priorRemainder == 0 ? 0 : LibBasket.BPS)) ++fee;
        // forge-lint: disable-next-line(unsafe-typecast)
        nextRemainder = uint16(combined % LibBasket.BPS);
    }

    function walletCustody(uint256 principal, uint256 entitlement) internal pure returns (WalletCustody memory book) {
        book.receivable = positiveDifference(principal, entitlement);
        book.reserve = positiveDifference(entitlement, principal);
    }

    /// @dev Reconcile one wallet before combining its cash with other wallets' reserves.
    ///      Incoming payments are reserved to the basket before reconciliation. Proceeds and penalties
    ///      are consumed from the basket reservation afterward. A claim is paid directly from recovery custody.
    function reconcileCustody(
        uint256 basketId,
        address asset,
        WalletCustody memory beforeBook,
        WalletCustody memory afterBook,
        uint256 backingBurned
    ) internal {
        LibBasket.BasketStorage storage bs = LibBasket.basketStorage();
        uint256 vault = bs.vaultBalances[basketId][asset];
        if (afterBook.receivable >= beforeBook.receivable) {
            vault = _subtractVault(asset, vault, afterBook.receivable - beforeBook.receivable);
            vault = _subtractVault(asset, vault, backingBurned);
        } else {
            uint256 receivablePaid = beforeBook.receivable - afterBook.receivable;
            vault = receivablePaid >= backingBurned
                ? vault + (receivablePaid - backingBurned)
                : _subtractVault(asset, vault, backingBurned - receivablePaid);
        }
        bs.vaultBalances[basketId][asset] = vault;

        bytes32 basketAccount = LibCustody.basketAccount(basketId);
        bytes32 recoveryAccount = LibCustody.basketRecoveryAccount(basketId);
        if (afterBook.reserve > beforeBook.reserve) {
            LibCustody.moveReservation(basketAccount, recoveryAccount, asset, afterBook.reserve - beforeBook.reserve);
        } else if (afterBook.reserve < beforeBook.reserve) {
            LibCustody.moveReservation(recoveryAccount, basketAccount, asset, beforeBook.reserve - afterBook.reserve);
        }
    }

    function _subtractVault(address asset, uint256 vault, uint256 removed) private pure returns (uint256) {
        if (removed > vault) revert InsufficientVaultBalance(asset, removed, vault);
        return vault - removed;
    }

    function applyWalletLock(
        uint256 basketId,
        address borrower,
        address token,
        uint256 previous,
        uint256 locked,
        uint256 burned
    ) internal {
        if (locked >= previous) {
            if (burned != 0) revert InvalidWalletLockChange(previous, locked, burned);
            if (locked == previous) return;
            IStaticsBasketToken(token).lockCredit(borrower, locked - previous);
        } else {
            IStaticsBasketToken(token).closeCredit(borrower, previous - locked, burned);
        }
        emit IStaticsLending.WalletCreditLockChanged(basketId, borrower, previous, locked, burned);
    }

    function pullExact(bytes32 account, address asset, address payer, uint256 amount) internal {
        // The measured pull reports both balances and leaves the receipt unreserved.
        (uint256 spent, uint256 received) = LibCustody.pullFlash(asset, payer, amount);
        if (received != amount) revert InexactCreditTransfer(asset, amount, received);
        if (spent != amount) revert InexactCreditDebit(asset, amount, spent);
        LibCustody.reserve(account, asset, amount);
    }

    function pushExact(bytes32 account, address asset, address receiver, uint256 amount) internal {
        (uint256 spent, uint256 received) = LibCustody.pushReserved(account, asset, receiver, amount, amount);
        if (spent != amount) revert InexactCreditDebit(asset, amount, spent);
        if (received != amount) revert InexactCreditTransfer(asset, amount, received);
    }

    function enforceImpairmentUnchanged(uint256 basketId, uint256 previous) internal view {
        if (LibBasket.basketStorage().impairedAssets[basketId] != previous) revert CreditImpairmentChanged(basketId);
    }

    function positiveDifference(uint256 first, uint256 second) internal pure returns (uint256) {
        return first > second ? first - second : 0;
    }
}
