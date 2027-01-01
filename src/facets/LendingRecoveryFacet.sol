// SPDX-License-Identifier: BUSL-1.1
// ============================================================================
//                              STATICS PROTOCOL
//                         Markets that work for you.
//                       https://staticsprotocol.com
//                              EqualFi Labs
// ============================================================================
pragma solidity 0.8.33;

import {ReentrancyGuard} from "@openzeppelin/contracts/utils/ReentrancyGuard.sol";
import {IStaticsLending} from "../interfaces/IStaticsLending.sol";
import {LibBasket} from "../libraries/LibBasket.sol";
import {LibBasketCreditQuote} from "../libraries/LibBasketCreditQuote.sol";
import {LibLending} from "../libraries/LibLending.sol";
import {LibLoanRecovery} from "../libraries/LibLoanRecovery.sol";
import {LibLoanSettlement} from "../libraries/LibLoanSettlement.sol";

contract LendingRecoveryFacet is ReentrancyGuard {
    function recover(uint256 loanId) external nonReentrant {
        LibLoanRecovery.recover(loanId, msg.sender);
    }

    function closeImpaired(uint256 loanId) external nonReentrant {
        LibLoanSettlement.closeImpaired(loanId);
    }

    function syncCreditLock(uint256 basketId, address borrower) external nonReentrant returns (uint256 locked) {
        return LibLoanSettlement.refreshWalletLock(basketId, borrower, LibBasket.requireBasket(basketId).token);
    }

    function quoteBorrow(address borrower, IStaticsLending.Draw calldata draw)
        external
        view
        returns (IStaticsLending.BorrowQuote memory result)
    {
        return LibBasketCreditQuote.quoteBorrow(borrower, draw);
    }

    function quoteRecovery(uint256 loanId) external view returns (IStaticsLending.RecoveryQuote memory result) {
        return LibLoanRecovery.quoteRecovery(loanId);
    }

    function quoteExtension(uint256 loanId) external view returns (address[] memory assets, uint256[] memory fees) {
        LibLending.Loan storage current = LibLending.requireLoan(loanId);
        LibBasket.Basket storage configured = LibBasket.requireBasket(current.basketId);
        LibBasket.enforceActive(configured, current.basketId);
        assets = configured.assets;
        fees = LibLoanSettlement.extensionAmounts(loanId, configured);
    }

    function loan(uint256 loanId) external view returns (IStaticsLending.LoanView memory result) {
        return LibBasketCreditQuote.loan(loanId);
    }

    function walletCredit(uint256 basketId, address borrower)
        external
        view
        returns (IStaticsLending.WalletCredit memory result)
    {
        return LibBasketCreditQuote.walletCredit(basketId, borrower);
    }

    function requiredCreditLock(uint256 basketId, address borrower) external view returns (uint256 locked) {
        return LibLending.requiredCreditLock(basketId, borrower);
    }

    function outstandingPrincipal(uint256 basketId, address asset) external view returns (uint256 activeGross) {
        return LibLending.activePrincipal(basketId, asset);
    }

    function recoveryGracePeriod() external pure returns (uint256) {
        return LibLending.RECOVERY_GRACE_PERIOD;
    }
}
