// SPDX-License-Identifier: BUSL-1.1
// ============================================================================
//                              STATICS PROTOCOL
//                         Markets that work for you.
//                       https://staticsprotocol.com
//                              EqualFi Labs
// ============================================================================
pragma solidity 0.8.33;

import {IStaticsBasketErrors} from "../interfaces/IStaticsBasketErrors.sol";
import {IStaticsLending} from "../interfaces/IStaticsLending.sol";
import {LibBasket} from "./LibBasket.sol";
import {LibBasketCredit} from "./LibBasketCredit.sol";
import {LibBasketCreditQuote} from "./LibBasketCreditQuote.sol";
import {LibBasketCreditRevenue} from "./LibBasketCreditRevenue.sol";
import {LibBasketHolderRewards} from "./LibBasketHolderRewards.sol";
import {LibLending} from "./LibLending.sol";

library LibLoanOrigination {
    struct DrawRecipients {
        address borrower;
        address eventReceiver;
        address principalReceiver;
    }

    function originate(IStaticsLending.Draw calldata draw, DrawRecipients memory recipients)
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
        IStaticsLending.BorrowQuote memory quote_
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
}
