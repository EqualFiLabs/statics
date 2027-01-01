// SPDX-License-Identifier: BUSL-1.1
// ============================================================================
//                              STATICS PROTOCOL
//                         Markets that work for you.
//                       https://staticsprotocol.com
//                              EqualFi Labs
// ============================================================================
pragma solidity 0.8.33;

import {IERC20} from "@openzeppelin/contracts/token/ERC20/IERC20.sol";
import {Math} from "@openzeppelin/contracts/utils/math/Math.sol";
import {IStaticsBasketErrors} from "../interfaces/IStaticsBasketErrors.sol";
import {IStaticsLending} from "../interfaces/IStaticsLending.sol";
import {StaticsBasketToken} from "../tokens/StaticsBasketToken.sol";
import {LibBasket} from "./LibBasket.sol";
import {LibBasketCredit} from "./LibBasketCredit.sol";
import {LibBasketCreditQuote} from "./LibBasketCreditQuote.sol";
import {LibBasketCreditRevenue} from "./LibBasketCreditRevenue.sol";
import {LibBasketHolderRewards} from "./LibBasketHolderRewards.sol";
import {LibCustody} from "./LibCustody.sol";
import {LibGovernance} from "./LibGovernance.sol";
import {LibLending} from "./LibLending.sol";

library LibLoanOrigination {
    error ZeroPrincipal();
    error InsufficientVaultBalance(address asset, uint256 required, uint256 available);

    struct DrawRecipients {
        address borrower;
        address eventReceiver;
        address principalReceiver;
    }

    struct OriginationRequest {
        uint256 basketId;
        uint256 sharesIn;
        address borrower;
        address eventReceiver;
        address principalReceiver;
    }

    struct OriginationState {
        uint256 loanId;
        uint40 maturity;
        uint256 supplyBeforeFee;
        LibBasketHolderRewards.FeeSettlement fees;
    }

    function originateSelective(IStaticsLending.Draw calldata draw, DrawRecipients memory recipients)
        internal
        returns (uint256 loanId, uint256[] memory net)
    {
        if (recipients.eventReceiver == address(0) || recipients.principalReceiver == address(this)) {
            revert IStaticsBasketErrors.InvalidReceiver();
        }
        LibBasketCreditQuote.DrawPreview memory preview =
            LibBasketCreditQuote.authorizeBorrow(recipients.borrower, draw);
        LibBasket.Basket storage configured = LibBasket.requireBasket(draw.basketId);
        loanId = draw.increase
            ? draw.loanId
            : LibLending.openLoan(draw.basketId, recipients.borrower, preview.quote.maturity);

        for (uint256 i; i < preview.quote.assets.length; ++i) {
            if (preview.quote.gross[i] != 0) _recordDraw(loanId, preview, i);
        }
        LibBasketCredit.applyWalletLock(
            draw.basketId,
            recipients.borrower,
            configured.token,
            preview.quote.currentLockedShares,
            preview.quote.resultingLockedShares,
            0
        );
        _disburseSelective(loanId, draw.basketId, recipients.principalReceiver, preview.quote);
        LibBasket.enforceActive(configured, draw.basketId);
        emit IStaticsLending.LoanDrawn(
            loanId, recipients.borrower, draw.basketId, recipients.eventReceiver, draw.increase, preview.quote.maturity
        );
        return (loanId, preview.quote.net);
    }

    function _recordDraw(uint256 loanId, LibBasketCreditQuote.DrawPreview memory preview, uint256 index) private {
        LibLending.LendingStorage storage ls = LibLending.lendingStorage();
        LibLending.Loan storage current = ls.loans[loanId];
        address asset = preview.quote.assets[index];
        uint256 principal = preview.quote.principals[index];
        LibLending.WalletAsset storage wallet = ls.walletAssets[current.basketId][current.borrower][asset];
        uint256 entitlement = wallet.entitlement;
        LibBasketCredit.WalletCustody memory beforeBook = LibBasketCredit.walletCustody(wallet.principal, entitlement);
        uint256 previous = LibLending.setPrincipal(loanId, asset, principal);
        ls.feeRemainders[loanId][asset] = preview.feeRemainders[index];

        LibBasketCredit.WalletCustody memory afterBook = LibBasketCredit.walletCustody(wallet.principal, entitlement);
        LibBasketCredit.reconcileCustody(current.basketId, asset, beforeBook, afterBook, 0);
        emit IStaticsLending.LoanPrincipalChanged(
            loanId, current.borrower, current.basketId, asset, previous, principal
        );
        if (beforeBook.reserve != afterBook.reserve) {
            emit IStaticsLending.ReleasedBackingChanged(
                current.basketId,
                current.borrower,
                asset,
                entitlement,
                entitlement,
                beforeBook.reserve,
                afterBook.reserve
            );
        }
    }

    function _disburseSelective(
        uint256 loanId,
        uint256 basketId,
        address receiver,
        IStaticsLending.SelectiveBorrowQuote memory quote_
    ) private {
        LibBasketHolderRewards.FeeSettlement memory fees = LibBasketHolderRewards.feeSettlement(basketId);
        for (uint256 i; i < quote_.assets.length; ++i) {
            if (quote_.gross[i] == 0) continue;
            address asset = quote_.assets[i];
            LibBasketCreditRevenue.accrue(
                fees, loanId, asset, IStaticsLending.BasketCreditFeeKind.Origination, quote_.fees[i]
            );
            if (receiver != address(0)) LibBasketCredit.pushExact(fees.sourceAccount, asset, receiver, quote_.net[i]);
        }
    }

    function originate(OriginationRequest memory request)
        internal
        returns (uint256 loanId, uint256[] memory principals)
    {
        if (LibGovernance.governanceStorage().pausedActions & LibGovernance.PAUSE_BORROW != 0) {
            revert IStaticsBasketErrors.ActionPaused(LibGovernance.PAUSE_BORROW);
        }
        if (request.eventReceiver == address(0)) revert IStaticsBasketErrors.InvalidReceiver();

        LibBasket.BasketStorage storage bs = LibBasket.basketStorage();
        LibBasket.Basket storage configured = LibBasket.requireBasket(request.basketId);
        LibBasket.enforceActive(configured, request.basketId);
        IStaticsLending.BorrowQuote memory quoted = quote(configured, request.sharesIn);
        principals = quoted.principals;

        OriginationState memory state;
        state.fees = LibBasketHolderRewards.feeSettlement(request.basketId);
        state.supplyBeforeFee = IERC20(configured.token).totalSupply();
        StaticsBasketToken token = StaticsBasketToken(configured.token);
        token.lockCredit(request.borrower, quoted.collateralShares);
        if (quoted.feeShares != 0) token.burn(request.borrower, quoted.feeShares);

        _createLoan(configured, request, quoted, state);
        loanId = state.loanId;
        _accountPrincipals(bs, configured, request, quoted, state);

        if (request.principalReceiver != address(0)) {
            _transferPrincipals(configured, request, state, principals);
        }

        emit IStaticsLending.LoanOriginated(
            loanId,
            request.borrower,
            request.basketId,
            request.eventReceiver,
            request.sharesIn,
            quoted.feeShares,
            quoted.collateralShares,
            quoted.debtShares,
            quoted.penaltyShares,
            state.maturity
        );
    }

    function _createLoan(
        LibBasket.Basket storage configured,
        OriginationRequest memory request,
        IStaticsLending.BorrowQuote memory quoted,
        OriginationState memory state
    ) private {
        LibLending.LendingStorage storage ls = LibLending.lendingStorage();
        state.loanId = ls.nextLoanId;
        ls.nextLoanId = state.loanId + 1;
        uint256 maturityValue = block.timestamp + configured.loanDuration;
        if (maturityValue > type(uint40).max) revert IStaticsBasketErrors.MaturityOverflow();
        state.maturity = uint40(maturityValue);
        ls.loans[state.loanId] = LibLending.Loan({
            borrower: request.borrower,
            basketId: request.basketId,
            collateralShares: quoted.collateralShares,
            feeShares: quoted.feeShares,
            debtShares: quoted.debtShares,
            penaltyShares: quoted.penaltyShares,
            maturity: state.maturity
        });
    }

    function _accountPrincipals(
        LibBasket.BasketStorage storage bs,
        LibBasket.Basket storage configured,
        OriginationRequest memory request,
        IStaticsLending.BorrowQuote memory quoted,
        OriginationState memory state
    ) private {
        LibLending.LendingStorage storage ls = LibLending.lendingStorage();
        uint256 length = configured.assets.length;
        for (uint256 i; i < length; ++i) {
            address asset = configured.assets[i];
            uint256 feeUnderlying =
                LibBasket.backingReduction(configured.bundleAmounts[i], state.supplyBeforeFee, quoted.feeShares);
            uint256 principal = quoted.principals[i];
            uint256 required = feeUnderlying + principal;
            uint256 available = bs.vaultBalances[request.basketId][asset];
            if (required > available) revert InsufficientVaultBalance(asset, required, available);
            bs.vaultBalances[request.basketId][asset] = available - required;
            LibBasketCreditRevenue.accrue(
                state.fees, state.loanId, asset, IStaticsLending.BasketCreditFeeKind.Origination, feeUnderlying
            );
            ls.principals[state.loanId][asset] = principal;
            ls.outstandingPrincipal[request.basketId][asset] += principal;
        }
    }

    function _transferPrincipals(
        LibBasket.Basket storage configured,
        OriginationRequest memory request,
        OriginationState memory state,
        uint256[] memory principals
    ) private {
        uint256 length = configured.assets.length;
        for (uint256 i; i < length; ++i) {
            uint256 principal = principals[i];
            if (principal != 0) {
                LibCustody.pushReserved(
                    state.fees.sourceAccount, configured.assets[i], request.principalReceiver, principal, principal
                );
            }
        }
    }

    function quote(LibBasket.Basket storage configured, uint256 sharesIn)
        internal
        view
        returns (IStaticsLending.BorrowQuote memory result)
    {
        if (sharesIn == 0) {
            revert IStaticsBasketErrors.InvalidShares();
        }
        result.feeShares = Math.mulDiv(sharesIn, configured.originationFeeBps, LibBasket.BPS, Math.Rounding.Ceil);
        if (result.feeShares >= sharesIn) revert IStaticsBasketErrors.InvalidShares();
        result.collateralShares = sharesIn - result.feeShares;
        result.debtShares = Math.mulDiv(result.collateralShares, configured.ltvBps, LibBasket.BPS, Math.Rounding.Ceil);
        result.penaltyShares =
            Math.mulDiv(result.debtShares, configured.recoveryPenaltyBps, LibBasket.BPS, Math.Rounding.Ceil);
        if (result.debtShares + result.penaltyShares > result.collateralShares) {
            revert IStaticsBasketErrors.InvalidShares();
        }
        result.assets = configured.assets;
        uint256 length = result.assets.length;
        result.principals = new uint256[](length);
        bool hasPrincipal;
        for (uint256 i; i < length; ++i) {
            uint256 principal = Math.mulDiv(configured.bundleAmounts[i], result.debtShares, LibBasket.SHARE_SCALE);
            result.principals[i] = principal;
            hasPrincipal = hasPrincipal || principal != 0;
        }
        if (!hasPrincipal) revert ZeroPrincipal();
    }
}
