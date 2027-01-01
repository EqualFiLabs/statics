// SPDX-License-Identifier: BUSL-1.1
pragma solidity 0.8.33;

import {Math} from "@openzeppelin/contracts/utils/math/Math.sol";
import {IStaticsBasketToken} from "../interfaces/IStaticsBasketToken.sol";
import {IStaticsLending} from "../interfaces/IStaticsLending.sol";
import {LibBasket} from "./LibBasket.sol";
import {LibBasketCredit} from "./LibBasketCredit.sol";
import {LibBasketCreditRevenue} from "./LibBasketCreditRevenue.sol";
import {LibBasketHolderRewards} from "./LibBasketHolderRewards.sol";
import {LibLending} from "./LibLending.sol";
import {LibLoanSettlement} from "./LibLoanSettlement.sol";

library LibLoanRecovery {
    error LoanNotRecoverable(uint256 loanId, uint256 recoverableAt);

    struct RecoveryLeg {
        uint256 cost;
        uint256 entitlement;
        uint256 survivingRequirement;
        uint256 units;
    }

    struct RecoveryPreview {
        IStaticsLending.RecoveryQuote quote;
        uint256 previousLock;
        uint256[] released;
        uint256[] resultingEntitlement;
    }

    function quoteRecovery(uint256 loanId) internal view returns (IStaticsLending.RecoveryQuote memory) {
        LibLending.Loan memory current = LibLending.requireLoan(loanId);
        return _preview(loanId, current, LibBasket.requireBasket(current.basketId)).quote;
    }

    function recover(uint256 loanId, address caller) internal {
        LibLending.Loan memory current = LibLending.requireLoan(loanId);
        uint256 recoverableAt = uint256(current.maturity) + LibLending.RECOVERY_GRACE_PERIOD;
        if (block.timestamp <= recoverableAt) revert LoanNotRecoverable(loanId, recoverableAt);

        LibBasket.Basket storage configured = LibBasket.requireBasket(current.basketId);
        RecoveryPreview memory prepared = _preview(loanId, current, configured);
        _settleRecovery(loanId, current, prepared);
        LibLoanSettlement.closeSettledLoan(loanId, current, configured.assets);
        LibBasketCredit.applyWalletLock(
            current.basketId,
            current.borrower,
            configured.token,
            prepared.previousLock,
            prepared.quote.resultingLockedShares,
            prepared.quote.burnShares
        );
        _distributePenalties(loanId, caller, current, prepared.quote);
        LibBasketCredit.enforceImpairmentUnchanged(current.basketId, prepared.quote.impairmentMask);
        emit IStaticsLending.LoanRecovered(
            loanId, current.borrower, current.basketId, caller, prepared.quote.burnShares, prepared.quote.unlockedShares
        );
    }

    function _preview(uint256 loanId, LibLending.Loan memory current, LibBasket.Basket storage configured)
        private
        view
        returns (RecoveryPreview memory prepared)
    {
        IStaticsLending.RecoveryQuote memory result = prepared.quote;
        result.recoverableAt = uint256(current.maturity) + LibLending.RECOVERY_GRACE_PERIOD;
        result.impairmentMask = LibBasket.basketStorage().impairedAssets[current.basketId];
        result.assets = configured.assets;
        prepared.previousLock = IStaticsBasketToken(configured.token).lockedBalanceOf(current.borrower);

        uint256 count = result.assets.length;
        RecoveryLeg[] memory legs = new RecoveryLeg[](count);
        result.callerAmounts = new uint256[](count);
        result.protocolAmounts = new uint256[](count);
        result.freeBacking = new uint256[](count);
        prepared.released = new uint256[](count);
        prepared.resultingEntitlement = new uint256[](count);
        uint256 lotsToBurn = 0;
        for (uint256 i; i < count; ++i) {
            if (result.impairmentMask & (1 << i) != 0) continue;
            RecoveryLeg memory leg = _recoveryLeg(loanId, current, configured, i, result);
            legs[i] = leg;
            lotsToBurn = Math.max(lotsToBurn, LibBasketCredit.lotsRequired(leg.cost, leg.entitlement, leg.units));
        }

        uint256 lockedLots = 0;
        for (uint256 i; i < count; ++i) {
            RecoveryLeg memory leg = legs[i];
            if (leg.units == 0) continue;
            uint256 released = lotsToBurn * leg.units;
            uint256 entitlement = leg.entitlement + released - leg.cost;
            prepared.released[i] = released;
            prepared.resultingEntitlement[i] = entitlement;
            result.freeBacking[i] = LibBasketCredit.positiveDifference(entitlement, leg.survivingRequirement);
            lockedLots =
                Math.max(lockedLots, LibBasketCredit.lotsRequired(leg.survivingRequirement, entitlement, leg.units));
        }

        uint256 increment = configured.creditIncrement;
        result.burnShares = lotsToBurn * increment;
        result.resultingLockedShares = lockedLots * increment;
        result.unlockedShares = prepared.previousLock - result.burnShares - result.resultingLockedShares;
    }

    function _recoveryLeg(
        uint256 loanId,
        LibLending.Loan memory current,
        LibBasket.Basket storage configured,
        uint256 index,
        IStaticsLending.RecoveryQuote memory result
    ) private view returns (RecoveryLeg memory leg) {
        LibLending.LendingStorage storage ls = LibLending.lendingStorage();
        address asset = result.assets[index];
        LibLending.WalletAsset storage wallet = ls.walletAssets[current.basketId][current.borrower][asset];
        uint256 principal = ls.principals[loanId][asset];
        leg.cost = LibBasketCredit.recoveryCost(principal, configured.recoveryPenaltyBps);
        leg.entitlement = wallet.entitlement;
        leg.survivingRequirement = wallet.requiredBacking
            - LibBasketCredit.requiredBacking(principal, configured.ltvBps, configured.recoveryPenaltyBps);
        leg.units = LibBasketCredit.unitsPerIncrement(configured.bundleAmounts[index], configured.creditIncrement);
        uint256 penalty = leg.cost - principal;
        uint256 callerAmount = Math.mulDiv(penalty, LibLending.RECOVERY_CALLER_SHARE_BPS, LibBasket.BPS);
        result.callerAmounts[index] = callerAmount;
        result.protocolAmounts[index] = penalty - callerAmount;
    }

    function _settleRecovery(uint256 loanId, LibLending.Loan memory current, RecoveryPreview memory prepared) private {
        LibLending.LendingStorage storage ls = LibLending.lendingStorage();
        for (uint256 i; i < prepared.quote.assets.length; ++i) {
            address asset = prepared.quote.assets[i];
            uint256 principal = ls.principals[loanId][asset];
            if (prepared.quote.impairmentMask & (1 << i) != 0) continue;
            if (principal != 0 || prepared.released[i] != 0) {
                LibLending.WalletAsset storage wallet = ls.walletAssets[current.basketId][current.borrower][asset];
                LibLoanSettlement.settlePrincipal(
                    loanId, current, wallet, asset, 0, prepared.resultingEntitlement[i], prepared.released[i]
                );
            }
        }
    }

    function _distributePenalties(
        uint256 loanId,
        address caller,
        LibLending.Loan memory current,
        IStaticsLending.RecoveryQuote memory quote_
    ) private {
        LibBasketHolderRewards.FeeSettlement memory fees = LibBasketHolderRewards.feeSettlement(current.basketId);
        for (uint256 i; i < quote_.assets.length; ++i) {
            uint256 callerAmount = quote_.callerAmounts[i];
            uint256 protocolAmount = quote_.protocolAmounts[i];
            if ((callerAmount | protocolAmount) == 0) continue;
            address asset = quote_.assets[i];
            if (callerAmount != 0) LibBasketCredit.pushExact(fees.sourceAccount, asset, caller, callerAmount);
            LibBasketCreditRevenue.accrue(
                fees, loanId, asset, i, IStaticsLending.BasketCreditFeeKind.Recovery, protocolAmount
            );
            emit IStaticsLending.RecoveryPenaltyDistributed(
                loanId, current.borrower, current.basketId, asset, callerAmount, callerAmount, protocolAmount
            );
        }
    }
}
