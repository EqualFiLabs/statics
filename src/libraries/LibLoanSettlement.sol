// SPDX-License-Identifier: BUSL-1.1
pragma solidity 0.8.33;

import {Math} from "@openzeppelin/contracts/utils/math/Math.sol";
import {IStaticsBasketErrors} from "../interfaces/IStaticsBasketErrors.sol";
import {IStaticsLending} from "../interfaces/IStaticsLending.sol";
import {IStaticsBasketToken} from "../interfaces/IStaticsBasketToken.sol";
import {StaticsBasketToken} from "../tokens/StaticsBasketToken.sol";
import {LibBasket} from "./LibBasket.sol";
import {LibBasketCredit} from "./LibBasketCredit.sol";
import {LibBasketCreditQuote} from "./LibBasketCreditQuote.sol";
import {LibBasketCreditRevenue} from "./LibBasketCreditRevenue.sol";
import {LibBasketHolderRewards} from "./LibBasketHolderRewards.sol";
import {LibCustody} from "./LibCustody.sol";
import {LibGlobalRewards} from "./LibGlobalRewards.sol";
import {LibGovernance} from "./LibGovernance.sol";
import {LibLending} from "./LibLending.sol";
import {LibPackedAmounts} from "./LibPackedAmounts.sol";

/// @notice Shared loan accounting for direct and exactly delivered conversion payments.
library LibLoanSettlement {
    error LoanNotFound(uint256 loanId);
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

    function repaySelective(uint256 loanId, address payer, uint256[] memory amounts, bool retained) internal {
        LibLending.Loan memory current = LibLending.requireLoan(loanId);
        LibBasket.Basket storage configured = LibBasket.requireBasket(current.basketId);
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
            settlePrincipal(
                loanId, asset, principal, ls.walletAssets[current.basketId][current.borrower][asset].entitlement, 0
            );
        }
        refreshWalletLock(current.basketId, current.borrower, configured.token);
        emit IStaticsLending.LoanRepaid(loanId, current.borrower, current.basketId, payer);
        closeSettledLoan(loanId, current, configured.assets);
    }

    function offsetSelective(uint256 loanId, address borrower, bytes calldata packedAmounts) internal {
        LibLending.Loan memory current = LibLending.requireLoan(loanId);
        if (borrower != current.borrower) revert UnauthorizedBorrower(loanId, borrower);
        LibBasket.Basket storage configured = LibBasket.requireBasket(current.basketId);
        uint256[] memory amounts = validateRepayment(loanId, packedAmounts);
        for (uint256 i; i < amounts.length; ++i) {
            if (amounts[i] != 0) _offsetLeg(loanId, configured.assets[i], amounts[i], current);
        }
        refreshWalletLock(current.basketId, borrower, configured.token);
        closeSettledLoan(loanId, current, configured.assets);
    }

    function _offsetLeg(uint256 loanId, address asset, uint256 amount, LibLending.Loan memory current) private {
        LibLending.LendingStorage storage ls = LibLending.lendingStorage();
        uint256 entitlement = ls.walletAssets[current.basketId][current.borrower][asset].entitlement;
        if (amount > entitlement) revert InsufficientReleasedBacking(asset, amount, entitlement);
        settlePrincipal(loanId, asset, ls.principals[loanId][asset] - amount, entitlement - amount, 0);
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

    function extendSelective(uint256 loanId, address payer, uint256[] memory amounts, bool retained)
        internal
        returns (uint256[] memory receivedAmounts)
    {
        LibLending.Loan storage current = requireExtension(loanId, payer);
        LibBasket.Basket storage configured = LibBasket.requireBasket(current.basketId);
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
            LibBasketCreditRevenue.accrue(fees, loanId, asset, IStaticsLending.BasketCreditFeeKind.Extension, amount);
            emit IStaticsLending.LoanExtensionFeePaid(loanId, payer, current.basketId, asset, amount, amount);
        }
        emit IStaticsLending.LoanExtended(loanId, payer, current.basketId, current.maturity);
        return amounts;
    }

    function settlePrincipal(
        uint256 loanId,
        address asset,
        uint256 principal,
        uint256 entitlement,
        uint256 backingBurned
    ) internal {
        LibLending.Loan storage current = LibLending.requireLoan(loanId);
        LibLending.WalletAsset storage wallet =
            LibLending.lendingStorage().walletAssets[current.basketId][current.borrower][asset];
        uint256 previousEntitlement = wallet.entitlement;
        LibBasketCredit.WalletCustody memory beforeBook =
            LibBasketCredit.walletCustody(wallet.principal, previousEntitlement);
        uint256 previousPrincipal = LibLending.setPrincipal(loanId, asset, principal);
        wallet.entitlement = entitlement;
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

    function refreshWalletLock(uint256 basketId, address borrower, address token) internal returns (uint256 locked) {
        locked = LibLending.requiredCreditLock(basketId, borrower);
        uint256 previous = IStaticsBasketToken(token).lockedBalanceOf(borrower);
        LibBasketCredit.applyWalletLock(basketId, borrower, token, previous, locked, 0);
    }

    function closeImpaired(uint256 loanId) internal {
        LibLending.Loan memory current = LibLending.requireLoan(loanId);
        LibBasket.Basket storage configured = LibBasket.requireBasket(current.basketId);
        if (!closeSettledLoan(loanId, current, configured.assets)) revert LoanHasHealthyPrincipal(loanId);
        refreshWalletLock(current.basketId, current.borrower, configured.token);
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
            if (mask & (1 << i) != 0) writeOffSelectivePrincipal(loanId, asset);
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

    function requireLoan(LibLending.LendingStorage storage ls, uint256 loanId)
        internal
        view
        returns (LibLending.Loan storage current)
    {
        current = ls.loans[loanId];
        if (current.borrower == address(0)) revert LoanNotFound(loanId);
    }

    function requireExtension(uint256 loanId, address caller) internal view returns (LibLending.Loan storage current) {
        if (LibGovernance.governanceStorage().pausedActions & LibGovernance.PAUSE_EXTEND != 0) {
            revert IStaticsBasketErrors.ActionPaused(LibGovernance.PAUSE_EXTEND);
        }
        current = requireLoan(LibLending.lendingStorage(), loanId);
        if (caller != current.borrower) revert UnauthorizedBorrower(loanId, caller);
        if (block.timestamp > current.maturity) revert LoanExpired(loanId, current.maturity);
        LibBasket.enforceActive(LibBasket.requireBasket(current.basketId), current.basketId);
    }

    function repaymentAmounts(uint256 loanId, address[] memory assets, uint256 impairedMask)
        internal
        view
        returns (uint256[] memory amounts)
    {
        LibLending.LendingStorage storage ls = LibLending.lendingStorage();
        amounts = new uint256[](assets.length);
        for (uint256 i; i < assets.length; ++i) {
            if (impairedMask & (uint256(1) << i) == 0) amounts[i] = ls.principals[loanId][assets[i]];
        }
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

    /// @dev Converted payments are measured by the caller before entering this function.
    function repay(uint256 loanId, address payer, uint256[] memory amounts, bool retained) internal {
        LibLending.LendingStorage storage ls = LibLending.lendingStorage();
        LibLending.Loan memory current = requireLoan(ls, loanId);
        LibBasket.Basket storage configured = LibBasket.requireBasket(current.basketId);
        LibBasket.BasketStorage storage bs = LibBasket.basketStorage();
        bytes32 custodyAccount = LibCustody.basketAccount(current.basketId);
        uint256 impairedMask = bs.impairedAssets[current.basketId];
        if (retained) _checkAmounts(configured.assets.length, amounts.length);
        for (uint256 i; i < configured.assets.length; ++i) {
            address asset = configured.assets[i];
            if (impairedMask & (uint256(1) << i) != 0) {
                writeOffPrincipal(ls, loanId, current.basketId, asset);
                continue;
            }
            uint256 principal = ls.principals[loanId][asset];
            uint256 received = retained
                ? _retainPayment(custodyAccount, asset, amounts[i], principal)
                : _pullPayment(custodyAccount, asset, payer, principal);
            if (received < principal) {
                revert IStaticsBasketErrors.InsufficientTransferReceived(asset, principal, received);
            }
            bs.vaultBalances[current.basketId][asset] += principal;
            LibGlobalRewards.accrueNonSwapFee(custodyAccount, asset, received - principal);
            ls.outstandingPrincipal[current.basketId][asset] -= principal;
            delete ls.principals[loanId][asset];
        }
        delete ls.loans[loanId];
        StaticsBasketToken(configured.token).closeCredit(current.borrower, current.collateralShares, 0);
        emit IStaticsLending.LoanRepaid(loanId, current.borrower, payer);
    }

    function extend(
        uint256 loanId,
        address payer,
        LibLending.Loan storage current,
        uint256[] memory amounts,
        bool retained
    ) internal returns (uint256[] memory receivedAmounts) {
        LibBasket.Basket storage configured = LibBasket.basketStorage().baskets[current.basketId];
        LibLending.LendingStorage storage ls = LibLending.lendingStorage();
        LibBasketHolderRewards.FeeSettlement memory fees = LibBasketHolderRewards.feeSettlement(current.basketId);
        _checkAmounts(configured.assets.length, amounts.length);
        receivedAmounts = new uint256[](amounts.length);
        for (uint256 i; i < amounts.length; ++i) {
            address asset = configured.assets[i];
            uint256 requiredFee = _extensionFee(ls, loanId, asset, configured.extensionFeeBps);
            uint256 received = retained
                ? _retainPayment(fees.sourceAccount, asset, amounts[i], requiredFee)
                : _pullPayment(fees.sourceAccount, asset, payer, amounts[i]);
            if (received < requiredFee) {
                revert IStaticsBasketErrors.InsufficientTransferReceived(asset, requiredFee, received);
            }
            receivedAmounts[i] = received;
            LibBasketCreditRevenue.accrue(fees, loanId, asset, IStaticsLending.BasketCreditFeeKind.Extension, received);
            emit IStaticsLending.LoanExtensionFeePaid(loanId, asset, requiredFee, received);
        }
        uint256 maturityValue = uint256(current.maturity) + configured.loanDuration;
        if (maturityValue > type(uint40).max) revert IStaticsBasketErrors.MaturityOverflow();
        // forge-lint: disable-next-line(unsafe-typecast)
        current.maturity = uint40(maturityValue);
        emit IStaticsLending.LoanExtended(loanId, current.maturity);
    }

    /// @dev Permanently impaired wallet aggregates are historical. Write down raw debt
    ///      exactly once without deriving new cash reserve from its smaller outstanding balance.
    function writeOffSelectivePrincipal(uint256 loanId, address asset) internal {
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

    function writeOffPrincipal(LibLending.LendingStorage storage ls, uint256 loanId, uint256 basketId, address asset)
        internal
    {
        uint256 principal = ls.principals[loanId][asset];
        ls.outstandingPrincipal[basketId][asset] -= principal;
        delete ls.principals[loanId][asset];
        emit IStaticsLending.LoanImpairedPrincipalWrittenOff(loanId, basketId, asset, principal);
    }

    function _pullPayment(bytes32 account, address asset, address payer, uint256 amount) private returns (uint256) {
        return amount == 0 ? 0 : LibCustody.pullAndReserve(account, asset, payer, amount);
    }

    function _checkAmounts(uint256 expected, uint256 actual) private pure {
        if (expected != actual) revert InvalidLoanPaymentLength(expected, actual);
    }

    function _retainPayment(bytes32 account, address asset, uint256 amount, uint256 required)
        private
        returns (uint256)
    {
        if (amount != required) revert InexactLoanPayment(asset, required, amount);
        LibCustody.reserve(account, asset, amount);
        return amount;
    }
}
