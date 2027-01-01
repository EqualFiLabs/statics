// SPDX-License-Identifier: BUSL-1.1
pragma solidity 0.8.33;

import {IStaticsLending} from "../interfaces/IStaticsLending.sol";
import {IStaticsBasketErrors} from "../interfaces/IStaticsBasketErrors.sol";
import {LibBasket} from "./LibBasket.sol";
import {LibBasketCredit} from "./LibBasketCredit.sol";
import {LibGovernance} from "./LibGovernance.sol";
import {LibLending} from "./LibLending.sol";
import {LibPackedAmounts} from "./LibPackedAmounts.sol";

library LibBasketCreditQuote {
    error InvalidOpenLoanId(uint256 loanId);
    error LoanBasketMismatch(uint256 loanId, uint256 expectedBasketId, uint256 suppliedBasketId);
    error UnauthorizedBorrower(uint256 loanId, address caller);
    error LoanExpired(uint256 loanId, uint40 maturity);
    error ZeroDraw();
    error ImpairedCreditAsset(address asset);

    struct DrawTerms {
        uint40 maturity;
        uint256 impairedMask;
        uint256[] gross;
        uint256[] caps;
    }

    function drawTerms(address borrower, IStaticsLending.Draw calldata draw, LibBasket.Basket storage configured)
        internal
        view
        returns (DrawTerms memory terms)
    {
        if (borrower == address(0)) revert LibLending.InvalidBorrower();
        if (LibGovernance.governanceStorage().pausedActions & LibGovernance.PAUSE_BORROW != 0) {
            revert IStaticsBasketErrors.ActionPaused(LibGovernance.PAUSE_BORROW);
        }
        LibBasket.enforceActive(configured, draw.basketId);
        if (configured.ltvBps == 0) revert LibBasketCredit.CreditDisabled();
        terms.maturity = _drawMaturity(borrower, draw, configured.loanDuration);
        terms.impairedMask = LibBasket.basketStorage().impairedAssets[draw.basketId];

        uint256 count = configured.assets.length;
        terms.gross = LibPackedAmounts.decode(draw.gross, count);
        terms.caps = draw.maxReleasedBackingUsed.length == 0
            ? new uint256[](count)
            : LibPackedAmounts.decode(draw.maxReleasedBackingUsed, count);

        bool selected;
        for (uint256 i; i < count; ++i) {
            if ((terms.gross[i] | terms.caps[i]) != 0 && terms.impairedMask & (1 << i) != 0) {
                revert ImpairedCreditAsset(configured.assets[i]);
            }
            selected = selected || terms.gross[i] != 0;
        }
        if (!selected) revert ZeroDraw();
    }

    function _drawMaturity(address borrower, IStaticsLending.Draw calldata draw, uint40 duration)
        private
        view
        returns (uint40 maturity)
    {
        if (draw.increase) {
            LibLending.Loan storage current = LibLending.requireLoan(draw.loanId);
            if (current.borrower != borrower) revert UnauthorizedBorrower(draw.loanId, borrower);
            if (current.basketId != draw.basketId) {
                revert LoanBasketMismatch(draw.loanId, current.basketId, draw.basketId);
            }
            if (block.timestamp >= current.maturity) revert LoanExpired(draw.loanId, current.maturity);
            return current.maturity;
        }
        if (draw.loanId != 0) revert InvalidOpenLoanId(draw.loanId);
        if (block.timestamp > type(uint40).max - duration) revert IStaticsBasketErrors.MaturityOverflow();
        // forge-lint: disable-next-line(unsafe-typecast)
        return uint40(block.timestamp + duration);
    }
}
