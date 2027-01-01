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
import {ReentrancyGuard} from "@openzeppelin/contracts/utils/ReentrancyGuard.sol";
import {IStaticsLending} from "../interfaces/IStaticsLending.sol";
import {StaticsBasketToken} from "../tokens/StaticsBasketToken.sol";
import {LibBasket} from "../libraries/LibBasket.sol";
import {LibBasketCreditQuote} from "../libraries/LibBasketCreditQuote.sol";
import {LibBasketCreditRevenue} from "../libraries/LibBasketCreditRevenue.sol";
import {LibBasketHolderRewards} from "../libraries/LibBasketHolderRewards.sol";
import {LibCustody} from "../libraries/LibCustody.sol";
import {LibDiamond} from "../libraries/LibDiamond.sol";
import {LibLending} from "../libraries/LibLending.sol";
import {LibLoanOrigination} from "../libraries/LibLoanOrigination.sol";
import {LibLoanRecovery} from "../libraries/LibLoanRecovery.sol";
import {LibLoanSettlement} from "../libraries/LibLoanSettlement.sol";
import {LibPackedAmounts} from "../libraries/LibPackedAmounts.sol";

contract LendingFacet is IStaticsLending, ReentrancyGuard {
    error LoanNotRecoverable(uint256 loanId, uint256 recoverableAt);

    struct RecoveryContext {
        uint256 loanId;
        LibBasketHolderRewards.FeeSettlement fees;
    }

    function setBasketCreditFeeAllocation(uint16 basketHolderShareBps, uint16 staticsStakerShareBps) external {
        LibDiamond.enforceIsContractOwner();
        LibBasketCreditRevenue.setAllocation(basketHolderShareBps, staticsStakerShareBps);
    }

    function basketCreditFeeAllocation()
        external
        view
        returns (uint16 basketHolderShareBps, uint16 staticsStakerShareBps)
    {
        return LibBasketCreditRevenue.allocation();
    }

    function borrow(uint256 basketId, uint256 sharesIn, address receiver)
        external
        nonReentrant
        returns (uint256 loanId, uint256[] memory principals)
    {
        LibLoanOrigination.OriginationRequest memory request = LibLoanOrigination.OriginationRequest({
            basketId: basketId,
            sharesIn: sharesIn,
            borrower: msg.sender,
            eventReceiver: receiver,
            principalReceiver: receiver
        });
        return LibLoanOrigination.originate(request);
    }

    function _borrowSelective(Draw calldata draw, address receiver)
        internal
        returns (uint256 loanId, uint256[] memory net)
    {
        return LibLoanOrigination.originateSelective(
            draw, LibLoanOrigination.DrawRecipients(msg.sender, receiver, receiver)
        );
    }

    function _quoteSelectiveBorrow(address borrower, Draw calldata draw)
        internal
        view
        returns (SelectiveBorrowQuote memory)
    {
        return LibBasketCreditQuote.quoteBorrow(borrower, draw);
    }

    function _repaySelective(uint256 loanId, bytes calldata amounts) internal {
        LibLoanSettlement.repaySelective(
            loanId, msg.sender, LibLoanSettlement.validateRepayment(loanId, amounts), false
        );
    }

    function _offsetSelective(uint256 loanId, bytes calldata amounts) internal {
        LibLoanSettlement.offsetSelective(loanId, msg.sender, amounts);
    }

    function _claimReleased(uint256 basketId, address asset, uint256 amount) internal {
        LibLoanSettlement.claimReleased(basketId, msg.sender, asset, amount);
    }

    function _walletCredit(uint256 basketId, address borrower) internal view returns (WalletCredit memory) {
        return LibBasketCreditQuote.walletCredit(basketId, borrower);
    }

    function _extendSelective(uint256 loanId, bytes calldata grossFees) internal returns (uint256[] memory received) {
        LibLending.Loan storage current = LibLending.requireLoan(loanId);
        uint256 length = LibBasket.requireBasket(current.basketId).assets.length;
        return LibLoanSettlement.extendSelective(loanId, msg.sender, LibPackedAmounts.decode(grossFees, length), false);
    }

    function _syncCreditLock(uint256 basketId, address borrower) internal returns (uint256 locked) {
        return LibLoanSettlement.refreshWalletLock(basketId, borrower, LibBasket.requireBasket(basketId).token);
    }

    function _requiredCreditLock(uint256 basketId, address borrower) internal view returns (uint256 locked) {
        return LibLending.requiredCreditLock(basketId, borrower);
    }

    function _closeImpaired(uint256 loanId) internal {
        LibLoanSettlement.closeImpaired(loanId);
    }

    function _activeOutstandingPrincipal(uint256 basketId, address asset) internal view returns (uint256) {
        return LibLending.activePrincipal(basketId, asset);
    }

    function _recoverSelective(uint256 loanId) internal {
        LibLoanRecovery.recover(loanId, msg.sender);
    }

    function _quoteSelectiveRecovery(uint256 loanId) internal view returns (SelectiveRecoveryQuote memory) {
        return LibLoanRecovery.quoteRecovery(loanId);
    }

    function _selectiveLoan(uint256 loanId) internal view returns (SelectiveLoanView memory) {
        return LibBasketCreditQuote.loan(loanId);
    }

    function repay(uint256 loanId) external nonReentrant {
        LibLoanSettlement.repay(loanId, msg.sender, new uint256[](0), false);
    }

    function extend(uint256 loanId, bytes calldata packedGrossAmountsIn)
        external
        nonReentrant
        returns (uint256[] memory receivedAmounts)
    {
        LibLending.Loan storage current = LibLoanSettlement.requireExtension(loanId, msg.sender);
        uint256 length = LibBasket.basketStorage().baskets[current.basketId].assets.length;
        uint256[] memory gross = LibPackedAmounts.decode(packedGrossAmountsIn, length);
        return LibLoanSettlement.extend(loanId, msg.sender, current, gross, false);
    }

    function recover(uint256 loanId) external nonReentrant {
        LibLending.LendingStorage storage ls = LibLending.lendingStorage();
        LibLending.Loan memory current = LibLoanSettlement.requireLoan(ls, loanId);
        LibBasket.BasketStorage storage bs = LibBasket.basketStorage();
        LibBasket.Basket storage configured = LibBasket.requireBasket(current.basketId);
        RecoveryQuote memory quoted = _quoteRecovery(ls, loanId, current, configured);
        if (block.timestamp <= quoted.recoverableAt) {
            revert LoanNotRecoverable(loanId, quoted.recoverableAt);
        }

        delete ls.loans[loanId];
        StaticsBasketToken(configured.token).closeCredit(current.borrower, current.collateralShares, quoted.burnShares);
        RecoveryContext memory context = RecoveryContext(loanId, LibBasketHolderRewards.feeSettlement(current.basketId));
        uint256 length = configured.assets.length;
        for (uint256 i; i < length; ++i) {
            _recoverAsset(ls, bs, configured, quoted, context, i);
        }
        emit LoanRecovered(loanId, current.borrower, msg.sender, quoted.burnShares, quoted.unlockedShares);
    }

    function _recoverAsset(
        LibLending.LendingStorage storage ls,
        LibBasket.BasketStorage storage bs,
        LibBasket.Basket storage configured,
        RecoveryQuote memory quoted,
        RecoveryContext memory context,
        uint256 index
    ) private {
        address asset = configured.assets[index];
        uint256 basketId = context.fees.basketId;
        if (bs.impairedAssets[basketId] & (uint256(1) << index) != 0) {
            LibLoanSettlement.writeOffPrincipal(ls, context.loanId, basketId, asset);
            return;
        }
        uint256 principal = ls.principals[context.loanId][asset];
        ls.outstandingPrincipal[basketId][asset] -= principal;
        delete ls.principals[context.loanId][asset];
        uint256 callerAmount = quoted.callerAmounts[index];
        uint256 protocolAmount = quoted.protocolAmounts[index];
        uint256 reclassified = callerAmount + protocolAmount;
        uint256 available = bs.vaultBalances[basketId][asset];
        if (reclassified > available) {
            revert LibLoanOrigination.InsufficientVaultBalance(asset, reclassified, available);
        }
        bs.vaultBalances[basketId][asset] = available - reclassified;
        uint256 callerReceived;
        if (callerAmount != 0) {
            (, callerReceived) =
                LibCustody.pushReserved(context.fees.sourceAccount, asset, msg.sender, callerAmount, callerAmount);
        }
        LibBasketCreditRevenue.accrue(context.fees, context.loanId, asset, BasketCreditFeeKind.Recovery, protocolAmount);
        emit RecoveryPenaltyDistributed(context.loanId, asset, callerAmount, callerReceived, protocolAmount);
    }

    function quoteBorrow(uint256 basketId, uint256 sharesIn) external view returns (BorrowQuote memory result) {
        LibBasket.Basket storage configured = LibBasket.requireBasket(basketId);
        return LibLoanOrigination.quote(configured, sharesIn);
    }

    function quoteRecovery(uint256 loanId) external view returns (RecoveryQuote memory result) {
        LibLending.LendingStorage storage ls = LibLending.lendingStorage();
        LibLending.Loan memory current = LibLoanSettlement.requireLoan(ls, loanId);
        LibBasket.Basket storage configured = LibBasket.requireBasket(current.basketId);
        return _quoteRecovery(ls, loanId, current, configured);
    }

    function quoteExtension(uint256 loanId)
        external
        view
        returns (address[] memory assets, uint256[] memory requiredFees)
    {
        LibLending.LendingStorage storage ls = LibLending.lendingStorage();
        LibLending.Loan storage current = LibLoanSettlement.requireLoan(ls, loanId);
        LibBasket.Basket storage configured = LibBasket.requireBasket(current.basketId);
        assets = configured.assets;
        requiredFees = LibLoanSettlement.extensionAmounts(loanId, configured);
    }

    function loan(uint256 loanId) external view returns (LoanView memory result) {
        LibLending.LendingStorage storage ls = LibLending.lendingStorage();
        LibLending.Loan storage current = LibLoanSettlement.requireLoan(ls, loanId);
        LibBasket.Basket storage configured = LibBasket.requireBasket(current.basketId);
        uint256 length = configured.assets.length;
        uint256[] memory principals = new uint256[](length);
        for (uint256 i; i < length; ++i) {
            principals[i] = ls.principals[loanId][configured.assets[i]];
        }
        result = LoanView({
            borrower: current.borrower,
            basketId: current.basketId,
            collateralShares: current.collateralShares,
            feeShares: current.feeShares,
            debtShares: current.debtShares,
            penaltyShares: current.penaltyShares,
            maturity: current.maturity,
            assets: configured.assets,
            principals: principals
        });
    }

    function outstandingPrincipal(uint256 basketId, address asset) external view returns (uint256) {
        return LibLending.lendingStorage().outstandingPrincipal[basketId][asset];
    }

    function recoveryGracePeriod() external pure returns (uint256) {
        return LibLending.RECOVERY_GRACE_PERIOD;
    }

    function _quoteRecovery(
        LibLending.LendingStorage storage ls,
        uint256 loanId,
        LibLending.Loan memory current,
        LibBasket.Basket storage configured
    ) private view returns (RecoveryQuote memory result) {
        result.recoverableAt =
            uint256(current.maturity) + LibLending.RECOVERY_GRACE_PERIOD;
        result.burnShares = current.debtShares + current.penaltyShares;
        result.unlockedShares = current.collateralShares - result.burnShares;
        result.assets = configured.assets;
        uint256 length = result.assets.length;
        result.callerAmounts = new uint256[](length);
        result.protocolAmounts = new uint256[](length);
        uint256 supply = IERC20(configured.token).totalSupply();
        uint256 impairedMask = LibBasket.basketStorage().impairedAssets[current.basketId];
        for (uint256 i; i < length; ++i) {
            if (impairedMask & (uint256(1) << i) != 0) continue;
            uint256 backingRemoved = LibBasket.backingReduction(configured.bundleAmounts[i], supply, result.burnShares);
            uint256 penaltyAmount = backingRemoved - ls.principals[loanId][result.assets[i]];
            uint256 callerAmount = Math.mulDiv(penaltyAmount, LibLending.RECOVERY_CALLER_SHARE_BPS, LibBasket.BPS);
            result.callerAmounts[i] = callerAmount;
            result.protocolAmounts[i] = penaltyAmount - callerAmount;
        }
    }
}
