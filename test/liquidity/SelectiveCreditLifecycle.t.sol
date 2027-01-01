// SPDX-License-Identifier: BUSL-1.1
pragma solidity 0.8.33;

import {IPoolManager} from "@uniswap/v4-core/src/interfaces/IPoolManager.sol";
import {MockRevertingERC20} from "../mocks/MockERC20.sol";
import {IStaticsLending} from "../../src/interfaces/IStaticsLending.sol";
import {LibBasketCreditQuote} from "../../src/libraries/LibBasketCreditQuote.sol";
import {LibLending} from "../../src/libraries/LibLending.sol";
import {LibLoanRecovery} from "../../src/libraries/LibLoanRecovery.sol";
import {LibLoanSettlement} from "../../src/libraries/LibLoanSettlement.sol";
import {LibPackedAmounts} from "../../src/libraries/LibPackedAmounts.sol";
import {StaticsBasketToken} from "../../src/tokens/StaticsBasketToken.sol";
import {SelectiveCreditTestFacet, SelectiveCreditTestTools} from "../helpers/SelectiveCreditTestFacet.sol";
import {StaticsTestBase} from "../helpers/StaticsTestBase.sol";

contract SelectiveCreditLifecycleTest is StaticsTestBase {
    SelectiveCreditTestFacet private credit;
    StaticsBasketToken private token;
    uint256 private basketId;

    function setUp() public override {
        super.setUp();
        assetB = new MockRevertingERC20();
        address tokenAddress;
        (basketId, tokenAddress) = _createDefaultBasket(0, 0);
        token = StaticsBasketToken(tokenAddress);
        credit = SelectiveCreditTestTools.install(address(diamond));
        uint256[] memory inputs = baskets.quoteMint(basketId, 100 ether);
        _fundAndApprove(alice, inputs[0], inputs[1]);
        vm.prank(alice);
        baskets.mint(basketId, 100 ether, alice, LibPackedAmounts.pack(inputs));
    }

    function testThirdPartyPartiallyRepaysAfterGraceAndClosesOnlyItsTargetLoan() public {
        uint256 first = _borrow(10 ether, 0);
        uint256 sibling = _borrow(0, 10 ether);
        uint256 initialLock = token.lockedBalanceOf(alice);
        uint256 vault = baskets.vaultBalance(basketId, address(assetA));
        vm.warp(uint256(lending.loan(first).maturity) + lending.recoveryGracePeriod() + 1);
        _fundAndApprove(bob, 10 ether, 0);

        vm.prank(bob);
        credit.repaySelective(first, _packed(4 ether, 0));
        assertEq(baskets.vaultBalance(basketId, address(assetA)), vault + 4 ether);
        assertEq(lending.loan(first).principals[0], 6 ether);
        assertEq(lending.loan(sibling).principals[1], 10 ether);
        assertLt(token.lockedBalanceOf(alice), initialLock);
        assertEq(token.lockedBalanceOf(bob), 0);

        vm.prank(bob);
        credit.repaySelective(first, _packed(6 ether, 0));
        assertEq(baskets.vaultBalance(basketId, address(assetA)), vault + 10 ether);
        assertEq(lending.outstandingPrincipal(basketId, address(assetA)), 0);
        assertEq(token.balanceOf(alice), 100 ether);
        assertGt(token.lockedBalanceOf(alice), 0);
        assertEq(lending.loan(sibling).principals[1], 10 ether);
        vm.expectRevert(abi.encodeWithSelector(LibLending.LoanNotFound.selector, first));
        credit.repaySelective(first, _packed(1, 0));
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
        credit.repaySelective(loanId, _packed(1 ether, 10 ether + 1));
        vm.expectRevert(LibLoanSettlement.EmptyLoanPayment.selector);
        credit.repaySelective(loanId, _packed(0, 0));
        assertEq(assetA.balanceOf(bob), beforeA);
        assertEq(assetB.balanceOf(bob), beforeB);
        assertEq(token.lockedBalanceOf(alice), beforeLock);
        assertEq(lending.loan(loanId).principals[0], 10 ether);
        assertEq(lending.loan(loanId).principals[1], 10 ether);
    }

    function testExtensionAtMaturityUsesOutstandingPrincipalAndChangesOnlyOneId() public {
        uint256 first = _borrow(10 ether, 0);
        uint256 sibling = _borrow(0, 10 ether);
        uint40 maturity = lending.loan(first).maturity;
        vm.prank(alice);
        credit.repaySelective(first, _packed(4 ether, 0));
        vm.warp(maturity);

        IStaticsLending.Draw memory increase =
            IStaticsLending.Draw(basketId, true, first, _packed(1 ether, 0), 100 ether, "");
        vm.prank(alice);
        vm.expectRevert(abi.encodeWithSelector(LibBasketCreditQuote.LoanExpired.selector, first, maturity));
        credit.borrowSelective(increase, alice);

        (, uint256[] memory fees) = lending.quoteExtension(first);
        assertEq(fees[0], 0.015 ether);
        assertEq(fees[1], 0);
        uint256 beforeLock = token.lockedBalanceOf(alice);
        bytes memory gross = LibPackedAmounts.pack(fees);
        vm.prank(bob);
        vm.expectRevert(abi.encodeWithSelector(LibLoanSettlement.UnauthorizedBorrower.selector, first, bob));
        credit.extendSelective(first, gross);
        vm.prank(alice);
        assertEq(credit.extendSelective(first, gross), fees);
        assertEq(lending.loan(first).maturity, maturity + 30 days);
        assertEq(lending.loan(sibling).maturity, maturity);
        assertEq(lending.loan(first).principals[0], 6 ether);
        assertEq(token.lockedBalanceOf(alice), beforeLock);

        vm.warp(uint256(maturity) + 1);
        vm.prank(alice);
        vm.expectRevert(abi.encodeWithSelector(LibLoanSettlement.LoanExpired.selector, sibling, maturity));
        credit.extendSelective(sibling, _packed(0, 0.025 ether));
    }

    function testFullOffsetUsesCommittedEntitlementWithoutMovingTokens() public {
        uint256 loanId = _borrow(10 ether, 0);
        _seedReleased(5 ether, 0);
        vm.prank(bob);
        vm.expectRevert(abi.encodeWithSelector(LibLoanSettlement.UnauthorizedBorrower.selector, loanId, bob));
        credit.offsetSelective(loanId, _packed(1 ether, 0));

        vm.prank(alice);
        vm.expectRevert(
            abi.encodeWithSelector(
                LibLoanSettlement.InsufficientReleasedBacking.selector, address(assetA), 6 ether, 5 ether
            )
        );
        credit.offsetSelective(loanId, _packed(6 ether, 0));

        _seedReleased(7 ether, 0);
        uint256 diamondBefore = assetA.balanceOf(address(diamond));
        uint256 borrowerBefore = assetA.balanceOf(alice);
        vm.prank(alice);
        credit.offsetSelective(loanId, _packed(10 ether, 0));
        assertEq(assetA.balanceOf(address(diamond)), diamondBefore);
        assertEq(assetA.balanceOf(alice), borrowerBefore);
        assertEq(token.lockedBalanceOf(alice), 0);
        assertEq(credit.walletCredit(basketId, alice).freeBacking[0], 2 ether);
        vm.expectRevert(abi.encodeWithSelector(LibLending.LoanNotFound.selector, loanId));
        credit.repaySelective(loanId, _packed(1, 0));

        vm.prank(alice);
        credit.claimReleased(basketId, address(assetA), 2 ether);
        assertEq(assetA.balanceOf(alice) - borrowerBefore, 2 ether);
        assertEq(credit.walletCredit(basketId, alice).freeBacking[0], 0);
    }

    function testBlockedClaimPreservesItsEntitlementAndAnotherClaimStillSucceeds() public {
        _seedReleased(4 ether, 7 ether);
        MockRevertingERC20(address(assetB)).setTransfersRevert(true);
        vm.prank(alice);
        vm.expectRevert(MockRevertingERC20.TransferBlocked.selector);
        credit.claimReleased(basketId, address(assetB), 7 ether);
        assertEq(credit.walletCredit(basketId, alice).freeBacking[1], 7 ether);

        vm.prank(bob);
        vm.expectRevert(
            abi.encodeWithSelector(LibLoanSettlement.InsufficientReleasedBacking.selector, address(assetA), 1, 0)
        );
        credit.claimReleased(basketId, address(assetA), 1);
        vm.prank(alice);
        credit.claimReleased(basketId, address(assetA), 4 ether);
        assertEq(assetA.balanceOf(alice), 4 ether);
        assertEq(credit.walletCredit(basketId, alice).freeBacking[1], 7 ether);
    }

    function testReleasedClaimWithZeroBasketSupplyAndNoLiveDebt() public {
        uint256 emptyBasketId = basketId + 1;
        StaticsBasketToken empty =
            new StaticsBasketToken("Empty", "EMPTY", address(diamond), emptyBasketId, IPoolManager(address(1)));
        assetA.mint(address(this), 3 ether);
        assetA.approve(address(diamond), 3 ether);
        credit.seedReleased(emptyBasketId, alice, address(assetA), 3 ether, address(empty));
        assertEq(empty.totalSupply(), 0);
        assertEq(credit.walletCredit(emptyBasketId, alice).freeBacking[0], 3 ether);
        vm.prank(alice);
        credit.claimReleased(emptyBasketId, address(assetA), 3 ether);
        assertEq(assetA.balanceOf(alice), 3 ether);
        assertEq(credit.walletCredit(emptyBasketId, alice).freeBacking[0], 0);
    }

    function testRecoveryEnforcesStrictGraceAndPaysOnlyTheActualPenalty() public {
        uint256 first = _borrow(19 ether, 0);
        uint256 sibling = _borrow(0, 10 ether);
        IStaticsLending.SelectiveRecoveryQuote memory preview = credit.quoteSelectiveRecovery(first);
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
        credit.recoverSelective(first);

        vm.warp(preview.recoverableAt + 1);
        uint256 supplyBefore = token.totalSupply();
        vm.prank(bob);
        credit.recoverSelective(first);
        assertEq(supplyBefore - token.totalSupply(), preview.burnShares);
        assertEq(assetA.balanceOf(bob), preview.callerAmounts[0]);
        assertEq(assetB.balanceOf(bob), 0);
        assertEq(credit.selectiveLoan(sibling).principals[1], 10 ether);
        assertEq(credit.selectiveLoan(sibling).maturity + lending.recoveryGracePeriod(), preview.recoverableAt);
        vm.expectRevert(abi.encodeWithSelector(LibLending.LoanNotFound.selector, first));
        credit.recoverSelective(first);

        // The first burn released enough B to settle the sibling without another burn.
        preview = credit.quoteSelectiveRecovery(sibling);
        assertEq(preview.burnShares, 0);
        assertEq(preview.callerAmounts[1], 0.1 ether);
        supplyBefore = token.totalSupply();
        vm.prank(bob);
        credit.recoverSelective(sibling);
        assertEq(token.totalSupply(), supplyBefore);
        assertEq(assetB.balanceOf(bob), 0.1 ether);
        assertEq(credit.walletCredit(basketId, alice).freeBacking[1], 39.375 ether);
    }

    function _seedReleased(uint256 first, uint256 second) private {
        if (first != 0) {
            assetA.mint(address(this), first);
            assetA.approve(address(diamond), first);
            credit.seedReleased(basketId, alice, address(assetA), first, address(0));
        }
        if (second != 0) {
            assetB.mint(address(this), second);
            assetB.approve(address(diamond), second);
            credit.seedReleased(basketId, alice, address(assetB), second, address(0));
        }
    }

    function _borrow(uint256 first, uint256 second) private returns (uint256 loanId) {
        IStaticsLending.Draw memory draw =
            IStaticsLending.Draw(basketId, false, 0, _packed(first, second), 100 ether, "");
        vm.prank(alice);
        (loanId,) = credit.borrowSelective(draw, alice);
    }

    function _packed(uint256 first, uint256 second) private pure returns (bytes memory) {
        uint256[] memory amounts = new uint256[](2);
        amounts[0] = first;
        amounts[1] = second;
        return LibPackedAmounts.pack(amounts);
    }
}
