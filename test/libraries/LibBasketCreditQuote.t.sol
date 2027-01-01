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

contract LibBasketCreditQuoteTest is Test {
    address private constant ALICE = address(0xA11CE);
    address private constant BOB = address(0xB0B);
    address private constant ETH = address(0x11);
    address private constant USDG = address(0x22);
    address private constant LINK = address(0x33);

    function setUp() public {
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
