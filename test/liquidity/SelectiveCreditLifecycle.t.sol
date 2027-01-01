// SPDX-License-Identifier: BUSL-1.1
pragma solidity 0.8.33;

import {IStaticsBasketErrors} from "../../src/interfaces/IStaticsBasketErrors.sol";
import {IStaticsLending} from "../../src/interfaces/IStaticsLending.sol";
import {LibBasketCreditQuote} from "../../src/libraries/LibBasketCreditQuote.sol";
import {LibGovernance} from "../../src/libraries/LibGovernance.sol";
import {LibLending} from "../../src/libraries/LibLending.sol";
import {LibLoanRecovery} from "../../src/libraries/LibLoanRecovery.sol";
import {LibLoanSettlement} from "../../src/libraries/LibLoanSettlement.sol";
import {LibPackedAmounts} from "../../src/libraries/LibPackedAmounts.sol";
import {StaticsBasketToken} from "../../src/tokens/StaticsBasketToken.sol";
import {StaticsTestBase} from "../helpers/StaticsTestBase.sol";

contract SelectiveCreditLifecycleTest is StaticsTestBase {
    IStaticsLending private credit;
    StaticsBasketToken private token;
    uint256 private basketId;

    function setUp() public override {
        super.setUp();
        address tokenAddress;
        (basketId, tokenAddress) = _createDefaultBasket(0, 0);
        token = StaticsBasketToken(tokenAddress);
        credit = lending;
        uint256[] memory inputs = baskets.quoteMint(basketId, 100 ether);
        _fundAndApprove(alice, inputs[0], inputs[1]);
        vm.prank(alice);
        baskets.mint(basketId, 100 ether, alice, LibPackedAmounts.pack(inputs));
    }

    function testLoanAndWalletEventsReconstructOpenAndFinalSettlement() public {
        IStaticsLending.Draw memory draw = IStaticsLending.Draw(basketId, false, 0, _packed(10 ether, 0), 100 ether, "");
        IStaticsLending.BorrowQuote memory quoted = lending.quoteBorrow(alice, draw);
        vm.expectEmit(true, true, true, true, address(diamond));
        emit IStaticsLending.LoanPrincipalChanged(0, alice, basketId, address(assetA), 0, 10 ether);
        vm.expectEmit(true, true, false, true, address(diamond));
        emit IStaticsLending.WalletCreditLockChanged(basketId, alice, 0, quoted.resultingLockedShares, 0);
        vm.expectEmit(true, true, true, true, address(diamond));
        emit IStaticsLending.LoanDrawn(0, alice, basketId, alice, false, quoted.maturity);
        vm.prank(alice);
        lending.borrow(draw, alice);

        _fundAndApprove(bob, 10 ether, 0);
        vm.expectEmit(true, true, true, true, address(diamond));
        emit IStaticsLending.LoanPrincipalChanged(0, alice, basketId, address(assetA), 10 ether, 0);
        vm.expectEmit(true, true, false, true, address(diamond));
        emit IStaticsLending.WalletCreditLockChanged(basketId, alice, quoted.resultingLockedShares, 0, 0);
        vm.expectEmit(true, true, true, true, address(diamond));
        emit IStaticsLending.LoanRepaid(0, alice, basketId, bob);
        vm.expectEmit(true, true, true, true, address(diamond));
        emit IStaticsLending.LoanClosed(0, alice, basketId);
        vm.prank(bob);
        lending.repay(0, _packed(10 ether, 0));
    }

    function testThirdPartyPartiallyRepaysAfterGraceAndClosesOnlyItsTargetLoan() public {
        uint256 first = _borrow(10 ether, 0);
        uint256 sibling = _borrow(0, 10 ether);
        uint256 initialLock = token.lockedBalanceOf(alice);
        uint256 vault = baskets.vaultBalance(basketId, address(assetA));
        vm.warp(uint256(lending.loan(first).maturity) + lending.recoveryGracePeriod() + 1);
        _fundAndApprove(bob, 10 ether, 0);

        vm.prank(bob);
        credit.repay(first, _packed(4 ether, 0));
        assertEq(baskets.vaultBalance(basketId, address(assetA)), vault + 4 ether);
        assertEq(lending.loan(first).principals[0], 6 ether);
        assertEq(lending.loan(sibling).principals[1], 10 ether);
        assertLt(token.lockedBalanceOf(alice), initialLock);
        assertEq(token.lockedBalanceOf(bob), 0);

        vm.prank(bob);
        credit.repay(first, _packed(6 ether, 0));
        assertEq(baskets.vaultBalance(basketId, address(assetA)), vault + 10 ether);
        assertEq(lending.outstandingPrincipal(basketId, address(assetA)), 0);
        assertEq(token.balanceOf(alice), 100 ether);
        assertGt(token.lockedBalanceOf(alice), 0);
        assertEq(lending.loan(sibling).principals[1], 10 ether);
        vm.expectRevert(abi.encodeWithSelector(LibLending.LoanNotFound.selector, first));
        credit.repay(first, _packed(1, 0));
    }

    function testOverpaymentInOneLegRejectsTheWholePayment() public {
        uint256 loanId = _borrow(10 ether, 10 ether);
        _fundAndApprove(bob, 30 ether, 30 ether);
        uint256 beforeA = assetA.balanceOf(bob);
        uint256 beforeB = assetB.balanceOf(bob);
        uint256 beforeLock = token.lockedBalanceOf(alice);
        vm.prank(bob);
        vm.expectRevert(
            abi.encodeWithSelector(
                LibLoanSettlement.LoanPaymentExceedsPrincipal.selector, address(assetB), 10 ether + 1, 10 ether
            )
        );
        credit.repay(loanId, _packed(1 ether, 10 ether + 1));
        vm.expectRevert(LibLoanSettlement.EmptyLoanPayment.selector);
        credit.repay(loanId, _packed(0, 0));
        assertEq(assetA.balanceOf(bob), beforeA);
        assertEq(assetB.balanceOf(bob), beforeB);
        assertEq(token.lockedBalanceOf(alice), beforeLock);
        assertEq(lending.loan(loanId).principals[0], 10 ether);
        assertEq(lending.loan(loanId).principals[1], 10 ether);
    }

    function testDirectPackedPaymentsPreserveValidationOrder() public {
        vm.expectRevert(abi.encodeWithSelector(LibLending.LoanNotFound.selector, 0));
        credit.repay(0, hex"01");
        vm.expectRevert(abi.encodeWithSelector(LibLending.LoanNotFound.selector, 0));
        credit.extend(0, hex"01");

        uint256 loanId = _borrow(10 ether, 0);
        governance.pause(LibGovernance.PAUSE_EXTEND);
        vm.prank(bob);
        vm.expectRevert(LibPackedAmounts.InvalidPackedAmounts.selector);
        credit.repay(loanId, hex"01");
        vm.prank(bob);
        vm.expectRevert(LibPackedAmounts.InvalidPackedAmounts.selector);
        credit.extend(loanId, hex"01");

        vm.prank(bob);
        vm.expectRevert(abi.encodeWithSelector(IStaticsBasketErrors.ActionPaused.selector, LibGovernance.PAUSE_EXTEND));
        credit.extend(loanId, _packed(0.025 ether, 0));
        assertEq(lending.loan(loanId).principals[0], 10 ether);
    }

    function testExtensionAtMaturityUsesOutstandingPrincipalAndChangesOnlyOneId() public {
        uint256 first = _borrow(10 ether, 0);
        uint256 sibling = _borrow(0, 10 ether);
        uint40 maturity = lending.loan(first).maturity;
        vm.prank(alice);
        credit.repay(first, _packed(4 ether, 0));
        vm.warp(maturity);

        IStaticsLending.Draw memory increase =
            IStaticsLending.Draw(basketId, true, first, _packed(1 ether, 0), 100 ether, "");
        vm.prank(alice);
        vm.expectRevert(abi.encodeWithSelector(LibBasketCreditQuote.LoanExpired.selector, first, maturity));
        credit.borrow(increase, alice);

        (, uint256[] memory fees) = lending.quoteExtension(first);
        assertEq(fees[0], 0.015 ether);
        assertEq(fees[1], 0);
        uint256 beforeLock = token.lockedBalanceOf(alice);
        bytes memory gross = LibPackedAmounts.pack(fees);
        vm.prank(bob);
        vm.expectRevert(abi.encodeWithSelector(LibLoanSettlement.UnauthorizedBorrower.selector, first, bob));
        credit.extend(first, gross);
        vm.prank(alice);
        assertEq(credit.extend(first, gross), fees);
        assertEq(lending.loan(first).maturity, maturity + 30 days);
        assertEq(lending.loan(sibling).maturity, maturity);
        assertEq(lending.loan(first).principals[0], 6 ether);
        assertEq(token.lockedBalanceOf(alice), beforeLock);

        vm.warp(uint256(maturity) + 1);
        vm.prank(alice);
        vm.expectRevert(abi.encodeWithSelector(LibLoanSettlement.LoanExpired.selector, sibling, maturity));
        credit.extend(sibling, _packed(0, 0.025 ether));
    }

    function testRecoveryEnforcesStrictGraceAndPaysOnlyTheActualPenalty() public {
        uint256 first = _borrow(19 ether, 0);
        uint256 sibling = _borrow(0, 10 ether);
        IStaticsLending.RecoveryQuote memory preview = credit.quoteRecovery(first);
        assertEq(preview.burnShares, 9.975 ether);
        assertEq(preview.unlockedShares, 0.025 ether);
        assertEq(preview.callerAmounts[0], 0.19 ether);
        assertEq(preview.protocolAmounts[0], 0.76 ether);
        assertEq(preview.callerAmounts[1], 0);
        assertEq(preview.protocolAmounts[1], 0);
        vm.warp(preview.recoverableAt);
        vm.expectRevert(
            abi.encodeWithSelector(LibLoanRecovery.LoanNotRecoverable.selector, first, preview.recoverableAt)
        );
        credit.recover(first);

        vm.warp(preview.recoverableAt + 1);
        uint256 supplyBefore = token.totalSupply();
        vm.prank(bob);
        credit.recover(first);
        assertEq(supplyBefore - token.totalSupply(), preview.burnShares);
        assertEq(assetA.balanceOf(bob), preview.callerAmounts[0]);
        assertEq(assetB.balanceOf(bob), 0);
        assertEq(credit.loan(sibling).principals[1], 10 ether);
        assertEq(credit.loan(sibling).maturity + lending.recoveryGracePeriod(), preview.recoverableAt);
        vm.expectRevert(abi.encodeWithSelector(LibLending.LoanNotFound.selector, first));
        credit.recover(first);

        // The first burn released enough B to settle the sibling without another burn.
        preview = credit.quoteRecovery(sibling);
        assertEq(preview.burnShares, 0);
        assertEq(preview.callerAmounts[1], 0.1 ether);
        supplyBefore = token.totalSupply();
        vm.prank(bob);
        credit.recover(sibling);
        assertEq(token.totalSupply(), supplyBefore);
        assertEq(assetB.balanceOf(bob), 0.1 ether);
        assertEq(credit.walletCredit(basketId, alice).freeBacking[1], 39.375 ether);
    }

    function _borrow(uint256 first, uint256 second) private returns (uint256 loanId) {
        IStaticsLending.Draw memory draw =
            IStaticsLending.Draw(basketId, false, 0, _packed(first, second), 100 ether, "");
        vm.prank(alice);
        (loanId,) = credit.borrow(draw, alice);
    }

    function _packed(uint256 first, uint256 second) private pure returns (bytes memory) {
        uint256[] memory amounts = new uint256[](2);
        amounts[0] = first;
        amounts[1] = second;
        return LibPackedAmounts.pack(amounts);
    }
}
