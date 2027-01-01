// SPDX-License-Identifier: BUSL-1.1
// ============================================================================
//                              STATICS PROTOCOL
//                         Markets that work for you.
//                       https://staticsprotocol.com
//                              EqualFi Labs
// ============================================================================
pragma solidity 0.8.33;

import {IERC20} from "@openzeppelin/contracts/token/ERC20/IERC20.sol";
import {IStaticsBasketErrors} from "../interfaces/IStaticsBasketErrors.sol";
import {IStaticsLending} from "../interfaces/IStaticsLending.sol";
import {LibBasket} from "./LibBasket.sol";
import {LibBasketCredit} from "./LibBasketCredit.sol";
import {LibBasketCreditQuote} from "./LibBasketCreditQuote.sol";
import {LibBasketCreditRevenue} from "./LibBasketCreditRevenue.sol";
import {LibBasketHolderRewards} from "./LibBasketHolderRewards.sol";
import {LibLending} from "./LibLending.sol";
import {LibLoanSettlement} from "./LibLoanSettlement.sol";
import {LibPackedAmounts} from "./LibPackedAmounts.sol";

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
        _validateRecipients(recipients);
        LibBasket.Basket storage configured = LibBasket.requireBasket(draw.basketId);
        LibBasketCreditQuote.DrawPreview memory preview =
            LibBasketCreditQuote.authorizeBorrow(recipients.borrower, draw, configured);
        return _originate(draw, recipients, configured, preview);
    }

    function originateToZap(
        IStaticsLending.Draw calldata draw,
        DrawRecipients memory recipients,
        LibBasket.Basket storage configured
    ) internal returns (uint256 loanId, uint256[] memory net, uint256[] memory startingBalances) {
        LibBasketCreditQuote.DrawTerms memory terms;
        uint256 count = configured.assets.length;
        terms.gross = LibPackedAmounts.decode(draw.gross, count);
        startingBalances = new uint256[](count);
        for (uint256 i; i < count; ++i) {
            if (terms.gross[i] != 0) {
                startingBalances[i] = IERC20(configured.assets[i]).balanceOf(recipients.principalReceiver);
            }
        }
        _validateRecipients(recipients);
        LibBasketCreditQuote.DrawPreview memory preview =
            LibBasketCreditQuote.authorizeDecodedBorrow(recipients.borrower, draw, configured, terms);
        (loanId, net) = _originate(draw, recipients, configured, preview);
    }

    function _validateRecipients(DrawRecipients memory recipients) private view {
        if (recipients.eventReceiver == address(0) || recipients.principalReceiver == address(this)) {
            revert IStaticsBasketErrors.InvalidReceiver();
        }
    }

    function _originate(
        IStaticsLending.Draw calldata draw,
        DrawRecipients memory recipients,
        LibBasket.Basket storage configured,
        LibBasketCreditQuote.DrawPreview memory preview
    ) private returns (uint256 loanId, uint256[] memory net) {
        loanId = draw.increase
            ? draw.loanId
            : LibLending.openLoan(draw.basketId, recipients.borrower, preview.quote.maturity);

        _recordDraw(loanId, preview);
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

    function _recordDraw(uint256 loanId, LibBasketCreditQuote.DrawPreview memory preview) private {
        LibLending.LendingStorage storage ls = LibLending.lendingStorage();
        LibLending.Loan memory current = LibLending.requireLoan(loanId);
        for (uint256 i; i < preview.quote.assets.length; ++i) {
            if (preview.quote.gross[i] == 0) continue;
            address asset = preview.quote.assets[i];
            LibLending.WalletAsset storage wallet = ls.walletAssets[current.basketId][current.borrower][asset];
            LibLoanSettlement.settlePrincipal(
                loanId, current, wallet, asset, preview.quote.principals[i], wallet.entitlement, 0
            );
            ls.feeRemainders[loanId][asset] = preview.feeRemainders[i];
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
                fees, loanId, asset, i, IStaticsLending.BasketCreditFeeKind.Origination, quote_.fees[i]
            );
            if (receiver != address(0)) LibBasketCredit.pushExact(fees.sourceAccount, asset, receiver, quote_.net[i]);
        }
    }
}
