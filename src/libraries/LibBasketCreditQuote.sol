// SPDX-License-Identifier: BUSL-1.1
pragma solidity 0.8.33;

import {IERC20} from "@openzeppelin/contracts/token/ERC20/IERC20.sol";
import {Math} from "@openzeppelin/contracts/utils/math/Math.sol";
import {IStaticsLending} from "../interfaces/IStaticsLending.sol";
import {IStaticsBasketErrors} from "../interfaces/IStaticsBasketErrors.sol";
import {IStaticsBasketToken} from "../interfaces/IStaticsBasketToken.sol";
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

    error ZeroNetProceeds(address asset, uint256 gross);
    error LockLimitExceeded(uint256 required, uint256 maximum);
    error InsufficientCreditBalance(uint256 required, uint256 balance);
    error ReleasedBackingLimitExceeded(address asset, uint256 required, uint256 maximum);
    error BackingCapacityOverflow(address asset);

    struct DrawPreview {
        IStaticsLending.BorrowQuote quote;
        uint16[] feeRemainders;
    }

    struct DrawLeg {
        uint256 principal;
        uint256 fee;
        uint16 feeRemainder;
        uint256 entitlement;
        uint256 requiredBacking;
        uint256 releasedBackingUsed;
    }

    struct DrawBounds {
        uint256 lockLots;
        uint256 recoveryLots;
        uint256 standaloneRecoveryLots;
        uint256 representableLots;
        address limitingAsset;
    }

    struct DrawTerms {
        uint40 maturity;
        uint256 impairedMask;
        uint256[] gross;
        uint256[] caps;
    }

    function loan(uint256 loanId) internal view returns (IStaticsLending.LoanView memory result) {
        LibLending.Loan storage current = LibLending.requireLoan(loanId);
        result.loanId = loanId;
        result.borrower = current.borrower;
        result.basketId = current.basketId;
        result.maturity = current.maturity;
        result.recoverableAt = uint256(current.maturity) + LibLending.RECOVERY_GRACE_PERIOD;
        result.assets = LibBasket.requireBasket(current.basketId).assets;
        uint256 count = result.assets.length;
        result.principals = new uint256[](count);
        result.impairedPrincipals = new uint256[](count);
        uint256 mask = LibBasket.basketStorage().impairedAssets[current.basketId];
        LibLending.LendingStorage storage ls = LibLending.lendingStorage();
        for (uint256 i; i < count; ++i) {
            uint256 principal = ls.principals[loanId][result.assets[i]];
            if (mask & (1 << i) == 0) result.principals[i] = principal;
            else result.impairedPrincipals[i] = principal;
        }
    }

    function walletCredit(uint256 basketId, address borrower)
        internal
        view
        returns (IStaticsLending.WalletCredit memory result)
    {
        LibBasket.Basket storage configured = LibBasket.requireBasket(basketId);
        result.assets = configured.assets;
        result.creditIncrement = configured.creditIncrement;
        result.recordedLockedShares = IStaticsBasketToken(configured.token).lockedBalanceOf(borrower);
        uint256 count = result.assets.length;
        result.principals = new uint256[](count);
        result.requiredBacking = new uint256[](count);
        result.entitlement = new uint256[](count);
        result.committedBacking = new uint256[](count);
        result.freeBacking = new uint256[](count);
        result.frozenBacking = new uint256[](count);
        uint256 mask = LibBasket.basketStorage().impairedAssets[basketId];
        LibLending.LendingStorage storage ls = LibLending.lendingStorage();
        uint256 lots = 0;
        for (uint256 i; i < count; ++i) {
            LibLending.WalletAsset storage wallet = ls.walletAssets[basketId][borrower][result.assets[i]];
            uint256 entitlement = wallet.entitlement;
            uint256 principal = wallet.principal;
            result.entitlement[i] = entitlement;
            if (mask & (1 << i) != 0) {
                result.frozenBacking[i] = LibBasketCredit.positiveDifference(entitlement, principal);
                continue;
            }
            uint256 required = wallet.requiredBacking;
            result.principals[i] = principal;
            result.requiredBacking[i] = required;
            result.committedBacking[i] = Math.min(entitlement, required);
            result.freeBacking[i] = LibBasketCredit.positiveDifference(entitlement, required);
            uint256 assetLots = LibBasketCredit.creditLockLots(
                required, entitlement, configured.bundleAmounts[i], result.creditIncrement
            );
            lots = Math.max(lots, assetLots);
        }
        result.requiredLockedShares = lots * result.creditIncrement;
        result.spendableShares = IERC20(configured.token).balanceOf(borrower) - result.requiredLockedShares;
    }

    function quoteBorrow(address borrower, IStaticsLending.Draw calldata draw)
        internal
        view
        returns (IStaticsLending.BorrowQuote memory)
    {
        LibBasket.Basket storage configured = LibBasket.requireBasket(draw.basketId);
        return _preview(borrower, draw, configured, drawTerms(borrower, draw, configured)).quote;
    }

    function authorizeBorrow(address borrower, IStaticsLending.Draw calldata draw, LibBasket.Basket storage configured)
        internal
        view
        returns (DrawPreview memory)
    {
        return _authorizeBorrow(borrower, draw, configured, drawTerms(borrower, draw, configured));
    }

    function _authorizeBorrow(
        address borrower,
        IStaticsLending.Draw calldata draw,
        LibBasket.Basket storage configured,
        DrawTerms memory terms
    ) private view returns (DrawPreview memory preview) {
        preview = _preview(borrower, draw, configured, terms);

        uint256 locked = preview.quote.resultingLockedShares;
        if (locked > draw.maxLockedShares) revert LockLimitExceeded(locked, draw.maxLockedShares);
        uint256 balance = IERC20(configured.token).balanceOf(borrower);
        if (locked > balance) revert InsufficientCreditBalance(locked, balance);
        for (uint256 i; i < terms.caps.length; ++i) {
            uint256 used = preview.quote.releasedBackingUsed[i];
            if (used > terms.caps[i]) {
                revert ReleasedBackingLimitExceeded(preview.quote.assets[i], used, terms.caps[i]);
            }
        }
    }

    function _preview(
        address borrower,
        IStaticsLending.Draw calldata draw,
        LibBasket.Basket storage configured,
        DrawTerms memory terms
    ) private view returns (DrawPreview memory preview) {
        IStaticsLending.BorrowQuote memory result = preview.quote;
        result.assets = configured.assets;
        result.gross = terms.gross;
        result.maturity = terms.maturity;
        result.creditIncrement = configured.creditIncrement;
        result.currentLockedShares = IStaticsBasketToken(configured.token).lockedBalanceOf(borrower);

        uint256 count = result.assets.length;
        result.fees = new uint256[](count);
        result.net = new uint256[](count);
        result.principals = new uint256[](count);
        result.releasedBackingUsed = new uint256[](count);
        preview.feeRemainders = new uint16[](count);
        DrawBounds memory bounds = DrawBounds(0, 0, 0, type(uint256).max, address(0));
        for (uint256 i; i < count; ++i) {
            if (terms.impairedMask & (1 << i) != 0) continue;
            DrawLeg memory leg = _projectLeg(borrower, draw, configured, result.assets[i], terms.gross[i]);
            result.fees[i] = leg.fee;
            result.net[i] = terms.gross[i] - leg.fee;
            result.principals[i] = leg.principal;
            result.releasedBackingUsed[i] = leg.releasedBackingUsed;
            preview.feeRemainders[i] = leg.feeRemainder;
            uint256 units = LibBasketCredit.unitsPerIncrement(configured.bundleAmounts[i], result.creditIncrement);
            _updateBounds(bounds, leg, units, configured.recoveryPenaltyBps, result.assets[i]);
        }
        if (bounds.lockLots > bounds.representableLots) revert BackingCapacityOverflow(bounds.limitingAsset);
        result.resultingLockedShares = bounds.lockLots * result.creditIncrement;
        result.recoveryBurnShares = bounds.recoveryLots * result.creditIncrement;
        result.maxRecoveryBurnShares = bounds.standaloneRecoveryLots * result.creditIncrement;
    }

    function _projectLeg(
        address borrower,
        IStaticsLending.Draw calldata draw,
        LibBasket.Basket storage configured,
        address asset,
        uint256 gross
    ) private view returns (DrawLeg memory leg) {
        LibLending.LendingStorage storage ls = LibLending.lendingStorage();
        LibLending.WalletAsset storage wallet = ls.walletAssets[draw.basketId][borrower][asset];
        leg.entitlement = wallet.entitlement;
        leg.requiredBacking = wallet.requiredBacking;
        if (draw.increase) {
            leg.principal = ls.principals[draw.loanId][asset];
            leg.feeRemainder = ls.feeRemainders[draw.loanId][asset];
        }

        if (gross != 0) {
            (leg.fee, leg.feeRemainder) =
                LibBasketCredit.originationFee(gross, configured.originationFeeBps, leg.feeRemainder);
            if (leg.fee >= gross) revert ZeroNetProceeds(asset, gross);
            uint256 previous = leg.principal;
            leg.principal = previous + gross;
            leg.requiredBacking = LibBasketCredit.requiredBackingAfter(
                leg.requiredBacking, previous, leg.principal, configured.ltvBps, configured.recoveryPenaltyBps
            );
            leg.releasedBackingUsed = LibBasketCredit.positiveDifference(
                LibBasketCredit.positiveDifference(leg.entitlement, wallet.requiredBacking),
                LibBasketCredit.positiveDifference(leg.entitlement, leg.requiredBacking)
            );
        }
    }

    function _updateBounds(
        DrawBounds memory bounds,
        DrawLeg memory leg,
        uint256 units,
        uint16 penaltyBps,
        address asset
    ) private pure {
        bounds.lockLots = Math.max(
            bounds.lockLots, LibBasketCredit.lotsRequired(leg.requiredBacking, leg.entitlement, units)
        );
        uint256 cost = LibBasketCredit.recoveryCost(leg.principal, penaltyBps);
        bounds.recoveryLots = Math.max(bounds.recoveryLots, LibBasketCredit.lotsRequired(cost, leg.entitlement, units));
        bounds.standaloneRecoveryLots = Math.max(bounds.standaloneRecoveryLots, Math.ceilDiv(cost, units));
        uint256 representable = (type(uint256).max - leg.entitlement) / units;
        if (representable < bounds.representableLots) {
            bounds.representableLots = representable;
            bounds.limitingAsset = asset;
        }
    }

    function drawTerms(address borrower, IStaticsLending.Draw calldata draw, LibBasket.Basket storage configured)
        internal
        view
        returns (DrawTerms memory terms)
    {
        _validateDrawState(borrower, draw, configured, terms);
        terms.gross = LibPackedAmounts.decode(draw.gross, configured.assets.length);
        _validateDrawSelection(draw, configured, terms);
    }

    /// @dev The caller must have decoded the gross vector from this draw for this basket.
    function authorizeDecodedBorrow(
        address borrower,
        IStaticsLending.Draw calldata draw,
        LibBasket.Basket storage configured,
        DrawTerms memory terms
    ) internal view returns (DrawPreview memory) {
        _validateDrawState(borrower, draw, configured, terms);
        _validateDrawSelection(draw, configured, terms);
        return _authorizeBorrow(borrower, draw, configured, terms);
    }

    function _validateDrawState(
        address borrower,
        IStaticsLending.Draw calldata draw,
        LibBasket.Basket storage configured,
        DrawTerms memory terms
    ) private view {
        if (borrower == address(0)) revert LibLending.InvalidBorrower();
        if (LibGovernance.governanceStorage().pausedActions & LibGovernance.PAUSE_BORROW != 0) {
            revert IStaticsBasketErrors.ActionPaused(LibGovernance.PAUSE_BORROW);
        }
        LibBasket.enforceActive(configured, draw.basketId);
        if (configured.ltvBps == 0) revert LibBasketCredit.CreditDisabled();
        terms.maturity = _drawMaturity(borrower, draw, configured.loanDuration);
        terms.impairedMask = LibBasket.basketStorage().impairedAssets[draw.basketId];
    }

    function _validateDrawSelection(
        IStaticsLending.Draw calldata draw,
        LibBasket.Basket storage configured,
        DrawTerms memory terms
    ) private view {
        uint256 count = configured.assets.length;
        terms.caps = draw.maxReleasedBackingUsed.length == 0
            ? new uint256[](count)
            : LibPackedAmounts.decode(draw.maxReleasedBackingUsed, count);

        bool selected = false;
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
