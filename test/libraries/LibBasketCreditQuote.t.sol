// SPDX-License-Identifier: BUSL-1.1
pragma solidity 0.8.33;

import {Test} from "forge-std/Test.sol";
import {IStaticsBasket} from "../../src/interfaces/IStaticsBasket.sol";
import {IStaticsBasketErrors} from "../../src/interfaces/IStaticsBasketErrors.sol";
import {IStaticsLending} from "../../src/interfaces/IStaticsLending.sol";
import {LibBasket} from "../../src/libraries/LibBasket.sol";
import {LibBasketCredit} from "../../src/libraries/LibBasketCredit.sol";
import {LibBasketCreditQuote} from "../../src/libraries/LibBasketCreditQuote.sol";
import {LibGovernance} from "../../src/libraries/LibGovernance.sol";
import {LibLending} from "../../src/libraries/LibLending.sol";
import {LibPackedAmounts} from "../../src/libraries/LibPackedAmounts.sol";
import {BasketCreditTestSupport} from "../helpers/BasketCreditTestSupport.sol";

contract LibBasketCreditQuoteTest is Test {
    address private constant ALICE = address(0xA11CE);
    address private constant BOB = address(0xB0B);
    address private constant ETH = address(0x11);
    address private constant USDG = address(0x22);
    address private constant LINK = address(0x33);

    // Used only for the quote's two bounded token reads. Integration tests exercise real lock updates.
    mapping(address account => uint256) public balanceOf;
    mapping(address account => uint256) public lockedBalanceOf;

    function setUp() public {
        balanceOf[ALICE] = 100 ether;
        _configureBasket(0);
        _configureBasket(1);
    }

    function testOpenAndIncreaseDisambiguateLoanIdZero() public {
        IStaticsLending.Draw memory draw = _draw(false, 0, 64 ether, 0, 0);
        assertEq(this.terms(ALICE, draw).maturity, block.timestamp + 3 days);

        assertEq(LibLending.openLoan(0, ALICE, 2 days), 0);
        draw.increase = true;
        assertEq(this.terms(ALICE, draw).maturity, 2 days);

        vm.warp(2 days);
        vm.expectRevert(abi.encodeWithSelector(LibBasketCreditQuote.LoanExpired.selector, 0, 2 days));
        this.terms(ALICE, draw);
    }

    function testIncreaseChecksBorrowerBasketAndOpenId() public {
        IStaticsLending.Draw memory draw = _draw(true, 0, 64 ether, 0, 0);
        vm.expectRevert(abi.encodeWithSelector(LibLending.LoanNotFound.selector, 0));
        this.terms(ALICE, draw);
        LibLending.openLoan(0, ALICE, 2 days);
        vm.expectRevert(abi.encodeWithSelector(LibBasketCreditQuote.UnauthorizedBorrower.selector, 0, BOB));
        this.terms(BOB, draw);
        draw.basketId = 1;
        vm.expectRevert(abi.encodeWithSelector(LibBasketCreditQuote.LoanBasketMismatch.selector, 0, 0, 1));
        this.terms(ALICE, draw);
        draw.increase = false;
        draw.loanId = 1;
        vm.expectRevert(abi.encodeWithSelector(LibBasketCreditQuote.InvalidOpenLoanId.selector, 1));
        this.terms(ALICE, draw);
    }

    function testOmittedConsentDecodesToZerosAndGrossUsesBasketOrder() public view {
        IStaticsLending.Draw memory draw = _draw(false, 0, 0, 6_000e6, 0);
        LibBasketCreditQuote.DrawTerms memory decoded = this.terms(ALICE, draw);
        assertEq(decoded.gross, _amounts(0, 6_000e6, 0));
        assertEq(decoded.caps, _amounts(0, 0, 0));
        draw.maxReleasedBackingUsed = LibPackedAmounts.pack(_amounts(4, 9_999e6, 2));
        assertEq(this.terms(ALICE, draw).caps, _amounts(4, 9_999e6, 2));
    }

    function testRejectsInvalidGrossAndConsentEncodings() public {
        IStaticsLending.Draw memory draw = _draw(false, 0, 1, 0, 0);
        bytes memory canonical = draw.gross;
        draw.gross = hex"02000100000000";
        vm.expectRevert(LibPackedAmounts.InvalidPackedAmounts.selector);
        this.terms(ALICE, draw);
        draw.gross = hex"010100";
        vm.expectRevert(LibPackedAmounts.InvalidPackedAmounts.selector);
        this.terms(ALICE, draw);
        draw.gross = canonical;
        draw.maxReleasedBackingUsed = hex"21000000";
        vm.expectRevert(LibPackedAmounts.InvalidPackedAmounts.selector);
        this.terms(ALICE, draw);
    }

    function testRejectsEmptySelectionAndImpairedLegs() public {
        IStaticsLending.Draw memory draw = _draw(false, 0, 0, 0, 0);
        vm.expectRevert(LibBasketCreditQuote.ZeroDraw.selector);
        this.terms(ALICE, draw);
        LibBasket.basketStorage().impairedAssets[0] = 2;
        draw.gross = LibPackedAmounts.pack(_amounts(0, 1, 0));
        vm.expectRevert(abi.encodeWithSelector(LibBasketCreditQuote.ImpairedCreditAsset.selector, USDG));
        this.terms(ALICE, draw);
        draw.gross = LibPackedAmounts.pack(_amounts(1, 0, 0));
        assertEq(this.terms(ALICE, draw).gross[0], 1);
    }

    function testRejectsDisabledPausedAndInactiveBaskets() public {
        IStaticsLending.Draw memory draw = _draw(false, 0, 1, 0, 0);
        LibBasket.Basket storage configured = LibBasket.basketStorage().baskets[0];
        configured.ltvBps = 0;
        vm.expectRevert(LibBasketCredit.CreditDisabled.selector);
        this.terms(ALICE, draw);
        configured.ltvBps = 8_000;
        configured.status = IStaticsBasket.BasketStatus.ExitOnly;
        vm.expectPartialRevert(LibBasket.BasketNotActive.selector);
        this.terms(ALICE, draw);
        configured.status = IStaticsBasket.BasketStatus.Active;
        LibGovernance.governanceStorage().pausedActions |= LibGovernance.PAUSE_BORROW;
        vm.expectRevert(abi.encodeWithSelector(IStaticsBasketErrors.ActionPaused.selector, LibGovernance.PAUSE_BORROW));
        this.terms(ALICE, draw);
    }

    function testSharedLockAndExactPerAssetConsent() public {
        BasketCreditTestSupport.setPrincipal(LibLending.openLoan(0, ALICE, 2 days), ETH, 64 ether);
        BasketCreditTestSupport.setPrincipal(LibLending.openLoan(0, ALICE, 2 days), USDG, 40_000e6);
        LibLending.lendingStorage().walletAssets[0][ALICE][USDG].entitlement = 80_000e6;
        lockedBalanceOf[ALICE] = 80 ether;

        IStaticsLending.Draw memory draw = _draw(false, 0, 0, 8_000e6, 0);
        draw.maxLockedShares = 80 ether;
        IStaticsLending.BorrowQuote memory proposed = this.quote(ALICE, draw);
        assertEq(proposed.currentLockedShares, 80 ether);
        assertEq(proposed.resultingLockedShares, 80 ether);
        assertEq(proposed.releasedBackingUsed, _amounts(0, 10_000e6, 0));
        assertEq(proposed.recoveryBurnShares, 0);
        assertEq(proposed.maxRecoveryBurnShares, 10 ether);

        vm.expectRevert(
            abi.encodeWithSelector(LibBasketCreditQuote.ReleasedBackingLimitExceeded.selector, USDG, 10_000e6, 0)
        );
        this.applyDraw(ALICE, draw);
        draw.maxReleasedBackingUsed = LibPackedAmounts.pack(_amounts(0, 9_999e6, 0));
        vm.expectRevert(
            abi.encodeWithSelector(LibBasketCreditQuote.ReleasedBackingLimitExceeded.selector, USDG, 10_000e6, 9_999e6)
        );
        this.applyDraw(ALICE, draw);

        draw.maxReleasedBackingUsed = LibPackedAmounts.pack(_amounts(0, 10_000e6, 0));
        assertEq(keccak256(abi.encode(this.applyDraw(ALICE, draw))), keccak256(abi.encode(proposed)));
        assertEq(LibLending.lendingStorage().principals[2][USDG], 8_000e6);
    }

    function testQuoteRecomputedAfterClaimAndRecoveryChanges() public {
        LibLending.WalletAsset storage wallet = LibLending.lendingStorage().walletAssets[0][ALICE][USDG];
        IStaticsLending.Draw memory draw = _draw(false, 0, 0, 8_000e6, 0);
        wallet.entitlement = 10_000e6;
        draw.maxReleasedBackingUsed = LibPackedAmounts.pack(_amounts(0, 10_000e6, 0));
        assertEq(this.quote(ALICE, draw).resultingLockedShares, 0);

        // Simulate the wallet state immediately after all free USDG is claimed.
        wallet.entitlement = 0;
        vm.expectRevert(abi.encodeWithSelector(LibBasketCreditQuote.LockLimitExceeded.selector, 10 ether, 0));
        this.applyDraw(ALICE, draw);

        draw.maxLockedShares = 10 ether;
        draw.maxReleasedBackingUsed = "";
        assertEq(this.quote(ALICE, draw).releasedBackingUsed[1], 0);
        // Simulate released USDG backing from another loan's recovery.
        wallet.entitlement = 80_000e6;
        vm.expectRevert(
            abi.encodeWithSelector(LibBasketCreditQuote.ReleasedBackingLimitExceeded.selector, USDG, 10_000e6, 0)
        );
        this.applyDraw(ALICE, draw);
    }

    function testOneRejectedLegLeavesEntireWalletUnchanged() public {
        LibLending.LendingStorage storage ls = LibLending.lendingStorage();
        ls.walletAssets[0][ALICE][USDG].entitlement = 30_000e6;
        IStaticsLending.Draw memory draw = _draw(false, 0, 8 ether, 8_000e6, 0);
        draw.maxLockedShares = 10 ether;

        vm.expectPartialRevert(LibBasketCreditQuote.ReleasedBackingLimitExceeded.selector);
        this.applyDraw(ALICE, draw);
        assertEq(ls.nextLoanId, 0);
        assertEq(ls.outstandingPrincipal[0][ETH], 0);
        assertEq(ls.walletAssets[0][ALICE][ETH].principal, 0);
        assertEq(ls.walletAssets[0][ALICE][USDG].entitlement, 30_000e6);
        assertEq(lockedBalanceOf[ALICE], 0);
    }

    function testRejectsInsufficientBalanceAndZeroNetProceeds() public {
        IStaticsLending.Draw memory draw = _draw(false, 0, 88 ether, 0, 0);
        draw.maxLockedShares = 110 ether;
        assertEq(this.quote(ALICE, draw).resultingLockedShares, 110 ether);
        vm.expectRevert(
            abi.encodeWithSelector(LibBasketCreditQuote.InsufficientCreditBalance.selector, 110 ether, 100 ether)
        );
        this.applyDraw(ALICE, draw);

        LibBasket.basketStorage().baskets[0].originationFeeBps = 1;
        draw.gross = LibPackedAmounts.pack(_amounts(1, 0, 0));
        vm.expectRevert(abi.encodeWithSelector(LibBasketCreditQuote.ZeroNetProceeds.selector, ETH, 1));
        this.quote(ALICE, draw);
    }

    function testChecksRecoveryCapacityForAnUntouchedHealthyAsset() public {
        LibLending.lendingStorage().walletAssets[0][ALICE][LINK].entitlement = type(uint256).max - 1;
        IStaticsLending.Draw memory draw = _draw(false, 0, 8 ether, 0, 0);
        vm.expectRevert(abi.encodeWithSelector(LibBasketCreditQuote.BackingCapacityOverflow.selector, LINK));
        this.quote(ALICE, draw);
    }

    function testDiffersBetweenGrossFeesAndNetOnAnIncrease() public {
        LibBasket.basketStorage().baskets[0].originationFeeBps = 1_000;
        uint256 loanId = LibLending.openLoan(0, ALICE, 2 days);
        BasketCreditTestSupport.setPrincipal(loanId, USDG, 1);
        LibLending.lendingStorage().feeRemainders[loanId][USDG] = 9_000;
        IStaticsLending.Draw memory draw = _draw(true, loanId, 0, 3, 0);
        IStaticsLending.BorrowQuote memory result = this.quote(ALICE, draw);
        assertEq(result.gross, _amounts(0, 3, 0));
        assertEq(result.fees, _amounts(0, 1, 0));
        assertEq(result.net, _amounts(0, 2, 0));
        assertEq(result.principals, _amounts(0, 4, 0));
        assertEq(result.maturity, 2 days);
    }

    function testQuotesOneToSixteenConstituentsWithUnrelatedLoans() public {
        for (uint256 i; i < 32; ++i) {
            BasketCreditTestSupport.setPrincipal(LibLending.openLoan(0, BOB, 2 days), ETH, 64 ether);
        }
        for (uint256 count = 1; count <= LibBasket.MAX_ASSETS; ++count) {
            uint256 basketId = 1 + count;
            LibBasket.Basket storage basket = LibBasket.basketStorage().baskets[basketId];
            basket.token = address(this);
            basket.ltvBps = 8_000;
            basket.loanDuration = 3 days;
            uint256[] memory gross = new uint256[](count);
            for (uint256 i; i < count; ++i) {
                basket.assets.push(address(uint160(i + 16)));
                basket.bundleAmounts.push(1 ether);
                gross[i] = i + 1;
            }
            basket.creditIncrement = LibBasketCredit.creditIncrement(basket.bundleAmounts);
            IStaticsLending.Draw memory draw =
                IStaticsLending.Draw(basketId, false, 0, LibPackedAmounts.pack(gross), count * 2, "");
            IStaticsLending.BorrowQuote memory result = this.applyDraw(ALICE, draw);
            assertEq(result.principals, gross);
            assertEq(result.resultingLockedShares, (count * 5 + 3) / 4);
        }
    }

    function quote(address borrower, IStaticsLending.Draw calldata draw)
        external
        view
        returns (IStaticsLending.BorrowQuote memory)
    {
        return LibBasketCreditQuote.quoteBorrow(borrower, draw);
    }

    function applyDraw(address borrower, IStaticsLending.Draw calldata draw)
        external
        returns (IStaticsLending.BorrowQuote memory result)
    {
        LibBasket.Basket storage configured = LibBasket.requireBasket(draw.basketId);
        result = LibBasketCreditQuote.authorizeBorrow(borrower, draw, configured).quote;
        uint256 loanId = draw.increase ? draw.loanId : LibLending.openLoan(draw.basketId, borrower, result.maturity);
        for (uint256 i; i < result.assets.length; ++i) {
            if (result.gross[i] != 0) {
                BasketCreditTestSupport.setPrincipal(loanId, result.assets[i], result.principals[i]);
            }
        }
        lockedBalanceOf[borrower] = result.resultingLockedShares;
    }

    function terms(address borrower, IStaticsLending.Draw calldata draw)
        external
        view
        returns (LibBasketCreditQuote.DrawTerms memory)
    {
        return LibBasketCreditQuote.drawTerms(borrower, draw, LibBasket.requireBasket(draw.basketId));
    }

    function _configureBasket(uint256 basketId) private {
        LibBasket.Basket storage configured = LibBasket.basketStorage().baskets[basketId];
        configured.token = address(this);
        configured.assets = [ETH, USDG, LINK];
        configured.bundleAmounts = [uint256(1 ether), 1_000e6, 10 ether];
        configured.creditIncrement = LibBasketCredit.creditIncrement(configured.bundleAmounts);
        configured.ltvBps = 8_000;
        configured.recoveryPenaltyBps = 2_500;
        configured.loanDuration = 3 days;
        configured.status = IStaticsBasket.BasketStatus.Active;
    }

    function _draw(bool increase, uint256 loanId, uint256 eth, uint256 usdg, uint256 link)
        private
        pure
        returns (IStaticsLending.Draw memory)
    {
        return IStaticsLending.Draw(0, increase, loanId, LibPackedAmounts.pack(_amounts(eth, usdg, link)), 0, "");
    }

    function _amounts(uint256 eth, uint256 usdg, uint256 link) private pure returns (uint256[] memory amounts) {
        amounts = new uint256[](3);
        amounts[0] = eth;
        amounts[1] = usdg;
        amounts[2] = link;
    }
}
