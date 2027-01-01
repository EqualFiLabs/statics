// SPDX-License-Identifier: BUSL-1.1
pragma solidity 0.8.33;

import {Math} from "@openzeppelin/contracts/utils/math/Math.sol";
import {IStaticsBasketErrors} from "../interfaces/IStaticsBasketErrors.sol";
import {IStaticsLending} from "../interfaces/IStaticsLending.sol";
import {IStaticsBasketToken} from "../interfaces/IStaticsBasketToken.sol";
import {LibBasket} from "./LibBasket.sol";
import {LibBasketCredit} from "./LibBasketCredit.sol";
import {LibBasketCreditQuote} from "./LibBasketCreditQuote.sol";
import {LibBasketCreditRevenue} from "./LibBasketCreditRevenue.sol";
import {LibBasketHolderRewards} from "./LibBasketHolderRewards.sol";
import {LibCustody} from "./LibCustody.sol";
import {LibGovernance} from "./LibGovernance.sol";
import {LibLending} from "./LibLending.sol";
import {LibPackedAmounts} from "./LibPackedAmounts.sol";

/// @notice Shared loan accounting for direct and exactly delivered conversion payments.
library LibLoanSettlement {
    error UnauthorizedBorrower(uint256 loanId, address caller);
    error LoanExpired(uint256 loanId, uint40 maturity);
    error InvalidLoanPaymentLength(uint256 expected, uint256 actual);
    error InexactLoanPayment(address asset, uint256 required, uint256 received);

    error EmptyLoanPayment();
    error LoanHasHealthyPrincipal(uint256 loanId);
    error ZeroReleasedBackingClaim();
    error InsufficientReleasedBacking(address asset, uint256 required, uint256 available);
    error LoanPaymentExceedsPrincipal(address asset, uint256 amount, uint256 principal);

    function validateRepayment(uint256 loanId, bytes calldata packedAmounts) internal view returns (uint256[] memory) {
        LibLending.Loan storage current = LibLending.requireLoan(loanId);
        LibBasket.Basket storage configured = LibBasket.requireBasket(current.basketId);
        uint256[] memory amounts = LibPackedAmounts.decode(packedAmounts, configured.assets.length);
        _validatePrincipalAmounts(loanId, current.basketId, configured.assets, amounts);
        return amounts;
    }

    function repay(uint256 loanId, address payer, bytes calldata packedAmounts) internal {
        LibLending.Loan memory current = LibLending.requireLoan(loanId);
        LibBasket.Basket storage configured = LibBasket.requireBasket(current.basketId);
        uint256[] memory amounts = LibPackedAmounts.decode(packedAmounts, configured.assets.length);
        _repay(loanId, payer, current, configured, amounts, false);
    }

    function repayRetained(uint256 loanId, address payer, uint256[] memory amounts) internal {
        LibLending.Loan memory current = LibLending.requireLoan(loanId);
        _repay(loanId, payer, current, LibBasket.requireBasket(current.basketId), amounts, true);
    }

    function _repay(
        uint256 loanId,
        address payer,
        LibLending.Loan memory current,
        LibBasket.Basket storage configured,
        uint256[] memory amounts,
        bool retained
    ) private {
        uint256 mask = _validatePrincipalAmounts(loanId, current.basketId, configured.assets, amounts);
        bytes32 account = LibCustody.basketAccount(current.basketId);
        for (uint256 i; i < amounts.length; ++i) {
            if (amounts[i] != 0) _collectPayment(account, configured.assets[i], payer, amounts[i], retained);
        }
        LibBasketCredit.enforceImpairmentUnchanged(current.basketId, mask);

        LibLending.LendingStorage storage ls = LibLending.lendingStorage();
        for (uint256 i; i < amounts.length; ++i) {
            if (amounts[i] == 0) continue;
            address asset = configured.assets[i];
            uint256 principal = ls.principals[loanId][asset] - amounts[i];
            LibLending.WalletAsset storage wallet = ls.walletAssets[current.basketId][current.borrower][asset];
            settlePrincipal(loanId, current, wallet, asset, principal, wallet.entitlement, 0);
        }
        refreshWalletLock(current.basketId, current.borrower, configured);
        emit IStaticsLending.LoanRepaid(loanId, current.borrower, current.basketId, payer);
        closeSettledLoan(loanId, current, configured.assets);
    }

    function offset(uint256 loanId, address borrower, bytes calldata packedAmounts) internal {
        LibLending.Loan memory current = LibLending.requireLoan(loanId);
        if (borrower != current.borrower) revert UnauthorizedBorrower(loanId, borrower);
        LibBasket.Basket storage configured = LibBasket.requireBasket(current.basketId);
        uint256[] memory amounts = LibPackedAmounts.decode(packedAmounts, configured.assets.length);
        _validatePrincipalAmounts(loanId, current.basketId, configured.assets, amounts);
        for (uint256 i; i < amounts.length; ++i) {
            if (amounts[i] != 0) _offsetLeg(loanId, configured.assets[i], amounts[i], current);
        }
        refreshWalletLock(current.basketId, borrower, configured);
        closeSettledLoan(loanId, current, configured.assets);
    }

    function _offsetLeg(uint256 loanId, address asset, uint256 amount, LibLending.Loan memory current) private {
        LibLending.LendingStorage storage ls = LibLending.lendingStorage();
        LibLending.WalletAsset storage wallet = ls.walletAssets[current.basketId][current.borrower][asset];
        uint256 entitlement = wallet.entitlement;
        if (amount > entitlement) revert InsufficientReleasedBacking(asset, amount, entitlement);
        settlePrincipal(loanId, current, wallet, asset, ls.principals[loanId][asset] - amount, entitlement - amount, 0);
        emit IStaticsLending.LoanOffset(loanId, current.borrower, current.basketId, asset, amount);
    }

    function claimReleased(uint256 basketId, address borrower, address asset, uint256 amount) internal {
        if (amount == 0) revert ZeroReleasedBackingClaim();
        LibBasket.Basket storage configured = LibBasket.requireBasket(basketId);
        uint256 mask = LibBasket.basketStorage().impairedAssets[basketId];
        if (mask & (1 << LibBasket.assetIndex(configured, basketId, asset)) != 0) {
            revert LibBasketCreditQuote.ImpairedCreditAsset(asset);
        }
        LibLending.WalletAsset storage wallet = LibLending.lendingStorage().walletAssets[basketId][borrower][asset];
        uint256 entitlement = wallet.entitlement;
        uint256 free = LibBasketCredit.positiveDifference(entitlement, wallet.requiredBacking);
        if (amount > free) revert InsufficientReleasedBacking(asset, amount, free);

        uint256 reserve = entitlement - wallet.principal;
        wallet.entitlement = entitlement - amount;
        LibBasketCredit.pushExact(LibCustody.basketRecoveryAccount(basketId), asset, borrower, amount);
        LibBasketCredit.enforceImpairmentUnchanged(basketId, mask);
        emit IStaticsLending.ReleasedBackingChanged(
            basketId, borrower, asset, entitlement, wallet.entitlement, reserve, reserve - amount
        );
        emit IStaticsLending.ReleasedBackingClaimed(basketId, borrower, asset, amount);
    }

    function extend(uint256 loanId, address payer, bytes calldata packedAmounts) internal returns (uint256[] memory) {
        LibLending.Loan storage current = LibLending.requireLoan(loanId);
        LibBasket.Basket storage configured = LibBasket.requireBasket(current.basketId);
        uint256[] memory amounts = LibPackedAmounts.decode(packedAmounts, configured.assets.length);
        _requireExtensionsEnabled();
        _validateExtensionLoan(loanId, payer, current);
        LibBasket.enforceActive(configured, current.basketId);
        _extend(loanId, payer, current, configured, amounts, false);
        return amounts;
    }

    function extendRetained(uint256 loanId, address payer, uint256[] memory amounts) internal {
        LibLending.Loan storage current = requireExtension(loanId, payer);
        _extend(loanId, payer, current, LibBasket.requireBasket(current.basketId), amounts, true);
    }

    function _extend(
        uint256 loanId,
        address payer,
        LibLending.Loan storage current,
        LibBasket.Basket storage configured,
        uint256[] memory amounts,
        bool retained
    ) private {
        _checkAmounts(configured.assets.length, amounts.length);
        uint256 maturity = uint256(current.maturity) + configured.loanDuration;
        if (maturity > type(uint40).max) revert IStaticsBasketErrors.MaturityOverflow();

        LibBasketHolderRewards.FeeSettlement memory fees = LibBasketHolderRewards.feeSettlement(current.basketId);
        uint256[] memory required = extensionAmounts(loanId, configured);
        for (uint256 i; i < amounts.length; ++i) {
            address asset = configured.assets[i];
            uint256 amount = amounts[i];
            if (amount != required[i]) revert InexactLoanPayment(asset, required[i], amount);
            if (amount != 0) _collectPayment(fees.sourceAccount, asset, payer, amount, retained);
        }
        requireExtension(loanId, payer);
        // forge-lint: disable-next-line(unsafe-typecast)
        current.maturity = uint40(maturity);
        for (uint256 i; i < amounts.length; ++i) {
            uint256 amount = amounts[i];
            if (amount == 0) continue;
            address asset = configured.assets[i];
            LibBasketCreditRevenue.accrue(fees, loanId, asset, i, IStaticsLending.BasketCreditFeeKind.Extension, amount);
            emit IStaticsLending.LoanExtensionFeePaid(loanId, payer, current.basketId, asset, amount, amount);
        }
        emit IStaticsLending.LoanExtended(loanId, payer, current.basketId, current.maturity);
    }

    /// @dev The wallet must correspond to the validated loan and healthy asset.
    function settlePrincipal(
        uint256 loanId,
        LibLending.Loan memory current,
        LibLending.WalletAsset storage wallet,
        address asset,
        uint256 principal,
        uint256 entitlement,
        uint256 backingBurned
    ) internal {
        uint256 previousEntitlement = wallet.entitlement;
        LibBasketCredit.WalletCustody memory beforeBook =
            LibBasketCredit.walletCustody(wallet.principal, previousEntitlement);
        uint256 previousPrincipal = LibLending.setPrincipal(loanId, current.basketId, wallet, asset, principal);
        if (previousEntitlement != entitlement) wallet.entitlement = entitlement;
        LibBasketCredit.WalletCustody memory afterBook = LibBasketCredit.walletCustody(wallet.principal, entitlement);
        LibBasketCredit.reconcileCustody(current.basketId, asset, beforeBook, afterBook, backingBurned);
        if (previousPrincipal != principal) {
            emit IStaticsLending.LoanPrincipalChanged(
                loanId, current.borrower, current.basketId, asset, previousPrincipal, principal
            );
        }
        if (previousEntitlement != entitlement || beforeBook.reserve != afterBook.reserve) {
            emit IStaticsLending.ReleasedBackingChanged(
                current.basketId,
                current.borrower,
                asset,
                previousEntitlement,
                entitlement,
                beforeBook.reserve,
                afterBook.reserve
            );
        }
    }

    function refreshWalletLock(uint256 basketId, address borrower, LibBasket.Basket storage configured)
        internal
        returns (uint256 locked)
    {
        locked = LibLending.requiredCreditLock(basketId, borrower, configured);
        address token = configured.token;
        uint256 previous = IStaticsBasketToken(token).lockedBalanceOf(borrower);
        LibBasketCredit.applyWalletLock(basketId, borrower, token, previous, locked, 0);
    }

    function closeImpaired(uint256 loanId) internal {
        LibLending.Loan memory current = LibLending.requireLoan(loanId);
        LibBasket.Basket storage configured = LibBasket.requireBasket(current.basketId);
        if (!closeSettledLoan(loanId, current, configured.assets)) revert LoanHasHealthyPrincipal(loanId);
        refreshWalletLock(current.basketId, current.borrower, configured);
    }

    function closeSettledLoan(uint256 loanId, LibLending.Loan memory current, address[] storage assets)
        internal
        returns (bool closed)
    {
        LibLending.LendingStorage storage ls = LibLending.lendingStorage();
        uint256 mask = LibBasket.basketStorage().impairedAssets[current.basketId];
        for (uint256 i; i < assets.length; ++i) {
            if (mask & (1 << i) == 0 && ls.principals[loanId][assets[i]] != 0) return false;
        }
        for (uint256 i; i < assets.length; ++i) {
            address asset = assets[i];
            if (mask & (1 << i) != 0) writeOffPrincipal(loanId, asset);
            delete ls.feeRemainders[loanId][asset];
        }
        delete ls.loans[loanId];
        emit IStaticsLending.LoanClosed(loanId, current.borrower, current.basketId);
        return true;
    }

    function _validatePrincipalAmounts(
        uint256 loanId,
        uint256 basketId,
        address[] storage assets,
        uint256[] memory amounts
    ) private view returns (uint256 mask) {
        _checkAmounts(assets.length, amounts.length);
        mask = LibBasket.basketStorage().impairedAssets[basketId];
        LibLending.LendingStorage storage ls = LibLending.lendingStorage();
        bool selected = false;
        for (uint256 i; i < amounts.length; ++i) {
            uint256 amount = amounts[i];
            if (amount == 0) continue;
            address asset = assets[i];
            if (mask & (1 << i) != 0) revert LibBasketCreditQuote.ImpairedCreditAsset(asset);
            uint256 principal = ls.principals[loanId][asset];
            if (amount > principal) revert LoanPaymentExceedsPrincipal(asset, amount, principal);
            selected = true;
        }
        if (!selected) revert EmptyLoanPayment();
    }

    function _collectPayment(bytes32 account, address asset, address payer, uint256 amount, bool retained) private {
        if (retained) LibCustody.reserve(account, asset, amount);
        else LibBasketCredit.pullExact(account, asset, payer, amount);
    }

    function requireExtension(uint256 loanId, address caller) internal view returns (LibLending.Loan storage current) {
        _requireExtensionsEnabled();
        current = LibLending.requireLoan(loanId);
        _validateExtensionLoan(loanId, caller, current);
        LibBasket.enforceActive(LibBasket.requireBasket(current.basketId), current.basketId);
    }

    function _requireExtensionsEnabled() private view {
        if (LibGovernance.governanceStorage().pausedActions & LibGovernance.PAUSE_EXTEND != 0) {
            revert IStaticsBasketErrors.ActionPaused(LibGovernance.PAUSE_EXTEND);
        }
    }

    function _validateExtensionLoan(uint256 loanId, address caller, LibLending.Loan storage current) private view {
        if (caller != current.borrower) revert UnauthorizedBorrower(loanId, caller);
        if (block.timestamp > current.maturity) revert LoanExpired(loanId, current.maturity);
    }

    function extensionAmounts(uint256 loanId, LibBasket.Basket storage configured)
        internal
        view
        returns (uint256[] memory amounts)
    {
        LibLending.LendingStorage storage ls = LibLending.lendingStorage();
        amounts = new uint256[](configured.assets.length);
        for (uint256 i; i < amounts.length; ++i) {
            amounts[i] = _extensionFee(ls, loanId, configured.assets[i], configured.extensionFeeBps);
        }
    }

    function _extensionFee(LibLending.LendingStorage storage ls, uint256 loanId, address asset, uint256 feeBps)
        private
        view
        returns (uint256)
    {
        return Math.mulDiv(ls.principals[loanId][asset], feeBps, LibBasket.BPS, Math.Rounding.Ceil);
    }

    /// @dev Permanently impaired wallet aggregates are historical. Write down raw debt
    ///      exactly once without deriving new cash reserve from its smaller outstanding balance.
    function writeOffPrincipal(uint256 loanId, address asset) internal {
        LibLending.LendingStorage storage ls = LibLending.lendingStorage();
        LibLending.Loan storage current = LibLending.requireLoan(loanId);
        uint256 principal = ls.principals[loanId][asset];
        if (principal == 0) return;
        ls.outstandingPrincipal[current.basketId][asset] -= principal;
        delete ls.principals[loanId][asset];
        emit IStaticsLending.LoanImpairedPrincipalWrittenOff(
            loanId, current.borrower, current.basketId, asset, principal
        );
    }

    function _checkAmounts(uint256 expected, uint256 actual) private pure {
        if (expected != actual) revert InvalidLoanPaymentLength(expected, actual);
    }
}
