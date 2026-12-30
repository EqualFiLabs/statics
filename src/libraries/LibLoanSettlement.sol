// SPDX-License-Identifier: BUSL-1.1
pragma solidity 0.8.33;

import {Math} from "@openzeppelin/contracts/utils/math/Math.sol";
import {IStaticsBasketErrors} from "../interfaces/IStaticsBasketErrors.sol";
import {IStaticsLending} from "../interfaces/IStaticsLending.sol";
import {StaticsBasketToken} from "../tokens/StaticsBasketToken.sol";
import {LibBasket} from "./LibBasket.sol";
import {LibBasketCreditRevenue} from "./LibBasketCreditRevenue.sol";
import {LibBasketHolderRewards} from "./LibBasketHolderRewards.sol";
import {LibCustody} from "./LibCustody.sol";
import {LibGlobalRewards} from "./LibGlobalRewards.sol";
import {LibGovernance} from "./LibGovernance.sol";
import {LibLending} from "./LibLending.sol";

/// @notice Shared loan accounting for direct and exactly delivered conversion payments.
library LibLoanSettlement {
    error LoanNotFound(uint256 loanId);
    error UnauthorizedBorrower(uint256 loanId, address caller);
    error LoanExpired(uint256 loanId, uint40 maturity);
    error InvalidLoanPaymentLength(uint256 expected, uint256 actual);
    error InexactLoanPayment(address asset, uint256 required, uint256 received);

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
